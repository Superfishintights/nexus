import importlib.util
import os
import sys
import tempfile
import threading
from pathlib import Path
import subprocess
import json
import unittest
from unittest.mock import patch
from nexus.test_helpers import add_tool_pack_paths

add_tool_pack_paths(("nexus_tools_web",))

from nexus_tools_web.crawl import public_url  # noqa: E402

# Load the adjacent standalone script regardless of the caller's working directory.
spec = importlib.util.spec_from_file_location(
    "local_worker", Path(__file__).with_name("worker.py")
)
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


def page(text="content", **changes):
    meta = {"url": "https://example.com/news", "title": "hello", "statusCode": 200}
    meta.update(changes)
    return {"metadata": meta, "markdown": text}


class LocalTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(worker, "PRIVATE_TERMS", ""))

    def test_url(self):
        for url in [
            "https://docs.python.org/3/library/os.html",
            "https://example.com",
            "https://en.wikipedia.org/wiki/Python_(programming_language)",
        ]:
            self.assertTrue(public_url(url))
        for url in [
            "https://127.0.0.1",
            "https://[::1]",
            "https://2130706433",
            "https://localhost",
            "https://inner.home",
            "https://foo.test",
            "https://example.org/u?token=abc",
            "https://example.org:8080/path",
            "https://private.lan",
            "https://test:fixture@example.com/",
            "https://example.com/..",
            "https://example.com/abc%20",
            "file:///dev/null",
            "https://example.com\n",
            "https://example.org/#foo",
            "https://example.org\\@example.com",
            "https://example.com/user@example.org",
        ]:
            self.assertFalse(public_url(url), url)
        self.assertFalse(
            public_url("https://example.com/intranet", "restricted,intranet")
        )

    def test_invalid(self):
        for limit in [0, 6, False, 2.5, "1", None]:
            self.assertFalse(
                worker.run(
                    dict(action="crawl", url="https://example.com/", limit=limit)
                )["ok"]
            )
        self.assertFalse(
            worker.run(dict(action="search", url="https://example.com/", limit=1))["ok"]
        )

    def test_page(self):
        self.assertIsNone(worker.project(page(statusCode=403), 8))
        self.assertIsNone(worker.project(page(url="https://no.local/"), 8))
        self.assertIsNone(worker.project(page(""), 8))
        self.assertTrue(worker.project(page(), 4)["truncated"])

    def test_contract(self):
        def fake(cmd, **kw):
            self.assertIn("--public-only", cmd)
            self.assertIn("never", cmd)
            self.assertEqual(kw["env"]["FIRECRAWL_CLOUD"], "off")
            self.assertNotIn("HTTP_PROXY", kw["env"])
            self.assertLess(kw["timeout"], 26)
            kw["stdout"].write(json.dumps({"data": [page("a" * 23000)] * 5}).encode())
            return subprocess.CompletedProcess(cmd, 0)

        with patch("subprocess.run", fake):
            result = worker.run(
                dict(action="crawl", url="https://example.com/", limit=5)
            )
        self.assertEqual(len(result["pages"]), 5)
        self.assertEqual(sum(len(p["markdown"]) for p in result["pages"]), 16000)

    def test_error(self):
        with patch("subprocess.run", side_effect=OSError("private message")):
            result = worker.run(
                dict(action="read", url="https://example.com/", limit=1)
            )
        self.assertNotIn("private message", str(result))
        self.assertFalse(result["ok"])

    def test_external_process_contract(self):
        def run(cmd, **kwargs):
            self.assertEqual(
                cmd,
                [
                    worker.EXE,
                    "--browser",
                    "never",
                    "scrape",
                    "--timeout",
                    "14000",
                    "--public-only",
                    "--",
                    "https://example.org/",
                ],
            )
            self.assertEqual(kwargs["env"]["FIRECRAWL_CLOUD"], "off")
            self.assertEqual(kwargs["env"]["FIRECRAWL_LOCAL_BROWSER"], "never")
            self.assertEqual(
                set(kwargs["env"]),
                {
                    "PATH",
                    "HOME",
                    "FIRECRAWL_CLOUD",
                    "FIRECRAWL_LOCAL_BROWSER",
                    "TOKIO_WORKER_THREADS",
                },
            )
            self.assertEqual(kwargs["timeout"], 21)
            self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
            self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
            kwargs["stdout"].write(
                json.dumps({"data": page(url="https://blocked.invalid/")}).encode()
            )
            return subprocess.CompletedProcess(cmd, 0)

        request = {"action": "read", "url": "https://example.org/", "limit": 1}
        with patch.object(worker.subprocess, "run", side_effect=run) as command:
            self.assertFalse(worker.run(request)["ok"])
            command.assert_called_once()

    def test_socket(self):
        from nexus_tools_web import crawl, meter

        def fake(cmd, **kwargs):
            data = page() if "scrape" in cmd else [page("first"), page("second")]
            kwargs["stdout"].write(json.dumps({"data": data}).encode())
            return subprocess.CompletedProcess(cmd, 0)

        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "worker.sock")
            settings = {
                "NEXUS_ENV_FILE": os.devnull,
                "NEXUS_FIRECRAWL_SOCKET": path,
                "NEXUS_WEB_PRIVATE_TERMS": "blocked",
            }
            with (
                patch.dict(os.environ, settings),
                patch.object(worker, "PRIVATE_TERMS", "blocked"),
                patch.object(worker, "EXE", sys.executable),
                patch.object(worker.subprocess, "run", side_effect=fake) as command,
                patch.object(meter, "ROOT", Path(directory)),
                worker.Server(path, worker.Handler) as server,
            ):
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    self.assertTrue(crawl.readiness()["ready"])
                    self.assertFalse(crawl.read("https://example.org/blocked")["ok"])
                    self.assertFalse(
                        worker.run(
                            {
                                "action": "read",
                                "url": "https://example.org/blocked",
                                "limit": 1,
                            }
                        )["ok"]
                    )
                    command.assert_not_called()
                    response = crawl.read("https://example.org/")
                    self.assertEqual(response["markdown"], "content")
                    response = crawl.crawl("https://example.org/", 2)
                    self.assertEqual(
                        [p["markdown"] for p in response["pages"]], ["first", "second"]
                    )
                    self.assertEqual(command.call_count, 2)
                finally:
                    server.shutdown()
                    thread.join(timeout=3)
                self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()
