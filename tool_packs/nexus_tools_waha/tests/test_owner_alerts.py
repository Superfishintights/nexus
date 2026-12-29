"""Synthetic proactive alert attempts only. No real WhatsApp sends."""
import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys

import pytest

PACK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACK))
sys.path.insert(0, str(PACK.parents[1]))
from nexus_tools_waha import owner_alerts
from nexus_tools_waha.owner_alert_state import OwnerAlertService, payload_hash

OWNER = "447700900123@c.us"
BOT = "447700900456@c.us"
OUTGOING = "true_" + OWNER + "_ALERT1"
NOW = 946684800


def stamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def intent(**changes):
    record = {"schema_version": 1, "alert_id": "alert-1", "request_id": "request-1",
        "work_id": "work-1", "source_refs": [{"event_id": "event-1", "revision": 1}],
        "owner_chat_id": OWNER, "owner_sender_id": OWNER, "owner_account_id": OWNER,
        "sender_account_id": BOT, "session": "notify_team", "body": "Synthetic owner alert",
        "policy_version": "example-policy-v1", "not_before": stamp(NOW - 30),
        "expires_at": stamp(NOW + 30), "eligible": True}
    record.update(changes)
    record["payload_hash"] = payload_hash(record)
    return record


class Source:
    def __init__(self):
        self.value = intent()
        self.calls = []
        self.eligible = True
        self.checks = 0
    def verify_eligibility(self, alert_id):
        self.checks += 1
        if self.eligible is not True:
            raise ValueError("stale intent")
    def fetch(self, alert_id):
        self.calls.append(alert_id)
        if isinstance(self.value, Exception):
            raise self.value
        return copy.deepcopy(self.value)


class Transport:
    def __init__(self):
        self.calls = []
        self.error = None
        self.account_error = None
        self.response = {"id": OUTGOING}
    def verify_accounts(self):
        if self.account_error:
            raise self.account_error
    def submit_text(self, text, *, before_submit=None):
        if before_submit is not None:
            before_submit()
        self.calls.append(text)
        if self.error:
            raise self.error
        return self.response


@pytest.fixture
def service(tmp_path):
    tmp_path.chmod(0o700)
    transport, source = Transport(), Source()
    instance = OwnerAlertService(transport, source, session="notify_team", enabled=True,
        ledger_path=tmp_path / "alerts.sqlite", owner_chat_id=OWNER, owner_sender_id=OWNER,
        owner_account_id=OWNER, sender_account_id=BOT, policy_version="example-policy-v1", clock=lambda: NOW)
    return instance, transport, source


def test_submit_duplicate_expired_and_gate_off_receipt(service):
    svc, wire, source = service
    first = svc.send("alert-1", "request-1")
    assert first == {"alert_id": "alert-1", "request_id": "request-1", "status": "submitted",
        "session": "notify_team", "message_id": OUTGOING, "retry_allowed": False, "duplicate": False, "reason": None}
    svc.clock = lambda: NOW + 600
    assert svc.send("alert-1", "request-1")["duplicate"] is True
    svc.enabled = False
    source.value = RuntimeError("must not fetch with gate off")
    assert svc.send("alert-1", "request-1")["status"] == "submitted"
    assert svc.receipt("request-1")["message_id"] == OUTGOING
    assert svc.send("alert-2", "request-2")["status"] == "disabled"
    assert wire.calls == ["Synthetic owner alert"]


@pytest.mark.parametrize("changes", [
    {"owner_chat_id": BOT}, {"owner_sender_id": BOT}, {"owner_account_id": BOT},
    {"sender_account_id": OWNER}, {"session": "default"}, {"session": "another"}, {"request_id": "forged"},
    {"alert_id": "forged"}, {"eligible": False}, {"eligible": 1},
    {"schema_version": True}, {"policy_version": "other"}, {"source_refs": []},
    {"source_refs": ["not-a-reference"]}, {"body": ""}, {"body": "x" * 4001},
    {"body": "NUL\x00"}, {"not_before": stamp(NOW + 1)}, {"expires_at": stamp(NOW)},
    {"expires_at": stamp(NOW - 1)}, {"not_before": "2000-01-01T00:00:00"},
    {"question_id": "q1"}, {"question_id": "q1", "question_revision": 0},
    {"unexpected": "field"},
])
def test_forged_invalid_or_ineligible_intent_rejected_before_post(service, changes):
    svc, wire, source = service
    source.value = intent(**changes)
    with pytest.raises(ValueError):
        svc.send("alert-1", "request-1")
    assert wire.calls == []
    assert svc.receipt("request-1")["status"] == "not_found"


def test_missing_intent_rejected(service):
    svc, wire, source = service
    source.value = ValueError("intent missing")
    with pytest.raises(ValueError, match="missing"):
        svc.send("alert-1", "request-1")
    assert not wire.calls


def test_hash_tamper_and_body_mutation_rejected(service):
    svc, wire, source = service
    source.value["body"] = "forged text"
    with pytest.raises(ValueError, match="hash"):
        svc.send("alert-1", "request-1")
    source.value = intent()
    svc.send("alert-1", "request-1")
    source.value = intent(body="changed and rehashed")
    with pytest.raises(ValueError, match="changed"):
        svc.send("alert-1", "request-1")
    assert len(wire.calls) == 1


def test_alert_and_request_ids_each_uniquely_bound(service):
    svc, wire, source = service
    svc.send("alert-1", "request-1")
    for pair in [("alert-1", "request-2"), ("alert-2", "request-1")]:
        with pytest.raises(ValueError, match="permanently bound"):
            svc.send(*pair)
    assert len(wire.calls) == 1


