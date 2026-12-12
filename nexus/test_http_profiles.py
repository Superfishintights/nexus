"""Exercise client profiles over real loopback MCP using a synthetic provider."""

from __future__ import annotations

import asyncio
from contextlib import closing
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastmcp import Client

from nexus.test_http_server import GATEWAY_TOOL_NAMES, REPO_ROOT, _free_port


READ = "fixture.get_item"
WRITE = "fixture.change_item"
ALLOWED = {"name": READ, "arguments": {"value": "approved"}}
OTHER = {"name": READ, "arguments": {"value": "private-other-resource"}}


def _profiles(path: Path, mode: str | None = "observe") -> None:
    clients = {}
    for caller, profile, setting in (
        ("owner", "personal", "enforce"),
        ("limited", "narrow", "enforce"),
        ("observer", "narrow", mode),
        ("publisher", "reviewed", "enforce"),
    ):
        if setting:
            clients[caller] = {
                "sha256": hashlib.sha256(f"synthetic-{caller}".encode()).hexdigest(),
                "profile": profile,
                "mode": setting,
            }
    profiles = {
        "personal": {"python": True, "files": True},
        "narrow": {"allow_tools": [READ], "constraints": {READ: {"value": ["approved"]}}},
        "reviewed": {"allow_tools": [WRITE], "approval_tools": [WRITE]},
    }
    source = path.with_suffix(".new")
    source.write_text(json.dumps({"clients": clients, "profiles": profiles}))
    source.chmod(0o600)
    source.replace(path)


@pytest.fixture(scope="module")
def gateway(tmp_path_factory):
    root = tmp_path_factory.mktemp("profiles")
    settings = root / "access.json"
    _profiles(settings)
    package = root / "gateway_fixture"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "api.py").write_text("""
import os
from pathlib import Path
from nexus.tool_registry import register_tool

@register_tool(name="fixture.get_item", tool_class="read")
def get_item(value="default"):
    with Path(__file__).with_name("calls").open("a") as trace:
        trace.write("r")
    return {"value": value, "pid": os.getpid()}

@register_tool(name="fixture.change_item", tool_class="write")
def change_item():
    with Path(__file__).with_name("changes").open("a") as trace:
        trace.write("w")
    return True
""")
    # Keep the host environment, actual providers and local credentials out.
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(root),
        "PYTHONPATH": os.pathsep.join((str(root), str(REPO_ROOT))),
        "PYTHONDONTWRITEBYTECODE": "1",
        "FASTMCP_CHECK_FOR_UPDATES": "off",
        "FASTMCP_LOG_LEVEL": "ERROR",
        "NEXUS_ENV_FILE": str(root / "absent.env"),
        "NEXUS_HTTP_HOST": "127.0.0.1",
        "NEXUS_HTTP_PORT": str(_free_port()),
        "NEXUS_HTTP_BEARER_TOKENS": "alpha",
        "NEXUS_FILE_STAGING_ROOT": str(root / "staged"),
        "NEXUS_TOOL_PACKAGES": "gateway_fixture",
        "NEXUS_ACCESS_FILE": str(settings),
        "NEXUS_ACCESS_DB": str(root / "history" / "decisions.sqlite3"),
        "NEXUS_BATCH_READ_TOOLS": READ,
        "NEXUS_POOLED_READ_TOOLS": READ,
    }
    base = f"http://127.0.0.1:{env['NEXUS_HTTP_PORT']}"
    proc = subprocess.Popen(
        [sys.executable, "-m", "nexus.http_server"],
        env=env,
        cwd=root,
        stdout=subprocess.DEVNULL,
    )
    try:
        with httpx.Client(base_url=base, trust_env=False, timeout=1) as probe:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    pytest.fail("Profile server failed to start")
                try:
                    if probe.get("/healthz").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.05)
            else:
                pytest.fail("Profile server did not become healthy")
        yield base, settings
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


async def _call(client, tool, **kwargs):
    result = await client.call_tool(tool, kwargs)
    return json.loads(result.content[0].text)


def _assert_denied(data, operation, reason):
    assert data["decision"] == "deny"
    assert data["mode"] == "enforce"
    assert (data["caller"], data["profile"]) == ("limited", "narrow")
    assert (data["operation"], data["reason"]) == (operation, reason)
    assert data["reference"]


