"""No live searches. The opt-in sandbox test fulfills the document in memory."""

import base64
from contextlib import contextmanager
import os
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import urlencode

ROOT = str(Path(__file__).resolve().parents[1])
with patch.object(sys, "path", [ROOT, *sys.path]):
    import browser_check as check


URL = "https://www.google.com/search?q=weather&hl=en&gl=US"
HK = URL.replace(".com/", ".com.hk/")
WRAPPER = "https://www.google.com.hk/url?" + urlencode({"q": HK})
FOOTER = "United States - From your IP address"


class RenderedSearchTest(unittest.TestCase):
    def setUp(self):
        self.driver = MagicMock()
        self.launch = self.driver.return_value.__enter__.return_value.chromium.launch
        self.browser = self.launch.return_value
        self.context = self.browser.new_context.return_value
        self.tab = self.context.new_page.return_value
        self.tab.url = HK
        self.tab.goto.side_effect = lambda *a, **kw: self.response(200)
        self.tab.locator.return_value.count.return_value = 0
        self.tab.get_by_text.return_value.first.is_visible.return_value = False
        self.tab.evaluate.return_value = dict(result=True, body="", footers=[FOOTER])
        self.cdp = self.context.new_cdp_session.return_value
        self.cdp.send.return_value = {"frameTree": {"frame": {"id": "main"}}}

    def response(self, status, kind="document"):
        callback = self.tab.on.call_args.args[1]
        callback(SimpleNamespace(status=status, request=SimpleNamespace(resource_type=kind),
                                 frame=self.tab.main_frame))

    def intercepted(self, url, kind="Document", method="GET", frame="main"):
        self.cdp.on.call_args.args[1]({
            "requestId": "test", "frameId": frame, "resourceType": kind, "request": {"url": url, "method": method}})
        return self.cdp.send.call_args.args[0]

    def run_check(self, url=URL):
        with patch.object(sys, "path", [ROOT, *sys.path]), \
                patch.object(socket, "socket", side_effect=AssertionError), \
                patch.object(check, "sync_playwright", self.driver):
            result = check.verify_search(url)
        if self.launch.called:
            self.context.close.assert_called()
            self.browser.close.assert_called()
            self.context.grant_permissions.assert_not_called()
            self.context.set_geolocation.assert_not_called()
            self.tab.click.assert_not_called()
        self.assertNotIn("private", str(result))
        return result

    def test_one_temporary_sandboxed_search_no_saved_identity(self):
        self.assertEqual(self.run_check(), {"status": "ok", "http": 200,
                                           "page": dict(kind="results", source="ip", country="US")})
        self.assertTrue(self.launch.call_args.kwargs["chromium_sandbox"])
        self.assertEqual(self.launch.call_args.kwargs["timeout"], 8000)
        self.browser.new_context.assert_called_once_with(service_workers="block", accept_downloads=False)
        self.context.new_page.assert_called_once_with()
        self.tab.goto.assert_called_once_with(URL, wait_until="domcontentloaded", timeout=12_000)
        self.tab.evaluate.assert_called_once_with(check._SNAPSHOT)

    def test_malformed_or_untrusted_inputs_cannot_start_browser(self):
        for url in (None, HK, URL + "&q=private", URL + "#private", URL.replace("weather", "private"),
                    URL.replace("https", "http"), URL.replace("www.", "user@www.")):
            self.assertEqual(self.run_check(url), {"status": "unexpected_page"})
        self.launch.assert_not_called()
        with patch.object(check, "sync_playwright", None):
            self.assertEqual(check.verify_search(URL), {"status": "unavailable"})

    def test_visible_page_kinds_and_footer_conflicts(self):
        self.tab.locator.return_value.first.wait_for.side_effect = check.BrowserTimeout("private")
        for text, kind in (("Please enable JavaScript", "enablejs"), ("No results found", "no_results"),
                           ("", "empty"), ("private", "unknown")):
            self.tab.evaluate.return_value = dict(result=False, body=text, footers=[])
            self.assertEqual(self.run_check()["page"], dict(kind=kind, source="unknown", country=""))
        self.tab.evaluate.return_value = dict(result=True, body="", footers=[
            FOOTER, "Hong Kong - From your IP address"])
        self.assertEqual(self.run_check()["page"], dict(kind="results", source="conflict", country=""))

    def test_stops_and_never_retries(self):
        for status, expected in ((401, "blocked"), (429, "blocked"), (403, "blocked"), (503, "http_error")):
            self.tab.goto.side_effect = lambda *a, **kw: self.response(status)
            self.tab.goto.reset_mock()
            self.assertEqual(self.run_check(), {"status": expected})
            self.tab.goto.assert_called_once()
        self.tab.goto.side_effect = check.BrowserTimeout("private")
        self.assertEqual(self.run_check(), {"status": "timeout"})
        self.tab.goto.side_effect = Exception("private")
        self.assertEqual(self.run_check(), {"status": "error"})
        self.tab.evaluate.assert_not_called()

    def test_dom_consent_challenge_and_late_subresource_refusal(self):
        self.tab.locator.return_value.count.side_effect = [0, 1]
        self.assertEqual(self.run_check(), {"status": "consent"})
        self.tab.locator.return_value.count.side_effect = [1]
        self.assertEqual(self.run_check(), {"status": "blocked"})
        self.tab.evaluate.assert_not_called()
        self.tab.locator.return_value.count.side_effect = None
        def limited(script):
            self.response(429, "script")
            return dict(result=True, body="", footers=[])
        self.tab.evaluate.side_effect = limited
        self.assertEqual(self.run_check(), {"status": "blocked"})

    def test_allowed_hops_and_resource_limits(self):
        def load(*a, **kw):
            for hop in (URL, WRAPPER, HK):
                self.assertEqual(self.intercepted(hop), "Fetch.continueRequest")
            for kind in ("Image", "Media", "Font", "Ping"):
                self.assertEqual(self.intercepted(URL, kind), "Fetch.failRequest")
            self.assertEqual(self.intercepted(URL, frame="iframe"), "Fetch.failRequest")
            self.assertEqual(self.intercepted(URL, "Fetch", method="POST"), "Fetch.failRequest")
            self.assertEqual(self.intercepted("https://www.gstatic.com/site.js", "Script"), "Fetch.continueRequest")
            self.assertEqual(self.intercepted("https://example.org/private", "Script"), "Fetch.failRequest")
            self.response(200)
        self.tab.goto.side_effect = load
        self.assertEqual(self.run_check()["status"], "ok")

    def test_aborted_navigation_honors_first_stop_and_fails_closed(self):
        for target, expected in (("https://www.google.com/sorry/", "blocked"),
                                 ("https://consent.google.com/", "consent"),
                                 (WRAPPER.replace("weather", "private"), "unexpected_page"),
                                 ("https://www.google.com.hk/url?q=https://example.org/", "unexpected_page"),
                                 (URL + "&q=private", "unexpected_page"),
                                 (URL.replace("www.", "user@www."), "unexpected_page"),
                                 (URL.replace(".com/", ".com:8443/"), "unexpected_page"),
                                 (URL.replace(".com/", ".com.example.org/"), "unexpected_page")):
            def load(*a, **kw):
                self.assertEqual(self.intercepted(target), "Fetch.failRequest")
                self.assertEqual(self.intercepted(HK), "Fetch.failRequest")
                raise check.BrowserError("private")
            self.tab.goto.side_effect = load
            self.assertEqual(self.run_check(), {"status": expected})
        self.tab.evaluate.assert_not_called()

    def test_wrapper_cannot_be_the_final_search(self):
        self.tab.url = WRAPPER
        self.assertEqual(self.run_check(), {"status": "unexpected_page"})
        self.tab.evaluate.assert_not_called()

    def test_allows_browser_to_finish_wrapper_without_a_second_goto(self):
        self.tab.url = WRAPPER
        self.tab.locator.return_value.first.wait_for.side_effect = lambda **kw: setattr(self.tab, "url", HK)
        self.assertEqual(self.run_check()["status"], "ok")
        self.tab.goto.assert_called_once()


