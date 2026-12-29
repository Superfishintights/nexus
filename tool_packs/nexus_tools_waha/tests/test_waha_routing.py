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


SECONDARY_ID = "447700900123@c.us"
PRIMARY_ID = "447700900456@c.us"
DESTINATION = "447700900789@c.us"
PRIMARY_URL = "http://primary-waha.test:3000"
SECONDARY_URL = "http://secondary-waha.test:3001"


@pytest.fixture
def accounts(tmp_path, monkeypatch):
    monkeypatch.setenv("WAHA_URL", PRIMARY_URL)
    monkeypatch.setenv("WAHA_API_KEY", "primary-key")
    monkeypatch.setenv("WAHA_CONTROL_API_KEY", "primary-control")
    read_key = tmp_path / "secondary-read.key"
    control_key = tmp_path / "secondary-control.key"
    read_key.write_text("secondary-key", encoding="utf-8")
    control_key.write_text("secondary-control", encoding="utf-8")
    mapping_path = tmp_path / "sessions.json"
    route = {
        "base_url": SECONDARY_URL,
        "backend_session": "default",
        "expected_me_id": SECONDARY_ID,
        "read_only": False,
        "api_key_file": str(read_key),
        "control_api_key_file": str(control_key),
    }

    def save(changes=None):
        if changes:
            route.update(changes)
        mapping_path.write_text(json.dumps({"secondary": route}), encoding="utf-8")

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
    state = {"identity": SECONDARY_ID, "calls": []}

    def urlopen(request, *, timeout):
        parsed = urlsplit(request.full_url)
        path = unquote(parsed.path)
        is_secondary = parsed.hostname == "secondary-waha.test"
        identity = state["identity"] if is_secondary else PRIMARY_ID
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
                {"name": "unrelated" if is_secondary else "secondary", "status": "STOPPED", "me": {"id": "447700900999@c.us"}},
            ])
        if path == "/api/sessions/default":
            return FakeResponse({"name": "default", "status": "WORKING", "me": me})
        if "/messages/ABC" in path:
            return FakeResponse({"id": f"false_{PRIMARY_ID}_ABC", "fromMe": False})
        if path.endswith("/messages"):
            return FakeResponse([])
        return FakeResponse({"ok": True})

    monkeypatch.setattr(client.urllib.request, "urlopen", urlopen)
    return state


def data_calls(wire):
    return [call for call in wire["calls"] if not call["path"].endswith("/me")]


def test_primary_default_keeps_original_host_key_and_session(accounts, wire):
    api.get_messages(PRIMARY_ID)
    api.send_text(PRIMARY_ID, "Primary fixture")
    assert all(call["host"] == "primary-waha.test" and call["key"] == "primary-key" for call in wire["calls"])
    assert wire["calls"][0]["path"] == f"/api/default/chats/{PRIMARY_ID}/messages"
    assert wire["calls"][1]["body"]["session"] == "default"


def test_routed_path_query_and_body_use_only_isolated_transport(accounts, wire):
    api.get_messages(PRIMARY_ID, session="secondary")
    extras.get_contact(PRIMARY_ID, session="secondary")
    payload = "Keep secondary and default unchanged in this message"
    api.send_text(DESTINATION, payload, session="secondary")

    calls = data_calls(wire)
    assert [call["path"] for call in calls] == [
        f"/api/default/chats/{PRIMARY_ID}/messages", "/api/contacts", "/api/sendText",
    ]
    assert calls[1]["query"]["session"] == ["default"]
    assert calls[2]["body"] == {"session": "default", "chatId": DESTINATION, "text": payload}
    assert all(call["host"] == "secondary-waha.test" and call["key"] == "secondary-key" for call in wire["calls"])
    assert len([call for call in wire["calls"] if call["path"] == "/api/sessions/default/me"]) == 3


def test_routed_client_does_not_mutate_caller_payload_or_query(accounts, wire):
    selected = client.get_client("secondary")
    body = {"session": "secondary", "text": "secondary", "nested": {"session": "secondary"}}
    params = {"session": "secondary", "query": "secondary"}
    original_body, original_params = copy.deepcopy(body), copy.deepcopy(params)
    selected.request("POST", "/api/sendText", body=body, params=params)
    assert body == original_body and params == original_params
    call = data_calls(wire)[0]
    assert call["body"] == {**original_body, "session": "default"}
    assert call["query"] == {"session": ["default"], "query": ["secondary"]}


