import json
from fractions import Fraction
from pathlib import Path
from zipfile import ZipFile

import pytest
from music21 import duration, instrument, interval, meter, note, spanner, stream, tie

from music21_mcp.object_api import ObjectAPI
from music21_mcp.registry import APIError
from music21_mcp.score_snapshot import Snapshot, load_snapshot, rat, seal
from music21_mcp.sessions import SessionManager
from music21_mcp.snapshots import from_music21, reconstruct

FIXTURE = Path(__file__).parent / "fixtures/core.snapshot.json"
XML = Path(__file__).parents[1] / "examples/scores/snapshot-core.musicxml"


def canonical(events):
    """Compare notes, time and text; voice fidelity is checked separately below."""
    result = []
    for event in events:
        sid = event["staff_id"]
        tones = tuple(
            sorted(
                (t["step"], t["alter"], t["octave"], t["tie_back"], t["tie_forward"])
                for t in event["tones"]
            )
        )

        def q(v):
            return Fraction(v["numerator"], v["denominator"])

        result.append(
            (
                sid,
                q(event["onset"]),
                q(event["duration"]),
                tones,
                tuple(
                    (lyric["text"], lyric["verse"], lyric["syllabic"]) for lyric in event["lyrics"]
                ),
            )
        )
    return sorted(result)


def test_snapshot_vs_independent_musicxml_and_source_preservation():
    sessions = SessionManager()
    api = ObjectAPI(sessions)
    original_xml, original_snapshot = XML.read_bytes(), FIXTURE.read_bytes()
    native = sessions.open_snapshot(str(FIXTURE))
    imported = sessions.open(str(XML))
    left = api.events(native["document_id"], require_features=["ties", "lyric_spans"])
    right = api.events(imported["document_id"])
    assert left["total"] == right["total"] == 15
    assert canonical(left["items"]) == canonical(right["items"])
    assert left["pitch_basis"] == "sounding"
    assert right["pitch_basis"] == "written"  # Fixture uses a nontransposing piano.
    assert left["items"][0]["lyrics"][0]["span"] == rat(5)
    assert right["coverage"]["lyric_spans"] == "unknown"
    assert left["coverage"]["voices"] == "complete"
    assert right["coverage"]["voices"] == "partial"
    assert any(e["voice"] == "implicit" for e in right["items"])
    assert all(e["voice"] in {"0", "1"} for e in left["items"])
    with pytest.raises(APIError, match="insufficient_coverage"):
        api.events(imported["document_id"], require_features=["voices"])
    assert XML.read_bytes() == original_xml
    assert FIXTURE.read_bytes() == original_snapshot


def test_source_ids_resolve_chord_tones_and_are_invalid_after_close():
    sessions = SessionManager()
    opened = sessions.open_snapshot(str(FIXTURE))
    api = ObjectAPI(sessions)
    did = opened["document_id"]
    events = api.events(did)["items"]
    split = next(e for e in events if len(e["tones"]) == 3)
    for tone in split["tones"]:
        obj = api.get(did, tone["object_id"])
        assert obj["properties"]["quarterLength"] == split["duration"]
        assert {
            "snapshot_id": opened["snapshot"]["snapshot_id"],
            "event_id": split["id"],
            "tone_id": tone["id"],
        } in obj["source_refs"]
        assert obj["properties"]["nameWithOctave"] in {"C4", "E4", "G4"}
    edges = api.query(did, type_name="Chord")["items"]
    assert any(e["source_refs"][0]["event_id"] == split["id"] for e in edges)
    sessions.close(did)
    with pytest.raises(APIError, match="unknown_document"):
        api.events(did)


