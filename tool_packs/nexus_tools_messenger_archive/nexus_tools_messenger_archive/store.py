"""SQLite storage and bounded read operations for Messenger archives."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3
from typing import Any

SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY, sha256 TEXT NOT NULL UNIQUE,
    path TEXT NOT NULL, byte_size INTEGER NOT NULL, format TEXT NOT NULL,
    imported_at TEXT NOT NULL, validation_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_members (
    id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id),
    path TEXT NOT NULL, sha256 TEXT NOT NULL, byte_size INTEGER NOT NULL,
    compressed_size INTEGER NOT NULL, crc32 TEXT NOT NULL, kind TEXT NOT NULL,
    UNIQUE(source_id, path)
);
CREATE TABLE IF NOT EXISTS chats (
    id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id),
    member_id INTEGER NOT NULL UNIQUE REFERENCES source_members(id),
    thread_name TEXT NOT NULL, display_name TEXT NOT NULL,
    participants_json TEXT NOT NULL, message_count INTEGER NOT NULL,
    earliest_timestamp_ms INTEGER, latest_timestamp_ms INTEGER,
    text_sha256 TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL REFERENCES chats(id),
    source_ordinal INTEGER NOT NULL, timestamp_ms INTEGER NOT NULL,
    sender TEXT NOT NULL, text TEXT NOT NULL, type TEXT NOT NULL,
    is_unsent INTEGER NOT NULL, media_json TEXT NOT NULL,
    reactions_json TEXT NOT NULL, raw_message_json TEXT NOT NULL,
    UNIQUE(chat_id, source_ordinal)
);
CREATE INDEX IF NOT EXISTS messages_chat_order ON messages(chat_id, timestamp_ms, source_ordinal, id);
CREATE INDEX IF NOT EXISTS messages_time ON messages(timestamp_ms, id);
CREATE TABLE IF NOT EXISTS attachments (
    id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL REFERENCES messages(id),
    media_ordinal INTEGER NOT NULL, uri TEXT NOT NULL, status TEXT NOT NULL,
    member_id INTEGER REFERENCES source_members(id),
    UNIQUE(message_id, media_ordinal)
);
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    text, content='messages', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2'
);
"""

MESSAGE_SELECT = """
SELECT m.*, c.display_name, c.thread_name, c.participants_json,
       c.source_id, s.sha256 AS source_sha256, s.path AS source_path,
       sm.path AS member_path, sm.sha256 AS member_sha256
FROM messages m
JOIN chats c ON c.id=m.chat_id
JOIN sources s ON s.id=c.source_id
JOIN source_members sm ON sm.id=c.member_id
"""
CHAT_SELECT = """
SELECT c.*, s.sha256 AS source_sha256, s.path AS source_path,
       sm.path AS member_path, sm.sha256 AS member_sha256
FROM chats c JOIN sources s ON s.id=c.source_id
JOIN source_members sm ON sm.id=c.member_id
"""


