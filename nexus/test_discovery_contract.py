"""End-to-end discovery and dispatch checks using only synthetic operations."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json

import pytest

from nexus import access, runner, server, tool_catalog as tc, tool_policy
from nexus.tool_policy import ToolPolicy


def read(name, description="Inspect delivery status.", **kwargs):
    return tc.ToolSpec(name, "nexus_tools_warehouse.api", description, "(order_id: int)", **kwargs)


@pytest.fixture
def fixture(monkeypatch):
    catalog = {s.name: s for s in (
        read("warehouse.status"), read("warehouse.ship_order", class_inferred=True),
        read("warehouse.legacy", alias_of="warehouse.status"),
        read("warehouse.create_order", tool_class="write"),
        read("reports.status"), read("sonarr.list_season_releases"),
    )}
    calls = []
    monkeypatch.setattr(server, "get_catalog", lambda **kw: catalog)
    monkeypatch.setattr(server, "get_catalog_diagnostics", lambda: {"warnings": []})
    monkeypatch.setattr(tc, "get_catalog", lambda **kw: catalog)
    monkeypatch.setattr(access.access_log, "event", lambda *a, **kw: None)
    monkeypatch.setattr(access, "current", lambda: None)
    monkeypatch.setattr(tool_policy, "server_policy", ToolPolicy)
    monkeypatch.setenv("NEXUS_BATCH_READ_TOOLS", "warehouse.status,warehouse.ship_order")

    def provider(spec, args, kwargs, *rest):
        calls.append(spec.name)
        return {"order_id": kwargs["order_id"], "status": "ready"}

    monkeypatch.setattr(runner, "_invoke_authorized", provider)
    return catalog, calls


def test_call_contract_and_eligibility(fixture):
    _, calls = fixture
    result = json.loads(server.search_tools("warehouse.status", detail_level="callable", compact=True))
    assert result["detailLevel"] == "callable"
    entry = result["tools"][0]
    assert entry == {
        "name": "warehouse.status", "signature": "(order_id: int)", "toolClass": "read",
        "description": "Inspect delivery status.", "batchRead": True,
    }
    assert json.loads(server.search_tools("warehouse.status"))["tools"][0]["batchRead"]
    assert not calls
    reply = json.loads(server.batch_read([{"name": entry["name"], "arguments": {"order_id": 13}}]))
    assert reply["results"][0]["result"]["order_id"] == 13
    assert calls == ["warehouse.status"]


def test_inferred_action_is_labelled_and_never_granted_by_guess(fixture, monkeypatch):
    _, calls = fixture
    name = "warehouse.ship_order"
    for level in ("callable", "summary", "full"):
        row = json.loads(server.search_tools(name, detail_level=level))["tools"][0]
        assert row["name"] == name and row["classInferred"] and not row["batchRead"]
    monkeypatch.setattr(access, "current", lambda: access.Caller(
        "operator", "limited", "enforce", {"allow_classes": ["read"]},
    ))
    assert name not in {r["name"] for r in json.loads(server.search_tools(name))["tools"]}
    assert json.loads(server.invoke_tool(name))["outcome"] == "not_started"
    assert not calls


def test_refresh_cannot_broaden_named_grant(fixture, monkeypatch):
    catalog, calls = fixture
    name = "warehouse.status"
    old = {name: catalog[name]}
    changed = {name: replace(old[name], tool_class="write")}
    # The old global cache is stale. Only the new snapshot may determine the
    # intersection of a server read restriction with an explicit caller grant.
    monkeypatch.setattr(tc, "get_catalog", lambda **kw: old)
    monkeypatch.setattr(server, "get_catalog", lambda **kw: changed)
    monkeypatch.setattr(access, "current", lambda: access.Caller(
        "operator", "limited", "enforce", {"allow_tools": [name]},
    ))
    monkeypatch.setattr(tool_policy, "server_policy", lambda: ToolPolicy(
        mode="restricted", allowed_classes=frozenset({"read"}),
    ))
    assert not json.loads(server.get_tool(name))["success"]
    assert json.loads(server.search_tools())["tools"] == []
    assert json.loads(server.list_tool_namespaces())["namespaces"] == []
    assert json.loads(server.invoke_tool(name, {"order_id": 4}))["outcome"] == "not_started"
    assert not calls


@pytest.mark.parametrize("batch", [True, False])
def test_reject_changed_route_while_queued(fixture, monkeypatch, batch):
    catalog, calls = fixture
    name = "warehouse.status"
    changed = {name: replace(catalog[name], module="replacement.api")}
    monkeypatch.setattr(server, "get_catalog", lambda *, refresh: catalog if refresh else changed)
    call = {"name": name, "arguments": {"order_id": 7}}
    row = (json.loads(server.batch_read([call]))["results"][0] if batch
           else json.loads(server.invoke_tool(**call)))
    assert row["outcome"] == "not_started" and not calls


def test_no_cross_caller_cache_or_metadata_reuse(fixture):
    catalog, _ = fixture
    original = tuple(catalog.values())
    def check(i):
        row = replace(original[i % len(original)], name=f"demo.op_{i % 9}", description=f"Reading {i}")
        candidates = {**catalog, row.name: row}
        policy = ToolPolicy(name="same", mode="restricted", allowed_tools=frozenset({row.name}))
        page = tc.search_specs_page(candidates.values(), "reading", policy=policy, catalog=candidates)
        assert page.specs == (() if row.alias_of else (row,))
        assert not page.has_more
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(check, range(240)))


def test_metadata_tail_and_literal_partial_names():
    rows = [read("service.quota", ""), read("service.inspect", "quota notes"),
            read("service.other", "x" * 420 + " uncommonterm"),
            replace(read("service.legacy"), module="legacy_accounting.api")]
    assert {s.name for s in tc.search_specs(rows, "quot")} >= {"service.quota"}
    assert tc.search_specs(rows, "uncommonterm")[0].name == "service.other"
    assert tc.search_specs(rows, "legacy_accounting")[0].name == "service.legacy"


def test_mirrors_are_available_on_later_pages():
    names = ["reports.status", "audit.status", "archive.status", "warehouse.status"]
    rows = [read(n) for n in names] + [read("other.order_status")]
    result = tc.search_specs_page(rows, "status", limit=2)
    assert result.total_matches == 5 and result.next_offset == 2
    assert "other.order_status" in [s.name for s in result.specs]
    later = tc.search_specs_page(rows, "status", limit=3, offset=2)
    assert later.next_offset is None and set(result.specs + later.specs) == set(rows)
    assert tc.search_specs(rows, "audit.status")[0].name == "audit.status"


@pytest.mark.parametrize("control", ["next", "nextOffset", "nextPage", "nextCursor", "nextPageToken"])
def test_page_selection_keeps_requested_fields_and_warns_about_omissions(fixture, monkeypatch, control):
    def page(*args):
        return {"rows": [{"id": 7, "secret": "hidden"}], control: "continuation",
                "ok": False, "errors": ["private"], "partial": True}
    monkeypatch.setattr(runner, "_invoke_authorized", page)
    for keys in (["id"], ["id", control], ["id", control, "ok"]):
        raw = server.invoke_tool("warehouse.status", fields=keys)
        data = json.loads(raw)
        assert "hidden" not in raw and "private" not in raw
        assert data["result"]["rows"] == [{"id": 7}]
        assert (control in data["result"]) == (control in keys)
        assert ("continuation" in raw) == (control in keys)
        assert (control in data["omittedPageFields"]) == (control not in keys)
        assert "partial" in data["omittedPageFields"]
        assert data["providerFailure"] and "errors" in data["omittedOutcomeFields"]


@pytest.mark.parametrize("timeout", [False, True])
def test_no_ambiguous_replay(fixture, monkeypatch, timeout):
    _, calls = fixture
    name = "sonarr.list_season_releases" if timeout else "warehouse.create_order"
    def uncertain(spec, *args):
        calls.append(spec.name)
        if timeout:
            raise runner.RunnerExecutionError(runner.RunnerErrorDetails(
                error_type="ExecutionTimeout", message="private", timed_out=True,
            ))
        raise KeyError("private")
    monkeypatch.setattr(runner, "_invoke_authorized", uncertain)
    raw = server.invoke_tool(name, {"order_id": 7})
    data = json.loads(raw)
    assert "private" not in raw and data["outcome"] == "unknown" and calls == [name]
    if timeout:
        assert "Do not repeat" in data["advice"]
        assert "sequential" in json.loads(server.get_tool(name))["tool"]["advice"]
        assert "sequential" in json.loads(server.search_tools(name, detail_level="callable"))["tools"][0]["advice"]


@pytest.mark.parametrize("collection", ["bookmarks", "pages"])
def test_named_collections_keep_rows_and_page_boundaries(fixture, monkeypatch, collection):
    def page(*args):
        return {collection: [{"id": 12, "body": "private"}], "nextCursor": "advance"}

    monkeypatch.setattr(runner, "_invoke_authorized", page)
    for fields in (["id"], ["id", "nextCursor"]):
        data = json.loads(server.invoke_tool("warehouse.status", fields=fields))
        assert data["success"]
        assert data["result"][collection] == [{"id": 12}]
        if "nextCursor" in fields:
            assert data["result"]["nextCursor"] == "advance"
        else:
            assert "nextCursor" not in data["result"]
            assert "nextCursor" in data["omittedPageFields"]
