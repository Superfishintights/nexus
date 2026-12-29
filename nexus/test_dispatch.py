"""Gateway authorization, projection and failure behavior with synthetic providers."""

from __future__ import annotations

import json
import threading
from contextvars import ContextVar

import pytest

from nexus import dispatch, runner, server, tool_policy
from nexus.tool_catalog import ToolSpec
from nexus.tool_policy import ToolPolicy


@pytest.fixture
def gateway(monkeypatch):
    specs = (
        ToolSpec("fixture.get_item", "fake", "Read one", "()", tool_class="read"),
        ToolSpec("fixture.lookup", "fake", "Alias", "()", alias_of="fixture.get_item"),
        ToolSpec("fixture.change_item", "fake", "Change", "()", tool_class="write"),
        ToolSpec("fixture.unreviewed", "fake", "Read", "()", tool_class="read"),
    )
    catalog = {spec.name: spec for spec in specs}
    monkeypatch.setattr(server, "get_catalog", lambda *, refresh: catalog)
    monkeypatch.setattr(server, "get_catalog_diagnostics", lambda: {"warnings": []})
    monkeypatch.setattr(server, "get_active_tool_policy", lambda **kw: ToolPolicy())
    monkeypatch.setenv("NEXUS_BATCH_READ_TOOLS", "fixture.get_item,fixture.change_item")
    monkeypatch.setenv("NEXUS_RUN_CODE_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("NEXUS_RUN_CODE_MAX_RESULT_CHARS", "64000")
    seen = []

    def invoke(name, args, kwargs, **context):
        seen.append((name, args, kwargs, context["policy"]))
        return kwargs.get("value", 42)

    monkeypatch.setattr(runner, "invoke_operation", invoke)
    return seen


def test_direct_write_passes_policy_and_kwargs_once(gateway):
    args = {"value": 7}
    result = json.loads(server.invoke_tool("fixture.change_item", args))
    assert result == {"success": True, "name": "fixture.change_item", "result": 7}
    assert gateway == [("fixture.change_item", (), args, ToolPolicy())]
    assert json.loads(server.get_tool("fixture.get_item"))["tool"]["batchRead"]
    assert not json.loads(server.get_tool("fixture.change_item"))["tool"]["batchRead"]
    assert not json.loads(server.get_tool("fixture.unreviewed"))["tool"]["batchRead"]


@pytest.mark.parametrize("bad", [
    {"name": "fixture.change_item"}, {"name": "fixture.lookup"},
    {"name": "fixture.unreviewed"}, {"name": "missing"},
    {"name": "fixture.get_item", "module": "other"},
    {"name": "fixture.get_item", "arguments": []},
    {"name": "fixture.get_item", "fields": []},
    {"name": "fixture.get_item", "fields": [1]},
    {"name": "fixture.get_item", "fields": ["a"] * 65},
])
def test_batch_validates_entire_group_before_any_dispatch(gateway, bad):
    result = json.loads(server.batch_read([{"name": "fixture.get_item"}, bad]))
    assert result["success"] is False and result["index"] == 1
    assert result["outcome"] == "not_started"
    assert not gateway


def test_group_count_size_and_json_bounds(gateway):
    call = {"name": "fixture.get_item"}
    for calls in ([], [call] * 9):
        assert json.loads(server.batch_read(calls))["outcome"] == "not_started"
    for value in ("£" * 131072, float("nan"), object()):
        result = json.loads(server.invoke_tool(call["name"], {"value": value}))
        assert result["outcome"] == "not_started"
    assert not gateway


def test_restricted_denials_are_indistinguishable_from_unknown(gateway, monkeypatch):
    policy = ToolPolicy(mode="restricted", allowed_namespaces=frozenset({"other"}))
    monkeypatch.setattr(server, "get_active_tool_policy", lambda **kw: policy)
    for name in ("fixture.lookup", "fixture.get_item", "fixture.change_item", "missing"):
        assert json.loads(server.invoke_tool(name))["error"] == "Unknown tool"
        assert json.loads(server.batch_read([{"name": name}]))["error"] == "Unknown tool"
    assert not gateway


def test_rechecks_batch_eligibility_at_invocation(gateway, monkeypatch):
    checks = iter((True, False))
    monkeypatch.setattr(tool_policy, "is_batch_read", lambda *args: next(checks))
    result = json.loads(server.batch_read([{"name": "fixture.get_item"}]))
    assert result["results"][0]["outcome"] == "not_started"
    assert not gateway


def test_parallelism_is_bounded_and_preserves_context_and_order(gateway, monkeypatch):
    barrier = threading.Barrier(4, timeout=3)
    client = ContextVar("client")
    client.set("alpha")
    active = peak = 0
    lock = threading.Lock()

    def invoke(name, args, kwargs, **context):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        barrier.wait()
        with lock:
            active -= 1
        return [client.get(), kwargs["i"]]

    monkeypatch.setattr(runner, "invoke_operation", invoke)
    calls = [{"name": "fixture.get_item", "arguments": {"i": i}} for i in range(8)]
    batch = json.loads(server.batch_read(calls))
    assert peak == 4
    assert [item["result"] for item in batch["results"]] == [["alpha", i] for i in range(8)]


def test_projection_preserves_only_selected_keys(gateway):
    row = {"id": 1, "other": {"id": 2}}
    values = [row, [row, row], {"records": [row], "other": 2}, 42]
    result = json.loads(server.batch_read([
        {"name": "fixture.get_item", "arguments": {"value": value}, "fields": ["id"]}
        for value in values
    ]))
    assert not result["success"]
    assert [entry["result"] for entry in result["results"][:3]] == [
        {"id": 1}, [{"id": 1}, {"id": 1}], {"records": [{"id": 1}]},
    ]
    assert result["results"][3]["outcome"] == "completed"
    assert len(gateway) == 4


def test_aggregate_budget_rejects_oversize_without_repeating_call(gateway, monkeypatch):
    monkeypatch.setenv("NEXUS_RUN_CODE_MAX_RESULT_CHARS", "5")
    result = json.loads(server.batch_read([{"name": "fixture.get_item"}] * 3))
    assert [entry["success"] for entry in result["results"]] == [True, True, False]
    assert result["results"][2]["outcome"] == "completed"
    assert len(gateway) == 3


def test_provider_error_is_sanitized_and_siblings_survive(gateway, monkeypatch):
    def invoke(name, args, kwargs, **context):
        if kwargs.get("fail"):
            raise runner.RunnerExecutionError(runner.RunnerErrorDetails(
                error_type="Exception", message="secret", traceback_text="secret", logs="secret",
            ))
        return 7

    monkeypatch.setattr(runner, "invoke_operation", invoke)
    raw = server.batch_read([
        {"name": "fixture.get_item", "arguments": {"fail": True}},
        {"name": "fixture.get_item"},
    ])
    assert "secret" not in raw
    result = json.loads(raw)
    assert result["success"] is False
    assert result["results"][0]["outcome"] == "unknown"
    assert result["results"][1]["result"] == 7


def test_deadline_cancels_queued_calls_and_never_retries(gateway, monkeypatch):
    release = threading.Event()

    def invoke(*args, **kwargs):
        gateway.append(True)
        release.wait(timeout=2)

    monkeypatch.setattr(runner, "invoke_operation", invoke)
    monkeypatch.setenv("NEXUS_RUN_CODE_TIMEOUT_SECONDS", "0.2")
    try:
        batch = json.loads(server.batch_read([{"name": "fixture.get_item"}] * 8))
    finally:
        release.set()
    assert [row["outcome"] for row in batch["results"]] == ["unknown"] * 4 + ["not_started"] * 4
    assert len(gateway) == 4


def test_busy_gateway_refuses_before_dispatch(gateway, monkeypatch):
    monkeypatch.setattr(dispatch, "_CAPACITY", threading.BoundedSemaphore(0))
    result = json.loads(server.invoke_tool("fixture.change_item"))
    assert result["outcome"] == "not_started"
    assert not gateway


@pytest.mark.parametrize("bad", [float("inf"), object(), "\ud800"])
def test_unserializable_result_does_not_repeat_write(gateway, monkeypatch, bad):
    def invoke(*args, **kwargs):
        gateway.append(True)
        return bad

    monkeypatch.setattr(runner, "invoke_operation", invoke)
    result = json.loads(server.invoke_tool("fixture.change_item"))
    assert result["outcome"] == "completed"
    assert len(gateway) == 1


def test_output_budget_applies_after_projection(gateway, monkeypatch):
    monkeypatch.setenv("NEXUS_RUN_CODE_MAX_RESULT_CHARS", "12")
    args = {"value": {"id": 1, "other": "z" * 50}}
    selected = json.loads(server.invoke_tool("fixture.get_item", args, fields=["id"]))
    assert selected == {"success": True, "name": "fixture.get_item", "result": {"id": 1}}
    raw = json.loads(server.invoke_tool("fixture.get_item", args))
    assert raw["outcome"] == "completed" and "output limit" in raw["error"]
