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
        self.write()
        self.write(exit_id="other")
        self.write(ip_version="6")
        self.assertEqual(reanchor._ok_streak(self.region, self.args), (2, first))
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
        self.assertEqual(reanchor._ok_streak(self.region, self.args), (1, last))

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
