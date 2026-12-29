"""Anonymous public web search. No credentials, accounts, caller headers or redirects."""
from __future__ import annotations

import html
import http.client
import json
import re
import time
import unicodedata
from urllib.parse import urlsplit

from nexus.config import get_setting

_MAX_BYTES = 512 * 1024
_TIMEOUT = 6
_DESTINATIONS = {
    "exa": ("mcp.exa.ai", "/mcp"),
    "firecrawl": ("api.firecrawl.dev", "/v2/search"),
}
# A backstop, not anonymisation. Agents must still exclude names, private text
# and account information that cannot be distinguished from public keywords.
_PRIVATE = re.compile(
    r"@|://|https?\s*:|www\.|[?=&%]|\b(?:bearer|password|secret|api[_ -]?key|access[_ -]?token)\s+\S+"
    r"|\blocalhost\b|::|\b(?:[a-f0-9]{1,4}:){3}"
    r"|\.(?:local|lan|corp|internal|home|arpa|localhost|onion)\b"
    r"|\b(?:token|secret|password|passcode|pin|authorization|bearer|api[_ -]?key)\s*:"
    r"|\b(?:my|our)\s+(?:order|account|phone|address|password|invoice|email|payment)\b"
    r"|\b(?:\d{1,3}\.){3}\d{1,3}\b|\b(?:\d[\s()\-]*){8,}"
    r"|\b[a-z]{1,2}\d[\da-z]?\s*\d[a-z]{2}\b"
    r"|\b(?:[a-f0-9]{16,}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}|[a-z0-9_-]{32,}"
    r"|(?:sk|ghp|gho|xoxb|xoxp|fc)[_-][a-z0-9_-]{10,})\b",
    re.I,
)
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
_LINK_PRIVATE = re.compile(r"\.(?:local|lan|corp|internal|home|arpa|localhost|onion|test|invalid|example)$")
_EXA_HEADER = re.compile(r"(?m)^Title: ([^\n]{1,2048})\nURL: ([^\n]+)(?:\n|$)")


def readiness() -> dict:
    """Configuration only. Reachability and keyless quotas depend on the providers."""
    return {"ready": True, "mode": "keyless", "providers": list(_DESTINATIONS)}


def _private_term(value: str) -> bool:
    # Instance-specific identifiers belong to the local deployment, not source.
    words = " ".join(re.findall(r"\w+", value.casefold()))
    for entry in (get_setting("NEXUS_WEB_PRIVATE_TERMS") or "").split(","):
        term = " ".join(re.findall(r"\w+", entry.casefold()))
        if term and f" {term} " in f" {words} ":
            return True
    return False


def clean_query(query: str) -> str | None:
    if not isinstance(query, str) or len(query) > 320:
        return None
    q = unicodedata.normalize("NFKC", query).strip(" ")
    if not 2 <= len(q) <= 160 or not re.search("[a-zA-Z]{2}", q):
        return None
    if not q.isprintable() or not re.fullmatch(r"""[\w .:,+'"/#()\-–’]+""", q):
        return None
    checked = re.sub(r"\bCVE-\d{4}-\d{4,7}\b", "CVE", q, flags=re.I)
    if _PRIVATE.search(checked) or _private_term(q):
        return None
    return q


class _Failure(Exception):
    """Static provider error safe to return to a caller."""


def _post(provider: str, body: dict) -> dict:
    host, path = _DESTINATIONS[provider]
    headers = {"User-Agent": "public-research", "Content-Type": "application/json",
               "Accept": "application/json, text/event-stream" if provider == "exa" else "application/json"}
    conn = http.client.HTTPSConnection(host, timeout=_TIMEOUT)
    try:
        conn.request("POST", path, body=json.dumps(body).encode(), headers=headers)
        from .meter import event
        event(provider)
        with conn.getresponse() as response:
            if response.status in (401, 403, 451):
                raise _Failure("access denied")
            if response.status == 429:
                raise _Failure("free rate limit reached")
            if response.status != 200:
                raise _Failure("service unavailable")
            raw = response.read(_MAX_BYTES + 1)
    finally:
        conn.close()
    if len(raw) > _MAX_BYTES:
        raise _Failure("response too large")
    data = raw.decode("utf-8-sig")
    if provider == "exa" and not data.lstrip().startswith("{"):
        # Exa returns MCP as one server-sent message or a JSON object.
        data = next((line[5:].lstrip() for line in data.splitlines() if line.startswith("data:")), "")
    result = json.loads(data)
    if not isinstance(result, dict):
        raise _Failure("malformed response")
    return result


