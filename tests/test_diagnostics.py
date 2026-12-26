"""Privacy and redirect boundaries, including missing evidence from older installations."""
from contextlib import redirect_stdout
from datetime import datetime, timezone, timedelta
from io import StringIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import gip_history as history
    import gip_diagnostics as diag
    import reanchor
    import reanchor_upstream
    import browser_check
    import gip_cookies
    import vps
    import vps_memory


class Diagnosis(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)

    def output(self):
        with redirect_stdout(StringIO()) as out:
            diag.diagnose(self.state, idle=False, halted=False, stopping=False)
        return out.getvalue()

    def test_local_only_allowlist_and_legacy(self):
        self.assertIn("旧版", self.output())
        state = self.state
        secret = "private 192.0.2.1 Cookie query 34.0522 token"
        (state / "reanchor.log").write_text(secret)
        history.begin_job(state, True)
        for family in ("4", "6"):
            history.health(state, "开始", family=family)
            history.exit_check(state, family, "backup", "dns")
            history.health(state, "部分完成", family=family, reason=secret, verdict="PARTIAL")
            diag.record(state, family)
            history.append_record(state, dict(ts=history.now(), route="dual", ip_version=family,
                exit_id=secret, region=secret, session="partial", location_source="manual",
                expected_country="US", jump="", verdict="PARTIAL", browser={"place": secret},
                signals={"google":{"country":"","source":"redirect","http":302,
                                   "redirect":{"reason":"regional","host":"www.google.com.hk"}}}))
        journal = state / diag.TURNS
        self.assertNotIn("private", journal.read_text())
        with journal.open("ab") as f:
            f.write(b'{"phase":"private"}\n{"ts":')
        before = {p.name:p.read_bytes() for p in state.iterdir()}
        with patch("socket.socket", side_effect=AssertionError), patch("subprocess.run", side_effect=AssertionError):
            result = self.output()
        self.assertEqual({p.name:p.read_bytes() for p in state.iterdir()}, before)
        for word in ("IPv4", "IPv6", "备用恢复 1", "后台 运行中", "首页跳香港", "脱敏诊断结束"):
            self.assertIn(word, result)
        for word in (*secret.split(), "US", history.now()[:10], "www.google.com.hk"):
            self.assertNotIn(word, result)

    def test_rolling_counts_and_unreadable_line(self):
        now = datetime.now(timezone.utc)
        for hours in (0, 23, 26, 75, 200, -10):
            row = dict(ts=(now-timedelta(hours=hours)).isoformat(), family="6", phase="线路未通",
                       exit_check="unreachable", exit_error="timeout")
            history._append(self.state / diag.TURNS, row, 1024)
        history._append(self.state / diag.TURNS, dict(row, phase=["SECRET"]), 1024)
        with redirect_stdout(StringIO()) as out:
            diag.turns(self.state, now)
        text = out.getvalue()
        for word in ("IPv6 24 小时 共 2", "IPv6 72 小时 共 3", "IPv6 7 天 共 4", "超时 4"):
            self.assertIn(word, text)
        self.assertNotIn("SECRET", text)

    def test_one_interrupted_ipv4_turn_explains_both_counters_and_counts_once(self):
        history.save_json(self.state / history.HEALTH, {"dual": {
            "4": {"phase": "部分完成", "partials": 119},
            "6": {"phase": "部分完成", "partials": 142},
        }})

        def finish(families):
            for family in families:
                history.health(self.state, "开始", family=family)
                history.health(self.state, "部分完成", verdict="PARTIAL", family=family)
                diag.record(self.state, family)

        finish("6" + "46" * 14)
        history.health(self.state, "开始", family="4")
        pending = history.read_health(self.state)["dual"]["4"]
        self.assertEqual(pending["partials"], 133)
        diag.recover_turn(self.state, "4", pending)
        history.rotate(self.state / diag.TURNS, 1)
        diag.recover_turn(self.state, "4", history.read_health(self.state)["dual"]["4"])
        finish("6" + "46" * 18)
        health = history.read_health(self.state)["dual"]
        self.assertEqual([health[f]["partials"] for f in "46"], [18, 176])
        self.assertEqual(list(history.records(self.state)), [])
        result = self.output()
        self.assertIn("IPv4 24 小时 共 33 轮  完成或部分完成 32", result)
        self.assertIn("IPv6 24 小时 共 34 轮  完成或部分完成 34", result)
        self.assertIn("失败或中断 1（其中开机发现中断 1）", result)
        self.assertIn("开机恢复发现上轮中断，此前连续部分完成 133 轮", result)
        self.assertNotIn("原轮开始", result)
        self.assertNotIn("相邻两条", result)
        self.assertNotIn(history.now()[:10], result)
        with redirect_stdout(StringIO()) as local:
            diag.turns(self.state, datetime.now(timezone.utc))
        self.assertIn("原轮开始", local.getvalue())

    def test_already_stopped_child_is_recorded_only_if_supervisor_missed_it(self):
        for family, recorded in (("6", True), ("4", False)):
            history.health(self.state, "开始", family=family)
            history.health(self.state, "已停止", family=family, reason="private")
            if recorded:
                diag.record(self.state, family)
            item = history.read_health(self.state)["dual"][family]
            for _ in range(2):
                diag.recover_turn(self.state, family, item)
        rows = [r for r, _ in history._records(self.state, diag.TURNS)]
        self.assertEqual([r["family"] for r in rows], ["6", "4"])
        self.assertNotIn("boot_interruption", rows[0])
        self.assertTrue(rows[1]["boot_interruption"])
        self.assertNotIn("private", str(rows))
        self.assertNotIn("private", self.output())
        self.assertNotIn("计数重置", self.output())

    def test_legacy_adjacent_turns_are_a_hint_not_a_failure(self):
        now = datetime.now(timezone.utc)
        for i, (family, phase, extra) in enumerate((
                ("6", "部分完成", {}), ("6", "部分完成", {}),
                ("4", "完成", {}), ("4", "完成", {"first": True}),
                ("4", "资源等待", {}), ("4", "部分完成", {}),
                ("4", "完成", {"reset_from": "SECRET", "first": True}),
        )):
            row = dict(ts=(now - timedelta(hours=8-i)).isoformat(), family=family, phase=phase, **extra)
            history._append(self.state / diag.TURNS, row, 1024)
        before = (self.state / diag.TURNS).read_bytes()
        result = self.output()
        self.assertIn("相邻两条 IPv6", result)
        self.assertNotIn("相邻两条 IPv4", result)
        self.assertNotIn("失败或中断 1", result)
        self.assertNotIn("SECRET", result)
        self.assertNotIn(" UTC", result)
        self.assertNotIn("开机发现中断", result)
        self.assertEqual((self.state / diag.TURNS).read_bytes(), before)

    def test_interrupt_diagnostics_never_block_recovery_or_copy_untrusted_values(self):
        history.health(self.state, "开始", family="6")
        with patch.object(history, "_append", side_effect=OSError):
            diag.recover_turn(self.state, "6", history.read_health(self.state)["dual"]["6"])
        self.assertEqual(history.read_health(self.state)["dual"]["6"]["phase"], "未取得结果")
        self.assertFalse((self.state / diag.TURNS).exists())
        history.health(self.state, "完成", family="6")
        diag.recover_turn(self.state, "6", history.read_health(self.state)["dual"]["6"])
        self.assertFalse((self.state / diag.TURNS).exists())
        diag.record(self.state, "6", previous=14)
        self.assertIn("完成，此前连续部分完成 14 轮", self.output())

    def test_failure_does_not_affect_worker_or_reuse_old_diagnostics(self):
        history.health(self.state, "开始", family="6")
        history.exit_check(self.state, "6", "retry", "timeout")
        history.health(self.state, "完成", family="6")
        history.health(self.state, "资源等待", family="6")
        row = history.read_health(self.state)["dual"]["6"]
        self.assertNotIn("exit_error", row)
        self.assertNotIn("exit_check", row)
        with patch.object(history, "_append", side_effect=OSError):
            diag.record(self.state, "6")
        self.assertEqual(history.read_health(self.state)["dual"]["6"], row)

    def test_cli_rejects_extra_args(self):
        for args in (["diagnose","--browser"],["check-google"],["check-google","--ipv4","--ipv6"],
                     ["check-search"], ["check-search","USA"], ["check-search","US","--browser","--compat"],
                     ["check-search","US","--compat","--compat"], ["check-search","US","--allow-location"],
                     ["check-search","/?"]):
            with self.assertRaises(SystemExit):
                vps.main(args)


