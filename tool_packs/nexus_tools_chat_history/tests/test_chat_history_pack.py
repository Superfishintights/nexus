"""Synthetic-only checks for cross-platform identity, ordering and reads."""
import ast
import hashlib
import importlib.util
import json
from pathlib import Path
import sqlite3

import pytest

from nexus_tools_chat_history.search import search, validate_contacts
from nexus_tools_messenger_archive.store import ArchiveStore


CONTACTS = {"Fixture Person": {
    "aliases": ["Alias"], "messenger_names": ["Fixture Person"],
    "whatsapp_chat_ids": ["100001@c.us"],
}}


@pytest.fixture
def databases(tmp_path):
    messenger = tmp_path / "messenger.sqlite"
    with ArchiveStore(messenger) as store:
        c = store.connection
        for source_id in (1, 2):
            c.execute("INSERT INTO sources VALUES(?,?,?,?,?,?,?)", (
                source_id, f"synthetic-source-{source_id}", f"/fixture/source-{source_id}.zip",
                100, "synthetic", "2026-01-01", "{}"))
            c.execute("INSERT INTO source_members VALUES(?,?,?,?,?,?,?,?)", (
                source_id, source_id, f"fixture-{source_id}.json", f"member-{source_id}",
                100, 100, "00000000", "conversation"))
        for chat_id, source_id, title in ((1, 1, "Fixture Person"), (2, 2, "Fixture Person"), (3, 1, "Fixture Person extra")):
            # A synthetic third member gives the decoy its independent identity.
            if chat_id == 3:
                c.execute("INSERT INTO source_members VALUES(3,1,'decoy.json','decoy',100,100,'00000000','conversation')")
            c.execute("INSERT INTO chats VALUES(?,?,?,?,?,?,?,?,?,?)", (
                chat_id, source_id, chat_id, title + "_1", title, '["Fixture Person","Owner"]',
                0, None, None, "synthetic-text"))
        for message_id, chat_id, timestamp, text in (
            (1, 1, 1000, "shared holiday one"), (2, 2, 3000, "shared holiday two"),
            (3, 1, 5000, "shared holiday three"), (4, 3, 2000, "shared holiday decoy"),
            (5, 2, 4000, "unmatched text"),
        ):
            c.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?,?)", (
                message_id, chat_id, message_id, timestamp, "Fixture Person", text,
                "text", 0, "[]", "[]", "{}"))
            c.execute("INSERT INTO messages_fts(rowid,text) VALUES(?,?)", (message_id, text))
        c.commit()
    whatsapp = tmp_path / "whatsapp.sqlite"
    with sqlite3.connect(whatsapp) as c:
        c.executescript("""
            CREATE TABLE chats(account_id TEXT,chat_id TEXT,title TEXT,PRIMARY KEY(account_id,chat_id));
            CREATE TABLE aliases(account_id TEXT,alias TEXT,canonical TEXT);
            CREATE TABLE sources(id INTEGER PRIMARY KEY,kind TEXT,label TEXT);
            CREATE TABLE messages(id INTEGER PRIMARY KEY,account_id TEXT,chat_id TEXT,
              timestamp_ms INTEGER,text TEXT,sender_id TEXT,message_type TEXT,from_me INTEGER,
              deleted INTEGER,quote_id TEXT,quote_text TEXT);
            CREATE VIRTUAL TABLE messages_fts USING fts5(text,quote_text,content='messages',content_rowid='id');
            CREATE TABLE occurrences(id INTEGER PRIMARY KEY,message_id INTEGER,source_id INTEGER,
              source_row_id TEXT,raw_chat_id TEXT,raw_sender_id TEXT,observed_at INTEGER);
            CREATE INDEX messages_chat_time ON messages(account_id,chat_id,timestamp_ms,id);
            INSERT INTO sources VALUES(10,'synthetic','fixture');
            INSERT INTO chats VALUES('owner','100001@s.whatsapp.net','Alias');
            INSERT INTO chats VALUES('owner','100002@s.whatsapp.net','Alias');
            INSERT INTO chats VALUES('owner','100003@s.whatsapp.net','Alias extra');
            INSERT INTO aliases VALUES('owner','200001@lid','100001@s.whatsapp.net');
        """)
        for message_id, chat_id, timestamp, text in (
            (1, "100001@s.whatsapp.net", 2000, "shared holiday four"),
            (2, "100001@s.whatsapp.net", 3000, "shared holiday five"),
            (3, "100001@s.whatsapp.net", 6000, "shared holiday six"),
            (4, "100002@s.whatsapp.net", 1000, "shared holiday wrong person"),
            (5, "100003@s.whatsapp.net", 7000, "shared holiday wrong partial name"),
        ):
            c.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?,?)", (
                message_id, "owner", chat_id, timestamp, text, chat_id, "text", 0, 0, None, None))
            c.execute("INSERT INTO messages_fts(rowid,text,quote_text) VALUES(?,?,NULL)", (message_id, text))
            c.execute("INSERT INTO occurrences VALUES(?,?,?,?,?,?,?)", (
                message_id, message_id, 10, f"synthetic-{message_id}", chat_id, chat_id, timestamp))
    return {"messenger_db_path": messenger, "whatsapp_db_path": whatsapp, "contacts": CONTACTS}


