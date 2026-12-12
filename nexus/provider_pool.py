"""Bounded subprocess reuse for operator-selected, account-independent reads.

Each subprocess has a single outstanding request. Only the trusted provider
entrypoint runs here. Snippet workers never own or inherit these sockets.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from importlib.machinery import PathFinder
from pathlib import Path
from typing import Any, Mapping

from .env import _default_env_file_paths, get_setting
from .tool_catalog import ToolSpec
from .tool_policy import ToolPolicy, is_batch_read


_SELECTOR = re.compile(
    r"\b(?:account|session|profile|connection|tenant|credential|auth|api_key|token|base_url)\w*\b",
    re.IGNORECASE,
)


def _setting(name: str, default: int) -> int:
    try:
        return max(0, int(get_setting(name) or default))
    except ValueError:
        return default


def _selected_names() -> set[str]:
    selected = get_setting("NEXUS_POOLED_READ_TOOLS") or ""
    return {name.strip() for name in selected.split(",") if name.strip()}


def _has_selector(value: object) -> bool:
    if isinstance(value, dict):
        return any(_SELECTOR.search(str(k)) or _has_selector(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_has_selector(v) for v in value)
    return False


def pool_size(spec: ToolSpec, args: tuple[object, ...], kwargs: dict[str, object]) -> int:
    """Opt in by exact name. A read label alone never enables reuse."""
    if os.name != "posix" or spec.tool_class != "read" or spec.alias_of:
        return 0
    if spec.name not in _selected_names():
        return 0
    if not is_batch_read(spec.name, spec):
        return 0
    # A positional argument can select an account as well. Exclude these
    # operations entirely rather than guessing a connection from their values.
    if _SELECTOR.search(spec.signature) or _has_selector((args, kwargs)):
        return 0
    return min(32, _setting("NEXUS_PROVIDER_POOL_SIZE", 4))


def _caller() -> str | None:
    """Use the authenticated principal if the transport supplied one."""
    # Importing FastMCP on the non-MCP runner path adds significant startup cost.
    dependencies = sys.modules.get("fastmcp.server.dependencies")
    if dependencies is None:
        return "local"
    try:
        token = dependencies.get_access_token()
    except (AttributeError, TypeError, RuntimeError):
        return None  # Older or incompatible FastMCP auth context.
    if token is not None:
        # Nexus' verifier derives a separate client_id per authenticated token.
        client_id = getattr(token, "client_id", None)
        return "http:" + client_id if client_id else None
    try:
        dependencies.get_http_request()
    except RuntimeError:
        return "local"
    except AttributeError:
        return None
    return None  # Do not reuse a provider for an unidentified HTTP request.


def _stamp(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_ino, st.st_mtime_ns, st.st_size


def worker_key(
    spec: ToolSpec, policy: ToolPolicy, root: str, env: dict[str, str],
    catalog: Mapping[str, ToolSpec],
) -> tuple | None:
    caller = _caller()
    if caller is None:
        return None
    package = spec.module.partition(".")[0]
    package_spec = PathFinder.find_spec(package)
    if not package_spec or not package_spec.origin:
        return None
    source = Path(package_spec.origin)
    # A pack often puts every operation in its own module. Track the selected
    # modules together so different reads can share a worker and its client.
    files = {source, source.with_name("client.py"), Path(root) / ".env"}
    selected = _selected_names()
    if spec.name not in selected:
        return None
    for name in selected:
        other = catalog.get(name)
        if other and other.module.startswith(package + "."):
            path = source.parent.joinpath(*other.module.split(".")[1:])
            files.add(path.with_suffix(".py"))
    files.update(Path(root) / path for path in _default_env_file_paths())
    files.update(Path(root) / v for k, v in env.items() if k.endswith("_FILE") and v)
    # Never put the raw environment or credential material in a cache key.
    digest = hashlib.sha256(json.dumps(sorted(env.items())).encode()).digest()
    return (
        caller, policy, package, spec.name.partition(".")[0], digest,
        tuple((p, _stamp(p)) for p in sorted(files)),
    )


def _remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("Provider deadline expired")
    return seconds


class _Provider:
    def __init__(self, key: tuple, root: str, env: dict[str, str]) -> None:
        self.key = key
        self.count = 0
        self.expires = 0.0
        self.channel, child = socket.socketpair()
        try:
            with child:
                self.process = subprocess.Popen(
                    [sys.executable, "-m", "nexus.tool_execution_worker", "--persistent"],
                    stdin=child, stdout=child, stderr=subprocess.DEVNULL,
                    cwd=root, env=env, start_new_session=True,
                )
        except BaseException:
            self.channel.close()
            raise

    def stop(self) -> None:
        self.channel.close()
        if self.process.poll() is None:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.process.wait(timeout=1)

    def request(self, payload: dict[str, Any], deadline: float) -> dict[str, Any]:
        request_id = uuid.uuid4().hex
        wire = json.dumps({**payload, "requestId": request_id}).encode() + b"\n"
        self.channel.settimeout(_remaining(deadline))
        self.channel.sendall(wire)
        data = bytearray()
        while True:
            self.channel.settimeout(_remaining(deadline))
            chunk = self.channel.recv(65536)
            if not chunk:
                raise ConnectionError("Provider exited without replying")
            data.extend(chunk)
            if b"\n" in chunk:
                break
        reply = json.loads(data)
        if not isinstance(reply, dict) or reply.get("requestId") != request_id:
            raise ConnectionError("Mismatched provider reply")
        if not (
            (reply.get("success") is True and "result" in reply)
            or (reply.get("success") is False and isinstance(reply.get("error"), dict))
        ):
            raise ConnectionError("Invalid provider reply")
        _remaining(deadline)
        self.count += 1
        return reply


class ProviderPool:
    """One process-wide capacity limit, with exclusive leases and idle eviction."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._idle: list[_Provider] = []
        self._busy = 0
        self._generation = 0
        self._reaper: threading.Thread | None = None

    def _evict(self) -> None:
        for worker in self._idle.copy():
            if worker.expires <= time.monotonic() or worker.process.poll() is not None:
                self._idle.remove(worker)
                worker.stop()

    def _reap(self) -> None:
        with self._condition:
            while self._idle:
                self._evict()
                if self._idle:
                    wake_at = min(w.expires for w in self._idle)
                    self._condition.wait(max(0.0, wake_at - time.monotonic()))
            self._reaper = None

    def invoke(
        self, *, key: tuple, root: str, env: dict[str, str], payload: dict[str, Any],
        size: int, deadline: float,
    ) -> dict[str, Any]:
        with self._condition:
            while self._busy >= size:
                self._condition.wait(_remaining(deadline))
            _remaining(deadline)
            self._evict()
            worker = next((w for w in reversed(self._idle) if w.key == key), None)
            if worker is not None:
                self._idle.remove(worker)
            while len(self._idle) + self._busy >= size:
                self._idle.pop(0).stop()
            self._busy += 1
            generation = self._generation

        reusable = False
        try:
            if worker is None:
                worker = _Provider(key, root, env)
            response = worker.request(payload, deadline)
            reusable = (
                response["success"]
                and worker.count < _setting("NEXUS_PROVIDER_MAX_REQUESTS", 100)
            )
            return response
        finally:
            with self._condition:
                self._busy -= 1
                self._condition.notify_all()
                if worker is not None:
                    idle = min(86400, _setting("NEXUS_PROVIDER_IDLE_SECONDS", 120))
                    if not reusable or generation != self._generation or not idle:
                        worker.stop()
                    else:
                        worker.expires = time.monotonic() + idle
                        self._idle.append(worker)
                        if self._reaper is None:
                            self._reaper = threading.Thread(
                                target=self._reap, name="nexus-provider-idle", daemon=True,
                            )
                            self._reaper.start()

    def close(self) -> None:
        with self._condition:
            self._generation += 1
            while self._idle:
                self._idle.pop().stop()
            self._condition.notify_all()
