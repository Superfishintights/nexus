"""Synthetic invariants for request-local Nexus discovery optimizations."""
from dataclasses import replace
import json

import pytest

from nexus import server, tool_catalog as tc
from nexus.tool_policy import ToolPolicy


def spec(name, desc="", **kw):
    return tc.ToolSpec(name, "test.module", desc, "()", **kw)


@pytest.mark.parametrize("query", [
    "!!!", "the", "tickets", "series", "list", "who is watching", "recently played",
    "running", "fetch", "current streams", "WATCH", "movie", "plex", "retry execution",
    "issue status", "que", "task unit", "placeholder", "tea", "éclair 4", "metadata",
])
def test_shortcut_keeps_all_positive_scores_and_order(query):
    rows = [
        spec("jira.unrelated"), spec("tautulli.opaque"), spec("sonarr.opaque"),
        spec("radarr.opaque"), spec("misc.activity"), spec("misc.history"),
        spec("get_state"), spec("misc.get_thing", "the"), spec("misc.queue"),
        spec("misc.hidden", examples=("task", "unit", "placeholder")),
        spec("misc.cup", "TEA"), spec("misc.query", "éclair 4"),
        replace(spec("misc.extra"), module="metadata"),
        *(spec(f"items.track_{i}", "history status") for i in range(91)),
    ]
    catalog = {s.name: s for s in rows}
    weights = {s.name: tc.score_spec(s, query.strip().lower()) for s in rows}
    expected = sorted((n for n, value in weights.items() if value > 0),
                      key=lambda n: (-weights[n], n))
    collected = []
    while True:
        page = tc.search_specs_page(rows, query, catalog=catalog, limit=9, offset=len(collected))
        assert page.total_matches == len(expected)
        collected.extend(s.name for s in page.specs)
        if not page.has_more:
            assert page.next_offset is None
            break
        assert page.next_offset == len(collected)
    assert collected == expected


def test_gateway_uses_fresh_policy_and_keeps_duplicate_semantics(monkeypatch):
    rows = [
        spec("jobs.get_queue", tool_class="write"), spec("jobs.get_get_queue"),
        spec("jobs.get_status"), spec("jobs.get_retry", class_inferred=True),
        spec("jobs.legacy", alias_of="jobs.get_status"), spec("other.get_status"),
        spec("extra.get_status"), spec("fourth.get_status"),
    ]
    catalog = {s.name: s for s in rows}
    monkeypatch.setattr(server, "get_catalog", lambda **kw: catalog)
    monkeypatch.setattr(server, "get_catalog_diagnostics", lambda: {"warnings": []})
    current = ToolPolicy()
    monkeypatch.setattr(server, "get_active_tool_policy", lambda **kw: current)

    def names():
        result = json.loads(server.search_tools(namespace=" jobs ", tool_class="read", compact=True))
        assert result["namespace"] == " jobs "
        return [row["name"] for row in result["tools"]]

    def detail(name):
        return json.loads(server.get_tool(name))

    assert names() == ["jobs.get_retry", "jobs.get_status"]
    assert detail("jobs.legacy")["tool"]["aliasOf"] == "jobs.get_status"
    current = ToolPolicy(name="same", mode="restricted",
                         allowed_tools=frozenset(s.name for s in rows[:6]),
                         allowed_namespaces=frozenset({"jobs"}), allowed_classes=frozenset({"read"}),
                         denied_tools=frozenset({"jobs.get_status"}))
    # The denied write cannot suppress a visible read. The inferred read is
    # ineligible for a class-constrained grant even with its name on the list.
    assert names() == ["jobs.get_get_queue"]
    for name in ("jobs.legacy", "jobs.get_status", "jobs.get_queue", "other.get_status", "jobs.get_retry"):
        assert detail(name)["success"] is False
    current = ToolPolicy(name="same", mode="restricted", allowed_tools=frozenset({"jobs.get_status"}))
    assert names() == ["jobs.get_status"]
    old = catalog["jobs.get_status"]
    catalog[old.name] = replace(old, description="new definition")
    assert detail(old.name)["tool"]["description"] == "new definition"
    current = replace(current, denied_namespaces=frozenset({"jobs"}))
    assert not names()
    assert detail(old.name)["success"] is False


def test_one_query_analysis_and_bounded_detail_copy(monkeypatch):
    rows = [spec(f"jobs.step_{i}", "inspect queue") for i in range(128)]
    rows.append(spec("other.inspect", "inspect queue"))
    catalog = {s.name: s for s in rows}
    monkeypatch.setattr(server, "get_catalog", lambda **kw: catalog)
    monkeypatch.setattr(server, "get_catalog_diagnostics", lambda: {"warnings": []})
    caller = ToolPolicy(mode="restricted", allowed_tools=frozenset({"jobs.step_2", "other.inspect"}))
    monkeypatch.setattr(server, "get_active_tool_policy", lambda **kw: caller)
    original = server.LazyTools
    input_sizes = []

    def build(view, **kwargs):
        input_sizes.append(len(view))
        return original(view, **kwargs)

    analyze = tc._expanded_query_weights
    analyses = []

    def count(query):
        analyses.append(query)
        return analyze(query)

    monkeypatch.setattr(server, "LazyTools", build)
    monkeypatch.setattr(tc, "_expanded_query_weights", count)
    assert json.loads(server.get_tool("jobs.step_2"))["success"]
    assert json.loads(server.search_tools("inspect"))["totalMatches"] == 2
    caller = ToolPolicy()
    assert json.loads(server.search_tools("queue", namespace=" other "))["totalMatches"] == 1
    assert json.loads(server.search_tools("queue", limit=1))["totalMatches"] == 129
    assert input_sizes == [1, 2, 1, 129]
    assert analyses == ["inspect", "queue", "queue"]
