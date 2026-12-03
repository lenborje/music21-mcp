"""Read-only navigation independent of MCP transport."""

from fractions import Fraction
from typing import Any

from music21 import chord, stream

from .adapters.music21 import TYPES, properties, walk
from .introspection import qualified
from .introspection import schema as describe_schema
from .pagination import json_size, page, validate_bytes
from .projection import project, selection
from .registry import APIError
from .serialization import encode, rational
from .sessions import Document, SessionManager


def numeric(value: Any) -> Fraction:
    try:
        if isinstance(value, dict) and set(value) == {"numerator", "denominator"}:
            if any(type(v) is not int for v in value.values()):
                raise ValueError
            return Fraction(value["numerator"], value["denominator"])
        if isinstance(value, bool) or not isinstance(value, (int, float, Fraction)):
            raise ValueError
        return Fraction(value)
    except (ValueError, TypeError, ZeroDivisionError, OverflowError):
        raise APIError("invalid_filter: Expected a finite number or rational value") from None


class ObjectAPI:
    def __init__(self, sessions: SessionManager) -> None:
        self.sessions = sessions

    @staticmethod
    def edge(doc: Document, parent: stream.Stream, child: object, offset: Any) -> dict[str, Any]:
        result: dict[str, Any] = {
            "id": doc.registry.register(child),
            "type": f"{type(child).__module__}.{type(child).__name__}",
            "parent": {"$ref": doc.registry.register(parent)},
            "offset": rational(offset),
        }
        if id(child) in doc.source_refs:
            result["source_refs"] = doc.source_refs[id(child)]
        return result

    def get(self, document_id: str, object_id: str) -> dict[str, Any]:
        doc = self.sessions.get(document_id)
        obj = doc.registry.get(object_id)
        values = properties(obj)
        positions: list[dict[str, Any]] = []
        parents: set[int] = set()
        for parent, child, position in walk(doc.root):
            if child is obj and id(parent) not in parents:
                parents.add(id(parent))
                if len(positions) < 100:
                    positions.append(self.edge(doc, parent, child, position))
        result: dict[str, Any] = {
            "id": object_id,
            "type": f"{type(obj).__module__}.{type(obj).__name__}",
            "properties": {
                k: rational(v) if k == "quarterLength" else encode(v, doc.registry)
                for k, v in values.items()
            },
            "positions": {
                "items": positions,
                "total": len(parents),
                "truncated": len(parents) > 100,
            },
        }
        if id(obj) in doc.source_refs:
            result["source_refs"] = doc.source_refs[id(obj)]
        return result

    def events(
        self,
        document_id: str,
        offset: int = 0,
        limit: int = 50,
        max_bytes: int = 262_144,
        require_features: list[str] | None = None,
    ) -> dict[str, Any]:
        """Occurrence-specific absolute times and source IDs, not flattened object identity."""
        page([], offset, limit)
        validate_bytes(max_bytes)
        doc = self.sessions.get(document_id)
        if doc.snapshot is None:
            from .snapshots import from_music21

            doc.snapshot, doc.source_refs = from_music21(doc.root, doc.id)
        snapshot = doc.snapshot
        coverage = snapshot.coverage.model_dump()
        for feature in require_features or []:
            if feature not in coverage:
                raise APIError("invalid_feature: Unknown snapshot feature")
            if coverage[feature] != "complete":
                raise APIError(f"insufficient_coverage: {feature} is {coverage[feature]}")
        # Give event and individual tone handles without copying large property graphs.
        handles: dict[str, str] = {}
        for _, obj, _ in walk(doc.root):
            for ref in doc.source_refs.get(id(obj), []):
                if "tone_id" not in ref:
                    handles[ref["event_id"]] = doc.registry.register(obj)
            if isinstance(obj, chord.Chord):
                for n in obj.notes:
                    for ref in doc.source_refs.get(id(n), []):
                        if "tone_id" in ref:
                            handles[ref["tone_id"]] = doc.registry.register(n)
        result: dict[str, Any] = {
            "snapshot_id": snapshot.snapshot_id,
            "source": snapshot.source.model_dump(),
            "pitch_basis": snapshot.pitch_basis,
            "coverage": coverage,
            "warnings": snapshot.warnings,
            "items": [],
            "total": len(snapshot.events),
            "next_offset": None,
        }
        items = result["items"]
        used = json_size(result) + 32
        if used > max_bytes:
            raise APIError("result_too_large: Snapshot metadata exceeds max_bytes")
        frames = {m.id: m for m in snapshot.measures}
        staves = {s.id: s for s in snapshot.staves}
        parts = {p.id: p for p in snapshot.parts}
        for event in snapshot.events[offset : offset + limit]:
            item = event.model_dump()
            item["object_id"] = handles[event.id]
            item["measure_ordinal"] = frames[event.measure_id].ordinal
            item["measure_label"] = frames[event.measure_id].label
            item["source_staff_index"] = staves[event.staff_id].source_index
            item["part_name"] = parts[staves[event.staff_id].part_id].name
            for tone in item["tones"]:
                tone["object_id"] = handles.get(tone["id"], item["object_id"])
            size = json_size(item) + 1
            if used + size > max_bytes:
                if not items:
                    raise APIError("result_too_large: Event exceeds max_bytes")
                break
            items.append(item)
            used += size
        if offset + len(items) < len(snapshot.events):
            result["next_offset"] = offset + len(items)
        return result

    def schema(
        self,
        document_id: str | None = None,
        object_id: str | None = None,
        type_name: str | None = None,
        kind: str | None = None,
        offset: int = 0,
        limit: int = 50,
        max_bytes: int = 262_144,
    ) -> dict[str, Any]:
        page([], offset, limit)
        validate_bytes(max_bytes)
        if object_id is not None:
            if document_id is None or type_name is not None:
                raise APIError("invalid_schema: object_id requires document_id and no type_name")
            obj = self.sessions.get(document_id).registry.get(object_id)
            return describe_schema(type(obj), obj, kind, offset, limit, max_bytes)
        if document_id is not None:
            raise APIError("invalid_schema: document_id requires object_id")
        if type_name is not None:
            cls = TYPES.get(type_name)
            if cls is None:
                cls = next((c for c in TYPES.values() if qualified(c) == type_name), None)
            if cls is None:
                raise APIError("invalid_type: Unsupported schema type name")
            return describe_schema(cls, None, kind, offset, limit, max_bytes)
        if kind is not None:
            raise APIError("invalid_schema: kind requires a type or object target")
        entries = [{"name": name, "type": qualified(cls)} for name, cls in sorted(TYPES.items())]
        result = page(entries, offset, limit)
        while json_size(result) > max_bytes and result["items"]:
            result["items"].pop()
            result["next_offset"] = offset + len(result["items"])
        if not result["items"] and offset < len(entries):
            raise APIError("result_too_large: Type catalog entry exceeds max_bytes")
        return result

    def children(
        self, document_id: str, object_id: str, offset: int = 0, limit: int = 50
    ) -> dict[str, Any]:
        page([], offset, limit)
        doc = self.sessions.get(document_id)
        obj = doc.registry.get(object_id)
        if not isinstance(obj, stream.Stream):
            return page([], offset, limit)
        children = obj.elements
        # Register only the requested page.
        result = [
            self.edge(doc, obj, c, obj.elementOffset(c)) for c in children[offset : offset + limit]
        ]
        return {
            "items": result,
            "total": len(children),
            "next_offset": offset + limit if offset + limit < len(children) else None,
        }

    def query(
        self,
        document_id: str,
        object_id: str | None = None,
        type_name: str | None = None,
        filters: dict[str, Any] | None = None,
        offset: int = 0,
        limit: int = 50,
        select: list[str] | None = None,
        max_bytes: int = 262_144,
    ) -> dict[str, Any]:
        page([], offset, limit)
        tree = selection(select)
        validate_bytes(max_bytes)
        doc = self.sessions.get(document_id)
        root = doc.root if object_id is None else doc.registry.get(object_id)
        if type_name is not None and type_name not in TYPES:
            raise APIError("invalid_type: Unsupported type name")
        # Scalar filters only. Never evaluate attribute paths or access arbitrary attributes.
        allowed = {
            "nameWithOctave",
            "quarterLength",
            "number",
            "partName",
            "text",
            "type",
            "ratioString",
            "sharps",
            "content",
        }
        filters = filters or {}
        if not set(filters) <= allowed:
            raise APIError("invalid_filter: Unsupported property")
        for name, value in filters.items():
            if name == "quarterLength":
                numeric(value)
            elif value is not None and not isinstance(value, (str, int, float, bool)):
                raise APIError("invalid_filter: Expected a scalar value")
        matches: list[dict[str, Any]] = []
        total = 0
        used_bytes = 128  # Reserve the result envelope, total and next_offset.
        full = False
        for parent, child, position in walk(root):
            if type_name is not None and not isinstance(child, TYPES[type_name]):
                continue
            values = properties(child) if filters else {}
            if any(
                name not in values
                or (
                    numeric(values[name]) != numeric(value)
                    if name == "quarterLength"
                    else values[name] != value
                )
                for name, value in filters.items()
            ):
                continue
            if total >= offset and len(matches) < limit and not full:
                item = self.edge(doc, parent, child, position)
                if tree is not None:
                    item["properties"] = project(child, tree, doc.registry)
                size = json_size(item) + 1
                if used_bytes + size > max_bytes:
                    if not matches:
                        raise APIError(
                            "result_too_large: One result exceeds max_bytes; "
                            "select fewer properties"
                        )
                    full = True
                else:
                    matches.append(item)
                    used_bytes += size
            total += 1
        return {
            "items": matches,
            "total": total,
            "next_offset": offset + len(matches) if offset + len(matches) < total else None,
        }
