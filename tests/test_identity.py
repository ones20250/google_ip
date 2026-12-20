"""Exercise the identity report offline. The Linux fixture uses loopback only."""

from contextlib import nullcontext, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import identity_check as identity


URL = "http://127.0.0.1:8080/local"
HEADERS = {"ua": "HeadlessChrome/129.0", "language": "en-US"}
PAGE = {**HEADERS, "platform": "Linux", "timezone": "UTC", "viewport": [1280, 720],
        "screen": [1280, 720], "touch": 0, "webdriver": True, "activated": False,
        "permission": "prompt"}


class IdentityTest(unittest.TestCase):
    def test_transport_uses_only_loopback_without_proxies_or_redirects(self):
        with patch.object(identity, "_probe_page", return_value=nullcontext((URL, HEADERS))), \
                patch.object(identity.reanchor, "Transport") as transport:
            transport.return_value.get.return_value = (200, {}, "", {})
            self.assertEqual(identity._http_identity("en-US"), HEADERS)
            transport.assert_called_once_with(trust_env=False)
            transport.return_value.get.assert_called_once_with(
                URL, headers={"Accept-Language": "en-US"}, allow_redirects=False)
            transport.return_value.get.return_value = (302, {}, "", {})
            with self.assertRaises(RuntimeError):
                identity._http_identity("en-US")

    def test_browser_only_allows_local_document_and_never_sets_identity(self):
        driver = MagicMock()
        launch = driver.return_value.__enter__.return_value.chromium.launch
        browser = launch.return_value
        browser.version = "129.0"
        context = browser.new_context.return_value
        page = context.new_page.return_value
        page.goto.return_value.status = 200
        page.url = URL
        page.evaluate.return_value = PAGE
        with patch.object(identity, "_probe_page", return_value=nullcontext((URL, HEADERS))), \
                patch.object(identity, "sync_playwright", driver), \
                patch.dict(os.environ, {"http_proxy": "disabled", "ALL_PROXY": "disabled"}):
            self.assertEqual(identity._browser_identity(), ("129.0", HEADERS, PAGE))
        kwargs = launch.call_args.kwargs
        self.assertTrue(kwargs["headless"] and kwargs["chromium_sandbox"])
        self.assertIn("--no-proxy-server", kwargs["args"])
        self.assertFalse(any(k.lower().endswith("_proxy") for k in kwargs["env"]))
        browser.new_context.assert_called_once_with(service_workers="block")
        context.grant_permissions.assert_not_called()
        context.set_geolocation.assert_not_called()
        page.evaluate.assert_called_once_with(identity._OBSERVE)
        self.assertNotIn("getCurrentPosition", identity._OBSERVE)
        self.assertEqual(context.route.call_args.args[0], "**/*")
        guard = context.route.call_args.args[1]
        for method, url in (("GET", URL), ("POST", URL), ("GET", "https://example.invalid/")):
            route = MagicMock()
            route.request.url, route.request.method = url, method
            guard(route)
            self.assertEqual(route.continue_.called, method == "GET" and url == URL)
            self.assertNotEqual(route.continue_.called, route.abort.called)
        context.close.assert_called_once()
        browser.close.assert_called_once()

    def report(self, browser, http=None, installed=True):
        out = StringIO()
        if http is None:
            http = {"ua": "Diagnostic", "language": "en-US"}
        with patch.object(identity.reanchor, "HTTP_USER_AGENT", "Diagnostic", create=True), \
                patch.object(identity.reanchor, "accept_language", return_value="en-US"), \
                patch.object(identity, "_http_identity", side_effect=[http]), \
                patch.object(identity, "_browser_identity", side_effect=[browser]) as inspect, \
                patch.object(identity, "sync_playwright", True if installed else None), redirect_stdout(out):
            status = identity.main()
        self.output = out.getvalue()
        self.assertEqual(inspect.called, installed)
        return status

    def test_reports_browser_signals_and_header_mismatch(self):
        self.assertEqual(self.report(("129.0", HEADERS, PAGE)), 0)
        for text in ("navigator.webdriver", "合成检查", "尚未授权", "UTC", "Linux", "1280×720"):
            self.assertIn(text, self.output)
        self.assertEqual(self.report(("129.0", HEADERS, dict(PAGE, ua="different"))), 1)
        self.assertIn("两项 UA 一致   否", self.output)
        self.assertEqual(self.report(("129.0", HEADERS, PAGE), http=HEADERS), 1)

    def test_incomplete_results_do_not_expose_errors(self):
        self.assertEqual(self.report(None, installed=False), 1)
        self.assertIn("浏览器检查未完成", self.output)
        self.assertIn("Diagnostic", self.output)
        self.assertEqual(self.report(RuntimeError("private browser"), OSError("private path")), 1)
        self.assertNotIn("private", self.output)
        self.assertIn("HTTP 实测未完成", self.output)

    def test_browser_language_is_checked_separately_from_ua(self):
        for value, label in (("en-us,en;q=0.9", "首选语言一致   是"),
                             ("fr", "首选语言一致   否"), ("", "无法对照")):
            self.assertEqual(self.report(("129.0", dict(HEADERS, language=value), PAGE)), 0)
            self.assertIn(label, self.output)

    @unittest.skipUnless(os.environ.get("REANCHOR_BROWSER_TEST") == "1", "optional Chromium fixture")
    def test_actual_http_and_chromium_report_only_on_loopback(self):
        out = StringIO()
        with patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:1",
                                    "ALL_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}), \
                redirect_stdout(out):
            self.assertEqual(identity.main(), 0, out.getvalue())
        self.assertIn(identity.reanchor.HTTP_USER_AGENT, out.getvalue())
        self.assertIn("浏览器版本", out.getvalue())
        self.assertIn("合成检查", out.getvalue())
