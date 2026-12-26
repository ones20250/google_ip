"""Dual-stack progress must reflect the scheduler's samples, never wall time."""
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
    import gip_diagnostics as diag
    import gip_history as history
    import reanchor


class ProgressTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.now = datetime(2026, 1, 8, tzinfo=timezone.utc)
        self.routes = {f: dict(phase="完成", verdict="OK") for f in "46"}

    def add(self, family, hours, seconds=0, **changes):
        stamp = self.now - timedelta(hours=hours, seconds=seconds)
        row = dict(ts=stamp.isoformat(), region="PRIVATE", exit_id="a" * 16, route="dual",
                   ip_version=family, session="done", target="US", expected_country="US",
                   location_source="manual", jump="US", yt_premium="US", yt_music="US",
                   verdict="OK", signals={"google": {"source": "footer_ip"}})
        row.update(changes)
        history.append_record(self.state, row)
        return row, stamp

    def progress(self):
        output = StringIO()
        with redirect_stdout(output):
            diag.show_progress(self.state, self.routes, self.now)
        return output.getvalue()

    def test_real_span_not_elapsed_clock_and_exact_threshold(self):
        for age in (73, 62, 51, 40, 29, 20, 11):
            self.add("4", age)
        history.rotate(self.state / history.HISTORY, 1)
        for age in range(72, -1, -12):
            self.add("6", age)
        self.add("4", 0, route="explicit", verdict="PARTIAL")
        output = self.progress()
        self.assertIn("IPv4  连续达标 62 小时 00 分  剩余 10 小时 00 分  进度 86%", output)
        self.assertIn("IPv6  连续达标 72 小时 00 分  剩余 0 小时 00 分  进度 100%", output)
        self.assertEqual(output.count("已满足保养条件"), 1)
        region = dict(code="PRIVATE", expected_country="US", gl="US", location_source="manual")
        with patch.object(reanchor, "STATE_DIR", self.state), patch.object(reanchor, "datetime") as clock:
            clock.now.return_value = self.now
            for family, ready in (("4", False), ("6", True)):
                args = SimpleNamespace(route="dual", exit_id="a" * 16, ip_version=family)
                self.assertEqual(history.maintenance_ready(*reanchor._ok_streak(region, args)), ready)

    def test_one_second_short_and_stale(self):
        self.add("4", 72, seconds=-1)
        for age in range(60, -1, -12):
            self.add("4", age)
        for age in range(84, 11, -12):
            self.add("6", age, seconds=1)
        output = self.progress()
        self.assertIn("71 小时 59 分  剩余 0 小时 01 分  进度 99%", output)
        self.assertIn("最新样本已超过 12 小时", output)
        self.assertNotIn("100%", output)

    def test_partial_redacted_and_failures_do_not_count(self):
        self.add("4", 1, session="partial", jump=None, yt_music=None, verdict="PARTIAL",
                 signals={"google": {"source": "redirect", "reason": "SECRET"},
                          "yt_music": {"source": "unsupported"}})
        self.add("6", 1, yt_premium="GB", verdict="PARTIAL")
        self.routes["4"].update(phase="部分完成", verdict="PARTIAL", partials=119)
        output = self.progress()
        self.assertIn("Google 跳转未取得国家、YouTube Music 地区不可用", output)
        self.assertIn("旧版提示，范围未核实", output)
        self.assertIn("上游判据回放 OK（同一组读数）  增强版 PARTIAL", output)
        self.assertIn("YouTube Premium 与期望不符", output)
        self.assertEqual(output.count("剩余 72 小时 00 分  进度 0%"), 2)
        for secret in ("SECRET", "PRIVATE", "a" * 16, "US", "GB", "119", "2026"):
            self.assertNotIn(secret, output)

    def test_selector_change_source_change_gap_and_automatic_mode(self):
        for age in range(72, 0, -12):
            self.add("4", age, exit_id="b" * 16)
        self.add("4", 2)
        self.add("4", 1, signals={"google": {"source": "userLocationCountryCode"}})
        auto = dict(expected_country=None, target=None, location_source="ip", verdict="ALIGNED")
        for age in (26, 12, 1):
            self.add("6", age, **auto)
        output = self.progress()
        self.assertIn("有效样本 1/6 条", output)
        self.assertIn("IPv6  连续达标 11 小时 00 分", output)
        self.assertIn("有效样本 2/6 条", output)
        self.add("4", 0, region="new")
        self.assertIn("IPv4  连续达标 0 小时", self.progress())

    def test_no_attribution_to_new_plan_or_changed_exit(self):
        for f in "46":
            for age in range(72, -1, -12):
                self.add(f, age)
        self.routes = {"4": {"phase": "降频跳过"}, "6": {"phase": "开始"}}
        output = self.progress()
        self.assertEqual(output.count("剩余 —  进度 —"), 2)
        self.assertIn("本轮已降频", output)
        self.routes["4"].update(phase="开始", evidence=self.now.isoformat())
        with patch.object(diag.identity_state, "read", return_value={"exit_id": "b" * 16}):
            self.assertIn("暂无与当前出口和定位匹配的样本", self.progress())
        self.routes["4"].update(phase="完成", attempt=(self.now + timedelta(seconds=1)).isoformat())
        self.assertNotIn("100%", self.progress())

    def test_torn_tail_future_and_concurrent_append(self):
        first = self.add("4", 1)
        second = self.add("4", 0)
        self.add("6", 0, seconds=-1)
        self.assertIn("晚于当前时间", self.progress())
        with (self.state / history.HISTORY).open("ab") as f:
            f.write(b"{")
        self.assertIn("历史记录不完整", self.progress())
        with patch.object(history, "records", side_effect=[[first], [first, second]]):
            self.assertIn("地区记录正在更新", self.progress())

    def test_only_running_dual_diagnose_displays_progress(self):
        base = dict(idle=False, halted=False, stopping=False)
        for kwargs, expected in ((dict(dual=True), True), ({}, False), (dict(dual=True, idle=True), False),
                                 (dict(dual=True, halted=True), False), (dict(dual=True, stopping=True), False)):
            output = StringIO()
            with redirect_stdout(output):
                diag.diagnose(self.state, **{**base, **kwargs})
            self.assertEqual("双栈保养模式进度" in output.getvalue(), expected)
        self.assertEqual(list(self.state.iterdir()), [])
