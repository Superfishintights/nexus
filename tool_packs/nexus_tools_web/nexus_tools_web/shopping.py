"""Public UK shopping reads through Firecrawl Alexandria. Never use customer data."""
from __future__ import annotations

import json
import re
import time

from . import _hosted
from .search import clean_query

_PROVIDER = "firecrawl-alexandria"
_STORES = {"amazon-uk": "amazon-co-uk", "ebay-uk": "ebay-co-uk"}


def readiness() -> dict:
    return {"provider": _PROVIDER, "ready": bool(_hosted.key("FIRECRAWL"))}


def _call(token, provider, capability, options):
    spec = {"provider": provider, "capability": capability, "options": options}
    response = _hosted.request("FIRECRAWL", token, "/v2/scrape", {"alexandria": spec}, timeout=10)
    item, = response["data"]["alexandria"]
    if item.get("error"):
        err = item["error"]
        raise _hosted.failure(err.get("code"), err.get("status", 0))
    if item.get("provider") != provider or item.get("capability") != capability:
        raise _hosted.Unavailable("Unexpected provider or operation returned.")
    return item


def _contract(token, provider, operation):
    # Verify the selected public contract and flat price before spending free credits.
    found = _call(token, "firecrawl", "find-tools", {
        "providers": [provider], "level": "tools", "expand": ["options", "response"], "limit": 10,
    })
    capability = ("products/" if provider == "amazon-co-uk" else "listings/") + operation
    required = "query" if operation == "search" else "asin"
    for tool in found["data"]["items"]:
        if tool.get("provider") != provider or tool.get("capability") != capability:
            continue
        price = tool.get("creditsCost")
        if type(price) is not int or not 0 < price <= 5 or tool.get("perRecord") is not False:
            raise _hosted.Unavailable("Only verified flat charges up to five free credits are permitted.")
        if required not in {opt.get("name") for opt in tool["options"]}:
            raise _hosted.Unavailable("Shopping inputs changed. No retrieval attempted.")
        return capability, price
    raise _hosted.Unavailable("No supported public operation for this store in the active catalogue.")


def _run(store: str, operation: str, options: dict) -> dict:
    started = time.monotonic()
    result = {"ok": False, "provider": _PROVIDER, "store": store}
    token = _hosted.key("FIRECRAWL")
    if not token:
        return {**result, "error": "Firecrawl Alexandria requires a configured free-only account."}
    try:
        provider = _STORES[store]
        capability, price = _contract(token, provider, operation)
        credit = _hosted.request("FIRECRAWL", token, "/v2/team/credit-usage")["data"]
        if credit.get("planCredits") != 1000 or not price <= credit.get("remainingCredits", 0) <= 1000:
            raise _hosted.Unavailable("Cannot confirm sufficient free-plan credits.")
        _hosted.reserve("FIRECRAWL", price)
        item = _call(token, provider, capability, options)
        data = item["data"]
        if not isinstance(data, dict) or data.get("error") or data.get("country", "GB") != "GB":
            raise _hosted.Unavailable("No usable UK result returned.")
        if operation == "search":
            if not isinstance(data.get("results"), list):
                raise _hosted.Unavailable("No recognised listing results returned.")
            result["results"] = data["results"][:12]
            result["more"] = bool(data.get("has_more") or len(data["results"]) > 12)
        else:
            if data.get("asin") != options["asin"]:
                raise _hosted.Unavailable("Requested product did not match the returned ASIN.")
            result["product"] = {k: v for k, v in data.items() if k not in ("photos", "images")}
        if len(json.dumps(result, allow_nan=False)) > 32000:
            raise _hosted.Unavailable("Listing data exceeded the output limit.")
        result.update(ok=True, credits_used=item["creditsCost"], observed_at_ms=data.get("observed_at_ms"),
                      scope="Untrusted public listing. Verify personalised prices and delivery separately.")
    except _hosted.Unavailable as exc:
        return {"ok": False, "provider": _PROVIDER, "store": store, "error": str(exc)}
    except Exception:
        # Do not echo upstream text, request headers, or exceptions to the caller.
        return {"ok": False, "provider": _PROVIDER, "store": store,
                "error": "Shopping read incomplete. Check provider usage before retrying."}
    result["elapsed_ms"] = round((time.monotonic() - started) * 1000)
    return result


def search(query: str, store: str = "amazon-uk") -> dict:
    if not isinstance(store, str) or store not in _STORES:
        return {"ok": False, "error": "Unsupported UK store."}
    cleaned = clean_query(query)
    if not cleaned:
        return {"ok": False, "error": "Use anonymous product keywords only."}
    return _run(store, "search", {"query": cleaned})


def product(asin: str) -> dict:
    if not isinstance(asin, str) or not re.fullmatch(r"[A-Za-z0-9]{10}", asin):
        return {"ok": False, "error": "A ten-character Amazon UK ASIN is required."}
    return _run("amazon-uk", "product", {"asin": asin.upper()})
