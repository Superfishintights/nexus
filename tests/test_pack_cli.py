"""Offline checks for the host-side Docker pack selection command."""

import json
from pathlib import Path
import subprocess

import pytest

from nexus import pack_cli as cli


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("COMPOSE_FILE", raising=False)
    for name in ("compose.yaml", "Dockerfile", "scripts/install_docker_packs.py"):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.touch()
    for name in cli.packages(cli.PACKS):
        folder = tmp_path / "tool_packs" / name
        folder.mkdir(parents=True)
        (folder / "pyproject.toml").touch()
    calls = []

    def record(cmd, *, cwd, check):
        assert check and cwd == tmp_path
        if "build" in cmd and len(cmd) > 6:
            assert Path(cmd[5]).is_file()
        calls.append(cmd)

    monkeypatch.setattr(cli.subprocess, "run", record)
    return tmp_path, calls


def test_each_declared_pack_is_real_and_full_has_exact_active_set():
    root = Path(__file__).resolve().parents[1]
    folders = {p.parent.name for p in (root / "tool_packs").glob("*/pyproject.toml")}
    assert len(cli.PACKS) == len(set(cli.PACKS)) == 40
    assert set(cli.packages(cli.PACKS)) == folders - {
        "nexus_tools_agent_blackboard",
        "nexus_tools_google_common",
    }
    full = (
        (root / "Dockerfile")
        .read_text()
        .split(" AS full\n")[1]
        .split("FROM base AS core")[0]
    )
    assert "ENV NEXUS_TOOL_PACKAGES=" + ",".join(cli.packages(cli.PACKS)) + "\n" in full
    for name in cli.PACKS:
        build = cli._override([name])["services"]["nexus"]["build"]
        assert build["target"] == (
            "selected-vault" if name == "vaultwarden" else "selected"
        )
        assert build["args"] == {"NEXUS_PACKS": "nexus_tools_" + name}


def test_selection_accumulates_and_removal_returns_to_core(checkout):
    root, calls = checkout
    assert cli.main(["list"]) == 0 and not calls
    assert cli.main(["install", "sonarr", "sonarr"]) == 0
    assert cli._current(root) == ["sonarr"]
    assert cli.main(["install", "google_calendar", "vaultwarden"]) == 0
    assert cli._current(root) == ["sonarr", "vaultwarden", "google_calendar"]
    assert cli.main(["remove", "vaultwarden"]) == 0
    assert cli._current(root) == ["sonarr", "google_calendar"]
    assert cli.main(["install", "--all"]) == 0
    cfg = json.loads((root / cli.OVERRIDE).read_text())
    assert cfg["services"]["nexus"]["build"] == {"target": "full"}
    assert cli.main(["remove", "--all"]) == 0
    assert not (root / cli.OVERRIDE).exists()
    assert all(call[-2:] == ["build", "nexus"] for call in calls)
    assert not list(root.glob(".nexus-build-*"))


def test_only_explicit_start_can_recreate_the_one_service(checkout):
    root, calls = checkout
    assert cli.main(["install", "sonarr", "--start"]) == 0
    assert len(calls) == 2
    assert calls[-1][-6:] == ["up", "-d", "--no-build", "--no-deps", "--wait", "nexus"]
    assert cli._current(root) == ["sonarr"]


@pytest.mark.parametrize(
    "name",
    [
        "../sonarr",
        "not-a-pack",
        "nexus_tools_sonarr",
        "agent_blackboard",
        "google_common",
        "sonarr,web",
    ],
)
def test_no_unreviewed_pack_builds(checkout, name):
    root, calls = checkout
    assert cli.main(["install", "sonarr", name]) != 0
    assert not calls and not (root / cli.OVERRIDE).exists()


def test_failed_build_leaves_existing_selection_and_env(checkout, monkeypatch):
    root, _ = checkout
    assert cli.main(["install", "sonarr"]) == 0
    original = (root / cli.OVERRIDE).read_bytes()
    (root / ".env").write_text("FIXTURE=untouched\n")

    def fail(cmd, **kwargs):
        raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(cli.subprocess, "run", fail)
    assert cli.main(["install", "radarr", "--start"]) == 1
    assert (root / cli.OVERRIDE).read_bytes() == original
    assert (root / ".env").read_text() == "FIXTURE=untouched\n"
    assert not list(root.glob(".nexus-build-*"))


def test_refuse_custom_override_symlinks_and_parallel_builds(checkout):
    root, calls = checkout
    cfg = root / cli.OVERRIDE
    cfg.write_text("services: {}\n")
    assert cli.main(["install", "sonarr"]) == 1
    assert cfg.read_text() == "services: {}\n"
    cfg.unlink()
    cfg.symlink_to("somewhere-else")
    assert cli.main(["install", "sonarr"]) == 1
    cfg.unlink()
    with cli._lock(root):
        assert cli.main(["install", "sonarr"]) == 1
    assert not calls


def test_checkout_edits_during_build_survive(checkout, monkeypatch):
    root, _ = checkout

    def interfere(cmd, **kwargs):
        (root / cli.OVERRIDE).write_text("# operator change\n")

    monkeypatch.setattr(cli.subprocess, "run", interfere)
    assert cli.main(["install", "sonarr"]) == 1
    assert (root / cli.OVERRIDE).read_text() == "# operator change\n"


def test_compose_selection_ignores_old_runtime_entries(checkout, capsys):
    root, calls = checkout
    (root / ".env").write_text(
        "COMPOSE_FILE=compose.yaml\nNEXUS_TOOL_PACKAGES=nexus_tools_radarr\n"
    )
    assert cli.main(["install", "sonarr"]) == 0
    start = capsys.readouterr().out.split("Run '")[1].split("'")[0]
    assert start.startswith(
        "docker compose -f compose.yaml -f compose.override.yaml up "
    )
    config = json.loads((root / cli.OVERRIDE).read_bytes())
    assert (
        config["services"]["nexus"]["environment"]["NEXUS_TOOL_PACKAGES"]
        == "nexus_tools_sonarr"
    )
    assert cli.main(["install", "sonarr", "--start"]) == 0
    assert start == " ".join(calls[-1])
    assert cli.main(["remove", "--all", "--start"]) == 0
    assert cli.OVERRIDE not in calls[-1]
    original = (Path(__file__).resolve().parents[1] / "compose.yaml").read_text()
    assert 'NEXUS_TOOL_PACKAGES: ""' in original
