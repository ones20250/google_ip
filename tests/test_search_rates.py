"""Search page evidence stays independent of HTTP, region and maintenance outcomes."""
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import gip_history as history
    import gip_http
    import gip_observations as obs
    import gip_windows


NOW = datetime(2026, 12, 26, tzinfo=timezone.utc)
BUILD = "a" * 40


def search(kind=None, **fields):
    event = dict(kind="search", result="ok", http=200)
    if kind:
        event["page"] = dict(kind=kind, source="unknown", country="")
    event.update(fields)
    return event


def followed(event):
    return search(http=302, result="redirect", followup=event,
                  redirect=dict(host="www.google.com.hk", reason="regional"))


def summary(*events):
    data = dict(compat=True, planned=len(events), attempted=0, succeeded=0,
                final_succeeded=0, kinds={}, events=[], outcomes={})
    for event in events:
        gip_http.count_action(data, event)
    return data


def row(hours, family, data, **fields):
    sample = dict(route="dual", ip_version=family, region="private", exit_id="private",
                  location_source="manual", expected_country="US", verdict="PARTIAL",
                  session="partial", revision=BUILD, requests=data)
    sample.update(fields)
    return sample, NOW - timedelta(hours=hours)


class SearchRateTest(unittest.TestCase):
    def report(self, *rows, redacted=True):
        with patch.object(history, "dual_records", return_value=rows), \
                patch.object(obs, "installed_revision", return_value=BUILD), \
                patch("socket.socket", side_effect=AssertionError), redirect_stdout(StringIO()) as out:
            gip_windows.show(None, now=NOW, redacted=redacted)
        text = out.getvalue()
        self.assertNotIn("private", text)
        if redacted:
            self.assertNotIn(BUILD[:12], text)
            self.assertNotIn("US", text)
        return text

    def test_200_enablejs_is_not_a_search_result_even_after_a_follow(self):
        data = summary(followed(search("enablejs")), followed(search("enablejs")))
        text = self.report(row(1, "4", data), row(1, "6", data))
        self.assertEqual(text.count(" 搜索最终 2xx 2/2（100.0%）"), 6)
        self.assertEqual(text.count("搜索结果结构获取率 0/2（0.0%）  明确 enablejs 2"), 8)
        self.assertEqual(text.count("严格达标 0/1"), 8)
        with redirect_stdout(StringIO()) as out:
            history._show_requests(dict(requests=data, session="done"))
        self.assertIn("搜索最终确认 2xx 2/2（100.0%）", out.getvalue())
        self.assertIn("搜索结果结构获取率 0/2（0.0%）  明确 enablejs 2", out.getvalue())

    def test_all_search_actions_include_non_2xx_and_exclude_news_and_homepage_success(self):
        data = summary(followed(search("results")), search("enablejs"), search("no_results"),
                       search("empty"), search("refresh"), search("denied"),
                       search(http=403, result="blocked"), search(http=0, result="error"),
                       followed(search("results", landing_only=True)), dict(kind="news", result="ok", http=200))
        text = self.report(row(1, "4", data), redacted=False)
        self.assertIn("搜索 2xx 6/9", text)
        self.assertIn("有结果结构/已分类 1/6", text)
        self.assertEqual(text.count("搜索结果结构获取率 1/9（11.1%）  明确 enablejs 1"), 4)
        self.assertIn("独立首页 2xx 1/1", text)

    def test_unknown_and_missing_page_data_do_not_count_as_failed_searches(self):
        broken = search("results")
        broken["page"]["url"] = "private"
        data = summary(broken, search("results"), search("unknown"), search(), search("interstitial"))
        text = self.report(row(0, "6", data))
        self.assertIn("搜索终页 已分类 3/5", text)
        self.assertIn("搜索结果结构获取率 —  可判动作 2/5  其中有结果 1/2（50.0%）  未判明 3", text)
        self.assertNotIn("搜索结果结构获取率 1/5", text)
        for damaged in ("events", "outcomes"):
            data = summary(search("results"), search(http=302, result="redirect"))
            data.pop(damaged)
            if damaged == "outcomes":
                data.pop("events")
            text = self.report(row(0, "6", data))
            self.assertIn("搜索结果结构获取率 —", text)
            self.assertIn("明确 enablejs —", text)
        text = self.report(row(0, "4", summary(search("interstitial"))))
        self.assertIn("搜索结果结构获取率 0/1（0.0%）  明确 enablejs —", text)

    def test_windows_revisions_and_routes_remain_independent(self):
        rows = (row(167, "4", summary(search()), revision=None),
                row(72, "4", summary(search("results")), revision="b" * 40),
                row(24, "4", summary(search("enablejs"))),
                row(0, "6", summary(search("results"))))
        text = self.report(*rows)
        v4, v6 = text.split("IPv6 最近 24 小时")
        self.assertIn("搜索结果结构获取率 0/1（0.0%）", v4.split("IPv4 最近 72 小时")[0])
        self.assertIn("搜索结果结构获取率 1/2（50.0%）", v4.split("IPv4 最近 7 天")[0])
        self.assertIn("搜索结果结构获取率 —  可判动作 2/3", v4)
        current = next(line for line in v4.splitlines() if "本机版本" in line)
        self.assertIn("搜索结果结构获取率 0/1（0.0%）  明确 enablejs 1", current)
        self.assertEqual(v6.count("搜索结果结构获取率 1/1（100.0%）  明确 enablejs 0"), 4)
