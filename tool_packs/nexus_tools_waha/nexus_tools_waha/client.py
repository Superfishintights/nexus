"""Shared standard-library HTTP client for WAHA."""

from __future__ import annotations

import base64
import copy
import json
import mimetypes
import os
import re
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

from nexus.config import get_setting


DEFAULT_LOCAL_FILE_MAX_BYTES = 64 * 1024 * 1024
HARD_LOCAL_FILE_MAX_BYTES = 128 * 1024 * 1024
_MIMETYPE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+\-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+\-]*(?:\s*;\s*[A-Za-z0-9!#$&^_.+\-]+=[A-Za-z0-9!#$&^_.+\-]+)*$")


class WahaAPIError(RuntimeError):
    """A sanitized WAHA HTTP error."""

    def __init__(self, status: int, method: str, path: str, detail: Any):
        self.status = status
        self.method = method
        self.path = path
        self.detail = detail
        super().__init__(f"WAHA {method} {path} failed with HTTP {status}: {detail}")


def _read_secret(value_name: str, file_name: str) -> str:
    direct = (get_setting(value_name) or "").strip()
    if direct:
        return direct

    path_value = (get_setting(file_name) or "").strip()
    if not path_value:
        return ""
    try:
        return Path(path_value).expanduser().read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ValueError(f"Unable to read {file_name}: {exc}") from exc


def _timeout() -> float:
    raw = (get_setting("WAHA_TIMEOUT_S") or "").strip()
    if not raw:
        return 30.0
    try:
        return float(raw)
    except ValueError:
        return 30.0


def _local_file_max_bytes() -> int:
    raw = (get_setting("WAHA_LOCAL_FILE_MAX_BYTES") or "").strip()
    if not raw:
        return DEFAULT_LOCAL_FILE_MAX_BYTES
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError("WAHA_LOCAL_FILE_MAX_BYTES must be an integer") from exc
    if value <= 0 or value > HARD_LOCAL_FILE_MAX_BYTES:
        raise ValueError(
            f"WAHA_LOCAL_FILE_MAX_BYTES must be between 1 and {HARD_LOCAL_FILE_MAX_BYTES}"
        )
    return value


def _safe_filename(filename: str) -> str:
    if not isinstance(filename, str) or not filename.strip():
        raise ValueError("filename must be a non-empty basename")
    if filename != Path(filename).name or filename in {".", ".."}:
        raise ValueError("filename must be a basename without directory components")
    if len(filename.encode("utf-8")) > 255:
        raise ValueError("filename must be at most 255 UTF-8 bytes")
    if any(ord(character) < 32 or ord(character) == 127 for character in filename):
        raise ValueError("filename must not contain control characters")
    return filename


def encode_local_file(
    path: str,
    *,
    filename: Optional[str] = None,
    mimetype: Optional[str] = None,
) -> Dict[str, str]:
    """Validate and encode one local regular file as a WAHA data URL."""
    if not isinstance(path, str) or not path.strip():
        raise ValueError("path must be a non-empty absolute local file path")
    source = Path(path)
    if not source.is_absolute():
        raise ValueError("path must be absolute")

    chosen_filename = _safe_filename(filename if filename is not None else source.name)
    chosen_mimetype = mimetype or mimetypes.guess_type(chosen_filename)[0] or "application/octet-stream"
    if not isinstance(chosen_mimetype, str) or not _MIMETYPE_RE.fullmatch(chosen_mimetype.strip()):
        raise ValueError("mimetype must be a valid MIME media type")
    chosen_mimetype = chosen_mimetype.strip()

    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(source, flags)
    except OSError as exc:
        raise ValueError(f"unable to open local file: {exc}") from exc
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError("path must identify a regular file")
        limit = _local_file_max_bytes()
        if metadata.st_size <= 0:
            raise ValueError("local file must not be empty")
        if metadata.st_size > limit:
            raise ValueError(
                f"local file is {metadata.st_size} bytes; maximum allowed is {limit} bytes"
            )
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            content = handle.read(limit + 1)
        if len(content) > limit:
            raise ValueError(f"local file exceeds the maximum allowed size of {limit} bytes")
    finally:
        os.close(descriptor)

    encoded = base64.b64encode(content).decode("ascii")
    return {
        "data": encoded,
        "filename": chosen_filename,
        "mimetype": chosen_mimetype,
    }


class WahaClient:
    """Small JSON client for a private WAHA instance."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        *,
        timeout_s: Optional[float] = None,
    ):
        self.base_url = (base_url or get_setting("WAHA_URL") or "").strip().rstrip("/")
        self.api_key = api_key or _read_secret("WAHA_API_KEY", "WAHA_API_KEY_FILE")
        self.timeout_s = timeout_s if timeout_s is not None else _timeout()
        if not self.base_url:
            raise ValueError("WAHA_URL is required")
        if not self.api_key:
            raise ValueError("WAHA_API_KEY or WAHA_API_KEY_FILE is required")

    def get(
        self,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        accept: str = "application/json",
    ) -> Any:
        return self.request("GET", path, params=params, accept=accept)

    def post(
        self,
        path: str,
        body: Optional[Any] = None,
        *,
        params: Optional[Dict[str, Any]] = None,
        accept: str = "application/json",
    ) -> Any:
        return self.request("POST", path, body=body, params=params, accept=accept)

    def request(
        self,
        method: str,
        path: str,
        *,
        body: Optional[Any] = None,
        params: Optional[Dict[str, Any]] = None,
        accept: str = "application/json",
    ) -> Any:
        clean_path = "/" + path.lstrip("/")
        query = self._encode_params(params)
        url = f"{self.base_url}{clean_path}"
        if query:
            url = f"{url}?{query}"

        data = None
        headers = {"Accept": accept, "X-Api-Key": self.api_key}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"

        request = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with self._open(request) as response:
                raw = response.read()
                return self._decode_response(raw, response.headers.get("Content-Type", ""), response.status)
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            detail = self._decode_response(raw, exc.headers.get("Content-Type", ""), exc.code)
            raise WahaAPIError(exc.code, method.upper(), clean_path, detail) from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"WAHA {method.upper()} {clean_path} connection failed: {exc.reason}") from exc

    def _open(self, request):
        return urllib.request.urlopen(request, timeout=self.timeout_s)

    @staticmethod
    def _encode_params(params: Optional[Dict[str, Any]]) -> str:
        if not params:
            return ""
        clean: Dict[str, Any] = {}
        for key, value in params.items():
            if value is None:
                continue
            if isinstance(value, bool):
                clean[key] = "true" if value else "false"
            else:
                clean[key] = value
        return urllib.parse.urlencode(clean, doseq=True)

    @staticmethod
    def _decode_response(raw: bytes, content_type: str, status: int) -> Any:
        if not raw:
            return {"success": 200 <= status < 300, "status": status}
        text = raw.decode("utf-8", errors="replace")
        if "json" in content_type.lower() or text[:1] in ("{", "["):
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                pass
        return {"status": status, "content_type": content_type, "text": text}


class RoutedWahaClient(WahaClient):
    """Bind one logical identity to one isolated WAHA backend session."""

    _BODY_OR_QUERY_ENDPOINTS = frozenset({
        "contacts", "sendText", "sendFile", "sendImage", "sendVideo",
        "sendVoice", "forwardMessage", "reaction", "sendPollVote",
    })

    def __init__(self, *, logical_session: str, backend_session: str,
                 expected_me_id: str, read_only: bool = False, **kwargs):
        super().__init__(**kwargs)
        self.logical_session = logical_session
        self.backend_session = backend_session
        self.expected_me_id = expected_me_id
        self.read_only = read_only

    def _check_identity(self, identity, *, allow_missing: bool = False) -> bool:
        if identity is None and allow_missing:
            return False
        if not isinstance(identity, dict) or not identity.get("id"):
            raise RuntimeError(f"WAHA route {self.logical_session!r} is not authenticated; request refused")
        if identity["id"] != self.expected_me_id:
            raise RuntimeError(f"WAHA route {self.logical_session!r} has an unexpected account; request refused")
        return True

    def _identity(self):
        return super().request("GET", f"/api/sessions/{self.backend_session}/me")

    def _session_record(self, record):
        if not isinstance(record, dict) or record.get("name") != self.backend_session:
            raise RuntimeError("WAHA returned unexpected session metadata")
        self._check_identity(record.get("me"), allow_missing=True)
        result = copy.deepcopy(record)
        result["name"] = self.logical_session
        result["backendSession"] = self.backend_session
        return result

    def request(self, method, path, *, body=None, params=None, accept="application/json"):
        method = method.upper()
        if self.read_only and method != "GET":
            raise ValueError(f"WAHA route {self.logical_session!r} is read-only")
        clean_path = "/" + path.lstrip("/")
        body = dict(body) if isinstance(body, dict) else body
        params = dict(params) if params is not None else None
        selected = False
        for values in (body, params):
            if isinstance(values, dict) and "session" in values:
                if values["session"] != self.logical_session:
                    raise ValueError("WAHA session selector does not match the selected account")
                values["session"] = self.backend_session
                selected = True

        parts = clean_path.split("/")
        selector = None
        if len(parts) >= 4 and parts[1:3] == ["api", "sessions"]:
            selector = 3
        elif len(parts) >= 3 and parts[1] == "api" and parts[2] not in (
            self._BODY_OR_QUERY_ENDPOINTS | {"sessions"}
        ):
            selector = 2
        if selector is not None:
            if urllib.parse.unquote(parts[selector]) != self.logical_session:
                raise ValueError("WAHA path session does not match the selected account")
            parts[selector] = self.backend_session
            selected = True
        if not selected and clean_path not in {"/health", "/api/sessions"}:
            raise ValueError("WAHA routed request requires an explicit session selector")

        me_path = f"/api/sessions/{self.logical_session}/me"
        session_path = f"/api/sessions/{self.logical_session}"
        diagnostic = method == "GET" and clean_path in {
            "/health", "/api/sessions", session_path, me_path,
        }
        if not diagnostic:
            self._check_identity(self._identity())
        result = super().request(method, "/".join(parts), body=body, params=params, accept=accept)
        if method != "GET":
            return result
        if clean_path == me_path:
            self._check_identity(result, allow_missing=True)
        elif clean_path == session_path:
            result = self._session_record(result)
        elif clean_path == "/api/sessions":
            if not isinstance(result, list):
                raise ValueError("WAHA did not return a session list")
            result = [self._session_record(record) for record in result
                      if isinstance(record, dict) and record.get("name") == self.backend_session]
        elif clean_path == "/health":
            verified = self._check_identity(self._identity(), allow_missing=True)
            if isinstance(result, dict):
                result = {**result, "routing": {
                    "session": self.logical_session,
                    "backendSession": self.backend_session,
                    "identityVerified": verified,
                }}
        return result


_session_clients: Dict[tuple[str, bool], tuple[tuple[Any, ...], WahaClient]] = {}


def _validate_session(session: str) -> str:
    if not isinstance(session, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,53}", session):
        raise ValueError("session must contain 1-53 letters, numbers, underscores or hyphens")
    return session


def _session_credentials() -> Dict[str, Any]:
    path = (get_setting("WAHA_SESSION_CREDENTIALS_FILE") or "").strip()
    if not path:
        return {}
    try:
        mappings = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("Unable to read valid WAHA_SESSION_CREDENTIALS_FILE JSON") from exc
    if not isinstance(mappings, dict):
        raise ValueError("WAHA_SESSION_CREDENTIALS_FILE must contain a session mapping")
    for session, credentials in mappings.items():
        _validate_session(session)
        if session == "default":
            raise ValueError("default credentials must use WAHA_API_KEY(_FILE) settings")
        allowed = {"api_key_file", "control_api_key_file", "base_url", "backend_session", "expected_me_id", "read_only"}
        if not isinstance(credentials, dict) or set(credentials) - allowed:
            raise ValueError("session credentials contain unsupported fields")
        if any(not isinstance(value, str) or not value.strip()
               for key, value in credentials.items() if key != "read_only"):
            raise ValueError("session credential paths and route fields must be non-empty strings")
        if "read_only" in credentials and not isinstance(credentials["read_only"], bool):
            raise ValueError("session read_only must be a boolean")
        route_fields = {"base_url", "backend_session", "expected_me_id"}
        if set(credentials) & (route_fields | {"read_only"}):
            if not route_fields <= set(credentials):
                raise ValueError("session routes require base_url, backend_session, and expected_me_id")
            _validate_session(credentials["backend_session"])
            url = urllib.parse.urlsplit(credentials["base_url"])
            if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password or url.query or url.fragment:
                raise ValueError("session base_url must be an HTTP URL without credentials, query, or fragment")
            if not re.fullmatch(r"[1-9][0-9]{6,14}@c\.us", credentials["expected_me_id"]):
                raise ValueError("session expected_me_id must be an exact numeric WhatsApp @c.us account ID")
    return mappings


def configured_sessions() -> list[str]:
    """List configured identities without reading or returning their credentials."""
    return ["default", *_session_credentials()]


def _get_session_client(session: str, *, control: bool) -> WahaClient:
    session = _validate_session(session)
    route = {}
    if session == "default":
        prefix = "WAHA_CONTROL_API_KEY" if control else "WAHA_API_KEY"
        api_key = _read_secret(prefix, prefix + "_FILE")
        if not api_key:
            raise ValueError(f"{prefix} or {prefix}_FILE is required")
    else:
        route = _session_credentials().get(session, {})
        if control and route.get("read_only"):
            raise ValueError(f"WAHA route {session!r} is read-only; control operations are disabled")
        if control and route.get("backend_session"):
            raise ValueError("WAHA isolated routes do not expose control operations; use backend deployment recovery")
        credential_name = "control_api_key_file" if control else "api_key_file"
        path = route.get(credential_name)
        if not path:
            raise ValueError(f"No {credential_name} configured for WAHA session {session!r}")
        try:
            api_key = Path(path).expanduser().read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise ValueError(f"Unable to read credentials for WAHA session {session!r}") from exc
        if not api_key:
            raise ValueError(f"Empty credentials for WAHA session {session!r}")
    base_url = (route.get("base_url") or get_setting("WAHA_URL") or "").strip().rstrip("/")
    timeout_s = _timeout()
    key = (base_url, api_key, timeout_s, route.get("backend_session"),
           route.get("expected_me_id"), route.get("read_only", False))
    cached = _session_clients.get((session, control))
    if cached is None or cached[0] != key:
        if route.get("backend_session"):
            selected_client = RoutedWahaClient(
                base_url=base_url, api_key=api_key, timeout_s=timeout_s,
                logical_session=session, backend_session=route["backend_session"],
                expected_me_id=route["expected_me_id"], read_only=route.get("read_only", False),
            )
        else:
            selected_client = WahaClient(base_url=base_url, api_key=api_key, timeout_s=timeout_s)
        cached = (key, selected_client)
        _session_clients[(session, control)] = cached
    return cached[1]


def get_client(session: str = "default") -> WahaClient:
    """Select the requested session's credentials. Omission selects default."""
    return _get_session_client(session, control=False)


def get_control_client(session: str = "default") -> WahaClient:
    """Return only the selected session's lifecycle and pairing credentials."""
    return _get_session_client(session, control=True)


def _require_owner_session(session: str) -> None:
    """Only the configured secondary session may use the owner tools."""
    _validate_session(session)
    if session == "default" or session != get_setting("WAHA_OWNER_SENDER_SESSION"):
        raise ValueError("Owner tools require an explicit non-default session matching WAHA_OWNER_SENDER_SESSION")


class _NoOwnerReplyRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, 'Owner-reply redirect refused', headers, fp)


class _OwnerReplyReadClient(RoutedWahaClient):
    """The dedicated route never follows redirects, including during guard reads."""
    def _open(self, request):
        return urllib.request.build_opener(_NoOwnerReplyRedirects()).open(request, timeout=self.timeout_s)


class _OwnerReplyPrimaryClient(WahaClient):
    def _open(self, request):
        return urllib.request.build_opener(_NoOwnerReplyRedirects()).open(request, timeout=self.timeout_s)


class _OwnerReplyTransport:
    """Only the gated service receives this fixed-account text transport."""
    def __init__(self, routed, primary, owner_chat_id, expected_me_id):
        self.routed = routed
        self.primary = primary
        self.owner_chat_id = owner_chat_id
        self.expected_me_id = expected_me_id

    def _accounts(self):
        primary = self.primary.get('/api/sessions/default/me')
        session_path = f'/api/sessions/{self.routed.logical_session}'
        sender = self.routed.get(session_path + '/me')
        session = self.routed.get(session_path)
        if not isinstance(primary, dict) or primary.get('id') != self.owner_chat_id:
            raise ValueError('Configured owner does not match the verified primary account')
        if not isinstance(sender, dict) or sender.get('id') != self.expected_me_id:
            raise ValueError('Sender account identity changed')
        if self.expected_me_id == self.owner_chat_id or not isinstance(session, dict) or session.get('status') != 'WORKING':
            raise ValueError('The distinct sender account must be WORKING')

    def _same_person(self, actual, expected):
        if isinstance(actual, dict):
            actual = actual.get('_serialized')
        if actual == expected:
            return True
        if not isinstance(actual, str) or not re.fullmatch(r'[1-9][0-9]{4,20}@lid', actual):
            return False
        mapping = self.routed.get(f'/api/{self.routed.logical_session}/lids/' + urllib.parse.quote(actual, safe=''))
        return isinstance(mapping, dict) and mapping.get('lid') == actual and mapping.get('pn') == expected

    def verify_origin(self, origin):
        from .owner_reply_state import message_id
        self._accounts()
        path = f'/api/{self.routed.logical_session}/chats/' + urllib.parse.quote(self.owner_chat_id, safe='') + '/messages/' + urllib.parse.quote(origin, safe='')
        message = self.routed.get(path, params={'downloadMedia': False})
        if not isinstance(message, dict) or message_id(message.get('id')) != origin or message.get('fromMe') is not False:
            raise ValueError('Origin is not the exact incoming owner message')
        if not self._same_person(origin.split('_')[1], self.owner_chat_id) or not self._same_person(message.get('from'), self.owner_chat_id):
            raise ValueError('Origin does not belong to the configured owner chat')
        if 'to' in message and not self._same_person(message['to'], self.expected_me_id):
            raise ValueError('Origin was addressed to another account')
        for field in ('author', 'participant'):
            if message.get(field) is not None and not self._same_person(message[field], self.owner_chat_id):
                raise ValueError('Origin has an unexpected author')
        timestamp = message.get('timestamp')
        now = time.time()
        if type(timestamp) not in (int, float) or not now - 86400 <= timestamp <= now + 300:
            raise ValueError('Origin must be within the last 24 hours')
        body = message.get('body')
        if not isinstance(body, str) or not body.strip() or message.get('hasMedia') is True:
            raise ValueError('Origin must be an incoming text message')
        if body.lstrip().startswith('!'):
            raise ValueError('Command messages cannot be used as reply origins')
        return origin

    def submit_text(self, origin, text):
        # Recheck account identity immediately before the one permitted POST.
        self._accounts()
        body = {'session': self.routed.backend_session, 'chatId': self.owner_chat_id,
                'text': text, 'reply_to': origin, 'linkPreview': False}
        response = WahaClient.request(self.routed, 'POST', '/api/sendText', body=body)
        from .owner_reply_state import message_id
        outgoing = message_id(response.get('id') if isinstance(response, dict) else None)
        if not outgoing.startswith('true_') or not self._same_person(outgoing.split('_')[1], self.owner_chat_id):
            raise ValueError('WAHA did not return an outgoing owner-chat receipt')
        return {'id': outgoing}


def get_owner_reply_client(session: str):
    """Separate operator gate. Never relax or mutate the existing read-only route."""
    from .owner_reply_state import OwnerReplyService
    _require_owner_session(session)
    if get_setting('WAHA_OWNER_REPLY_ENABLED') != 'true':
        return OwnerReplyService(session=session)
    path = get_setting('WAHA_OWNER_REPLY_CONFIG_FILE') or ''
    if not path or not Path(path).is_absolute():
        raise ValueError('An absolute owner-reply configuration path is required')
    try:
        config = json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        raise ValueError('Unable to read owner-reply configuration') from exc
    required = {'owner_chat_id', 'expected_me_id', 'ledger_path'}
    if not isinstance(config, dict) or set(config) != required:
        raise ValueError('Owner-reply configuration must contain exactly the documented fields')
    for field in ('owner_chat_id', 'expected_me_id'):
        if not isinstance(config[field], str) or not re.fullmatch(r'[1-9][0-9]{6,14}@c\.us', config[field]):
            raise ValueError('Owner-reply identities must be exact phone-number account IDs')
    if config['owner_chat_id'] == config['expected_me_id']:
        raise ValueError('Owner and sender identities must be distinct')
    if not isinstance(config['ledger_path'], str) or not Path(config['ledger_path']).is_absolute():
        raise ValueError('Owner-reply ledger must use an absolute persistent path')
    routed = get_client(session)
    if not isinstance(routed, RoutedWahaClient) or routed.read_only is not True or routed.logical_session != session or routed.expected_me_id != config['expected_me_id']:
        raise ValueError('Owner replies require an isolated read-only sender route')
    dedicated = _OwnerReplyReadClient(base_url=routed.base_url, api_key=routed.api_key,
                timeout_s=min(routed.timeout_s, 20), logical_session=session,
                backend_session=routed.backend_session, expected_me_id=routed.expected_me_id, read_only=True)
    primary = get_client('default')
    primary_read = _OwnerReplyPrimaryClient(base_url=primary.base_url, api_key=primary.api_key,
                                             timeout_s=min(primary.timeout_s, 20))
    transport = _OwnerReplyTransport(dedicated, primary_read, config['owner_chat_id'], config['expected_me_id'])
    return OwnerReplyService(transport, config['ledger_path'], config['owner_chat_id'], config['expected_me_id'], session=session)


class WahaAdapterPollClient:
    """Durable poll context API, accepted only when its live transport is WAHA."""

    def __init__(self, base_url: str, token: str):
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or not token:
            raise ValueError("WAHA_BRIDGE_URL and WAHA_BRIDGE_TOKEN(_FILE) are required")
        self.base_url = base_url.rstrip("/")
        self.token = token

    def request(self, method: str, path: str, *, body=None, params=None):
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"Authorization": "Bearer " + self.token, "Content-Type": "application/json"}
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=_timeout()) as response:
                result = json.loads(response.read())
                if result.get("ok") is False:
                    raise RuntimeError("WAHA adapter poll operation failed")
                return result
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"WAHA adapter poll HTTP {exc.code}") from None
        except urllib.error.URLError:
            raise RuntimeError("WAHA adapter poll connection failed; send outcome may be uncertain") from None

    def _verify_transport(self):
        # Never send through an adapter that switched transports.
        health = self.request("GET", "/health")
        if not isinstance(health, dict) or health.get("transport") != "waha":
            raise RuntimeError("Poll adapter must report transport='waha'; legacy transport is refused")

    def post(self, path, body):
        self._verify_transport()
        return self.request("POST", path, body=body)

    def get(self, path, *, params):
        self._verify_transport()
        return self.request("GET", path, params=params)


def get_poll_client() -> WahaAdapterPollClient:
    return WahaAdapterPollClient(
        (get_setting("WAHA_BRIDGE_URL") or "").strip(),
        _read_secret("WAHA_BRIDGE_TOKEN", "WAHA_BRIDGE_TOKEN_FILE"),
    )
