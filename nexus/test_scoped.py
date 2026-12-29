"""Exercise real Monty feeds with a synthetic host and no provider configuration."""

import asyncio
from dataclasses import replace
import json
import threading
import time

import pytest

pytest.importorskip("pydantic_monty", minversion="1.7")
pytest.importorskip("fastmcp", minversion="4.2.8")

from . import scoped, server
from .tool_catalog import ToolSpec
from .tool_policy import ToolPolicy


READ = "fixture.get_item"
OTHER = "fixture.get_status"


@pytest.mark.parametrize(("fastmcp", "mcp"), [("4.2.8", "2.3.0"), ("4.2.12", "2.4.1")])
def test_scoped_registration_requires_verified_stack(monkeypatch, fastmcp, mcp):
    versions = {
        "fastmcp": fastmcp, "fastmcp-slim": fastmcp,
        "mcp": mcp, "mcp-types": mcp,
        "pydantic-monty": "1.7.0", "pydantic-monty-client": "1.7.0",
        "pydantic-monty-runtime": "1.7.0",
    }

    def version(package):
        if package not in versions:
            raise server.PackageNotFoundError(package)
        return versions[package]

    monkeypatch.setattr(server, "version", version)
    assert server._scoped_available()
    for package, expected in versions.copy().items():
        versions[package] = "99.0.0"
        assert not server._scoped_available(), package
        del versions[package]
        assert not server._scoped_available(), package
        versions[package] = expected
    versions["mcp"] = versions["mcp-types"] = "2.4.1" if mcp == "2.3.0" else "2.3.0"
    assert not server._scoped_available()
    versions["mcp"] = versions["mcp-types"] = mcp
    monkeypatch.setattr(server, "find_spec", lambda _: None)
    assert not server._scoped_available()


@pytest.fixture
def host(monkeypatch):
    read = ToolSpec(READ, "fixture", "get a value", "(value: int)")
    specs = {
        READ: read,
        OTHER: replace(read, name=OTHER),
        "fixture.alias": replace(read, name="fixture.alias", alias_of=READ),
        "fixture.change": replace(read, name="fixture.change", tool_class="write"),
        "fixture.unknown": replace(read, name="fixture.unknown"),
        "fixture.guessed": replace(read, name="fixture.guessed", class_inferred=True),
    }
    monkeypatch.setattr(scoped.tool_catalog, "get_catalog", lambda **_: specs)
    monkeypatch.setattr(scoped.tool_policy, "get_active_tool_policy", lambda **kw: ToolPolicy())
    monkeypatch.setenv(
        "NEXUS_BATCH_READ_TOOLS",
        ",".join([READ, OTHER, "fixture.change", "fixture.alias", "fixture.guessed"]),
    )
    monkeypatch.delenv("NEXUS_POOLED_READ_TOOLS", raising=False)
    requests = []

    def invoke(name, module, args, kwargs, *, timeout_seconds):
        assert name in {READ, OTHER} and args == () and module == "fixture"
        assert 0 < timeout_seconds <= 30
        requests.append(kwargs)
        return kwargs

    monkeypatch.setattr(scoped.runner, "_invoke_tool_with_deadline", invoke)
    return requests


def run(code, tools=None):
    return json.loads(asyncio.run(scoped.run_scoped(code, [READ] if tools is None else tools)))


def test_read_and_stdio_are_isolated(host, capfd):
    reply = run("print('discard this')\nreturn await call_tool('fixture.get_item', {'value': 42})")
    assert reply == {"success": True, "calls": 1, "result": {"value": 42}}
    assert host == [{"value": 42}]
    captured = capfd.readouterr()
    assert "discard this" not in captured.out + captured.err


def test_scoped_gateway_exposes_only_selected_call_tool(host, monkeypatch):
    from fastmcp import Client

    callbacks = []
    original = scoped._QuietMonty._run_monty

    async def record_callbacks(self, *args, **kwargs):
        callbacks.append(set(kwargs["external_functions"]))
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(scoped._QuietMonty, "_run_monty", record_callbacks)
    caller = scoped.access.Caller("fixture", "limited", "enforce", {
        "allow_tools": [READ], "constraints": {READ: {"value": [42]}},
    })
    monkeypatch.setattr(scoped.access, "current", lambda: caller)
    monkeypatch.setattr(scoped.access.access_log, "event", lambda *a, **kw: None)
    monkeypatch.setattr(scoped.tool_policy, "get_active_tool_policy", lambda **kw: caller.policy(ToolPolicy()))

    async def check():
        async with Client(server.mcp) as client:
            names = {tool.name for tool in await client.list_tools()}
            assert ("run_scoped" in names) is server._scoped_available()
            if "run_scoped" not in names:
                return

            async def submit(code):
                result = await client.call_tool("run_scoped", {"tools": [READ], "code": code})
                return json.loads(result.content[0].text)

            for call in ("read_resource('fixture://private')", "get_prompt('fixture', {})"):
                reply = await submit(f"return await {call}")
                assert not reply["success"] and reply["calls"] == 0
            denied = await submit(
                "try:\n    return await call_tool('fixture.get_item', {'value': 1})\n"
                "except Exception:\n    return 42"
            )
            assert not denied["success"] and denied["decision"] == "deny"
            assert denied["reason"] == "argument" and "result" not in denied
            assert not host
            allowed = await submit("return await call_tool('fixture.get_item', {'value': 42})")
            assert allowed == {"success": True, "result": {"value": 42}, "calls": 1}
            assert host == [{"value": 42}]
            assert callbacks == [{"call_tool"}] * 4

    asyncio.run(check())


