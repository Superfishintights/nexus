"""Synthetic sources only. No service credentials or live provider calls."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import socket
import subprocess
import sys
import threading

import pytest

from nexus import (
    source_check as check,
    source_fetch as reader,
    source_monitor as monitor,
)
from nexus.http_auth import NexusBearerVerifier
from nexus.source_fetch import SourceError
from nexus.tool_catalog import ToolSpec

PACK = "nexus_tools_sample"


def manifest(tmp_path, *sources):
    path = tmp_path / "sources.json"
    path.write_text(
        json.dumps({"format": 1, "state": "state", "sources": list(sources)})
    )
    return path


def source(**extra):
    return {
        "id": "stock",
        "pack": PACK,
        "kind": "openapi",
        "file": "stock.json",
        **extra,
    }


def document(path, *routes, limit=5):
    detail = {
        "responses": {"200": {"description": "OK"}},
        "parameters": [{"in": "query", "name": "limit", "schema": {"maximum": limit}}],
    }
    path.write_text(
        json.dumps({"openapi": "3.0.0", "paths": {p: {"get": detail} for p in routes}})
    )


@pytest.fixture
def installation(tmp_path, monkeypatch):
    tool = ToolSpec("sample.get", PACK + ".get", "GET /stock", "(limit: int = 5)")
    entries = {tool.name: tool}
    monkeypatch.setattr(check.catalog, "get_tool_package_names", lambda: [PACK])
    monkeypatch.setattr(check.catalog, "get_catalog", lambda **kw: dict(entries))
    monkeypatch.setattr(check.catalog, "get_catalog_problems", lambda: ())
    monkeypatch.setattr(check, "_module_files", lambda pack: {"get.py": "one"})
    monkeypatch.setattr(
        check.catalog, "discoverable_specs", lambda rows, **kw: list(rows)
    )
    spec = tmp_path / "stock.json"
    document(spec, "/stock", "/obsolete")
    config = manifest(tmp_path, source())
    return config, spec, entries


def accept(config):
    report = check.run(config, "check")
    check.run(config, "accept", expect=report["candidate"])
    return report["candidate"]


def test_empty_core_has_no_changes_and_cannot_discard_a_baseline(
    installation, monkeypatch
):
    config, spec, _ = installation
    manifest(spec.parent)
    with monkeypatch.context() as no_packs:
        no_packs.setattr(check.catalog, "get_tool_package_names", lambda: ())
        report = check.run(config, "check")
        assert report["result"] == "current" and report["changes"] == {}
        assert report["totals"]["packs"] == report["totals"]["visible"] == 0
        assert check.run(config, "status") == report
    prior = accept(config)
    monkeypatch.setattr(check.catalog, "get_tool_package_names", lambda: ())
    report = check.run(config, "check", if_due=True)
    assert report["result"] == "incomplete" and report["accepted"] == prior
    assert list(report["changes"]) == ["catalogue"]


def test_extra_operations_changes_removal_and_recovery(installation):
    config, spec, tools = installation
    old = accept(config)
    assert check.run(config, "check")["result"] == "current"
    assert check.run(config, "check", if_due=True)["result"] == "recent"
    document(spec, "/stock", "/restock", limit=20)
    tools["sample.get"] = replace(
        tools["sample.get"], signature="(limit: int = 20)", tool_class="write"
    )
    result = check.run(config, "check")
    assert result["result"] == "review"
    patch = result["changes"]["stock"]
    assert patch["added"] == ["GET /restock"] and patch["removed"] == ["GET /obsolete"]
    assert patch["changed"] == {"GET /stock": ["parameters"]}
    native = result["changes"]["pack:" + PACK]["changed"]["sample.get"]
    assert "effect" in native and "signature" in native
    assert result["coverage"][PACK]["registered"] == 1 and result["accepted"] == old
    assert check.run(config, "status")["changes"] == result["changes"]
    candidate = result["candidate"]
    with pytest.raises(SourceError, match="stale"):
        check.run(config, "accept", expect=old)
    check.run(config, "accept", expect=candidate)
    assert check.run(config, "status")["result"] == "current"
    with pytest.raises(SourceError, match="stale"):
        check.run(config, "rollback", expect=old)
    assert check.run(config, "rollback", expect=candidate)["accepted"] == old
    assert check.run(config, "status")["changes"] == result["changes"]
    # Acceptance and recovery only change private evidence.
    assert list(tools) == ["sample.get"] and tools["sample.get"].tool_class == "write"


def test_unavailable_sources_are_not_deletions_or_acknowledgeable(installation):
    config, spec, _ = installation
    original = accept(config)
    spec.unlink()
    report = check.run(config, "check")
    assert report["candidate"] is None and report["result"] == "incomplete"
    assert report["changes"] == {
        "stock": {"status": "unavailable", "reason": "unavailable"}
    }
    with pytest.raises(SourceError, match="incomplete"):
        check.run(config, "accept", expect=original)
    spec.write_text('{"openapi":"3.0.0","paths":{}}')
    assert (
        check.run(config, "check")["changes"]["stock"]["reason"] == "invalid_contract"
    )
    document(spec, "/stock", "/obsolete")
    assert check.run(config, "check")["result"] == "current"


def test_seed_and_binding_change(installation):
    config, spec, _ = installation
    document(spec.parent / "old.json", "/stock")
    manifest(spec.parent, source(seed="old.json"))
    initial = check.run(config, "check", seed=True)
    check.run(config, "accept", expect=initial["candidate"])
    assert check.run(config, "check", if_due=True)["changes"]["stock"]["added"] == [
        "GET /obsolete"
    ]
    with pytest.raises(SourceError, match="already_initialised"):
        check.run(config, "check", seed=True)
    manifest(spec.parent, source(file="old.json"))
    assert check.run(config, "status")["result"] == "configuration_changed"
    with pytest.raises(SourceError, match="configuration_changed"):
        check.run(config, "accept", expect=initial["candidate"])
    assert check.run(config, "check")["changes"]["stock"]["binding_changed"]
    manifest(spec.parent)
    assert check.run(config, "check")["changes"]["stock"]["status"] == "source_removed"


@pytest.mark.parametrize("source_kind", ["document", "routes", "mcp"])
def test_source_modes_and_digests_only(installation, source_kind):
    config, spec, _ = installation
    manifest(spec.parent, source(kind=source_kind))
    if source_kind == "mcp":
        spec.write_text(
            json.dumps(
                {
                    "tools": [
                        {
                            "name": "list",
                            "inputSchema": {"type": "object"},
                            "description": "private upstream payload",
                        }
                    ]
                }
            )
        )
    else:
        spec.write_text(
            json.dumps(
                {
                    "paths": {
                        "/items": {"get": {"description": "private upstream payload"}}
                    }
                }
            )
        )
    accept(config)
    for f in (spec.parent / "state").glob("*.json"):
        assert "private upstream payload" not in f.read_text()
        assert not f.stat().st_mode & 0o077
    spec.write_text(spec.read_text().replace("payload", "changed"))
    assert check.run(config, "check")["changes"]["stock"]["changed"]


def test_busy_unsafe_and_duplicate_config(installation):
    config, spec, _ = installation
    folder = config.parent / "state"
    with (
        check._exclusive(folder),
        pytest.raises(SourceError, match="check_in_progress"),
    ):
        check.run(config, "check")
    folder.chmod(0o755)
    with pytest.raises(SourceError, match="private"):
        check.run(config, "check")
    manifest(spec.parent, source(), source())
    with pytest.raises(SourceError, match="invalid_config"):
        check.configuration(config)
    link = spec.with_name("link")
    link.symlink_to(spec)
    with pytest.raises(OSError):
        reader.read_file(link)


@pytest.mark.parametrize(
    "body", [b'{"x":2,"x":1}', b'{"x":1e999}', b'{"x":NaN}', b"[]", b""]
)
def test_invalid_documents(body):
    with pytest.raises(SourceError):
        reader.decode(body)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.org/spec",
        "file:///etc/example",
        "https://name@example.org/s",
        "https://example.org/spec?private=data",
        "https://example.org/s#fragment",
        "https://example.org:444/doc",
        "https://example.org/x\r\nextra",
        "https://local/doc",
    ],
)
def test_urls_are_anonymous_and_fixed(url):
    with pytest.raises(SourceError):
        reader.public_url(url)


def test_mixed_public_private_dns_rejected(monkeypatch):
    def resolve(*args):
        return [(None, None, None, None, (ip, 443)) for ip in ("1.1.1.1", "127.0.0.1")]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    with pytest.raises(SourceError, match="non_public_address"):
        reader._public_address("fixture.invalid")


@pytest.mark.parametrize(
    "status,length,body",
    [
        (302, 0, b""),
        (401, 0, b""),
        (403, 0, b""),
        (200, 100, b"short"),
        (200, reader.MAX_DOCUMENT + 1, b""),
    ],
)
def test_http_response_controls(monkeypatch, status, length, body):
    class Sample:
        def __init__(self, *a, **kwargs):
            self.status = status
            self.content = [body, b""]

        def request(self, method, path, headers):
            assert method == "GET" and path == "/catalog"
            assert {h.lower() for h in headers} == {
                "accept",
                "user-agent",
                "accept-encoding",
            }

        def getresponse(self):
            return self

        def getheader(self, key, default=None):
            return str(length) if key == "Content-Length" else default

        def read1(self, n):
            return self.content.pop(0)

        def close(self):
            pass

    monkeypatch.setattr(reader, "_DocumentConnection", Sample)
    with pytest.raises(SourceError):
        reader.fetch("https://fixture.invalid/catalog")


def test_on_use_requires_authentication_and_never_forwards_context(
    monkeypatch, tmp_path
):
    config = manifest(tmp_path)
    monkeypatch.setenv("NEXUS_SOURCE_CONFIG", str(config))
    monkeypatch.setenv("NEXUS_TOOL_PACKAGES", PACK)
    monkeypatch.setenv("PRIVATE_DEMO_VAR", "do-not-inherit")
    monkeypatch.setattr("nexus.http_auth.access.clients", lambda: {})
    runs = []
    done = threading.Event()

    def probe(command, **kwargs):
        runs.append((command, kwargs))
        done.set()
        return subprocess.CompletedProcess(
            command, 0, stdout=b'{"result":"recent","checked_at":1}'
        )

    monkeypatch.setattr(monitor.subprocess, "run", probe)
    verifier = NexusBearerVerifier(["synthetic-only"])
    assert asyncio.run(verifier.verify_token("wrong")) is None
    assert not runs
    assert asyncio.run(verifier.verify_token("synthetic-only"))
    assert done.wait(2)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: verifier._source_monitor.notice(), range(48)))
    assert len(runs) == 1
    command, options = runs[0]
    assert command[0] == sys.executable and "--if-due" in command
    assert options["env"]["NEXUS_TOOL_PACKAGES"] == PACK
    assert "PRIVATE_DEMO_VAR" not in options["env"] and "synthetic-only" not in str(
        runs
    )
    monkeypatch.setenv("NEXUS_SOURCE_CONFIG", "")
    assert monitor.OnUse.configured() is None


def test_current_installation_uses_ast_and_never_imports_a_provider(
    tmp_path, monkeypatch
):
    pkg = tmp_path / PACK
    pkg.mkdir()
    (pkg / "__init__.py").write_text(
        """NEXUS_NAMESPACES = [{"name":"sample", "display_name":"Sample", "description":"Inspect test rows."}]