@pytest.mark.parametrize("kind", ["path", "body", "params"])
def test_routed_selector_mismatch_never_performs_data_request(accounts, wire, kind):
    selected = client.get_client("secondary")
    kwargs = {"body": {"session": "default"}} if kind == "body" else {"params": {"session": "default"}} if kind == "params" else {}
    path = f"/api/default/chats/{PRIMARY_ID}/messages" if kind == "path" else "/api/sendText"
    with pytest.raises((ValueError, RuntimeError)):
        selected.request("POST", path, **kwargs)
    assert data_calls(wire) == []


@pytest.mark.parametrize("identity", [None, PRIMARY_ID])
def test_identity_must_match_before_each_data_request(accounts, wire, identity):
    api.get_messages(PRIMARY_ID, session="secondary")
    wire["identity"] = identity
    wire["calls"].clear()
    with pytest.raises((ValueError, RuntimeError)):
        api.send_text(DESTINATION, "Must not send", session="secondary")
    assert len(wire["calls"]) == 1
    assert wire["calls"][0]["path"] == "/api/sessions/default/me"
    assert wire["calls"][0]["method"] == "GET"


def test_diagnostic_get_me_allows_disconnected_but_rejects_wrong_account(accounts, wire):
    wire["identity"] = None
    assert api.get_me(session="secondary") is None
    wire["identity"] = PRIMARY_ID
    with pytest.raises((ValueError, RuntimeError)):
        api.get_me(session="secondary")
    assert all(call["path"] == "/api/sessions/default/me" for call in wire["calls"])


def test_health_verifies_isolated_identity(accounts, wire):
    result = api.get_health(session="secondary")
    assert result is not None
    assert {call["path"] for call in wire["calls"]} == {"/health", "/api/sessions/default/me"}
    assert all(call["host"] == "secondary-waha.test" for call in wire["calls"])
    wire["identity"] = PRIMARY_ID
    with pytest.raises((ValueError, RuntimeError)):
        api.get_health(session="secondary")


def test_duplicate_backend_default_names_remain_distinct_logical_sessions(accounts, wire):
    records = api.list_sessions()
    assert [record["name"] for record in records] == ["default", "secondary"]
    assert [record["me"]["id"] for record in records] == [PRIMARY_ID, SECONDARY_ID]
    assert all(record["config"]["webhooks"][0]["hmac"]["key"] == "[redacted]" for record in records)
    selected = api.list_sessions(session="secondary")
    assert [record["name"] for record in selected] == ["secondary"]
    assert api.get_session("secondary")["name"] == "secondary"


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"])
def test_read_only_blocks_writes_before_any_network(accounts, wire, method):
    accounts["save"]({"read_only": True})
    with pytest.raises((ValueError, RuntimeError, PermissionError)):
        client.get_client("secondary").request(method, "/api/sendText", body={"session": "secondary"})
    assert wire["calls"] == []


def test_read_only_blocks_control_before_reading_missing_control_secret(accounts, wire):
    accounts["save"]({"read_only": True})
    accounts["control_key"].unlink()
    with pytest.raises((ValueError, RuntimeError, PermissionError), match="[Rr]ead.only"):
        client.get_control_client("secondary")
    assert wire["calls"] == []
    assert api.get_messages(PRIMARY_ID, session="secondary") == []


@pytest.mark.parametrize("operation", [
    lambda: client.get_control_client("secondary"),
    lambda: api.start_session("secondary"),
    lambda: api.stop_session("secondary"),
    lambda: api.restart_session("secondary"),
    lambda: api.get_qr("secondary"),
    lambda: api.request_pairing_code("447700900123", session="secondary"),
], ids=["control-client", "start", "stop", "restart", "qr", "pairing"])
def test_routed_control_refuses_even_writable_routes_before_secret_or_network(accounts, wire, operation):
    accounts["control_key"].unlink()
    with pytest.raises((ValueError, RuntimeError, PermissionError), match="[Cc]ontrol|[Dd]eployment"):
        operation()
    assert wire["calls"] == []
    assert client.get_client().api_key == "primary-key"


@pytest.mark.parametrize("operation", [api.get_session, api.list_sessions])
def test_diagnostic_session_metadata_rejects_mismatched_identity(accounts, wire, operation):
    wire["identity"] = PRIMARY_ID
    with pytest.raises((ValueError, RuntimeError)):
        operation(session="secondary")
    assert all(call["host"] == "secondary-waha.test" for call in wire["calls"])


