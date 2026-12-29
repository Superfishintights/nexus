"""Shared free-only metering and bounded, non-redirecting HTTPS for hosted tools."""
from __future__ import annotations

from contextlib import closing
import http.client
import json
from pathlib import Path
import sqlite3
import time
import uuid

from .config import setting

_LOCATION = Path("/run/nexus-state/web-tools")
_LIMITS = {"FIRECRAWL": 900, "BROWSERBASE": 3300}  # credits, seconds over 32 days
_HOSTS = {"FIRECRAWL": "api.firecrawl.dev", "BROWSERBASE": "api.browserbase.com"}


class Unavailable(Exception):
    """Only static, safe-to-return reasons. Never include upstream text or URLs."""


def key(name: str) -> str:
    if setting(name + "_FREE_ONLY") != "1":
        return ""
    return setting(name + "_API_KEY")


def reserve(name: str, units: int) -> None:
    """Reserve the maximum before dispatch. Keep reservations on uncertain outcomes."""
    try:
        _LOCATION.mkdir(mode=0o700, exist_ok=True)
        if _LOCATION.is_symlink() or _LOCATION.stat().st_mode & 0o077:
            raise Unavailable("Private quota directory required.")
        with closing(sqlite3.connect(_LOCATION / "hosted.sqlite", timeout=2)) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE IF NOT EXISTS quota(provider TEXT, stamp INTEGER, units INTEGER)")
                now = int(time.time())
                db.execute("DELETE FROM quota WHERE stamp < ?", (now - 32 * 86400,))
                used = db.execute("SELECT coalesce(sum(units),0) FROM quota WHERE provider=?", (name,)).fetchone()[0]
                if used + units > _LIMITS[name]:
                    raise Unavailable("Local free allowance exhausted. No automatic overages.")
                db.execute("INSERT INTO quota VALUES (?,?,?)", (name, now, units))
        from .meter import event
        event("alexandria" if name == "FIRECRAWL" else "browserbase", units)
    except (OSError, sqlite3.Error):
        raise Unavailable("Free allowance meter unavailable.") from None


def failure(code, status: int) -> Unavailable:
    if code == "THIRD_PARTY_DATA_TERMS_REQUIRED":
        return Unavailable("Third-party data terms require account owner review in Firecrawl.")
    if code == "paid_plan_required" or status == 402:
        return Unavailable("Operation unavailable on the free plan or credits exhausted.")
    if status in (401, 403):
        return Unavailable("Provider refused access. Check free account and permissions.")
    if status == 429:
        return Unavailable("Provider quota or rate limit reached.")
    return Unavailable("Hosted provider did not complete this request. Check usage before retrying.")


def request(name: str, token: str, path: str, body: dict | None = None, timeout: int = 5) -> dict:
    headers = {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": "public-research"}
    if name == "BROWSERBASE":
        headers["X-BB-API-Key"] = token
    else:
        headers["Authorization"] = "Bearer " + token
        headers["x-request-id"] = str(uuid.uuid4())
    with closing(http.client.HTTPSConnection(_HOSTS[name], timeout=timeout)) as conn:
        conn.request("GET" if body is None else "POST", path, json.dumps(body) if body is not None else None, headers)
        with conn.getresponse() as response:
            raw = response.read(1_048_577)
            if len(raw) > 1_048_576:
                raise Unavailable("Hosted provider response too large.")
            try:
                obj = json.loads(raw)
            except ValueError:
                raise failure(None, response.status) from None
            if not isinstance(obj, dict):
                raise failure(None, response.status)
            if not 200 <= response.status < 300 or obj.get("success") is False:
                raise failure(obj.get("code"), response.status)
            return obj
