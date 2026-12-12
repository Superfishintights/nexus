"""Local decision history and one-use operator approvals. Never log payloads."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import time
from threading import Lock

from .env import get_setting


_MAX_EVENTS = 20_000
_MAX_AGE = 14 * 86400
_MAX_TTL = 600
_LABEL = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.:-]{0,159}")
_LOG = logging.getLogger(__name__)


_event_lock = Lock()
_event_db = None
_event_key = None


@contextmanager
def _database(path: str, *, history_event=False):
    global _event_key, _event_db
    target = Path(path)
    if not target.is_absolute():
        raise ValueError("Expected an absolute path")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if target.parent.stat().st_mode & 0o022:
        raise PermissionError("Database directory is writable by others")
    # SQLite creates files according to umask. Pre-create the DB without
    # changing the process-wide umask while other workers are running.
    fd = os.open(target, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise PermissionError("Insecure database file")
    finally:
        os.close(fd)
    # Retain a single serialized WAL writer for best-effort history. Closing
    # the last connection per event otherwise forces a checkpoint per read.
    # Approval changes always use separate, fully synchronous transactions.
    key = (os.getpid(), path, info.st_dev, info.st_ino)
    if history_event and _event_key == key:
        with _event_db:
            yield _event_db
        return
    db = sqlite3.connect(target, timeout=0.5, check_same_thread=not history_event)
    try:
        if history_event:
            if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal":
                db.execute("PRAGMA synchronous=NORMAL")
        else:
            db.execute("PRAGMA synchronous=FULL")
        db.execute("""CREATE TABLE IF NOT EXISTS events (
            ts INTEGER, caller TEXT, profile TEXT, operation TEXT, decision TEXT,
            reason TEXT, duration_ms INTEGER)""")
        db.execute("""CREATE TABLE IF NOT EXISTS approvals (
            digest BLOB PRIMARY KEY, caller TEXT, expires INTEGER)""")
        if history_event:
            if _event_db is not None:
                _event_db.close()
            _event_key, _event_db = key, db
        with db:
            yield db
    finally:
        if db is not _event_db:
            db.close()


def _record(db, caller, profile, operation, decision, reason="", duration_ms=None):
    now = int(time.time())
    labels = [value if isinstance(value, str) and _LABEL.fullmatch(value) else "unknown"
              for value in (caller, profile, operation, decision)]
    if not isinstance(reason, str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{0,80}", reason):
        reason = "invalid_reason"
    if type(duration_ms) is not int or not 0 <= duration_ms <= 2**63 - 1:
        duration_ms = None
    row = db.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (now, *labels, reason, duration_ms))
    db.execute("DELETE FROM events WHERE rowid <= ?", (row.lastrowid - _MAX_EVENTS,))
    if row.lastrowid % 128 == 1:
        db.execute("DELETE FROM events WHERE ts < ?", (now - _MAX_AGE,))
        db.execute("DELETE FROM approvals WHERE expires <= ?", (now,))


def event(caller: str, profile: str, operation: str, decision: str, *,
          reason: str = "", duration_ms: int | None = None) -> None:
    """Best effort. Supply configured labels, canonical names and reason codes only."""
    try:
        path = get_setting("NEXUS_ACCESS_DB")
        if path:
            with _event_lock, _database(path, history_event=True) as db:
                _record(db, caller, profile, operation, decision, reason, duration_ms)
    except Exception:
        # Never obscure an already completed write or log exception contents.
        _LOG.warning("Nexus access history unavailable")


def _digest(caller: str, profile: str, operation: str, arguments: dict) -> bytes:
    if not all(_LABEL.fullmatch(x) for x in (caller, profile, operation)):
        raise ValueError("Invalid approval label")
    if not isinstance(arguments, dict):
        raise ValueError("Expected a JSON object")
    data = json.dumps([caller, profile, operation, arguments], sort_keys=True,
                      separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("ascii")).digest()


def has_approval(caller: str, profile: str, operation: str, arguments: dict) -> bool:
    """Preview only. Dispatch still needs to consume the approval atomically."""
    try:
        path = get_setting("NEXUS_ACCESS_DB")
        if path:
            digest = _digest(caller, profile, operation, arguments)
            with _database(path) as db:
                return db.execute("SELECT 1 FROM approvals WHERE digest=? AND expires>?",
                                  (digest, int(time.time()))).fetchone() is not None
    except Exception:
        _LOG.warning("Nexus approval preview failed")
    return False


def consume_approval(caller: str, profile: str, operation: str, arguments: dict) -> bool:
    """Atomically spend an exact, unexpired approval before dispatch. Never retry."""
    try:
        path = get_setting("NEXUS_ACCESS_DB")
        if not path:
            return False
        digest = _digest(caller, profile, operation, arguments)
        with _database(path) as db:
            db.execute("BEGIN IMMEDIATE")
            removed = db.execute("DELETE FROM approvals WHERE digest=? AND expires>?",
                                 (digest, int(time.time())))
            if removed.rowcount != 1:
                return False
            _record(db, caller, profile, operation, "consumed")
        return True
    except Exception:
        _LOG.warning("Nexus approval check failed")
        return False


def _unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    history = sub.add_parser("history")
    history.add_argument("--problems", action="store_true")
    history.add_argument("--limit", type=int, default=30)
    history.add_argument("--caller")
    grant = sub.add_parser("grant", help="Read the exact JSON arguments from stdin")
    grant.add_argument("--caller", required=True)
    grant.add_argument("--profile", required=True)
    grant.add_argument("--operation", required=True)
    grant.add_argument("--ttl", type=int, default=120)
    sub.add_parser("revoke").add_argument("--caller", required=True)
    args = parser.parse_args(argv)
    path = get_setting("NEXUS_ACCESS_DB")
    if not path:
        parser.error("Set NEXUS_ACCESS_DB to the server's private database path")
    try:
        with _database(path) as db:
            if args.action == "history":
                db.row_factory = sqlite3.Row
                for row in db.execute("""
                    SELECT datetime(ts,'unixepoch') AS utc, caller, profile,
                           operation, decision, reason, duration_ms FROM events
                    WHERE (? IS NULL OR caller=?) AND
                          (?=0 OR decision IN ('would_block','denied','error'))
                    ORDER BY rowid DESC LIMIT ?
                """, (args.caller, args.caller, args.problems, min(max(args.limit, 1), 1000))):
                    print(json.dumps(dict(row)))
                return
            if args.action == "grant":
                if not 1 <= args.ttl <= _MAX_TTL:
                    parser.error(f"TTL must be between 1 and {_MAX_TTL} seconds")
                arguments = json.load(sys.stdin, object_pairs_hook=_unique_keys)
                digest = _digest(args.caller, args.profile, args.operation, arguments)
                now = int(time.time())
                db.execute("DELETE FROM approvals WHERE expires <= ?", (now,))
                db.execute("INSERT OR REPLACE INTO approvals VALUES (?, ?, ?)",
                           (digest, args.caller, now + args.ttl))
                _record(db, args.caller, args.profile, args.operation, "granted")
                result = f"One approval granted for {args.ttl} seconds"
            else:
                count = db.execute("DELETE FROM approvals WHERE caller=?", (args.caller,)).rowcount
                _record(db, args.caller, "all", "approvals", "revoked")
                result = f"Revoked {count} outstanding approvals"
        print(result)
    except (ValueError, OSError, sqlite3.Error, RecursionError):
        parser.error("Check the private database path, permissions, labels and JSON object")


if __name__ == "__main__":
    main()
