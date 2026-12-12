"""Authenticated GoCardless Bank Account Data transport. Never returns raw tokens."""
from __future__ import annotations

import json
import fcntl
import hashlib
import os
from contextlib import contextmanager
from pathlib import Path
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from nexus.config import get_setting

DEFAULT_URL = "https://bankaccountdata.gocardless.com/api/v2"


class GoCardlessError(RuntimeError):
    """Provider failure with a status code and a bounded, redacted detail."""

    def __init__(self, status: int | None, detail: str):
        self.status = status
        super().__init__(f"GoCardless HTTP {status}: {detail}" if status else f"GoCardless: {detail}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def path_id(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or value in (".", ".."):
        raise ValueError("A non-empty resource ID is required")
    if any(ord(c) < 32 for c in value) or any(c in value for c in "/\\?#%"):
        raise ValueError("Resource ID must be a single path segment")
    return urllib.parse.quote(value, safe="")


class GoCardlessClient:
    def __init__(self, secret_id: str, secret_key: str, *, base_url: str = DEFAULT_URL, timeout: float = 30, cache_file: str | None = None):
        if not secret_id or not secret_key:
            raise ValueError("Configure GOCARDLESS_SECRET_ID and GOCARDLESS_SECRET_KEY in private Nexus credentials")
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("GOCARDLESS_URL must be an HTTPS API URL without credentials or query")
        self.base_url = base_url.rstrip("/")
        self._secret_id, self._secret_key = secret_id, secret_key
        self.timeout = timeout
        self._cache_file = Path(cache_file).expanduser() if cache_file else None
        self._identity = hashlib.sha256((self.base_url + "\0" + secret_id + "\0" + secret_key).encode()).hexdigest()
        self._access = self._refresh = ""
        self._access_until = self._refresh_until = 0.0
        self._lock = threading.RLock()
        self._opener = urllib.request.build_opener(_NoRedirect())

    def _redact(self, value: str) -> str:
        for secret in (self._secret_id, self._secret_key, self._access, self._refresh):
            if secret:
                value = value.replace(secret, "[redacted]")
        return value[:800]

    def _send(self, method: str, endpoint: str, *, params=None, body=None, token: str | None = None) -> Any:
        if endpoint.startswith("/") or ":" in endpoint or any(x in endpoint for x in ("?", "#", "..")):
            raise ValueError("Endpoint must be a relative API path")
        url = self.base_url + "/" + endpoint
        query = {k: str(v).lower() if isinstance(v, bool) else v for k, v in (params or {}).items() if v is not None}
        if query:
            url += "?" + urllib.parse.urlencode(query, doseq=True)
        headers = {"Accept": "application/json", "User-Agent": "Nexus-GoCardless/0.1"}
        if token:
            headers["Authorization"] = "Bearer " + token
        data = None if body is None else json.dumps(body).encode("utf-8")
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=self.timeout) as response:
                raw = response.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            # Auth errors may echo credential material. Never return those bodies.
            detail = ("authentication rate limit reached" if exc.code == 429 else "authentication failed") if endpoint.startswith("token/") else self._redact(exc.read(8192).decode("utf-8", errors="replace"))
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            if exc.code == 429 and retry_after and retry_after.isdigit():
                detail += "; retry after " + retry_after + " seconds"
            raise GoCardlessError(exc.code, detail) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise GoCardlessError(None, "network request failed") from None
        except (ValueError, UnicodeError):
            raise GoCardlessError(None, "provider returned invalid JSON") from None

    def _new_tokens(self):
        result = self._send("POST", "token/new/", body={"secret_id": self._secret_id, "secret_key": self._secret_key})
        try:
            access, refresh = result["access"], result["refresh"]
            access_seconds, refresh_seconds = float(result["access_expires"]), float(result["refresh_expires"])
            if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh or min(access_seconds, refresh_seconds) <= 0:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise GoCardlessError(None, "invalid authentication response") from None
        self._access, self._refresh = access, refresh
        now = time.time()
        self._access_until, self._refresh_until = now + access_seconds, now + refresh_seconds

    def _ensure_token(self, *, force_new=False, refresh=False):
        now = time.time()
        if not force_new and not refresh and self._access and now < self._access_until - 30:
            return
        if not force_new and self._refresh and now < self._refresh_until - 30:
            try:
                result = self._send("POST", "token/refresh/", body={"refresh": self._refresh})
                access, expires = result.get("access"), float(result.get("access_expires", 0))
                if not isinstance(access, str) or not access or expires <= 0:
                    raise GoCardlessError(None, "invalid token refresh response")
                self._access, self._access_until = access, time.time() + expires
                return
            except GoCardlessError as exc:
                if exc.status not in (400, 401, 403):
                    raise
        self._new_tokens()

    @contextmanager
    def _token_lock(self):
        """Serialize token renewal across fresh Nexus tool-worker processes."""
        with self._lock:
            if self._cache_file is None:
                yield
                return
            parent = self._cache_file.parent
            parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if parent.is_symlink() or parent.stat().st_uid != os.getuid():
                raise GoCardlessError(None, "token cache directory must be runtime-owned and private")
            parent.chmod(0o700)
            lock_path = self._cache_file.with_suffix(".lock")
            fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "a+") as lock:
                os.fchmod(lock.fileno(), 0o600)
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                self._load_cache()
                try:
                    yield
                finally:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _load_cache(self):
        if not self._cache_file.exists():
            return
        if self._cache_file.is_symlink():
            raise GoCardlessError(None, "token cache must not be a symbolic link")
        st = self._cache_file.stat()
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise GoCardlessError(None, "token cache must be runtime-owned with mode 0600")
        try:
            data = json.loads(self._cache_file.read_text())
            if data.get("identity") != self._identity:
                return
            access, refresh = data["access"], data["refresh"]
            if not isinstance(access, str) or not isinstance(refresh, str):
                return
            access_until, refresh_until = float(data["access_until"]), float(data["refresh_until"])
        except (ValueError, TypeError, KeyError):
            return
        self._access, self._refresh = access, refresh
        self._access_until, self._refresh_until = access_until, refresh_until

    def _save_cache(self):
        if self._cache_file is None:
            return
        # Atomic replacement keeps readers from observing a partially written token.
        tmp = self._cache_file.with_name(self._cache_file.name + ".tmp-" + str(os.getpid()))
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "w") as f:
                json.dump({"identity":self._identity, "access":self._access, "refresh":self._refresh,
                           "access_until":self._access_until, "refresh_until":self._refresh_until}, f)
            os.replace(tmp, self._cache_file)
        finally:
            tmp.unlink(missing_ok=True)

    def _prepare_token(self, *, force_new=False, refresh=False):
        with self._token_lock():
            before = (self._access, self._refresh, self._access_until, self._refresh_until)
            self._ensure_token(force_new=force_new, refresh=refresh)
            if before != (self._access, self._refresh, self._access_until, self._refresh_until):
                self._save_cache()

    def authenticate(self, *, force_new: bool = False, refresh: bool = False) -> dict[str, Any]:
        self._prepare_token(force_new=force_new, refresh=refresh)
        now = time.time()
        return {"authenticated": True, "access_expires_in": max(0, int(self._access_until - now)), "refresh_expires_in": max(0, int(self._refresh_until - now))}

    def request(self, method: str, endpoint: str, *, params=None, body=None) -> Any:
        if endpoint.startswith("token/"):
            raise ValueError("Use token-free authenticate() for authentication")
        method = method.upper()
        self._prepare_token()
        try:
            return self._send(method, endpoint, params=params, body=body, token=self._access)
        except GoCardlessError as exc:
            # A bank's expired consent can also return 401. Retry once only for reads.
            if exc.status != 401 or method != "GET":
                raise
            self._prepare_token(refresh=True)
            return self._send(method, endpoint, params=params, body=body, token=self._access)


_default_client: GoCardlessClient | None = None
_default_key: tuple | None = None
_client_lock = threading.Lock()


def get_client() -> GoCardlessClient:
    global _default_client, _default_key
    key = (get_setting("GOCARDLESS_SECRET_ID") or "", get_setting("GOCARDLESS_SECRET_KEY") or "", get_setting("GOCARDLESS_URL") or DEFAULT_URL, float(get_setting("GOCARDLESS_TIMEOUT_S") or "30"), get_setting("GOCARDLESS_TOKEN_CACHE_FILE") or str(Path.home() / ".cache/nexus/gocardless/tokens.json"))
    with _client_lock:
        if _default_client is None or key != _default_key:
            _default_client = GoCardlessClient(key[0], key[1], base_url=key[2], timeout=key[3], cache_file=key[4])
            _default_key = key
        return _default_client
