from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

PACK_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACK_ROOT.parents[1]))
sys.path.insert(0, str(PACK_ROOT))

from nexus_tools_waha import api, client, extras, forwarding  # noqa: E402


CHAT = "447700900123@c.us"


@pytest.fixture
def accounts(tmp_path, monkeypatch):
    monkeypatch.setenv("WAHA_URL", "http://waha.test:3000")
    monkeypatch.setenv("WAHA_API_KEY", "primary-read-send")
    monkeypatch.setenv("WAHA_CONTROL_API_KEY", "primary-control")
    read_key = tmp_path / "secondary-read"
    control_key = tmp_path / "secondary-control"
    read_key.write_text("secondary-read-send")
    control_key.write_text("secondary-control")
    mappings = tmp_path / "accounts.json"
    mappings.write_text(json.dumps({"secondary": {"api_key_file": str(read_key), "control_api_key_file": str(control_key)}}))
    monkeypatch.setenv("WAHA_SESSION_CREDENTIALS_FILE", str(mappings))
    monkeypatch.setattr(client, "_session_clients", {})
    return read_key, control_key, mappings


def test_defaults_and_explicit_accounts_have_separate_cached_credentials(accounts):
    primary = client.get_client()
    secondary = client.get_client("secondary")
    assert primary.api_key == "primary-read-send"
    assert secondary.api_key == "secondary-read-send"
    assert client.get_client("default") is primary
    assert client.get_client("secondary") is secondary
    assert client.get_control_client().api_key == "primary-control"
    assert client.get_control_client("secondary").api_key == "secondary-control"
    assert client.get_client().api_key == "primary-read-send"


def test_session_secret_rotation_invalidates_only_affected_client(accounts):
    primary = client.get_client()
    old = client.get_client("secondary")
    accounts[0].write_text("rotated-secondary")
    assert client.get_client("secondary").api_key == "rotated-secondary"
    assert client.get_client("secondary") is not old
    assert client.get_client() is primary


@pytest.mark.parametrize("session", ["unknown", "Secondary", "../default", "", None])
def test_unconfigured_or_invalid_session_never_falls_back_to_primary(accounts, session):
    with pytest.raises(ValueError):
        client.get_client(session)
    with pytest.raises(ValueError):
        client.get_control_client(session)
    assert client.get_client().api_key == "primary-read-send"


def test_missing_or_empty_secondary_key_never_falls_back(accounts):
    accounts[0].write_text("")
    with pytest.raises(ValueError, match="Empty credentials"):
        client.get_client("secondary")
    accounts[0].unlink()
    with pytest.raises(ValueError, match="Unable to read credentials"):
        client.get_client("secondary")


@pytest.mark.parametrize("mapping", [{"default": {"api_key_file": "/unused"}}, {"secondary": {"api_key": "should-not-be-accepted"}}, [], {"secondary": {"api_key_file": ""}}])
def test_bad_mapping_cannot_override_primary_credentials(accounts, mapping):
    accounts[2].write_text(json.dumps(mapping))
    with pytest.raises(ValueError):
        client.configured_sessions()
    assert client.get_client().api_key == "primary-read-send"


def test_reads_sends_contacts_and_forwarding_use_selected_account(accounts, monkeypatch, tmp_path):
    calls = []
    def request(selected, method, path, *, body=None, params=None, accept="application/json"):
        calls.append((selected.api_key, method, path, body, params))
        if path.endswith("/messages/ABC"):
            return {"id": f"false_{CHAT}_ABC", "fromMe": False}
        return {"ok": True}
    monkeypatch.setattr(client.WahaClient, "request", request)
    source = tmp_path / "sample.mp4"
    source.write_bytes(b"sample")
    api.get_messages(CHAT, session="secondary")
    api.send_text(CHAT, "Secondary", session="secondary")
    api.send_video_local(CHAT, str(source), session="secondary")
    extras.get_contact(CHAT, session="secondary")
    extras.upsert_contact(CHAT, "Example Support", session="secondary")
    forwarding.forward_message(CHAT, "ABC", "447700900456@c.us", session="secondary")
    assert all(call[0] == "secondary-read-send" for call in calls)
    assert all("/secondary/" in call[2] or (call[3] or call[4])["session"] == "secondary" for call in calls)
    api.send_text(CHAT, "Primary remains default")
    assert calls[-1][0] == "primary-read-send"
    assert calls[-1][3]["session"] == "default"


