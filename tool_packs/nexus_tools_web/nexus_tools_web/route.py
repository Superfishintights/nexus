"""Choose a local read unless a rendered page is needed."""
from __future__ import annotations

import re
import time


def retrieve(url, mode):
    from nexus import access
    from . import browser, crawl

    if mode == "render":
        return browser.interact(url)
    if mode != "auto":
        return {"ok": False, "error": "Choose auto or render."}
    if not browser.valid_url(url):
        return {"ok": False, "error": "Only anonymous public HTTPS articles are supported."}
    if access.status("web.read", {"url": url})["decision"] not in ("allow", "observe"):
        return {"ok": False, "error": "Local reading unavailable under this policy."}
    start = time.monotonic()
    page = crawl.read(url)
    if not page.get("ok"):
        # A refusal, timeout or busy worker is not a reason to send a URL off-site.
        return page
    text = page["markdown"]
    js_shell = len(text) < 1200 and re.search(
        r"(?:enable|turn on) javascript|javascript (?:is )?required|requires javascript", text, re.I
    )
    if not js_shell and not (page.get("warning") and len(text.strip()) < 250):
        return {**{k:v for k,v in page.items() if k != "markdown"}, "text":text,
                "scope":"Local static read. Use mode=render for missing dynamic content or formatting."}
    rendered = browser.interact(url)
    rendered["elapsed_ms"] = round((time.monotonic()-start)*1000)
    return rendered
