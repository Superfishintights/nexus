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
    monkeypatch.setenv("WAHA_URL", "http://waha.internal:3000")
    monkeypatch.setenv("WAHA_API_KEY", "personal-read-send")
    monkeypatch.setenv("WAHA_CONTROL_API_KEY", "personal-control")
    read_key = tmp_path / "shoresy-read"
    control_key = tmp_path / "shoresy-control"
    read_key.write_text("shoresy-read-send")
    control_key.write_text("shoresy-control")
    mappings = tmp_path / "accounts.json"
    mappings.write_text(json.dumps({"shoresy": {"api_key_file": str(read_key), "control_api_key_file": str(control_key)}}))
    monkeypatch.setenv("WAHA_SESSION_CREDENTIALS_FILE", str(mappings))
    monkeypatch.setattr(client, "_session_clients", {})
    return read_key, control_key, mappings


def test_defaults_and_explicit_accounts_have_separate_cached_credentials(accounts):
    personal = client.get_client()
    shoresy = client.get_client("shoresy")
    assert personal.api_key == "personal-read-send"
    assert shoresy.api_key == "shoresy-read-send"
    assert client.get_client("default") is personal
    assert client.get_client("shoresy") is shoresy
    assert client.get_control_client().api_key == "personal-control"
    assert client.get_control_client("shoresy").api_key == "shoresy-control"
    assert client.get_client().api_key == "personal-read-send"


def test_session_secret_rotation_invalidates_only_affected_client(accounts):
    personal = client.get_client()
    old = client.get_client("shoresy")
    accounts[0].write_text("rotated-shoresy")
    assert client.get_client("shoresy").api_key == "rotated-shoresy"
    assert client.get_client("shoresy") is not old
    assert client.get_client() is personal


@pytest.mark.parametrize("session", ["unknown", "ShoreSy", "../default", "", None])
def test_unconfigured_or_invalid_session_never_falls_back_to_personal(accounts, session):
    with pytest.raises(ValueError):
        client.get_client(session)
    with pytest.raises(ValueError):
        client.get_control_client(session)
    assert client.get_client().api_key == "personal-read-send"


def test_missing_or_empty_secondary_key_never_falls_back(accounts):
    accounts[0].write_text("")
    with pytest.raises(ValueError, match="Empty credentials"):
        client.get_client("shoresy")
    accounts[0].unlink()
    with pytest.raises(ValueError, match="Unable to read credentials"):
        client.get_client("shoresy")


@pytest.mark.parametrize("mapping", [{"default": {"api_key_file": "/unused"}}, {"shoresy": {"api_key": "should-not-be-accepted"}}, [], {"shoresy": {"api_key_file": ""}}])
def test_bad_mapping_cannot_override_personal_credentials(accounts, mapping):
    accounts[2].write_text(json.dumps(mapping))
    with pytest.raises(ValueError):
        client.configured_sessions()
    assert client.get_client().api_key == "personal-read-send"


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
    api.get_messages(CHAT, session="shoresy")
    api.send_text(CHAT, "Secondary", session="shoresy")
    api.send_video_local(CHAT, str(source), session="shoresy")
    extras.get_contact(CHAT, session="shoresy")
    extras.upsert_contact(CHAT, "Shoresy", session="shoresy")
    forwarding.forward_message(CHAT, "ABC", "447700900456@c.us", session="shoresy")
    assert all(call[0] == "shoresy-read-send" for call in calls)
    assert all("/shoresy/" in call[2] or (call[3] or call[4])["session"] == "shoresy" for call in calls)
    api.send_text(CHAT, "Personal remains default")
    assert calls[-1][0] == "personal-read-send"
    assert calls[-1][3]["session"] == "default"


def test_session_discovery_merges_scoped_keys_and_redacts_secrets(accounts, monkeypatch):
    seen = []
    def request(selected, method, path, **kwargs):
        seen.append(selected.api_key)
        session = "shoresy" if selected.api_key == "shoresy-read-send" else "default"
        return [{"name": session, "config": {"webhooks": [{"hmac": {"key": "private"}}]}}]
    monkeypatch.setattr(client.WahaClient, "request", request)
    result = api.list_sessions()
    assert [item["name"] for item in result] == ["default", "shoresy"]
    assert seen == ["personal-read-send", "shoresy-read-send"]
    assert all(item["config"]["webhooks"][0]["hmac"]["key"] == "[redacted]" for item in result)
    seen.clear()
    assert api.list_sessions(session="shoresy")[0]["name"] == "shoresy"
    assert seen == ["shoresy-read-send"]


def test_profile_contact_and_pairing_use_exact_live_contract(accounts, monkeypatch):
    calls = []
    def request(selected, method, path, *, body=None, **kwargs):
        calls.append((selected.api_key, method, path, body))
        return {"ok": True}
    monkeypatch.setattr(client.WahaClient, "request", request)
    extras.set_profile_name("Shoresy", session="shoresy")
    extras.upsert_contact(CHAT, "Shoresy")
    api.request_pairing_code("447700900123", session="shoresy")
    assert calls == [
        ("shoresy-read-send", "PUT", "/api/shoresy/profile/name", {"name": "Shoresy"}),
        ("personal-read-send", "PUT", "/api/default/contacts/447700900123%40c.us", {"firstName": "Shoresy", "lastName": ""}),
        ("shoresy-control", "POST", "/api/shoresy/auth/request-code", {"phoneNumber": "447700900123"}),
    ]


def test_pairing_requires_explicit_session_and_international_digits(accounts):
    with pytest.raises(TypeError):
        api.request_pairing_code("447700900123")
    for number in ["+447700900123", "4477 00900123", "", "123", None]:
        with pytest.raises(ValueError, match="phone_number"):
            api.request_pairing_code(number, session="shoresy")


def test_secondary_polls_fail_before_personal_adapter_access(monkeypatch):
    monkeypatch.setattr(api, "get_poll_client", lambda: pytest.fail("personal adapter must remain untouched"))
    with pytest.raises(ValueError, match="only the default personal session"):
        api.send_poll(CHAT, "Question", [{"id": "yes", "text": "Yes"}, {"id": "no", "text": "No"}], session="shoresy")
    with pytest.raises(ValueError, match="only the default personal session"):
        api.get_poll_votes(CHAT, session="shoresy")