def lookup(databases, **kwargs):
    return search("shared holiday", contact="Alias", **databases, **kwargs)


def test_merges_all_source_chats_and_pins_the_exact_contact(databases):
    result = lookup(databases)
    assert result["total"] == 6
    assert result["totals"] == {"messenger": 3, "whatsapp": 3}
    assert [(item["timestamp_ms"], item["platform"], item["archive_id"]) for item in result["items"]] == [
        (1000, "messenger", 1), (2000, "whatsapp", 1), (3000, "messenger", 2),
        (3000, "whatsapp", 2), (5000, "messenger", 3), (6000, "whatsapp", 3),
    ]
    assert len(result["contact_match"]["chats"]) == 3
    assert all(item["contact_match"]["canonical_name"] == "Fixture Person" for item in result["items"])
    assert result["items"][0]["source_ids"] == [1]
    assert result["items"][1]["source_ids"] == [10]
    reference = result["items"][1]["reference"]
    assert reference["get_context"] == {"tool": "whatsapp_archive.get_context", "arguments": {"message_id": 1}}
    assert "raw_message_json" not in json.dumps(result)


def test_global_pagination_is_stable_across_equal_timestamps(databases):
    complete = lookup(databases)["items"]
    pages = [lookup(databases, limit=2, offset=offset) for offset in (0, 2, 4, 6)]
    assert [item for page in pages for item in page["items"]] == complete
    assert [page["has_more"] for page in pages] == [True, True, False, False]
    assert all(page["total"] == 6 for page in pages)


def test_dates_use_inclusive_milliseconds_for_both_platforms(databases):
    result = lookup(databases, after_ms=2000, before_ms=3000)
    assert result["total"] == 3
    assert [item["timestamp_ms"] for item in result["items"]] == [2000, 3000, 3000]


@pytest.mark.parametrize("platform", ["messenger", "whatsapp"])
def test_platform_selector_only_requires_its_selected_database(databases, platform):
    selected = dict(databases)
    selected.pop("whatsapp_db_path" if platform == "messenger" else "messenger_db_path")
    result = lookup(selected, platform=platform)
    assert result["total"] == 3
    assert set(result["totals"]) == {platform}
    assert {item["platform"] for item in result["items"]} == {platform}


def test_no_fuzzy_or_ambiguous_contact_expansion(databases):
    args = dict(databases, contacts={})
    with pytest.raises(ValueError, match="ambiguous"):
        search("holiday", contact="Alias", **args)
    result = search("holiday", contact="Fixture", **args)
    assert result["total"] == 0
    assert result["contact_match"]["chats"] == []


def test_explicit_lid_alias_uses_only_the_mapped_chat(databases):
    args = dict(databases, contacts={"Fixture Person": {
        "aliases": ["Alias"], "whatsapp_chat_ids": ["200001@lid"],
    }})
    assert lookup(args)["total"] == 6


def test_explicit_messenger_id_does_not_expand_to_same_named_chats(databases):
    args = dict(databases, contacts={"Fixture Person": {
        "aliases": ["Alias"], "messenger_chat_ids": [2],
        "whatsapp_chat_ids": ["100001@s.whatsapp.net"],
    }})
    result = lookup(args)
    assert result["totals"] == {"messenger": 1, "whatsapp": 3}
    assert {item["chat_id"] for item in result["items"] if item["platform"] == "messenger"} == {2}


