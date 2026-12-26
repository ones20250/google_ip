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
        for html, kind in (("<p>Please enable JavaScript to continue.</p>", "enablejs"),
                           ("<p>Before you continue to Google</p>", "consent"),
                           ('<noscript><meta http-equiv="refresh" content="0;url=/retry"></noscript>', "refresh"),
                           ('<noscript>Please enable JavaScript to continue</noscript>', "enablejs"),
                           ('<title>Access denied</title>', "denied"),
                           ('<form id="captcha-form">verify</form>', "captcha"),
                           ("<p>If you are having trouble accessing Google Search…</p>", "interstitial"),
                           ('<iframe src="https://www.google.com/recaptcha/api2/anchor"></iframe>', "captcha"),
                           ('<form action="https://consent.google.com/save"></form>', "consent"),
                           ("<main>请启用 JavaScript</main>", "enablejs"),
                           ("<main>Unusual traffic from your computer network</main>", "denied")):
            self.check(html + FOOTER, kind)
            self.assertFalse(page.valid(dict(kind=kind, source="ip", country="US")))
        self.check(RESULT.replace("A result", "How to enable JavaScript") + FOOTER, "results", "ip", "US")

    def test_refresh_destination_and_noscript_priority(self):
        for target in ("/httpservice/retry/enablejs?sei=private&amp;next=x",
                       "https://www.google.com.hk/httpservice/retry/enablejs?x=private",
                       "https://www.google.com/enablejs"):
            meta = f"""<META HTTP-EQUIV="Refresh" content=" 0 ; URL = '{target}' ">"""
            fallback = "<head><noscript>" + meta + "</noscript></head>"
            self.check(fallback + FOOTER, "enablejs")
            self.check(fallback + "<p>Trouble accessing Google Search</p>", "enablejs")
            self.check(fallback + RESULT + FOOTER, "results", "ip", "US")
            self.check(fallback + "<main>No results found.</main>", "no_results")
            self.check(meta + RESULT + FOOTER, "enablejs")
        for target in ("/search?q=enablejs", "/retry?next=/enablejs", "/enablejs.extra", "/foo/enablejs",
                       "https://www.google.com.example/enablejs", "https://example.org/enablejs",
                       "/enablejs?" + "x" * 4200):
            self.check(f'<meta http-equiv="refresh" content="0;url={target}">' + FOOTER, "refresh")

    def test_no_signals_from_hidden_content_scripts_or_snippets(self):
        for html in ('<div hidden><noscript>Enable JavaScript</noscript></div>',
                     '<template><meta http-equiv="refresh" content="0;url=/enablejs"></template>',
                     '<script>const t=\'<meta http-equiv="refresh" content="0;url=/enablejs">\'</script>',
                     '<div id="gone"><form id="captcha-form"></form></div><style>#gone{display:none}</style>',
                     '<a href="/enablejs">Enable JavaScript</a>',
                     '<article>Please enable JavaScript</article>',
                     '<title>enable javascript - Google Search</title>',
                     '<p>How to enable JavaScript</p>',
                     '<form action="https://consent.google.com.example/save"></form>'):
            self.check(html + FOOTER, "unknown", "ip", "US")
        self.check('<div class="g-recaptcha"></div>' + RESULT + FOOTER, "captcha")
        self.check('<p>Enable JavaScript</p>' + RESULT + FOOTER, "results", "ip", "US")

    def test_visible_snapshot_treats_text_as_plain_text(self):
        footer = ["United States - From your IP address"]
        self.assertEqual(page.rendered(True, "How to enable JavaScript", footer), page.classify(RESULT + FOOTER))
        self.assertEqual(page.rendered(False, "Enable JavaScript", footer)["kind"], "enablejs")
        self.assertEqual(page.rendered(False, "", [])["kind"], "empty")
        self.assertEqual(page.rendered(False, RESULT, [])["kind"], "unknown")
        self.assertEqual(page.rendered(False, "No results found.", footer)["kind"], "no_results")
        for bad in (None, [None], footer * 13, ["x" * 16385]):
            self.assertEqual(page.rendered(True, "test", bad)["kind"], "unknown")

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
