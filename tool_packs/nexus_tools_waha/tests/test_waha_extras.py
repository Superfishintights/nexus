from __future__ import annotations

import sys
from pathlib import Path

import pytest

PACK_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACK_ROOT.parents[1]))
sys.path.insert(0, str(PACK_ROOT))

from nexus_tools_waha import extras  # noqa: E402
from nexus.tool_catalog import build_catalog  # noqa: E402


CHAT = "447700900123@c.us"
MESSAGE = f"true_{CHAT}_TEST/ID"


def test_deleting_for_everyone_is_a_destructive_operation(monkeypatch):
    monkeypatch.setenv("NEXUS_TOOL_PACKAGES", "nexus_tools_waha")
    assert build_catalog()["waha.delete_message"].tool_class == "destructive"


class FakeClient:
    def __init__(self, message=None):
        self.message = message if message is not None else {"id": MESSAGE, "fromMe": True, "from": CHAT, "to": None}
        self.calls = []

    def get(self, path, *, params=None):
        self.calls.append(("GET", path, params))
        return self.message

    def request(self, method, path, *, body=None):
        self.calls.append((method, path, body))
        return {"ok": True}


def test_edit_verifies_live_ownership_and_routes_encoded_path(monkeypatch):
    fake = FakeClient()
    monkeypatch.setattr(extras, "get_client", lambda session="default": fake)
    assert extras.edit_message(CHAT, MESSAGE, " Exact replacement ", session="test/session") == {"ok": True}
    path = "/api/test%2Fsession/chats/447700900123%40c.us/messages/true_447700900123%40c.us_TEST%2FID"
    assert fake.calls == [
        ("GET", path, {"downloadMedia": False}),
        ("PUT", path, {"text": " Exact replacement ", "linkPreview": False}),
    ]


def test_delete_revokes_only_after_live_ownership_check(monkeypatch):
    fake = FakeClient()
    fake.message["id"] = f"true_{CHAT}_raw-id"
    monkeypatch.setattr(extras, "get_client", lambda session="default": fake)
    assert extras.delete_message(CHAT, "raw-id") == {"ok": True}
    assert fake.calls[-1] == ("DELETE", "/api/default/chats/447700900123%40c.us/messages/true_447700900123%40c.us_raw-id", None)
    assert fake.calls[0][0] == "GET"


@pytest.mark.parametrize("message", [None, [], {}, {"id": f"false_{CHAT}_raw-id", "fromMe": False, "to": None}, {"id": f"true_{CHAT}_raw-id", "fromMe": "true"}, {"id": "true_other@c.us_raw-id", "fromMe": True}, {"fromMe": True}, {"id": f"true_{CHAT}_other-id", "fromMe": True}, {"id": f"false_{CHAT}_raw-id", "fromMe": True}])
@pytest.mark.parametrize("operation", ["edit_message", "delete_message"])
def test_message_writes_reject_unproven_ownership_or_wrong_chat(monkeypatch, message, operation):
    fake = FakeClient()
    fake.message = message
    monkeypatch.setattr(extras, "get_client", lambda session="default": fake)
    args = [CHAT, "raw-id"] + (["Corrected"] if operation == "edit_message" else [])
    with pytest.raises(ValueError):
        getattr(extras, operation)(*args)
    assert len(fake.calls) == 1
    assert fake.calls[0][0] == "GET"


@pytest.mark.parametrize("chat,message,text", [("all", "id", "text"), (CHAT, "", "text"), (CHAT, "id\n", "text"), (CHAT, "id", " ")])
def test_edit_rejects_invalid_inputs_before_read(monkeypatch, chat, message, text):
    fake = FakeClient()
    monkeypatch.setattr(extras, "get_client", lambda session="default": fake)
    with pytest.raises(ValueError):
        extras.edit_message(chat, message, text)
    assert fake.calls == []


def test_contact_tools_use_live_contract(monkeypatch):
    fake = FakeClient()
    monkeypatch.setattr(extras, "get_client", lambda session="default": fake)
    extras.list_contacts(session="default", limit=25, offset=50, sort_by="id", sort_order="desc")
    extras.get_contact(CHAT)
    assert fake.calls == [
        ("GET", "/api/contacts/all", {"session": "default", "limit": 25, "offset": 50, "sortBy": "id", "sortOrder": "desc"}),
        ("GET", "/api/contacts", {"session": "default", "contactId": CHAT}),
    ]


@pytest.mark.parametrize("kwargs", [{"limit": 0}, {"limit": 1001}, {"limit": True}, {"offset": -1}, {"offset": 1.5}, {"sort_by": "pushname"}, {"sort_order": "ASC"}])
def test_contacts_reject_invalid_pagination_before_read(monkeypatch, kwargs):
    fake = FakeClient()
    monkeypatch.setattr(extras, "get_client", lambda session="default": fake)
    with pytest.raises(ValueError):
        extras.list_contacts(**kwargs)
    assert fake.calls == []


@pytest.mark.parametrize("contact", ["all", "120363000000000000@g.us", "123@newsletter"])
def test_get_contact_requires_person_id(monkeypatch, contact):
    fake = FakeClient()
    monkeypatch.setattr(extras, "get_client", lambda session="default": fake)
    with pytest.raises(ValueError):
        extras.get_contact(contact)
    assert fake.calls == []


def test_message_helper_allows_received_message_for_forwarding():
    fake = FakeClient({"id": f"false_{CHAT}_raw-id", "fromMe": False, "to": None, "from": CHAT})
    message = extras._get_message_in_chat(fake, CHAT, "raw-id", "default")
    assert message["fromMe"] is False


@pytest.mark.parametrize("mapping,allowed", [({"lid": "123@lid", "pn": CHAT}, True), ({"lid": "123@lid", "pn": None}, False), ({"lid": "123@lid", "pn": "other@c.us"}, False)])
def test_message_chat_alias_requires_live_exact_mapping(monkeypatch, mapping, allowed):
    fake = FakeClient({"id": "true_123@lid_raw-id", "fromMe": True, "from": "123@lid", "to": None})
    original_get = fake.get

    def get(path, *, params=None):
        if "/lids/" in path:
            fake.calls.append(("GET", path, params))
            return mapping
        return original_get(path, params=params)

    fake.get = get
    monkeypatch.setattr(extras, "get_client", lambda session="default": fake)
    if allowed:
        extras.delete_message(CHAT, "raw-id")
        assert fake.calls[-1] == ("DELETE", "/api/default/chats/123%40lid/messages/true_123%40lid_raw-id", None)
    else:
        with pytest.raises(ValueError, match="destination"):
            extras.delete_message(CHAT, "raw-id")
        assert all(call[0] == "GET" for call in fake.calls)
