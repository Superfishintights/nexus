"""Owner reply validation and durable receipt handling."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import stat
import sys
import threading

import pytest

PACK_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACK_ROOT.parents[1]))
sys.path.insert(0, str(PACK_ROOT))

from nexus_tools_waha import client, owner_replies  # noqa: E402
from nexus_tools_waha.owner_reply_state import OwnerReplyService  # noqa: E402


OWNER = "447700900123@c.us"
BOT = "447700900456@c.us"
ORIGIN = f"false_{OWNER}_ORIGIN123"
OUTGOING = f"true_{OWNER}_OUTGOING123"
REQUEST_ID = "outbox-example:one"
TEXT = "Reviewed fixture reply"


class FakeTransport:
    def __init__(self, *, result=None, failure=None, canonical=None):
        self.result = {"id": OUTGOING} if result is None else result
        self.failure = failure
        self.canonical = canonical
        self.verified = []
        self.submitted = []
        self.lock = threading.Lock()

    def verify_origin(self, origin_id):
        self.verified.append(origin_id)
        return self.canonical or origin_id

    def submit_text(self, origin_id, text):
        with self.lock:
            self.submitted.append((origin_id, text))
        if self.failure is not None:
            raise self.failure
        return self.result


@pytest.fixture
def ledger(tmp_path):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    return private / "owner-replies.sqlite"


def service(ledger, transport, **kwargs):
    return OwnerReplyService(
        transport=transport, session=kwargs.pop("session", "notify_team"), ledger_path=str(ledger),
        owner_chat_id=kwargs.pop("owner_chat_id", OWNER),
        expected_me_id=kwargs.pop("expected_me_id", BOT), **kwargs,
    )


def assert_receipt(result, status):
    assert result["request_id"] == REQUEST_ID
    assert result["status"] == status
    assert result["session"] == "notify_team"
    assert result["retry_allowed"] is False


def test_disabled_service_does_not_create_ledger_or_parent(tmp_path):
    path = tmp_path / "absent" / "ledger.sqlite"
    disabled = service(path, None)
    assert_receipt(disabled.send(ORIGIN, TEXT, REQUEST_ID), "disabled")
    assert_receipt(disabled.receipt(REQUEST_ID), "disabled")
    assert not path.parent.exists()


def test_receipt_not_found_does_not_dispatch(ledger):
    transport = FakeTransport()
    selected = service(ledger, transport)
    assert_receipt(selected.receipt(REQUEST_ID), "not_found")
    assert transport.verified == transport.submitted == []


@pytest.mark.parametrize("payload", [{"id": OUTGOING}, {"id": {"_serialized": OUTGOING}}])
def test_single_submission_returns_durable_receipt_and_duplicate_never_resends(ledger, payload):
    transport = FakeTransport(result=payload)
    selected = service(ledger, transport)
    first = selected.send(ORIGIN, TEXT, REQUEST_ID)
    assert_receipt(first, "submitted")
    assert first["origin_message_id"] == ORIGIN
    assert first["message_id"] == OUTGOING
    assert first["duplicate"] is False
    duplicate = selected.send(ORIGIN, TEXT, REQUEST_ID)
    assert_receipt(duplicate, "submitted")
    assert duplicate["duplicate"] is True
    assert transport.submitted == [(ORIGIN, TEXT)]
    assert_receipt(selected.receipt(REQUEST_ID), "submitted")
    assert stat.S_IMODE(ledger.stat().st_mode) == 0o600


def test_receipt_and_duplicate_survive_service_restart(ledger):
    first_transport = FakeTransport()
    service(ledger, first_transport).send(ORIGIN, TEXT, REQUEST_ID)
    next_transport = FakeTransport()
    restarted = service(ledger, next_transport)
    assert_receipt(restarted.receipt(REQUEST_ID), "submitted")
    assert_receipt(restarted.send(ORIGIN, TEXT, REQUEST_ID), "submitted")
    assert next_transport.submitted == []


@pytest.mark.parametrize("origin,text", [(ORIGIN, "Changed reply"), (f"false_{OWNER}_DIFFERENT", TEXT)])
def test_reused_request_id_with_changed_payload_is_rejected(ledger, origin, text):
    transport = FakeTransport()
    selected = service(ledger, transport)
    selected.send(ORIGIN, TEXT, REQUEST_ID)
    with pytest.raises(ValueError):
        selected.send(origin, text, REQUEST_ID)
    assert len(transport.submitted) == 1


def test_transport_failure_is_uncertain_without_error_detail_or_retry(ledger):
    secret_marker = "fixture-secret-DoNotReturn"
    transport = FakeTransport(failure=RuntimeError(secret_marker))
    selected = service(ledger, transport)
    result = selected.send(ORIGIN, TEXT, REQUEST_ID)
    assert_receipt(result, "uncertain")
    assert secret_marker not in json.dumps(result)
    assert_receipt(selected.send(ORIGIN, TEXT, REQUEST_ID), "uncertain")
    assert_receipt(selected.receipt(REQUEST_ID), "uncertain")
    assert len(transport.submitted) == 1
    assert all(secret_marker.encode() not in path.read_bytes() for path in ledger.parent.iterdir() if path.is_file())


@pytest.mark.parametrize("payload", [
    {}, {"ok": True}, {"id": "raw-only"}, {"id": ORIGIN},
    {"id": {"_serialized": "bad"}},
])
def test_unverified_outgoing_receipt_stays_uncertain_and_never_resends(ledger, payload):
    transport = FakeTransport(result=payload)
    selected = service(ledger, transport)
    assert_receipt(selected.send(ORIGIN, TEXT, REQUEST_ID), "uncertain")
    assert_receipt(selected.send(ORIGIN, TEXT, REQUEST_ID), "uncertain")
    assert len(transport.submitted) == 1


def test_crash_after_claim_recovers_as_uncertain_without_resending(ledger):
    interrupted = FakeTransport(failure=KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        service(ledger, interrupted).send(ORIGIN, TEXT, REQUEST_ID)
    assert len(interrupted.submitted) == 1
    next_transport = FakeTransport()
    restarted = service(ledger, next_transport)
    assert_receipt(restarted.receipt(REQUEST_ID), "uncertain")
    assert_receipt(restarted.send(ORIGIN, TEXT, REQUEST_ID), "uncertain")
    assert next_transport.submitted == []


def test_concurrent_duplicate_claims_perform_one_submission(ledger):
    entered = threading.Event()
    release = threading.Event()

    class BlockingTransport(FakeTransport):
        def submit_text(self, origin_id, text):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("Fixture did not release send")
            return super().submit_text(origin_id, text)

    transport = BlockingTransport()
    first, second = service(ledger, transport), service(ledger, transport)
    with ThreadPoolExecutor(max_workers=2) as executor:
        one = executor.submit(first.send, ORIGIN, TEXT, REQUEST_ID)
        try:
            assert entered.wait(2)
            two = executor.submit(second.send, ORIGIN, TEXT, REQUEST_ID)
            duplicate = two.result(timeout=2)
            assert_receipt(duplicate, "uncertain")
            assert duplicate["duplicate"] is True
        finally:
            release.set()
        results = [one.result(timeout=5), duplicate]
    assert len(transport.submitted) == 1
    assert all(result["status"] in {"submitted", "uncertain"} for result in results)
    assert any(result["status"] == "submitted" for result in results)
    assert_receipt(first.receipt(REQUEST_ID), "submitted")


@pytest.mark.parametrize("changes", [{"owner_chat_id": "447700900999@c.us"}, {"expected_me_id": "447700900888@c.us"}, {"session": "another"}])
def test_ledger_scope_cannot_change_after_creation(ledger, changes):
    service(ledger, FakeTransport()).send(ORIGIN, TEXT, REQUEST_ID)
    with pytest.raises((ValueError, RuntimeError, PermissionError)):
        service(ledger, FakeTransport(), **changes).receipt(REQUEST_ID)


def test_unverified_origin_fails_before_submission_or_claim(ledger):
    class RefusingTransport(FakeTransport):
        def verify_origin(self, origin_id):
            raise ValueError("Origin was not verified")

    transport = RefusingTransport()
    selected = service(ledger, transport)
    with pytest.raises(ValueError, match="Origin"):
        selected.send(ORIGIN, TEXT, REQUEST_ID)
    assert transport.submitted == []
    assert_receipt(selected.receipt(REQUEST_ID), "not_found")


def test_changed_canonical_origin_fails_without_claim_or_submission(ledger):
    transport = FakeTransport(canonical=f"false_{OWNER}_OTHER")
    selected = service(ledger, transport)
    with pytest.raises(ValueError):
        selected.send(ORIGIN, TEXT, REQUEST_ID)
    assert transport.submitted == []
    assert_receipt(selected.receipt(REQUEST_ID), "not_found")


@pytest.mark.parametrize("request_id", ["", "bad value", "!bad", "x" * 129, None])
def test_invalid_request_ids_fail_before_transport(ledger, request_id):
    transport = FakeTransport()
    selected = service(ledger, transport)
    with pytest.raises(ValueError):
        selected.send(ORIGIN, TEXT, request_id)
    with pytest.raises(ValueError):
        selected.receipt(request_id)
    assert transport.verified == transport.submitted == []


@pytest.mark.parametrize("text", ["", " \n\t", "x" * 4001, "unsafe\x00text", None])
def test_invalid_reply_text_fails_before_transport(ledger, text):
    transport = FakeTransport()
    with pytest.raises(ValueError):
        service(ledger, transport).send(ORIGIN, text, REQUEST_ID)
    assert transport.verified == transport.submitted == []


@pytest.mark.parametrize("origin", ["ORIGIN", f"true_{OWNER}_ORIGIN", "false_123@g.us_ORIGIN", "false_bad@c.us_ORIGIN", "false_123@c.us_", None])
def test_invalid_incoming_id_fails_before_transport(ledger, origin):
    transport = FakeTransport()
    with pytest.raises(ValueError):
        service(ledger, transport).send(origin, TEXT, REQUEST_ID)
    assert transport.verified == transport.submitted == []


@pytest.mark.parametrize("value", [None, "", "false", "TRUE", "1"])
def test_factory_disabled_by_default_without_config_or_credentials(monkeypatch, tmp_path, value):
    monkeypatch.setenv("WAHA_OWNER_SENDER_SESSION", "notify_team")
    if value is None:
        monkeypatch.delenv("WAHA_OWNER_REPLY_ENABLED", raising=False)
    else:
        monkeypatch.setenv("WAHA_OWNER_REPLY_ENABLED", value)
    monkeypatch.setenv("WAHA_OWNER_REPLY_CONFIG_FILE", str(tmp_path / "missing.json"))
    monkeypatch.setattr(client, "get_client", lambda *args, **kwargs: pytest.fail("Disabled factory must not access accounts"))
    selected = client.get_owner_reply_client("notify_team")
    assert_receipt(selected.send(ORIGIN, TEXT, REQUEST_ID), "disabled")
    assert_receipt(selected.receipt(REQUEST_ID), "disabled")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("session", ["default", "Notify_Team", "", None])
def test_factory_requires_exact_sender_session_even_when_disabled(monkeypatch, session):
    monkeypatch.setenv("WAHA_OWNER_SENDER_SESSION", "notify_team")
    monkeypatch.delenv("WAHA_OWNER_REPLY_ENABLED", raising=False)
    with pytest.raises(ValueError):
        client.get_owner_reply_client(session)


@pytest.fixture
def enabled_factory(monkeypatch, tmp_path, ledger):
    monkeypatch.setenv("WAHA_OWNER_SENDER_SESSION", "notify_team")
    config = {
        "owner_chat_id": OWNER, "expected_me_id": BOT,
        "ledger_path": str(ledger),
    }
    config_path = tmp_path / "owner.json"
    config_path.write_text(json.dumps(config))
    monkeypatch.setenv("WAHA_OWNER_REPLY_ENABLED", "true")
    monkeypatch.setenv("WAHA_OWNER_REPLY_CONFIG_FILE", str(config_path))
    routed = client.RoutedWahaClient(
        base_url="http://sender.invalid", api_key="fixture-notify_team-key",
        logical_session="notify_team", backend_session="default",
        expected_me_id=BOT, read_only=True, timeout_s=30,
    )
    primary = client.WahaClient(
        base_url="http://primary.invalid", api_key="fixture-primary-key",
        timeout_s=30,
    )
    state = {
        "config": config, "path": config_path, "ledger": ledger,
        "routed": routed, "primary": primary, "selected": [],
    }

    def select(session="default"):
        state["selected"].append(session)
        return state["routed"] if session == "notify_team" else state["primary"]

    monkeypatch.setattr(client, "get_client", select)
    monkeypatch.setattr(client.WahaClient, "_open", lambda *args: pytest.fail("Factory must not use network"))
    monkeypatch.setattr(client._OwnerReplyReadClient, "_open", lambda *args: pytest.fail("Receipt must not use network"))
    monkeypatch.setattr(client._OwnerReplyPrimaryClient, "_open", lambda *args: pytest.fail("Receipt must not use network"))
    return state


def test_enabled_factory_keeps_generic_route_read_only_and_receipt_local(enabled_factory):
    selected = client.get_owner_reply_client("notify_team")
    assert_receipt(selected.receipt(REQUEST_ID), "not_found")
    assert enabled_factory["selected"] == ["notify_team", "default"]
    routed = enabled_factory["routed"]
    assert routed.read_only is True
    assert selected.transport.routed is not routed
    assert selected.transport.routed.read_only is True
    with pytest.raises(ValueError, match="read-only"):
        routed.post("/api/sendText", {"session": "notify_team", "chatId": OWNER, "text": TEXT})


@pytest.mark.parametrize("changes", [
    {"owner_chat_id": BOT}, {"owner_chat_id": "447700900123@lid"},
    {"owner_chat_id": "447700900123@g.us"}, {"owner_chat_id": None},
    {"expected_me_id": "bad@c.us"}, {"expected_me_id": None},
    {"ledger_path": "relative.sqlite"}, {"ledger_path": None},
    {"recipient": OWNER},
])
def test_enabled_factory_rejects_invalid_config_before_account_access(enabled_factory, changes):
    config = {**enabled_factory["config"], **changes}
    enabled_factory["path"].write_text(json.dumps(config))
    with pytest.raises(ValueError):
        client.get_owner_reply_client("notify_team")
    assert enabled_factory["selected"] == []
    assert not enabled_factory["ledger"].exists()


@pytest.mark.parametrize("missing", ["owner_chat_id", "expected_me_id", "ledger_path"])
def test_enabled_factory_requires_complete_exact_config(enabled_factory, missing):
    config = enabled_factory["config"].copy()
    del config[missing]
    enabled_factory["path"].write_text(json.dumps(config))
    with pytest.raises(ValueError):
        client.get_owner_reply_client("notify_team")
    assert enabled_factory["selected"] == []


@pytest.mark.parametrize("content", ["", "{", "null", "[]"])
def test_enabled_factory_rejects_malformed_config(enabled_factory, content):
    enabled_factory["path"].write_text(content)
    with pytest.raises(ValueError):
        client.get_owner_reply_client("notify_team")
    assert enabled_factory["selected"] == []


@pytest.mark.parametrize("kind", ["missing", "relative"])
def test_enabled_factory_rejects_unusable_config_path(enabled_factory, monkeypatch, kind):
    path = str(enabled_factory["path"].parent / "missing.json") if kind == "missing" else "relative.json"
    monkeypatch.setenv("WAHA_OWNER_REPLY_CONFIG_FILE", path)
    with pytest.raises(ValueError):
        client.get_owner_reply_client("notify_team")
    assert enabled_factory["selected"] == []


@pytest.mark.parametrize("kind", ["unrouted", "writable", "wrong_identity", "wrong_logical_session"])
def test_enabled_factory_requires_existing_isolated_read_only_route(enabled_factory, kind):
    if kind == "unrouted":
        enabled_factory["routed"] = enabled_factory["primary"]
    elif kind == "writable":
        enabled_factory["routed"].read_only = False
    elif kind == "wrong_identity":
        enabled_factory["routed"].expected_me_id = OWNER
    else:
        enabled_factory["routed"].logical_session = "default"
    with pytest.raises(ValueError):
        client.get_owner_reply_client("notify_team")
    assert enabled_factory["selected"] == ["notify_team"]
    assert not enabled_factory["ledger"].exists()


@pytest.mark.parametrize("kind", ["public_directory", "public_file", "symlink_file"])
def test_ledger_rejects_unsafe_storage_before_verification_or_send(ledger, kind):
    if kind == "public_directory":
        ledger.parent.chmod(0o755)
    elif kind == "public_file":
        ledger.write_bytes(b"")
        ledger.chmod(0o644)
    else:
        target = ledger.parent / "target"
        target.write_bytes(b"")
        target.chmod(0o600)
        ledger.symlink_to(target)
    transport = FakeTransport()
    with pytest.raises(ValueError):
        service(ledger, transport).send(ORIGIN, TEXT, REQUEST_ID)
    assert transport.verified == transport.submitted == []


def test_public_tools_require_explicit_session_and_preserve_service_result(monkeypatch):
    calls = []
    sentinel = {"status": "disabled", "retry_allowed": False}

    class StubService:
        def send(self, origin, text, request_id):
            calls.append((origin, text, request_id))
            return sentinel

        def receipt(self, request_id):
            calls.append((request_id,))
            return sentinel

    def factory(session):
        assert session == "notify_team"
        return StubService()

    monkeypatch.setattr(owner_replies, "get_owner_reply_client", factory)
    with pytest.raises(TypeError):
        owner_replies.send_owner_reply(ORIGIN, TEXT, REQUEST_ID)
    with pytest.raises(TypeError):
        owner_replies.get_owner_reply_receipt(REQUEST_ID)
    assert owner_replies.send_owner_reply(ORIGIN, TEXT, REQUEST_ID, session="notify_team") is sentinel
    assert owner_replies.get_owner_reply_receipt(REQUEST_ID, session="notify_team") is sentinel
    assert calls == [(ORIGIN, TEXT, REQUEST_ID), (REQUEST_ID,)]
