"""MCP stdio bindings for the read-only document API."""

from functools import wraps
from typing import Any, Callable, ParamSpec, TypeVar

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .object_api import ObjectAPI
from .registry import APIError
from .sessions import SessionManager

P = ParamSpec("P")
R = TypeVar("R")


def safe(function: Callable[P, R]) -> Callable[P, R]:
    @wraps(function)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return function(*args, **kwargs)
        except APIError:
            raise
        except Exception:
            raise APIError("internal_error: Unable to complete read operation") from None

    return wrapped


def create_server() -> FastMCP:
    mcp = FastMCP(
        "music21-mcp",
        instructions=(
            "Read-only musical inspection. Open local MusicXML with document_open, or a "
            "score-snapshot artifact from musescore-mcp with document_open_snapshot. "
            "Use document_events for absolute rational quarter-note positions, chord tones "
            "and source references. Inspect pitch_basis, coverage and warnings before analysis; "
            "require_features rejects incomplete coverage. Snapshot digests do not prove that "
            "a live MuseScore score is unchanged. No editing or live-score synchronization exists."
        ),
    )
    sessions = SessionManager()
    objects = ObjectAPI(sessions)
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)

    @mcp.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
    @safe
    def document_open(path: str) -> dict[str, Any]:
        """Open an explicit local .musicxml/.xml/.mxl file; return document_id and root handle."""
        return sessions.open(path)

    @mcp.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
    @safe
    def document_open_snapshot(path: str) -> dict[str, Any]:
        """Open an explicit local Score Snapshot 0.1 JSON artifact (max 20 MiB).

        Validates schema, references and checksum; builds a separate read model.
        Returns snapshot identity, pitch basis, source digest, coverage and warnings.
        Never changes the source file or the live MuseScore document.
        """
        return sessions.open_snapshot(path)

    @mcp.tool(annotations=read)
    @safe
    def document_events(
        document_id: str,
        offset: int = 0,
        limit: int = 50,
        max_bytes: int = 262_144,
        require_features: list[str] | None = None,
    ) -> dict[str, Any]:
        """Page musical occurrences with absolute rational times, every chord tone and lyrics.

        Works for imported snapshots and MusicXML; IDs belong to one snapshot.
        Includes object_id for navigation and source_refs in object_get/query after
        projection. require_features accepts coverage keys (e.g. ties, lyric_spans);
        all requested features must be complete. Check pitch_basis and warnings:
        MusicXML import fidelity is unknown. limit=1..100, max_bytes=1024..262144;
        follow next_offset even for a short page. Unsupported grace/unpitched/
        microtonal events fail explicitly. No original score is changed.
        """
        return objects.events(document_id, offset, limit, max_bytes, require_features)

    @mcp.tool(annotations=read)
    @safe
    def document_list() -> list[dict[str, Any]]:
        """List documents held in memory by this server process."""
        return sessions.list()

    @mcp.tool(annotations=ToolAnnotations(destructiveHint=True, openWorldHint=False))
    @safe
    def document_close(document_id: str) -> dict[str, bool]:
        """Release an in-memory document and invalidate all its object handles."""
        return sessions.close(document_id)

    @mcp.tool(annotations=read)
    @safe
    def object_get(document_id: str, object_id: str) -> dict[str, Any]:
        """Read approved properties and direct Stream positions. Follow $ref via object_get.

        Durations and offsets are exact {numerator, denominator} quarter-note units.
        Collections have items/total/truncated; positions are capped at 100.
        """
        return objects.get(document_id, object_id)

    @mcp.tool(annotations=read)
    @safe
    def object_schema(
        document_id: str | None = None,
        object_id: str | None = None,
        type_name: str | None = None,
        kind: str | None = None,
        offset: int = 0,
        limit: int = 50,
        max_bytes: int = 262_144,
    ) -> dict[str, Any]:
        """Discover types, properties, annotations, docs and method signatures without execution.

        No target lists the supported type catalog. Use type_name (short or full name)
        for a type schema, or document_id + object_id for an instance schema.
        Schema items include name, kind, defined_on, readable/writable/callable and doc.
        kind optionally filters property, attribute or method. Discovered metadata does
        not grant access: only readable fields work in object_get and query projections.
        Every method has callable=false; writes and method calls remain unavailable.
        Getters are never executed by schema discovery. Unknown type hints are null;
        string annotations are not evaluated. Docs/parameters may be explicitly truncated.
        limit is 1..100, max_bytes 1024..262144 compact UTF-8 JSON bytes; use next_offset.
        """
        return objects.schema(document_id, object_id, type_name, kind, offset, limit, max_bytes)

    @mcp.tool(annotations=read)
    @safe
    def object_children(
        document_id: str, object_id: str, offset: int = 0, limit: int = 50
    ) -> dict[str, Any]:
        """Page direct Stream children, including Voice containers and notation objects.

        Each item has id/type/parent/offset. Offset is relative to that parent.
        Use object_query to find notes nested in Voices. limit is 1..100.
        """
        return objects.children(document_id, object_id, offset, limit)

    @mcp.tool(annotations=read)
    @safe
    def object_query(
        document_id: str,
        object_id: str | None = None,
        type_name: str | None = None,
        filters: dict[str, Any] | None = None,
        offset: int = 0,
        limit: int = 50,
        select: list[str] | None = None,
        max_bytes: int = 262_144,
    ) -> dict[str, Any]:
        """Search descendants of object_id (default document root), excluding the root.

        Type names: Music21Object, Stream, Score, Part, Measure, Voice, GeneralNote,
        NotRest, Note, Rest, Chord, TimeSignature, KeySignature, Clef, Instrument,
        Metadata, TextExpression, MetronomeMark, Spanner. Subclasses match too.
        Use object_schema() for the full type catalog and readable properties.
        Filters are AND equality on nameWithOctave, quarterLength, number, partName,
        text, type, ratioString, sharps, content. step/octave are rejected;
        use nameWithOctave for notes. Missing fields do not
        match. quarterLength accepts a number or {numerator, denominator}.
        select optionally projects approved properties, e.g. ["quarterLength",
        "pitch.nameWithOctave", "lyrics.text", "pitches.midi"]. Dot paths expand
        references/collections while retaining $ref IDs. Missing properties are omitted.
        At most 32 paths, 4 property levels, 100 collection items and 4096 values
        per match. max_bytes (1024..262144) bounds compact UTF-8 JSON result size;
        pages may be shorter than limit. Continue using next_offset.
        Results are containment occurrences with stable IDs; shared objects may
        appear multiple times. limit is 1..100; next_offset continues pagination.
        """
        return objects.query(
            document_id, object_id, type_name, filters, offset, limit, select, max_bytes
        )

    return mcp


def main() -> None:
    create_server().run(transport="stdio")
