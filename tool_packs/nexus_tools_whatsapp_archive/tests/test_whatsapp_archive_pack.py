"""Integration checks for the actual Nexus discovery and read-only boundary."""
import importlib.util
import sqlite3

import pytest

pytestmark = pytest.mark.skipif(importlib.util.find_spec("nexus") is None, reason="Nexus core not installed")


def test_catalog_is_six_literal_read_tools(monkeypatch):
    monkeypatch.setenv("NEXUS_TOOL_PACKAGES", "nexus_tools_whatsapp_archive")
    from nexus.tool_catalog import get_catalog
    tools = get_catalog(refresh=True)
    expected = {"whatsapp_archive." + name for name in
                ["search", "get_context", "get_message", "list_chats", "coverage", "changes"]}
    assert set(tools) == expected
    for name, spec in tools.items():
        assert spec.tool_class == "read"
        assert "untrusted" in spec.description
        assert spec.examples


def test_configuration_cannot_create_database(monkeypatch, tmp_path):
    from nexus_tools_whatsapp_archive.client import call_store
    missing = tmp_path / "missing.sqlite"
    monkeypatch.setenv("WHATSAPP_ARCHIVE_DB_PATH", str(missing))
    with pytest.raises(ValueError, match="existing absolute file"):
        call_store("coverage")
    assert not missing.exists()
    monkeypatch.delenv("WHATSAPP_ARCHIVE_DB_PATH")
    with pytest.raises(ValueError, match="required"):
        call_store("coverage")


def test_write_operation_is_rejected():
    from nexus_tools_whatsapp_archive.client import call_store
    with pytest.raises(ValueError, match="Unsupported"):
        call_store("init_schema")


def test_opened_store_rejects_writes_and_closes(monkeypatch, tmp_path):
    """A hostile method cannot mutate DB even through the wrapper connection."""
    from nexus_tools_whatsapp_archive import client
    db = tmp_path / "archive.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE proof (value TEXT)")
    real_class = client.ArchiveStore
    opened = []

    class InspectedStore(real_class):
        def __init__(self, *args, **kwargs):
            assert kwargs["readonly"] is True
            super().__init__(*args, **kwargs)
            opened.append(self)
        def coverage(self):
            # Core is deliberately called rather than replacing the connection.
            connection = next(v for v in vars(self).values() if isinstance(v, sqlite3.Connection))
            with pytest.raises(sqlite3.OperationalError):
                connection.execute("INSERT INTO proof VALUES ('should not write')")
            return {"readonly": True}

    monkeypatch.setattr(client, "ArchiveStore", InspectedStore)
    monkeypatch.setenv("WHATSAPP_ARCHIVE_DB_PATH", str(db))
    assert client.call_store("coverage") == {"readonly": True}
    connection = next(v for v in vars(opened[0]).values() if isinstance(v, sqlite3.Connection))
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connection.execute("SELECT 1")
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT count(*) FROM proof").fetchone()[0] == 0


def test_policy_denies_other_namespaces(monkeypatch):
    from nexus.tool_policy import get_active_tool_policy
    monkeypatch.setenv("NEXUS_TOOL_POLICY_PRESET", "")
    monkeypatch.setenv("NEXUS_TOOL_POLICY_MODE", "restricted")
    monkeypatch.setenv("NEXUS_ALLOWED_TOOL_NAMESPACES", "whatsapp_archive")
    monkeypatch.setenv("NEXUS_ALLOWED_TOOLS", "")
    monkeypatch.setenv("NEXUS_ALLOWED_TOOL_CLASSES", "")
    policy = get_active_tool_policy()
    assert policy.check_canonical("whatsapp_archive.search", namespace="whatsapp_archive", tool_class="read")
    assert not policy.check_canonical("waha.get_messages", namespace="waha", tool_class="read")


def test_five_tools_query_real_archive_without_changes(monkeypatch, tmp_path):
    from nexus_tools_whatsapp_archive.store import ArchiveStore
    from nexus_tools_whatsapp_archive import api
    db = tmp_path / "archive.sqlite"
    writer = ArchiveStore(db)
    writer.init_schema()
    source = writer.register_source("test", "synthetic fixture")
    writer.upsert_chat("test", "111@c.us", "Fixture chat")
    identifiers = []
    for i, text in enumerate(["before", "holiday receipt", "after"]):
        identifiers.append(writer.upsert_message({
            "account_id": "test", "chat_id": "111@c.us", "wa_id": str(i),
            "timestamp_ms": 1700000000000 + i * 1000, "text": text,
        }, source))
    writer.close()
    original = db.read_bytes()
    monkeypatch.setenv("WHATSAPP_ARCHIVE_DB_PATH", str(db))
    assert api.search("receipt")["items"][0]["id"] == identifiers[1]
    assert api.get_message(identifiers[1])["text"] == "holiday receipt"
    context = api.get_context(identifiers[1], before=1, after=1)
    assert [m["text"] for m in context["before"]] == ["before"]
    assert [m["text"] for m in context["after"]] == ["after"]
    assert api.list_chats("Fixture")["total"] == 1
    assert api.coverage()
    assert db.read_bytes() == original
