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