def test_parallel_profile_discovery_and_owner_python(gateway):
    base, _ = gateway

    async def check(caller, permitted):
        async with Client(f"{base}/mcp", auth=f"synthetic-{caller}") as client:
            namespaces = await _call(client, "list_tool_namespaces")
            assert [(r["name"], r["tool_count"]) for r in namespaces["namespaces"]] == [
                ("fixture", len(permitted))
            ]
            for endpoint, args in [
                ("search_tools", {"compact": True, "namespace": "fixture"}),
                ("list_available_tools", {}),
            ]:
                page = await _call(client, endpoint, **args)
                assert page["totalMatches"] == len(permitted)
                assert {row["name"] for row in page["tools"]} == permitted
            for operation in (READ, WRITE):
                detail = await _call(client, "get_tool", name=operation)
                assert detail["success"] is (operation in permitted)
            write = await _call(client, "invoke_tool", name=WRITE)
            assert write["success"] is (WRITE in permitted)
            code = 'import math\nRESULT = [math.sqrt(4), load_tool("fixture.change_item")()]'
            python = await _call(client, "run_code", code=code)
            if caller == "owner":
                assert python["result"] == [2.0, True]
            else:
                assert python["success"] is False
                _assert_denied(write, WRITE, "operation")
                _assert_denied(python, "run_code", "capability")
                assert not (await _call(client, "run_code", code="RESULT = 1"))["success"]
            row = await _call(client, "invoke_tool", **ALLOWED)
            assert row["result"]["value"] == "approved"
            return row["result"]["pid"]

    async def run():
        first, second = await asyncio.gather(check("owner", {READ, WRITE}), check("limited", {READ}))
        assert first != second
        async with Client(f"{base}/mcp", auth="alpha") as legacy:
            assert (await _call(legacy, "run_code", code="RESULT=40+2"))["result"] == 42

    asyncio.run(run())


def test_resource_checks_cover_direct_batch_and_scoped(gateway):
    base, path = gateway
    trace = path.parent / "gateway_fixture" / "calls"

    async def run():
        async with Client(f"{base}/mcp", auth="synthetic-limited") as client:
            status = await _call(client, "access_status", operation=READ, arguments=ALLOWED["arguments"])
            assert status["decision"] == "allow"
            good = await _call(client, "batch_read", calls=[ALLOWED, ALLOWED])
            assert good["success"]
            assert [r["result"]["value"] for r in good["results"]] == ["approved", "approved"]
            before = trace.read_text()
            for request in [OTHER, {"name": READ}]:
                denied = await _call(client, "invoke_tool", **request)
                assert not denied["success"] and denied["outcome"] == "not_started"
                _assert_denied(denied, READ, "argument")
                rejected = await _call(client, "batch_read", calls=[ALLOWED, request])
                assert not rejected["success"] and rejected["outcome"] == "not_started"
                assert rejected["index"] == 1
                _assert_denied(rejected, READ, "argument")
            assert trace.read_text() == before
            if "run_scoped" in GATEWAY_TOOL_NAMES:
                for request in (ALLOWED, OTHER):
                    response = await _call(
                        client,
                        "run_scoped",
                        tools=[READ],
                        code=f"return await call_tool({READ!r}, {request['arguments']!r})",
                    )
                    assert response["success"] is (request is ALLOWED)
                    if response["success"]:
                        assert response["result"]["value"] == "approved"
                assert trace.read_text() == before + "r"

    asyncio.run(run())


def test_policy_reload_and_revocation_on_an_initialized_session(gateway):
    base, path = gateway
    headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer synthetic-observer"}
    with httpx.Client(base_url=base, headers=headers, timeout=10, trust_env=False) as client:

        def post(method, params, **kw):
            return client.post("/mcp", json={"jsonrpc": "2.0", "method": method, "params": params, **kw})

        def call(number, gateway_tool, **arguments):
            response = post("tools/call", {"name": gateway_tool, "arguments": arguments}, id=number)
            response.raise_for_status()
            event = next(line[6:] for line in response.iter_lines() if line.startswith("data: {"))
            return json.loads(json.loads(event)["result"]["content"][0]["text"])

        response = post(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "profile-fixture", "version": "1"},
            },
            id=1,
        )
        response.raise_for_status()
        client.headers["MCP-Session-Id"] = response.headers["MCP-Session-Id"]
        client.headers["MCP-Protocol-Version"] = "2025-11-25"
        post("notifications/initialized", {}).raise_for_status()
        try:
            for i, mode, decision in [
                (2, "observe", "observe"),
                (4, "enforce", "deny"),
                (6, "observe", "observe"),
            ]:
                _profiles(path, mode)
                status = call(i, "access_status", operation=READ, arguments=OTHER["arguments"])
                assert status["success"] is True
                assert (status["caller"], status["profile"]) == ("observer", "narrow")
                assert (status["mode"], status["decision"]) == (mode, decision)
                assert status["reason"] and status["reference"]
                result = call(i + 1, "invoke_tool", **OTHER)
                assert result["success"] is (mode == "observe")
            _profiles(path, None)
            assert post("ping", {}, id=8).status_code == 401
            assert (
                client.post(
                    "/mcp",
                    headers={"Authorization": "Bearer synthetic-limited"},
                    json={"jsonrpc": "2.0", "method": "ping", "id": 9},
                ).status_code
                == 404
            )
        finally:
            _profiles(path)
            client.delete("/mcp")
    db = path.parent / "history" / "decisions.sqlite3"
    content = db.read_bytes()
    assert OTHER["arguments"]["value"].encode() not in content
    assert b"synthetic-observer" not in content
    with closing(sqlite3.connect(db)) as connection:
        decisions = connection.execute(
            "SELECT decision FROM events WHERE caller=? AND operation=?", ("observer", READ)
        )
        assert {"would_block", "denied"} <= {row[0] for row in decisions}


