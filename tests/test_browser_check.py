"""Offline browser checks. The opt-in Chromium test also intercepts every request."""

from contextlib import contextmanager
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import browser_check as check


IP = "192.0.2.15"
LOS_ANGELES = (34.0522, -118.2437)
FOOTER = "Japan\nTokyo, Japan - From your IP address - Update location"
PARSED = {"source": "ip", "country": "JP", "place": "Tokyo, Japan"}


class BrowserCheckTest(unittest.TestCase):
    def setUp(self):
        self.urls = []
        self.status = {}
        self.redirect = {}
        self.ip = IP
        self.driver = MagicMock()
        self.launch = self.driver.return_value.__enter__.return_value.chromium.launch
        self.browser = self.launch.return_value
        self.context = self.browser.new_context.return_value
        self.page = self.context.new_page.return_value
        self.page.goto.side_effect = self.goto
        self.page.evaluate.return_value = "available"
        self.page.locator.return_value.count.return_value = 0
        self.page.get_by_text.return_value.first.is_visible.return_value = False
        self.footer = self.page.locator.return_value.last
        self.footer.inner_text.return_value = FOOTER
        self.button = self.page.get_by_role.return_value
        self.button.count.return_value = 1
        self.button.is_enabled.return_value = True
        self.parse = MagicMock(return_value=PARSED)

    def goto(self, url, **kwargs):
        self.urls.append(url)
        self.page.url = self.redirect.get(url, url)
        return SimpleNamespace(status=self.status.get(url, 200), text=lambda: self.ip)

    def verify(self, expected=IP, **kwargs):
        kwargs.setdefault("position", LOS_ANGELES)
        with patch.object(check, "sync_playwright", self.driver), \
                patch.object(check, "parse_footer", self.parse):
            result = check.verify(expected, **kwargs)
        if self.launch.called:
            self.context.close.assert_called()
            self.browser.close.assert_called()
        return result

    def test_default_only_reads_footer_after_matching_the_exit(self):
        runtime = {"HOME": "/tmp/profile", "PATH": "/usr/bin", "TMPDIR": "/tmp/private",
                   "TZ": "UTC", "LANG": "fr_CA.UTF-8", "LC_MESSAGES": "fr_CA.UTF-8",
                   "XDG_CACHE_HOME": "/tmp/profile/.cache", "LD_LIBRARY_PATH": "/tmp/native"}
        private = {"HTTPS_PROXY": "private", "ALL_PROXY": "private", "GITHUB_TOKEN": "private",
                   "LC_PRIVATE": "private", "XDG_TOKEN": "private", "LD_PRELOAD": "private"}
        with patch.dict(os.environ, {**runtime, **private}, clear=True):
            result = self.verify()
        self.assertEqual(result, {"status": "ok", "location": "off", "footer": PARSED,
                                  "permission": "off", "reading": "not_requested"})
        self.launch.assert_called_once_with(headless=True, chromium_sandbox=True, env=runtime)
        self.browser.new_context.assert_called_once_with(service_workers="block")
        self.assertEqual(self.urls, ["https://api64.ipify.org/", "https://www.google.com/search?q=calendar"])
        self.footer.scroll_into_view_if_needed.assert_called_once()
        self.parse.assert_called_once_with(FOOTER)
        self.context.grant_permissions.assert_not_called()
        self.context.set_geolocation.assert_not_called()
        self.button.click.assert_not_called()
        self.page.evaluate.assert_not_called()

    def test_non_boolean_location_setting_cannot_enable_geolocation(self):
        result = self.verify(allow_location="false")
        self.assertEqual(result["permission"], "off")
        self.assertNotIn(check._MAPS, self.urls)
        self.context.grant_permissions.assert_not_called()

    def test_exit_mismatch_never_creates_a_regional_context(self):
        self.ip = "192.0.2.10"
        result = self.verify(locale="it-IT", timezone_id="Europe/Rome")
        self.assertEqual(result["status"], "exit_mismatch")
        self.assertEqual(self.urls, [check._IP])
        self.context.browser.new_context.assert_not_called()

    def test_unsupported_context_falls_back_before_navigation_only(self):
        self.page.is_closed.return_value = False
        self.context.browser.is_connected.return_value = True
        local = self.context.browser.new_context.return_value
        local.new_page.side_effect = check.BrowserError("unsupported private details")
        result = self.verify(locale="it-IT", timezone_id="Europe/Rome")
        self.assertEqual((result["status"], result["regional"]), ("ok", "fallback"))
        self.assertEqual(self.urls, [check._IP, check._SEARCH])
        self.assertNotIn("private", str(result))
        local.close.assert_called_once()
        self.context.grant_permissions.assert_not_called()

    def test_regional_context_never_retries_a_refusal_in_native_context(self):
        local = self.context.browser.new_context.return_value
        tab = local.new_page.return_value
        tab.url = check._SEARCH
        tab.goto.return_value.status = 429
        result = self.verify(locale="it-IT", timezone_id="Europe/Rome", allow_location=True)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(self.urls, [check._IP])
        self.context.browser.new_context.assert_called_once_with(
            service_workers="block", locale="it-IT", timezone_id="Europe/Rome")
        tab.goto.assert_called_once()
        local.close.assert_called_once()
        local.grant_permissions.assert_not_called()

    def test_changed_egress_in_new_context_stops_before_search(self):
        for returned, status in (("192.0.2.11", "exit_mismatch"), ("", "exit_unknown")):
            with self.subTest(status=status):
                local = self.context.browser.new_context.return_value
                tab = local.new_page.return_value
                tab.goto.reset_mock()
                tab.url = check._IP
                tab.goto.return_value.status = 200
                tab.goto.return_value.text.return_value = returned
                result = self.verify(locale="it-IT", timezone_id="Europe/Rome", allow_location=True)
                self.assertEqual(result["status"], status)
                tab.goto.assert_called_once_with(check._IP, wait_until="domcontentloaded")
                local.grant_permissions.assert_not_called()
                self.parse.assert_not_called()

    def test_missing_dependency_and_unknown_expected_ip_never_launch(self):
        with patch.object(check, "sync_playwright", None):
            self.assertEqual(check.verify(IP)["error"], "playwright_missing")
        for expected in ("", "unknown"):
            self.assertEqual(self.verify(expected)["status"], "exit_unknown")
        self.launch.assert_not_called()

    def test_missing_invalid_or_different_exit_stops_before_search(self):
        for ip, status in (("", "exit_unknown"), ("<html>", "exit_unknown"),
                           ("192.0.2.10", "exit_mismatch"), ("2001:db8::1", "exit_mismatch")):
            with self.subTest(ip=ip):
                self.ip = ip
                self.urls.clear()
                result = self.verify(allow_location=True)
                self.assertEqual(result["status"], status)
                self.assertEqual(self.urls, [check._IP])
                self.assertNotIn(IP, str(result))
                if ip:
                    self.assertNotIn(ip, str(result))
        self.parse.assert_not_called()
        self.context.grant_permissions.assert_not_called()

    def test_ipv6_normalized_and_only_exact_location_button_clicked_after_evidence(self):
        self.ip = "2001:db8::1\n"
        self.context.set_geolocation.side_effect = lambda *a, **kw: self.parse.assert_called_once()
        self.context.grant_permissions.side_effect = lambda *a, **kw: self.parse.assert_called_once()
        result = self.verify("2001:0DB8:0:0:0:0:0:1", allow_location=True)
        self.assertEqual(result, {"status": "ok", "location": "clicked", "footer": PARSED,
                                  "permission": "granted", "reading": "available"})
        self.assertEqual(self.urls, [check._IP, check._SEARCH, "https://www.google.com/maps"])
        self.context.grant_permissions.assert_called_once_with(["geolocation"], origin="https://www.google.com")
        self.context.set_geolocation.assert_called_once_with(
            {"latitude": 34.0522, "longitude": -118.2437, "accuracy": 5000})
        self.page.get_by_role.assert_called_once_with("button", name=check._LOCATION)
        self.button.click.assert_called_once_with()
        self.page.evaluate.assert_called_once_with(check._READING)
        for name in ("Your location", "我的位置"):
            self.assertRegex(name, check._LOCATION)
        for name in ("Share your location", "我的位置设置", "Accept all"):
            self.assertNotRegex(name, check._LOCATION)

    def test_no_device_location_fallback(self):
        for position in (None, (91, 0), (0, 181), (float("nan"), 1)):
            result = self.verify(allow_location=True, position=position)
            self.assertEqual(result["error"], "invalid_position")
        self.launch.assert_not_called()

    def test_blocked_search_never_scrolls_or_grants_location(self):
        for code, redirect, status in (
                (429, None, "blocked"), (403, None, "blocked"), (500, None, "http_error"),
                (200, "https://www.google.com/sorry/index", "blocked"),
                (200, "https://consent.google.com/m", "consent"),
                (200, "https://example.org/search", "unexpected_page")):
            with self.subTest(code=code, redirect=redirect):
                self.status[check._SEARCH] = code
                self.redirect[check._SEARCH] = redirect or check._SEARCH
                self.assertEqual(self.verify(allow_location=True)["status"], status)
        self.footer.scroll_into_view_if_needed.assert_not_called()
        self.context.grant_permissions.assert_not_called()
        self.button.click.assert_not_called()

    def test_captcha_stops_before_maps(self):
        self.page.locator.return_value.count.return_value = 1
        self.assertEqual(self.verify(allow_location=True)["status"], "blocked")
        self.assertNotIn(check._MAPS, self.urls)
        self.parse.assert_not_called()

    def test_maps_can_run_after_missing_footer_and_report_timeout_separately(self):
        self.footer.wait_for.side_effect = check.BrowserTimeout("missing")
        self.page.evaluate.return_value = "timeout"
        result = self.verify(allow_location=True)
        self.assertEqual(result["status"], "no_footer")
        self.assertEqual(result["footer"]["source"], "unknown")
        self.assertEqual(result["permission"], "granted")
        self.assertEqual(result["location"], "clicked")
        self.assertEqual(result["reading"], "timeout")
        self.parse.assert_not_called()
        self.button.click.assert_called_once()

    def test_rate_limit_during_scroll_stops_before_parsing_or_maps(self):
        def limit():
            self.page.on.call_args.args[1](SimpleNamespace(status=429))
        self.footer.scroll_into_view_if_needed.side_effect = limit
        self.assertEqual(self.verify(allow_location=True)["status"], "blocked")
        self.assertNotIn(check._MAPS, self.urls)
        self.footer.inner_text.assert_not_called()
        self.parse.assert_not_called()

    def test_rate_limit_during_button_check_stops_before_location(self):
        for enabled in (True, False):
            def limit():
                self.page.on.call_args.args[1](SimpleNamespace(status=429))
                return enabled
            self.button.is_enabled.side_effect = limit
            with self.subTest(enabled=enabled):
                self.assertEqual(self.verify(allow_location=True)["status"], "blocked")
        self.context.set_geolocation.assert_not_called()
        self.context.grant_permissions.assert_not_called()
        self.button.click.assert_not_called()

    def test_rate_limit_while_setting_position_prevents_permission(self):
        def limit(position):
            self.page.on.call_args.args[1](SimpleNamespace(status=429))
        self.context.set_geolocation.side_effect = limit
        self.assertEqual(self.verify(allow_location=True)["status"], "blocked")
        self.context.grant_permissions.assert_not_called()
        self.button.click.assert_not_called()

    def test_no_permission_on_maps_consent_or_ambiguous_location_control(self):
        self.redirect[check._MAPS] = "https://consent.google.com/"
        self.assertEqual(self.verify(allow_location=True)["status"], "consent")
        self.redirect.clear()
        self.button.count.return_value = 2
        self.assertEqual(self.verify(allow_location=True)["location"], "unavailable")
        self.button.first.wait_for.side_effect = check.BrowserTimeout("missing")
        self.assertEqual(self.verify(allow_location=True)["location"], "unavailable")
        self.context.grant_permissions.assert_not_called()
        self.button.click.assert_not_called()

    def test_click_error_is_redacted_and_never_retried(self):
        self.button.click.side_effect = RuntimeError("private details " + IP)
        result = self.verify(allow_location=True)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error"], "maps")
        self.assertEqual(result["location"], "failed")
        self.assertNotIn(IP, str(result))
        self.button.click.assert_called_once()
        self.page.evaluate.assert_not_called()


