from __future__ import annotations

import sys
from pathlib import Path

import pytest

PACK_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACK_ROOT.parents[1]))
sys.path.insert(0, str(PACK_ROOT))

from nexus_tools_waha import forwarding


class FakeClient:
    def __init__(self, source):
        self.source = source
        self.calls = []

    def get(self, path, *, params=None):
        self.calls.append(("GET", path, params))
        return self.source

    def post(self, path, body):
        self.calls.append(("POST", path, body))
        return {"id": "forwarded-id"}


def test_forward_fetches_exact_source_then_forwards_native_message(monkeypatch):
    fake = FakeClient({"id": "false_447700900123@c.us_ORIGINAL", "body": "Original", "fromMe": False})
    monkeypatch.setattr(forwarding, "get_client", lambda session="default": fake)
    result = forwarding.forward_message(
        "447700900123@c.us", "ORIGINAL", "447700900456@c.us", outgoing_id="OUTGOING"
    )
    assert result == {"id": "forwarded-id"}
    assert fake.calls == [
        ("GET", "/api/default/chats/447700900123%40c.us/messages/ORIGINAL", {"downloadMedia": False}),
        ("POST", "/api/forwardMessage", {
            "session": "default", "chatId": "447700900456@c.us",
            "messageId": "false_447700900123@c.us_ORIGINAL", "id": "OUTGOING",
        }),
    ]


@pytest.mark.parametrize("source", [None, {}, {"body": "Archive text"}])
def test_missing_live_source_never_sends_copied_text(monkeypatch, source):
    fake = FakeClient(source)
    monkeypatch.setattr(forwarding, "get_client", lambda session="default": fake)
    with pytest.raises(ValueError, match="identifiable"):
        forwarding.forward_message("123@c.us", "ABC", "456@c.us")
    assert [c[0] for c in fake.calls] == ["GET"]


def test_unsupported_forward_error_is_not_retried_or_copied(monkeypatch):
    fake = FakeClient({"id": "false_123@c.us_ABC", "fromMe": False})
    def fail(path, body):
        fake.calls.append(("POST", path, body))
        raise RuntimeError("unsupported message type")
    fake.post = fail
    monkeypatch.setattr(forwarding, "get_client", lambda session="default": fake)
    with pytest.raises(RuntimeError, match="unsupported"):
        forwarding.forward_message("123@c.us", "ABC", "456@c.us")
    assert [c[0] for c in fake.calls] == ["GET", "POST"]


@pytest.mark.parametrize("source,destination", [("bad", "123@c.us"), ("123@c.us", "bad")])
def test_invalid_chat_ids_fail_before_network(monkeypatch, source, destination):
    fake = FakeClient({"id": "ABC"})
    monkeypatch.setattr(forwarding, "get_client", lambda session="default": fake)
    with pytest.raises(ValueError):
        forwarding.forward_message(source, "ABC", destination)
    assert fake.calls == []


def test_source_in_other_chat_is_rejected_before_forward(monkeypatch):
    fake = FakeClient({"id": "false_999@c.us_ABC", "fromMe": False})
    monkeypatch.setattr(forwarding, "get_client", lambda session="default": fake)
    with pytest.raises(ValueError, match="destination"):
        forwarding.forward_message("123@c.us", "ABC", "456@c.us")
    assert [c[0] for c in fake.calls] == ["GET"]


@pytest.mark.parametrize("outgoing_id", ["CUSTOM_ID", "true_123@c.us_ABC", "has space", "", 123])
def test_invalid_outgoing_stanza_fails_before_network(monkeypatch, outgoing_id):
    fake = FakeClient({"id": "false_123@c.us_ABC", "fromMe": False})
    monkeypatch.setattr(forwarding, "get_client", lambda session="default": fake)
    with pytest.raises(ValueError, match="raw alphanumeric"):
        forwarding.forward_message("123@c.us", "ABC", "456@c.us", outgoing_id=outgoing_id)
    assert fake.calls == []
