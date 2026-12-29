"""Durable one-attempt state for explicit fixed-owner messages."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import time

from .owner_reply_state import message_id, validate_request_id


class OwnerMessageService:
    """A durable claim permits one submission attempt, including after restart."""

    def __init__(self, transport=None, *, session: str, ledger_path=None, owner_account_id=None,
                 sender_account_id=None, enabled=False):
        self.session = session
        self.transport = transport
        self.ledger_path = Path(ledger_path) if ledger_path else None
        self.owner_account_id = owner_account_id
        self.sender_account_id = sender_account_id
        self.enabled = enabled

    def _result(self, request_id, *, status, outgoing=None, duplicate=False, reason=None):
        return {"request_id": request_id, "status": status, "session": self.session,
            "message_id": outgoing, "retry_allowed": False, "duplicate": duplicate,
            "reason": reason}

    def _connect(self):
        path = self.ledger_path
        if path is None or not path.is_absolute():
            raise ValueError("An absolute persistent owner-message ledger path is required")
        metadata = path.parent.stat()
        if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.geteuid() or metadata.st_mode & 0o077:
            raise ValueError("Owner-message ledger directory must be private and owned by this runtime")
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            metadata = path.lstat()
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid() or metadata.st_mode & 0o077:
                raise ValueError("Owner-message ledger must be a private regular file owned by this runtime")
        else:
            os.close(fd)
        connection = sqlite3.connect(path, timeout=5, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("CREATE TABLE IF NOT EXISTS owner_message_scope (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)")
            connection.execute("""CREATE TABLE IF NOT EXISTS owner_messages (
                request_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, status TEXT NOT NULL,
                outgoing TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL)""")
            scope = hashlib.sha256(json.dumps([self.session, self.owner_account_id,
                self.sender_account_id], separators=(",", ":")).encode()).hexdigest()
            connection.execute("INSERT OR IGNORE INTO owner_message_scope VALUES (1, ?)", (scope,))
            if connection.execute("SELECT value FROM owner_message_scope WHERE id=1").fetchone()[0] != scope:
                raise ValueError("Owner-message ledger belongs to different account identities")
            return connection
        except BaseException:
            connection.close()
            raise

    def _record_result(self, row, *, duplicate):
        status = "submitted" if row["status"] == "submitted" else "uncertain"
        return self._result(row["request_id"], status=status, outgoing=row["outgoing"],
            duplicate=duplicate, reason="send_outcome_unknown" if status == "uncertain" else None)

    def receipt(self, request_id):
        validate_request_id(request_id)
        if self.ledger_path is None:
            return self._result(request_id, status="disabled", reason="owner_message_gate_disabled")
        connection = self._connect()
        try:
            row = connection.execute("SELECT * FROM owner_messages WHERE request_id=?", (request_id,)).fetchone()
            return self._record_result(row, duplicate=True) if row else self._result(request_id, status="not_found")
        finally:
            connection.close()

    def send(self, text, request_id):
        validate_request_id(request_id)
        if not isinstance(text, str) or not text.strip() or len(text) > 4000 or "\x00" in text:
            raise ValueError("Owner-message text must contain 1-4000 characters without NUL")
        fingerprint = hashlib.sha256(json.dumps([self.owner_account_id, self.sender_account_id, text],
            ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
        if self.ledger_path is None:
            return self._result(request_id, status="disabled", reason="owner_message_gate_disabled")
        connection = self._connect()
        try:
            def existing():
                row = connection.execute("SELECT * FROM owner_messages WHERE request_id=?", (request_id,)).fetchone()
                if row and row["fingerprint"] != fingerprint:
                    raise ValueError("request_id is already bound to different owner-message content")
                return row

            row = existing()
            if row:
                return self._record_result(row, duplicate=True)
            if not self.enabled:
                return self._result(request_id, status="disabled", reason="owner_message_gate_disabled")
            if self.transport is None:
                raise ValueError("Enabled owner messages require the fixed-owner transport")
            self.transport.verify_accounts()
            connection.execute("BEGIN IMMEDIATE")
            row = existing()
            if row:
                connection.execute("COMMIT")
                return self._record_result(row, duplicate=True)
            now = time.time()
            connection.execute("INSERT INTO owner_messages VALUES (?, ?, 'sending', NULL, ?, ?)",
                (request_id, fingerprint, now, now))
            connection.execute("COMMIT")
            # A restart or any error after this durable claim must never cause another POST.
            outgoing, status = None, "uncertain"
            try:
                response = self.transport.submit_text(text)
                outgoing = message_id(response.get("id") if isinstance(response, dict) else None)
                if not outgoing.startswith("true_"):
                    raise ValueError("WAHA did not return an outgoing message receipt")
                status = "submitted"
            except Exception:
                outgoing = None
            connection.execute("UPDATE owner_messages SET status=?, outgoing=?, updated_at=? WHERE request_id=?",
                (status, outgoing, time.time(), request_id))
            return self._record_result(existing(), duplicate=False)
        finally:
            connection.close()
