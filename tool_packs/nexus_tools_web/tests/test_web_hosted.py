"""Exercise hosted adapters without real keys, external calls or charges."""

from pathlib import Path
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from nexus_tools_web import _hosted as shared, browser as b, shopping as s

URL = "https://example.com/"


class FakeCDP:
    def __init__(self):
        self.calls = []
        self.pending = []

    def send(self, raw):
        data = json.loads(raw)
        self.calls.append(data)
        op = data["method"]
        if op == "Page.navigate":
            for i, (method, url) in enumerate(
                [
                    ("GET", URL),
                    ("POST", URL),
                    ("GET", "https://other.example.com/"),
                    ("GET", "http://127.0.0.1"),
                    ("GET", URL + "?private=1"),
                ]
            ):
                self.pending.append(
                    {
                        "sessionId": "sid",
                        "method": "Fetch.requestPaused",
                        "params": {
                            "requestId": str(i),
                            "resourceType": "Document",
                            "request": {"method": method, "url": url},
                        },
                    }
                )
            self.pending.append(
                {
                    "sessionId": "sid",
                    "method": "Network.responseReceived",
                    "params": {"type": "Document", "response": {"status": 200}},
                }
            )
            self.pending.append(
                {"sessionId": "sid", "method": "Page.domContentEventFired"}
            )
        reply = {
            "Target.getTargets": {"targetInfos": [{"type": "page", "targetId": "a"}]},
            "Target.attachToTarget": {"sessionId": "sid"},
            "Page.navigate": {"frameId": "frame"},
            "Page.createIsolatedWorld": {"executionContextId": 1},
            "Runtime.evaluate": {
                "result": {
                    "value": {
                        "title": "Example",
                        "text": "Example domain",
                        "url": URL,
                        "truncated": False,
                    }
                }
            },
        }
        self.pending.append({"id": data["id"], "result": reply.get(op, {})})

    def recv(self, timeout=None):
        return json.dumps(self.pending.pop(0))

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class Hosted(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.enterContext(
            patch.object(shared, "_LOCATION", Path(self.folder.name) / "quota")
        )
        self.settings = self.enterContext(
            patch.object(
                shared,
                "setting",
                side_effect=lambda k: "1" if k.endswith("ONLY") else "fake-key",
            )
        )
        self.http = self.enterContext(patch.object(shared, "request"))

    def test_flags(self):
        self.settings.side_effect = lambda k: "" if k.endswith("ONLY") else "fake-key"
        self.assertFalse(s.readiness()["ready"])
        self.assertFalse(b.readiness()["ready"])
        self.assertFalse(s.search("USB cable")["ok"])
        self.assertFalse(b.interact(URL)["ok"])
        self.http.assert_not_called()

    def test_registry_inputs(self):
        with patch.dict(os.environ, {"NEXUS_WEB_PRIVATE_TERMS": "testname"}):
            for url in [
                "https://testname.example.com",
                "https://127.0.0.1/",
                "http://example.com/",
                "https://example.com/account/",
                URL + "#token",
                URL + "?q=hi",
                "https://u:pw@example.org",
                "https://example.org:1234/",
                "https://private.lan/",
            ]:
                self.assertFalse(b.interact(url)["ok"], url)
            for q in [
                "a@example.org",
                "testname cable",
                "https://example.com",
                "0123456789",
            ]:
                self.assertFalse(s.search(q)["ok"])
        self.assertFalse(s.search("cables", "amazon-us")["ok"])
        self.assertFalse(s.product("bad")["ok"])
        self.http.assert_not_called()

    def test_dns(self):
        with patch(
            "socket.getaddrinfo",
            return_value=[(None, None, None, None, ("192.0.2.1", 443))],
        ):
            self.assertFalse(b.interact(URL)["ok"])
        self.http.assert_not_called()

    def test_limits(self):
        shared.reserve("FIRECRAWL", 900)
        shared.reserve("BROWSERBASE", 3300)
        for provider in ["FIRECRAWL", "BROWSERBASE"]:
            with self.assertRaises(shared.Unavailable):
                shared.reserve(provider, 1)
        with patch("time.time", return_value=shared.time.time() + 33 * 86400):
            shared.reserve("FIRECRAWL", 5)

    def test_browser(self):
        self.http.side_effect = [
            {
                "connectUrl": "wss://connect.browserbase.com/?apiKey=fake-key",
                "id": "test",
            },
            {},
        ]
        ws = FakeCDP()
        with (
            patch("websockets.sync.client.connect", return_value=ws),
            patch.object(b, "_public_host", return_value=True),
        ):
            answer = b.interact(URL)
        self.assertTrue(answer["ok"], answer)
        self.assertNotIn("fake-key", str(answer))
        actions = [c["method"] for c in ws.calls]
        self.assertEqual(actions.count("Fetch.continueRequest"), 1)
        self.assertEqual(actions.count("Fetch.failRequest"), 4)
        body = self.http.call_args_list[0].args[3]
        self.assertFalse(body["proxies"] or body["keepAlive"])
        for k in [
            "logSession",
            "recordSession",
            "solveCaptchas",
            "ignoreCertificateErrors",
        ]:
            self.assertFalse(body["browserSettings"][k])
        self.assertEqual(
            self.http.call_args_list[-1].args[3], {"status": "REQUEST_RELEASE"}
        )

    def test_unexpected_endpoint(self):
        self.http.side_effect = [
            {"connectUrl": "wss://example.com/?k=fake-key", "id": "test"},
            {},
        ]
        with patch.object(b, "_public_host", return_value=True):
            result = b.interact(URL)
        self.assertFalse(result["ok"])
        self.assertNotIn("fake-key", str(result))
        self.assertEqual(self.http.call_count, 2)

    @staticmethod
    def response(prov, cap, data, cost=0):
        return {
            "data": {
                "alexandria": [
                    {
                        "provider": prov,
                        "capability": cap,
                        "creditsCost": cost,
                        "data": data,
                    }
                ]
            }
        }

    def catalogue(self, cap="products/search", option="query", **kwargs):
        t = {
            "provider": "amazon-co-uk",
            "capability": cap,
            "options": [{"name": option}],
            "creditsCost": 5,
            "perRecord": False,
        }
        t.update(kwargs)
        return self.response("firecrawl", "find-tools", {"items": [t]})

    def test_price(self):
        for flags in [
            {"perRecord": True},
            {"perRecord": None},
            {"creditsCost": 6},
            {"option": "billing_address"},
        ]:
            self.http.reset_mock()
            self.http.return_value = self.catalogue(**flags)
            self.assertFalse(s.search("LED lamp")["ok"])
            self.assertEqual(self.http.call_count, 1)

    def test_credits(self):
        for credits in [
            {"remainingCredits": 0, "planCredits": 1000},
            {"remainingCredits": 5000, "planCredits": 15000},
        ]:
            self.http.reset_mock()
            self.http.side_effect = [self.catalogue(), {"data": credits}]
            self.assertFalse(s.search("LED lamp")["ok"])
            self.assertEqual(self.http.call_count, 2)

    def test_search(self):
        rows = [{"asin": "B123456789", "title": "LED lamp"}] * 15
        self.http.side_effect = [
            self.catalogue(),
            {"data": {"remainingCredits": 800, "planCredits": 1000}},
            self.response("amazon-co-uk", "products/search", {"results": rows}, 5),
        ]
        answer = s.search("LED lamp")
        self.assertEqual(len(answer["results"]), 12)
        self.assertTrue(answer["more"])
        self.assertEqual(
            self.http.call_args.args[-1],
            {
                "alexandria": {
                    "provider": "amazon-co-uk",
                    "capability": "products/search",
                    "options": {"query": "LED lamp"},
                }
            },
        )

    def test_product(self):
        self.http.side_effect = [
            self.catalogue("products/product", "asin"),
            {"data": {"remainingCredits": 800, "planCredits": 1000}},
            self.response(
                "amazon-co-uk",
                "products/product",
                {"asin": "B123456789", "title": "lamp"},
                5,
            ),
        ]
        answer = s.product("b123456789")
        self.assertEqual(answer["product"]["title"], "lamp")

    def test_terms(self):
        self.http.return_value = {
            "data": {
                "alexandria": [
                    {
                        "error": {
                            "code": "THIRD_PARTY_DATA_TERMS_REQUIRED",
                            "message": "fake-key",
                        }
                    }
                ]
            }
        }
        answer = s.search("LED lamp")
        self.assertIn("owner", answer["error"])
        self.assertNotIn("fake-key", str(answer))
        self.assertEqual(self.http.call_count, 1)

    def test_unknown_outcome(self):
        self.http.side_effect = [
            self.catalogue(),
            {"data": {"remainingCredits": 800, "planCredits": 1000}},
            TimeoutError("fake-key"),
        ]
        result = s.search("LED lamp")
        self.assertFalse(result["ok"])
        self.assertNotIn("fake-key", str(result))
        self.assertEqual(self.http.call_count, 3)
        with self.assertRaises(shared.Unavailable):
            shared.reserve("FIRECRAWL", 896)


if __name__ == "__main__":
    unittest.main()