raise RuntimeError('do not import')
"""
    )
    (
        pkg / "api.py"
    ).write_text("""@register_tool(namespace='sample', description='List sample rows.', tool_class='read')
def list_rows(): return []
""")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setenv("NEXUS_TOOL_PACKAGES", PACK)
    monkeypatch.setenv("NEXUS_CATALOG_IMMUTABLE", "0")
    monkeypatch.setattr(check.catalog, "_CATALOG", None)
    assert check._native([PACK])["pack:" + PACK]["visible"] == 1
    assert PACK not in sys.modules


@pytest.mark.parametrize(
    "flag",
    [
        {"complete": False},
        {"hasMore": True},
        {"nextPageToken": "second"},
        {"nextCursor": "cursor"},
        {"total": 2},
        {"totalCount": 2},
        {"total": True},
        {"total": 1, "totalCount": 2},
        {"truncated": True},
        {"partial": True},
        {"error": "unavailable"},
        {"paths": {"/stock": {"get": {}}}},
        {"paths": {"/stock": {"GET": {"summary": "x"}}}},
        {"paths": {"/stock": {"get": {"summary": "x"}, "$ref": "#/other"}}},
    ],
)
def test_incomplete_routes_never_remove_or_accept(installation, flag):
    config, spec, _ = installation
    manifest(spec.parent, source(kind="routes"))
    prior = accept(config)
    document(spec, "/stock")
    spec.write_text(json.dumps({**json.loads(spec.read_bytes()), **flag}))
    report = check.run(config, "check")
    assert report["candidate"] is None and report["result"] == "incomplete"
    assert report["changes"]["stock"]["status"] == "unavailable"
    assert "removed" not in report["changes"]["stock"]
    with pytest.raises(SourceError):
        check.run(config, "accept", expect=prior)


def test_expired_review_requires_fresh_observation(installation, monkeypatch):
    config, _, _ = installation
    report = check.run(config, "check")
    monkeypatch.setattr(check, "_now", lambda: report["checked_at"] + check.INTERVAL)
    assert check.run(config, "status")["candidate"] is None
    with pytest.raises(SourceError, match="stale_candidate"):
        check.run(config, "accept", expect=report["candidate"])
    assert check.run(config, "check", if_due=True)["checked_at"] > report["checked_at"]


@pytest.mark.parametrize("kind", ["openapi", "routes"])
@pytest.mark.parametrize("count", ["totalCount", "total"])
def test_reported_total_counts_methods_before_metadata(installation, kind, count):
    config, spec, _ = installation
    manifest(spec.parent, source(kind=kind))
    data = json.loads(spec.read_bytes())
    data[count] = 3
    data["paths"]["/stock"]["post"] = {"summary": "Create"}
    spec.write_text(json.dumps(data))
    initial = check.run(config, "check")
    assert initial["changes"]["stock"]["operations"] == 3
    assert initial["coverage"][PACK]["checks"]["stock"]["definitions"] == 3
    prior = accept(config)
    del data["paths"]["/stock"]["post"]
    spec.write_text(json.dumps(data))
    report = check.run(config, "check")
    assert report["candidate"] is None and report["accepted"] == prior
    assert report["changes"]["stock"]["status"] == "unavailable"
    assert "removed" not in report["changes"]["stock"]


@pytest.mark.parametrize("location", ["file", "lowercase", "uppercase"])
def test_effective_batch_setting_invalidates_review_and_cooldown(
    installation, monkeypatch, location
):
    config, spec, entries = installation
    entries["sample.get"] = replace(
        entries["sample.get"], tool_class="read", class_inferred=False
    )
    setting = "NEXUS_BATCH_READ_TOOLS"
    env = spec.parent / "fixture.env"
    monkeypatch.setenv("NEXUS_ENV_FILE", str(env))
    monkeypatch.delenv(setting, raising=False)
    monkeypatch.delenv(setting.lower(), raising=False)
    prior = accept(config)
    document(spec, "/stock", "/new")
    proposed = check.run(config, "check")["candidate"]
    if location == "file":
        env.write_text(setting + "=sample.get\n")
    else:
        monkeypatch.setenv(
            setting if location == "uppercase" else setting.lower(), "sample.get"
        )
    assert check.run(config, "status")["result"] == "configuration_changed"
    with pytest.raises(SourceError, match="configuration_changed"):
        check.run(config, "accept", expect=proposed)
    report = check.run(config, "check", if_due=True)
    assert report["accepted"] == prior and report["candidate"] != proposed
    assert report["changes"]["pack:" + PACK]["changed"]["sample.get"] == ["batch"]


def test_budget_stops_new_work_before_serializing_a_full_snapshot(
    installation, monkeypatch
):
    config, spec, _ = installation
    accept(config)
    manifest(spec.parent, *(source(id="stock" + str(i)) for i in range(22)))
    calls = []
    original = check._source

    def count(src, seed):
        calls.append(src["id"])
        return original(src, seed)

    monkeypatch.setattr(check, "_source", count)
    native = check._native([PACK])
    monkeypatch.setattr(
        check, "MAX_INVENTORY", check._charge(100000, native) * -1 + 100001
    )
    report = check.run(config, "check")
    assert 1 <= len(calls) <= 4
    assert report["candidate"] is None and report["totals"]["unavailable"] == 22
    assert "inventory_limit" == report["changes"]["stock21"]["reason"]


def test_broken_scan_does_not_appear_current_or_drop_old_tools(
    installation, monkeypatch
):
    config, _, _ = installation
    baseline = accept(config)
    monkeypatch.setattr(
        check.catalog, "get_catalog_problems", lambda: ("fixture problem",)
    )
    report = check.run(config, "check")
    assert report["result"] == "incomplete" and report["candidate"] is None
    assert list(report["changes"]) == ["catalogue"]
    assert check.run(config, "status")["accepted"] == baseline


@pytest.mark.parametrize("elapsed", [0, 30, 81000])
def test_cooldown_uses_receipt_time_and_never_restarts_from_zero(monkeypatch, elapsed):
    instance = monitor.OnUse("/example")
    now = 1234567
    monkeypatch.setattr(monitor.time, "time", lambda: now)
    monkeypatch.setattr(monitor.time, "monotonic", lambda: 345.0)

    def checked(*args, **kwargs):
        return subprocess.CompletedProcess(
            args,
            0,
            stdout=json.dumps(
                {"result": "recent", "checked_at": now - elapsed}
            ).encode(),
        )

    monkeypatch.setattr(monitor.subprocess, "run", checked)
    instance._check()
    assert instance._next == 345.0 + check.INTERVAL - elapsed


@pytest.mark.parametrize(
    "first,second,reason",
    [
        (["2606:4700:4700::1111"], ["1.1.1.1"], None),
        (["2606:4700:4700::1111"], ["10.1.2.3", "1.1.1.1"], "non_public_address"),
        (["2606:4700:4700::1111"], [], "no_public_ipv4"),
        (["::1"], None, "non_public_address"),
        (["::ffff:1.1.1.1"], None, "non_public_address"),
        (["1.1.1.1", "127.0.0.1"], None, "non_public_address"),
        (["1.1.1.1"], None, None),
    ],
)
def test_missing_a_record_uses_one_checked_lookup(monkeypatch, first, second, reason):
    calls = []

    def resolve(host, port, family, socktype):
        calls.append(family)
        assert (host, port, socktype) == ("fixture.invalid", 443, socket.SOCK_STREAM)
        values = first if len(calls) == 1 else second
        return [(family, socktype, 0, "", (ip, port)) for ip in values]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    if reason:
        with pytest.raises(SourceError, match=reason):
            reader._public_address("fixture.invalid")
    else:
        assert reader._public_address("fixture.invalid") == "1.1.1.1"
    assert calls == [socket.AF_UNSPEC] + (
        [socket.AF_INET] if second is not None else []
    )


def test_new_check_revision_keeps_reviewed_reference_and_refreshes(
    installation, monkeypatch
):
    config, _, _ = installation
    baseline = accept(config)
    monkeypatch.setattr(check, "CHECK_REVISION", check.CHECK_REVISION + 1)
    assert check.run(config, "status")["result"] == "configuration_changed"
    refreshed = check.run(config, "check", if_due=True)
    assert refreshed["result"] == "current"
    assert refreshed["accepted"] == refreshed["candidate"] == baseline
    assert check.run(config, "check", if_due=True)["result"] == "recent"
