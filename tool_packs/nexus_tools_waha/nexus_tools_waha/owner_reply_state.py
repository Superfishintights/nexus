"""Durable one-attempt state for the separately gated owner-reply route."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
MESSAGE_ID = re.compile(r"(true|false)_([1-9][0-9]{4,20}@(c\.us|lid))_([A-Za-z0-9-]{1,160})\Z")


def message_id(value):
    if isinstance(value, dict):
        value = value.get('_serialized')
    if not isinstance(value, str) or not MESSAGE_ID.fullmatch(value):
        raise ValueError('A complete direct-message WhatsApp ID is required')
    return value


def validate_request_id(value):
    if not isinstance(value, str) or not REQUEST_ID.fullmatch(value):
        raise ValueError('request_id must be 1-128 letters, digits, dots, underscores, colons or hyphens')


class OwnerReplyService:
    """A claimed or uncertain request is never sent again automatically."""

    def __init__(self, transport=None, ledger_path=None, owner_chat_id=None, expected_me_id=None, *, session: str):
        self.session = session
        self.transport = transport
        self.ledger_path = Path(ledger_path) if ledger_path else None
        self.owner_chat_id = owner_chat_id
        self.expected_me_id = expected_me_id

    def _result(self, request_id, *, status, origin=None, outgoing=None, duplicate=False, reason=None):
        return {'request_id': request_id, 'status': status, 'session': self.session,
                'origin_message_id': origin, 'message_id': outgoing,
                'retry_allowed': False, 'duplicate': duplicate, 'reason': reason}

    def _connect(self):
        path = self.ledger_path
        if path is None or not path.is_absolute():
            raise ValueError('An absolute persistent owner-reply ledger path is required')
        parent = path.parent
        metadata = parent.stat()
        if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.geteuid() or metadata.st_mode & 0o077:
            raise ValueError('Owner-reply ledger directory must be private and owned by this runtime')
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            metadata = path.lstat()
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid() or metadata.st_mode & 0o077:
                raise ValueError('Owner-reply ledger must be a private regular file owned by this runtime')
        else:
            os.close(descriptor)
        connection = sqlite3.connect(path, timeout=5, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute('PRAGMA synchronous=FULL')
            connection.execute('CREATE TABLE IF NOT EXISTS scope (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)')
            connection.execute('''CREATE TABLE IF NOT EXISTS replies (
                request_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, origin TEXT NOT NULL,
                status TEXT NOT NULL, outgoing TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL)''')
            scope = hashlib.sha256(json.dumps([self.session, self.owner_chat_id, self.expected_me_id]).encode()).hexdigest()
            connection.execute('INSERT OR IGNORE INTO scope VALUES (1, ?)', (scope,))
            if connection.execute('SELECT value FROM scope WHERE id=1').fetchone()[0] != scope:
                raise ValueError('Owner-reply ledger belongs to different account identities')
            return connection
        except BaseException:
            connection.close()
            raise

    def _record_result(self, row, *, duplicate):
        status = row['status'] if row['status'] == 'submitted' else 'uncertain'
        return self._result(row['request_id'], status=status, origin=row['origin'],
                            outgoing=row['outgoing'], duplicate=duplicate,
                            reason='send_outcome_unknown' if status == 'uncertain' else None)

    def receipt(self, request_id):
        validate_request_id(request_id)
        if self.transport is None:
            return self._result(request_id, status='disabled', reason='owner_reply_gate_disabled')
        connection = self._connect()
        try:
            row = connection.execute('SELECT * FROM replies WHERE request_id=?', (request_id,)).fetchone()
            return self._record_result(row, duplicate=True) if row else self._result(request_id, status='not_found')
        finally:
            connection.close()

    def send(self, origin_message_id, text, request_id):
        validate_request_id(request_id)
        origin = message_id(origin_message_id)
        if not origin.startswith('false_'):
            raise ValueError('Origin must be an incoming direct message')
        if not isinstance(text, str) or not text.strip() or len(text) > 4000 or '\x00' in text:
            raise ValueError('Reply text must contain 1-4000 characters without NUL')
        if self.transport is None:
            return self._result(request_id, status='disabled', origin=origin, reason='owner_reply_gate_disabled')
        fingerprint = hashlib.sha256(json.dumps([self.owner_chat_id, self.expected_me_id, origin, text],
                                                ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
        connection = self._connect()
        try:
            row = connection.execute('SELECT * FROM replies WHERE request_id=?', (request_id,)).fetchone()
            if row:
                if row['fingerprint'] != fingerprint:
                    raise ValueError('request_id is already bound to different reply content')
                return self._record_result(row, duplicate=True)
            verified = self.transport.verify_origin(origin)
            if verified != origin:
                raise ValueError('Verified origin changed')
            connection.execute('BEGIN IMMEDIATE')
            row = connection.execute('SELECT * FROM replies WHERE request_id=?', (request_id,)).fetchone()
            if row:
                connection.execute('COMMIT')
                if row['fingerprint'] != fingerprint:
                    raise ValueError('request_id is already bound to different reply content')
                return self._record_result(row, duplicate=True)
            now = time.time()
            connection.execute('INSERT INTO replies VALUES (?, ?, ?, ?, NULL, ?, ?)',
                               (request_id, fingerprint, origin, 'sending', now, now))
            connection.execute('COMMIT')
            # Any error or process interruption after this commit is held as uncertain.
            outgoing = None
            status = 'uncertain'
            try:
                response = self.transport.submit_text(origin, text)
                outgoing = message_id(response.get('id') if isinstance(response, dict) else None)
                if not outgoing.startswith('true_'):
                    raise ValueError('WAHA response does not identify an outgoing message')
                status = 'submitted'
            except Exception:
                outgoing = None
            connection.execute('UPDATE replies SET status=?, outgoing=?, updated_at=? WHERE request_id=?',
                               (status, outgoing, time.time(), request_id))
            row = connection.execute('SELECT * FROM replies WHERE request_id=?', (request_id,)).fetchone()
            return self._record_result(row, duplicate=False)
        finally:
            connection.close()
