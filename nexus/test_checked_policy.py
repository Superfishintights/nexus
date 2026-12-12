"""Checks shared by static discovery, loaded tools and parallel reads."""

from dataclasses import replace

import pytest

from nexus import tool_catalog as catalog
from nexus.tool_policy import (
    ToolPolicy, get_active_tool_policy, is_batch_read, policy_from_preset,
)


def test_restricted_presets_intersect_grants(monkeypatch):
    monkeypatch.setenv("NEXUS_TOOL_PACKAGES", ",".join(
        "nexus_tools_" + name for name in ("sonarr", "radarr", "tautulli", "n8n")
    ))
    tools = catalog.get_catalog(refresh=True)
    reads = policy_from_preset("plex-readonly")
    edits = policy_from_preset("plex-safe-write")
    work = policy_from_preset("work-n8n")

    def visible(policy):
        return set(catalog.filter_catalog(tools, policy=policy, allow_aliases=False))

    media = visible(reads)
    assert {"sonarr.get_series", "radarr.get_movie", "tautulli.get_activity"} <= media
    assert all(tools[name].tool_class == "read" for name in media)
    assert media < visible(edits)
    assert {"sonarr.create_series", "radarr.create_movie"} <= visible(edits)
    assert not {"tautulli.call", "radarr.delete_movie_by_id", "sonarr.create_command"} & visible(edits)
    assert {"n8n.get_workflows", "n8n.create_tag"} <= visible(work)
    assert "n8n.delete_workflow" not in visible(work)
    assert not visible(work) & visible(edits)
    assert all(name.startswith("n8n.") for name in visible(work))
    for policy in (reads, edits, work):
        assert all(name.partition(".")[0] in policy.allowed_namespaces for name in visible(policy))
    assert set(catalog.filter_catalog(
        tools, policy=policy_from_preset("personal-admin"), allow_aliases=True,
    )) == set(tools)


def test_declared_utility_and_exact_intersection():
    tool = catalog.ToolSpec("demo.convert", "demo", "Convert", "()", tool_class="utility")
    other = replace(tool, name="demo.transform")
    grant = ToolPolicy(mode="restricted", allowed_namespaces=frozenset({"demo"}),
                       allowed_classes=frozenset({"utility"}), allowed_tools=frozenset({tool.name}))
    page = catalog.search_specs_page([tool, other], policy=grant, tool_class="utility")
    assert page.specs == (tool,)
    for blocked in (replace(grant, allowed_namespaces=frozenset({"other"})),
                    replace(grant, allowed_classes=frozenset({"read"})),
                    replace(grant, denied_classes=frozenset({"utility"}))):
        assert not catalog.search_specs_page([tool], policy=blocked).specs


def test_batch_effect_name_and_allowlist_must_all_match(monkeypatch):
    monkeypatch.setenv("NEXUS_ENV_FILE", "/dev/null")
    monkeypatch.delenv("NEXUS_BATCH_READ_TOOLS", raising=False)
    status = catalog.ToolSpec("sonarr.get_system_status", "sonarr", "", "()", class_inferred=True)
    fixture = catalog.ToolSpec("fixture.get_item", "fixture", "", "()")
    assert is_batch_read(status.name, status)
    assert not is_batch_read(fixture.name, fixture)
    monkeypatch.setenv("NEXUS_BATCH_READ_TOOLS", "fixture.get_item,fixture.*")
    assert not is_batch_read(status.name, status)
    assert is_batch_read(fixture.name, fixture)
    assert not is_batch_read(fixture.name, status)
    assert not is_batch_read(fixture.name, replace(fixture, class_inferred=True))
    assert not is_batch_read(fixture.name, replace(fixture, tool_class="write"))
    assert not is_batch_read(fixture.name, replace(fixture, alias_of=status.name))
    assert not is_batch_read("fixture.other", replace(fixture, name="fixture.other"))


def test_invalid_mode_cannot_open_access(monkeypatch):
    monkeypatch.setenv("NEXUS_ENV_FILE", "/dev/null")
    monkeypatch.delenv("NEXUS_TOOL_POLICY_PRESET", raising=False)
    monkeypatch.setenv("NEXUS_TOOL_POLICY_MODE", "restrcted")
    with pytest.raises(ValueError, match="policy mode"):
        get_active_tool_policy()
