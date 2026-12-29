"""One-attempt ledger for immutable, fixed-owner proactive alert intents."""
from __future__ import annotations

from datetime import datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

from .owner_reply_state import message_id, validate_request_id

REQUIRED_FIELDS = frozenset({"schema_version", "alert_id", "request_id", "work_id", "source_refs",
    "owner_chat_id", "owner_sender_id", "owner_account_id", "sender_account_id", "session", "body",
    "policy_version", "not_before", "expires_at", "payload_hash", "eligible"})
OPTIONAL_FIELDS = frozenset({"question_id", "question_revision"})


def payload_hash(intent):
    return hashlib.sha256(json.dumps({k: v for k, v in intent.items() if k != "payload_hash"},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()


def _timestamp(value):
    if not isinstance(value, str):
        raise ValueError("Alert times must be RFC3339 strings with a timezone")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("Alert times must be RFC3339 strings with a timezone") from None
    if parsed.tzinfo is None:
        raise ValueError("Alert times must include a timezone")
    return parsed.timestamp()


class OwnerAlertService:
    """The caller supplies IDs only. A claimed attempt never sends again."""
    def __init__(self, transport=None, intent_source=None, *, session: str, ledger_path=None,
                 owner_chat_id=None, owner_sender_id=None, owner_account_id=None,
                 sender_account_id=None, policy_version=None, enabled=False, clock=time.time,
                 sender_field="sender_account_id"):
        if sender_field not in {"sender_account_id", session + "_account_id"} or sender_field == "owner_account_id":
            raise ValueError("Invalid alert sender field")
        self.sender_field = sender_field
        self.session = session
        self.transport = transport
        self.intent_source = intent_source
        self.ledger_path = Path(ledger_path) if ledger_path else None
        self.owner_chat_id = owner_chat_id
        self.owner_sender_id = owner_sender_id
        self.owner_account_id = owner_account_id
        self.sender_account_id = sender_account_id
        self.policy_version = policy_version
        self.enabled = enabled
        self.clock = clock

    def _result(self, request_id, *, alert_id=None, status, outgoing=None, duplicate=False, reason=None):
        return {"request_id": request_id, "alert_id": alert_id, "status": status,
            "session": self.session, "message_id": outgoing, "retry_allowed": False,
            "duplicate": duplicate, "reason": reason}

    def _connect(self):
        path = self.ledger_path
        if path is None or not path.is_absolute():
            raise ValueError("An absolute persistent owner-alert ledger path is required")
        metadata = path.parent.stat()
        if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.geteuid() or metadata.st_mode & 0o077:
            raise ValueError("Owner-alert ledger directory must be private and owned by this runtime")
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            metadata = path.lstat()
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid() or metadata.st_mode & 0o077:
                raise ValueError("Owner-alert ledger must be a private regular file owned by this runtime")
        else:
            os.close(fd)
        connection = sqlite3.connect(path, timeout=5, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("CREATE TABLE IF NOT EXISTS alert_scope (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)")
            connection.execute("""CREATE TABLE IF NOT EXISTS owner_alerts (
                request_id TEXT PRIMARY KEY, alert_id TEXT UNIQUE NOT NULL, fingerprint TEXT NOT NULL,
                status TEXT NOT NULL, outgoing TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL)""")
            scope = hashlib.sha256(json.dumps([self.session, self.owner_chat_id, self.owner_sender_id,
                self.owner_account_id, self.sender_account_id]).encode()).hexdigest()
            connection.execute("INSERT OR IGNORE INTO alert_scope VALUES (1, ?)", (scope,))
            if connection.execute("SELECT value FROM alert_scope WHERE id=1").fetchone()[0] != scope:
                raise ValueError("Owner-alert ledger belongs to different account identities")
            return connection
        except BaseException:
            connection.close()
            raise

    def _record_result(self, row, *, duplicate):
        status = "submitted" if row["status"] == "submitted" else "uncertain"
        return self._result(row["request_id"], alert_id=row["alert_id"], status=status,
            outgoing=row["outgoing"], duplicate=duplicate,
            reason="send_outcome_unknown" if status == "uncertain" else None)

    def receipt(self, request_id):
        validate_request_id(request_id)
        if self.ledger_path is None:
            return self._result(request_id, status="disabled", reason="owner_alert_gate_disabled")
        connection = self._connect()
        try:
            row = connection.execute("SELECT * FROM owner_alerts WHERE request_id=?", (request_id,)).fetchone()
            return self._record_result(row, duplicate=True) if row else self._result(request_id, status="not_found")
        finally:
            connection.close()

    def _validate_intent(self, intent, alert_id, request_id, *, check_time):
        required = (REQUIRED_FIELDS - {"sender_account_id"}) | {self.sender_field}
        if not isinstance(intent, dict) or not required <= set(intent) or set(intent) - required - OPTIONAL_FIELDS:
            raise ValueError("Trusted alert intent is missing fields or has unknown fields")
        if type(intent["schema_version"]) is not int or intent["schema_version"] != 1:
            raise ValueError("Unknown alert intent schema")
        bindings = {"alert_id": alert_id, "request_id": request_id, "session": self.session,
            "owner_chat_id": self.owner_chat_id, "owner_sender_id": self.owner_sender_id,
            "owner_account_id": self.owner_account_id, self.sender_field: self.sender_account_id,
            "policy_version": self.policy_version}
        if any(intent[k] != v for k, v in bindings.items()):
            raise ValueError("Alert intent does not match its frozen request, account or policy bindings")
        if intent["eligible"] is not True:
            raise ValueError("Alert intent is not eligible")
        body = intent["body"]
        if not isinstance(body, str) or not body.strip() or len(body) > 4000 or "\x00" in body:
            raise ValueError("Alert body must contain 1-4000 characters without NUL")
        if not isinstance(intent["work_id"], str) or not intent["work_id"] or len(intent["work_id"]) > 128:
            raise ValueError("Alert intent requires a bounded durable work ID")
        refs = intent["source_refs"]
        if not isinstance(refs, list) or not 1 <= len(refs) <= 100 or any(not isinstance(v, dict) or not v for v in refs):
            raise ValueError("Alert intent requires bounded source evidence references")
        if ("question_id" in intent) != ("question_revision" in intent):
            raise ValueError("Question ID and revision must be supplied together")
        if "question_id" in intent and (not isinstance(intent["question_id"], str) or not intent["question_id"] or
            type(intent["question_revision"]) is not int or intent["question_revision"] < 1):
            raise ValueError("Question binding is invalid")
        if len(json.dumps(intent, ensure_ascii=False, allow_nan=False).encode()) > 65536:
            raise ValueError("Alert intent exceeds its bounded size")
        claimed_hash = intent["payload_hash"]
        if not isinstance(claimed_hash, str) or not re.fullmatch("[0-9a-f]{64}", claimed_hash) or not hmac.compare_digest(claimed_hash, payload_hash(intent)):
            raise ValueError("Alert intent payload hash does not match its immutable content")
        start, end = _timestamp(intent["not_before"]), _timestamp(intent["expires_at"])
        if start >= end:
            raise ValueError("Alert intent has an invalid eligibility window")
        if check_time and not start <= self.clock() < end:
            raise ValueError("Alert intent is not yet due or has expired")
        return claimed_hash

    @staticmethod
    def _bound_row(connection, alert_id, request_id):
        row = connection.execute("SELECT * FROM owner_alerts WHERE request_id=? OR alert_id=?", (request_id, alert_id)).fetchone()
        if row and (row["request_id"] != request_id or row["alert_id"] != alert_id):
            raise ValueError("Alert ID and request ID are permanently bound to one attempt")
        return row

    def send(self, alert_id, request_id):
        validate_request_id(alert_id)
        validate_request_id(request_id)
        if self.ledger_path is None:
            return self._result(request_id, alert_id=alert_id, status="disabled", reason="owner_alert_gate_disabled")
        connection = self._connect()
        try:
            row = self._bound_row(connection, alert_id, request_id)
            if not self.enabled:
                return self._record_result(row, duplicate=True) if row else self._result(request_id,
                    alert_id=alert_id, status="disabled", reason="owner_alert_gate_disabled")
            if self.transport is None or self.intent_source is None:
                raise ValueError("Enabled owner alerts require the trusted private intent source and transport")
            intent = self.intent_source.fetch(alert_id)
            fingerprint = self._validate_intent(intent, alert_id, request_id, check_time=row is None)
            if row:
                if row["fingerprint"] != fingerprint:
                    raise ValueError("Used alert intent content changed")
                return self._record_result(row, duplicate=True)
            self.transport.verify_accounts()
            self.intent_source.verify_eligibility(alert_id)
            connection.execute("BEGIN IMMEDIATE")
            row = self._bound_row(connection, alert_id, request_id)
            if row:
                connection.execute("COMMIT")
                if row["fingerprint"] != fingerprint:
                    raise ValueError("Used alert intent content changed")
                return self._record_result(row, duplicate=True)
            # Check the eligibility window after acquiring the write claim as well.
            self._validate_intent(intent, alert_id, request_id, check_time=True)
            now = self.clock()
            connection.execute("INSERT INTO owner_alerts VALUES (?, ?, ?, 'sending', NULL, ?, ?)",
                (request_id, alert_id, fingerprint, now, now))
            connection.execute("COMMIT")
            # Every interruption after this durable claim is uncertain, never retried.
            outgoing, status = None, "uncertain"
            try:
                def final_guard():
                    self._validate_intent(intent, alert_id, request_id, check_time=True)
                    self.intent_source.verify_eligibility(alert_id)
                response = self.transport.submit_text(intent["body"], before_submit=final_guard)
                outgoing = message_id(response.get("id") if isinstance(response, dict) else None)
                if not outgoing.startswith("true_"):
                    raise ValueError("WAHA did not return an outgoing message receipt")
                status = "submitted"
            except Exception:
                outgoing = None
            connection.execute("UPDATE owner_alerts SET status=?, outgoing=?, updated_at=? WHERE request_id=?",
                (status, outgoing, self.clock(), request_id))
            row = self._bound_row(connection, alert_id, request_id)
            return self._record_result(row, duplicate=False)
        finally:
            connection.close()
