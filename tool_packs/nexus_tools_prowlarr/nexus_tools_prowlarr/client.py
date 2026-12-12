"""Shared Prowlarr HTTP client for all Prowlarr tools."""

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


class ProwlarrClient:
    """Simple Prowlarr API client using only standard library."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        *,
        timeout_s: float = 30.0,
        api_path: str = "/api/v1",
    ):
        self.base_url = base_url or get_setting("PROWLARR_URL")
        self.api_key = api_key or get_setting("PROWLARR_API_KEY")
        self.timeout_s = timeout_s
        self.api_path = api_path

        if not self.base_url:
            raise ValueError(
                "PROWLARR_URL is required (set env var or put it in a `.env` file)."
            )
        if not self.api_key:
            raise ValueError(
                "PROWLARR_API_KEY is required (set env var or put it in a `.env` file)."
            )

        if not self.base_url.startswith(("http://", "https://")):
            self.base_url = f"https://{self.base_url}"

        self.base_url = self.base_url.rstrip("/")

    def get(
        self,
        endpoint: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        api_path: Optional[str] = None,
    ) -> Any:
        """Make a GET request to the Prowlarr API."""
        return self._request("GET", endpoint, params=params, api_path=api_path)

    def post(
        self,
        endpoint: str,
        body: Optional[Any] = None,
        params: Optional[Dict[str, Any]] = None,
        *,
        api_path: Optional[str] = None,
    ) -> Any:
        """Make a POST request to the Prowlarr API."""
        return self._request("POST", endpoint, params=params, body=body, api_path=api_path)

    def put(
        self,
        endpoint: str,
        body: Optional[Any] = None,
        params: Optional[Dict[str, Any]] = None,
        *,
        api_path: Optional[str] = None,
    ) -> Any:
        """Make a PUT request to the Prowlarr API."""
        return self._request("PUT", endpoint, params=params, body=body, api_path=api_path)

    def delete(
        self,
        endpoint: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        body: Optional[Any] = None,
        api_path: Optional[str] = None,
    ) -> Any:
        """Make a DELETE request to the Prowlarr API."""
        return self._request("DELETE", endpoint, params=params, body=body, api_path=api_path)

    def head(
        self,
        endpoint: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        api_path: Optional[str] = None,
    ) -> Any:
        """Make a HEAD request to the Prowlarr API."""
        return self._request("HEAD", endpoint, params=params, api_path=api_path)

    def _build_url(self, endpoint: str, api_path: Optional[str]) -> str:
        endpoint = endpoint.lstrip("/")
        chosen_api_path = self.api_path if api_path is None else api_path
        path_prefix = chosen_api_path.strip("/") if chosen_api_path else ""

        url = self.base_url
        if path_prefix:
            url = f"{url}/{path_prefix}"
        if endpoint:
            url = f"{url}/{endpoint}"
        return url

    def _request(
        self,
        method: str,
        endpoint: str,
        params: Optional[Dict[str, Any]] = None,
        body: Optional[Any] = None,
        api_path: Optional[str] = None,
    ) -> Any:
        url = self._build_url(endpoint, api_path)

        if params:
            query_params: Dict[str, Union[str, list[str]]] = {}
            for key, value in params.items():
                if value is None:
                    continue
                if isinstance(value, (list, tuple)):
                    values: list[str] = []
                    for item in value:
                        if item is None:
                            continue
                        if isinstance(item, bool):
                            values.append("true" if item else "false")
                        else:
                            values.append(str(item))
                    if values:
                        query_params[key] = values
                elif isinstance(value, bool):
                    query_params[key] = "true" if value else "false"
                else:
                    query_params[key] = str(value)
            if query_params:
                url += f"?{urllib.parse.urlencode(query_params, doseq=True)}"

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
        elif method == "POST" and endpoint == "login" and api_path == "":
            if not isinstance(body, dict):
                raise ValueError("Supply username and password as form fields in body")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            data = urllib.parse.urlencode(body).encode("utf-8")
        elif body is not None:
            data = json.dumps(body).encode("utf-8")

        try:
            request = urllib.request.Request(url, data=data, headers=headers, method=method)
            request.add_unredirected_header("X-Api-Key", self.api_key)
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                raw = response.read()
                if not raw:
                    return None
                content_type = response.headers.get("Content-Type", "")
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
                text = raw.decode(response.headers.get_content_charset() or "utf-8")
                try:
                    return json.loads(text)
                except json.JSONDecodeError:
                    return text
        except urllib.error.HTTPError as exc:
            error_body = exc.read().decode("utf-8") if exc.fp else "No error details"
            raise Exception(f"HTTP {exc.code}: {exc.reason}. Details: {error_body}") from exc
        except urllib.error.URLError as exc:
            raise Exception(f"URL Error: {exc.reason}") from exc
        except Exception as exc:
            raise Exception(f"Request failed: {str(exc)}") from exc


_default_client: Optional[ProwlarrClient] = None
_default_client_key: Optional[tuple[str, str]] = None


def get_client() -> ProwlarrClient:
    """Get or create the default Prowlarr client instance."""
    global _default_client, _default_client_key
    base_url = get_setting("PROWLARR_URL")
    api_key = get_setting("PROWLARR_API_KEY")
    if not base_url or not api_key:
        _default_client = None
        _default_client_key = None
        return ProwlarrClient(base_url=base_url, api_key=api_key)

    new_key = (base_url, api_key)
    if _default_client is None or _default_client_key != new_key:
        _default_client = ProwlarrClient(base_url=base_url, api_key=api_key)
        _default_client_key = new_key
    return _default_client
