"""Exact contact selection and bounded, chronological cross-platform search.

This module reads the existing database schemas. It never initializes them,
copies messages into another store or changes either archive.
"""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import re
import sqlite3
from typing import Any

PLATFORMS = ("messenger", "whatsapp")
MAX_CHAT_MATCHES = 100


def _integer(value: Any, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{name} must be an integer from {low} to {high}")
    return value


def _name(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 1000:
        raise ValueError("contact names and aliases must be nonempty strings of at most 1000 characters")
    return value.strip()


def _names(values: Any, field: str) -> list[str]:
    if not isinstance(values, list) or len(values) > MAX_CHAT_MATCHES:
        raise ValueError(f"{field} must be a list with at most {MAX_CHAT_MATCHES} entries")
    return [_name(value) for value in values]


def _jid(value: str) -> str:
    """Normalize address syntax only. Never infer a phone/LID relationship."""
    value = _name(value)
    if "@" in value:
        local, domain = value.rsplit("@", 1)
        if domain.lower() in {"c.us", "s.whatsapp.net"}:
            return re.sub(r":\d+$", "", local) + "@s.whatsapp.net"
    return value


def validate_contacts(contacts: Any) -> dict[str, dict]:
    """Validate a private runtime mapping keyed by the canonical contact name."""
    if not isinstance(contacts, dict) or len(contacts) > 1000:
        raise ValueError("contacts must be a mapping with at most 1000 contacts")
    result, aliases = {}, set()
    allowed = {"aliases", "messenger_names", "messenger_chat_ids", "whatsapp_chat_ids"}
    for canonical, raw in contacts.items():
        canonical = _name(canonical)
        if not isinstance(raw, dict) or set(raw) - allowed:
            raise ValueError("contact records accept aliases, messenger_names, messenger_chat_ids and whatsapp_chat_ids")
        messenger_ids = raw.get("messenger_chat_ids", [])
        if not isinstance(messenger_ids, list) or len(messenger_ids) > MAX_CHAT_MATCHES:
            raise ValueError("messenger_chat_ids must be a bounded list")
        record = {
            "aliases": _names(raw.get("aliases", []), "aliases"),
            "messenger_names": _names(raw.get("messenger_names", [] if messenger_ids else [canonical]), "messenger_names"),
            "messenger_chat_ids": [
                _integer(value, "messenger_chat_id", 1, 9_223_372_036_854_775_807)
                for value in messenger_ids
            ],
            "whatsapp_chat_ids": [_jid(value) for value in _names(raw.get("whatsapp_chat_ids", []), "whatsapp_chat_ids")],
        }
        current = {value.casefold() for value in [canonical, *record["aliases"]]}
        if aliases & current:
            raise ValueError("contact aliases must identify exactly one configured contact")
        aliases.update(current)
        result[canonical] = record
    return result


def _path(value: Any, platform: str) -> Path:
    if not isinstance(value, (str, Path)):
        raise ValueError(f"{platform} database path is required")
    path = Path(value).expanduser()
    if not path.is_absolute() or not path.is_file():
        raise ValueError(f"{platform} database path must identify an existing absolute file")
    return path.resolve()


def _in(column: str, values: list, args: list) -> str:
    if not values:
        return "0"
    args.extend(values)
    return column + " IN (" + ",".join("?" for _ in values) + ")"


def _resolve(connection: sqlite3.Connection, schema: str, platform: str,
             contact: str, canonical: str, record: dict | None) -> list[dict]:
    args: list[Any] = []
    if platform == "messenger":
        if record is None:
            where = "c.display_name=? COLLATE NOCASE OR c.thread_name=? COLLATE NOCASE"
            args = [contact, contact]
        else:
            where = _in("c.display_name COLLATE NOCASE", record["messenger_names"], args)
            where += " OR " + _in("c.id", record["messenger_chat_ids"], args)
        select = "c.id AS chat_id,c.display_name AS chat_title,c.source_id"
    else:
        if record is None:
            where = "c.title=? COLLATE NOCASE OR c.chat_id=?"
            args = [contact, _jid(contact)]
        else:
            ids = record["whatsapp_chat_ids"]
            where = _in("c.chat_id", ids, args)
            alias_where = _in("a.alias", ids, args)
            where += f" OR EXISTS(SELECT 1 FROM {schema}.aliases a WHERE a.account_id=c.account_id AND a.canonical=c.chat_id AND {alias_where})"
        select = "c.chat_id,c.title AS chat_title,c.account_id"
    rows = [dict(row) for row in connection.execute(
        f"SELECT {select} FROM {schema}.chats c WHERE {where} LIMIT ?", [*args, MAX_CHAT_MATCHES + 1])]
    if len(rows) > MAX_CHAT_MATCHES:
        raise ValueError("Contact matches too many chats; configure exact chat IDs")
    if record is None and len(rows) > 1:
        raise ValueError(f"Contact is ambiguous in {platform}; configure exact contact names or chat IDs")
    for row in rows:
        row.update({"platform": platform, "canonical_name": canonical,
                    "match_method": "configured" if record is not None else "exact"})
    return rows


def _query(schema: str, platform: str, chats: list[dict], fts: str,
           after_ms: int | None, before_ms: int | None) -> tuple[str, list]:
    args: list[Any] = []
    if platform == "messenger":
        where = _in("m.chat_id", [chat["chat_id"] for chat in chats], args)
        fields = "m.chat_id,'' AS account_id,c.display_name AS chat_title,m.sender,m.type AS message_type,m.source_ordinal AS sort_ordinal,NULL AS from_me,m.is_unsent AS deleted,NULL AS quote_id,NULL AS quote_text"
        join = f"JOIN {schema}.chats c ON c.id=m.chat_id"
    else:
        where = " OR ".join("(m.account_id=? AND m.chat_id=?)" for _ in chats) or "0"
        for chat in chats:
            args.extend([chat["account_id"], chat["chat_id"]])
        fields = "m.chat_id,m.account_id,c.title AS chat_title,m.sender_id AS sender,m.message_type,m.id AS sort_ordinal,m.from_me,m.deleted,m.quote_id,m.quote_text"
        join = f"LEFT JOIN {schema}.chats c USING(account_id,chat_id)"
    # The table name must stay unqualified on the left of MATCH for SQLite FTS5.
    where = f"({where}) AND m.id IN (SELECT rowid FROM {schema}.messages_fts WHERE messages_fts MATCH ?)"
    args.append(fts)
    for value, operation in ((after_ms, ">="), (before_ms, "<=")):
        if value is not None:
            where += f" AND m.timestamp_ms {operation} ?"
            args.append(value)
    sql = f"SELECT '{platform}' AS platform,m.id AS archive_id,m.timestamp_ms,m.text,{fields} FROM {schema}.messages m {join} WHERE {where}"
    return sql, args


def _provenance(connection: sqlite3.Connection, schema: str, platform: str,
                message_id: int, has_message_sources: bool) -> list[dict]:
    if platform == "whatsapp":
        rows = connection.execute(f"""
            SELECT o.id AS occurrence_id,o.source_id,s.kind,s.label,o.source_row_id,
                   o.raw_chat_id,o.raw_sender_id,o.observed_at
            FROM {schema}.occurrences o JOIN {schema}.sources s ON s.id=o.source_id
            WHERE o.message_id=? ORDER BY o.id
        """, (message_id,))
    else:
        if has_message_sources:
            joins = f"JOIN {schema}.message_source_records ms ON ms.message_id=m.id JOIN {schema}.source_members sm ON sm.id=ms.member_id"
            ordinal = "m.source_ordinal AS source_ordinal,ms.member_ordinal AS member_ordinal"
        else:
            joins = f"JOIN {schema}.chats c ON c.id=m.chat_id JOIN {schema}.source_members sm ON sm.id=c.member_id"
            ordinal = "m.source_ordinal AS source_ordinal"
        rows = connection.execute(f"""
            SELECT sm.source_id,s.sha256 AS source_sha256,s.path AS source_path,
                   sm.path AS member_path,sm.sha256 AS member_sha256,{ordinal}
            FROM {schema}.messages m {joins}
            JOIN {schema}.sources s ON s.id=sm.source_id WHERE m.id=?
        """, (message_id,))
        result = [dict(row) for row in rows]
        if not result and has_message_sources:
            return _provenance(connection, schema, platform, message_id, False)
        return result
    return [dict(row) for row in rows]


def search(query: str, contact: str, platform: str = "all",
           after_ms: int | None = None, before_ms: int | None = None,
           limit: int = 20, offset: int = 0, *,
           messenger_db_path: str | Path | None = None,
           whatsapp_db_path: str | Path | None = None,
           contacts: dict | None = None) -> dict:
    """Search literal words in the selected contact's retained conversations.

    Date endpoints are inclusive epoch milliseconds. Results sort oldest first.
    The SQL UNION applies one global LIMIT/OFFSET, so pagination never needs to
    load all matching messages into Python. An unavailable selected archive
    raises an error instead of silently returning partial cross-platform results.
    """
    contact = _name(contact)
    if not isinstance(query, str) or len(query) > 1000:
        raise ValueError("query must be a string of at most 1000 characters")
    words = re.findall(r"[^\W_]+", query, flags=re.UNICODE)
    if not words or len(words) > 100:
        raise ValueError("query must contain from 1 to 100 searchable words")
    fts = " AND ".join('"' + word.replace('"', '""') + '"' for word in words)
    if platform not in ("all", *PLATFORMS):
        raise ValueError("platform must be all, messenger or whatsapp")
    limit = _integer(limit, "limit", 1, 100)
    offset = _integer(offset, "offset", 0, 10_000_000)
    for name, value in (("after_ms", after_ms), ("before_ms", before_ms)):
        if value is not None:
            _integer(value, name, 0, 253_402_300_799_999)
    if after_ms is not None and before_ms is not None and after_ms > before_ms:
        raise ValueError("after_ms must not be later than before_ms")
    contacts = validate_contacts({} if contacts is None else contacts)
    canonical, record = contact, None
    for name, candidate in contacts.items():
        if contact.casefold() in {value.casefold() for value in [name, *candidate["aliases"]]}:
            canonical, record = name, candidate
            break
    selected = PLATFORMS if platform == "all" else (platform,)
    paths = {name: _path(messenger_db_path if name == "messenger" else whatsapp_db_path, name)
             for name in selected}
    first = selected[0]
    with closing(sqlite3.connect(paths[first].as_uri() + "?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=5000")
        schemas = {first: "main"}
        for name in selected[1:]:
            connection.execute(f"ATTACH DATABASE ? AS {name}", (paths[name].as_uri() + "?mode=ro",))
            schemas[name] = name
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        if "messenger" in schemas:
            version = connection.execute(f"PRAGMA {schemas['messenger']}.user_version").fetchone()[0]
            if version != 1:
                raise ValueError(f"unsupported Messenger archive schema version {version}")
        matches, queries, parameters, totals = [], [], [], {}
        for name in selected:
            schema = schemas[name]
            chats = _resolve(connection, schema, name, contact, canonical, record)
            matches.extend(chats)
            sql, args = _query(schema, name, chats, fts, after_ms, before_ms)
            totals[name] = connection.execute("SELECT count(*) FROM (" + sql + ")", args).fetchone()[0]
            queries.append(sql)
            parameters.extend(args)
        union = " UNION ALL ".join(queries)
        rows = connection.execute(
            union + " ORDER BY timestamp_ms,platform,chat_id,sort_ordinal,archive_id LIMIT ? OFFSET ?",
            [*parameters, limit, offset],
        )
        has_message_sources = "messenger" in schemas and connection.execute(
            f"SELECT 1 FROM {schemas['messenger']}.sqlite_master WHERE type='table' AND name='message_source_records'"
        ).fetchone() is not None
        items = []
        for row in rows:
            item = dict(row)
            name, message_id = item["platform"], item["archive_id"]
            provenance = _provenance(connection, schemas[name], name, message_id, has_message_sources)
            item.pop("sort_ordinal")
            item["metadata"] = {
                "message_type": item.pop("message_type"),
                "deleted_or_unsent": bool(item.pop("deleted")),
                "from_me": None if item["from_me"] is None else bool(item["from_me"]),
                "quote_id": item.pop("quote_id"), "quote_text": item.pop("quote_text"),
            }
            item.pop("from_me")
            item["source_ids"] = sorted({source["source_id"] for source in provenance})
            item["source_provenance"] = provenance
            item["contact_match"] = {"requested": contact, "canonical_name": canonical,
                                     "method": "configured" if record is not None else "exact"}
            item["reference"] = {
                "platform": name, "archive_id": message_id,
                "get_message": {"tool": name + "_archive.get_message", "arguments": {"message_id": message_id}},
                "get_context": {"tool": name + "_archive.get_context", "arguments": {"message_id": message_id}},
            }
            items.append(item)
        total = sum(totals.values())
        return {"items": items, "total": total, "totals": totals, "limit": limit,
                "offset": offset, "has_more": offset + len(items) < total,
                "order": "chronological", "platform": platform,
                "contact_match": {"requested": contact, "canonical_name": canonical,
                                  "method": "configured" if record is not None else "exact",
                                  "chats": matches},
                "coverage_note": "Results cover retained imported records, not proof that every message ever sent is present."}
