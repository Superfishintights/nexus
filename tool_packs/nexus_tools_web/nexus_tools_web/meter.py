"""Local-only accounting. Never collect URLs, terms, headers, sessions or results."""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

ROOT = Path("/run/nexus-state/web-tools")


def source() -> str:
    """Use the authenticated Nexus caller as a local reporting label only."""
    from nexus import access

    caller = access.current()
    return caller.name if caller else "local"


def event(provider, units=1):
    """Count one actual dispatch or hosted reservation. Never block a tool on telemetry."""
    try:
        if not ROOT.is_dir() or ROOT.is_symlink() or ROOT.stat().st_mode & 0o077:
            return
        agent = os.environ.get("NEXUS_WEB_SOURCE") or source()
        stamp = int(time.time())
        with closing(sqlite3.connect(ROOT / "activity.sqlite", timeout=0.15)) as db:
            with db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS usage(ts INTEGER, agent TEXT, route TEXT, units INTEGER)"
                )
                db.execute("CREATE INDEX IF NOT EXISTS usage_time ON usage(ts)")
                db.execute("DELETE FROM usage WHERE ts < ?", (stamp - 40 * 86400,))
                db.execute(
                    "INSERT INTO usage VALUES(?,?,?,?)", (stamp, agent, provider, units)
                )
    except Exception:
        pass
