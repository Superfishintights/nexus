"""Build a persistent, selected set of Nexus packs for the local Compose project."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

# Explicit inclusion keeps a new source folder from changing existing installations.
PACKS = tuple(
    """
agent_memory audiobookshelf bazarr jira n8n nzbget playtomic portainer prowlarr
qbittorrent radarr sabnzbd sonarr starling tautulli vaultwarden waha
google_calendar google_docs google_drive google_forms google_gmail google_people
google_script google_sheets google_slides google_tasks vikunja ticktick chaptarr
whatsapp_archive messenger_archive chat_history matchi homeassistant
phone_notifications gocardless karakeep web gramps
""".split()
)
PREFIX = "nexus_tools_"
OVERRIDE = "compose.override.yaml"


class SelectionError(ValueError):
    """An error that does not include any configuration contents."""


def ordered(names):
    unknown = set(names).difference(PACKS)
    if unknown:
        raise SelectionError("Unknown pack. Use 'nexus list' to see supported names.")
    return [p for p in PACKS if p in names]


def packages(names):
    return [PREFIX + name for name in ordered(names)]


def _override(names):
    """A normal Compose override so later rebuilds use the same selection."""
    names = ordered(names)
    if not names:
        return None
    joined = ",".join(packages(names))
    if len(names) == len(PACKS):
        build = {"target": "full"}
        tag = "full"
    else:
        target = "selected-vault" if "vaultwarden" in names else "selected"
        build = {"target": target, "args": {"NEXUS_PACKS": joined}}
        tag = "packs-" + hashlib.sha256(joined.encode()).hexdigest()[:16]
    return {
        "x-nexus-installed": names,
        "services": {
            "nexus": {
                "image": "${COMPOSE_PROJECT_NAME:-nexus}-http:" + tag,
                "build": build,
                "environment": {"NEXUS_TOOL_PACKAGES": joined},
            }
        },
    }


def _current(root):
    if os.getenv("COMPOSE_FILE") or any(
        os.path.lexists(root / name)
        for name in (
            "compose.override.yml",
            "docker-compose.override.yml",
            "docker-compose.override.yaml",
        )
    ):
        raise SelectionError(
            "Custom Compose files found. Use the explicit Docker build targets."
        )
    path = root / OVERRIDE
    if not os.path.lexists(path):
        return []
    if path.is_file() and not path.is_symlink() and path.stat().st_size < 16384:
        try:
            config = json.loads(path.read_bytes())
            names = config["x-nexus-installed"]
            if isinstance(names, list) and names and config == _override(names):
                return names
        except (ValueError, KeyError, TypeError):
            pass
    raise SelectionError(
        "Existing Compose override is not managed by Nexus. It was left in place."
    )


@contextlib.contextmanager
def _lock(root):
    # Lock the checkout itself so two builds cannot overwrite each other's selection.
    import fcntl

    fd = os.open(root, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SelectionError("Another Nexus build is in progress.") from None
        yield
    finally:
        os.close(fd)


def _build(root, current, selected):
    compose = ["docker", "compose", "-f", "compose.yaml"]
    desired = _override(selected)
    temporary = None
    try:
        if desired:
            with tempfile.NamedTemporaryFile(
                dir=root,
                mode="w",
                encoding="utf-8",
                prefix=".nexus-build-",
                suffix=".yaml",
                delete=False,
            ) as f:
                temporary = Path(f.name)
                json.dump(desired, f, indent=2)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            compose.extend(["-f", temporary.name])
        subprocess.run([*compose, "build", "nexus"], cwd=root, check=True)
        if _current(root) != current:
            raise SelectionError(
                "Selection changed during the build. The override was left in place."
            )
        if temporary:
            os.replace(temporary, root / OVERRIDE)
        elif current:
            (root / OVERRIDE).unlink()
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="nexus", description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser(
        "list", help="show available packs and the saved build selection"
    )
    for action in ("install", "remove"):
        sub = commands.add_parser(
            action, help=action + " packs in the local Docker image"
        )
        sub.add_argument("packs", nargs="*", metavar="PACK")
        sub.add_argument("--all", action="store_true", help="select every active pack")
        sub.add_argument(
            "--start",
            action="store_true",
            help="also start or replace just the Nexus service",
        )
    args = parser.parse_args(argv)
    root = Path.cwd()
    if not all(
        (root / p).is_file()
        for p in ("compose.yaml", "Dockerfile", "scripts/install_docker_packs.py")
    ):
        parser.error(
            "Run this command on the host in the root of a Nexus source checkout."
        )
    try:
        with _lock(root):
            current = _current(root)
            if args.action == "list":
                for name in sorted(PACKS):
                    print(("selected  " if name in current else "available ") + name)
                return 0
            if args.all == bool(args.packs):
                parser.error("Choose one or more pack names, or use --all.")
            targets = set(PACKS if args.all else ordered(args.packs))
            selected = ordered(
                set(current) | targets
                if args.action == "install"
                else set(current) - targets
            )
            for module in packages(selected):
                if not (root / "tool_packs" / module / "pyproject.toml").is_file():
                    raise SelectionError("Missing pack source for " + module)
            _build(root, current, selected)
            print(
                "Built " + (", ".join(selected) or "Nexus core only") + ".", flush=True
            )
            start = ["docker", "compose", "-f", "compose.yaml"]
            if selected:
                start.extend(["-f", OVERRIDE])
            start.extend(["up", "-d", "--no-build", "--no-deps", "--wait", "nexus"])
            if args.start:
                subprocess.run(start, cwd=root, check=True)
            else:
                print("Run '" + " ".join(start) + "' to use the image.")
        return 0
    except SelectionError as exc:
        print(str(exc), file=sys.stderr)
    except subprocess.CalledProcessError as exc:
        print(
            "Compose failed during "
            + ("startup." if "up" in exc.cmd else "build. Selection unchanged."),
            file=sys.stderr,
        )
    except OSError as exc:
        print(
            f"Cannot complete the local build ({exc.strerror}). Check Docker and checkout permissions.",
            file=sys.stderr,
        )
    return 1