def test_forwarding_source_check_and_send_stay_on_same_route(accounts, wire):
    forwarding.forward_message(PRIMARY_ID, "ABC", DESTINATION, session="secondary")
    calls = data_calls(wire)
    assert [call["path"] for call in calls] == [
        f"/api/default/chats/{PRIMARY_ID}/messages/ABC", "/api/forwardMessage",
    ]
    assert calls[-1]["body"] == {
        "session": "default", "chatId": DESTINATION, "messageId": f"false_{PRIMARY_ID}_ABC",
    }
    assert all(call["host"] == "secondary-waha.test" for call in wire["calls"])


@pytest.mark.parametrize("changes", [
    {"base_url": "http://replacement.test:3001"},
    {"backend_session": "replacement"},
    {"expected_me_id": "447700900999@c.us"},
    {"read_only": True},
])
def test_route_changes_invalidate_only_affected_client(accounts, changes):
    primary = client.get_client()
    previous = client.get_client("secondary")
    accounts["save"](changes)
    assert client.get_client("secondary") is not previous
    assert client.get_client() is primary


def test_key_rotation_keeps_primary_client_and_route(accounts):
    primary = client.get_client()
    previous = client.get_client("secondary")
    accounts["read_key"].write_text("rotated-secondary-key", encoding="utf-8")
    current = client.get_client("secondary")
    assert current is not previous and current.api_key == "rotated-secondary-key"
    assert current.base_url == SECONDARY_URL
    assert client.get_client() is primary


@pytest.mark.parametrize("empty", [False, True])
def test_routed_missing_or_empty_secret_never_uses_primary_key(accounts, wire, empty):
    if empty:
        accounts["read_key"].write_text("", encoding="utf-8")
    else:
        accounts["read_key"].unlink()
    with pytest.raises(ValueError):
        api.get_messages(PRIMARY_ID, session="secondary")
    assert wire["calls"] == []
    assert client.get_client().api_key == "primary-key"


def test_isolated_transport_failure_never_tries_primary_transport(accounts, wire, monkeypatch):
    attempted_hosts = []

    def unavailable(request, *, timeout):
        attempted_hosts.append(urlsplit(request.full_url).hostname)
        raise client.urllib.error.URLError("isolated fixture unavailable")

    monkeypatch.setattr(client.urllib.request, "urlopen", unavailable)
    with pytest.raises(RuntimeError):
        api.get_messages(PRIMARY_ID, session="secondary")
    assert attempted_hosts == ["secondary-waha.test"]


@pytest.mark.parametrize("missing", ["base_url", "backend_session", "expected_me_id"])
def test_partial_route_never_falls_back_to_primary(accounts, wire, missing):
    del accounts["route"][missing]
    accounts["save"]()
    with pytest.raises(ValueError):
        client.get_client("secondary")
    assert client.get_client().base_url == PRIMARY_URL
    assert wire["calls"] == []


@pytest.mark.parametrize("changes", [
    {"base_url": ""},
    {"base_url": "file:///tmp/waha"},
    {"base_url": "http://user:password@secondary-waha.test"},
    {"backend_session": "../default"},
    {"expected_me_id": "447700900123@lid"},
    {"expected_me_id": "not-a-phone@c.us"},
    {"read_only": "true"},
])
def test_invalid_route_fails_without_network_or_primary_fallback(accounts, wire, changes):
    accounts["save"](changes)
    with pytest.raises(ValueError):
        client.get_client("secondary")
    assert client.get_client().api_key == "primary-key"
    assert wire["calls"] == []


def test_legacy_secondary_mapping_keeps_same_host_and_session(accounts, wire):
    for key in ("base_url", "backend_session", "expected_me_id", "read_only"):
        del accounts["route"][key]
    accounts["save"]()
    api.get_messages(PRIMARY_ID, session="secondary")
    assert len(wire["calls"]) == 1
    assert wire["calls"][0]["host"] == "primary-waha.test"
    assert wire["calls"][0]["path"] == f"/api/secondary/chats/{PRIMARY_ID}/messages"
    assert wire["calls"][0]["key"] == "secondary-key"


def test_routed_secondary_still_cannot_access_primary_poll_adapter(accounts, monkeypatch, wire):
    monkeypatch.setattr(api, "get_poll_client", lambda: pytest.fail("Primary poll adapter must not be accessed"))
    with pytest.raises(ValueError, match="default session"):
        api.get_poll_votes(PRIMARY_ID, session="secondary")
    with pytest.raises(ValueError, match="default session"):
        api.send_poll(PRIMARY_ID, "Question", [{"id": "yes", "text": "Yes"}, {"id": "no", "text": "No"}], session="secondary")
    assert wire["calls"] == []
