"""Shared Radarr HTTP client."""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, Optional, Union

from nexus.config import get_setting

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36 NexusMCP/0.1"
)


class RadarrClient:
    """Simple Radarr API client using only standard library."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        *,
        timeout_s: float = 30.0,
        api_path: str = "/api/v3",
    ):
        self.base_url = base_url or get_setting("RADARR_URL")
        self.api_key = api_key or get_setting("RADARR_API_KEY", "RADARR_TOKEN")
        self.timeout_s = timeout_s
        self.api_path = api_path
        if not self.base_url:
            raise ValueError("RADARR_URL is required")
        if not self.api_key:
            raise ValueError("RADARR_API_KEY is required (RADARR_TOKEN is supported as a legacy fallback)")
        if not self.base_url.startswith(("http://", "https://")):
            self.base_url = f"https://{self.base_url}"
        self.base_url = self.base_url.rstrip("/")

    def get(self, endpoint: str, params: Optional[Dict[str, Any]] = None, *, api_path: Optional[str] = None) -> Any:
        return self._request('GET', endpoint, params=params, api_path=api_path)

    def post(self, endpoint: str, body: Optional[Any] = None, params: Optional[Dict[str, Any]] = None, *, api_path: Optional[str] = None) -> Any:
        return self._request('POST', endpoint, params=params, body=body, api_path=api_path)

    def put(self, endpoint: str, body: Optional[Any] = None, params: Optional[Dict[str, Any]] = None, *, api_path: Optional[str] = None) -> Any:
        return self._request('PUT', endpoint, params=params, body=body, api_path=api_path)

    def delete(
        self,
        endpoint: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        body: Optional[Any] = None,
        api_path: Optional[str] = None,
    ) -> Any:
        """Make a DELETE request, optionally with a JSON request body."""
        return self._request("DELETE", endpoint, params=params, body=body, api_path=api_path)

    def head(self, endpoint: str, params: Optional[Dict[str, Any]] = None, *, api_path: Optional[str] = None) -> Any:
        return self._request('HEAD', endpoint, params=params, api_path=api_path)

    def _build_url(self, endpoint: str, api_path: Optional[str]) -> str:
        endpoint = endpoint.lstrip('/')
        chosen_api_path = self.api_path if api_path is None else api_path
        path_prefix = chosen_api_path.strip('/') if chosen_api_path else ''
        url = self.base_url
        if path_prefix:
            url = f'{url}/{path_prefix}'
        if endpoint:
            url = f'{url}/{endpoint}'
        return url

    def _request(self, method: str, endpoint: str, params: Optional[Dict[str, Any]] = None, body: Optional[Any] = None, api_path: Optional[str] = None) -> Any:
        url = self._build_url(endpoint, api_path)
        if params:
            q: Dict[str, Union[str, list[str]]] = {}
            for k, v in params.items():
                if v is None:
                    continue
                if isinstance(v, (list, tuple)):
                    values = [str(x).lower() if isinstance(x, bool) else str(x) for x in v if x is not None]
                    if values:
                        q[k] = values
                else:
                    q[k] = str(v).lower() if isinstance(v, bool) else str(v)
            if q:
                url += '?' + urllib.parse.urlencode(q, doseq=True)

        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": DEFAULT_USER_AGENT,
        }
        data = None
        if method == "POST" and endpoint == "system/backup/restore/upload":
            if not isinstance(body, dict) or not isinstance(body.get("backup_base64"), str) or not body["backup_base64"]:
                raise ValueError("Supply the backup ZIP as body={'backup_base64': '<base64 data>'}")
            archive = base64.b64decode(body["backup_base64"], validate=True)
            boundary = uuid.uuid4().hex
            headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
            preamble = (
                f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="file"; filename="backup.zip"\r\n'
                "Content-Type: application/zip\r\n\r\n"
            )
            data = preamble.encode("ascii") + archive + f"\r\n--{boundary}--\r\n".encode("ascii")
        elif body is not None:
            data = json.dumps(body).encode("utf-8")

        try:
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            req.add_unredirected_header("X-Api-Key", self.api_key)
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read()
                if not raw:
                    return None
                content_type = resp.headers.get("Content-Type", "")
                media_type = content_type.partition(";")[0].lower().strip() if isinstance(content_type, str) else ""
                if media_type.startswith(("image/", "audio/", "video/", "font/")) or media_type in {
                    "application/octet-stream", "application/zip", "application/x-bittorrent",
                }:
                    return {
                        "encoding": "base64",
                        "data": base64.b64encode(raw).decode("ascii"),
                        "content_type": content_type,
                        "size_bytes": len(raw),
                    }
                text = raw.decode(resp.headers.get_content_charset() or "utf-8")
                try:
                    return json.loads(text)
                except json.JSONDecodeError:
                    return text
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode('utf-8') if exc.fp else 'No error details'
            raise Exception(f'HTTP {exc.code}: {exc.reason}. Details: {detail}') from exc
        except urllib.error.URLError as exc:
            raise Exception(f'URL Error: {exc.reason}') from exc


_default_client: Optional[RadarrClient] = None
_default_client_key: Optional[tuple[str, str]] = None


def get_client() -> RadarrClient:
    global _default_client, _default_client_key
    base_url = get_setting("RADARR_URL")
    api_key = get_setting("RADARR_API_KEY", "RADARR_TOKEN")
    if not base_url or not api_key:
        _default_client = None
        _default_client_key = None
        return RadarrClient(base_url=base_url, api_key=api_key)
    key = (base_url, api_key)
    if _default_client is None or _default_client_key != key:
        _default_client = RadarrClient(base_url=base_url, api_key=api_key)
        _default_client_key = key
    return _default_client


# Public IMDb list reads deliberately use a separate client. Never reuse Radarr's
# API-key headers or configurable base URL for requests to IMDb.
_IMDB_GRAPHQL_URL = "https://api.graphql.imdb.com/"
_IMDB_LIST_QUERY = """
query NexusPublicList($id: ID!, $first: Int!, $after: String) {
  list(id: $id) {
    id
    name { originalText }
    listType { id }
    visibility { id }
    lastModifiedDate
    items(first: 1) { total }
    titleListItemSearch(first: $first, after: $after,
                        sort: {by: LIST_ORDER, order: ASC}) {
      total
      pageInfo { endCursor hasNextPage }
      edges {
        node { itemId absolutePosition }
        title { id titleText { text } releaseYear { year } titleType { id } }
      }
    }
  }
}
"""


class ImdbListClient:
    """Read the public IMDb GraphQL list endpoint without credentials or cookies.

    The maintained Kometa IMDb client uses this same public endpoint; a direct
    query avoids depending on a third-party proxy or rotating persisted hash.
    https://github.com/Kometa-Team/Kometa/blob/master/modules/imdb.py
    """

    def get_list_page(self, list_id: str, *, first: int, after: Optional[str]) -> Dict[str, Any]:
        body = {
            "operationName": "NexusPublicList",
            "query": _IMDB_LIST_QUERY,
            "variables": {"id": list_id, "first": first, "after": after},
        }
        req = urllib.request.Request(
            _IMDB_GRAPHQL_URL,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": DEFAULT_USER_AGENT,
                "x-imdb-client-name": "imdb-web-next",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20.0) as response:
                if response.status != 200:
                    raise ValueError(
                        f"IMDb list request returned HTTP {response.status}; "
                        "the public endpoint may be unavailable or challenged. No complete list was returned."
                    )
                raw = response.read(2_000_001)
        except urllib.error.HTTPError as exc:
            raise ValueError(
                f"IMDb list request failed with HTTP {exc.code}; "
                "the list may be private, missing, challenged, or the public endpoint changed."
            ) from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise ValueError("IMDb list request failed or timed out; no complete list was returned.") from exc
        if len(raw) > 2_000_000:
            raise ValueError("IMDb list response exceeded the page size limit; no complete list was returned.")
        try:
            result = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValueError("IMDb returned a non-JSON response, possibly a challenge; no complete list was returned.") from exc
        if not isinstance(result, dict):
            raise ValueError("IMDb returned an invalid response; no complete list was returned.")
        return result


def get_imdb_client() -> ImdbListClient:
    return ImdbListClient()
