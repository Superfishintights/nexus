"""Exercise the owner alert transport with synthetic WAHA reads."""
import copy
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit

import pytest

PACK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACK))
sys.path.insert(0, str(PACK.parents[1]))
from nexus_tools_waha import client, owner_alert_client

OWNER = "447700900123@c.us"
BOT = "447700900456@c.us"


class Response:
    def __init__(self, value):
        self.value = value
        self.headers = {"Content-Type": "application/json"}
        self.status = 200
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def read(self, *args): return json.dumps(self.value).encode()


@pytest.fixture
def transport(tmp_path, monkeypatch):
    monkeypatch.setenv("WAHA_OWNER_SENDER_SESSION", "notify_team")
    tmp_path.chmod(0o700)
    key = tmp_path / "key"
    key.write_text("synthetic")
    key.chmod(0o600)
    token_file = tmp_path / "intent-token"
    token_file.write_text("synthetic-intent-token")
    token_file.chmod(0o600)
    routes = tmp_path / "routes.json"
    routes.write_text(json.dumps({"notify_team": {"api_key_file": str(key), "base_url": "http://sender.test",
        "backend_session": "default", "expected_me_id": BOT, "read_only": True}}))
    cfg = {"owner_chat_id": OWNER, "owner_sender_id": OWNER, "owner_account_id": OWNER,
        "sender_account_id": BOT, "policy_version": "example-policy-v1", "ledger_path": str(tmp_path / "ledger.sqlite"),
        "intent_base_url": "http://127.0.0.1:8080", "intent_token_file": str(token_file)}
    path = tmp_path / "alerts.json"
    path.write_text(json.dumps(cfg))
    path.chmod(0o600)
    for name, value in {"WAHA_API_KEY": "fake", "WAHA_URL": "http://primary.test",
        "WAHA_SESSION_CREDENTIALS_FILE": str(routes), "WAHA_OWNER_ALERT_ENABLED": "true",
        "WAHA_OWNER_ALERT_CONFIG_FILE": str(path)}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(client, "_session_clients", {})
    state = {"owner": OWNER, "bot": BOT, "status": "WORKING", "outgoing": "true_" + OWNER + "_ALERT", "calls": []}
    def open_request(self, req):
        url = urlsplit(req.full_url)
        body = json.loads(req.data) if req.data else None
        state["calls"].append((url.hostname, req.get_method(), url.path, body))
        if url.path.endswith("/me"):
            return Response({"id": state["owner"] if url.hostname == "primary.test" else state["bot"]})
        if url.path == "/api/sessions/default":
            return Response({"name": "default", "status": state["status"], "me": {"id": state["bot"]}})
        if url.path == "/api/sendText":
            assert url.hostname == "sender.test"
            return Response({"id": state["outgoing"]})
        raise AssertionError("unexpected request")
    monkeypatch.setattr(client._OwnerReplyReadClient, "_open", open_request)
    monkeypatch.setattr(client._OwnerReplyPrimaryClient, "_open", open_request)
    return owner_alert_client.get_owner_alert_client("notify_team").transport, state, path


def test_fixed_owner_backend_and_no_fabricated_origin(transport):
    wire, state, _ = transport
    wire.submit_text("synthetic body")
    posts = [v for v in state["calls"] if v[1] == "POST"]
    assert posts == [("sender.test", "POST", "/api/sendText", {
        "session": "default", "chatId": OWNER, "text": "synthetic body", "linkPreview": False})]
    assert len([v for v in state["calls"] if v[2].endswith("/me")]) == 2


@pytest.mark.parametrize("field,value", [("owner", BOT), ("bot", OWNER), ("status", "STOPPED")])
def test_live_account_or_working_mismatch_prevents_post(transport, field, value):
    wire, state, _ = transport
    state[field] = value
    with pytest.raises((ValueError, RuntimeError)):
        wire.submit_text("synthetic")
    assert not any(v[1] == "POST" for v in state["calls"])


def test_other_chat_receipt_is_not_success(transport):
    wire, state, _ = transport
    state["outgoing"] = "true_" + BOT + "_ALERT"
    with pytest.raises(ValueError, match="configured-owner"):
        wire.submit_text("synthetic")