def test_session_discovery_merges_scoped_keys_and_redacts_secrets(accounts, monkeypatch):
    seen = []
    def request(selected, method, path, **kwargs):
        seen.append(selected.api_key)
        session = "secondary" if selected.api_key == "secondary-read-send" else "default"
        return [{"name": session, "config": {"webhooks": [{"hmac": {"key": "private"}}]}}]
    monkeypatch.setattr(client.WahaClient, "request", request)
    result = api.list_sessions()
    assert [item["name"] for item in result] == ["default", "secondary"]
    assert seen == ["primary-read-send", "secondary-read-send"]
    assert all(item["config"]["webhooks"][0]["hmac"]["key"] == "[redacted]" for item in result)
    seen.clear()
    assert api.list_sessions(session="secondary")[0]["name"] == "secondary"
    assert seen == ["secondary-read-send"]


def test_profile_contact_and_pairing_use_exact_live_contract(accounts, monkeypatch):
    calls = []
    def request(selected, method, path, *, body=None, **kwargs):
        calls.append((selected.api_key, method, path, body))
        return {"ok": True}
    monkeypatch.setattr(client.WahaClient, "request", request)
    extras.set_profile_name("Example Support", session="secondary")
    extras.upsert_contact(CHAT, "Example Support")
    api.request_pairing_code("447700900123", session="secondary")
    assert calls == [
        ("secondary-read-send", "PUT", "/api/secondary/profile/name", {"name": "Example Support"}),
        ("primary-read-send", "PUT", "/api/default/contacts/447700900123%40c.us", {"firstName": "Example Support", "lastName": ""}),
        ("secondary-control", "POST", "/api/secondary/auth/request-code", {"phoneNumber": "447700900123"}),
    ]


def test_pairing_requires_explicit_session_and_international_digits(accounts):
    with pytest.raises(TypeError):
        api.request_pairing_code("447700900123")
    for number in ["+447700900123", "4477 00900123", "", "123", None]:
        with pytest.raises(ValueError, match="phone_number"):
            api.request_pairing_code(number, session="secondary")


def test_secondary_polls_fail_before_primary_adapter_access(monkeypatch):
    monkeypatch.setattr(api, "get_poll_client", lambda: pytest.fail("primary adapter must remain untouched"))
    with pytest.raises(ValueError, match="only the default session"):
        api.send_poll(CHAT, "Question", [{"id": "yes", "text": "Yes"}, {"id": "no", "text": "No"}], session="secondary")
    with pytest.raises(ValueError, match="only the default session"):
        api.get_poll_votes(CHAT, session="secondary")


@pytest.mark.parametrize("configured,requested", [
    (None, "notifications"), ("", "notifications"), ("default", "default"),
    ("notifications", "default"), ("notifications", "Notifications"),
    ("notifications", "other"), ("../invalid", "../invalid"),
])
def test_owner_routes_require_the_exact_configured_secondary_session(monkeypatch, configured, requested):
    from nexus_tools_waha import owner_alert_client, owner_message_client

    if configured is None:
        monkeypatch.delenv("WAHA_OWNER_SENDER_SESSION", raising=False)
    else:
        monkeypatch.setenv("WAHA_OWNER_SENDER_SESSION", configured)
    for module, factory in (
        (client, client.get_owner_reply_client),
        (owner_message_client, owner_message_client.get_owner_message_client),
        (owner_alert_client, owner_alert_client.get_owner_alert_client),
    ):
        monkeypatch.setattr(module, "get_client", lambda *a: pytest.fail("wrong session accessed credentials"))
        with pytest.raises(ValueError, match="session"):
            factory(requested)


def test_owner_routes_use_the_configured_name_even_when_disabled(monkeypatch):
    from nexus_tools_waha import owner_alert_client, owner_message_client

    monkeypatch.setenv("WAHA_OWNER_SENDER_SESSION", "team-42")
    for route, factory in (
        ("REPLY", client.get_owner_reply_client),
        ("MESSAGE", owner_message_client.get_owner_message_client),
        ("ALERT", owner_alert_client.get_owner_alert_client),
    ):
        monkeypatch.delenv(f"WAHA_OWNER_{route}_ENABLED", raising=False)
        monkeypatch.delenv(f"WAHA_OWNER_{route}_CONFIG_FILE", raising=False)
        receipt = factory("team-42").receipt("request-1")
        assert receipt["status"] == "disabled"
        assert receipt["session"] == "team-42"