def _exa(query: str, limit: int):
    args = {"query": query, "objective": query, "numResults": limit}
    response = _post("exa", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": "web_search_exa", "arguments": args}})
    result = response.get("result")
    if response.get("id") != 1 or "error" in response or not isinstance(result, dict) or result.get("isError"):
        raise _Failure("search unavailable")
    if not isinstance(result.get("content"), list):
        raise _Failure("malformed response")
    for block in result["content"]:
        if not isinstance(block, dict) or block.get("type") != "text" or not isinstance(block.get("text"), str):
            continue
        data = block["text"].replace("\r\n", "\n")
        for section in re.split(r"\n---\n\s*(?=Title: )", data):
            match = _EXA_HEADER.match(section.lstrip())
            if match:
                title, url = match.groups()
                snippet = section.lstrip()[match.end():]
                yield title, url.strip(), snippet.partition("Highlights:")[2] or snippet


def _firecrawl(query: str, limit: int):
    response = _post("firecrawl", {"query": query, "limit": limit})
    data = response.get("data")
    if response.get("success") is False or not isinstance(data, dict) or not isinstance(data.get("web"), list):
        raise _Failure("malformed response")
    for item in data["web"]:
        if isinstance(item, dict):
            yield item.get("title"), item.get("url"), item.get("description")


def _link(url) -> bool:
    # Results are untrusted pointers. The tool opening a link must independently
    # validate DNS, network destination and redirects on each hop.
    if not isinstance(url, str) or len(url) > 1200 or "\\" in url or not url.isprintable() or " " in url:
        return False
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        return (parsed.scheme == "https" and parsed.port in (None, 443) and parsed.username is None
                and len(host) <= 253 and bool(_HOST.fullmatch(host))
                and not _LINK_PRIVATE.search(host) and not _private_term(host))
    except ValueError:
        return False


def _plain(value, cap: int) -> str:
    if not isinstance(value, str):
        return ""
    text = html.unescape(re.sub(r"<[^<>]{0,512}>", " ", value[:cap * 4]))
    return " ".join(text.split())[:cap]


def search(query: str, provider: str = "auto", limit: int = 5) -> dict:
    """Search anonymous public keywords. Confirm untrusted leads on primary sources.

    Auto tries Exa, then Firecrawl on exhaustion, service failure or empty results.
    Pinning a provider prevents fallback. Invalid inputs and denials never retry.
    """
    start = time.monotonic()
    errors = []
    results = []

    def outcome(name, error=None, *, retryable=False):
        out = {"provider": name, "results": results, "errors": errors,
               "retryable": retryable,
               "elapsed_ms": round((time.monotonic() - start) * 1000)}
        if error:
            out["error"] = error
        return out

    query = clean_query(query)
    if not query:
        return outcome(None, "Use anonymous public keywords (2-160 characters). Exclude personal or private facts, URLs and identifiers.")
    if provider not in ("auto", "exa", "firecrawl") or type(limit) is not int or not 1 <= limit <= 8:
        return outcome(None, "Provider must be auto, exa or firecrawl. Limit must be 1-8.")
    for name in (_DESTINATIONS if provider == "auto" else (provider,)):
        try:
            rows = _exa(query, limit) if name == "exa" else _firecrawl(query, limit)
            seen = set()
            for title, url, excerpt in rows:
                title = _plain(title, 180)
                if title and _link(url) and url not in seen:
                    seen.add(url)
                    results.append({"url": url, "title": title, "excerpt": _plain(excerpt, 420)})
                    if len(results) == limit:
                        break
            if results:
                return outcome(name)
            reason = "no usable results"
        except _Failure as exc:
            reason = str(exc)
        except (OSError, ValueError, http.client.HTTPException, RecursionError):
            reason = "unavailable or malformed response"
        errors.append(f"{name}: {reason}")
        if reason == "access denied":
            break
    return outcome(name, "No usable results. No conclusion can be drawn.",
                   retryable=reason != "access denied")