@unittest.skipUnless(os.environ.get("REANCHOR_BROWSER_TEST") == "1", "optional Chromium fixture")
class ChromiumFixtureTest(unittest.TestCase):
    def test_regional_browser_verification_uses_only_intercepted_pages(self):
        from playwright.sync_api import BrowserContext
        new_page = BrowserContext.new_page
        seen = []
        readings = {}
        footer = "Italia<br>Roma, Italia - In base al tuo indirizzo IP"

        def intercept(route):
            url = route.request.url
            seen.append(url)
            if url == check._IP:
                route.fulfill(body=IP, content_type="text/plain")
            elif url == check._SEARCH:
                route.fulfill(body=f"<footer>{footer}</footer>", content_type="text/html")
            elif url == check._MAPS:
                route.fulfill(body='<button onclick="console.log(1)">Condividi la tua posizione</button>'
                                   '<button onclick="console.log(2)">La tua posizione</button>',
                              content_type="text/html")
            else:
                route.abort()

        def guarded_page(context):
            context.route("**/*", intercept)
            page = new_page(context)
            page.on("console", lambda msg: clicks.append(msg.text) if msg.type == "log" else None)
            if seen:
                readings["language"] = page.evaluate("navigator.language")
                readings["timezone"] = page.evaluate("Intl.DateTimeFormat().resolvedOptions().timeZone")
            return page

        clicks = []
        with patch.object(BrowserContext, "new_page", guarded_page):
            result = check.verify(IP, locale="it-IT", timezone_id="Europe/Rome",
                                  allow_location=True, position=(41.90, 12.49))
        self.assertEqual(seen, [check._IP, check._IP, check._SEARCH, check._MAPS])
        self.assertEqual(readings, {"language": "it-IT", "timezone": "Europe/Rome"})
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["footer"]["country"], "IT")
        self.assertEqual(result["regional"], "verified")
        self.assertEqual(result["permission"], "granted")
        self.assertEqual(result["location"], "clicked")
        self.assertEqual(result["reading"], "available")
        self.assertEqual(clicks, ["2"])
        print("Verified regional context egress recheck, Italian footer and exact local position control.")

    def test_sandboxed_chromium_with_intercepted_pages(self):
        pages = {
            check._IP: IP,
            check._SEARCH: '<div style="height:2500px">Outside footer</div>'
                           '<footer><span hidden>Hidden</span>' + FOOTER.replace("\n", "<br>") + '</footer>',
            check._MAPS: '<button onclick="document.title+=1">Share your location</button>'
                         '<button aria-label="Your location" onclick="document.title+=2"></button>',
        }
        visited = []
        observed = {}
        session = check._session
        parser = check.parse_footer

        def intercept(route):
            url = route.request.url
            if url not in pages:
                return route.abort()
            visited.append(url)
            route.fulfill(body=pages[url], content_type="text/plain" if url == check._IP else "text/html")

        @contextmanager
        def offline():
            with session() as context:
                context.route("**/*", intercept)

                def parse(text):
                    observed["text"] = text
                    observed["scroll"] = context.pages[0].evaluate("window.scrollY")
                    return parser(text)

                with patch.object(check, "parse_footer", parse):
                    yield context
                observed["clicks"] = context.pages[0].title()
                observed["permission"] = context.pages[0].evaluate(
                    "async () => (await navigator.permissions.query({name: 'geolocation'})).state")
                observed["point"] = context.pages[0].evaluate(
                    "() => new Promise((ok,fail) => navigator.geolocation.getCurrentPosition("
                    "p => ok([p.coords.latitude,p.coords.longitude]),fail,{timeout:5000}))")

        with patch.object(check, "_session", offline):
            result = check.verify(IP, allow_location=True, position=LOS_ANGELES)
        self.assertEqual(result, {"status": "ok", "location": "clicked", "footer": PARSED,
                                  "permission": "granted", "reading": "available"})
        self.assertEqual(observed["point"], list(LOS_ANGELES))
        self.assertEqual(visited, list(pages))
        self.assertGreater(observed["scroll"], 0)
        self.assertEqual(observed["text"], FOOTER)
        self.assertEqual(observed["clicks"], "2")
        self.assertEqual(observed["permission"], "granted")
