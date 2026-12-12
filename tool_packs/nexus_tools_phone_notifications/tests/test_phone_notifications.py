"""Bounded read client and literal discovery checks. Synthetic data only."""
import json
from pathlib import Path
import sys
import urllib.error
import urllib.request

import pytest

PACK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACK))
sys.path.insert(0, str(PACK.parents[1]))
from nexus_tools_phone_notifications import api, client

ITEM = "d46ec748-cf11-5f26-a1ea-e80315daef58"


class Response:
    def __init__(self, body): self.body = body
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def read(self, limit): return self.body[:limit]


@pytest.fixture
def wire(monkeypatch):
    state = {"calls": [], "result": {"items": [], "next_cursor": 0, "has_more": False}}
    class Opener:
        def open(self, req, timeout):
            state["calls"].append(req)
            return Response(json.dumps(state["result"]).encode())
    monkeypatch.setattr(client.urllib.request, "build_opener", lambda *a: Opener())
    instance = client.PhoneNotificationsClient("http://127.0.0.1:8013", "synthetic")
    return instance, state


def test_all_three_fixed_get_routes_and_filters(wire):
    instance, state = wire
    instance.get_status()
    instance.list_items(cursor=0, limit=20, installation_id=ITEM, active=False, coverage_state="gap")
    instance.get_item(ITEM)
    assert [r.get_method() for r in state["calls"]] == ["GET"] * 3
    assert [r.full_url for r in state["calls"]] == [
        "http://127.0.0.1:8013/v1/phone-notifications/status",
        "http://127.0.0.1:8013/v1/phone-notifications/items?cursor=0&limit=20&installation_id=" + ITEM + "&active=false&coverage_state=gap",
        "http://127.0.0.1:8013/v1/phone-notifications/items/" + ITEM]
    assert all(r.get_header("Authorization") == "Bearer synthetic" for r in state["calls"])


@pytest.mark.parametrize("kwargs", [{"cursor": -1}, {"cursor": True}, {"limit": 0}, {"limit": 101}, {"limit": True},
    {"active": "true"}, {"installation_id": "../secret"}, {"coverage_state": "all"}])
def test_invalid_page_arguments_make_no_request(wire, kwargs):
    instance, state = wire
    with pytest.raises(ValueError):
        instance.list_items(**kwargs)
    assert not state["calls"]


def test_exact_id_rejects_path_or_query_injection(wire):
    instance, state = wire
    with pytest.raises(ValueError):
        instance.get_item("../status?secret=x")
    assert not state["calls"]


@pytest.mark.parametrize("result", [{"items": [1, 2], "next_cursor": 2, "has_more": False},
    {"items": [], "next_cursor": -1, "has_more": False}, {"items": [], "next_cursor": 0, "has_more": 0}])
def test_oversized_or_invalid_page_rejected(wire, result):
    instance, state = wire
    state["result"] = result
    with pytest.raises(RuntimeError):
        instance.list_items(limit=1)


def test_response_byte_bound(wire):
    instance, state = wire
    state["result"] = {"text": "x" * (client.MAX_RESPONSE_BYTES + 1)}
    with pytest.raises(RuntimeError, match="bounded"):
        instance.get_status()


def test_redirect_refused_without_forwarding_token():
    req = urllib.request.Request("http://127.0.0.1")
    with pytest.raises(urllib.error.HTTPError):
        client._NoRedirects().redirect_request(req, None, 302, "redirect", {}, "https://example.com")


@pytest.mark.parametrize("url", ["https://example.com", "http://8.8.8.8", "http://127.0.0.1/path", "http://user@127.0.0.1", "http://127.0.0.1/?token=x"])
def test_origin_must_be_private_and_unambiguous(url):
    with pytest.raises(ValueError):
        client.PhoneNotificationsClient(url, "synthetic")


def test_separate_private_token_file_required(tmp_path, monkeypatch):
    token = tmp_path / "read.token"
    token.write_text("synthetic")
    token.chmod(0o600)
    monkeypatch.setenv("PHONE_NOTIFICATIONS_URL", "http://127.0.0.1")
    monkeypatch.setenv("PHONE_NOTIFICATIONS_READ_TOKEN_FILE", str(token))
    assert client.get_client().token == "synthetic"
    token.chmod(0o644)
    with pytest.raises(ValueError, match="private"):
        client.get_client()


def test_phone_and_alert_tools_discover_with_literal_metadata():
    import os
    import subprocess
    env = dict(os.environ)
    env["NEXUS_TOOL_PACKAGES"] = "nexus_tools_phone_notifications,nexus_tools_waha"
    env["PYTHONPATH"] = str(PACK) + os.pathsep + str(PACK.parent / "nexus_tools_waha") + os.pathsep + str(PACK.parents[1])
    code = """
from nexus.tool_catalog import get_catalog
catalog = get_catalog(refresh=True)
phone = {name for name in catalog if name.startswith('phone_notifications.')}
assert phone == {'phone_notifications.get_status', 'phone_notifications.list_items', 'phone_notifications.get_item'}
assert 'waha.send_owner_alert' in catalog
assert 'waha.get_owner_alert_receipt' in catalog
assert 'waha.send_owner_reply' in catalog
"""
    subprocess.run([sys.executable, "-c", code], env=env, check=True, capture_output=True, text=True)