@pytest.mark.parametrize("tools", [
    [], [READ] * 2, [READ, "fixture.alias"], [READ, "fixture.change"],
    [READ, "missing"], ["fixture.unknown"], ["fixture.guessed"], [str(i) for i in range(9)],
])
def test_validate_whole_selection_before_execution(host, tools):
    assert not run("return await call_tool('fixture.get_item', {})", tools)["success"]
    assert not host


def test_unselected_read_cannot_be_used(host):
    assert not run("return await call_tool('fixture.get_status', {})")["success"]
    assert not host


def test_policy_revocation_after_preflight(host, monkeypatch):
    policies = iter([ToolPolicy(), ToolPolicy(mode="restricted")])
    monkeypatch.setattr(scoped.tool_policy, "get_active_tool_policy", lambda **kw: next(policies))
    assert not run("return await call_tool('fixture.get_item', {})")["success"]
    assert not host


def test_catalog_change_after_preflight(host, monkeypatch):
    before = scoped.tool_catalog.get_catalog()
    after = {READ: replace(before[READ], module="different")}
    monkeypatch.setattr(scoped.tool_catalog, "get_catalog", lambda refresh=False: before if refresh else after)
    assert not run("return await call_tool('fixture.get_item', {})")["success"]
    assert not host


def test_batch_limit_and_recovery(host):
    reply = run("for i in range(9):\n    await call_tool('fixture.get_item', {})\nreturn 1")
    assert not reply["success"] and reply["calls"] == len(host) == 8
    assert run("return 9")["result"] == 9


def test_concurrent_reads_share_deadline_and_preserve_order(host, monkeypatch):
    lock = threading.Lock()
    active = highest = 0
    deadlines = set()

    def invoke(name, args, kwargs, *, deadline_monotonic, **_):
        nonlocal active, highest
        with lock:
            deadlines.add(deadline_monotonic)
            active += 1
            highest = max(active, highest)
        time.sleep(0.03)
        with lock:
            active -= 1
        return kwargs["i"]

    monkeypatch.setattr(scoped.runner, "invoke_operation", invoke)
    calls = ",".join(f"call_tool('fixture.get_item', {{'i': {i}}})" for i in range(8))
    reply = run(f"import asyncio\nreturn await asyncio.gather({calls})")
    assert reply["result"] == list(range(8))
    assert len(deadlines) == 1
    assert 1 < highest <= 4


def test_provider_errors_are_redacted_even_if_caught(host, monkeypatch):
    def bad(*args, **kwargs):
        raise RuntimeError("fixture-private-detail")

    monkeypatch.setattr(scoped.runner, "invoke_operation", bad)
    reply = run("try:\n    return await call_tool('fixture.get_item', {})\nexcept Exception as e:\n    return str(e)")
    assert not reply["success"] and "fixture-private-detail" not in str(reply)


def test_limits(host, monkeypatch):
    monkeypatch.setenv("NEXUS_RUN_CODE_MAX_RESULT_CHARS", "100")
    assert not run("return 'a' * 200")["success"]
    assert not run("return 1 #" + "a" * 16384)["success"]
    assert not run("return await call_tool('fixture.get_item', {'n':'x'*70000})")["success"]
    assert not host
    monkeypatch.setattr(scoped, "_MAX_INTERMEDIATE", 8)
    assert not run("return await call_tool('fixture.get_item', {'value':42})")["success"]
    assert len(host) == 1


def test_callback_time_included_in_deadline(host, monkeypatch):
    monkeypatch.setenv("NEXUS_RUN_CODE_TIMEOUT_SECONDS", "0.1")

    def delayed(*args, **kwargs):
        time.sleep(0.3)
        return 42

    monkeypatch.setattr(scoped.runner, "invoke_operation", delayed)
    reply = run("return await call_tool('fixture.get_item', {})")
    assert not reply["success"] and "timed out" in reply["error"]


def test_busy_sandbox_does_not_dispatch(host, monkeypatch):
    monkeypatch.setattr(scoped, "_SANDBOX_SLOTS", threading.BoundedSemaphore(0))
    assert "busy" in run("return await call_tool('fixture.get_item', {})")["error"]
    assert not host
