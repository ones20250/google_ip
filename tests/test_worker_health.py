"""Run the enhanced CLI against synthetic responses and a disposable state directory."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT), *sys.path]):
    import browser_check
    import reanchor as worker


IP = "192.0.2.72"
CITY = ("--region", "US-Los_Angeles")
OK = (200, {}, "")
WORDS = (200, {}, "<rss><channel><item><title>example</title></item></channel></rss>")


def location(code):
    return 200, {}, json.dumps({"success": True, "ip": IP, "country_code": code,
                                "latitude": 41.9028, "longitude": 12.4964})


def pages(code):
    google = (200, {}, json.dumps({"userLocationCountryCode": code}))
    youtube = (200, {}, json.dumps({"INNERTUBE_CONTEXT_GL": code}))
    return [google, youtube, youtube]


class WorkerHealthTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.state = Path(stack.enter_context(TemporaryDirectory()))
        # No seed files, regardless of what countries are added to the package later.
        (self.state / "regions.json").write_bytes((ROOT / "regions.json").read_bytes())
        stack.enter_context(patch.object(sys, "path", [str(ROOT), *sys.path]))
        stack.enter_context(patch.dict(os.environ, REANCHOR_MANAGED="1"))
        stack.enter_context(patch.object(worker, "BASE_DIR", self.state))
        stack.enter_context(patch.object(worker, "STATE_DIR", self.state))
        stack.enter_context(patch.object(worker, "HAVE_CFFI", True))
        stack.enter_context(patch.object(worker.time, "sleep"))
        stack.enter_context(patch.object(worker.random, "randint", side_effect=lambda low, high: low))
        stack.enter_context(patch.object(worker, "pick_kind", return_value="maps"))
        self.address = stack.enter_context(patch.object(worker, "public_ip", return_value=IP))
        self.request = stack.enter_context(patch.object(worker.Transport, "_request"))
        self.browser = stack.enter_context(patch.object(browser_check, "verify",
                                                        return_value={"status": "no_footer"}))
        self.history = self.state / "probe_history.jsonl"
        self.maintenance = self.state / "maintain_state.json"

    def cli(self, *args):
        with (patch.object(sys, "argv", ["reanchor.py", *args]),
              redirect_stdout(StringIO()), redirect_stderr(StringIO())):
            worker.main()

    def stopped(self, *args):
        with self.assertRaises(SystemExit) as error:
            self.cli(*args)
        self.assertEqual(error.exception.code, 3)
        self.assertEqual(self.health()["phase"], "失败")

    def health(self):
        return json.loads((self.state / "health.json").read_text(encoding="utf-8"))

    def records(self):
        return [json.loads(line) for line in self.history.read_text(encoding="utf-8").splitlines()]

    def test_auto_location_cannot_redefine_the_expected_country(self):
        self.request.side_effect = [location("US"), *pages("CN"), location("CN"), *pages("CN"),
                                    location("CN"), *pages("CN")]
        self.cli("probe", "--expect-country", "us")
        self.cli("probe", "--expect-country", "US")
        self.cli("probe")
        actual = [(r["ip_country"], r["expected_country"], r["verdict"]) for r in self.records()]
        self.assertEqual(actual, [("US", "US", "CN_LOCKED"), ("CN", "US", "CN_LOCKED"),
                                  ("CN", None, "ALIGNED")])

    def test_first_sample_after_unterminated_history_tail_is_preserved(self):
        self.request.side_effect = pages("US")
        self.cli("probe", *CITY)
        first = self.history.read_bytes().rstrip()
        for tail, limit, expected in ((first, 8192, ["OK", "OK"]),
                                      (b'{"ts":"\xe8', 8192, [None, "OK"]),
                                      (b'{"ts":"\xe8', 1, [None, "OK"])):
            with self.subTest(limit=limit, tail=tail[:10]), patch.object(worker.history, "HISTORY_LIMIT", limit):
                self.history.write_bytes(tail)
                self.request.side_effect = pages("US")
                self.cli("probe", *CITY)
                rotated = self.state / (worker.history.HISTORY + ".1")
                self.assertEqual(rotated.exists(), len(tail) >= limit)
                rows = list(worker.history.records(self.state))
                self.assertEqual([row.get("verdict") for row, _ in rows], expected)
                self.assertIsNotNone(rows[-1][1])

    def test_route_selection_is_preserved_across_family_pinning_and_legacy_history(self):
        self.request.side_effect = [location("CA"), *pages("US")] * 2
        self.cli("probe", "--expect-country", "US")
        self.cli("probe", "--expect-country", "US", "--ipv4")
        rows = self.records()
        self.assertEqual([(r["route"], r["ip_version"]) for r in rows], [("default", "4"), ("fixed", "4")])
        for route in ("dual", None):
            row = rows[1].copy()
            if route:
                row["route"] = route
            else:
                del row["route"]
            with self.history.open("a", encoding="utf-8") as out:
                print(json.dumps(row), file=out)
        for report in (worker.history.quality, worker.history.report):
            out = StringIO()
            with redirect_stdout(out):
                report(self.state)
            for label in ("默认出口 IPv4", "指定线路 IPv4", "双栈轮换 IPv4", "历史未区分线路 IPv4"):
                self.assertEqual(out.getvalue().count(label), 1)
        out = StringIO()
        with redirect_stdout(out):
            worker.history.quality(self.state)
        self.assertIn("IP 库估计 CA", out.getvalue())
        self.assertIn("页面固定期望 US 达标", out.getvalue())
        self.assertIn("IP 库估计与三路页面读数不同", out.getvalue())

    def test_only_connectivity_success_is_partial_even_with_three_matching_pages(self):
        now = datetime.now(timezone.utc)
        with (patch.object(worker, "_ok_streak", return_value=(14, now - timedelta(days=4), now)),
              patch.object(worker, "pick_kind", side_effect=["search", "news", "maps", "eco", "netprobe"])):
            self.request.side_effect = [WORDS, (500, {}, ""), (503, {}, ""), TimeoutError(),
                                        (500, {}, ""), (204, {}, "")] + pages("US")
            self.cli("run", *CITY)
            row, = self.records()
            self.assertEqual((row["session"], row["verdict"]), ("partial", "OK"))
            self.assertEqual(row["requests"]["succeeded"], 1)
            self.assertEqual(row["requests"]["kinds"]["netprobe"]["succeeded"], 1)
            self.assertEqual(self.health()["phase"], "部分完成")
            self.assertIn("1/5", self.health()["reason"])
            saved, = json.loads(self.maintenance.read_text()).values()
            self.assertEqual(set(saved), {"attempt_full", "attempt_light"})
            out = StringIO()
            with redirect_stdout(out):
                worker.history.quality(self.state)
            for expected in ("常规请求成功 1/5", "连通检查 1/1", "搜索 0/1", "地区读数 3/3", "US 达标"):
                self.assertIn(expected, out.getvalue())
            self.assertNotIn("example", out.getvalue() + self.history.read_text(encoding="utf-8"))
            self.request.reset_mock()
            self.cli("run", *CITY)
            self.request.assert_not_called()
            self.assertEqual(self.health()["phase"], "降频跳过")

    def test_partial_request_statistics_without_probe_and_no_extra_network(self):
        self.request.side_effect = [WORDS, OK, TimeoutError()]
        self.cli("run", *CITY, "--actions", "2", "--no-probe")
        self.assertEqual(self.request.call_count, 3)
        self.assertEqual(self.health()["phase"], "部分完成")
        self.assertIn("1/2", self.health()["reason"])
        self.assertFalse(self.history.exists())

    def test_rss_failure_types_cache_and_protection(self):
        xml = "<rss><channel><item><title> </title></item><item><title>\n  test\u00a0topic \r\n</title></item>" \
              "<item><title>TEST TOPIC</title></item></channel></rss>"
        self.request.side_effect = [(200, {}, xml), OK] + pages("US")
        self.cli("run", *CITY, "--actions", "1")
        cache = self.state / "kw_US.json"
        snapshot = json.loads(cache.read_text())
        self.assertEqual((snapshot["duplicates"], snapshot["rejected"], snapshot["words"]), (1, 1, ["test topic"]))
        cache.unlink()
        self.request.side_effect = [(429, {}, "x" * (worker.gip_keywords.MAX_RSS_BYTES + 1))]
        self.stopped("run", *CITY)
        self.assertFalse(cache.exists())
        for reply, reason in [((200, {}, "bad xml"), "xml"), ((200, {}, "<!DOCTYPE rss><rss/>"), "xml"),
                              ((503, {}, ""), "HTTP 503"), (TimeoutError("private"), "network"),
                              ((200, {}, "x" * (worker.gip_keywords.MAX_RSS_BYTES + 1)), "oversize")]:
            with self.subTest(reason=reason):
                self.request.side_effect = [reply] + pages("US")
                self.cli("run", *CITY, "--actions", "1")
                self.assertEqual(json.loads(cache.read_text())["error"], reason)
                self.assertEqual(self.health()["phase"], "部分完成")
                cache.unlink()

    def test_empty_keywords_still_collects_evidence_without_actions(self):
        self.request.side_effect = [location("IT"), (200, {}, "<rss/>"), *pages("IT")]
        self.cli("run", "--expect-country", "IT")
        urls = [call.args[0] for call in self.request.call_args_list]
        self.assertEqual(urls[2:], [url for _, url, _ in worker.PROBES])
        record, = self.records()
        self.assertEqual((record["session"], record["verdict"]), ("no_keywords", "OK"))
        self.assertEqual(self.health()["phase"], "部分完成")
        self.assertTrue(self.health()["evidence"])
        self.assertFalse(self.maintenance.exists())

    def test_rss_error_backoff_is_shared_across_families_but_evidence_is_separate(self):
        with patch.object(worker, "confirm_exit", side_effect=self._confirm_family), \
                patch.object(worker, "public_ip", side_effect=[IP, "2001:db8::5"]):
            self.request.side_effect = [(503, {}, "")] + pages("US") + pages("US")
            self.cli("run", *CITY, "--ipv4")
            self.cli("run", *CITY, "--ipv6")
            self.assertEqual(self.request.call_count, 7)
        self.assertEqual([(r["ip_version"], r["session"]) for r in self.records()],
                         [("4", "no_keywords"), ("6", "no_keywords")])

    @staticmethod
    def _confirm_family(args, **_):
        args.exit_id = "fixture-" + args.ip_version
        return IP if args.ip_version == "4" else "2001:db8::5"

    def test_all_redirects_stop_with_counts_without_reusing_old_evidence(self):
        self.request.side_effect = [WORDS, (302, {"location": "https://www.google.com.hk/"}, ""),
                                    (307, {"location": "/maps"}, "")]
        self.stopped("run", *CITY, "--actions", "2")
        self.assertEqual(self.request.call_count, 3)
        self.assertFalse(self.history.exists())
        self.assertIn("0/2，重定向 2 次，未探测地区", self.health()["reason"])

    def test_timeouts_stop_actions_and_probes_and_track_failures(self):
        self.request.side_effect = [WORDS, TimeoutError(), TimeoutError()]
        self.stopped("run", *CITY, "--actions", "2")
        self.assertEqual(self.request.call_count, 3)
        self.assertFalse(self.history.exists())
        self.assertEqual(self.health()["failures"], 1)
        self.request.side_effect = TimeoutError()
        self.stopped("probe", *CITY)
        self.assertEqual(self.records()[0]["verdict"], "UNKNOWN")
        self.assertEqual(self.health()["failures"], 2)
        self.assertFalse(self.health().get("evidence"))
        self.request.side_effect = [TimeoutError(), *pages("CN")[1:]]
        self.cli("probe", *CITY)
        self.assertEqual(self.health()["verdict"], "PARTIAL")
        self.assertEqual(self.health()["phase"], "部分完成")
        self.assertEqual(self.health()["failures"], 0)

    def test_exit_change_after_collection_excludes_the_sample(self):
        for cmd, addresses, responses in (("probe", [IP, "192.0.2.73"], pages("US")),
                                          ("run", [IP, IP, "unknown"], [WORDS] + [OK] * 5 + pages("US"))):
            with self.subTest(cmd=cmd):
                self.address.side_effect = addresses
                self.request.reset_mock()
                self.request.side_effect = responses
                self.stopped(cmd, *CITY)
                self.assertEqual(self.request.call_count, len(responses))
                self.assertFalse(self.history.exists())
                self.assertFalse(self.health().get("evidence"))

    def test_map_coordinates_need_independent_opt_in(self):
        coords = ("--lat", "34.0522", "--lon", "-118.2437", "--gl", "US")
        for options, shared in (((), False), (("--browser", "--allow-location"), False),
                                (("--share-coordinates",), True)):
            with self.subTest(options=options):
                self.request.reset_mock()
                self.request.side_effect = [OK, *pages("US")]
                with patch.object(worker, "load_keywords", return_value=(["test"], "cache")):
                    self.cli("run", *coords, "--actions", "1", *options)
                url = self.request.call_args_list[0].args[0]
                self.assertIn("/maps/search/", url)
                for coordinate in (coords[1], coords[3]):
                    self.assertEqual(coordinate in url, shared)
                    for name in ("reanchor.log", "active-identity.json", "probe_history.jsonl"):
                        self.assertNotIn(coordinate, (self.state / name).read_text(encoding="utf-8"))
        self.browser.assert_called_once()

    def test_maintenance_is_committed_only_after_a_successful_round(self):
        self.request.side_effect = pages("US")
        self.cli("probe", *CITY)
        row, = self.records()
        now = datetime.now(timezone.utc)
        with self.history.open("w", encoding="utf-8") as stream:
            for hours in range(78, 0, -6):
                row["ts"] = (now - timedelta(hours=hours)).isoformat()
                print(json.dumps(row), file=stream)
        self.request.side_effect = [WORDS] + [TimeoutError() for _ in range(5)]
        self.stopped("run", *CITY)
        self.assertFalse(self.maintenance.exists())
        self.request.side_effect = [OK] * 5 + pages("US")
        self.cli("run", *CITY)
        state, = json.loads(self.maintenance.read_text(encoding="utf-8")).values()
        self.assertEqual(state["last_full"], state["last_light"])
        self.request.reset_mock()
        self.cli("run", *CITY)
        self.request.assert_not_called()
        self.assertEqual(self.health()["phase"], "降频跳过")
