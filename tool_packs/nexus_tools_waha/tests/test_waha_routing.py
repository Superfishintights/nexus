"""Exercise logical account routing at the HTTP boundary without real sends."""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

PACK_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACK_ROOT.parents[1]))
sys.path.insert(0, str(PACK_ROOT))

from nexus_tools_waha import api, client, extras, forwarding  # noqa: E402


SHORESY_ID = "447700900123@c.us"
PERSONAL_ID = "447700900456@c.us"
DESTINATION = "447700900789@c.us"
PERSONAL_URL = "http://personal-waha.internal:3000"
SHORESY_URL = "http://shoresy-waha.internal:3001"


@pytest.fixture
def accounts(tmp_path, monkeypatch):
    monkeypatch.setenv("WAHA_URL", PERSONAL_URL)
    monkeypatch.setenv("WAHA_API_KEY", "personal-key")
    monkeypatch.setenv("WAHA_CONTROL_API_KEY", "personal-control")
    read_key = tmp_path / "shoresy-read.key"
    control_key = tmp_path / "shoresy-control.key"
    read_key.write_text("shoresy-key", encoding="utf-8")
    control_key.write_text("shoresy-control", encoding="utf-8")
    mapping_path = tmp_path / "sessions.json"
    route = {
        "base_url": SHORESY_URL,
        "backend_session": "default",
        "expected_me_id": SHORESY_ID,
        "read_only": False,
        "api_key_file": str(read_key),
        "control_api_key_file": str(control_key),
    }

    def save(changes=None):
        if changes:
            route.update(changes)
        mapping_path.write_text(json.dumps({"shoresy": route}), encoding="utf-8")

    save()
    monkeypatch.setenv("WAHA_SESSION_CREDENTIALS_FILE", str(mapping_path))
    monkeypatch.setattr(client, "_session_clients", {})
    return {"route": route, "save": save, "path": mapping_path, "read_key": read_key, "control_key": control_key}


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload
        self.status = 200
        self.headers = {"Content-Type": "application/json"}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


@pytest.fixture
def wire(monkeypatch):
    state = {"identity": SHORESY_ID, "calls": []}

    def urlopen(request, *, timeout):
        parsed = urlsplit(request.full_url)
        path = unquote(parsed.path)
        is_shoresy = parsed.hostname == "shoresy-waha.internal"
        identity = state["identity"] if is_shoresy else PERSONAL_ID
        me = {"id": identity, "pushName": "Fixture account"} if identity else None
        call = {
            "url": request.full_url,
            "host": parsed.hostname,
            "path": path,
            "query": parse_qs(parsed.query),
            "method": request.get_method(),
            "key": request.get_header("X-api-key"),
            "body": json.loads(request.data) if request.data else None,
        }
        state["calls"].append(call)
        if path.endswith("/me"):
            return FakeResponse(me)
        if path == "/api/sessions":
            return FakeResponse([
                {"name": "default", "status": "WORKING", "me": me, "config": {"webhooks": [{"hmac": {"key": "do-not-expose"}}]}},
                {"name": "unrelated" if is_shoresy else "shoresy", "status": "STOPPED", "me": {"id": "447700900999@c.us"}},
            ])
        if path == "/api/sessions/default":
            return FakeResponse({"name": "default", "status": "WORKING", "me": me})
        if "/messages/ABC" in path:
            return FakeResponse({"id": f"false_{PERSONAL_ID}_ABC", "fromMe": False})
        if path.endswith("/messages"):
            return FakeResponse([])
        return FakeResponse({"ok": True})

    monkeypatch.setattr(client.urllib.request, "urlopen", urlopen)
    return state


def data_calls(wire):
    return [call for call in wire["calls"] if not call["path"].endswith("/me")]


def test_personal_default_keeps_original_host_key_and_session(accounts, wire):
    api.get_messages(PERSONAL_ID)
    api.send_text(PERSONAL_ID, "Personal fixture")
    assert all(call["host"] == "personal-waha.internal" and call["key"] == "personal-key" for call in wire["calls"])
    assert wire["calls"][0]["path"] == f"/api/default/chats/{PERSONAL_ID}/messages"
    assert wire["calls"][1]["body"]["session"] == "default"


def test_routed_path_query_and_body_use_only_isolated_transport(accounts, wire):
    api.get_messages(PERSONAL_ID, session="shoresy")
    extras.get_contact(PERSONAL_ID, session="shoresy")
    payload = "Keep shoresy and default unchanged in this message"
    api.send_text(DESTINATION, payload, session="shoresy")

    calls = data_calls(wire)
    assert [call["path"] for call in calls] == [
        f"/api/default/chats/{PERSONAL_ID}/messages", "/api/contacts", "/api/sendText",
    ]
    assert calls[1]["query"]["session"] == ["default"]
    assert calls[2]["body"] == {"session": "default", "chatId": DESTINATION, "text": payload}
    assert all(call["host"] == "shoresy-waha.internal" and call["key"] == "shoresy-key" for call in wire["calls"])
    assert len([call for call in wire["calls"] if call["path"] == "/api/sessions/default/me"]) == 3


