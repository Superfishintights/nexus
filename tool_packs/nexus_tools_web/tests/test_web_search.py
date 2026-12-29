import io
import json
import os
import unittest
from unittest.mock import patch

from nexus_tools_web import search


class Response(io.BytesIO):
    def __init__(self, raw, status=200):
        self.status = status
        super().__init__(raw if isinstance(raw, bytes) else json.dumps(raw).encode())


def exa(text, *, stream=False, failed=False):
    data = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {"content": [{"type": "text", "text": text}], "isError": failed},
    }
    if stream:
        return Response(
            ("event: message\r\ndata: " + json.dumps(data) + "\r\n\r\n").encode()
        )
    return Response(data)


def fc():
    return Response(
        {
            "success": True,
            "data": {
                "web": [
                    None,
                    {
                        "title": "Hello",
                        "description": "World",
                        "url": "https://example.com/article",
                    },
                ]
            },
        }
    )


class TestSearch(unittest.TestCase):
    def setUp(self):
        fake = patch.object(search.http.client, "HTTPSConnection")
        self.https = fake.start()
        self.addCleanup(fake.stop)
        self.conn = self.https.return_value
        self.responses = self.conn.getresponse

    @patch.dict(
        os.environ,
        {"NEXUS_WEB_PRIVATE_TERMS": "test family, fake.box, dev-node, privatehost"},
    )
    def test_rejects_before_network(self):
        for q in [
            None,
            [],
            5,
            "x",
            "x" * 161,
            " ".join(["red", "https://s.example"]),
            "token:ABC123",
            "email＠example.com",
            "hello\nsecret",
            "file.local",
            "www.example.com",
            "site:internal.lan",
            "ssh 192.0.2.10",
            "IPv6 ::1",
            "000-0000000-0000000 stuff",
            "+44 (0)20 0000 0000 check",
            "Read this aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            "test code XX00 0XX",
            "my order details",
            "sk-" + "x" * 12,
            "bearer test",
            "PrivateHost",
            "abc TeST  FaMiLy",
            "test.family photos",
            "site:a.fake.box",
            "dev-node",
        ]:
            with self.subTest(q=q):
                r = search.search(q)
                self.assertIn("error", r)
                self.assertFalse(r["retryable"])
                self.assertEqual(r["results"], [])
        self.https.assert_not_called()

    def test_query_positive(self):
        for q in [
            "site:example.com agent orchestration",
            "site:example.org/docs/ browser agents",
            "Home Assistant 2026.12 changes",
            "Plex media server release notes",
            "CVE-2026-12345 advisory",
            "Agent swarms: pros and cons",
            "USB-C 2m 100W cable",
        ]:
            self.assertEqual(search.clean_query(q), q)
        self.assertEqual(search.clean_query("  Hello World "), "Hello World")

    def test_invalid_provider_or_limit(self):
        for provider, limit in [
            ([], 1),
            ("unknown", 5),
            ("exa", 0),
            ("auto", 9),
            ("auto", True),
            ("firecrawl", "2"),
        ]:
            self.assertFalse(search.search("news", provider, limit)["retryable"])
        self.https.assert_not_called()

    def test_exa_sse_headers_and_bounded_results(self):
        lines = [
            "Title: Alpha &amp; beta\nURL: https://example.com/one\nAuthor: Test\nHighlights:\n<b>Interesting</b> "
            + "z" * 2000,
            "Title: Duplicate\nURL: https://example.com/one\nHighlights:\nDuplicate",
            "Title: Another\nURL: https://example.com/two\nHighlights:\nUseful",
            "Title: Third\nURL: https://example.com/three\nHighlights:\nUseful",
        ]
        self.responses.return_value = exa("\n\n---\n\n".join(lines), stream=True)
        r = search.search("example docs", limit=2)
        self.assertEqual(r["provider"], "exa")
        self.assertEqual(len(r["results"]), 2)
        self.assertEqual(r["results"][0]["title"], "Alpha & beta")
        self.assertEqual(r["results"][1]["url"], "https://example.com/two")
        self.assertEqual(len(r["results"][0]["excerpt"]), 420)
        self.assertTrue(r["results"][0]["excerpt"].startswith("Interesting "))
        self.https.assert_called_once_with("mcp.exa.ai", timeout=6)
        self.assertEqual(self.conn.request.call_args.args, ("POST", "/mcp"))
        kw = self.conn.request.call_args.kwargs
        self.assertEqual(set(kw["headers"]), {"Content-Type", "Accept", "User-Agent"})
        self.assertEqual(
            json.loads(kw["body"])["params"]["arguments"],
            {"objective": "example docs", "query": "example docs", "numResults": 2},
        )
        self.conn.close.assert_called_once()

    def test_exa_json(self):
        self.responses.return_value = exa(
            "Title: One\nURL: https://example.org/\nHighlights:\nAnswer"
        )
        self.assertEqual(
            search.search("example docs")["results"][0]["excerpt"], "Answer"
        )

    def test_invalid_urls(self):
        for item in [
            "https://user:test@example.org",
            "https://example.org:4096",
            "http://example.org",
            "https://127.0.0.1",
            "https://[::1]",
            "https://[",
            "file:///tmp/fixture",
            "https://home.internal",
            "https://private.home.arpa",
            "https://example.org\\@user",
            "https://example.com/\nfoo",
            "https://name.local",
            "https://localhost",
        ]:
            self.assertFalse(search._link(item), item)

    def test_firecrawl_explicit(self):
        self.responses.return_value = fc()
        r = search.search("example docs", provider="firecrawl")
        self.assertFalse(r["retryable"])
        self.assertEqual(
            r["results"],
            [
                {
                    "title": "Hello",
                    "url": "https://example.com/article",
                    "excerpt": "World",
                }
            ],
        )
        self.https.assert_called_once_with("api.firecrawl.dev", timeout=6)
        self.assertEqual(self.conn.request.call_args.args, ("POST", "/v2/search"))
        self.assertEqual(
            json.loads(self.conn.request.call_args.kwargs["body"]),
            {"query": "example docs", "limit": 5},
        )

    def test_auto_fallback(self):
        for bad in [
            Response(b"secret", 429),
            Response(b"secret", 503),
            Response(b"bad"),
            Response({"id": 1, "result": {"content": 4}}),
            TimeoutError("secret"),
            Response(b"z" * 524289),
            Response(b"\xff"),
            exa("secret", failed=True),
            exa("Not a result"),
        ]:
            self.responses.side_effect = [bad, fc()]
            r = search.search("hello")
            self.assertEqual(r["provider"], "firecrawl")
            self.assertEqual(len(r["results"]), 1)
            self.assertEqual(len(r["errors"]), 1)
            self.assertNotIn("secret", repr(r))

    def test_deny_never_falls_back(self):
        for code in [401, 403, 451]:
            self.responses.side_effect = [Response(b"secret", code)]
            r = search.search("hello")
            self.assertFalse(r["retryable"])
            self.assertEqual(r["provider"], "exa")
            self.assertNotIn("secret", repr(r))

    def test_exhaustion(self):
        self.responses.side_effect = [Response(b"", 429), Response(b"", 429)]
        r = search.search("hello")
        self.assertTrue(r["retryable"])
        self.assertEqual(len(r["errors"]), 2)
        self.assertEqual(self.https.call_count, 2)

    def test_explicit_no_fallback(self):
        self.responses.side_effect = [Response(b"", 302)]
        self.assertIn("error", search.search("hello", provider="exa"))
        self.https.assert_called_once()

    def test_no_malformed_firecrawl(self):
        for raw in [
            {"data": {"web": []}},
            {"data": None},
            [],
            {"data": {"web": [{"url": ["bad"], "title": "test"}]}},
        ]:
            self.responses.return_value = Response(raw)
            r = search.search("hello", provider="firecrawl")
            self.assertIn("error", r)
            self.assertTrue(r["retryable"])


if __name__ == "__main__":
    unittest.main()
