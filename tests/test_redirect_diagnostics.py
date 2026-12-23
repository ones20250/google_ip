"""Offline redirect, provenance and quality regressions for the dual HTTP worker."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import gip_history as history
    import gip_http
    import reanchor as worker


class RedirectTest(unittest.TestCase):
    def test_search_followups_count_only_terminal_outcome_and_keep_first_hop(self):
        src = "https://www.google.com/search?q=private"
        hk = "https://www.google.com.hk/search?q=private"
        def redirected():
            return gip_http.event("search", src, 302, {"location": hk}, False)

        summary = dict(attempted=0, succeeded=0, final_succeeded=0, kinds={}, outcomes={}, events=[])
        item = redirected()
        next_hop = gip_http.event("search", hk, 302, {"location": "?q=private&hl=en"}, False)
        item["followup"] = next_hop
        next_hop["followup"] = gip_http.event("search", hk, 200, {"Set-Cookie": "private"}, False)
        self.assertIs(gip_http.last_event(item), next_hop["followup"])
        self.assertIn("跨站跟随 HTTP 302", gip_http.describe_action(item))
        self.assertIn("同站跟随 HTTP 200", gip_http.describe_action(item))
        self.assertNotIn("未跟随", gip_http.describe_action(item))
        gip_http.count_action(summary, item)
        for event in (dict(http=0, result="error"), gip_http.event("search", hk, 503, {}, False),
                      gip_http.event("search", hk, 429, {}, True), gip_http.event("search", hk, 200, {}, True),
                      gip_http.event("search", hk, 302, {"location": "//consent.google.com/"}, True),
                      gip_http.event("search", hk, 302, {"location": src}, False),
                      gip_http.event("search", hk, 302, {}, False)):
            gip_http.count_action(summary, dict(redirected(), followup=event))
        gip_http.count_action(summary, redirected())
        gip_http.count_action(summary, gip_http.event("search", src, 200, {}, False))
        counts = summary["kinds"]["search"]
        outcome = gip_http.outcome(summary, "search", counts)
        self.assertEqual(counts, dict(attempted=10, succeeded=1, redirected=9, http_302=9))
        self.assertEqual((outcome["checked"], outcome["cross_followed"], outcome["verified"]), (8, 8, 1))
        self.assertEqual((outcome["hk"], summary["ordinary_302"], summary["final_succeeded"]), (9, 1, 2))
        self.assertEqual(gip_http.search_breakdown(summary, counts, outcome),
                         dict(cross_origin=2, error=1, http_error=1, blocked=3, unresolved=3))
        self.assertNotIn("private", json.dumps(summary))
        for invalid in (dict(checked=0), dict(cross_followed=9), dict(verified=True), dict(landing_ok=1)):
            bad = dict(summary, outcomes={"search": dict(outcome, **invalid)})
            self.assertIsNone(gip_http.outcome(bad, "search", counts))

    def test_homepage_verification_is_never_a_search_or_country(self):
        src = "https://www.google.com/search?q=private"
        hk = "https://www.google.com.hk/"
        for second in (False, True):
            for status, result in ((200, "ok"), (200, "blocked"), (429, "blocked"), (0, "error")):
                with self.subTest(second=second, result=result):
                    summary = dict(attempted=0, succeeded=0, final_succeeded=0, kinds={}, outcomes={}, events=[])
                    location = hk + "search?q=private" if second else hk
                    item = gip_http.event("search", src, 302, {"Location": location}, False)
                    if second:
                        item["followup"] = gip_http.event("search", location, 302, {"Location": "/"}, False)
                    final = dict(http=status, result=result, landing_only=True)
                    gip_http.last_event(item)["followup"] = final
                    gip_http.count_action(summary, item)
                    counts = summary["kinds"]["search"]
                    data = gip_http.outcome(summary, "search", counts)
                    self.assertEqual((summary["attempted"], summary["final_succeeded"]), (1, 0))
                    self.assertEqual((data["checked"], data["verified"], data["landing_only"]), (int(second), 0, 1))
                    self.assertEqual(data["landing_ok"], int(result == "ok"))
                    self.assertEqual(summary.get("ordinary_302", 0), int(result == "ok"))
                    detail = gip_http.search_breakdown(summary, counts, data)
                    self.assertEqual(detail["unresolved" if result == "ok" else result], 1)
                    self.assertIn("独立核验首页（不计搜索成功）", gip_http.describe_action(item))

    def test_non_search_followup_can_complete_multiple_actions(self):
        summary = dict(attempted=0, succeeded=0, final_succeeded=0, kinds={}, outcomes={}, events=[])
        for _ in range(2):
            item = gip_http.event("maps", "https://www.google.com/maps", 302, {"Location": "/maps/"}, False)
            item["followup"] = dict(http=200, result="ok")
            gip_http.count_action(summary, item)
        data = gip_http.outcome(summary, "maps", summary["kinds"]["maps"])
        self.assertEqual((data["checked"], data["verified"], data["final_succeeded"]), (2, 2, 2))

    def test_malformed_history_cannot_override_a_refusal_or_landing(self):
        for stop in (dict(http=429, result="blocked"), dict(http=200, result="ok", landing_only=True)):
            stop["followup"] = dict(http=204, result="ok")
            first = dict(kind="search", http=302, result="redirect", followup=stop)
            self.assertIs(gip_http.last_event(first), stop)
            self.assertNotIn("HTTP 204", gip_http.describe_action(first))

    def test_search_errors_are_separate_from_cross_domain_and_unknown_after_truncation(self):
        summary = dict(attempted=0, succeeded=0, final_succeeded=0, kinds={}, outcomes={}, events=[])
        for _ in range(gip_http.MAX_EVENTS+1):
            gip_http.count_action(summary, dict(kind="search", http=302, result="redirect",
                                                redirect=dict(reason="regional", host="www.google.com.hk")))
        for result, code in (("ok", 200), ("error", 0), ("blocked", 429), ("http_error", 503),
                             ("redirect", 302)):
            gip_http.count_action(summary, dict(kind="search", http=code, result=result))
        counts = summary["kinds"]["search"]
        outcome = gip_http.outcome(summary, "search", counts)
        self.assertEqual(gip_http.search_breakdown(summary, counts, outcome),
                         dict(cross_origin=gip_http.MAX_EVENTS + 1, blocked=1, error=1, http_error=1,
                              unresolved=gip_http.MAX_EVENTS + 2))
        for bad in (None, True, -1, {}, 10):
            self.assertIsNone(gip_http.search_breakdown(summary, counts, dict(outcome, error=bad)))

    def test_only_recognized_302_responses_qualify_for_independent_probes(self):
        src = "https://www.google.com/search"
        hk = "https://www.google.com.hk/search?q=hidden"
        def known(dst, *, status=302, blocked=False):
            return bool(gip_http.event("search", src, status, {"Location": dst}, blocked).get("ordinary_302"))

        self.assertTrue(known(hk))
        self.assertFalse(known(hk, blocked=True))
        self.assertFalse(known(hk, status=307))
        for dst in (None, "http://www.google.com.hk/", "//www.google.com.hk/login", "//www.google.com.hk/sorry/",
                    "//www.google.com.hk:9999/", "//www.google.com.hk.example/", "//www.google.com.hk/%73orry",
                    "//www.google.com.hk/consent", "//accounts.google.com/", "https://[bad", "//consent.google.com/"):
            with self.subTest(dst=dst):
                self.assertFalse(known(dst))
        src = "https://news.google.com/home?hl=en&gl=US"
        edition = "/home?hl=en&gl=US&ceid=US:en"
        for url, dst in ((src, edition), (src + "&ceid=US:en", edition), (src, "/home?ceid=US:en")):
            item = gip_http.event("news", url, 302, {"Location": dst}, False)
            self.assertTrue(item["ordinary_302"])
        for dst in ("/home?ceid=HK:en", "/home?ceid=US:fr", "/home?gl=HK&ceid=US:en",
                    "/home?ceid=US:en&token=hidden", "/home?ceid=US:en&ceid=US:en", "/login?ceid=US:en"):
            with self.subTest(dst=dst):
                self.assertNotIn("ordinary_302", gip_http.event("news", src, 302, {"Location": dst}, False))

    def test_news_verification_is_bounded_to_the_requested_edition(self):
        src = "https://news.google.com/home?hl=en&gl=US"
        expected = "https://news.google.com/home?hl=en-US&gl=US&ceid=US:en"
        query = "?gl=US&ceid=US%3Aen&hl=en-US"
        for dst in (expected, "/home" + query, query):
            self.assertEqual(gip_http.news_target(src, {"Location": dst}), expected)
        for dst in ("http://news.google.com/home", "//news.google.com:8443/home", "//name@news.google.com/home",
                    "//news.google.com.other.example/home", "/other", "//www.google.com/home"):
            self.assertIsNone(gip_http.news_target(src, {"Location": dst + query}))
        for dst in (query + "&token=hidden", query + "&ceid=US:en", query + "#x", query.replace("US%", "HK%"),
                    query.replace("ceid=", "ce%69d="),
                    query.replace("en-US", "en-GB"), query.replace("gl=US", "gl=HK"), "?ceid=US:en",
                    "?hl=en&gl=US&ceid=US:fr", "?gl=US&gl=US&ceid=US:en"):
            self.assertIsNone(gip_http.news_target(src, {"Location": dst}))

    def test_failed_followup_is_never_retried_or_counted_as_an_action(self):
        args = SimpleNamespace(ip_version="4", exit_id="example", actions=3, bind=None,
                               fast=True, dry_run=False, no_probe=False)
        redirect = (302, {"location": "/home?hl=en&gl=US&ceid=US:en"}, "")
        replies = [redirect, TimeoutError("hidden"), redirect, (200, {}, "")]
        with (patch.object(worker, "pick_kind", return_value="news"),
              patch.object(worker, "load_keywords", return_value=(["test"], "seed")),
              patch.object(worker.time, "sleep"), patch.object(worker.Transport, "_request", side_effect=replies) as get):
            worker.run_session(worker.load_regions()["US-Los_Angeles"], args, Mock(), "192.0.2.1")
        self.assertEqual(get.call_count, 4)
        summary = args.request_summary
        self.assertEqual((summary["attempted"], summary["succeeded"], summary["final_succeeded"]), (3, 1, 1))
        data = gip_http.outcome(summary, "news", summary["kinds"]["news"])
        self.assertEqual((data["checked"], data["verified"], data["unresolved"]), (1, 0, 2))
        self.assertNotIn("hidden", json.dumps(summary))
        data["checked"] = 2
        self.assertIsNone(gip_http.outcome(summary, "news", summary["kinds"]["news"]))

    def test_safe_categories_and_redaction(self):
        for value, reason in (
            ("https://www.google.com.hk/search?q=hidden", "regional"),
            ("//news.google.com/home?ceid=US:en&x=hidden", "same_path"),
            ("/articles/hidden", "same_origin"), ("https://accounts.google.com/", "login"),
            ("http://news.google.com/home", "downgrade"), ("//consent.youtube.com/", "consent"),
            ("//www.google.com.hk.hidden.example/", "external"), ("https://192.0.2.1", "external"),
            ("https://hidden@www.google.com/", "invalid"), ("https://[bad", "invalid"),
            ("https://www.google.com:bad", "invalid"), ("https://", "invalid"),
            ("/sorry/index", "sorry"), ("/home\r\nhidden", "invalid"), (None, "missing"),
        ):
            with self.subTest(reason=reason):
                info = gip_http.redirect_info("https://news.google.com/home", {"LoCaTIoN": value})
                self.assertEqual(info["reason"], reason)
                self.assertEqual(bool(info.get("ceid_added")), reason == "same_path")
                self.assertNotIn("hidden", json.dumps(info))
                self.assertNotIn("192.0.2.1", json.dumps(info))
        for data in ({"host": "hidden.example", "reason": "regional"},
                     {"host": ["hidden"], "reason": "invalid"}, {"reason": ["hidden"]}):
            self.assertNotIn("hidden", gip_http.redirect_label(data))

    def test_unresolved_probes_never_infer_a_country(self):
        for status in gip_http.REDIRECTS:
            for location, reason in (("//www.google.com.hk/", "regional"), (None, "missing"),
                                     ("/sorry/index", "sorry"), ("https://[bad", "invalid"),
                                     ("//consent.google.com./m", "consent"), ("/again", "same_path")):
                with self.subTest(status=status, reason=reason):
                    t = worker.Transport()
                    t._request = Mock(return_value=(status, {"Location": location}, '{"userLocationCountryCode":"US"}'))
                    signal = worker.read_signal(t, *worker.PROBES[0][1:])
                    self.assertEqual(signal["country"], "")
                    expected = "blocked" if reason in ("sorry", "consent") else "redirect"
                    self.assertEqual(signal["source"], expected)
                    self.assertEqual(signal["redirect"]["reason"], reason)
                    # At the hop limit the last request and its target are both /again.
                    self.assertEqual(t._request.call_count, 6 if reason == "same_path" else 1)

    def test_redirect_body_cannot_skip_a_consent_challenge(self):
        t = worker.Transport()
        t._request = Mock(return_value=(302, {"location": "/step"},
                                        '<form action="https://consent.google.com/save"></form>'))
        signal = worker.read_signal(t, *worker.PROBES[0][1:])
        self.assertEqual(signal["source"], "blocked")
        t._request.assert_called_once()

    def test_large_custom_session_keeps_counts_and_bounds_event_storage(self):
        args = SimpleNamespace(ip_version="4", exit_id="example", actions=40, bind=None,
                               fast=True, dry_run=False, no_probe=False)
        replies = [(302, {"location": "/home?ceid=US:en"}, "")] * 38 + [TimeoutError(), (200, {}, "")]
        with (patch.object(worker, "pick_kind", return_value="news"),
              patch.object(worker, "load_keywords", return_value=(["test"], "seed")),
              patch.object(worker.time, "sleep"), patch.object(worker.Transport, "_request", side_effect=replies) as get):
            self.assertTrue(worker.run_session(worker.load_regions()["US-Los_Angeles"], args, Mock(), "192.0.2.1"))
        stats = args.request_summary
        self.assertEqual(get.call_count, 40)
        self.assertEqual(len(stats["events"]), gip_http.MAX_EVENTS)
        self.assertEqual(stats["kinds"]["news"], dict(attempted=40, succeeded=1, redirected=38, http_302=38))

    def test_quality_and_report_preserve_old_denominators(self):
        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()) as out:
            state = Path(tmp)
            for family in ("4", "6"):
                for old in (True, False):
                    kinds = {"search": dict(attempted=2, succeeded=0), "news": dict(attempted=1, succeeded=0),
                             "eco": dict(attempted=2, succeeded=2), "netprobe": dict(attempted=1, succeeded=1)}
                    stats = dict(attempted=6, succeeded=3, planned=6, kinds=kinds)
                    google = dict(source="redirect", http=302, country="")
                    if not old:
                        kinds["search"].update(http_302=2)
                        kinds["news"].update(http_302=0)
                        google.update(redirect={"reason": "regional", "host": "www.google.com.hk"})
                        stats["events"] = [{"kind": "news", "http": 503, "result": "http_error"}]
                    history.append_record(state, dict(
                        ip_version=family, route="dual", exit_id="test", ts=history.now(), expected_country="US",
                        session="partial", requests=stats, ip_country="US", verdict="PARTIAL",
                        jump="", yt_premium="US", yt_music="", signals={"google": google,
                            "yt_music": {"source": "unsupported", "http": 200, "country": ""}}))
                    if old and family == "4":
                        history.quality(state)
            history.quality(state)
            history.report(state)
        text = out.getvalue()
        for phrase in ("搜索和新闻合计 0/3（0.0%）", "常规请求成功 3/6（50.0%）", "连通检查 1/1",
                       "新闻 HTTP 503", "地区不可用", "US 无法确定", "未记录跳转目标",
                       "www.google.com.hk", "IPv6", "IPv4", "旧记录未保存"):
            self.assertIn(phrase, text)
        self.assertEqual(text.count("本组搜索成功 0/4（0.0%），HTTP 302 / 有统计的请求 2/2"), 2)
        self.assertEqual(text.count("本组新闻成功 0/2（0.0%），HTTP 302 / 有统计的请求 0/1"), 2)
        self.assertNotIn("US 达标", text)

    def test_bad_totals_and_pending_family_updates(self):
        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()) as out:
            state = Path(tmp)
            history.begin_job(state, True)
            for family in ("4", "6", "4"):
                history.health(state, "开始", family=family)
                history.health(state, "部分完成", family=family)
            self.assertEqual(history.read_health(state)["dual"]["4"]["partials"], 2)
            history.health(state, "完成", family="4")
            history.show_health(state)
            history._show_requests({"requests": dict(attempted=1, succeeded=1, planned=1,
                kinds={"news": {"attempted": 1, "succeeded": 0}})})
        self.assertIn("分项统计缺失或无效", out.getvalue())
        self.assertIn("连续部分完成 1", out.getvalue())
        self.assertNotIn("连续部分完成 2", out.getvalue())
