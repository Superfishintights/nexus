"""Offline discovery, privilege and dispatch checks for both namespaces."""

from __future__ import annotations

import asyncio
import json

import pytest

from nexus import access, server, tool_catalog
from nexus.tool_registry import ensure_tool_loaded
from nexus_tools_web import config

NAMES = {
    "web.status",
    "web.search",
    "web.read",
    "web.crawl",
    "web.interact",
    "shopping.search",
    "shopping.product",
}


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    monkeypatch.setenv("NEXUS_TOOL_PACKAGES", "nexus_tools_web")
    monkeypatch.setenv("NEXUS_BATCH_READ_TOOLS", "none")
    monkeypatch.setenv("NEXUS_FIRECRAWL_SOCKET", "/does-not-exist/worker.sock")
    monkeypatch.setenv("NEXUS_WEB_PRIVATE_TERMS", "example.hidden,example-internal")
    monkeypatch.delenv("NEXUS_ACCESS_DB", raising=False)
    yield


def test_discovery():
    catalog = tool_catalog.get_catalog(refresh=True)
    assert set(catalog) == NAMES
    assert not tool_catalog.get_catalog_problems()
    for name in NAMES:
        t = ensure_tool_loaded(name)
        assert t.tool_class == ("utility" if name == "web.interact" else "read")
        assert not t.class_inferred
        assert json.loads(server.get_tool(name))["tool"]["batchRead"] is False


def test_scoped_role(monkeypatch):
    user = access.Caller(
        "test", "web-research", "enforce", {"allow_tools": ["web.search"]}
    )
    monkeypatch.setattr(access, "current", lambda: user)
    assert access.status("web.search")["decision"] == "allow"
    assert access.status("web.interact")["decision"] == "deny"
    blocked = json.loads(server.invoke_tool("shopping.product", {"asin": "B000000000"}))
    assert blocked["outcome"] == "not_started" and blocked["decision"] == "deny"


def test_dispatch_and_legacy():
    from nexus_tools_web import api

    assert api.status()["search"]["mode"] == "keyless"
    # The spawned process must not read mounted provider settings or a real worker.
    result = json.loads(
        server.invoke_tool(
            "web.search", {"query": "test@example.org"}, fields=["results"]
        )
    )
    assert result["success"] and result["result"] == {"results": []}
    result = json.loads(
        server.run_code('RESULT=load_tool("web.search")("test@example.org")')
    )
    assert result["success"] and result["result"]["error"]


@pytest.mark.parametrize(
    "name,args",
    [
        ("web.search", {"query": "example-internal pricing"}),
        ("web.search", {"query": "https://example.com/login"}),
        ("web.read", {"url": "https://example.hidden/"}),
        ("web.crawl", {"url": "https://example.org/", "limit": 7}),
        ("web.interact", {"url": "https://example.hidden/"}),
        ("shopping.search", {"query": "test@example.org"}),
        ("shopping.product", {"asin": "bad"}),
    ],
)
def test_invalid_request(name, args):
    value = json.loads(server.invoke_tool(name, args))
    assert value["success"] and value["result"]["error"]


def test_unsupported_paths():
    result = json.loads(server.batch_read([{"name": "web.status"}]))
    assert not result["success"] and result["outcome"] == "not_started"
    if server._scoped_available():
        result = json.loads(
            asyncio.run(
                server.run_scoped(
                    'return await call_tool("web.status", {})', ["web.status"]
                )
            )
        )
        assert not result["success"] and result["calls"] == 0


def test_credentials_require_private_files(tmp_path, monkeypatch):
    monkeypatch.setenv("FIRECRAWL_API_KEY", "wrong")
    monkeypatch.setattr(config, "_DIRECTORY", tmp_path)
    name = "FIRECRAWL_API_KEY"
    path = tmp_path / name.lower()
    assert not config.setting(name)
    path.write_text("fake-key\n")
    path.chmod(0o644)
    assert not config.setting(name)
    path.chmod(0o600)
    assert config.setting(name) == "fake-key"
    path.write_bytes(b"bad\nvalue")
    assert not config.setting(name)
    path.rename(tmp_path / "other")
    path.symlink_to(tmp_path / "other")
    assert not config.setting(name)
    assert not config.setting("../other")
