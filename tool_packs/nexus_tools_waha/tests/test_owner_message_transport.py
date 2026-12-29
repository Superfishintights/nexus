"""Synthetic private configuration, account verification and fixed-destination tests."""
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit

import pytest

PACK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACK))
sys.path.insert(0, str(PACK.parents[1]))
from nexus_tools_waha import client, owner_message_client, owner_messages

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
def configured(tmp_path, monkeypatch):
    monkeypatch.setenv("WAHA_OWNER_SENDER_SESSION", "notify_team")
    tmp_path.chmod(0o700)
    key = tmp_path / "key"
    key.write_text("synthetic")
    key.chmod(0o600)
    routes = tmp_path / "routes.json"
    routes.write_text(json.dumps({"notify_team": {"api_key_file": str(key), "base_url": "http://sender.test",
        "backend_session": "default", "expected_me_id": BOT, "read_only": True}}))
    config = {"owner_account_id": OWNER, "sender_account_id": BOT, "ledger_path": str(tmp_path / "messages.sqlite")}
    path = tmp_path / "messages.json"
    path.write_text(json.dumps(config))
    path.chmod(0o600)
    for name, value in {"WAHA_API_KEY": "fake", "WAHA_URL": "http://primary.test",
        "WAHA_SESSION_CREDENTIALS_FILE": str(routes), "WAHA_OWNER_MESSAGE_ENABLED": "true",
        "WAHA_OWNER_MESSAGE_CONFIG_FILE": str(path)}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(client, "_session_clients", {})
    state = {"owner": OWNER, "bot": BOT, "status": "WORKING", "outgoing": "true_" + OWNER + "_OWNER1", "calls": []}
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
    return config, path, routes, state


def test_send_uses_fixed_owner_backend_and_two_rounds_of_account_guards(configured):
    _, _, _, state = configured
    result = owner_messages.send_owner_message("Synthetic completion", "r", session="notify_team")
    assert result["status"] == "submitted"
    assert [v for v in state["calls"] if v[1] == "POST"] == [("sender.test", "POST", "/api/sendText", {
        "session": "default", "chatId": OWNER, "text": "Synthetic completion", "linkPreview": False})]
    assert len([v for v in state["calls"] if v[2].endswith("/me")]) == 4
    assert state["calls"][-1][1] == "POST"
    # The general-purpose route remains unable to send.
    with pytest.raises(ValueError, match="read-only"):
        client.get_client("notify_team").post("/api/sendText", {"session": "notify_team", "chatId": OWNER, "text": "Synthetic"})


@pytest.mark.parametrize("field,value", [("owner", BOT), ("bot", OWNER), ("status", "STOPPED")])
def test_live_mismatch_blocks_before_claim(configured, field, value):
    _, _, _, state = configured
    state[field] = value
    with pytest.raises((ValueError, RuntimeError)):
        owner_messages.send_owner_message("Synthetic", "r", session="notify_team")
    assert not any(v[1] == "POST" for v in state["calls"])
    assert owner_messages.get_owner_message_receipt("r", session="notify_team")["status"] == "not_found"


def test_other_recipient_receipt_is_uncertain_and_never_retried(configured):
    _, _, _, state = configured
    state["outgoing"] = "true_" + BOT + "_WRONG"
    assert owner_messages.send_owner_message("Synthetic", "r", session="notify_team")["status"] == "uncertain"
    assert owner_messages.send_owner_message("Synthetic", "r", session="notify_team")["status"] == "uncertain"
    assert len([v for v in state["calls"] if v[1] == "POST"]) == 1


def test_identity_change_after_claim_blocks_post_and_preserves_uncertainty(configured, monkeypatch):
    _, _, _, state = configured
    service = owner_message_client.get_owner_message_client("notify_team")
    submit = service.transport.submit_text
    def changed_account(text):
        state["bot"] = OWNER
        return submit(text)
    monkeypatch.setattr(service.transport, "submit_text", changed_account)
    assert service.send("Synthetic", "r")["status"] == "uncertain"
    assert service.send("Synthetic", "r")["duplicate"] is True
    assert not any(v[1] == "POST" for v in state["calls"])
    assert owner_messages.get_owner_message_receipt("r", session="notify_team")["status"] == "uncertain"


@pytest.mark.parametrize("gate", ["true", "false"])
def test_receipt_avoids_all_network_and_transport_dependencies(configured, monkeypatch, gate):
    _, _, _, state = configured
    owner_messages.send_owner_message("Synthetic", "r", session="notify_team")
    state["calls"].clear()
    monkeypatch.setenv("WAHA_OWNER_MESSAGE_ENABLED", gate)
    monkeypatch.setattr(owner_message_client, "get_client", lambda *a: (_ for _ in ()).throw(AssertionError("no transport")))
    assert owner_messages.get_owner_message_receipt("r", session="notify_team")["status"] == "submitted"
    assert state["calls"] == []


@pytest.mark.parametrize("changes", [{"owner_account_id": BOT}, {"owner_account_id": "arbitrary@g.us"},
    {"sender_account_id": "not-an-account"}, {"ledger_path": "relative.sqlite"}, {"recipient": OWNER}])
def test_private_config_bindings_reject_ambiguity(configured, changes):
    config, path, _, state = configured
    config.update(changes)
    path.write_text(json.dumps(config))
    with pytest.raises(ValueError):
        owner_message_client.get_owner_message_client("notify_team")
    assert state["calls"] == []


def test_private_config_file_permissions_required(configured):
    _, path, _, state = configured
    path.chmod(0o644)
    with pytest.raises(ValueError, match="private regular file"):
        owner_message_client.get_owner_message_client("notify_team")
    assert state["calls"] == []


@pytest.mark.parametrize("changes", [{"read_only": False}, {"expected_me_id": OWNER}])
def test_existing_route_must_remain_isolated_and_read_only(configured, changes):
    _, _, routes, state = configured
    value = json.loads(routes.read_text())
    value["notify_team"].update(changes)
    routes.write_text(json.dumps(value))
    with pytest.raises(ValueError):
        owner_message_client.get_owner_message_client("notify_team")
    assert state["calls"] == []


def test_only_message_gate_enables_route(configured, monkeypatch):
    _, _, _, state = configured
    monkeypatch.setenv("WAHA_OWNER_MESSAGE_ENABLED", "TRUE")
    monkeypatch.setenv("WAHA_OWNER_REPLY_ENABLED", "true")
    monkeypatch.setenv("WAHA_OWNER_ALERT_ENABLED", "true")
    assert owner_messages.send_owner_message("Synthetic", "r", session="notify_team")["status"] == "disabled"
    assert state["calls"] == []
