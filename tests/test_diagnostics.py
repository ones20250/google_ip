"""Privacy and redirect boundaries, including missing evidence from older installations."""
from contextlib import redirect_stdout
from datetime import datetime, timezone, timedelta
from io import StringIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import gip_history as history
    import gip_diagnostics as diag
    import reanchor
    import vps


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
        for args in (["diagnose","--browser"],["check-google"],["check-google","--ipv4","--ipv6"]):
            with self.assertRaises(SystemExit):
                vps.main(args)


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