def test_routed_client_does_not_mutate_caller_payload_or_query(accounts, wire):
    selected = client.get_client("shoresy")
    body = {"session": "shoresy", "text": "shoresy", "nested": {"session": "shoresy"}}
    params = {"session": "shoresy", "query": "shoresy"}
    original_body, original_params = copy.deepcopy(body), copy.deepcopy(params)
    selected.request("POST", "/api/sendText", body=body, params=params)
    assert body == original_body and params == original_params
    call = data_calls(wire)[0]
    assert call["body"] == {**original_body, "session": "default"}
    assert call["query"] == {"session": ["default"], "query": ["shoresy"]}


@pytest.mark.parametrize("kind", ["path", "body", "params"])
def test_routed_selector_mismatch_never_performs_data_request(accounts, wire, kind):
    selected = client.get_client("shoresy")
    kwargs = {"body": {"session": "default"}} if kind == "body" else {"params": {"session": "default"}} if kind == "params" else {}
    path = f"/api/default/chats/{PERSONAL_ID}/messages" if kind == "path" else "/api/sendText"
    with pytest.raises((ValueError, RuntimeError)):
        selected.request("POST", path, **kwargs)
    assert data_calls(wire) == []


@pytest.mark.parametrize("identity", [None, PERSONAL_ID])
def test_identity_must_match_before_each_data_request(accounts, wire, identity):
    api.get_messages(PERSONAL_ID, session="shoresy")
    wire["identity"] = identity
    wire["calls"].clear()
    with pytest.raises((ValueError, RuntimeError)):
        api.send_text(DESTINATION, "Must not send", session="shoresy")
    assert len(wire["calls"]) == 1
    assert wire["calls"][0]["path"] == "/api/sessions/default/me"
    assert wire["calls"][0]["method"] == "GET"


def test_diagnostic_get_me_allows_disconnected_but_rejects_wrong_account(accounts, wire):
    wire["identity"] = None
    assert api.get_me(session="shoresy") is None
    wire["identity"] = PERSONAL_ID
    with pytest.raises((ValueError, RuntimeError)):
        api.get_me(session="shoresy")
    assert all(call["path"] == "/api/sessions/default/me" for call in wire["calls"])


def test_health_verifies_isolated_identity(accounts, wire):
    result = api.get_health(session="shoresy")
    assert result is not None
    assert {call["path"] for call in wire["calls"]} == {"/health", "/api/sessions/default/me"}
    assert all(call["host"] == "shoresy-waha.internal" for call in wire["calls"])
    wire["identity"] = PERSONAL_ID
    with pytest.raises((ValueError, RuntimeError)):
        api.get_health(session="shoresy")


def test_duplicate_backend_default_names_remain_distinct_logical_sessions(accounts, wire):
    records = api.list_sessions()
    assert [record["name"] for record in records] == ["default", "shoresy"]
    assert [record["me"]["id"] for record in records] == [PERSONAL_ID, SHORESY_ID]
    assert all(record["config"]["webhooks"][0]["hmac"]["key"] == "[redacted]" for record in records)
    selected = api.list_sessions(session="shoresy")
    assert [record["name"] for record in selected] == ["shoresy"]
    assert api.get_session("shoresy")["name"] == "shoresy"


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"])
def test_read_only_blocks_writes_before_any_network(accounts, wire, method):
    accounts["save"]({"read_only": True})
    with pytest.raises((ValueError, RuntimeError, PermissionError)):
        client.get_client("shoresy").request(method, "/api/sendText", body={"session": "shoresy"})
    assert wire["calls"] == []


def test_read_only_blocks_control_before_reading_missing_control_secret(accounts, wire):
    accounts["save"]({"read_only": True})
    accounts["control_key"].unlink()
    with pytest.raises((ValueError, RuntimeError, PermissionError), match="[Rr]ead.only"):
        client.get_control_client("shoresy")
    assert wire["calls"] == []
    assert api.get_messages(PERSONAL_ID, session="shoresy") == []


@pytest.mark.parametrize("operation", [
    lambda: client.get_control_client("shoresy"),
    lambda: api.start_session("shoresy"),
    lambda: api.stop_session("shoresy"),
    lambda: api.restart_session("shoresy"),
    lambda: api.get_qr("shoresy"),
    lambda: api.request_pairing_code("447700900123", session="shoresy"),
], ids=["control-client", "start", "stop", "restart", "qr", "pairing"])
def test_routed_control_refuses_even_writable_routes_before_secret_or_network(accounts, wire, operation):
    accounts["control_key"].unlink()
    with pytest.raises((ValueError, RuntimeError, PermissionError), match="[Cc]ontrol|[Dd]eployment"):
        operation()
    assert wire["calls"] == []
    assert client.get_client().api_key == "personal-key"


