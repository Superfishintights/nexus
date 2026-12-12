"""Local-only synthetic approval and access history checks."""

from concurrent.futures import ThreadPoolExecutor
from io import StringIO
import json
import sys

import pytest

from nexus import access_log as log


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path / "private" / "events.sqlite3"
    monkeypatch.setenv("NEXUS_ENV_FILE", str(tmp_path / "empty.env"))
    monkeypatch.setenv("NEXUS_ACCESS_DB", str(path))
    return path


def grant(monkeypatch, data='{"title":"private note","items":[2,1]}', ttl=120):
    monkeypatch.setattr(sys, "stdin", StringIO(data))
    log.main(["grant", "--caller", "assistant", "--profile", "media",
              "--operation", "movies.add", "--ttl", str(ttl)])


def consume(caller="assistant", profile="media", operation="movies.add", args=None):
    return log.consume_approval(caller, profile, operation,
                                {"items": [2, 1], "title": "private note"} if args is None else args)


def test_exact_one_use_and_no_plaintext(store, monkeypatch, capsys):
    grant(monkeypatch)
    grant(monkeypatch)
    assert b"private note" not in store.read_bytes()
    assert not consume(caller="someone-else")
    assert not consume(profile="other")
    assert not consume(operation="movies.remove")
    assert not consume(args={"items": [1, 2], "title": "private note"})
    assert not consume(args={"title": "private note"})
    assert consume()
    assert not consume()
    log.main(["history"])
    assert "private note" not in capsys.readouterr().out
    assert store.stat().st_mode & 0o777 == 0o600
    assert store.parent.stat().st_mode & 0o777 == 0o700


def test_concurrent_consumers_spend_once(store, monkeypatch):
    grant(monkeypatch)
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(lambda _: consume(), range(16))) == 1


def test_expiry_and_revoke(store, monkeypatch):
    monkeypatch.setattr(log.time, "time", lambda: 500)
    grant(monkeypatch, ttl=20)
    monkeypatch.setattr(log.time, "time", lambda: 520)
    assert not consume()
    grant(monkeypatch)
    log.main(["revoke", "--caller", "assistant"])
    assert not consume()


def test_history_filter_retention_and_redaction(store, monkeypatch, capsys):
    monkeypatch.setattr(log, "_MAX_EVENTS", 3)
    for decision in ("granted", "denied", "would_block", "allowed"):
        log.event("assistant", "media", "movies.add", decision, reason="wrong_profile", duration_ms=42)
    log.main(["history", "--problems", "--caller", "assistant"])
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r["decision"] for r in rows] == ["would_block", "denied"]
    assert all(r["duration_ms"] == 42 and r["reason"] == "wrong_profile" for r in rows)
    log.event("assistant", "media", "movies.add?token=private", "error", reason="Bearer private")
    log.main(["history"])
    text = capsys.readouterr().out
    assert "private" not in text and "denied" not in text
    assert len(text.splitlines()) == 3


def test_disabled_or_unavailable_history_never_grants(store, monkeypatch, caplog):
    monkeypatch.delenv("NEXUS_ACCESS_DB")
    log.event("assistant", "media", "movies.add", "allowed")
    assert not consume()
    assert not store.exists()
    monkeypatch.setenv("NEXUS_ACCESS_DB", str(store))
    grant(monkeypatch)
    store.chmod(0o644)
    log.event("assistant", "media", "movies.add", "allowed")
    assert not consume()
    assert "private note" not in caplog.text
    assert "history unavailable" in caplog.text


@pytest.mark.parametrize("data,ttl", [
    ("{}", 0), ("{}", 601), ("[]", 60), ('{"n":1,"n":2}', 60),
    ('{"n":NaN}', 60), ("private note", 60),
])
def test_bad_grant_redacts_input(store, monkeypatch, capsys, data, ttl):
    with pytest.raises(SystemExit):
        grant(monkeypatch, data, ttl)
    assert "private note" not in capsys.readouterr().err
    assert not consume()


def test_concurrent_history_and_grant(store, monkeypatch, capsys):
    log.event("assistant", "media", "movies.add", "allowed")
    grant(monkeypatch)
    assert log.has_approval("assistant", "media", "movies.add",
                            {"items": [2, 1], "title": "private note"})
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = [pool.submit(log.event, "assistant", "media", "movies.add", "completed")
                for _ in range(50)]
        assert sum(pool.map(lambda _: consume(), range(10))) == 1
        for job in jobs:
            job.result()
    log.main(["history", "--limit", "100"])
    assert capsys.readouterr().out.count('"completed"') == 50
