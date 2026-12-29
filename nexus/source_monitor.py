"""Optional, demand-driven source checks. Never put a provider on the authentication path."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from .source_check import DEFAULT_CONFIG, INTERVAL
from .env import get_setting

log = logging.getLogger(__name__)


def _command(path):
    return [
        sys.executable,
        "-I",
        "-B",
        "-m",
        "nexus.source_check",
        "check",
        "--if-due",
        "--brief",
        "--config",
        path,
    ]


def _environment():
    # Only the catalogue selection and read eligibility affect this audit.
    # Use a clean interpreter, without any caller, connection or login environment.
    env = {"PATH": os.defpath, "NEXUS_ENV_FILE": os.devnull, "LANG": "C.UTF-8"}
    for key in ("NEXUS_TOOL_PACKAGES", "NEXUS_BATCH_READ_TOOLS"):
        value = get_setting(key)
        if value:
            env[key] = value
    return env


class OnUse:
    """A verified connection can start one bounded check. No polling or timer."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self._next = 0.0

    @classmethod
    def configured(cls):
        path = os.environ.get("NEXUS_SOURCE_CONFIG", DEFAULT_CONFIG)
        if not path:
            return None
        try:
            if not os.path.isabs(path) or not Path(path).is_file():
                if "NEXUS_SOURCE_CONFIG" in os.environ:
                    log.warning("Nexus source checking has no readable configuration")
                return None
        except (ValueError, OSError):
            log.warning("Nexus source checking has no readable configuration")
            return None
        return cls(path)

    def notice(self):
        if time.monotonic() < self._next or not self._lock.acquire(blocking=False):
            return
        try:
            if time.monotonic() < self._next:
                return
            self._next = float("inf")
            try:
                threading.Thread(
                    target=self._check, name="nexus-sources", daemon=True
                ).start()
            except RuntimeError:
                log.warning("Nexus source check could not start")
                self._next = time.monotonic() + 3600
        finally:
            self._lock.release()

    def _check(self):
        # A restarted server may find a recent check on disk. Schedule the next
        # opportunity relative to that receipt, not relative to process start.
        delay = 3600
        try:
            result = subprocess.run(
                _command(self.path),
                env=_environment(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=150,
            )
            if result.returncode in (0, 2, 3):
                data = json.loads(result.stdout)
                checked = data.get("checked_at")
                now = time.time()
                if isinstance(checked, int) and 0 <= now - checked <= INTERVAL:
                    delay = max(1, INTERVAL - (now - checked))
                if result.returncode == 0:
                    return
                if result.returncode == 2:
                    log.warning(
                        "Nexus sources have changes to review. Run the source status command."
                    )
                    return
        except Exception:
            # Never log a source, environment or subprocess exception.
            pass
        finally:
            self._next = time.monotonic() + delay
        log.warning(
            "Nexus source check incomplete. Review source status and configuration."
        )
