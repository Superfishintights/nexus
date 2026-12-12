"""Private, bounded JSON reads. The device append credential is never used."""
from __future__ import annotations

import ipaddress
import json
from pathlib import Path
import stat
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid

from nexus.config import get_setting

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
COVERAGE_STATES = frozenset({"pending", "reviewed", "equivalent", "mechanically_coalesced", "unavailable", "expired", "gap", "blocked"})


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "Private notification redirect refused", headers, fp)


def private_url(value):
    parsed = urllib.parse.urlsplit(value)
    try:
        address = ipaddress.ip_address(parsed.hostname or "")
    except ValueError:
        raise ValueError("Notification API URL must use a private or loopback IP address") from None
    allowed = address.is_loopback or any(address in net for net in (
        ipaddress.ip_network("10.0.0.0/8"), ipaddress.ip_network("172.16.0.0/12"),
        ipaddress.ip_network("192.168.0.0/16"), ipaddress.ip_network("fc00::/7")))
    if parsed.scheme not in {"http", "https"} or not allowed or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in {"", "/"}:
        raise ValueError("Notification API URL must be a private HTTP origin without credentials or path")
    return value.rstrip("/")


def private_secret_file(value):
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("Notification read token file must be absolute")
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid() or metadata.st_mode & 0o077:
        raise ValueError("Notification read token must be a private regular file owned by this runtime")
    secret = path.read_text().strip()
    if not secret or any(c in secret for c in "\r\n"):
        raise ValueError("Notification read token is empty or malformed")
    return secret


def uuid_id(value, label="item_id"):
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a UUID")
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        raise ValueError(f"{label} must be a UUID") from None
    if str(parsed) != value.lower():
        raise ValueError(f"{label} must be a canonical UUID")
    return str(parsed)


class PhoneNotificationsClient:
    def __init__(self, base_url, token, *, timeout_s=15):
        self.base_url = private_url(base_url)
        if not isinstance(token, str) or not token or any(c in token for c in "\r\n"):
            raise ValueError("A private notification read token is required")
        self.token = token
        self.timeout_s = timeout_s

    def _get(self, path, params=None):
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(url, headers={"Authorization": "Bearer " + self.token, "Accept": "application/json"}, method="GET")
        try:
            with urllib.request.build_opener(_NoRedirects()).open(request, timeout=self.timeout_s) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise RuntimeError("Notification read response exceeds the bounded limit")
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise RuntimeError("Notification API returned an invalid object")
            return result
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Private notification read failed with HTTP {exc.code}") from None
        except urllib.error.URLError:
            raise RuntimeError("Private notification read connection failed") from None

    def get_status(self):
        return self._get("/v1/phone-notifications/status")

    def list_items(self, *, cursor=0, limit=50, installation_id=None, active=None, coverage_state=None):
        if type(cursor) is not int or cursor < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("cursor must be nonnegative and limit must be 1-100")
        params = {"cursor": cursor, "limit": limit}
        if installation_id is not None:
            params["installation_id"] = uuid_id(installation_id, "installation_id")
        if active is not None:
            if type(active) is not bool:
                raise ValueError("active must be boolean")
            params["active"] = "true" if active else "false"
        if coverage_state is not None:
            if coverage_state not in COVERAGE_STATES:
                raise ValueError("Unknown coverage_state")
            params["coverage_state"] = coverage_state
        result = self._get("/v1/phone-notifications/items", params)
        if not isinstance(result.get("items"), list) or len(result["items"]) > limit or type(result.get("next_cursor")) is not int or result["next_cursor"] < cursor or type(result.get("has_more")) is not bool:
            raise RuntimeError("Notification API returned an invalid bounded page")
        return result

    def get_item(self, item_id):
        return self._get("/v1/phone-notifications/items/" + uuid_id(item_id))


def get_client():
    url = get_setting("PHONE_NOTIFICATIONS_URL") or ""
    token_file = get_setting("PHONE_NOTIFICATIONS_READ_TOKEN_FILE") or ""
    if not url or not token_file:
        raise ValueError("PHONE_NOTIFICATIONS_URL and PHONE_NOTIFICATIONS_READ_TOKEN_FILE are required")
    return PhoneNotificationsClient(url, private_secret_file(token_file))
