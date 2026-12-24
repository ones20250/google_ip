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
                     ["check-search"], ["check-search","USA"], ["check-search","US","--browser"],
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