def test_pagination_features_and_invalid_filters():
    sessions = SessionManager()
    did = sessions.open_snapshot(str(FIXTURE))["document_id"]
    api = ObjectAPI(sessions)
    complete = api.events(did)["items"]
    items, offset = [], 0
    while offset is not None:
        page = api.events(did, offset=offset, limit=3, max_bytes=3000)
        assert len(json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode()) <= 3000
        items.extend(page["items"])
        offset = page["next_offset"]
    assert items == complete
    for features, error in [
        (["keys"], "insufficient_coverage"),
        (["transposition"], "insufficient_coverage"),
        (["not_a_feature"], "invalid_feature"),
    ]:
        with pytest.raises(APIError, match=error):
            api.events(did, require_features=features)
    with pytest.raises(APIError, match="result_too_large"):
        api.events(did, max_bytes=1024)
    for name in ["step", "octave"]:
        with pytest.raises(APIError, match="invalid_filter"):
            api.query(did, type_name="Note", filters={name: "C"})


@pytest.mark.parametrize(
    "change",
    [
        lambda v: v.update(version="99"),
        lambda v: v["events"][0]["onset"].update(denominator=0),
        lambda v: v["events"][0].update(staff_id="missing"),
        lambda v: v["events"][1].update(id=v["events"][0]["id"]),
        lambda v: v["events"][1]["tones"][0].update(id=v["events"][0]["tones"][0]["id"]),
        lambda v: v["events"][0]["duration"].update(numerator=0),
        lambda v: v["events"][0]["onset"].update(numerator=True),
        lambda v: v["events"][0]["tones"][0].update(alter=0.5),
        lambda v: v["events"][0].update(duration=rat(2)),
        lambda v: v["events"][1].update(onset=rat(0)),
        lambda v: v["measures"][1].update(onset=rat(0)),
        lambda v: v["events"][0].update(code="anything"),
    ],
)
def test_invalid_artifacts_are_rejected_without_opening_document(tmp_path, change):
    value = json.loads(FIXTURE.read_bytes())
    change(value)
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(value))
    sessions = SessionManager()
    with pytest.raises(APIError, match="invalid_snapshot"):
        sessions.open_snapshot(str(path))
    assert sessions.list() == []


def test_checksum_size_and_schema():
    value = json.loads(FIXTURE.read_bytes())
    value["events"][0]["lyrics"][0]["text"] = "Changed"
    with pytest.raises(ValueError, match="checksum"):
        load_snapshot(json.dumps(value).encode())
    with pytest.raises(ValueError, match="20 MiB"):
        load_snapshot(b" " * (20 * 1024 * 1024 + 1))
    schema_file = Path(__file__).parents[1] / "src/music21_mcp/score-snapshot.schema.json"
    assert json.loads(schema_file.read_text()) == Snapshot.model_json_schema()


def test_exact_nested_tuplets_spelling_and_ties():
    value = json.loads(FIXTURE.read_bytes())
    event = value["events"][0]
    event["duration"] = rat(Fraction(1, 7))
    event["notated_duration"] = rat(Fraction(5, 16))
    event["tuplets"] = [{"actual": 7, "normal": 4}, {"actual": 5, "normal": 4}]
    event["tones"][0].update(step="B", alter=1, octave=3)
    snapshot = seal(value)
    root, refs = reconstruct(snapshot)
    n = root.parts[0].measure(1).voices[0].notes[0]
    assert n.quarterLength == Fraction(1, 7)
    assert n.nameWithOctave == "B#3"
    assert n.pitch.midi == 60
    assert n.tie.type == "start"
    assert len(n.duration.tuplets) == 2
    assert refs[id(n.pitch)][0]["tone_id"] == event["tones"][0]["id"]


def test_occurrences_keep_exact_absolute_context_without_active_site_changes():
    score, part = stream.Score(), stream.Part()
    score.insert(0, part)
    m1, m2 = stream.Measure(number=0), stream.Measure(number=8)
    m1.timeSignature = meter.TimeSignature("4/4")
    shared = note.Note("F#4", quarterLength=Fraction(1, 3))
    v1, v2 = stream.Voice(id="upper"), stream.Voice(id="lower")
    v1.insert(0, shared)
    v2.insert(Fraction(2, 3), shared)
    m1.insert(0, v1)
    m2.insert(0, v2)
    part.insert(0, m1)
    part.insert(1, m2)
    before = shared.activeSite
    snapshot, refs = from_music21(score, "test")
    assert [e.onset.value() for e in snapshot.events] == [Fraction(0), Fraction(5, 3)]
    assert len(refs[id(shared)]) >= 2
    assert snapshot.events[0].id != snapshot.events[1].id
    assert shared.activeSite is before
    assert snapshot.measures[0].label == "0"