@unittest.skipUnless(os.environ.get("REANCHOR_BROWSER_TEST") == "1", "optional Chromium fixture")
class RenderedSearchFixture(unittest.TestCase):
    def test_real_sandbox_rendered_result_and_visible_footer(self):
        original_session = check._session
        visited = []
        body = """<!doctype html><html><head><noscript>
        <meta http-equiv="refresh" content="0;url=/httpservice/retry/enablejs">
        </noscript></head><body>
        <div id="search"><div hidden><a href="https://example.org/"><h3>private</h3></a></div>
        <footer>Hong Kong - From your IP address</footer></div>
        <footer hidden>Hong Kong - From your IP address</footer>
        <footer>United States - From your IP address</footer>
        <script>setTimeout(() => document.getElementById('search').insertAdjacentHTML(
            'beforeend','<a href="https://example.org/"><h3>Result</h3></a>'), 150)</script></body></html>"""

        @contextmanager
        def offline(**kwargs):
            with original_session(**kwargs) as context:
                context.set_offline(True)
                yield context

        def fulfill(instance, event):
            visited.append(event["request"]["url"])
            if instance._permit(event) and visited[-1] == URL:
                instance.cdp.send("Fetch.fulfillRequest", {
                    "requestId": event["requestId"], "responseCode": 200,
                    "responseHeaders": [{"name": "Content-Type", "value": "text/html; charset=utf-8"}],
                    "body": base64.b64encode(body.encode()).decode("ascii")})
            else:
                instance.cdp.send("Fetch.failRequest", {"requestId": event["requestId"],
                                                        "errorReason": "BlockedByClient"})
        with patch.object(sys, "path", [ROOT, *sys.path]), patch.object(check, "_session", offline), \
                patch.object(check._RenderedSearch, "_paused", fulfill):
            result = check.verify_search(URL)
        self.assertEqual(visited.count(URL), 1)
        self.assertEqual(result, {"status": "ok", "http": 200,
                                  "page": dict(kind="results", source="ip", country="US")})
