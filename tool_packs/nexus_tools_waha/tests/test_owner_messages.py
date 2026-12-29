"""Synthetic fixed-owner message tests. Never contact real WhatsApp accounts."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import sys
import threading

import pytest

PACK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACK))
sys.path.insert(0, str(PACK.parents[1]))
from nexus_tools_waha import owner_messages
from nexus_tools_waha.owner_message_state import OwnerMessageService

OWNER = "447700900123@c.us"
BOT = "447700900456@c.us"
OUTGOING = "true_" + OWNER + "_OWNER1"


class Transport:
    def __init__(self):
        self.calls = []
        self.error = None
        self.account_error = None
        self.response = {"id": OUTGOING}

    def verify_accounts(self):
        if self.account_error:
            raise self.account_error

    def submit_text(self, text):
        self.calls.append(text)
        if self.error:
            raise self.error
        return self.response


@pytest.fixture
def service(tmp_path):
    tmp_path.chmod(0o700)
    wire = Transport()
    svc = OwnerMessageService(wire, session="notify_team", enabled=True, ledger_path=tmp_path / "messages.sqlite",
        owner_account_id=OWNER, sender_account_id=BOT)
    return svc, wire


def test_submit_duplicate_restart_and_disabled_receipts(service):
    svc, wire = service
    first = svc.send("Synthetic completion", "request-1")
    assert first == {"request_id": "request-1", "status": "submitted", "session": "notify_team",
        "message_id": OUTGOING, "retry_allowed": False, "duplicate": False, "reason": None}
    assert svc.send("Synthetic completion", "request-1")["duplicate"] is True
    restarted = OwnerMessageService(session="notify_team", ledger_path=svc.ledger_path, owner_account_id=OWNER, sender_account_id=BOT)
    assert restarted.receipt("request-1")["message_id"] == OUTGOING
    assert restarted.send("Synthetic completion", "request-1")["status"] == "submitted"
    assert restarted.send("Another completion", "request-2")["status"] == "disabled"
    assert wire.calls == ["Synthetic completion"]
    assert b"Synthetic completion" not in svc.ledger_path.read_bytes()
    assert svc.ledger_path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("disabled", [False, True])
def test_request_id_content_conflict_rejects_even_with_gate_disabled(service, disabled):
    svc, wire = service
    svc.send("First text", "request-1")
    svc.enabled = not disabled
    with pytest.raises(ValueError, match="different owner-message content"):
        svc.send("Changed text", "request-1")
    assert wire.calls == ["First text"]


@pytest.mark.parametrize("text", [None, 1, "", " \n\t", "x" * 4001, "NUL\x00"])
def test_invalid_text_never_claims_or_submits(service, text):
    svc, wire = service
    with pytest.raises(ValueError, match="1-4000"):
        svc.send(text, "request-1")
    assert wire.calls == []
    assert svc.receipt("request-1")["status"] == "not_found"


@pytest.mark.parametrize("request_id", [None, 1, "", "bad id", "x" * 129, "line\n"])
def test_invalid_request_id_rejects(service, request_id):
    svc, wire = service
    with pytest.raises(ValueError, match="request_id"):
        svc.send("Synthetic", request_id)
    assert wire.calls == []


@pytest.mark.parametrize("response", [None, {}, {"id": "bad"}, {"id": "false_" + OWNER + "_ABC"}])
def test_ambiguous_response_never_retries(service, response):
    svc, wire = service
    wire.response = response
    assert svc.send("Synthetic", "request-1")["status"] == "uncertain"
    assert svc.send("Synthetic", "request-1")["status"] == "uncertain"
    assert svc.receipt("request-1")["retry_allowed"] is False
    assert wire.calls == ["Synthetic"]


def test_timeout_never_retries_after_restart(service):
    svc, wire = service
    wire.error = TimeoutError("outcome unknown")
    assert svc.send("Synthetic", "request-1")["status"] == "uncertain"
    restarted = OwnerMessageService(wire, session="notify_team", enabled=True, ledger_path=svc.ledger_path,
        owner_account_id=OWNER, sender_account_id=BOT)
    assert restarted.send("Synthetic", "request-1")["duplicate"] is True
    assert len(wire.calls) == 1


def test_process_interruption_preserves_claim(service):
    svc, wire = service
    def interrupted(text):
        raise KeyboardInterrupt()
    wire.submit_text = interrupted
    with pytest.raises(KeyboardInterrupt):
        svc.send("Synthetic", "request-1")
    assert svc.receipt("request-1")["status"] == "uncertain"
    assert svc.send("Synthetic", "request-1")["status"] == "uncertain"


def test_account_mismatch_before_claim_is_not_sent(service):
    svc, wire = service
    wire.account_error = ValueError("account mismatch")
    with pytest.raises(ValueError, match="account mismatch"):
        svc.send("Synthetic", "request-1")
    assert wire.calls == []
    assert svc.receipt("request-1")["status"] == "not_found"


@pytest.mark.parametrize("field,value", [("owner_account_id", BOT), ("session", "another")])
def test_identity_scope_change_rejects_ledger(service, field, value):
    svc, wire = service
    svc.send("Synthetic", "request-1")
    setattr(svc, field, value)
    with pytest.raises(ValueError, match="different account identities"):
        svc.receipt("request-1")
    assert len(wire.calls) == 1


def test_concurrent_identical_requests_make_one_attempt(service):
    svc, wire = service
    barrier = threading.Barrier(2)
    wire.verify_accounts = lambda: barrier.wait(timeout=5)
    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [workers.submit(svc.send, "Synthetic", "request-1") for _ in range(2)]
        results = [f.result(timeout=10) for f in futures]
    assert wire.calls == ["Synthetic"]
    assert sorted(r["duplicate"] for r in results) == [False, True]
    assert all(r["status"] in {"submitted", "uncertain"} for r in results)
    assert svc.receipt("request-1")["status"] == "submitted"


def test_private_ledger_directory_and_file_required(service, tmp_path):
    svc, wire = service
    tmp_path.chmod(0o755)
    with pytest.raises(ValueError, match="directory must be private"):
        svc.send("Synthetic", "request-1")
    tmp_path.chmod(0o700)
    svc.receipt("missing")
    svc.ledger_path.chmod(0o644)
    with pytest.raises(ValueError, match="ledger must be a private"):
        svc.send("Synthetic", "request-1")
    assert wire.calls == []


def test_tools_require_explicit_session_and_accept_no_recipient(monkeypatch):
    monkeypatch.setenv("WAHA_OWNER_SENDER_SESSION", "notify_team")
    monkeypatch.delenv("WAHA_OWNER_MESSAGE_CONFIG_FILE", raising=False)
    monkeypatch.delenv("WAHA_OWNER_MESSAGE_ENABLED", raising=False)
    assert owner_messages.send_owner_message("Synthetic", "r", session="notify_team")["status"] == "disabled"
    for session in ("default", "", None):
        with pytest.raises(ValueError, match="session"):
            owner_messages.send_owner_message("Synthetic", "r", session=session)
        with pytest.raises(ValueError, match="session"):
            owner_messages.get_owner_message_receipt("r", session=session)
    with pytest.raises(TypeError):
        owner_messages.send_owner_message("Synthetic", "r")
    with pytest.raises(TypeError):
        owner_messages.send_owner_message("Synthetic", "r", "notify_team")
    with pytest.raises(TypeError):
        owner_messages.send_owner_message("Synthetic", "r", session="notify_team", chat_id=OWNER)
    with pytest.raises(TypeError):
        owner_messages.get_owner_message_receipt("r")
