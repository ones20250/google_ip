"""Regression tests for supplemental observations, mixed-version reads and privacy."""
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
    import gip_observations as obs
    import gip_windows
    import reanchor


NOW = datetime(2026, 12, 26, tzinfo=timezone.utc)
CURRENT, BEFORE = "ab" * 20, "cd" * 20
PAGE = dict(kind="results", source="ip", country="US")
TARGET = "https://www.google.com/search?q=private&gl=US"


def actions(*events):
    summary = dict(attempted=0, succeeded=0, final_succeeded=0, planned=len(events),
                   kinds={}, outcomes={}, events=[])
    for event in events:
        gip_http.count_action(summary, event)
    return summary


def success(**options):
    return dict(kind="search", http=200, result="ok", **options)


class ObservationsTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)

    def write(self, age=0, **changes):
        row = dict(route="dual", ip_version="4", ts=(NOW - timedelta(hours=age)).isoformat(),
                   target="US", expected_country="US", region="private", location_source="manual",
                   exit_id="private-exit", session="partial", verdict="PARTIAL",
                   jump="", yt_premium="US", yt_music="", signals={
                       "google": dict(http=302, country="", source="redirect"),
                       "yt_premium": dict(http=200, country="US", source="INNERTUBE_CONTEXT_GL"),
                       "yt_music": dict(http=200, country="", source="unknown", scope="ambiguous")})
        row.update(changes)
        history.append_record(self.state, row)

    def output(self, redacted=True):
        with patch("socket.socket", side_effect=AssertionError), patch("subprocess.run", side_effect=AssertionError), \
                patch.object(obs, "installed_revision", return_value=CURRENT), redirect_stdout(StringIO()) as out:
            gip_windows.show(self.state, now=NOW, redacted=redacted)
        text = out.getvalue()
        self.assertNotIn("private", text)
        if redacted:
            for word in ("US", "HK", "12-26", CURRENT[:12], BEFORE[:12]):
                self.assertNotIn(word, text)
        return text

    def test_same_readings_different_rules(self):
        for readings, expected in [(("", "US", ""), "OK"), (("HK", "US", ""), "OK"),
                                   (("US", "HK", "HK"), "DRIFT"), (("US", "US", "CN"), "CN_LOCKED"),
                                   (("", "", ""), "PROBE_FAIL"), (("", [], ""), None)]:
            row = dict(jump=readings[0], yt_premium=readings[1], yt_music=readings[2],
                       expected_country="US", verdict="PARTIAL")
            self.assertEqual(obs.replay(row), expected)
            self.assertIsNone(obs.replay(dict(row, expected_country=None)))
            self.assertIsNone(obs.replay(dict(row, verdict="BLOCKED")))
        self.assertIn("上游判据回放 OK", obs.comparison(dict(row, yt_premium="US")))

    def test_no_observation_can_change_request_or_region_result(self):
        for family in "46":
            transport = reanchor.Transport(ip_version=family)
            for body, kind in (("", "empty"), ("<p>Enable JavaScript</p>", "interstitial"),
                               ("<main>No results found for test</main>", "no_results")):
                with patch.object(transport, "_request", return_value=(200, {}, body)) as req:
                    event, _ = reanchor._action_response(transport, "search", TARGET, {})
                    self.assertEqual(req.call_count, 1)
                    self.assertEqual(event["page"]["kind"], kind)
                    self.assertEqual(actions(event)["final_succeeded"], 1)
            with patch.object(transport, "_request", return_value=(200, {}, "private")), \
                    patch.object(reanchor.gip_search_page, "classify", side_effect=ValueError("private")):
                event, _ = reanchor._action_response(transport, "search", TARGET, {})
                self.assertEqual(event, success())
            for code, kind, url, result in ((200, "news", TARGET, "ok"), (429, "search", TARGET, "blocked"),
                                            (302, "search", TARGET, "redirect"),
                                            (200, "search", "https://www.google.com.hk/", "ok")):
                with patch.object(transport, "_request", return_value=(code, {}, "private")), \
                        patch.object(reanchor.gip_search_page, "classify") as parser:
                    event, _ = reanchor._action_response(transport, kind, url, {})
                    self.assertEqual(event["result"], result)
                    parser.assert_not_called()

    def test_rotated_history_versions_and_independent_observations(self):
        self.write(25, requests=actions(success()))
        history.rotate(self.state / history.HISTORY, 1)
        self.write(24, revision=BEFORE, requests=actions(success(page=dict(PAGE, country="HK"))))
        self.write(1, revision=CURRENT, requests=actions(dict(
            kind="search", http=302, result="redirect", redirect=dict(host="www.google.com.hk", reason="regional"),
            followup=success(page=PAGE))))
        self.write(0, ip_version="6", revision=CURRENT)
        before = {p.name: p.read_bytes() for p in self.state.iterdir()}
        text = self.output()
        for word in ("末尾连续 3 条样本没有 Google 独立读数", "首末已跨 24 小时", "上游判据回放 OK 3",
                     "增强版严格达标 0/3", "搜索终页 已分类 2/3", "搜索 IP 页脚 符合 1 不符 1",
                     "Premium 符合 3", "提示范围不明 3", "版本未知  共 1 轮", "历史版本 1  共 1 轮",
                     "本机版本  共 1 轮  搜索 2xx 1/1", "搜索 IP 页脚符合 1/1"):
            self.assertIn(word, text)
        local = self.output(False)
        for word in (CURRENT[:12], BEFORE[:12], "搜索 IP 页脚（辅助） 12-25 23:00", "HK 1", "US 1"):
            self.assertIn(word, local)
        with redirect_stdout(StringIO()) as out:
            history.quality(self.state)
        self.assertIn("搜索终页 有结果结构 IP 来源 US", out.getvalue())
        self.assertIn("上游判据回放 OK（同一组读数）  增强版 PARTIAL", out.getvalue())
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.state.iterdir()})

    def test_legacy_no_fabrication_errors_and_corrupt_pages(self):
        self.write(1, revision="private", requests=actions(
            success(page=dict(PAGE, url="private")), success(page=dict(PAGE, country=[])),
            success(page=dict(PAGE, source="private")), success()))
        text = self.output()
        self.assertIn("搜索终页 已分类 0/4", text)
        self.assertIn("版本未知", text)
        self.assertNotIn("搜索 IP 页脚 符合", text)
        summary = actions(success(page=PAGE))
        self.assertEqual(obs.pages(summary, 2, 1), [])
        self.assertEqual(obs.pages(summary, 1, 0), [])
        self.assertEqual(obs.pages(actions(success(landing_only=True, page=PAGE)), 1, 1), [])
        self.assertEqual(obs.pages(actions(dict(kind="search", result="blocked", http=200, page=PAGE)), 1, 1), [])

    def test_no_target_or_stale_exit_never_earns_a_fixed_country_match(self):
        self.write(72, revision=BEFORE, requests=actions(success(page=PAGE)))
        self.write(1, revision=CURRENT, target=None, expected_country=None, exit_id="new",
                   requests=actions(success(page=PAGE)))
        for text in (self.output(), self.output(False)):
            self.assertIn("上游判据回放 —", text)
            self.assertIn("搜索 IP 页脚 有效 1", text)
            self.assertNotIn("首次符合期望", text)
            self.assertNotIn("首末已跨", text)
            self.assertNotIn("历史版本 1", text)

    def test_revision_numbers_shared_across_families_and_bounded(self):
        self.write(15, revision="1" * 40)
        self.write(12, revision=BEFORE)
        self.write(10, revision=BEFORE, ip_version="6")
        for n in range(2, 11):
            self.write(10 - n, revision=f"{n:040x}", ip_version="6")
        self.write(0, revision=CURRENT, ip_version="6")
        text = self.output()
        self.assertEqual(text.count("历史版本 1  共"), 1)
        self.assertEqual(text.count("历史版本 2  共"), 2)
        self.assertIn("其他版本合计  共 3 轮", text)
        self.assertIn("本机版本  共 1 轮", text)

    def test_unknown_revision_is_not_assumed_current(self):
        git = self.state / ".git"
        record = {}
        obs.tag_revision(record, self.state)
        self.assertFalse(record)
        (git / "refs/heads").mkdir(parents=True)
        (git / "HEAD").write_text("ref: refs/heads/main\n")
        (git / "refs/heads/main").write_text(CURRENT + "\n")
        obs.tag_revision(record, self.state)
        self.assertEqual(record, {"revision": CURRENT})
        for head in (BEFORE, "ref: ../private", "private", "f" * 41):
            (git / "HEAD").write_text(head)
            self.assertEqual(obs.installed_revision(self.state), BEFORE if head == BEFORE else None)

    def test_bad_shapes_never_echo_history_or_affect_status(self):
        self.write(revision=[], signals={"yt_music": dict(scope={"private": True}, source=[])},
                   requests=actions(success(page={"kind": [], "country": "private", "source": "private"})))
        for text in (self.output(), self.output(False)):
            self.assertIn("搜索终页 已分类 0/1", text)
            self.assertNotIn("private", text)
