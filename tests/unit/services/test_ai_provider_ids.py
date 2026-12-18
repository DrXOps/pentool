"""MCPBackend request-id / stderr-drain tests."""

from __future__ import annotations

import asyncio
import json
import sys
import textwrap

from pentool.services.ai.provider import MCPBackend

FAKE_SERVER = textwrap.dedent(
    """
    import json, sys
    if "--noisy" in sys.argv:
        for i in range(5000):
            sys.stderr.write("noise line %d\\n" % i)
        sys.stderr.flush()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        resp = {
            "jsonrpc": "2.0",
            "id": req["id"],
            "result": {"content": [{"type": "text", "text": json.dumps({"echo": req["id"]})}]},
        }
        sys.stdout.write(json.dumps(resp) + "\\n")
        sys.stdout.flush()
    """
)


def _write_server(tmp_path):
    path = tmp_path / "fake_mcp_server.py"
    path.write_text(FAKE_SERVER, encoding="utf-8")
    return [sys.executable, str(path)]


def _echo(result):
    return json.loads(result["content"][0]["text"])["echo"]


def test_concurrent_calls_get_their_own_ids(tmp_path):
    async def run():
        backend = MCPBackend(mcp_cmd=_write_server(tmp_path))
        assert await backend.start()
        try:
            r1, r2 = await asyncio.gather(
                backend._call_tool("generate_payload", {"n": 1}),
                backend._call_tool("generate_payload", {"n": 2}),
            )
            assert _echo(r1) == 1
            assert _echo(r2) == 2
            assert backend._req_id == 2
            r3 = await backend._call_tool("generate_payload", {"n": 3})
            assert _echo(r3) == 3
            assert backend._req_id == 3
        finally:
            await backend.close()

    asyncio.run(run())


def test_noisy_stderr_does_not_block_response(tmp_path):
    async def run():
        backend = MCPBackend(mcp_cmd=_write_server(tmp_path) + ["--noisy"])
        assert await backend.start()
        try:
            result = await asyncio.wait_for(
                backend._call_tool("generate_payload", {"n": 1}), timeout=30.0
            )
            assert _echo(result) == 1
        finally:
            await backend.close()

    asyncio.run(run())
