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
