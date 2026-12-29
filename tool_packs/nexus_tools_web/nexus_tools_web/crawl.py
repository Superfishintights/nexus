"""Bounded Firecrawl Local reads through a private Unix socket. No cloud retry."""

from __future__ import annotations

import json
import re
import socket
import time
from urllib.parse import urlsplit

_PROVIDER = "firecrawl-local"
_DEFAULT_SOCKET = "/run/nexus-state/firecrawl/firecrawl.sock"
_PUBLIC_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
_PRIVATE = (
    "localhost", "internal", "local", "lan", "home", "invalid", "example",
    "test", "onion", "arpa", "localdomain", "corp", "private",
)
_PATH = re.compile(r"/?[a-zA-Z0-9/_.~+,()!$&'*-]*")


def public_url(url: str, private_terms: str = "") -> bool:
    """Check anonymous input syntax. The worker also enforces public DNS and redirects."""
    if not isinstance(url, str) or len(url) > 1024 or not url.isascii() or not url.isprintable():
        return False
    if any(t.strip().lower() in url.lower() for t in private_terms.split(",") if t.strip()):
        return False
    if not url.startswith("https://") or "?" in url or "#" in url:
        return False
    try:
        parts = urlsplit(url)
        host = parts.netloc.lower()
    except ValueError:
        return False
    if len(host) > 253 or not _PUBLIC_HOST.fullmatch(host) or not _PATH.fullmatch(parts.path):
        return False
    if any(host == suffix or host.endswith("." + suffix) for suffix in _PRIVATE):
        return False
    # Keep ordinary hyphenated article slugs, reject dense opaque path tokens.
    if re.search(r"(?:^|/)(?:[0-9a-fA-F]{24,}|[a-zA-Z0-9_]{40,}|\.\.?)(?:/|$)", parts.path):
        return False
    return True


def _call(action: str, url: str = "", limit: int = 1) -> dict:
    from nexus.config import get_setting

    if action != "ready" and not public_url(url, get_setting("NEXUS_WEB_PRIVATE_TERMS") or ""):
        return {"ok": False, "error": "Use an anonymous public HTTPS URL without a query, fragment, credentials or port."}
    if type(limit) is not int or not 1 <= limit <= 5:
        return {"ok": False, "error": "limit must be an integer from 1 to 5."}
    started = time.monotonic()
    try:
        address = get_setting("NEXUS_FIRECRAWL_SOCKET") or _DEFAULT_SOCKET
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(1 if action == "ready" else 26)
            conn.connect(address)
            conn.sendall(json.dumps({"action": action, "url": url, "limit": limit}).encode() + b"\n")
            if action in ("read", "crawl"):
                from .meter import event
                event(action)
            with conn.makefile("rb") as stream:
                row = stream.readline(192 * 1024)
            if not row.endswith(b"\n"):
                raise ValueError("Incomplete or oversized reply")
            result = json.loads(row)
            if not isinstance(result, dict) or type(result.get("ok")) is not bool:
                raise ValueError("Invalid reply")
    except (OSError, ValueError):
        result = {"ok": False, "error": "Firecrawl Local is unavailable or timed out. No cloud fallback was used."}
    result.update(provider=_PROVIDER, elapsed_ms=round((time.monotonic() - started) * 1000))
    return result


def readiness() -> dict:
    return {"ready": _call("ready")["ok"], "provider": _PROVIDER}


def read(url: str) -> dict:
    """Read one public HTTPS page as bounded, untrusted Markdown."""
    return _call("read", url)


def crawl(url: str, limit: int = 5) -> dict:
    """Read up to five public pages under the starting URL, honouring robots.txt."""
    return _call("crawl", url, limit)