@pytest.mark.parametrize("response", [None, {}, {"id": "bad"}, {"id": "false_" + OWNER + "_ABC"}])
def test_ambiguous_response_never_retries(service, response):
    svc, wire, _ = service
    wire.response = response
    assert svc.send("alert-1", "request-1")["status"] == "uncertain"
    assert svc.send("alert-1", "request-1")["status"] == "uncertain"
    assert svc.receipt("request-1")["retry_allowed"] is False
    assert len(wire.calls) == 1


def test_submission_timeout_never_retries(service):
    svc, wire, _ = service
    wire.error = TimeoutError("uncertain")
    assert svc.send("alert-1", "request-1")["status"] == "uncertain"
    assert svc.send("alert-1", "request-1")["duplicate"] is True
    assert len(wire.calls) == 1


def test_process_interruption_preserves_claim(service):
    svc, wire, _ = service
    def interrupted(text, **kwargs):
        raise KeyboardInterrupt()
    wire.submit_text = interrupted
    with pytest.raises(KeyboardInterrupt):
        svc.send("alert-1", "request-1")
    assert svc.receipt("request-1")["status"] == "uncertain"
    assert svc.send("alert-1", "request-1")["status"] == "uncertain"


def test_account_mismatch_before_claim_is_not_sent(service):
    svc, wire, _ = service
    wire.account_error = ValueError("account mismatch")
    with pytest.raises(ValueError, match="account mismatch"):
        svc.send("alert-1", "request-1")
    assert not wire.calls
    assert svc.receipt("request-1")["status"] == "not_found"


@pytest.mark.parametrize("field,value", [("owner_account_id", BOT), ("session", "another")])
def test_identity_scope_cannot_reuse_ledger(service, field, value):
    svc, _, _ = service
    svc.send("alert-1", "request-1")
    setattr(svc, field, value)
    with pytest.raises(ValueError, match="different account identities"):
        svc.receipt("request-1")


def test_receipt_is_metadata_only(service):
    svc, _, _ = service
    receipt = svc.send("alert-1", "request-1")
    raw = svc.ledger_path.read_bytes()
    assert b"Synthetic owner alert" not in raw
    assert "body" not in receipt


def test_tools_accept_no_body_or_destination_and_require_explicit_sender(monkeypatch):
    monkeypatch.setenv("WAHA_OWNER_SENDER_SESSION", "notify_team")
    monkeypatch.delenv("WAHA_OWNER_ALERT_CONFIG_FILE", raising=False)
    monkeypatch.delenv("WAHA_OWNER_ALERT_ENABLED", raising=False)
    assert owner_alerts.send_owner_alert("a", "r", session="notify_team")["status"] == "disabled"
    with pytest.raises(ValueError):
        owner_alerts.send_owner_alert("a", "r", session="default")
    with pytest.raises(TypeError):
        owner_alerts.send_owner_alert("a", "r", session="notify_team", text="forged")
    with pytest.raises(TypeError):
        owner_alerts.send_owner_alert("a", "r")


def test_expiry_after_claim_but_before_post_is_held_uncertain(service):
    svc, wire, _ = service
    original = wire.submit_text
    def delayed(text, **kwargs):
        svc.clock = lambda: NOW + 60
        return original(text, **kwargs)
    wire.submit_text = delayed
    result = svc.send("alert-1", "request-1")
    assert result["status"] == "uncertain"
    assert not wire.calls
    assert svc.send("alert-1", "request-1")["status"] == "uncertain"


def test_stale_intent_rejects_before_claim_and_duplicate_skips_current_eligibility(service):
    svc, wire, source = service
    source.eligible = False
    with pytest.raises(ValueError, match="stale"):
        svc.send("alert-1", "request-1")
    assert not wire.calls
    assert svc.receipt("request-1")["status"] == "not_found"
    source.eligible = True
    svc.send("alert-1", "request-1")
    checks = source.checks
    source.eligible = False
    assert svc.send("alert-1", "request-1")["status"] == "submitted"
    assert source.checks == checks


def test_stale_intent_after_claim_is_held_without_post(service):
    svc, wire, source = service
    original = wire.submit_text
    def delayed(text, **kwargs):
        source.eligible = False
        return original(text, **kwargs)
    wire.submit_text = delayed
    assert svc.send("alert-1", "request-1")["status"] == "uncertain"
    assert not wire.calls


def test_legacy_wire_key_preserves_digest_and_receipt_scope(service):
    svc, wire, source = service
    old = OwnerAlertService(wire, source, session=svc.session, enabled=True,
        ledger_path=svc.ledger_path, owner_chat_id=OWNER, owner_sender_id=OWNER,
        owner_account_id=OWNER, sender_account_id=BOT, policy_version=svc.policy_version,
        clock=svc.clock, sender_field="notify_team_account_id")
    record = source.value
    record["notify_team_account_id"] = record.pop("sender_account_id")
    with pytest.raises(ValueError, match="payload hash"):
        old._validate_intent(record, "alert-1", "request-1", check_time=True)
    record["payload_hash"] = payload_hash(record)
    with pytest.raises(ValueError, match="missing fields"):
        svc._validate_intent(record, "alert-1", "request-1", check_time=True)
    assert old.send("alert-1", "request-1")["status"] == "submitted"
    assert svc.receipt("request-1")["message_id"] == OUTGOING
    assert len(wire.calls) == 1
