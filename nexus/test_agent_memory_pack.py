from importlib import import_module
from unittest.mock import Mock

import pytest

from nexus import tool_catalog, tool_registry
from nexus.test_helpers import configure_tool_packages
from nexus.tool_policy import ToolAccessError, ToolPolicy
from nexus.tool_registry import ensure_tool_loaded


@pytest.fixture(scope="module")
def memory_pack():
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(tool_registry, "_REGISTRY", {})
        monkeypatch.setattr(tool_catalog, "_CATALOG", None)
        monkeypatch.setattr(tool_catalog, "_FILE_CACHE", {})
        monkeypatch.setattr(tool_catalog, "_CATALOG_PROBLEMS", ())
        configure_tool_packages(monkeypatch, ("nexus_tools_agent_memory",))
        catalog = tool_catalog.get_catalog(refresh=True)
        module = import_module("nexus_tools_agent_memory.api")
        yield module, catalog


def test_read_policy_blocks_memory_changes(memory_pack):
    _, catalog = memory_pack
    policy = ToolPolicy(mode="restricted", allowed_classes=frozenset({"read"}))
    effects = {
        "get_health": "read",
        "get_ready": "read",
        "list_memories": "read",
        "recall": "read",
        "remember": "write",
        "ingest": "write",
        "correct": "write",
        "forget": "destructive",
    }

    for operation, effect in effects.items():
        name = f"agent_memory.{operation}"
        assert catalog[name].tool_class == effect
        assert ensure_tool_loaded(name).tool_class == effect
        if effect == "read":
            ensure_tool_loaded(name, policy=policy)
        else:
            with pytest.raises(ToolAccessError):
                ensure_tool_loaded(name, policy=policy)

    assert catalog["memorise"].alias_of == "agent_memory.remember"
    assert catalog["memorise"].tool_class == "write"


@pytest.mark.parametrize("operation", ["remember", "ingest", "correct"])
def test_memory_writes_forward_optional_source_provenance(memory_pack, monkeypatch, operation):
    module, _ = memory_pack
    client = Mock()
    client.resolve_profile.return_value = "test"
    monkeypatch.setattr(module, "get_client", lambda: client)

    source = {"uri": "https://example.invalid/doc", "excerpt": "test excerpt"}
    if operation == "correct":
        module.correct(
            "mem_123",
            "new content",
            replacement_source_uri=source["uri"],
            replacement_source_excerpt=source["excerpt"],
            replacement_importance=2.5,
        )
    elif operation == "remember":
        module.remember(
            "content", source_uri=source["uri"], source_excerpt=source["excerpt"], importance=2.5
        )
    else:
        module.ingest("content", source_uri=source["uri"], source_excerpt=source["excerpt"])

    assert client.request.call_args.args == ("POST", f"/v1/memory/{operation}")
    body = client.request.call_args.kwargs["body"]
    payload = body["replacement"] if operation == "correct" else body
    assert payload["source"] == {"kind": "manual", "title": "Nexus", **source}
    if operation != "ingest":
        assert payload["importance"] == 2.5
