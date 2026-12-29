"""Serve only read/crawl over the private Nexus socket. Never persist page contents."""

import json
import os
import socketserver
import subprocess
import tempfile
import threading
from pathlib import Path

from nexus_tools_web.crawl import public_url

SOCKET = Path("/run/firecrawl/firecrawl.sock")
EXE = "/usr/local/bin/firecrawl-local"
SLOTS = threading.BoundedSemaphore(2)
ENV = {
    "FIRECRAWL_CLOUD": "off",
    "FIRECRAWL_LOCAL_BROWSER": "never",
    "HOME": "/tmp",
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "TOKIO_WORKER_THREADS": "2",
}
PRIVATE_TERMS = os.environ.get("NEXUS_WEB_PRIVATE_TERMS", "")
MAX_RAW = 8 * 1024 * 1024


def failure(reason):
    return {"ok": False, "error": reason}


def project(page, cap):
    if not isinstance(page, dict) or page.get("blocked"):
        return None
    meta = page.get("metadata") or {}
    url = meta.get("url") or meta.get("sourceURL")
    status = meta.get("statusCode")
    md = page.get("markdown")
    if (
        not public_url(url, PRIVATE_TERMS)
        or type(status) is not int
        or not 200 <= status <= 299
    ):
        return None
    if not isinstance(md, str) or not md.strip():
        return None
    result = {
        "url": url,
        "title": str(meta.get("title") or "")[:220],
        "status": status,
        "markdown": md[:cap],
        "truncated": len(md) > cap,
    }
    if page.get("warning"):
        result["warning"] = "Static content only. Check completeness in a browser."
    return result


def run(request):
    action, url, limit = (request.get(k) for k in ("action", "url", "limit"))
    if action == "ready":
        return {"ok": os.access(EXE, os.X_OK)}
    if (
        action not in ("read", "crawl")
        or not public_url(url, PRIVATE_TERMS)
        or type(limit) is not int
        or not 1 <= limit <= 5
    ):
        return failure("Invalid public read request.")
    if action == "read":
        flags = ["scrape", "--timeout", "14000"]
    else:
        flags = [
            "crawl",
            "--limit",
            str(limit),
            "--max-depth",
            "2",
            "--concurrency",
            "2",
        ]
    if not SLOTS.acquire(timeout=1):
        return failure("Firecrawl Local busy. Retry later.")
    try:
        # The tmpfs is private to this worker, size limited, and discarded on shutdown.
        with tempfile.TemporaryFile(dir="/tmp") as out:
            proc = subprocess.run(
                [EXE, "--browser", "never", *flags, "--public-only", "--", url],
                stdout=out,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                timeout=21,
                env=ENV,
            )
            if proc.returncode != 0 or out.tell() > MAX_RAW:
                return failure("Public read blocked, unavailable or too large.")
            out.seek(0)
            result = json.load(out)
    except (OSError, subprocess.SubprocessError, ValueError):
        return failure("Public read failed or exceeded the worker deadline.")
    finally:
        SLOTS.release()
    data = result.get("data")
    if action == "read":
        item = project(data, 16000)
        if not item:
            return failure("No readable public content. Try an authorised browser.")
        return {"ok": True, **item}
    pages = [p for row in (data or [])[:limit] if (p := project(row, 16000 // limit))]
    if not pages:
        return failure(
            "No readable public pages. Check the start path and robots rules."
        )
    return {
        "ok": True,
        "url": url,
        "pages": pages,
        "skipped": len(result.get("robotsBlocked", []))
        + len(result.get("errors", []))
        + len(data)
        - len(pages),
    }


class Handler(socketserver.StreamRequestHandler):
    timeout = 2

    def handle(self):
        try:
            body = self.rfile.readline(4096)
            if not body.endswith(b"\n"):
                raise ValueError()
            reply = run(json.loads(body))
        except Exception:
            reply = failure("Could not process this public read.")
        self.wfile.write(json.dumps(reply, ensure_ascii=False).encode() + b"\n")


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # Never log URLs, page content or private caller information.
        print("Firecrawl client disconnected or request failed", flush=True)


if __name__ == "__main__":
    os.umask(0o177)
    if SOCKET.is_socket():
        SOCKET.unlink()
    with Server(str(SOCKET), Handler) as server:
        server.serve_forever()
