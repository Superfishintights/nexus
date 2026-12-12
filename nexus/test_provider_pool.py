"""Regression tests for the provider pool and the code worker bridge."""
from __future__ import annotations

import os
import sys
import textwrap
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from nexus import access, runner, tool_catalog
from nexus.tool_policy import ToolPolicy


@pytest.fixture
def pack(tmp_path, monkeypatch):
    runner.shutdown_persistent_worker()
    package = tmp_path / "provider_fixture"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "fixture.py").write_text(textwrap.dedent("""
        from nexus.tool_registry import register_tool
        from nexus.env import get_setting
        from pathlib import Path
        import os, time

        @register_tool(name="fixture.get_item", aliases=["fixture.lookup"], tool_class="read")
        def get_item(x=0, delay=0, marker="", fail=False, crash=False, barrier=""):
            if marker:
                with Path(marker).open("a") as f:
                    f.write("start\\n")
            if fail:
                raise ValueError("fixture error")
            if crash:
                os._exit(2)
            if barrier:
                d = Path(barrier)
                (d / str(x)).touch()
                while len(list(d.iterdir())) < 4:
                    time.sleep(.01)
            time.sleep(delay)
            if marker:
                with Path(marker).open("a") as f:
                    f.write("end\\n")
            return [os.getpid(), x, get_setting("FIXTURE_LABEL")]

        @register_tool(name="fixture.change_item", tool_class="write")
        def change_item(marker=""):
            if marker:
                with Path(marker).open("a") as f:
                    f.write("committed\\n")
                os._exit(2)
            return [os.getpid()]

        @register_tool(name="fixture.account_info", tool_class="read")
        def account_info(account="default"):
            return [os.getpid(), account]
    """), encoding="utf-8")
    (package / "other.py").write_text(textwrap.dedent("""
        from nexus.tool_registry import register_tool
        import os

        @register_tool(name="fixture.get_status", tool_class="read")
        def get_status():
            return [os.getpid()]
    """), encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setenv(tool_catalog.TOOL_PACKAGES_ENV, "provider_fixture")
    monkeypatch.setenv("NEXUS_ENV_FILE", str(tmp_path / "settings"))
    monkeypatch.delenv("FIXTURE_LABEL", raising=False)
    reads = "fixture.get_item,fixture.account_info,fixture.get_status"
    monkeypatch.setenv("NEXUS_BATCH_READ_TOOLS", reads)
    monkeypatch.setenv(
        "NEXUS_POOLED_READ_TOOLS", reads + ",fixture.change_item",
    )
    monkeypatch.setenv("NEXUS_PROVIDER_POOL_SIZE", "4")
    monkeypatch.setenv("NEXUS_PROVIDER_MAX_REQUESTS", "100")
    monkeypatch.setenv("NEXUS_PROVIDER_IDLE_SECONDS", "120")
    monkeypatch.setattr(tool_catalog, "_CATALOG", None)
    monkeypatch.setattr(tool_catalog, "_FILE_CACHE", {})
    catalog = tool_catalog.get_catalog(refresh=True)

    def invoke(name="fixture.get_item", policy=ToolPolicy(), budget=5, **kwargs):
        return runner.invoke_operation(
            name, (), kwargs, policy=policy, catalog=catalog,
            deadline_monotonic=time.monotonic() + budget,
        )
    try:
        yield invoke
    finally:
        runner.shutdown_persistent_worker()
        for name in list(sys.modules):
            if name == "provider_fixture" or name.startswith("provider_fixture."):
                sys.modules.pop(name)


@pytest.mark.skipif(os.name != "posix", reason="POSIX provider reuse")
def test_pool_rechecks_policy_and_isolates_config(pack, monkeypatch, tmp_path):
    (tmp_path / "settings").write_text("FIXTURE_LABEL=initial\n")
    first = pack(x="🐍" * 50000)
    assert first[1:] == ["🐍" * 50000, "initial"]
    assert pack("fixture.lookup", x=1) == [first[0], 1, "initial"]
    assert pack("fixture.get_status") == [first[0]]
    assert pack(x={"params": {"session": "other"}})[0] != first[0]
    assert pack(policy=ToolPolicy(name="other"))[0] != first[0]
    with pytest.raises(KeyError):
        pack(policy=ToolPolicy(mode="restricted", denied_tools=frozenset({"fixture.get_item"})))
    (tmp_path / "settings").write_text("FIXTURE_LABEL=changed after first call\n")
    changed = pack()
    assert changed[0] != first[0] and changed[2] == "changed after first call"
    monkeypatch.setenv("FIXTURE_LABEL", "new environment")
    assert pack()[2] == "new environment"
    for name in ("fixture.change_item", "fixture.account_info"):
        assert pack(name)[0] != pack(name)[0]
    monkeypatch.setenv("NEXUS_POOLED_READ_TOOLS", "*")
    assert pack()[0] != pack()[0]
    monkeypatch.setenv("NEXUS_POOLED_READ_TOOLS", "fixture.get_item")
    monkeypatch.setenv("NEXUS_BATCH_READ_TOOLS", "fixture.get_status")
    assert pack()[0] != pack()[0]
    monkeypatch.setenv("NEXUS_BATCH_READ_TOOLS", "fixture.get_item")
    monkeypatch.setenv("NEXUS_PROVIDER_POOL_SIZE", "0")
    assert pack()[0] != pack()[0]


@pytest.mark.skipif(os.name != "posix", reason="POSIX provider reuse")
def test_provider_source_update_restarts_shared_pack(pack, tmp_path):
    pid = pack()[0]
    source = tmp_path / "provider_fixture" / "other.py"
    source.write_text(source.read_text().replace("[os.getpid()]", "[os.getpid(), 'updated']"))
    value = pack("fixture.get_status")
    assert value[0] != pid and value[1] == "updated"
    assert pack()[0] == value[0]


def test_write_is_not_repeated_if_provider_dies_after_commit(pack, tmp_path):
    marker = tmp_path / "write_attempts"
    with pytest.raises(runner.RunnerExecutionError) as exc:
        pack("fixture.change_item", marker=str(marker))
    assert exc.value.details.error_type == "ToolProcessError"
    assert marker.read_text() == "committed\n"


@pytest.mark.skipif(os.name != "posix", reason="POSIX provider reuse")
def test_stdio_env_file_controls_pool(pack, monkeypatch, tmp_path):
    for setting in (
        "NEXUS_POOLED_READ_TOOLS", "NEXUS_BATCH_READ_TOOLS", "NEXUS_PROVIDER_POOL_SIZE",
        "NEXUS_PROVIDER_MAX_REQUESTS", "NEXUS_PROVIDER_IDLE_SECONDS",
    ):
        monkeypatch.delenv(setting)
    assert pack()[0] != pack()[0]  # Off until explicitly selected.
    settings = tmp_path / "settings"
    settings.write_text(
        "NEXUS_POOLED_READ_TOOLS=fixture.get_item\n"
        "NEXUS_BATCH_READ_TOOLS=fixture.get_item\n"
        "NEXUS_PROVIDER_POOL_SIZE=1\n"
        "NEXUS_PROVIDER_MAX_REQUESTS=2\n"
        "NEXUS_PROVIDER_IDLE_SECONDS=60\n"
    )
    pid = pack()[0]
    assert pack()[0] == pid
    assert pack()[0] != pid
    with settings.open("a") as f:
        f.write("NEXUS_PROVIDER_IDLE_SECONDS=0\n")
    assert pack()[0] != pack()[0]
    monkeypatch.setenv("NEXUS_PROVIDER_IDLE_SECONDS", "60")
    assert pack()[0] == pack()[0]
    monkeypatch.setenv("NEXUS_PROVIDER_POOL_SIZE", "0")
    assert pack()[0] != pack()[0]


@pytest.mark.skipif(os.name != "posix", reason="POSIX provider reuse")
def test_pool_separates_authenticated_callers(pack, monkeypatch):
    token = SimpleNamespace(client_id="one", claims={"nexus_legacy": True})
    dependencies = SimpleNamespace(
        get_access_token=lambda: token,
        get_http_request=lambda: object(),
    )
    monkeypatch.setitem(sys.modules, "fastmcp.server.dependencies", dependencies)
    first = pack()[0]
    assert pack()[0] == first
    token.client_id = "two"
    assert pack()[0] != first
    token.client_id = None
    assert pack()[0] != pack()[0]
    token.claims = {}
    with pytest.raises(access.Blocked):
        pack()
    dependencies.get_access_token = lambda: None
    with pytest.raises(access.Blocked):
        pack()


@pytest.mark.skipif(os.name != "posix", reason="POSIX provider reuse")
@pytest.mark.parametrize("args,expected", [
    (dict(delay=0.5, budget=0.15), "ExecutionTimeout"),
    (dict(crash=True), "ToolProcessError"),
    (dict(fail=True), "ValueError"),
])
def test_failed_call_discards_worker_and_never_retries(pack, tmp_path, args, expected):
    first = pack()[0]
    marker = tmp_path / "attempts"
    with pytest.raises(runner.RunnerExecutionError) as exc:
        pack(marker=str(marker), **args)
    assert exc.value.details.error_type == expected
    assert pack()[0] != first
    if "delay" in args:
        time.sleep(args["delay"])
    assert marker.read_text() == "start\n"


@pytest.mark.skipif(os.name != "posix", reason="POSIX provider reuse")
def test_pool_capacity_and_deadline(pack, tmp_path, monkeypatch):
    monkeypatch.setenv("NEXUS_PROVIDER_POOL_SIZE", "1")
    marker = tmp_path / "active"
    with ThreadPoolExecutor(max_workers=1) as ex:
        future = ex.submit(pack, marker=str(marker), delay=0.4)
        end = time.monotonic() + 3
        while not marker.exists() and time.monotonic() < end:
            time.sleep(.01)
        assert marker.exists()
        with pytest.raises(runner.RunnerExecutionError) as exc:
            pack(budget=0.04)
        assert exc.value.details.timed_out
        assert future.result()[0] == pack()[0]


@pytest.mark.skipif(os.name != "posix", reason="POSIX provider reuse")
def test_lifetime_and_shutdown(pack, monkeypatch):
    monkeypatch.setenv("NEXUS_PROVIDER_MAX_REQUESTS", "2")
    first = pack()[0]
    assert pack()[0] == first
    second = pack()[0]
    assert second != first
    runner.shutdown_persistent_worker()
    assert pack()[0] != second
    monkeypatch.setenv("NEXUS_PROVIDER_IDLE_SECONDS", "1")
    pid = pack()[0]
    end = time.monotonic() + 3
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(.05)
    else:
        pytest.fail("Idle worker was not reaped")


def test_shared_bridge_serializes_concurrent_calls(pack):
    result = runner.run_user_code("""
from concurrent.futures import ThreadPoolExecutor
read = load_tool('fixture.get_item')
with ThreadPoolExecutor(max_workers=4) as pool:
    RESULT = [v[1] for v in pool.map(read, range(12))]
""")
    assert result.result == list(range(12))


@pytest.mark.skipif(os.name != "posix", reason="POSIX provider reuse")
def test_parallel_requests_reuse_distinct_slots(pack, tmp_path):
    def read(x):
        barrier = tmp_path / str(x // 4)
        barrier.mkdir(exist_ok=True)
        return pack(x=x, barrier=str(barrier))

    with ThreadPoolExecutor(max_workers=4) as ex:
        first = list(ex.map(read, range(4)))
        second = list(ex.map(read, range(4, 8)))
    assert [r[1] for r in first + second] == list(range(8))
    assert len({r[0] for r in first}) == 4
    assert {r[0] for r in first} == {r[0] for r in second}
