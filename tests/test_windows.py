"""Offline regression cases for the 24- and 72-hour dual-stack report."""
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import gip_history as history
    import gip_http
    import gip_windows


NOW = datetime(2026, 12, 20, 11, 0, tzinfo=timezone.utc)
HK = {"host": "www.google.com.hk", "reason": "regional"}
CEID = {"host": "news.google.com", "reason": "same_path", "ceid_added": True}


def actions():
    result = dict(attempted=0, succeeded=0, final_succeeded=0, planned=3, kinds={}, outcomes={}, events=[])
    gip_http.count_action(result, dict(kind="search", http=302, result="redirect", redirect=HK))
    gip_http.count_action(result, dict(kind="news", http=302, result="redirect", redirect=CEID,
                                       followup=dict(http=200, result="ok")))
    gip_http.count_action(result, dict(kind="news", http=200, result="ok", edition_reused=True))
    return result


class WindowTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.file = self.state / history.HISTORY

    def row(self, hours, family="4", **data):
        row = dict(ts=(NOW - timedelta(hours=hours)).isoformat(), ip_version=family, route="dual",
                   region="private-region", location_source="ip", exit_id="private-exit",
                   expected_country="US", session="partial", verdict="PARTIAL",
                   jump="", yt_premium="US", yt_music="",
                   signals={"google": dict(source="redirect", country="", http=302, redirect=HK)})
        row.update(data)
        return row

    def write(self, *args, **kwargs):
        history.append_record(self.state, self.row(*args, **kwargs))

    def test_redirect_only_is_a_probed_round_without_fabricating_success(self):
        summary = dict(attempted=0, succeeded=0, final_succeeded=0, planned=8, kinds={}, outcomes={}, events=[])
        for i in range(8):
            kind = "news" if i in (2, 5) else "search"
            gip_http.count_action(summary, dict(kind=kind, http=302, result="redirect",
                                                ordinary_302=True, redirect=HK if kind == "search" else CEID))
        self.write(2, family="6", session="redirect_only", requests=summary)
        text = self.show()
        for part in ("三路符合 US 0/1", "仅普通 302 仍继续探测 1 轮", "跳香港 6/6", "新增 ceid 2/2",
                     "最终确认 2xx 0/6", "最终确认 2xx 0/2"):
            self.assertEqual(text.count(part), 2)

    def test_music_failures_separate_unknown_and_unsupported(self):
        for i, source in enumerate(("unsupported", "error", "unknown", ["private"])):
            self.write(i, signals={"yt_music": {"source": source}})
        self.assertIn("YouTube Music 页面提示地区不可用 1  未找到国家字段 1  请求异常 1", self.show())

    def show(self):
        with patch("socket.socket", side_effect=AssertionError), redirect_stdout(StringIO()) as capture:
            gip_windows.show(self.state, now=NOW)
        text = capture.getvalue()
        self.assertNotIn("private", text)
        return text

    def test_closed_utc_windows_rotation_out_of_order_and_wrong_routes(self):
        self.write(72)
        self.write(72.01)
        self.write(24.01)
        self.write(0, "6", jump="US", yt_music="US", verdict="OK", signals={})
        history.rotate(self.file, 1)
        with self.file.open("ab") as stream:
            stream.write(b"{damaged\n")
        self.write(2, "6", jump="DE", signals={})
        self.write(24, ts=(NOW - timedelta(days=1)).astimezone(timezone(timedelta(hours=8))).isoformat())
        self.write(0)
        for changes in (dict(route="fixed"), dict(route="default"), dict(route=None), dict(exit_id=[]),
                        dict(session="probe"), dict(expected_country="private"),
                        dict(ts="2026-12-20T10:00:00"), dict(ts="0001-01-01T00:00:00+01:00")):
            self.write(1, **changes)
        self.write(-0.01, exit_id="future")
        output = self.show()
        for label in ("IPv4 最近 24 小时 2 轮", "IPv4 最近 72 小时 4 轮",
                      "IPv6 最近 24 小时 2 轮", "IPv6 最近 72 小时 2 轮",
                      "三路符合 US 1/2", "Google 有效国家首末 DE → US", "首页跳香港 4/4"):
            self.assertIn(label, output)

    def test_use_latest_exit_location_and_expectation_ignore_stale_context(self):
        self.write(1, "6", requests=actions())
        for changes in (dict(exit_id="other"), dict(location_source="city"), dict(region="another"),
                        dict(expected_country="DE")):
            self.write(3, "6", **changes)
        self.write(36, "4", expected_country=None, jump="GB", yt_premium="GB", yt_music="GB",
                   verdict="ALIGNED", signals={})
        output = self.show()
        self.assertIn("IPv4 最近 24 小时 暂无记录", output)
        self.assertIn("IPv4 最近 72 小时 1 轮", output)
        self.assertIn("未设期望，三路一致 1/1", output)
        self.assertIn("IPv6 最近 72 小时 1 轮", output)
        self.assertIn("记录未满窗口", output)
        self.assertIn("搜索 首跳 2xx 0/1", output)
        self.assertIn("新闻 首跳 2xx 1/2", output)
        self.assertIn("最终确认 2xx 2/2", output)
        self.assertIn("新增 ceid 1/2", output)
        self.assertIn("校验成功 1/1", output)

    def test_unknown_legacy_redirects_and_partial_event_lists_keep_separate_denominators(self):
        self.write(7, requests=actions())
        self.write(2, requests=dict(attempted=1, planned=1, succeeded=0,
                                    kinds={"search": dict(attempted=1, succeeded=0, http_302=1)},
                                    events=[dict(kind="search", http=302, redirect=HK)]))
        self.write(3, signals={"google": dict(source="redirect", http=302)},
                   requests=dict(attempted=2, planned=2, succeeded=0,
                                 kinds={"search": dict(attempted=2, succeeded=0)},
                                 events=[dict(kind="search", http=302, redirect=HK)]))
        self.write(1, signals={"google": dict(source="redirect", http=302, redirect={"reason": "missing"})},
                   requests=dict(attempted=2, planned=2, succeeded=0,
                                 kinds={"search": dict(attempted=1, succeeded=0, http_302=True),
                                        "news": dict(attempted=1, succeeded=0, http_302=1)},
                                 events=[dict(kind="search", http=302),
                                         dict(kind="news", http=302, redirect=CEID)]))
        output = self.show()
        for label in ("搜索 首跳 2xx 0/5", "302 2/2", "跳香港 2/2", "首末相隔 5 小时 0 分",
                      "新闻 首跳 2xx 1/3", "最终确认 2xx 2/3", "新增 ceid 2/3", "首页跳香港 2/2"):
            self.assertIn(label, output)

    def test_failed_actions_count_without_region_sample_and_corrupt_does_not_claim_ok(self):
        rows = [self.row(2, jump="US", yt_music="US", verdict="OK"),
                self.row(1, verdict="BLOCKED"), self.row(3, verdict="CONFLICT"),
                self.row(4, session="failed", verdict="NO_PROBE",
                         requests=dict(attempted=1, planned=1, succeeded=0,
                                       kinds={"search": dict(attempted=1, succeeded=0, http_302=1)}))]
        for row in rows[:-1]:
            history.append_record(self.state, row)
        history.append_failure(self.state, rows[-1])
        output = self.show()
        for label in ("IPv4 最近 24 小时 4 轮", "三路符合 US 0/3", "Google 有效国家首末 —",
                      "受限 1", "冲突 1", "未知 1", "失败未探测 1", "搜索 首跳 2xx 0/1", "跳香港 —"):
            self.assertIn(label, output)

    def test_latest_exit_can_come_from_separate_failure_file(self):
        self.write(5, requests=actions())
        row = self.row(2, exit_id="new", session="failed", verdict="NO_PROBE")
        history.append_failure(self.state, row)
        history.rotate(self.state / history.FAILURES, 1)
        with redirect_stdout(StringIO()) as output, patch.object(gip_windows, "datetime") as clock:
            clock.now.return_value = NOW
            history.report(self.state)
        text = output.getvalue()
        self.assertIn("IPv4 最近 24 小时 1 轮", text)
        self.assertIn("失败未探测 1", text)
        self.assertIn("搜索 无请求记录", text)
        self.assertNotIn("0/0", text)
        self.assertNotIn("首跳 2xx 0/1", text)
        self.assertEqual(len(list(history.records(self.state))), 1)

    def test_missing_location_and_network_errors_do_not_imply_non_hk(self):
        summary = actions()
        summary["planned"] = 6
        for event in (dict(http=302, result="redirect", redirect={"reason": "missing"}),
                      dict(http=302, result="redirect", redirect={"reason": "invalid"}),
                      dict(http=0, result="error")):
            gip_http.count_action(summary, dict(event, kind="search"))
        self.write(1, requests=summary)
        output = self.show()
        self.assertIn("搜索 首跳 2xx 0/4", output)
        self.assertIn("302 3/4", output)
        self.assertIn("跳香港 1/1", output)
        self.assertNotIn("跳香港 1/4", output)

    def test_windows_do_not_change_other_reports_or_claim_legacy_targets(self):
        self.write(1, route="fixed")
        row = self.row(1, target="US")
        del row["expected_country"]
        history.append_record(self.state, row)
        self.assertEqual(self.show(), "")
        self.write(96)
        self.assertEqual(self.show().count("暂无记录"), 4)
