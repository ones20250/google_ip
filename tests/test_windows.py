"""Offline regression cases for rolling and privacy-preserving dual-stack reports."""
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
        self.assertEqual(text.count("跳香港 6/6"), 3)  # includes the compact seven-day trend
        for part in ("三路符合 US 0/1", "仅普通 302 仍继续探测 1 轮", "新增 ceid 2/2",
                     "最终确认 2xx 0/6", "最终确认 2xx 0/2"):
            self.assertEqual(text.count(part), 2)

    def test_music_failures_separate_unknown_and_unsupported(self):
        for i, source in enumerate(("unsupported", "error", "unknown", ["private"])):
            self.write(i, signals={"yt_music": {"source": source}})
        self.assertIn("YouTube Music 页面提示地区不可用 1  未找到国家字段 1  请求异常 1", self.show())

    def test_followed_search_and_independent_homepage_keep_separate_denominators(self):
        old = actions()
        for key in gip_http.SEARCH_FOLLOWUPS:
            del old["outcomes"]["search"][key]
        self.write(2, requests=old)
        summary = dict(attempted=0, succeeded=0, final_succeeded=0, planned=4, kinds={}, outcomes={}, events=[])
        for followup in (dict(http=200, result="ok", cookie="private", url="private"),
                         dict(http=200, result="ok", landing_only=True), dict(http=429, result="blocked")):
            gip_http.count_action(summary, dict(kind="search", http=302, result="redirect", redirect=HK,
                                                followup=followup))
        gip_http.count_action(summary, dict(kind="search", http=200, result="ok"))
        self.write(1, requests=summary)
        full, redacted = self.show(), self.show(redacted=True)
        for text in (full, redacted):
            for label in ("跟随后 2xx 1/2", "其中跨域跟随 2", "独立首页 2xx 1/1",
                          "访问受限 1", "跨域未跟随 1", "未知 2", "跳香港 4/5"):
                self.assertEqual(text.count(label), 3)
            self.assertNotIn("其他未确认跳转", text)
        self.assertIn("搜索 首跳 2xx 1/5", full)
        self.assertIn("最终确认 2xx 2/5", full)
        self.assertIn("三路符合 US 0/2", full)
        self.assertIn("搜索最终 2xx 2/5", redacted)
        self.assertNotIn("US", redacted)
        with redirect_stdout(StringIO()) as out:
            history.quality(self.state)
            history.report(self.state)
        self.assertIn("搜索最终确认 2xx 2/4", out.getvalue())
        self.assertIn("本组搜索成功 1/5", out.getvalue())
        self.assertNotIn("private", out.getvalue().replace("private-exit", ""))

    def test_all_verified_searches_still_show_followup_count(self):
        summary = dict(attempted=0, succeeded=0, final_succeeded=0, planned=1, kinds={}, outcomes={}, events=[])
        gip_http.count_action(summary, dict(kind="search", http=302, result="redirect", redirect=HK,
                                            followup=dict(http=200, result="ok")))
        self.write(1, requests=summary)
        with redirect_stdout(StringIO()) as output:
            history.quality(self.state)
        self.assertIn("跟随后 2xx 1/1", output.getvalue())
        self.assertIn("搜索最终确认 2xx 1/1", output.getvalue())
        self.assertIn("Google 独立判断 符合 US 0  不符 0  未知 1", self.show())

    def test_only_opted_in_samples_in_compat_ratio(self):
        self.write(4, requests=actions())
        batch = dict(actions(), compat=True)
        gip_http.count_action(batch, dict(kind="search", http=302, result="redirect", redirect=HK,
                                         followup=dict(http=200, result="ok")))
        batch["planned"] += 1
        self.write(1, requests=batch)
        for redacted in (True, False):
            self.assertIn("仅兼容模式搜索最终 2xx 1/2", self.show(redacted=redacted))
        self.assertIn("搜索最终 2xx 1/3", self.show(redacted=True))

    def test_hk_wrapper_counts_terminal_search_per_action_even_after_a_first_follow(self):
        old = actions()
        for key in ("wrapper_seen", "wrapper_followed", "wrapper_ok"):
            old["outcomes"]["search"].pop(key, None)
        self.write(3, requests=old)
        wrapper = dict(http=302, result="redirect", redirect=HK, hk_wrapper=True)
        same = dict(http=302, result="redirect", redirect={"host": "www.google.com", "reason": "same_path"})
        rejected = dict(wrapper, stop_reason="wrapper_host")
        homepage = dict(http=200, result="ok", landing_only=True)
        events = (
            dict(same, followup=dict(wrapper, followup=dict(http=200, result="ok"))),
            dict(same, followup=rejected),
            rejected,
            dict(wrapper, followup=dict(http=429, result="blocked")),
            dict(wrapper, followup=dict(same, followup=homepage)),
            dict(http=200, result="ok"),
        )
        summary = dict(attempted=0, succeeded=0, final_succeeded=0, planned=len(events),
                       kinds={}, outcomes={}, events=[], compat=True)
        for event in events:
            gip_http.count_action(summary, dict(event, kind="search"))
        self.write(1, requests=summary)
        with redirect_stdout(StringIO()) as out:
            history.quality(self.state)
        line = ("香港站 /url 中转（按搜索动作）  命中 5 次  实际跟随 3 次"
                "  最终 2xx 占命中 1/5（20.0%）  占实际跟随 1/3（33.3%）")
        self.assertIn(line, out.getvalue())
        for redacted in (True, False):
            text = self.show(redacted=redacted)
            self.assertEqual(text.count(line), 3)
            self.assertIn("中转目标站点不符 2", text)
            self.assertIn("仅兼容模式搜索最终 2xx 2/6", text)
            self.assertIn("独立首页 2xx 1/1", text)
            self.assertNotIn("www.google", text)
        self.assertIn("搜索最终 2xx 2/7", self.show(redacted=True))

    def test_hk_wrapper_rejected_without_a_follow_does_not_claim_a_success_rate(self):
        self.write(1, requests=actions())
        batch = dict(actions(), compat=True)
        batch["outcomes"]["search"].update(wrapper_seen=1, wrapper_followed=0, wrapper_ok=0,
                                            stop_reasons={"wrapper_host": 1})
        self.write(30, "6", requests=batch)
        for redacted in (True, False):
            before, after = self.show(redacted=redacted).split("IPv6 最近 72 小时")
            self.assertNotIn("香港站 /url", before)
            self.assertEqual(after.count("命中 1 次  实际跟随 0 次  最终 2xx 占命中 0/1（0.0%）"
                                         "  占实际跟随 —"), 2)

    def test_hk_wrapper_invalid_or_incomplete_counters_do_not_change_existing_metrics(self):
        bad = ((True, 0, 0), ("private", 0, 0), (1, 0, 1), (1, 2, 0), (1, -1, 0), (1, 0))
        for age, values in enumerate(bad):
            summary = dict(actions(), compat=True)
            result = summary["outcomes"]["search"]
            for index, key in enumerate(("wrapper_seen", "wrapper_followed", "wrapper_ok")):
                result.pop(key, None)
                if index < len(values):
                    result[key] = values[index]
            self.write(age, requests=summary)
        direct = dict(attempted=0, succeeded=0, final_succeeded=0, planned=1, kinds={}, outcomes={}, events=[])
        gip_http.count_action(direct, dict(kind="search", http=200, result="ok"))
        direct["outcomes"]["search"].update(wrapper_seen=1, wrapper_followed=0, wrapper_ok=0)
        self.write(2, "6", requests=direct)
        for redacted in (True, False):
            text = self.show(redacted=redacted)
            self.assertNotIn("香港站 /url", text)
            self.assertIn("仅兼容模式搜索最终 2xx 0/6", text)
            self.assertIn("末跳跨域未跟随 6", text)

    def test_stop_reasons_separate_old_data_modes_families_and_time_windows(self):
        old = actions()
        old["outcomes"]["search"].pop("stop_reasons", None)
        self.write(3, requests=old)
        legacy = actions()
        del legacy["outcomes"]
        self.write(30, requests=legacy)
        for age, family, reason in ((4, "4", "query_changed"), (25, "4", "navigation"),
                                     (80, "4", "standard"), (2, "6", "loop")):
            batch = dict(actions(), compat=reason != "standard")
            batch["outcomes"]["search"]["stop_reasons"] = {reason: 1}
            self.write(age, family, requests=batch)
        for redacted in (True, False):
            output = self.show(redacted=redacted)
            v4, v6 = output.split("IPv6 最近 24 小时")
            self.assertIn("末跳未跟随原因（共 2 次，其中兼容模式 1 次）", v4)
            self.assertIn("旧版未记录或明细无效 1", v4)
            self.assertEqual(v4.count("旧版未记录或明细无效 2"), 2)
            self.assertEqual(v4.count("搜索词不一致 1"), 3)
            self.assertEqual(v4.count("跳转或账号参数 1"), 2)
            self.assertEqual(v4.count("标准模式 1"), 1)
            self.assertNotIn("跳转循环", v4)
            self.assertEqual(v6.count("跳转循环 1"), 3)
            self.assertNotIn("搜索词不一致", v6)
            self.assertNotIn("已跟随后再次跳转", output)

    def test_followed_then_redirected_counts_as_one_stop_and_one_adjustment(self):
        summary = dict(attempted=0, succeeded=0, final_succeeded=0, planned=4,
                       kinds={}, outcomes={}, events=[], compat=True)
        chain = dict(http=302, result="redirect", redirect=HK, adjustment="flags",
                     followup=dict(http=302, result="redirect", redirect=HK, stop_reason="limit"))
        for adjustment, followup in (("extra", chain), (None, dict(http=200, result="ok", landing_only=True)),
                                     ("locale", dict(http=200, result="ok")), (None, dict(http=429, result="blocked"))):
            gip_http.count_action(summary, dict(kind="search", http=302, result="redirect",
                                                redirect=HK, adjustment=adjustment, followup=followup))
        self.write(1, requests=summary)
        with redirect_stdout(StringIO()) as out:
            history.quality(self.state)
        for text in (self.show(), self.show(redacted=True), out.getvalue()):
            self.assertIn("跟随后 2xx 1/3", text)
            self.assertIn("独立首页 2xx 1/1", text)
            self.assertIn("共 1 次，其中兼容模式 1 次，已跟随后再次跳转 1 次", text)
            self.assertIn("达到跟随上限 1", text)
            self.assertIn("调整后已跟随（每个搜索动作仅计首次调整）", text)
            self.assertIn("清除附加参数 1", text)
            self.assertIn("语言或国家大小写归一 1", text)
            self.assertNotIn("跳转标记归一 1", text)  # quality also prints detail for individual hops.
            self.assertNotIn("旧版未记录", text)

    def test_invalid_stop_and_adjustment_fields_never_leak_or_change_totals(self):
        bad = ({"private-parameter": 1}, {"loop": True}, {"loop": 1000}, {"loop": ["private"]})
        for age, data in enumerate(bad):
            summary = dict(actions(), compat=True)
            summary["outcomes"]["search"].update(stop_reasons=data, followed_then_stopped=1,
                                                  adjustments={"extra": 1, "private": 1})
            self.write(age, requests=summary)
        for redacted in (True, False):
            text = self.show(redacted=redacted)
            self.assertIn("仅兼容模式搜索最终 2xx 0/4", text)
            self.assertIn("旧版未记录或明细无效 4", text)
            self.assertNotIn("跳转循环", text)
            self.assertNotIn("已跟随后再次跳转", text)
            self.assertNotIn("调整后已跟随", text)

    def test_corrupt_adjustments_do_not_turn_a_followup_into_a_stop(self):
        for age, adjustment in enumerate(({"extra": 2}, {"flags": True}, {"private": 1})):
            summary = dict(attempted=0, succeeded=0, final_succeeded=0, planned=1,
                           kinds={}, outcomes={}, events=[], compat=True)
            gip_http.count_action(summary, dict(kind="search", http=302, result="redirect",
                                                redirect=HK, followup=dict(http=200, result="ok")))
            summary["outcomes"]["search"].update(adjustments=adjustment, stop_reasons={"loop": 1})
            self.write(age, requests=summary)
        for redacted in (True, False):
            text = self.show(redacted=redacted)
            self.assertIn("跟随后 2xx 3/3", text)
            self.assertNotIn("末跳未跟随原因", text)
            self.assertNotIn("调整后已跟随", text)

    def show(self, *, redacted=False):
        with patch("socket.socket", side_effect=AssertionError), redirect_stdout(StringIO()) as capture:
            gip_windows.show(self.state, now=NOW, redacted=redacted)
        text = capture.getvalue()
        self.assertNotIn("private", text)
        return text

    def test_closed_utc_windows_rotation_out_of_order_and_wrong_routes(self):
        self.write(72)
        self.write(72.01)
        self.write(24.01)
        self.write(0, "6", jump="US", yt_music="US", verdict="OK",
                   signals={"google": dict(source="footer_ip", country="US", http=200)})
        history.rotate(self.file, 1)
        with self.file.open("ab") as stream:
            stream.write(b"{damaged\n")
        self.write(2, "6", jump="DE", signals={"google": dict(
            source="userLocationCountryCode", country="DE", http=200)})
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
        self.assertEqual(self.show().count("暂无记录"), 5)
        self.assertIn("IPv4 最近 7 天 1 轮", self.show())

    def test_google_uses_attributable_readings_independent_of_music_premium_and_target(self):
        self.write(0, jump="US", signals={"google": dict(country="US", source="footer_ip", http=200)})
        self.write(1, jump="DE", verdict="CONFLICT", signals={"google": dict(
            country="DE", source="userLocationCountryCode", http=200)})
        for i, info in enumerate(({}, dict(country="US", source="footer_ip", http=302),
                                  dict(country="CA", source="footer_ip", http=200),
                                  dict(country="US", source="device", http=200),
                                  dict(country="US", source="activity", http=200),
                                  dict(country="US", source="footer_ip", http=200, redirect=HK),
                                  dict(country="US", source="browser_footer_ip"))):
            self.write(i+2, jump="US", signals={"google": info})
        self.write(10, ip_country="US")
        self.write(11, jump="US", verdict="BLOCKED",
                   signals={"google": dict(country="US", source="footer_ip", http=200)})
        self.assertIn("Google 独立判断 符合 US 1  不符 1  未知 9  有效 IP 页脚 1", self.show())
        self.assertIn("三路符合 US 0/11", self.show())
        fallback = dict(country="US", source="browser_footer_ip",
                        homepage=dict(country="", source="redirect", http=302, redirect=HK))
        for source, value in (("ip", "US"), ("device", "US"), ("ip", "CA")):
            row = self.row(0, jump="US", signals={"google": fallback},
                           browser=dict(status="ok", footer=dict(source=source, country=value)))
            self.assertEqual(history.google_observation(row) is not None, (source, value) == ("ip", "US"))

    def test_matched_hk_rounds_need_home_and_complete_search_observations(self):
        self.write(0, requests=actions())
        self.write(1, requests=actions(), signals={"google": dict(source="redirect", http=302)})
        self.write(2, requests=actions(), signals={"google": dict(source="unknown", http=200)})
        incomplete = actions()
        incomplete["planned"] += 1
        gip_http.count_action(incomplete, dict(kind="search", http=0, result="error"))
        self.write(3, requests=incomplete)
        self.write(4)
        for redacted in (True, False):
            self.assertIn("同轮搜索与首页均跳香港 1/2", self.show(redacted=redacted))

    def test_mixed_sources_and_request_failures_remain_separate(self):
        summary = actions()
        for result, status in (("error", 0), ("http_error", 503), ("blocked", 429), ("redirect", 302)):
            summary["planned"] += 1
            gip_http.count_action(summary, dict(kind="search", result=result, http=status))
        self.write(1, requests=summary, jump="US", signals={"google": dict(
            country="US", source="userLocationCountryCode", http=200)})
        self.write(2, jump="HK", signals={"google": dict(country="HK", source="footer_ip", http=200)})
        for redacted in (False, True):
            text = self.show(redacted=redacted)
            self.assertIn("有效 IP 页脚 1（其中符合 0）", text)
            self.assertIn("跨域未跟随 1  请求异常 1  HTTP 错误 1  访问受限 1  其他未确认跳转 1", text)
        with redirect_stdout(StringIO()) as out:
            history.quality(self.state)
        self.assertIn("跨域未跟随 1  请求异常 1  HTTP 错误 1  访问受限 1", out.getvalue())

    def test_seven_days_cutoff_and_diagnostic_disclosure(self):
        for age in (168.01, 168, 120, 0):
            self.write(age, expected_country="JP", jump="JP", requests=actions(),
                       signals={"google": dict(source="footer_ip", country="JP", http=200)})
        text = self.show(redacted=True)
        for forbidden in ("2026", "US", "JP", "Google 有效国家首末", "www.google", "private"):
            self.assertNotIn(forbidden, text)
        for label in ("IPv4 最近 7 天 3 轮", "IPv4 最近 72 小时 1 轮", "Google 符合期望 3  不符 0",
                      "跨域未跟随 3", "新闻最终 2xx 6/6"):
            self.assertIn(label, text)

    def test_dual_redirects_from_mixed_legacy_and_new_readings(self):
        for family, rounds, searches, news, redirects in (("4", 32, 48, 37, 22), ("6", 25, 42, 27, 17)):
            for i in range(rounds):
                summary = dict(attempted=0, succeeded=0, final_succeeded=0, kinds={}, outcomes={}, events=[])
                for _ in range(1 + (i < searches - rounds)):
                    gip_http.count_action(summary, dict(kind="search", http=302, result="redirect", redirect=HK))
                if i % 2:
                    for key in ("error", "http_error", "cross_origin", "blocked"):
                        del summary["outcomes"]["search"][key]
                for j in range(1 + (i < news - rounds)):
                    event = (dict(kind="news", http=302, result="redirect", redirect=CEID,
                                  followup=dict(http=200, result="ok")) if i < redirects and j == 0
                             else dict(kind="news", http=200, result="ok"))
                    gip_http.count_action(summary, event)
                summary["planned"] = summary["attempted"]
                self.write(i * 0.7, family, requests=summary, location_source="manual")
        text = self.show()
        for label in ("跨域未跟随 48", "跨域未跟随 42", "同轮搜索与首页均跳香港 32/32",
                      "同轮搜索与首页均跳香港 25/25", "Google 独立判断 符合 US 0  不符 0  未知 25",
                      "Google 有效国家首末 —（0/32 条）", "校验成功 22/22", "校验成功 17/17"):
            self.assertIn(label, text)
        with redirect_stdout(StringIO()) as output:
            history.report(self.state)
        text = output.getvalue()
        self.assertIn("本组新闻成功 15/37（40.5%），HTTP 302 / 有统计的请求 22/37（首跳），最终确认 2xx 37/37", text)
        self.assertIn("本组新闻成功 10/27（37.0%），HTTP 302 / 有统计的请求 17/27（首跳），最终确认 2xx 27/27", text)