def test_gate_off_receipts_do_not_require_transport(transport, monkeypatch):
    _, state, path = transport
    monkeypatch.setenv("WAHA_OWNER_ALERT_ENABLED", "false")
    monkeypatch.setattr(owner_alert_client, "get_client", lambda *a: (_ for _ in ()).throw(AssertionError("no WAHA reads")))
    service = owner_alert_client.get_owner_alert_client("notify_team")
    assert service.receipt("unknown")["status"] == "not_found"
    assert service.send("a", "r")["status"] == "disabled"
    assert state["calls"] == []


@pytest.mark.parametrize("url", ["https://example.com", "https://192.0.2.1", "http://127.0.0.1/path", "http://user@127.0.0.1", "http://127.0.0.1/?token=x"])
def test_private_intent_source_rejects_external_or_ambiguous_origin(url):
    with pytest.raises(ValueError):
        owner_alert_client.AlertIntentSource(url, "fake")


def test_private_intent_fetch_fixed_path_bearer_and_bound(monkeypatch):
    requests = []
    class Opener:
        def open(self, request, timeout):
            requests.append(request)
            return Response({"alert_id": "a"})
    monkeypatch.setattr(owner_alert_client.urllib.request, "build_opener", lambda *a: Opener())
    result = owner_alert_client.AlertIntentSource("http://127.0.0.1", "synthetic-token").fetch("alert:1")
    assert result == {"alert_id": "a"}
    assert requests[0].full_url == "http://127.0.0.1/v1/private/owner-alert-intents/alert%3A1"
    assert requests[0].get_header("Authorization") == "Bearer synthetic-token"
    assert requests[0].get_method() == "GET"


def test_intent_redirect_handler_refuses():
    import urllib.request
    import urllib.error
    req = urllib.request.Request("http://127.0.0.1")
    with pytest.raises(urllib.error.HTTPError):
        owner_alert_client._NoIntentRedirects().redirect_request(req, None, 302, "redirect", {}, "https://example.com")


def test_final_guard_runs_after_live_identity_reads_before_post(transport):
    wire, state, _ = transport
    def stop():
        assert len([v for v in state["calls"] if v[2].endswith("/me")]) == 2
        raise ValueError("expired after identity reads")
    with pytest.raises(ValueError, match="expired"):
        wire.submit_text("synthetic", before_submit=stop)
    assert not any(v[1] == "POST" for v in state["calls"])


def test_private_eligibility_false_is_fail_closed(monkeypatch):
    requests = []
    class Opener:
        def open(self, request, timeout):
            requests.append(request)
            return Response({"eligible": False, "reason": "stale_source"})
    monkeypatch.setattr(owner_alert_client.urllib.request, "build_opener", lambda *a: Opener())
    with pytest.raises(ValueError, match="no longer eligible"):
        owner_alert_client.AlertIntentSource("http://127.0.0.1", "fake").verify_eligibility("a")
    assert requests[0].full_url.endswith("/owner-alert-intents/a/eligibility")


def test_previous_sender_field_is_bound_to_the_explicit_session(transport, monkeypatch):
    _, _, path = transport
    monkeypatch.setenv("WAHA_OWNER_ALERT_ENABLED", "false")
    config = json.loads(path.read_bytes())
    config["notify_team_account_id"] = config.pop("sender_account_id")
    path.write_text(json.dumps(config))
    service = owner_alert_client.get_owner_alert_client("notify_team")
    assert service.sender_field == "notify_team_account_id" and service.sender_account_id == BOT
    assert not service.enabled
    config["sender_account_id"] = BOT
    path.write_text(json.dumps(config))
    with pytest.raises(ValueError):
        owner_alert_client.get_owner_alert_client("notify_team")
    del config["sender_account_id"]
    config["other_account_id"] = config.pop("notify_team_account_id")
    path.write_text(json.dumps(config))
    with pytest.raises(ValueError):
        owner_alert_client.get_owner_alert_client("notify_team")
