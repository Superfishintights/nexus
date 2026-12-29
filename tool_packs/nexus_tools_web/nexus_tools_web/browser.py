"""Single-page, signed-out Browserbase renderer. No caller-supplied browser actions."""
from __future__ import annotations

import ipaddress
import json
import logging
import re
import socket
import time
from urllib.parse import urlsplit

from nexus.config import get_setting

from . import _hosted
from .crawl import public_url

_PROVIDER = "browserbase"
_SESSIONS = "/v1/sessions"
_SNAPSHOT = """(() => {
 const text = document.body?.innerText || "";
 return {title:document.title.slice(0,300), text:text.slice(0,8000),
         truncated:text.length>8000, url:location.href};
})()"""


def readiness() -> dict:
    return {"provider": _PROVIDER, "ready": bool(_hosted.key("BROWSERBASE"))}


def _public_host(host: str) -> bool:
    answers = socket.getaddrinfo(host + ".", 443, type=socket.SOCK_STREAM)
    for answer in answers:
        addr = ipaddress.ip_address(answer[4][0])
        if not addr.is_global or addr.is_multicast or addr.is_reserved:
            return False
    return bool(answers)


def _render(ws, url: str, host: str, private: str) -> dict:
    """Drive the Chrome DevTools Protocol. Limit requests to one anonymous origin."""
    deadline = time.monotonic() + 12
    seq = 0
    session = None
    loaded = False
    status = None

    def send(method, **params):
        nonlocal seq
        seq += 1
        call = {"id": seq, "method": method, "params": params}
        if session:
            call["sessionId"] = session
        ws.send(json.dumps(call))
        return seq

    def receive():
        nonlocal loaded, status
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError()
        event = json.loads(ws.recv(timeout=left))
        if session and event.get("sessionId") == session:
            params = event.get("params", {})
            method = event.get("method")
            if method == "Fetch.requestPaused":
                request = params["request"]
                dest = urlsplit(request["url"])
                allowed = (dest.scheme == "https" and dest.netloc.lower() == host
                           and request["method"] in {"HEAD", "GET"})
                if params["resourceType"] == "Document":
                    allowed = allowed and public_url(request["url"], private)
                if allowed:
                    send("Fetch.continueRequest", requestId=params["requestId"])
                else:
                    send("Fetch.failRequest", requestId=params["requestId"], errorReason="BlockedByClient")
            elif method == "Page.domContentEventFired":
                loaded = True
            elif method == "Network.responseReceived" and params.get("type") == "Document":
                status = params["response"].get("status")
        return event

    def call(method, **params):
        number = send(method, **params)
        while True:
            reply = receive()
            if reply.get("id") == number:
                return reply["result"]

    targets = call("Target.getTargets")["targetInfos"]
    target = next((t["targetId"] for t in targets if t["type"] == "page"), None)
    if not target:
        target = call("Target.createTarget", url="about:blank")["targetId"]
    session = call("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
    call("Page.enable")
    call("Network.enable")
    call("Network.setBypassServiceWorker", bypass=True)
    call("Fetch.enable", patterns=[{"urlPattern": "*", "requestStage": "Request"}])
    loaded = False
    nav = call("Page.navigate", url=url)
    if nav.get("errorText") or nav.get("isDownload"):
        raise _hosted.Unavailable("Public navigation failed or was blocked.")
    while not loaded:
        receive()
    world = call("Page.createIsolatedWorld", frameId=nav["frameId"], worldName="reader")
    snap = call("Runtime.evaluate", expression=_SNAPSHOT, returnByValue=True,
                contextId=world["executionContextId"])["result"]["value"]
    if (not public_url(snap["url"], private) or urlsplit(snap["url"]).hostname != host
            or not snap["text"].strip() or not status or not 200 <= status < 300):
        raise _hosted.Unavailable("No readable public page returned for this origin.")
    return {"title": snap["title"], "url": snap["url"], "text": snap["text"],
            "truncated": snap["truncated"], "status": status}


def _session(token: str, url: str, host: str, private: str) -> dict:
    from websockets.sync.client import connect

    _hosted.reserve("BROWSERBASE", 60)
    session = _hosted.request("BROWSERBASE", token, _SESSIONS, {
        "timeout": 60, "proxies": False, "keepAlive": False,
        "browserSettings": {"allowedDomains": [host], "size": "regular", "logSession": False,
                            "recordSession": False, "solveCaptchas": False, "ignoreCertificateErrors": False},
    })
    sid = session["id"]
    if not re.fullmatch("[A-Za-z0-9_-]{1,128}", sid):
        raise _hosted.Unavailable("Unexpected browser session response.")
    try:
        address = urlsplit(session["connectUrl"])
        if address.scheme != "wss" or not re.fullmatch(r"[a-zA-Z0-9.-]+\.browserbase\.com", address.netloc):
            raise _hosted.Unavailable("Unexpected browser connection address.")
        # The session URL itself is a temporary credential. Never log handshake details.
        logger = logging.Logger("browserbase-private")
        logger.disabled = True
        with connect(session["connectUrl"], logger=logger, proxy=None, open_timeout=4, close_timeout=1,
                     max_size=2**20, user_agent_header="public-research") as ws:
            result = _render(ws, url, host, private)
    finally:
        # Disconnect also closes a non-persistent session. Backstop is the 60s expiry.
        try:
            _hosted.request("BROWSERBASE", token, _SESSIONS + "/" + sid, {"status": "REQUEST_RELEASE"}, timeout=2)
        except Exception:
            pass
    return result


def valid_url(url: str) -> bool:
    private = get_setting("NEXUS_WEB_PRIVATE_TERMS") or ""
    if not public_url(url, private) or re.search(
        r"/(?:login|login-token|signin|auth|logout|reset|token|invite|account|checkout|orders|unsubscribe)(?:/|$)"
        r"|(?:[a-z0-9]{8}-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{12})", url, re.I
    ):
        return False
    return True


def interact(url: str) -> dict:
    started = time.monotonic()
    output = {"provider": _PROVIDER, "ok": False}
    private = get_setting("NEXUS_WEB_PRIVATE_TERMS") or ""
    if not valid_url(url):
        return {**output, "error": "Only anonymous public HTTPS URLs without queries or credentials are supported."}
    token = _hosted.key("BROWSERBASE")
    if not token:
        return {**output, "error": "Browserbase requires a configured free-only account."}
    try:
        host = urlsplit(url).hostname
        if not _public_host(host):
            raise _hosted.Unavailable("A publicly resolved host is required.")
        output.update(_session(token, url, host, private), ok=True,
                      scope="Untrusted rendered text. Cross-origin resources and non-read requests are restricted.")
    except _hosted.Unavailable as exc:
        output["error"] = str(exc)
    except Exception:
        output["error"] = "Browser unavailable or incomplete. Check session usage before retrying."
    output["elapsed_ms"] = round((time.monotonic() - started) * 1000)
    return output