class SearchCheck(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        for context in (patch.object(reanchor, "STATE_DIR", self.state),
                        patch.object(reanchor, "HAVE_CFFI", True),
                        patch.object(vps_memory, "available_mib", return_value=300),
                        patch.dict("os.environ", {"GIP_COMPAT_DEFAULT": "1"}, clear=True)):
            context.start()
            self.addCleanup(context.stop)

    def check(self, replies):
        calls = []
        def request(client, url, headers, jar):
            calls.append((client.ip_version, url, headers, jar, client.trust_env))
            return replies[len(calls)-1]
        with patch.object(reanchor.Transport, "_request", request), redirect_stdout(StringIO()) as out:
            rc = reanchor.check_search("us")
        self.assertFalse(any(jar is not None or trust for _, _, _, jar, trust in calls))
        for secret in ("private", "https://", "zh-CN", "gl=HK"):
            self.assertNotIn(secret, out.getvalue())
        return rc, calls, out.getvalue()

    def test_dual_uses_same_search_policy_and_keeps_all_state_untouched(self):
        path = "/search?q=weather&hl=en&gl=US"
        inner = "https://www.google.com.hk/search?q=weather&hl=en_US&gl=HK&ei=private"
        target = "https://www.google.com.hk/url?" + urlencode(dict(q=inner, hl="zh-CN", gl="HK"))
        rc, calls, out = self.check([(302, {"location":target}, ""), (200, {}, "ok")] * 2)
        self.assertEqual(rc, 0)
        self.assertEqual([(v, url) for v, url, *_ in calls], [
            (v, "https://www.google.com" + suffix + path) for v in "46" for suffix in ("", ".hk")])
        self.assertTrue(all(headers["Accept-Language"] == "en-US,en;q=0.9" for _, _, headers, *_ in calls))
        self.assertEqual(out.count("香港站 /url 已跟随"), 2)
        self.assertEqual(out.count("忽略中转地区，搜索沿用原设置"), 2)
        self.assertEqual(list(self.state.iterdir()), [])

    def test_no_claim_for_direct_ok_homepage_or_challenge(self):
        home = (302, {"location":"https://www.google.com.hk/"}, "")
        ok = (200, {}, "ok")
        rc, calls, out = self.check([home, ok, ok])
        self.assertEqual((rc, len(calls)), (4, 3))
        self.assertIn("不计搜索成功", out)
        self.assertIn("未遇到香港站 /url", out)
        self.assertNotIn("/url 已跟随", out)
        for reply in ((302, {"location":"https://consent.google.com/"}, ""), (429, {}, "private")):
            rc, calls, out = self.check([reply])
            self.assertEqual((rc, len(calls)), (3, 1))
            self.assertNotIn("/url 已跟随", out)

    def test_low_or_unknown_memory_skips_the_remaining_requests(self):
        for room in (1, vps_memory.RESERVE_MIB - 1, None):
            with patch.object(vps_memory, "available_mib", return_value=room):
                rc, calls, out = self.check([])
                self.assertEqual((rc, calls), (4, []))
                self.assertIn("内存", out)
            with patch.object(vps_memory, "available_mib", side_effect=[vps_memory.RESERVE_MIB, room]):
                rc, calls, out = self.check([(200, {}, "ok")])
                self.assertEqual((rc, [call[0] for call in calls]), (4, ["4"]))
                self.assertIn("内存", out)
        self.assertEqual(list(self.state.iterdir()), [])

    def test_manual_worker_sets_its_limit_before_the_first_connection(self):
        with (patch.object(sys, "argv", ["worker", "check-search", "US"]),
              patch.object(vps_memory, "limit_worker") as limit,
              patch.object(reanchor, "check_search", return_value=0) as command,
              redirect_stdout(StringIO())):
            with self.assertRaises(SystemExit) as result:
                reanchor.main()
            self.assertEqual(result.exception.code, 0)
            limit.assert_called_once_with()
            command.assert_called_once_with("US")
            command.reset_mock()
            limit.side_effect = OSError("failed")
            with self.assertRaises(SystemExit) as result:
                reanchor.main()
            self.assertEqual(result.exception.code, 4)
            command.assert_not_called()

    def test_opt_out_proxy_and_unverified_settings_make_no_requests(self):
        with patch.dict("os.environ", {"HTTPS_PROXY": "private"}):
            self.assertEqual(self.check([])[:2], (4, []))
        setting = self.state / "compat.json"
        for contents in ('{"version":1,"enabled":false}', "broken"):
            setting.write_text(contents)
            setting.chmod(0o600)
            self.assertEqual(self.check([])[:2], (4, []))
            self.assertEqual(setting.read_text(), contents)

    def test_compat_uses_an_isolated_profile_per_verified_family(self):
        seen = []

        def get(client, url, headers, jar):
            self.assertIsNone(jar)
            self.assertFalse(client.trust_env)
            self.assertIsInstance(client.session, reanchor.gip_compat.Profile)
            self.assertEqual(headers["User-Agent"], client.session.ua)
            seen.append(client.ip_version)
            return replies.pop(0)

        def run(ips):
            seen.clear()
            with (patch.object(reanchor, "public_ip", side_effect=ips),
                  patch.object(reanchor.Transport, "_request", get),
                  patch.object(gip_cookies, "load", side_effect=AssertionError),
                  patch.object(gip_cookies, "save", side_effect=AssertionError),
                  redirect_stdout(StringIO()) as output):
                rc = reanchor.check_search("US", compat=True)
            self.assertNotIn("private", output.getvalue())
            self.assertEqual(list(self.state.iterdir()), [])
            return rc, output.getvalue()

        ips = ["8.8.8.8", "2001:4860:4860::8888"]
        js = (200, {}, '<noscript><meta http-equiv="refresh" content="0;url=/httpservice/retry/enablejs?private"></noscript>')
        result = (200, {}, '<main><a href="https://example.org/"><h3>private</h3></a></main>')
        replies = [js, result]
        rc, text = run(ips)
        self.assertEqual((rc, seen), (4, ["4", "6"]))
        self.assertIn("enablejs", text)
        self.assertIn("取得搜索结果结构 1 条", text)
        replies = [result, result]
        self.assertEqual(run(ips)[0], 0)
        replies = [result]
        self.assertEqual(run(["unknown", ips[1]])[0], 4)
        self.assertEqual(seen, ["6"])
        for status, body, label in ((200, '<form id="captcha-form">private</form>', "验证码"),
                                    (200, '<form action="https://consent.google.com/">private</form>', "同意页"),
                                    (429, "private", "访问限制")):
            replies = [(status, {}, body)]
            rc, text = run(ips)
            self.assertEqual((rc, seen), (3, ["4"]))
            self.assertIn("受限停止（" + label + "）", text)

    def test_render_has_its_own_headroom_no_http_retry_or_region_write(self):
        result = dict(status="ok", page=dict(kind="results", source="ip", country="US"))
        with (patch.object(browser_check, "verify_search", return_value=result) as render,
              patch.object(reanchor, "public_ip", side_effect=AssertionError),
              patch.object(reanchor.Transport, "_request", side_effect=AssertionError),
              redirect_stdout(StringIO()) as output):
            for room in (None, vps_memory.BROWSER_START_MIB - 1):
                with patch.object(vps_memory, "available_mib", return_value=room):
                    self.assertEqual(reanchor.check_search("US", browser=True), 4)
            render.assert_not_called()
            with patch.object(vps_memory, "available_mib", return_value=vps_memory.BROWSER_START_MIB):
                self.assertEqual(reanchor.check_search("US", browser=True), 0)
                render.assert_called_once_with("https://www.google.com/search?q=weather&hl=en&gl=US")
                for status, rc in (("blocked", 3), ("consent", 3), ("unexpected_page", 4), ("error", 4)):
                    render.return_value = {"status": status, "error": "private"}
                    self.assertEqual(reanchor.check_search("US", browser=True), rc)
            self.assertIn("系统默认出口", output.getvalue())
            self.assertNotIn("private", output.getvalue())
            self.assertEqual(list(self.state.iterdir()), [])


class GoogleCheck(unittest.TestCase):
    def check(self, replies, *, ips=("2001:4860:4860::8888", "2001:4860:4860::8888")):
        calls = []
        def request(client, url, headers, jar):
            self.assertIsNone(jar)
            self.assertEqual(client.ip_version, "6")
            self.assertFalse(client.trust_env)
            self.assertEqual(set(headers), {"User-Agent"})
            calls.append(url)
            return replies[len(calls)-1]
        with (patch.object(reanchor, "HAVE_CFFI", True), patch("vps_resume.proxy_settings", return_value=False),
              patch.object(reanchor.Transport, "_request", request),
              patch.object(reanchor, "public_ip", side_effect=ips),
              redirect_stdout(StringIO()) as out):
            code = reanchor.check_google("6")
        self.assertNotIn("secret", out.getvalue())
        return code, calls, out.getvalue()

    def test_an_independent_homepage_only(self):
        code, urls, text = self.check([(302, {"location":"https://www.google.com.hk/?secret"}, ""),
                                      (200, {}, "<footer>United States - From your IP address</footer>")])
        self.assertEqual(urls, ["https://www.google.com/", "https://www.google.com.hk/"])
        self.assertEqual(code, 0)
        self.assertIn("页脚国家 US", text)

    def test_never_replay_or_loop_or_follow_a_challenge(self):
        for url in ("http://www.google.com.hk/", "https://www.google.com.hk:890/", "//www.google.com.hk./",
                    "//www.google.com.hk/search?q=secret", "//google.com.hk@invalid.test", "//accounts.google.com",
                    "//www.google.com.hk/%73orry/", "//www.google.com.hk.example", "//www.google.com.hk/#secret"):
            code, seen, _ = self.check([(302, {"location":url}, "")])
            self.assertEqual((code,len(seen)), (4,1), url)
        for reply, expected in (((429, {}, ""),3), ((302, {"location":"//consent.google.com/"}, ""),3),
                                ((302,{"location":"https://www.google.com/"}, ""),4),
                                ((200, {}, "<footer>US - From your device</footer>"),4)):
            code, seen, _ = self.check([(302, {"location":"https://www.google.com.hk/"}, ""),reply])
            self.assertEqual((code,len(seen)), (expected,2))

    def test_changed_exit_discards_reading_and_proxy_stops_before_network(self):
        code, _, text = self.check([(200, {}, '{"userLocationCountryCode":"US"}')], ips=("old","new"))
        self.assertEqual(code, 4)
        self.assertNotIn("US", text)
        with patch("vps_resume.proxy_settings", return_value=True), patch.object(reanchor,"public_ip") as lookup:
            self.assertEqual(reanchor.check_google("4"), 4)
            lookup.assert_not_called()
