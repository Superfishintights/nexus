"""Both Nexus transports against a loopback fixture. No real data or credentials."""

import asyncio
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from threading import Thread
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

pytest.importorskip("fastmcp")
from fastmcp import Client
from fastmcp.client.transports import StdioTransport


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path not in ("/api/v1/bookmarks", "/api/v1/bookmarks/search"):
            self.send_error(404)
            return
        query = parse_qs(url.query)
        n = int(query["limit"][0])
        raw = json.dumps(
            {
                "bookmarks": [
                    dict(
                        id=f"b-{i}",
                        archived=False,
                        title="Title",
                        tags=[dict(name="Tag", owner="hidden")],
                        content=dict(
                            type="link",
                            url=f"https://example.org/item-{i}",
                            htmlContent="hidden" * 12000,
                        ),
                    )
                    for i in range(n)
                ],
                "nextCursor": "nxt",
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(raw)


async def call(client, op, **kwargs):
    result = await client.call_tool(op, kwargs)
    return json.loads(result.content[0].text)


async def exercise(client):
    tools = {t.name for t in await client.list_tools()}
    result = await call(
        client, "search_tools", query="", namespace="karakeep", compact=True
    )
    assert result["totalMatches"] == 6
    for name, args in (
        ("karakeep.list_bookmarks", {}),
        ("karakeep.search_bookmarks", {"query": "fixture"}),
    ):
        meta = (await call(client, "get_tool", name=name))["tool"]
        assert (
            meta["toolClass"] == "read"
            and meta["batchRead"] is False
            and "compact" in meta["signature"]
        )
        old = await call(
            client, "invoke_tool", name=name, arguments={**args, "limit": 1}
        )
        assert not old["success"] and old["error"] == "Result exceeds output limit"
        args = {**args, "limit": 16, "compact": True}
        actual = await call(
            client,
            "invoke_tool",
            name=name,
            arguments=args,
            fields=["bookmarks", "nextCursor"],
        )
        assert actual["success"] and len(actual["result"]["bookmarks"]) == 16
        assert "hidden" not in str(actual) and actual["result"]["nextCursor"] == "nxt"
        batch = await call(
            client, "batch_read", calls=[dict(name=name, arguments=args)]
        )
        assert batch["success"] is False and batch["outcome"] == "not_started"
        if "run_scoped" in tools:
            scoped = await call(client, "run_scoped", code="return 1", tools=[name])
            assert not scoped["success"] and scoped["calls"] == 0
        legacy = await call(
            client, "run_code", code=f"RESULT=load_tool({name!r})(**{args!r})"
        )
        assert legacy["success"] and legacy["result"] == actual["result"]
    return tools


def test_transport_parity(tmp_path):
    root = Path(__file__).resolve().parents[3]
    pack = Path(__file__).resolve().parents[1]
    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=http.serve_forever, daemon=True).start()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    access = tmp_path / "profiles.json"
    access.write_text(
        json.dumps(
            {
                "profiles": {"denied": {"allow_namespaces": ["other"]}},
                "clients": {
                    "limited": {
                        "profile": "denied",
                        "mode": "enforce",
                        "sha256": hashlib.sha256(b"limited-test").hexdigest(),
                    }
                },
            }
        )
    )
    access.chmod(0o600)
    env = {
        "HOME": str(tmp_path),
        "PATH": os.environ["PATH"],
        "PYTHONPATH": os.pathsep.join([str(root), str(pack)]),
        "NEXUS_ENV_FILE": str(tmp_path / "absent"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "FASTMCP_LOG_LEVEL": "ERROR",
        "FASTMCP_CHECK_FOR_UPDATES": "off",
        "NEXUS_TOOL_PACKAGES": "nexus_tools_karakeep",
        "NEXUS_BATCH_READ_TOOLS": "none",
        "KARAKEEP_BASE_URL": f"http://127.0.0.1:{http.server_port}",
        "KARAKEEP_API_KEY": "mock-test",
    }
    target = f"http://127.0.0.1:{port}"
    server = subprocess.Popen(
        [sys.executable, "-m", "nexus.http_server"],
        cwd=root,
        stdout=subprocess.DEVNULL,
        env=dict(
            env,
            NEXUS_HTTP_BEARER_TOKENS="owner-test",
            NEXUS_HTTP_HOST="127.0.0.1",
            NEXUS_HTTP_PORT=str(port),
            NEXUS_ACCESS_FILE=str(access),
            NEXUS_ACCESS_DB=str(tmp_path / "db" / "access.sqlite3"),
        ),
    )

    async def run():
        async with Client(target + "/mcp", auth="owner-test") as client:
            first = await exercise(client)
        async with Client(target + "/mcp", auth="limited-test") as client:
            for op in ["karakeep.list_bookmarks", "karakeep.search_bookmarks"]:
                status = await call(
                    client, "access_status", operation=op, arguments={"compact": True}
                )
                assert status["decision"] == "deny"
                denied = await call(
                    client, "invoke_tool", name=op, arguments={"compact": True}
                )
                assert not denied["success"]
        transport = StdioTransport(
            command=sys.executable, args=["-m", "nexus.server"], env=env, cwd=str(root)
        )
        async with Client(transport) as client:
            assert first == await exercise(client)

    try:
        with httpx.Client(trust_env=False) as client:
            deadline = time.monotonic() + 20
            while server.poll() is None and time.monotonic() < deadline:
                try:
                    if client.get(target + "/healthz", timeout=0.5).is_success:
                        break
                except httpx.HTTPError:
                    time.sleep(0.05)
            else:
                pytest.fail("No healthy gateway")
        asyncio.run(run())
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()
        http.shutdown()
        http.server_close()
