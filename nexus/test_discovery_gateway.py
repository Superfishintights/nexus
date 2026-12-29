"""Exercise discovery through the MCP entrypoints and snippet worker."""

import asyncio
import json

import pytest
from fastmcp import Client

from nexus import runner, server, tool_registry
from nexus.lazy_tools import LazyTools
from nexus.tool_catalog import ToolSpec
from nexus.tool_policy import ToolPolicy


@pytest.fixture
def discovery_catalog():
    entries = [
        ToolSpec("waha.get_messages", "not_imported.waha", "Read messages", "()"),
        ToolSpec("waha.list_sessions", "not_imported.waha", "List sessions", "()"),
        ToolSpec("waha.mark_chat_read", "not_imported.waha", "Mark messages read", "()", tool_class="write"),
        ToolSpec("other.list_sessions", "not_imported.other", "List sessions", "()"),
        ToolSpec("secret.get_token", "not_imported.secret", "Read secret", "()"),
        ToolSpec("legacy_messages", "not_imported.waha", "Read messages", "()", alias_of="waha.get_messages"),
    ]
    return {spec.name: spec for spec in entries}


@pytest.fixture
def gateway(monkeypatch, discovery_catalog):
    policy = ToolPolicy(
        mode="restricted", allowed_namespaces=frozenset({"waha"}),
        denied_classes=frozenset({"write"}),
    )
    monkeypatch.setattr(server, "get_catalog", lambda **kwargs: discovery_catalog)
    monkeypatch.setattr(runner, "get_catalog", lambda **kwargs: discovery_catalog)
    monkeypatch.setattr(tool_registry, "_REGISTRY", {})
    monkeypatch.setattr(server, "get_active_tool_policy", lambda **kw: policy)
    monkeypatch.setattr(server, "get_catalog_diagnostics", lambda: {"warnings": []})
    runner.shutdown_persistent_worker()
    yield policy
    runner.shutdown_persistent_worker()


def invoke(tool, **kwargs):
    # FastMCP versions differ in whether @mcp.tool returns a wrapper.
    function = getattr(tool, "fn", tool)
    return json.loads(function(**kwargs))


def test_gateway_and_snippet_use_same_pages_and_policy(gateway):
    direct = invoke(server.search_tools, namespace="waha", tool_class="read", limit=1)
    worker = invoke(server.run_code, code="""
page = TOOLS.search_page(namespace="waha", tool_class="read", limit=1)
RESULT = {"page": page, "namespaces": TOOLS.namespaces()}
""")
    assert direct["success"] is True
    assert worker["success"] is True
    assert worker["metadata"]["executionModel"] == "subprocess"
    assert worker["metadata"]["toolExecutionModel"] == "host_bridge"
    assert worker["result"]["page"] == {
        key: value for key, value in direct.items() if key not in {"success", "policy"}
    }
    assert direct["totalMatches"] == 2
    assert direct["returnedCount"] == 1
    assert direct["nextOffset"] == 1
    assert worker["result"]["namespaces"] == [
        {"namespace": "waha", "toolCount": 2, "classes": {"read": 2}}
    ]
    second = invoke(server.search_tools, namespace="waha", tool_class="read", limit=1, offset=1)
    assert second["tools"][0]["name"] != direct["tools"][0]["name"]
    assert second["totalMatches"] == 2
    assert second["hasMore"] is False
    assert second["nextOffset"] is None


def test_mcp_namespace_filter_preserves_deployed_whitespace_handling(gateway):
    result = invoke(server.search_tools, namespace=" waha ")
    assert result["totalMatches"] == 2
    assert result["namespace"] == " waha "
    assert all(tool["name"].startswith("waha.") for tool in result["tools"])


def test_mcp_client_can_discover_then_page_inside_run_code(gateway):
    async def exercise():
        async with Client(server.mcp) as client:
            response = await client.call_tool("search_tools", {
                "namespace": "waha", "tool_class": "read", "limit": 1,
            })
            page = json.loads(response.content[0].text)
            assert page["totalMatches"] == 2
            response = await client.call_tool("run_code", {"code": (
                'RESULT = TOOLS.search_page(namespace="waha", tool_class="read", '
                f'limit=1, offset={page["nextOffset"]})'
            )})
            next_page = json.loads(response.content[0].text)
            assert next_page["success"] is True
            assert next_page["result"]["tools"][0]["name"] == "waha.list_sessions"
            assert next_page["result"]["nextOffset"] is None

    asyncio.run(exercise())


@pytest.mark.parametrize("arguments", [{"offset": -1}, {"limit": 0}, {"tool_class": "safe"}])
def test_gateway_invalid_paging_returns_actionable_error(gateway, arguments):
    result = invoke(server.search_tools, **arguments)
    assert result["success"] is False
    assert result["error"] == "Invalid discovery arguments"
    assert next(iter(arguments)) in result["details"]


def test_old_list_api_and_new_page_agree(discovery_catalog):
    tools = LazyTools(discovery_catalog)
    legacy = tools.search("messages", 1, "name", namespace="waha", tool_class="read")
    page = tools.search_page("messages", 1, "name", namespace="waha", tool_class="read")
    assert legacy == page["tools"] == [
        {"name": "waha.get_messages", "module": "not_imported.waha"}
    ]
    assert tools.search("", limit=0) == []


def test_discovery_materializes_only_requested_page(monkeypatch, discovery_catalog):
    import nexus.lazy_tools as lazy_module

    original = lazy_module.spec_to_dict
    converted = []

    def record(spec, **kwargs):
        converted.append(spec.name)
        return original(spec, **kwargs)

    monkeypatch.setattr(lazy_module, "spec_to_dict", record)
    tools = LazyTools(discovery_catalog)
    tools.namespaces()
    assert converted == []
    page = tools.search_page(limit=1)
    assert converted == [page["tools"][0]["name"]]
    assert page["totalMatches"] == 5


def test_compact_page_keeps_policy_order_and_paging_in_both_paths(gateway):
    kwargs = {"namespace": "waha", "limit": 1, "compact": True}
    compact = invoke(server.search_tools, **kwargs)
    full = invoke(server.search_tools, **{**kwargs, "compact": False})
    worker = invoke(server.run_code, code=f"RESULT = TOOLS.search_page(**{kwargs!r})")
    assert compact["detailLevel"] == "compact"
    assert compact["totalMatches"] == full["totalMatches"] == 2
    assert compact["nextOffset"] == full["nextOffset"] == 1
    assert compact["tools"] == [{
        "name": full["tools"][0]["name"], "toolClass": "read", "description": "Read messages",
    }]
    assert worker["result"] == {
        key: value for key, value in compact.items() if key not in {"success", "policy"}
    }
