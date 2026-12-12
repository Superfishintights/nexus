"""Synthetic checks for the Nexus catalog and archive read boundary."""

import ast
import importlib.util
from pathlib import Path
import sqlite3

import pytest


PACKAGE = Path(__file__).resolve().parents[1] / "nexus_tools_messenger_archive"
OPERATIONS = {"search", "get_message", "get_context", "list_chats", "coverage"}
HAS_NEXUS = importlib.util.find_spec("nexus") is not None
needs_nexus = pytest.mark.skipif(not HAS_NEXUS, reason="Nexus core not installed")


def test_five_tools_have_literal_read_metadata():
    tree = ast.parse((PACKAGE / "api.py").read_text())
    metadata = {}
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call):
                continue
            if not isinstance(decorator.func, ast.Name):
                continue
            if decorator.func.id != "register_tool":
                continue
            metadata[node.name] = {
                keyword.arg: ast.literal_eval(keyword.value)
                for keyword in decorator.keywords
            }
    assert set(metadata) == OPERATIONS
    for entry in metadata.values():
        assert entry["namespace"] == "messenger_archive"
        assert entry["tool_class"] == "read"
        assert "untrusted" in entry["description"]
        assert entry["examples"]
        assert not entry.get("aliases")


@needs_nexus
def test_catalog_discovers_exactly_five_read_tools(monkeypatch):
    monkeypatch.setenv("NEXUS_TOOL_PACKAGES", "nexus_tools_messenger_archive")
    from nexus.tool_catalog import get_catalog

    catalog = get_catalog(refresh=True)
    assert set(catalog) == {"messenger_archive." + name for name in OPERATIONS}
    assert all(spec.tool_class == "read" for spec in catalog.values())
    assert all(spec.examples for spec in catalog.values())


@needs_nexus
@pytest.mark.parametrize(
    ("operation", "arguments", "expected"),
    [
        ("search", {"query": "receipt", "chat_id": 12, "sender": "Fixture", "after_ms": 1700000000000, "before_ms": 1700000001000, "limit": 4, "offset": 2}, {"query": "receipt", "chat_id": 12, "sender": "Fixture", "after_ms": 1700000000000, "before_ms": 1700000001000, "limit": 4, "offset": 2}),
        ("get_message", {"message_id": 123}, {"message_id": 123}),
        ("get_context", {"message_id": 123, "before": 2, "after": 3}, {"message_id": 123, "before": 2, "after": 3}),
        ("list_chats", {"query": "Fixture", "limit": 4, "offset": 2}, {"query": "Fixture", "limit": 4, "offset": 2}),
        ("coverage", {"chat_id": 12}, {"chat_id": 12}),
    ],
)
def test_api_preserves_dispatch_arguments(monkeypatch, operation, arguments, expected):
    from nexus_tools_messenger_archive import api

    calls = []

    def record(name, **kwargs):
        calls.append((name, kwargs))
        return {"synthetic": True}

    monkeypatch.setattr(api, "call_store", record)
    assert getattr(api, operation)(**arguments) == {"synthetic": True}
    assert calls == [(operation, expected)]


@needs_nexus
def test_configuration_rejects_missing_relative_and_directory_paths(monkeypatch, tmp_path):
    from nexus_tools_messenger_archive.client import call_store

    monkeypatch.delenv("MESSENGER_ARCHIVE_DB_PATH", raising=False)
    with pytest.raises(ValueError, match="required"):
        call_store("coverage")
    missing = tmp_path / "missing.sqlite"
    for value in [str(missing), "relative.sqlite", str(tmp_path)]:
        monkeypatch.setenv("MESSENGER_ARCHIVE_DB_PATH", value)
        with pytest.raises(ValueError, match="existing absolute file"):
            call_store("coverage")
    assert not missing.exists()


@needs_nexus
@pytest.mark.parametrize("operation", ["init_schema", "execute", "close", "__dict__"])
def test_client_rejects_nonread_dispatch(operation):
    from nexus_tools_messenger_archive.client import call_store

    with pytest.raises(ValueError, match="Unsupported archive operation"):
        call_store(operation)


@needs_nexus
@pytest.mark.parametrize("fail_operation", [False, True])
def test_readonly_connection_rejects_writes_and_closes(monkeypatch, tmp_path, fail_operation):
    from nexus_tools_messenger_archive import client

    database = tmp_path / "archive.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE proof (value TEXT)")
        connection.execute("PRAGMA user_version=1")
    original = database.read_bytes()
    real_store = client.ArchiveStore
    opened = []

    class InspectedStore(real_store):
        def __init__(self, *args, **kwargs):
            assert kwargs["readonly"] is True
            super().__init__(*args, **kwargs)
            connection = next(
                value for value in vars(self).values()
                if isinstance(value, sqlite3.Connection)
            )
            opened.append(connection)

        def coverage(self, chat_id=None):
            with pytest.raises(sqlite3.OperationalError):
                opened[-1].execute("INSERT INTO proof VALUES ('must not write')")
            if fail_operation:
                raise LookupError("synthetic failure")
            return {"readonly": True}

    monkeypatch.setattr(client, "ArchiveStore", InspectedStore)
    monkeypatch.setenv("MESSENGER_ARCHIVE_DB_PATH", str(database))
    if fail_operation:
        with pytest.raises(LookupError, match="synthetic failure"):
            client.call_store("coverage")
    else:
        assert client.call_store("coverage") == {"readonly": True}
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        opened[-1].execute("SELECT 1")
    assert database.read_bytes() == original