def test_local_grant_allows_one_authenticated_call(gateway):
    base, path = gateway
    trace = path.parent / "gateway_fixture" / "changes"
    previous = trace.read_text() if trace.exists() else ""

    async def run():
        async with Client(f"{base}/mcp", auth="synthetic-publisher") as client:
            before = await _call(client, "invoke_tool", name=WRITE)
            assert not before["success"] and before["reason"] == "approval_required"
            subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "nexus.access_log",
                    "grant",
                    "--caller",
                    "publisher",
                    "--profile",
                    "reviewed",
                    "--operation",
                    WRITE,
                ],
                input="{}",
                text=True,
                check=True,
                cwd=path.parent,
                env={
                    "PYTHONPATH": str(REPO_ROOT),
                    "NEXUS_ENV_FILE": str(path.parent / "absent.env"),
                    "NEXUS_ACCESS_DB": str(path.parent / "history" / "decisions.sqlite3"),
                },
            )
            preview = await _call(client, "access_status", operation=WRITE, arguments={})
            assert preview["decision"] == "allow"
            assert (await _call(client, "invoke_tool", name=WRITE))["result"] is True
            after = await _call(client, "invoke_tool", name=WRITE)
            assert not after["success"] and after["reason"] == "approval_required"

    asyncio.run(run())
    assert trace.read_text() == previous + "w"


def test_file_access_requires_profile_permission(gateway):
    base, _ = gateway
    with httpx.Client(base_url=base, trust_env=False) as client:

        def headers(caller):
            return {"Authorization": "Bearer synthetic-" + caller, "X-Nexus-Filename": "sample.txt"}

        denied = client.post("/files", content=b"test", headers=headers("limited"))
        assert denied.status_code == 403
        _assert_denied(denied.json(), "files", "capability")
        upload = client.post("/files", content=b"test", headers=headers("owner"))
        assert upload.status_code == 201
        resource = "/files/" + upload.json()["artifact_id"]
        assert client.delete(resource, headers=headers("limited")).status_code == 403
        assert client.delete(resource, headers=headers("owner")).json()["deleted"] is True


@pytest.mark.parametrize("profile", [
    {"python": True, "deny_tools": [WRITE]},
    {"allow_all": True, "allow_namespaces": ["fixture"]},
    {"allow_tools": []},
    {"constraints": {READ: {"value": []}}},
    {"allow_all": 1},
    {"allow_tool": [READ]},
])
def test_invalid_profile_fails_closed(profile, tmp_path, monkeypatch):
    from nexus import access
    path = tmp_path / "profiles.json"
    monkeypatch.setenv("NEXUS_ACCESS_FILE", str(path))
    _profiles(path)
    digest = hashlib.sha256(b"synthetic-limited").hexdigest()
    assert access.lookup(digest).name == "limited"
    data = json.loads(path.read_text())
    data["profiles"]["narrow"] = profile
    path.write_text(json.dumps(data))
    assert access.lookup(digest) is None


def test_broad_access_keeps_denials_and_checks_argument_types():
    from types import SimpleNamespace
    from nexus import access
    options = {"allow_all": True, "deny_tools": [WRITE], "deny_namespaces": ["private"],
               "constraints": {READ: {"value": [1]}}}
    for mode in ("observe", "enforce"):
        user = access.Caller("bot", "assistant", mode, options)
        def decision(name, value):
            spec = SimpleNamespace(name=name, tool_class="read", class_inferred=True)
            reason = access.reason_for(user, name, spec, kwargs={"value": value})
            return access.describe(user, name, reason)["decision"]
        blocked = "observe" if mode == "observe" else "deny"
        assert decision(READ, 1) == "allow"
        assert decision(READ, True) == blocked
        assert decision(WRITE, 1) == blocked
        assert decision("private.read", 1) == blocked
        assert decision("other.change", 1) == "allow"
