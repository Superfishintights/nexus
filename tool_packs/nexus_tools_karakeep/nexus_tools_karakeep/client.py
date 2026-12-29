"""Authenticated Karakeep API v1 requests."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from nexus.config import get_setting


def web_url(value: str) -> str:
    try:
        url = urlsplit(value)
        if (
            url.scheme in ("http", "https")
            and url.hostname
            and url.username is None
            and not any(c.isspace() for c in value)
            and url.port != 0
        ):
            return value
    except (TypeError, ValueError, AttributeError):
        pass
    raise ValueError("Expected an HTTP or HTTPS URL without embedded credentials")


def request(
    path: str, *, params: dict | None = None, body: dict | None = None
) -> dict[str, Any]:
    base = (get_setting("KARAKEEP_BASE_URL") or "").rstrip("/")
    key_file = get_setting("KARAKEEP_API_KEY_FILE")
    if key_file:
        try:
            key = Path(key_file).read_text().strip()
        except (OSError, UnicodeError):
            raise ValueError("Cannot read KARAKEEP_API_KEY_FILE") from None
    else:
        key = (get_setting("KARAKEEP_API_KEY") or "").strip()
    if not base or not key:
        raise ValueError(
            "Set KARAKEEP_BASE_URL and KARAKEEP_API_KEY or KARAKEEP_API_KEY_FILE"
        )
    if "?" in web_url(base) or "#" in base:
        raise ValueError("Remove the query or fragment from KARAKEEP_BASE_URL")
    if not base.endswith("/api/v1"):
        base += "/api/v1"

    # Do not follow redirects or expose request headers, URLs or server error bodies.
    hint = " Check the bookmark before retrying." if body is not None else ""
    try:
        response = httpx.request(
            "POST" if body is not None else "GET",
            f"{base}/{path}",
            params=params,
            json=body,
            headers={"Authorization": f"Bearer {key}"},
            timeout=15,
            follow_redirects=False,
            trust_env=False,
        )
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        raise RuntimeError("Karakeep request failed." + hint) from None
    if not response.is_success:
        raise RuntimeError(f"Karakeep returned HTTP {response.status_code}." + hint)
    try:
        result = response.json()
    except ValueError:
        result = None
    if not isinstance(result, dict) or key in response.text:
        raise RuntimeError("Unexpected Karakeep response." + hint)
    if path == "bookmarks" and body is not None:
        result["created"] = response.status_code == 201
    return result
