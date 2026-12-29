"""One configured Gramps Web account. No per-call credentials or external destinations."""

from __future__ import annotations

import ssl
import time
from functools import lru_cache
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

import httpx

from nexus.config import get_setting


class Gramps:
    def __init__(self, url: str, user: str, password: str, ca_file: str):
        parsed = urlsplit(url)
        if (
            parsed.scheme not in {"https", "http"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.query
            or parsed.fragment
            or not user
            or not password
        ):
            raise ValueError(
                "Configure GRAMPS_URL, GRAMPS_USERNAME and GRAMPS_PASSWORD or GRAMPS_PASSWORD_FILE"
            )
        self.base = url if url.endswith("/api") else url + "/api"
        self.user, self.password = user, password
        self.verify = ssl.create_default_context(cafile=ca_file) if ca_file else True
        self.token = ""
        self.expiry = 0.0
        self.lock = Lock()

    def _send(self, method: str, path: str, **options) -> httpx.Response:
        try:
            return httpx.request(
                method,
                self.base + "/" + path,
                timeout=20,
                follow_redirects=False,
                trust_env=False,
                verify=self.verify,
                **options,
            )
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            hint = (
                " Verify the tree before retrying."
                if method != "GET" and path != "token/"
                else ""
            )
            raise RuntimeError("Gramps request failed." + hint) from None

    def _login(self) -> str:
        with self.lock:
            if time.monotonic() < self.expiry:
                return self.token
            credentials = {"username": self.user, "password": self.password}
            response = self._send("POST", "token/", json=credentials)
            # Gramps allows one login per second. Nexus runs some calls in separate processes.
            if response.status_code == 429:
                time.sleep(1.1)
                response = self._send("POST", "token/", json=credentials)
            if not response.is_success:
                raise RuntimeError(
                    f"Gramps authentication returned HTTP {response.status_code}"
                )
            try:
                token = response.json()["access_token"]
            except (ValueError, KeyError, TypeError):
                token = None
            if not isinstance(token, str) or not token:
                raise RuntimeError("Invalid Gramps authentication response")
            self.token = token
            self.expiry = time.monotonic() + 300
            return token

    def request(self, path: str, method: str = "GET", *, headers=None, **options):
        token = self._login()
        response = self._send(
            method,
            path,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept-Encoding": "identity",
                **(headers or {}),
            },
            **options,
        )
        if response.status_code == 401:
            self.expiry = 0.0
        if response.status_code == 412:
            raise RuntimeError("Gramps record changed. Read it again before editing.")
        hint = " Verify the tree before retrying." if method != "GET" else ""
        if not response.is_success:
            raise RuntimeError(f"Gramps returned HTTP {response.status_code}." + hint)
        try:
            data = response.json()
        except ValueError:
            data = None
        if not isinstance(data, (dict, list)) or token in response.text:
            raise RuntimeError("Unexpected Gramps response." + hint)
        return data, response.headers


@lru_cache(maxsize=1)
def _client(url, user, password, ca_file):
    return Gramps(url, user, password, ca_file)


def get_client() -> Gramps:
    password_file = get_setting("GRAMPS_PASSWORD_FILE")
    if password_file:
        try:
            password = Path(password_file).read_text().strip()
        except (OSError, UnicodeError):
            raise ValueError("Cannot read GRAMPS_PASSWORD_FILE") from None
    else:
        password = get_setting("GRAMPS_PASSWORD") or ""
    return _client(
        (get_setting("GRAMPS_URL") or "").rstrip("/"),
        get_setting("GRAMPS_USERNAME") or "",
        password,
        get_setting("GRAMPS_CA_FILE") or "",
    )
