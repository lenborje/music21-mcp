import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[2]


async def test_snapshot_client_from_empty_directory(tmp_path):
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "music21_mcp"],
        cwd=str(tmp_path),
        env={"PYTHONPATH": str(ROOT / "src")},
    )
    async with stdio_client(parameters) as (reader, writer):
        async with ClientSession(reader, writer) as client:
            await client.initialize()

            async def call(name, **args):
                reply = await client.call_tool(name, args)
                assert not reply.isError, reply.content
                return reply.structuredContent

            opened = await call(
                "document_open_snapshot", path=str(ROOT / "tests/fixtures/core.snapshot.json")
            )
            did = opened["document_id"]
            first = await call(
                "document_events",
                document_id=did,
                limit=1,
                require_features=["voices", "ties", "lyric_spans"],
            )
            assert first["total"] == 15
            assert first["next_offset"] == 1
            item = first["items"][0]
            assert item["lyrics"][0]["text"] == "Hel"
            assert item["measure_ordinal"] == 1
            obj = await call("object_get", document_id=did, object_id=item["object_id"])
            assert any(r["event_id"] == item["id"] for r in obj["source_refs"])
            unsupported = await client.call_tool(
                "document_events", {"document_id": did, "require_features": ["transposition"]}
            )
            assert unsupported.isError
            assert "insufficient_coverage" in unsupported.content[0].text
            broken = tmp_path / "broken.json"
            broken.write_text('{"format":"score-snapshot","version":"99"}')
            rejected = await client.call_tool("document_open_snapshot", {"path": str(broken)})
            assert rejected.isError
            assert "invalid_snapshot" in rejected.content[0].text
            await call("document_close", document_id=did)
