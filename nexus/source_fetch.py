"""Read bounded, operator-selected source documents without gateway credentials."""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import math
import os
import re
import socket
import ssl
import stat
import time
from pathlib import Path
from urllib.parse import urlsplit

MAX_DOCUMENT = 12 * 1024 * 1024
MAX_CONFIG = 256 * 1024


class SourceError(ValueError):
    """Only use fixed diagnostic codes. A URL or exception can contain private data."""


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise SourceError("duplicate_key")
        result[key] = value
    return result


def _constant(_):
    raise SourceError("invalid_number")


def _float(text):
    n = float(text)
    if not math.isfinite(n):
        raise SourceError("invalid_number")
    return n


def decode(raw: bytes) -> dict:
    try:
        data = json.loads(
            raw.decode("utf-8-sig"),
            object_pairs_hook=_pairs,
            parse_constant=_constant,
            parse_float=_float,
        )
    except (ValueError, RecursionError, UnicodeError) as exc:
        raise SourceError("invalid_json") from exc
    if not isinstance(data, dict):
        raise SourceError("expected_object")
    return data


def digest(value) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def read_file(path: Path, limit: int = MAX_DOCUMENT) -> bytes:
    """A regular file only. Reject a race with a writer, link, FIFO or device."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
            raise SourceError("unsafe_file_or_size")
        raw = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    if (
        len(raw) != before.st_size
        or len(raw) > limit
        or before.st_mtime_ns != after.st_mtime_ns
        or before.st_size != after.st_size
    ):
        raise SourceError("file_changed_during_read")
    return raw


def public_url(url: str) -> tuple[str, str]:
    """Only anonymous, direct HTTPS documents. No redirects, queries or user info."""
    if (
        not isinstance(url, str)
        or not 0 < len(url) <= 2048
        or not re.fullmatch(r"[!-~]+", url)
    ):
        raise SourceError("invalid_url")
    if any(c in url for c in ("?", "#", "@", "\\")):
        raise SourceError("invalid_url")
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise SourceError("invalid_url") from exc
    host = parts.netloc.lower()
    if (
        parts.scheme != "https"
        or len(host) > 253
        or "." not in host
        or not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in host.split(".")
        )
    ):
        raise SourceError("invalid_host")
    return host, parts.path or "/"


def _public_address(host: str) -> str:
    # Some resolvers return only AAAA records for a dual-stack host when the
    # simultaneous A lookup is delayed. One explicit A lookup can recover it.
    # Reject every mixed or non-public response before any fallback or connect.
    for family in (socket.AF_UNSPEC, socket.AF_INET):
        answers = socket.getaddrinfo(host, 443, family, socket.SOCK_STREAM)
        usable = []
        for _, _, _, _, sockaddr in answers:
            address = ipaddress.ip_address(sockaddr[0])
            if (
                not address.is_global
                or address.is_multicast
                or address.is_reserved
                or getattr(address, "ipv4_mapped", None) is not None
            ):
                raise SourceError("non_public_address")
            if address.version == 4:
                usable.append(str(address))
        if usable:
            return usable[0]
    raise SourceError("no_public_ipv4")


class _DocumentConnection(http.client.HTTPSConnection):
    def connect(self):
        # Pin the vetted address, retaining hostname checks and SNI. Do not
        # consult environment proxies, client certificates or netrc.
        ip = _public_address(self.host)
        sock = socket.create_connection((ip, 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


def fetch(url: str) -> bytes:
    host, path = public_url(url)
    end = time.monotonic() + 18
    connection = _DocumentConnection(
        host, timeout=8, context=ssl.create_default_context()
    )
    try:
        connection.request(
            "GET",
            path,
            headers={
                "Accept": "application/json, text/plain, text/markdown, */*",
                "Accept-Encoding": "identity",
                "User-Agent": "Nexus-source-check/1",
            },
        )
        response = connection.getresponse()
        if response.status != 200:
            raise SourceError(f"http_{response.status}")
        if response.getheader("Content-Encoding", "identity").lower() != "identity":
            raise SourceError("encoded_response")
        if "text/html" in response.getheader("Content-Type", "").lower():
            raise SourceError("unexpected_html")
        expected = response.getheader("Content-Length")
        if expected is not None:
            if (
                not re.fullmatch(r"[0-9]{1,10}", expected)
                or int(expected) > MAX_DOCUMENT
            ):
                raise SourceError("invalid_size")
        body = bytearray()
        while True:
            if time.monotonic() > end:
                raise SourceError("source_timeout")
            part = response.read1(65536)
            if not part:
                break
            body.extend(part)
            if len(body) > MAX_DOCUMENT:
                raise SourceError("invalid_size")
        if not body or (expected is not None and len(body) != int(expected)):
            raise SourceError("truncated")
        return bytes(body)
    finally:
        connection.close()