def test_ordinary_message_provenance_overrides_the_first_chat_member(databases):
    with sqlite3.connect(databases["messenger_db_path"]) as c:
        c.execute("CREATE TABLE message_source_records(message_id INTEGER PRIMARY KEY,member_id INTEGER,member_ordinal INTEGER)")
        c.execute("INSERT INTO message_source_records VALUES(1,2,17)")
    first = lookup(databases)["items"][0]
    assert first["source_ids"] == [2]
    assert first["source_provenance"][0]["source_ordinal"] == 1
    assert first["source_provenance"][0]["member_ordinal"] == 17
    # Secure messages without the additive ordinary-source row retain provenance.
    secure = lookup(databases)["items"][2]
    assert secure["source_ids"] == [2]
    assert secure["source_provenance"][0]["source_ordinal"] == 2
    assert "member_ordinal" not in secure["source_provenance"][0]


def test_literal_queries_cannot_expand_to_fts_operators(databases):
    assert search('"shared" OR "absent"', contact="Alias", **databases)["total"] == 0
    for query in ("", "  ", "* OR *", "***", "x " * 101):
        if query == "* OR *":
            assert search(query, contact="Alias", **databases)["total"] == 0
        else:
            with pytest.raises(ValueError, match="searchable words"):
                search(query, contact="Alias", **databases)


@pytest.mark.parametrize("argument,value", [
    ("limit", 0), ("limit", 101), ("limit", True), ("offset", -1),
    ("offset", 10_000_001), ("after_ms", 1.5), ("before_ms", -1),
    ("platform", "facebook"), ("contact", ""),
])
def test_rejects_invalid_bounds(databases, argument, value):
    arguments = {"contact": "Alias", argument: value}
    with pytest.raises(ValueError):
        search("holiday", **arguments, **databases)


def test_missing_selected_archive_fails_without_creating_it(databases, tmp_path):
    missing = tmp_path / "missing.sqlite"
    args = dict(databases, whatsapp_db_path=missing)
    with pytest.raises(ValueError, match="existing absolute file"):
        lookup(args)
    assert not missing.exists()


def test_all_queries_preserve_both_database_files(databases):
    paths = [databases["messenger_db_path"], databases["whatsapp_db_path"]]
    before = [hashlib.sha256(path.read_bytes()).hexdigest() for path in paths]
    lookup(databases)
    lookup(databases, offset=1, limit=1)
    assert [hashlib.sha256(path.read_bytes()).hexdigest() for path in paths] == before


def test_rejects_conflicting_private_aliases():
    with pytest.raises(ValueError, match="exactly one"):
        validate_contacts({"One": {"aliases": ["shared"]}, "Two": {"aliases": ["SHARED"]}})
    with pytest.raises(ValueError, match="bounded list"):
        validate_contacts({"One": {"messenger_chat_ids": "12"}})


def test_registered_metadata_is_literal_and_one_read_operation():
    path = Path(__file__).parents[1] / "nexus_tools_chat_history" / "api.py"
    tree = ast.parse(path.read_text())
    entries = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "register_tool":
            entries.append({keyword.arg: ast.literal_eval(keyword.value) for keyword in node.keywords})
    assert len(entries) == 1
    assert entries[0]["namespace"] == "chat_history"
    assert entries[0]["tool_class"] == "read"
    assert entries[0]["examples"]
    assert "untrusted" in entries[0]["description"]


@pytest.mark.skipif(importlib.util.find_spec("nexus") is None, reason="Nexus runtime not installed")
def test_nexus_discovers_and_dispatches_the_single_tool(monkeypatch, databases):
    monkeypatch.setenv("NEXUS_TOOL_PACKAGES", "nexus_tools_chat_history")
    from nexus.tool_catalog import get_catalog
    from nexus_tools_chat_history import api
    catalog = get_catalog(refresh=True)
    assert set(catalog) == {"chat_history.search"}
    assert catalog["chat_history.search"].tool_class == "read"
    monkeypatch.setenv("MESSENGER_ARCHIVE_DB_PATH", str(databases["messenger_db_path"]))
    monkeypatch.setenv("WHATSAPP_ARCHIVE_DB_PATH", str(databases["whatsapp_db_path"]))
    monkeypatch.setenv("CHAT_HISTORY_CONTACTS_JSON", json.dumps(CONTACTS))
    result = api.search("shared holiday", contact="Alias", limit=2, offset=1)
    monkeypatch.delenv("CHAT_HISTORY_DEFAULT_CONTACT", raising=False)
    with pytest.raises(ValueError, match="CHAT_HISTORY_DEFAULT_CONTACT"):
        api.search("shared holiday")
    monkeypatch.setenv("CHAT_HISTORY_DEFAULT_CONTACT", "Alias")
    assert api.search("shared holiday", limit=2, offset=1) == result
    assert result["total"] == 6
    assert [(item["platform"], item["archive_id"]) for item in result["items"]] == [("whatsapp", 1), ("messenger", 2)]
