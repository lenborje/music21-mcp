"""Adapters between the bounded snapshot read model and music21.

Imported source events remain in a sidecar: music21 has no native lyric-span
property and its object identity is not a musical occurrence identity.
"""

from fractions import Fraction
from typing import Any

from music21 import (
    chord,
    clef,
    duration,
    instrument,
    interval,
    key,
    meter,
    note,
    pitch,
    spanner,
    stream,
    tie,
)

from . import __version__
from .adapters.music21 import walk
from .registry import APIError
from .score_snapshot import Coverage, Snapshot, rat, seal


def coverage(**values: str) -> dict[str, str]:
    names = Coverage.model_fields
    return {name: values.get(name, "unsupported") for name in names}


def reconstruct(snapshot: Snapshot) -> tuple[stream.Score, dict[int, list[dict[str, str]]]]:
    """Build a separate read model. Never open or change a MuseScore document."""
    score = stream.Score()
    score.atSoundingPitch = snapshot.pitch_basis == "sounding"
    parts = {p.id: p for p in snapshot.parts}
    staves: dict[str, stream.PartStaff] = {}
    measures: dict[str, stream.Measure] = {}
    voices: dict[tuple[str, str], stream.Voice] = {}
    refs: dict[int, list[dict[str, str]]] = {}

    def bind(obj: object, event_id: str, tone_id: str | None = None) -> None:
        ref = {"snapshot_id": snapshot.snapshot_id, "event_id": event_id}
        if tone_id is not None:
            ref["tone_id"] = tone_id
        refs.setdefault(id(obj), []).append(ref)

    for staff in snapshot.staves:
        part = stream.PartStaff(id=staff.id)
        part.partName = parts[staff.part_id].name
        part.atSoundingPitch = score.atSoundingPitch
        staves[staff.id] = part
        score.insert(0, part)
    for frame in snapshot.measures:
        measure = stream.Measure(number=frame.ordinal)
        if frame.meter:
            measure.insert(0, meter.TimeSignature(frame.meter))
        staves[frame.staff_id].insert(frame.onset.value(), measure)
        measures[frame.id] = measure
    for context in snapshot.contexts:
        obj: Any
        if context.kind == "key":
            obj = key.KeySignature(int(context.value["fifths"]))
        elif context.kind == "clef":
            obj = {"G": clef.GClef, "F": clef.FClef, "C": clef.CClef}[str(context.value["sign"])]()
            obj.line = int(context.value["line"])
            obj.octaveChange = int(context.value["octave"])
        else:
            obj = instrument.Instrument()
            obj.transposition = interval.intervalFromGenericAndChromatic(
                int(context.value["diatonic"]), int(context.value["chromatic"])
            )
        staves[context.staff_id].insert(context.onset.value(), obj)
    frame_map = {m.id: m for m in snapshot.measures}
    for event in snapshot.events:
        notes = []
        for tone in event.tones:
            p = pitch.Pitch()
            p.step, p.octave = tone.step, tone.octave
            p.accidental = pitch.Accidental(tone.alter) if tone.alter else None
            n = note.Note(p)
            if tone.tie_back or tone.tie_forward:
                kind = (
                    "continue"
                    if tone.tie_back and tone.tie_forward
                    else ("stop" if tone.tie_back else "start")
                )
                n.tie = tie.Tie(kind)
            notes.append(n)
        obj = note.Rest() if not notes else notes[0] if len(notes) == 1 else chord.Chord(notes)
        d = duration.Duration(event.notated_duration.value())
        for ratio in event.tuplets:
            d.appendTuplet(duration.Tuplet(ratio.actual, ratio.normal))
        if Fraction(d.quarterLength) != event.duration.value():
            raise APIError("invalid_snapshot: Notated duration and tuplets disagree with duration")
        obj.duration = d
        if isinstance(obj, chord.Chord):
            for component in obj.notes:
                component.duration = d
        for lyric in event.lyrics:
            obj.lyrics.append(
                note.Lyric(text=lyric.text, number=lyric.verse, syllabic=lyric.syllabic)
            )
        frame = frame_map[event.measure_id]
        voice_key = (event.measure_id, event.voice)
        if voice_key not in voices:
            voices[voice_key] = stream.Voice(id=event.voice)
            measures[event.measure_id].insert(0, voices[voice_key])
        voices[voice_key].insert(event.onset.value() - frame.onset.value(), obj)
        bind(obj, event.id)
        tone_notes = obj.notes if isinstance(obj, chord.Chord) else notes
        for tone, n in zip(event.tones, tone_notes, strict=True):
            bind(n, event.id, tone.id)
            bind(n.pitch, event.id, tone.id)
    return score, refs


