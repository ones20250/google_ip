"""Only synthetic HTML. No browser, site contact, or saved page content."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import gip_search_page as page


RESULT = '<div id="search"><a href="https://example.org/private"><h3>A result</h3></a></div>'
FOOTER = '<footer>United States - From your IP address</footer>'


class SearchPageTest(unittest.TestCase):
    def check(self, html, kind, source="unknown", country=""):
        with patch("socket.socket", side_effect=AssertionError("must be offline")):
            observed = page.classify(html)
        self.assertEqual(observed, dict(kind=kind, source=source, country=country))
        self.assertTrue(page.valid(observed))

    def test_result_body_and_ip_attribution_are_separate(self):
        self.check(RESULT, "results")
        self.check(FOOTER, "unknown", "ip", "US")
        self.check(RESULT + FOOTER, "results", "ip", "US")
        self.check(RESULT + '<footer>Hong Kong - From your IP address</footer>', "results", "ip", "HK")
        self.check('<main><h3><a href="/url?q=secret">title</a></h3></main>'
                   '<div id="fbar"><div>United States</div><span>Private Town, CA</span>'
                   ' - <span>From your internet address</span></div>', "results", "ip", "US")
        self.check('<div id="rso"><a href="https://example.org"><span role="heading">标题</span></a></div>'
                   '<div id="footcnt">香港<br>九龍 - 來自您的 IP 位址</div>', "results", "ip", "HK")

    def test_no_results_empty_unknown_and_interstitial(self):
        for html in ("", "  ", "<html><body></body></html>"):
            self.check(html, "empty")
        for html in ("<!doctype html><p>unrecognized response</p>", "<main><h3>Title alone</h3></main>",
                     '<a href="https://example.org/"><h3>Unrelated heading</h3></a>',
                     '<script>var cfg={"userLocationCountryCode":"US"}</script>'):
            self.check(html, "unknown")
        for text in ("Your search - weather - did not match any documents.", "No results found.",
                     "No results found for test", "没有找到相关结果"):
            self.check("<main>" + text + "</main>" + FOOTER, "no_results", "ip", "US")
        for html in ("<p>Please enable JavaScript to continue.</p>", "<p>Before you continue to Google</p>",
                     '<noscript><meta http-equiv="refresh" content="0;url=/retry"></noscript>',
                     '<noscript>Please enable JavaScript to continue</noscript>', '<title>Access denied</title>',
                     '<form id="captcha-form">verify</form>'):
            self.check(html + FOOTER, "interstitial")
        self.check(RESULT.replace("A result", "How to enable JavaScript") + FOOTER, "results", "ip", "US")

    def test_no_location_from_script_result_snippet_or_query(self):
        self.check(RESULT.replace("private", "search?q=x&hl=en&gl=US").replace(
            "A result", "United States - From your IP address"), "results")
        for html in ('<script>{"userLocationCountryCode":"US","gl":"US"}</script>',
                     '<span>United States - From your IP address</span>',
                     '<article>' + FOOTER + '</article>', '<aside>' + FOOTER + '</aside>',
                     '<div id="rso">' + FOOTER + '</div>',
                     '<footer>United States - Update your location</footer>'):
            self.check(RESULT + html, "results")

    def test_hidden_elements_do_not_supply_evidence(self):
        for html in ('<div hidden>{}</div>', '<template>{}</template>', '<noscript>{}</noscript>',
                     '<div style="display:none !important">{}</div>', '<div aria-hidden="true">{}</div>',
                     '<style>.hide{{visibility:hidden}}</style><div class="quiet hide">{}</div>',
                     '<div id="gone">{}</div><style>#gone{{display:none}}</style>'):
            self.check(RESULT + html.format(FOOTER), "results")
            self.check(html.format(RESULT) + FOOTER, "unknown", "ip", "US")
        self.check(RESULT + '<style media="print">.hide{display:none}</style>'
                   '<div class="hide">' + FOOTER + '</div>', "results", "ip", "US")

    def test_conflict_non_ip_and_ambiguous_location(self):
        for marker in ("From your device", "From your past activity", "根据您过去的活动"):
            self.check(RESULT + f"<footer>United States - {marker}</footer>", "results", "other")
        self.check(RESULT + FOOTER + FOOTER, "results", "ip", "US")
        self.check(RESULT + FOOTER + "<footer>United States - From your device</footer>", "results", "conflict")
        self.check(RESULT + FOOTER + "<footer>Hong Kong - From your IP address</footer>", "results", "conflict")
        self.check(RESULT + "<footer>United States - From your IP address or From your device</footer>",
                   "results", "conflict")
        self.check(RESULT + "<footer>San Jose, CA - From your IP address</footer>", "results", "ip")
        self.check(RESULT + "<footer>192.0.2.4 - From your IP address</footer>", "results", "ip")

    def test_bounds_and_malformed_markup_fail_closed(self):
        for html in (None, b"body", "<div>" * 300 + FOOTER, "x" * page._MAX_HTML + FOOTER,
                     FOOTER * 15, "<footer>" + "x" * page._MAX_FOOTER + "</footer>" + FOOTER,
                     "<footer>United States - From your IP address"):
            self.check(html, "unknown")

    def test_closed_schema(self):
        item = page.classify(RESULT + FOOTER)
        for invalid in (None, [], {}, dict(item, kind="unknown\n"), dict(item, country="us"),
                        dict(item, source="other"), dict(item, source=[]), dict(item, country={}),
                        dict(item, country="US\x1b"), dict(item, kind="empty"), dict(item, country="ZZ"),
                        dict(item, url="https://example.org"), dict(item, place="Private Town")):
            self.assertFalse(page.valid(invalid))
