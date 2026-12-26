"""Offline comparison and bounded-history regression tests."""
import json
import sys
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone, timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import gip_history as history
    import reanchor


class HistoryTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / history.HISTORY
        self.region = dict(code="AUTO-US", gl="US", expected_country="US", location_source="ip")
        self.args = SimpleNamespace(exit_id="sample", ip_version="4")
        self.stamp = datetime.now(timezone.utc) - timedelta(hours=8)
        state = patch.object(reanchor, "STATE_DIR", self.root)
        state.start()
        self.addCleanup(state.stop)

    def write(self, source="footer_ip", legacy=False, **values):
        self.stamp += timedelta(hours=1)
        row = dict(ts=self.stamp.isoformat(), target="US", exit_id="sample", ip_version="4",
                   jump="US", yt_premium="US", yt_music="US", verdict="OK", location_source="ip",
                   region="AUTO-US", signals={"google": {"source": source}})
        if not legacy:
            row["expected_country"] = "US"
        row.update(values)
        with self.path.open("a", encoding="utf-8") as stream:
            print(json.dumps(row), file=stream)
        return self.stamp

    def test_rotation_preserves_streak_and_safe_summary(self):
        first = self.write()
        history.rotate(self.path, 1)
        end = self.write()
        self.write(exit_id="other")
        self.write(ip_version="6")
        self.assertEqual(reanchor._ok_streak(self.region, self.args), (2, first, end))
        groups, invalid = history.summary(self.root)
        self.assertEqual((len(groups), invalid), (3, 0))
        output = StringIO()
        with redirect_stdout(output):
            history.report(self.root)
        self.assertIn("60 分钟", output.getvalue())
        self.assertIn("固定期望 US", output.getvalue())
        history.rotate(self.path, 1)
        self.assertEqual(len(list(history.records(self.root))), 3)

    def test_legacy_auto_and_switching_source_cannot_extend_streak(self):
        self.write(legacy=True)
        self.write()
        self.assertEqual(reanchor._ok_streak(self.region, self.args)[0], 1)
        self.write("userLocationCountryCode")
        self.write()
        self.assertEqual(reanchor._ok_streak(self.region, self.args)[0], 1)
        with self.path.open("a") as stream:
            stream.write("{broken\n")
        last = self.write()
        groups, bad = history.summary(self.root)
        self.assertEqual((len(groups), bad), (3, 1))
        latest = max(groups.values(), key=lambda item: item["end"])
        self.assertEqual(latest["start"], last)
        self.assertEqual(reanchor._ok_streak(self.region, self.args), (1, last, last))

    def test_report_separates_regions_without_printing_legacy_coordinates(self):
        for city in ("US-Los_Angeles", "US-New_York", "US-Los_Angeles"):
            self.write(region=city, location_source="city")
        self.write(region="CUSTOM-34.0522,-118.2437", location_source="manual", legacy=True)
        self.write(region="CUSTOM-40.7128,-74.0060", location_source="manual", legacy=True)
        self.write(region=None, location_source="manual", legacy=True)
        groups, bad = history.summary(self.root)
        self.assertEqual((len(groups), bad), (5, 0))
        city = dict(code="US-Los_Angeles", gl="US")
        group, = [g for g in groups.values() if g["last"]["region"] == city["code"]]
        self.assertEqual((group["count"], group["start"], group["end"]),
                         reanchor._ok_streak(city, self.args))
        out = StringIO()
        with redirect_stdout(out):
            history.report(self.root)
        self.assertIn("120 分钟", out.getvalue())
        self.assertIn("地区编号 未记录", out.getvalue())
        self.assertNotIn("34.0522", out.getvalue())
        self.assertNotIn("40.7128", out.getvalue())

    def test_measured_72_hours_not_wall_clock_since_first_observation(self):
        now = datetime.now(timezone.utc)
        self.args.route, self.args.dry_run, self.args.actions = "default", False, 0
        ages = (73, 62, 51, 40, 29, 20, 11)
        with patch.object(sys.stdout, "isatty", return_value=False):
            def decide():
                return reanchor.decide_maintain(self.region, self.args, lambda *_: None)

            for hours in ages:
                self.write(route="default", ts=(now - timedelta(hours=hours)).isoformat())
            self.assertIsNone(decide())
            self.write(route="default", ts=(now - timedelta(hours=1, seconds=1)).isoformat())
            self.assertIsNone(decide())
            self.write(route="default", ts=(now - timedelta(hours=1)).isoformat())
            self.assertEqual(decide(), "full")
            group, = history.summary(self.root)[0].values()
            self.assertEqual(group["end"] - group["start"], timedelta(hours=72))
            reanchor.record_maintenance(self.region, self.args, "full", complete=True)
            self.assertEqual(decide(), "skip")
            for route in ("dual", "fixed"):
                self.args.route = route
                self.assertIsNone(decide())
                for hours in range(73, 0, -12):
                    self.write(route=route, ts=(now - timedelta(hours=hours)).isoformat())
                self.assertEqual(decide(), "full")
                reanchor.record_maintenance(self.region, self.args, "light", complete=False)
                self.assertEqual(decide(), "full")
            self.args.route = "default"
            self.assertEqual(decide(), "skip")
            self.args.ip_version = "6"
            self.assertIsNone(decide())
        print("Verified 62h, 71:59:59 and 72h observations, independent routes and families.")

    def test_dual_maintenance_uses_observations_after_an_interrupted_turn(self):
        self.args.route, self.args.dry_run, self.args.actions = "dual", False, 0
        self.region.update(code="CUSTOM-test", location_source="manual")
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        history.save_json(self.root / history.HEALTH, {"dual": {
            "4": {"phase": "部分完成", "partials": 119},
            "6": {"phase": "部分完成", "partials": 142},
        }})
        history.health(self.root, "开始", family="4")
        history.health(self.root, "未取得结果", family="4", reason="上次开机期间本轮中断")
        routes = history.read_health(self.root)["dual"]
        self.assertEqual(routes["4"].get("partials", 0), 0)
        self.assertEqual(routes["6"]["partials"], 142)

        # Keep identical health counters while replaying different probe histories.
        with (patch.object(reanchor, "datetime", wraps=datetime) as clock,
              patch.object(sys.stdout, "isatty", return_value=False)):
            clock.now.return_value = start + timedelta(hours=73)
            for partial, missed, expected in (
                (True, range(36, 37), (None, None)),       # Only Premium reports US.
                (False, range(36, 37), ("full", "full")),  # Two hours between IPv4 samples.
                (False, range(36, 48), (None, "full")),    # Thirteen hours, IPv6 unaffected.
            ):
                with self.subTest(partial=partial, missed=missed):
                    self.path.unlink(missing_ok=True)
                    fields = dict(source="redirect", jump="", yt_music="", verdict="PARTIAL") if partial else {}
                    for hour in range(73):
                        for family, minute in (("4", 0), ("6", 20)):
                            if family == "4" and hour in missed:
                                continue
                            stamp = start + timedelta(hours=hour, minutes=minute)
                            self.write(route="dual", region=self.region["code"], location_source="manual",
                                       ip_version=family, ts=stamp.isoformat(), **fields)
                    for family, mode in zip("46", expected):
                        self.args.ip_version = family
                        self.assertEqual(reanchor.decide_maintain(self.region, self.args, lambda *_: None), mode)
                        if partial:
                            self.assertEqual(reanchor._ok_streak(self.region, self.args), (0, None, None))

    def test_history_must_be_complete_current_and_from_the_selected_route(self):
        self.args.route, self.args.dry_run, self.args.actions = "dual", False, 0
        now = datetime.now(timezone.utc)
        with patch.object(sys.stdout, "isatty", return_value=False):
            for label, change in (
                    ("no route in legacy data", {"route": None}),
                    ("gap", {"ts": (now - timedelta(hours=4)).isoformat()}),
                    ("country conflict", {"yt_music": "CA"}),
                    ("missing sample", {"jump": ""}),
                    ("changed source", {"source": "browser_footer_ip"}),
                    ("interrupted", {"verdict": "BLOCKED"})):
                with self.subTest(label=label):
                    self.path.unlink(missing_ok=True)
                    for age in range(73, 0, -12):
                        fields = {"route": "dual", "ts": (now - timedelta(hours=age)).isoformat()}
                        if age == 37:
                            fields.update(change)
                            if fields.get("route") is None:
                                del fields["route"]
                        self.write(**fields)
                    self.assertIsNone(reanchor.decide_maintain(self.region, self.args, lambda *_: None))
            for last_age in (13, -1):
                self.path.unlink(missing_ok=True)
                for age in range(last_age + 72, last_age - 1, -12):
                    self.write(route="dual", ts=(now - timedelta(hours=age)).isoformat())
                self.assertIsNone(reanchor.decide_maintain(self.region, self.args, lambda *_: None))

    def test_contradictory_signals_cannot_confirm_target_or_extend_streak(self):
        row = dict(jump="US", yt_premium="US", yt_music="US", verdict="OK", expected_country="US")
        self.assertTrue(history.consistent(row, "US"))  # older rows did not record signals
        self.assertEqual(history._target_result(row), "US 达标")
        for channel, signal in (
            ("google", {"source": "redirect"}),
            ("google", {"http": 302}),
            ("yt_music", {"source": "unsupported"}),
            ("yt_premium", {"source": "conflict"}),
            ("yt_premium", {"source": "INNERTUBE_CONTEXT_GL", "country": "CA"}),
            ("google", {"source": "footer_ip", "country": ""}),
            ("google", {"source": ["footer_ip"]}),
        ):
            with self.subTest(channel=channel, signal=signal):
                record = dict(row, signals={channel: signal})
                self.assertFalse(history.consistent(record, "US"))
                self.assertIn("无法确定", history._target_result(record))
                record.update(expected_country=None, verdict="ALIGNED")
                self.assertFalse(history.consistent(record, None))
        self.write()
        self.write(signals={"google": {"source": "footer_ip"}, "yt_music": {"source": "unsupported"}})
        end = self.write()
        self.assertEqual(reanchor._ok_streak(self.region, self.args), (1, end, end))
        footer = {"source": "browser_footer_ip", "country": "US", "homepage": {"source": "redirect"}}
        self.assertTrue(history.consistent(dict(row, signals={"google": footer}), "US"))

    def test_negative_target_requires_supporting_readings(self):
        row = dict(jump="CN", yt_premium="CN", yt_music="", verdict="CN_LOCKED", expected_country="US",
                   signals={"yt_music": {"source": "unsupported", "country": ""}})
        self.assertEqual(history._target_result(row), "US 未达标")
        self.assertIn("无法确定", history._target_result(dict(row, jump="")))
        self.assertIn("无法确定", history._target_result(dict(row, verdict="DRIFT")))

    def test_unset_target_cannot_combine_changing_countries(self):
        self.region["expected_country"] = None
        for gl in ("US", "CN", "US"):
            self.write(verdict="ALIGNED", expected_country=None, target=None,
                       jump=gl, yt_premium=gl, yt_music=gl)
        self.assertEqual(reanchor._ok_streak(self.region, self.args)[0], 1)
        groups, bad = history.summary(self.root)
        latest, = groups.values()
        self.assertEqual(latest["start"], latest["end"])
        self.assertEqual(bad, 0)

    def test_status_keeps_last_evidence_during_failed_attempt(self):
        history.health(self.root, "开始")
        history.health(self.root, "完成", verdict="OK", evidence=True)
        history.health(self.root, "开始")
        history.health(self.root, "失败", reason="出口变化")
        output = StringIO()
        with redirect_stdout(output):
            history.show_health(self.root)
        self.assertIn("出口变化", output.getvalue())
        self.assertIn("连续失败 1", output.getvalue())
        self.assertNotIn("最近取得地区读数 -", output.getvalue())

    def test_quality_keeps_routes_and_manual_samples_separate_and_never_assumes_target(self):
        self.write(verdict="OK", session="done")
        self.write(verdict="CN_LOCKED", jump="CN", yt_music="CN", yt_premium="CN", session="probe")
        self.write(ip_version="6", session="no_keywords", verdict="ALIGNED",
                   jump="CN", yt_music="CN", yt_premium="CN", expected_country=None, target=None)
        self.write(ip_version="any", session="probe", legacy=True, requests={"planned": "private"})
        self.write(ts="0001-01-01T00:00:00+01:00")
        out = StringIO()
        with redirect_stdout(out), patch("socket.socket", side_effect=AssertionError):
            history.quality(self.root)
        text = out.getvalue()
        for expected in ("IPv4 运行", "IPv4 单次探测", "IPv6 运行", "默认出口 单次探测", "US 达标",
                         "US 未达标", "未设置固定期望", "旧版记录", "统计无效"):
            self.assertIn(expected, text)
        self.assertNotIn("private", text)
        self.assertNotIn("CN 达标", text)
        self.assertIn("完整率未知", text)
        self.assertNotIn("常规请求状态 已完成", text)
