import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from nexus import access
from nexus_tools_web import route, meter, browser, crawl


@pytest.fixture
def routes(monkeypatch):
    monkeypatch.setattr(access, "status", lambda *args: {"decision": "allow"})
    local, remote = Mock(), Mock(return_value={"provider": "browserbase", "ok": True})
    monkeypatch.setattr(crawl, "read", local)
    monkeypatch.setattr(browser, "interact", remote)
    return local, remote


def test_route(routes):
    local, remote = routes
    url = "https://example.org/"
    local.return_value = {
        "provider": "firecrawl-local",
        "ok": True,
        "markdown": "Price £19",
    }
    assert route.retrieve(url, "auto")["text"] == "Price £19"
    local.return_value = {"ok": False, "error": "blocked"}
    assert not route.retrieve(url, "auto")["ok"]
    assert not route.retrieve(url, "never")["ok"]
    remote.assert_not_called()
    local.return_value = {"ok": True, "markdown": "Please enable JavaScript"}
    assert route.retrieve(url, "auto")["provider"] == "browserbase"
    remote.assert_called_once_with(url)
    local.reset_mock()
    route.retrieve(url, "render")
    assert remote.call_count == 2
    local.assert_not_called()


def test_boundary(routes, monkeypatch):
    local, remote = routes
    for path in ("orders", "invite", "reset", "checkout"):
        assert not route.retrieve("https://example.org/" + path, "auto")["ok"]
    monkeypatch.setattr(access, "status", lambda *args: {"decision": "deny"})
    assert not route.retrieve("https://example.org/", "auto")["ok"]
    local.assert_not_called()
    remote.assert_not_called()


def test_activity(tmp_path, monkeypatch):
    monkeypatch.setattr(meter, "ROOT", tmp_path)
    monkeypatch.delenv("NEXUS_WEB_SOURCE", raising=False)
    monkeypatch.setattr(access, "current", lambda: SimpleNamespace(name="reader"))
    meter.event("exa")
    monkeypatch.setattr(access, "current", lambda: None)
    meter.event("firecrawl")
    monkeypatch.setenv("NEXUS_WEB_SOURCE", "worker")
    meter.event("browserbase", 60)
    with sqlite3.connect(tmp_path / "activity.sqlite") as db:
        assert db.execute(
            "select agent,route,units from usage order by rowid"
        ).fetchall() == [
            ("reader", "exa", 1),
            ("local", "firecrawl", 1),
            ("worker", "browserbase", 60),
        ]
    monkeypatch.setattr(meter, "ROOT", tmp_path / "none")
    meter.event("exa")


def test_worker_label_and_permission(monkeypatch):
    from nexus import runner

    monkeypatch.setenv("NEXUS_TOOL_PACKAGES", "nexus_tools_web")
    runner.get_catalog(refresh=True)
    captured = []

    def capture(*args, **kwargs):
        captured.append(kwargs["env"].get("NEXUS_WEB_SOURCE"))
        raise LookupError()

    monkeypatch.setattr(runner.subprocess, "Popen", capture)
    monkeypatch.setattr(
        access,
        "current",
        lambda: access.Caller(
            "reader", "research", "enforce", {"allow_tools": ["web.interact"]}
        ),
    )
    with pytest.raises(access.Blocked):
        runner._invoke_tool_with_deadline(
            "web.interact",
            "nexus_tools_web.api",
            (),
            {"url": "https://example.org/"},
            timeout_seconds=3,
        )
    assert not captured
    with pytest.raises(LookupError):
        runner._invoke_tool_with_deadline(
            "web.search", "nexus_tools_web.api", (), {}, timeout_seconds=3
        )
    assert captured == ["reader"]


def test_private_terms_from_settings_file(monkeypatch, tmp_path):
    from nexus_tools_web import search, shopping

    settings = tmp_path / "fixture.env"
    settings.write_text("NEXUS_WEB_PRIVATE_TERMS=fixture-hidden\n")
    monkeypatch.setenv("NEXUS_ENV_FILE", str(settings))
    # A filtered request must stop before opening a socket or looking for credentials.
    monkeypatch.setattr(search, "_post", lambda *args: pytest.fail("unexpected search"))
    monkeypatch.setattr(
        shopping, "_run", lambda *args: pytest.fail("unexpected shopping")
    )
    monkeypatch.setattr(
        browser._hosted, "key", lambda *args: pytest.fail("unexpected key lookup")
    )
    monkeypatch.setattr(
        crawl.socket, "socket", lambda *args: pytest.fail("unexpected socket")
    )
    assert search.search("fixture-hidden topic")["provider"] is None
    assert not shopping.search("fixture-hidden product")["ok"]
    assert not browser.interact("https://fixture-hidden.example.org/")["ok"]
    assert not crawl.read("https://fixture-hidden.example.org/")["ok"]