@pytest.mark.parametrize("operation", [api.get_session, api.list_sessions])
def test_diagnostic_session_metadata_rejects_mismatched_identity(accounts, wire, operation):
    wire["identity"] = PERSONAL_ID
    with pytest.raises((ValueError, RuntimeError)):
        operation(session="shoresy")
    assert all(call["host"] == "shoresy-waha.internal" for call in wire["calls"])


def test_forwarding_source_check_and_send_stay_on_same_route(accounts, wire):
    forwarding.forward_message(PERSONAL_ID, "ABC", DESTINATION, session="shoresy")
    calls = data_calls(wire)
    assert [call["path"] for call in calls] == [
        f"/api/default/chats/{PERSONAL_ID}/messages/ABC", "/api/forwardMessage",
    ]
    assert calls[-1]["body"] == {
        "session": "default", "chatId": DESTINATION, "messageId": f"false_{PERSONAL_ID}_ABC",
    }
    assert all(call["host"] == "shoresy-waha.internal" for call in wire["calls"])


@pytest.mark.parametrize("changes", [
    {"base_url": "http://replacement.internal:3001"},
    {"backend_session": "replacement"},
    {"expected_me_id": "447700900999@c.us"},
    {"read_only": True},
])
def test_route_changes_invalidate_only_affected_client(accounts, changes):
    personal = client.get_client()
    previous = client.get_client("shoresy")
    accounts["save"](changes)
    assert client.get_client("shoresy") is not previous
    assert client.get_client() is personal


def test_key_rotation_keeps_personal_client_and_route(accounts):
    personal = client.get_client()
    previous = client.get_client("shoresy")
    accounts["read_key"].write_text("rotated-shoresy-key", encoding="utf-8")
    current = client.get_client("shoresy")
    assert current is not previous and current.api_key == "rotated-shoresy-key"
    assert current.base_url == SHORESY_URL
    assert client.get_client() is personal


@pytest.mark.parametrize("empty", [False, True])
def test_routed_missing_or_empty_secret_never_uses_personal_key(accounts, wire, empty):
    if empty:
        accounts["read_key"].write_text("", encoding="utf-8")
    else:
        accounts["read_key"].unlink()
    with pytest.raises(ValueError):
        api.get_messages(PERSONAL_ID, session="shoresy")
    assert wire["calls"] == []
    assert client.get_client().api_key == "personal-key"


def test_isolated_transport_failure_never_tries_personal_transport(accounts, wire, monkeypatch):
    attempted_hosts = []

    def unavailable(request, *, timeout):
        attempted_hosts.append(urlsplit(request.full_url).hostname)
        raise client.urllib.error.URLError("isolated fixture unavailable")

    monkeypatch.setattr(client.urllib.request, "urlopen", unavailable)
    with pytest.raises(RuntimeError):
        api.get_messages(PERSONAL_ID, session="shoresy")
    assert attempted_hosts == ["shoresy-waha.internal"]


@pytest.mark.parametrize("missing", ["base_url", "backend_session", "expected_me_id"])
def test_partial_route_never_falls_back_to_personal(accounts, wire, missing):
    del accounts["route"][missing]
    accounts["save"]()
    with pytest.raises(ValueError):
        client.get_client("shoresy")
    assert client.get_client().base_url == PERSONAL_URL
    assert wire["calls"] == []


@pytest.mark.parametrize("changes", [
    {"base_url": ""},
    {"base_url": "file:///tmp/waha"},
    {"base_url": "http://user:password@shoresy-waha.internal"},
    {"backend_session": "../default"},
    {"expected_me_id": "447700900123@lid"},
    {"expected_me_id": "not-a-phone@c.us"},
    {"read_only": "true"},
])
def test_invalid_route_fails_without_network_or_personal_fallback(accounts, wire, changes):
    accounts["save"](changes)
    with pytest.raises(ValueError):
        client.get_client("shoresy")
    assert client.get_client().api_key == "personal-key"
    assert wire["calls"] == []


def test_legacy_secondary_mapping_keeps_same_host_and_session(accounts, wire):
    for key in ("base_url", "backend_session", "expected_me_id", "read_only"):
        del accounts["route"][key]
    accounts["save"]()
    api.get_messages(PERSONAL_ID, session="shoresy")
    assert len(wire["calls"]) == 1
    assert wire["calls"][0]["host"] == "personal-waha.internal"
    assert wire["calls"][0]["path"] == f"/api/shoresy/chats/{PERSONAL_ID}/messages"
    assert wire["calls"][0]["key"] == "shoresy-key"


def test_routed_shoresy_still_cannot_access_personal_poll_adapter(accounts, monkeypatch, wire):
    monkeypatch.setattr(api, "get_poll_client", lambda: pytest.fail("Personal poll adapter must not be accessed"))
    with pytest.raises(ValueError, match="default personal session"):
        api.get_poll_votes(PERSONAL_ID, session="shoresy")
    with pytest.raises(ValueError, match="default personal session"):
        api.send_poll(PERSONAL_ID, "Question", [{"id": "yes", "text": "Yes"}, {"id": "no", "text": "No"}], session="shoresy")
    assert wire["calls"] == []