def test_transposing_musicxml_and_tuplets(tmp_path):
    score, part, measure = stream.Score(), stream.Part(), stream.Measure(number=0)
    score.insert(0, part)
    part.insert(0, instrument.Clarinet())
    part.insert(0, measure)
    measure.timeSignature = meter.TimeSignature("1/4")
    for position in range(3):
        n = note.Note("C4")
        n.duration = duration.Duration("eighth")
        n.duration.appendTuplet(duration.Tuplet(3, 2))
        measure.insert(Fraction(position, 3), n)
    score.atSoundingPitch = False
    path = tmp_path / "clarinet.musicxml"
    score.write("musicxml", fp=path)
    sessions = SessionManager()
    did = sessions.open(str(path))["document_id"]
    result = ObjectAPI(sessions).events(did)
    assert result["pitch_basis"] == "written"
    assert [e["onset"] for e in result["items"]] == [rat(Fraction(n, 3)) for n in range(3)]
    assert all(e["duration"] == rat(Fraction(1, 3)) for e in result["items"])
    snapshot = sessions.get(did).snapshot
    transpose = next(c for c in snapshot.contexts if c.kind == "transposition")
    assert transpose.value == {"diatonic": -2, "chromatic": -2}
    copy, _ = reconstruct(snapshot)
    assert copy.parts[0].getInstrument().transposition.semitones == -2
    assert copy.parts[0].measure(1).voices[0].notes[0].nameWithOctave == "C4"


@pytest.mark.parametrize(
    "kind",
    ["grace", "unpitched", "microtone", "ottava", "tie", "tuplet", "instrument_transposition"],
)
def test_unsupported_music21_events_fail_explicitly(kind):
    root, part, measure = stream.Score(), stream.Part(), stream.Measure(number=1)
    part.insert(0, measure)
    root.insert(0, part)
    n = note.Unpitched() if kind == "unpitched" else note.Note("C4")
    if kind == "grace":
        n = n.getGrace()
    if kind == "microtone":
        n.pitch.microtone = 25
    if kind == "ottava":
        part.insert(0, spanner.Ottava(n))
    if kind == "tie":
        n.tie = tie.Tie("let-ring")
    if kind == "tuplet":
        n.duration.appendTuplet(duration.Tuplet(3, 2, "quarter", "eighth"))
    if kind == "instrument_transposition":
        inst = instrument.Instrument()
        inst.transposition = interval.Interval(2.5)
        part.insert(0, inst)
    measure.insert(0, n)
    # Keep a nonempty frame for the zero-length grace case.
    measure.insert(1, note.Rest())
    with pytest.raises(APIError, match="unsupported_snapshot"):
        from_music21(root, "test")


@pytest.mark.parametrize("suffix", [".xml", ".musicxml", ".mxl"])
def test_standalone_file_variants(tmp_path, suffix):
    path = tmp_path / ("score" + suffix)
    if suffix == ".mxl":
        with ZipFile(path, "w") as archive:
            archive.writestr(
                "META-INF/container.xml",
                (
                    '<container><rootfiles><rootfile full-path="score.musicxml" '
                    'media-type="application/vnd.recordare.musicxml+xml"/></rootfiles></container>'
                ),
            )
            archive.writestr("score.musicxml", XML.read_bytes())
    else:
        path.write_bytes(XML.read_bytes())
    sessions = SessionManager()
    did = sessions.open(str(path))["document_id"]
    assert ObjectAPI(sessions).events(did)["total"] == 15