def from_music21(
    root: stream.Stream, document_id: str
) -> tuple[Snapshot, dict[int, list[dict[str, str]]]]:
    """Project a MusicXML-derived model with occurrence-specific source IDs.

    MusicXML parser losses cannot be audited after parsing. Coverage therefore
    describes the in-memory model, with the original import fidelity unknown.
    """
    value: dict[str, Any] = {
        "format": "score-snapshot",
        "version": "0.1",
        "snapshot_id": "pending",
        "source": {
            "application": "music21-mcp",
            "exporter_version": __version__,
            "document_id": document_id,
            "revision": "",
        },
        "pitch_basis": "sounding" if root.atSoundingPitch is True else "written",
        "coverage": coverage(
            structure="partial",
            voices="partial",
            timing="complete",
            pitches="complete",
            spelling="complete",
            ties="complete",
            lyrics="complete",
            lyric_spans="unknown",
            tuplets="complete",
            meter="partial",
            keys="complete",
            clefs="complete",
            transposition="complete",
        ),
        "warnings": [
            "MusicXML import fidelity is unknown; coverage describes the music21 model only.",
            "Original part grouping and lyric melisma extents are not reconstructed.",
            "MusicXML may flatten single voices: 'implicit' is not an original voice number.",
            "Grace notes, unpitched notes and microtones cause an explicit unsupported error.",
            "Spanners, cross-staff display, layout and playback are outside this projection.",
        ],
        "parts": [],
        "staves": [],
        "measures": [],
        "events": [],
        "contexts": [],
    }
    bindings: list[tuple[object, str, str | None]] = []
    parts = [p for p in root.elements if isinstance(p, stream.Part)]
    if not parts:
        raise APIError("unsupported_snapshot: Expected a score containing parts")
    if len(parts) > 1024:
        raise APIError("snapshot_limit: Too many parts")
    # Apply existing graph bounds before projecting positions.
    for _, obj, _ in walk(root):
        if isinstance(obj, spanner.Ottava):
            raise APIError("unsupported_snapshot: Ottavas affect pitch and are not supported")
    for pi, part in enumerate(parts):
        sid, pid = f"staff-{pi}", f"part-{pi}"
        value["parts"].append({"id": pid, "name": part.partName or "", "instrument": None})
        value["staves"].append({"id": sid, "part_id": pid, "source_index": None})
        root_offset = Fraction(root.elementOffset(part))
        frames = [m for m in part.elements if isinstance(m, stream.Measure)]
        if not frames:
            raise APIError("unsupported_snapshot: Parts must contain measures")
        for mi, measure in enumerate(frames):
            mid = f"{sid}-measure-{mi}"
            onset = root_offset + Fraction(part.elementOffset(measure))
            next_onset = (
                root_offset + Fraction(part.elementOffset(frames[mi + 1]))
                if mi + 1 < len(frames)
                else onset + Fraction(measure.highestTime)
            )
            if next_onset <= onset:
                raise APIError("unsupported_snapshot: Empty or overlapping measure")
            ts = measure.timeSignature
            value["measures"].append(
                {
                    "id": mid,
                    "staff_id": sid,
                    "ordinal": mi + 1,
                    "label": str(measure.number) + (measure.numberSuffix or ""),
                    "onset": rat(onset),
                    "duration": rat(next_onset - onset),
                    "meter": ts.ratioString if ts else None,
                }
            )

            def visit(container: stream.Stream, absolute: Fraction, voice: str, depth: int) -> None:
                if depth > 128:
                    raise APIError("traversal_limit: Nested streams exceed 128")
                for child in container.elements:
                    position = absolute + Fraction(container.elementOffset(child))
                    if isinstance(child, stream.Stream):
                        if not isinstance(child, stream.Voice):
                            raise APIError("unsupported_snapshot: Unexpected nested stream")
                        visit(child, position, str(child.id), depth + 1)
                    elif isinstance(child, note.GeneralNote):
                        add_event(child, position, voice)
                    else:
                        add_context(child, position)

            def add_event(obj: note.GeneralNote, position: Fraction, voice: str) -> None:
                if obj.duration.isGrace or obj.quarterLength <= 0:
                    raise APIError("unsupported_snapshot: Grace notes are not supported")
                if not isinstance(obj, (note.Note, chord.Chord, note.Rest)):
                    raise APIError("unsupported_snapshot: Unpitched events are not supported")
                eid = f"event-{len(value['events'])}"
                tones = []
                notes = (
                    obj.notes
                    if isinstance(obj, chord.Chord)
                    else [obj]
                    if isinstance(obj, note.Note)
                    else []
                )
                for ni, n in enumerate(notes):
                    p = n.pitch
                    alter = p.accidental.alter if p.accidental else 0
                    if p.octave is None or alter != int(alter) or p.microtone.cents:
                        raise APIError("unsupported_snapshot: Microtones or unspecified octaves")
                    tid = f"{eid}-tone-{ni}"
                    kind = n.tie.type if n.tie else None
                    if kind not in {None, "start", "stop", "continue"}:
                        raise APIError("unsupported_snapshot: Nonstandard tie type")
                    tones.append(
                        {
                            "id": tid,
                            "step": p.step,
                            "alter": int(alter),
                            "octave": p.octave,
                            "tie_back": kind in {"stop", "continue"},
                            "tie_forward": kind in {"start", "continue"},
                        }
                    )
                    bindings.extend([(n, eid, tid), (p, eid, tid)])
                ql = Fraction(obj.quarterLength)
                ratios = [
                    {"actual": t.numberNotesActual, "normal": t.numberNotesNormal}
                    for t in obj.duration.tuplets
                ]
                notated = ql
                for t in obj.duration.tuplets:
                    if Fraction(t.tupletMultiplier()) != Fraction(
                        t.numberNotesNormal, t.numberNotesActual
                    ):
                        raise APIError("unsupported_snapshot: Tuplet note units differ")
                for ratio in ratios:
                    notated *= Fraction(ratio["actual"], ratio["normal"])
                value["events"].append(
                    {
                        "id": eid,
                        "staff_id": sid,
                        "measure_id": mid,
                        "voice": voice,
                        "onset": rat(position),
                        "duration": rat(ql),
                        "notated_duration": rat(notated),
                        "tuplets": ratios,
                        "tones": tones,
                        "lyrics": [
                            {
                                "verse": lyric.number,
                                "text": lyric.text or "",
                                "syllabic": lyric.syllabic,
                                "span": None,
                            }
                            for lyric in obj.lyrics
                        ],
                    }
                )
                bindings.append((obj, eid, None))

            def add_context(obj: object, position: Fraction) -> None:
                kind: str
                data: dict[str, Any]
                if isinstance(obj, key.KeySignature):
                    if obj.sharps is None:
                        raise APIError("unsupported_snapshot: Nontraditional key signature")
                    kind, data = "key", {"fifths": obj.sharps}
                elif isinstance(obj, clef.Clef):
                    kind, data = (
                        "clef",
                        {
                            "sign": obj.sign,
                            "line": obj.line,
                            "octave": obj.octaveChange,
                        },
                    )
                elif isinstance(obj, instrument.Instrument):
                    tr = obj.transposition
                    if tr and tr.chromatic.semitones != int(tr.chromatic.semitones):
                        raise APIError("unsupported_snapshot: Microtonal instrument transposition")
                    kind, data = (
                        "transposition",
                        {
                            "diatonic": tr.generic.directed if tr else 1,
                            "chromatic": int(tr.chromatic.semitones) if tr else 0,
                        },
                    )
                else:
                    return
                value["contexts"].append(
                    {
                        "staff_id": sid,
                        "onset": rat(position),
                        "kind": kind,
                        "value": data,
                    }
                )

            visit(measure, onset, "implicit", 0)
        for child in part.elements:
            if not isinstance(child, stream.Measure):
                if isinstance(child, note.GeneralNote):
                    raise APIError("unsupported_snapshot: Notes outside measures")
                add_context(child, root_offset + Fraction(part.elementOffset(child)))
    try:
        snapshot = seal(value)
    except ValueError:
        raise APIError("unsupported_snapshot: Score exceeds the supported snapshot model") from None
    refs: dict[int, list[dict[str, str]]] = {}
    for bound_object, event_id, tone_id in bindings:
        ref = {"snapshot_id": snapshot.snapshot_id, "event_id": event_id}
        if tone_id:
            ref["tone_id"] = tone_id
        if ref not in refs.setdefault(id(bound_object), []):
            refs[id(bound_object)].append(ref)
    return snapshot, refs
