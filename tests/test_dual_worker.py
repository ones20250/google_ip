"""Exercise the managed HTTP worker with a synthetic curl client and disposable state."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT), *sys.path]):
    import reanchor as worker
    import vps_memory


# Public unicast fixtures returned by the mock. No packets go to these addresses.
IP4, IP6 = "8.8.8.8", "2001:4860:4860::8888"
CITY = ("--region", "US-Los_Angeles", "--actions", "1")
PRIVATE = "sensitive exception details"


class FakeCurlError(OSError):
    def __init__(self, code, status=0):
        super().__init__(PRIVATE)
        self.code = code
        self.response = SimpleNamespace(status_code=status)


def reply(text="", status=200, **headers):
    return SimpleNamespace(status_code=status, headers=headers, text=text)


class DualWorkerTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.state = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.object(sys, "path", [str(ROOT), *sys.path]))
        stack.enter_context(patch.dict(os.environ, REANCHOR_MANAGED="1", GIP_DUAL_FAMILY="6"))
        self.limit = stack.enter_context(patch.object(vps_memory, "limit_worker"))
        self.curl = Mock()
        stack.enter_context(patch.multiple(
            worker, create=True, STATE_DIR=self.state, HAVE_CFFI=True,
            cffi_requests=self.curl, CurlError=FakeCurlError,
            CurlOpt=SimpleNamespace(IPRESOLVE="family"), CurlIpResolve=SimpleNamespace(V4=4, V6=6)))
        stack.enter_context(patch.object(worker, "pick_kind", return_value="netprobe"))
        stack.enter_context(patch.object(worker, "browser_evidence", side_effect=AssertionError))

    def cli(self, replies, *options, cmd="run", code=None):
        self.curl.get.reset_mock()
        self.curl.get.side_effect = replies
        out = StringIO()
        with (patch.object(sys, "argv", ["reanchor.py", cmd, *options]),
              redirect_stdout(out), redirect_stderr(out)):
            if code is None:
                worker.main()
            else:
                with self.assertRaises(SystemExit) as failure:
                    worker.main()
                self.assertEqual(failure.exception.code, code)
        self.assertEqual(self.curl.get.call_count, len(replies))
        self.assertNotIn(PRIVATE, out.getvalue())
        for path in worker.STATE_DIR.iterdir():
            self.assertNotIn(PRIVATE, path.read_text(encoding="utf-8"))

    def stopped(self, replies, *options, code=3, cmd="run"):
        self.cli(replies, *options, cmd=cmd, code=code)
        health = worker.history.read_json(self.state / worker.history.HEALTH)
        if os.environ["REANCHOR_MANAGED"] == "1" and "GIP_DUAL_FAMILY" in os.environ:
            health = health["dual"][os.environ["GIP_DUAL_FAMILY"]]
        self.assertEqual(health["phase"], "线路未通" if code == 75 else "失败")
        if code == 75:
            self.assertEqual(health["reason"], "初次出口连接失败")

    def test_all_search_redirects_count_without_region_or_extra_requests(self):
        with (patch.object(worker, "pick_kind", return_value="search"),
              patch.object(worker, "load_keywords", return_value=(["sample"], "seed"))):
            self.stopped([reply(IP6), reply(status=302, Location="https://www.google.com.hk/search?q=" + PRIVATE)],
                         "--ipv6", *CITY)
        self.assertFalse((self.state / worker.history.HISTORY).exists())
        row, = [r for r, _ in worker.history.dual_records(self.state)]
        self.assertEqual(row["requests"]["outcomes"]["search"]["hk"], 1)
        self.assertEqual(row["verdict"], "NO_PROBE")

    def test_only_first_connection_failures_allow_rotation(self):
        for error in (TimeoutError(PRIVATE), ConnectionRefusedError(PRIVATE),
                      FakeCurlError(6), FakeCurlError(7), FakeCurlError(28)):
            with self.subTest(error=error):
                self.stopped([error], "--ipv6", code=75)
        os.environ["GIP_DUAL_FAMILY"] = "4"
        self.stopped([TimeoutError(PRIVATE)], "--ipv4", *CITY, code=75)
        self.assertFalse((self.state / worker.history.HISTORY).exists())
        self.assertFalse((self.state / "active-identity.json").exists())

    def test_http_response_certificate_error_or_bad_address_stops_the_job(self):
        unrelated = RuntimeError(PRIVATE)
        unrelated.code = 28
        for result in (reply(status=429), reply(status=403), reply(status=302, Location="/new"),
                       reply(), reply("invalid"), reply(IP4), reply("::ffff:" + IP4),
                       FakeCurlError(60), FakeCurlError(28, 429), FakeCurlError(28, 200), unrelated):
            with self.subTest(result=result):
                self.stopped([result], "--ipv6")

    def test_invalid_managed_configuration_stops_before_network(self):
        for options in ((), ("--ipv4",), ("--ipv6", "--browser"),
                        ("--ipv6", "--bind", IP4), ("--ipv6", "--expect-ip", IP6)):
            with self.subTest(options=options):
                self.stopped([], *options)
        with patch.object(worker, "HAVE_CFFI", False):
            self.stopped([], "--ipv6")
        self.limit.assert_not_called()

    def test_single_family_and_probe_never_allow_rotation(self):
        self.stopped([TimeoutError()], "--ipv6", cmd="probe")
        os.environ["REANCHOR_MANAGED"] = "0"
        self.stopped([TimeoutError()], "--ipv6")
        os.environ["REANCHOR_MANAGED"] = "1"
        del os.environ["GIP_DUAL_FAMILY"]
        self.stopped([FakeCurlError(28)], "--ipv6", "--bind", "eth0")
        self.stopped([], "--ipv4", "--bind", IP6, code="--bind 与指定协议族不一致")
        self.limit.assert_not_called()

    def test_timeouts_and_limits_after_first_exit_are_not_recoverable(self):
        ip, ok = reply(IP6), reply()
        timeout = TimeoutError(PRIVATE)
        self.stopped([ip, timeout], "--ipv6")  # IP 定位
        with patch.object(worker, "load_keywords", return_value=(["test"], "seed")):
            for steps in ([ip, timeout], [ip, reply(status=429)], [ip, ok, timeout],
                          [ip, ok, ip, reply(status=403)], [ip, ok, ip, timeout, timeout, timeout],
                          [ip, ok, ip, ok, ok, ok, timeout], [ip, ok, ip, ok, ok, ok, reply(IP4)]):
                with self.subTest(steps=steps):
                    self.stopped(steps, "--ipv6", *CITY)

    def test_every_request_and_recheck_use_the_selected_family(self):
        for family, ip, host in (("4", IP4, "api"), ("6", IP6, "api6")):
            os.environ["GIP_DUAL_FAMILY"] = family
            location = reply(json.dumps(dict(success=True, ip=ip, country_code="US",
                                             latitude=34, longitude=-118)))
            words = reply("<rss><channel><item><title>example</title></item></channel></rss>")
            google = reply('{"userLocationCountryCode":"US"}')
            youtube = reply('{"INNERTUBE_CONTEXT_GL":"US"}')
            with self.subTest(family=family), patch.object(worker, "STATE_DIR", self.state / family):
                self.limit.reset_mock()
                self.cli([reply(ip), location, words, reply(), reply(ip), google, youtube, youtube,
                          reply(ip)], "--ipv" + family, "--actions", "1")
                self.limit.assert_called_once_with()
                calls = self.curl.get.call_args_list
                for call in calls:
                    self.assertEqual(call.kwargs["curl_options"]["family"], int(family))
                for index in (0, 4, 8):
                    self.assertEqual(calls[index].args[0], f"https://{host}.ipify.org/")
                row = json.loads((worker.STATE_DIR / worker.history.HISTORY).read_text(encoding="utf-8"))
                self.assertEqual((row["ip_version"], row["verdict"]), (family, "ALIGNED"))
                self.assertEqual(row["route"], "dual")