def bounded_int(value: Any, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer from {minimum} to {maximum}")
    return value


def literal_fts_query(query: str) -> str:
    if not isinstance(query, str) or len(query) > 1000:
        raise ValueError("query must be a string of at most 1000 characters")
    words = re.findall(r"[^\W_]+", query, flags=re.UNICODE)
    if not words:
        raise ValueError("query must contain at least one word")
    return " AND ".join('"' + word.replace('"', '""') + '"' for word in words)


class ArchiveStore:
    """Open an archive. Read-only mode never initializes or creates a database."""

    def __init__(self, db_path: str | Path, readonly: bool = False):
        self.path = Path(db_path).expanduser().resolve()
        self.readonly = readonly
        existed = self.path.exists()
        if readonly:
            self.connection = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
            self.connection.execute("PRAGMA query_only=ON")
        else:
            self.connection = sqlite3.connect(str(self.path))
            if not existed:
                self.path.chmod(0o600)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA busy_timeout=5000")
        version = self.connection.execute("PRAGMA user_version").fetchone()[0]
        if readonly:
            if version != SCHEMA_VERSION:
                self.close()
                raise ValueError(f"unsupported archive schema version {version}")
        else:
            if version not in (0, SCHEMA_VERSION):
                self.close()
                raise ValueError(f"unsupported archive schema version {version}")
            self.connection.executescript(SCHEMA)
            if version != SCHEMA_VERSION:
                self.connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            self.connection.commit()
        self._tables = {r[0] for r in self.connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> "ArchiveStore":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _message(self, row: sqlite3.Row, include_raw: bool = False) -> dict:
        result = {
            "id": row["id"], "chat_id": row["chat_id"],
            "timestamp_ms": row["timestamp_ms"], "sender": row["sender"],
            "text": row["text"], "type": row["type"],
            "is_unsent": bool(row["is_unsent"]),
            "media": json.loads(row["media_json"]),
            "reactions": json.loads(row["reactions_json"]),
            "display_name": row["display_name"], "thread_name": row["thread_name"],
            "participants": json.loads(row["participants_json"]),
            "source_provenance": {
                "source_id": row["source_id"], "source_sha256": row["source_sha256"],
                "source_path": row["source_path"], "member_path": row["member_path"],
                "member_sha256": row["member_sha256"],
                "source_ordinal": row["source_ordinal"],
            },
        }
        if "message_source_records" in self._tables:
            provenance = self.connection.execute("""
                SELECT sm.path, sm.sha256, sm.source_id, s.sha256 AS source_sha256,
                       s.path AS source_path, ms.member_ordinal
                FROM message_source_records ms
                JOIN source_members sm ON sm.id=ms.member_id
                JOIN sources s ON s.id=sm.source_id WHERE ms.message_id=?
            """, (row["id"],)).fetchone()
            if provenance is not None:
                result["source_provenance"].update({
                    "source_id": provenance["source_id"],
                    "source_sha256": provenance["source_sha256"],
                    "source_path": provenance["source_path"],
                    "member_path": provenance["path"],
                    "member_sha256": provenance["sha256"],
                    "member_ordinal": provenance["member_ordinal"],
                })
        result["attachments"] = [dict(a) for a in self.connection.execute("""
            SELECT a.media_ordinal, a.uri, a.status, sm.path AS member_path,
                   sm.sha256 AS member_sha256, sm.byte_size, sm.crc32,
                   sm.source_id, s.path AS source_path, s.sha256 AS source_sha256
            FROM attachments a LEFT JOIN source_members sm ON sm.id=a.member_id
            LEFT JOIN sources s ON s.id=sm.source_id
            WHERE a.message_id=? ORDER BY a.media_ordinal
        """, (row["id"],))]
        if include_raw:
            result["raw_message_json"] = row["raw_message_json"]
        return result

    def _chat(self, row: sqlite3.Row) -> dict:
        result = {
            "id": row["id"], "display_name": row["display_name"],
            "thread_name": row["thread_name"],
            "participants": json.loads(row["participants_json"]),
            "message_count": row["message_count"],
            "earliest_timestamp_ms": row["earliest_timestamp_ms"],
            "latest_timestamp_ms": row["latest_timestamp_ms"],
            "text_sha256": row["text_sha256"],
            "source_provenance": {
                "source_id": row["source_id"], "source_sha256": row["source_sha256"],
                "source_path": row["source_path"], "member_path": row["member_path"],
                "member_sha256": row["member_sha256"],
            },
        }
        if "chat_members" in self._tables:
            result["source_members"] = [dict(member) for member in self.connection.execute("""
                SELECT cm.chunk_number, sm.path AS member_path,
                       sm.sha256 AS member_sha256, s.id AS source_id,
                       s.sha256 AS source_sha256, s.path AS source_path
                FROM chat_members cm JOIN source_members sm ON sm.id=cm.member_id
                JOIN sources s ON s.id=sm.source_id
                WHERE cm.chat_id=? ORDER BY cm.chunk_number, sm.id
            """, (row["id"],))]
        return result

    def search(self, query: str, chat_id: int | None = None, sender: str | None = None,
               after_ms: int | None = None, before_ms: int | None = None,
               limit: int = 20, offset: int = 0) -> dict:
        limit = bounded_int(limit, "limit", 1, 100)
        offset = bounded_int(offset, "offset", 0, 1_000_000_000)
        clauses = ["m.id IN (SELECT rowid FROM messages_fts WHERE messages_fts MATCH ?)"]
        args: list[Any] = [literal_fts_query(query)]
        if chat_id is not None:
            clauses.append("m.chat_id=?")
            args.append(bounded_int(chat_id, "chat_id", 1, 9_223_372_036_854_775_807))
        if sender is not None:
            if not isinstance(sender, str) or len(sender) > 1000:
                raise ValueError("sender must be a string of at most 1000 characters")
            clauses.append("m.sender=?")
            args.append(sender)
        for value, label, op in ((after_ms, "after_ms", ">="), (before_ms, "before_ms", "<=")):
            if value is not None:
                clauses.append(f"m.timestamp_ms {op} ?")
                args.append(bounded_int(value, label, 0, 253_402_300_799_999))
        where = " WHERE " + " AND ".join(clauses)
        total = self.connection.execute("SELECT count(*) FROM messages m" + where, args).fetchone()[0]
        rows = self.connection.execute(MESSAGE_SELECT + where +
            " ORDER BY m.timestamp_ms, m.chat_id, m.source_ordinal, m.id LIMIT ? OFFSET ?",
            [*args, limit, offset])
        return {"messages": [self._message(r) for r in rows], "total": total, "limit": limit, "offset": offset}

    def get_message(self, message_id: int) -> dict | None:
        message_id = bounded_int(message_id, "message_id", 1, 9_223_372_036_854_775_807)
        row = self.connection.execute(MESSAGE_SELECT + " WHERE m.id=?", (message_id,)).fetchone()
        return self._message(row, include_raw=True) if row else None

    def get_context(self, message_id: int, before: int = 10, after: int = 10) -> dict | None:
        before = bounded_int(before, "before", 0, 50)
        after = bounded_int(after, "after", 0, 50)
        message = self.get_message(message_id)
        if message is None:
            return None
        ordinal = message["source_provenance"]["source_ordinal"]
        order = (message["timestamp_ms"], ordinal, message_id)
        args = (message["chat_id"], *order)
        earlier = list(self.connection.execute(MESSAGE_SELECT + """
            WHERE m.chat_id=? AND (m.timestamp_ms, m.source_ordinal, m.id) < (?, ?, ?)
            ORDER BY m.timestamp_ms DESC, m.source_ordinal DESC, m.id DESC LIMIT ?
        """, (*args, before)))
        later = self.connection.execute(MESSAGE_SELECT + """
            WHERE m.chat_id=? AND (m.timestamp_ms, m.source_ordinal, m.id) > (?, ?, ?)
            ORDER BY m.timestamp_ms, m.source_ordinal, m.id LIMIT ?
        """, (*args, after))
        return {"message": message, "before": [self._message(r) for r in reversed(earlier)],
                "after": [self._message(r) for r in later]}

    def list_chats(self, query: str | None = None, limit: int = 50, offset: int = 0) -> dict:
        limit = bounded_int(limit, "limit", 1, 100)
        offset = bounded_int(offset, "offset", 0, 1_000_000_000)
        where, args = "", []
        if query is not None:
            if not isinstance(query, str) or len(query) > 1000:
                raise ValueError("query must be a string of at most 1000 characters")
            # instr treats wildcard punctuation as literal text.
            where = " WHERE instr(lower(c.display_name), lower(?))>0 OR instr(lower(c.thread_name), lower(?))>0"
            args = [query, query]
        total = self.connection.execute("SELECT count(*) FROM chats c" + where, args).fetchone()[0]
        rows = self.connection.execute(CHAT_SELECT + where + " ORDER BY c.display_name, c.id LIMIT ? OFFSET ?",
                                       [*args, limit, offset])
        return {"chats": [self._chat(r) for r in rows], "total": total, "limit": limit, "offset": offset}

    def coverage(self, chat_id: int | None = None) -> dict:
        args: list[Any] = []
        chat_where = ""
        msg_where = ""
        source_where = ""
        if chat_id is not None:
            args = [bounded_int(chat_id, "chat_id", 1, 9_223_372_036_854_775_807)]
            chat_where, msg_where = " WHERE c.id=?", " WHERE m.chat_id=?"
            source_where = " WHERE s.id IN (SELECT source_id FROM chats WHERE id=?)"
        chat_count = self.connection.execute("SELECT count(*) FROM chats c" + chat_where, args).fetchone()[0]
        totals = dict(self.connection.execute("""
            SELECT count(*) AS messages, min(m.timestamp_ms) AS earliest_timestamp_ms,
                   max(m.timestamp_ms) AS latest_timestamp_ms,
                   coalesce(sum(m.is_unsent),0) AS unsent_messages,
                   coalesce(sum(length(m.text)>0),0) AS nonempty_text_messages
            FROM messages m
        """ + msg_where, args).fetchone())
        totals["chats"] = chat_count
        totals["empty_chats"] = self.connection.execute("SELECT count(*) FROM chats c" +
            (chat_where + " AND " if chat_where else " WHERE ") + "c.message_count=0", args).fetchone()[0]
        attach_where = " WHERE m.chat_id=?" if chat_id is not None else ""
        totals.update(dict(self.connection.execute("""
            SELECT count(*) AS attachment_references,
                   coalesce(sum(a.status='failed'),0) AS failed_media_references,
                   coalesce(sum(a.status='available'),0) AS available_media_references,
                   coalesce(sum(a.status='missing'),0) AS missing_media_references,
                   coalesce(sum(a.status='remote'),0) AS remote_media_references
            FROM attachments a JOIN messages m ON m.id=a.message_id
        """ + attach_where, args).fetchone()))
        source_count = self.connection.execute("SELECT count(*) FROM sources s" + source_where, args).fetchone()[0]
        totals["sources"] = source_count
        sources = []
        for row in self.connection.execute("SELECT s.* FROM sources s" + source_where + " ORDER BY s.id LIMIT 100", args):
            v = json.loads(row["validation_json"])
            sources.append({"id": row["id"], "sha256": row["sha256"], "path": row["path"],
                "byte_size": row["byte_size"], "format": row["format"], "imported_at": row["imported_at"],
                "validation": {k: val for k, val in v.items() if k != "chats"}})
        chats = [self._chat(r) for r in self.connection.execute(CHAT_SELECT + chat_where + " ORDER BY c.id LIMIT 20", args)]
        return {"totals": totals, "sources": sources, "chats": chats,
                "sources_truncated": source_count > 100, "chats_truncated": chat_count > 20}
