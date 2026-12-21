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

    def test_unknown_redirects_count_without_region_or_extra_requests(self):
        with (patch.object(worker, "pick_kind", return_value="search"),
              patch.object(worker, "load_keywords", return_value=(["sample"], "seed"))):
            self.stopped([reply(IP6), reply(status=302, Location="https://unknown.example/search?q=" + PRIVATE)],
                         "--ipv6", *CITY)
        self.assertFalse((self.state / worker.history.HISTORY).exists())
        row, = [r for r, _ in worker.history.dual_records(self.state)]
        self.assertEqual(row["requests"]["outcomes"]["search"]["hk"], 0)
        self.assertEqual(row["verdict"], "NO_PROBE")

    def test_eight_known_redirects_continue_only_with_independent_probe_evidence(self):
        ip = reply(IP6)
        location = reply(json.dumps(dict(success=True, ip=IP6, country_code="US", latitude=34, longitude=-118)))
        hk = reply(status=302, Location="https://www.google.com.hk/search?q=hidden")
        # The edition alone is observable, but insufficient for an extra verification.
        news = reply(status=302, Location="/home?ceid=US%3Aen")
        actions = [hk, hk, news, hk, hk, news, hk, hk]
        probes = [ip, hk, reply('{"INNERTUBE_CONTEXT_GL":"US"}'), reply("Not available in your country"), ip]
        with (patch.object(worker, "pick_kind", side_effect=["news" if a is news else "search" for a in actions]),
              patch.object(worker, "load_keywords", return_value=(["sample"], "seed")),
              patch.object(worker.time, "sleep")):
            self.cli([ip, location, *actions, *probes], "--ipv6", "--actions", "8", "--expect-country", "US")
        row, = [r for r, _ in worker.history.records(self.state)]
        self.assertEqual((row["session"], row["verdict"]), ("redirect_only", "PARTIAL"))
        self.assertEqual((row["jump"], row["yt_premium"], row["yt_music"]), ("", "US", ""))
        stats = row["requests"]
        self.assertEqual((stats["attempted"], stats["succeeded"], stats["final_succeeded"]), (8, 0, 0))
        self.assertEqual((stats["outcomes"]["search"]["hk"], stats["outcomes"]["news"]["checked"]), (6, 0))
        self.assertFalse((self.state / worker.history.FAILURES).exists())
        self.assertNotIn("hidden", json.dumps(row))
        health = worker.history.read_health(self.state)["dual"]["6"]
        self.assertEqual(health["phase"], "部分完成")
        self.assertIn("0/8", health["reason"])

    def test_ordinary_redirects_never_grant_independent_probe_exceptions(self):
        ip = reply(IP6)
        hk = reply(status=302, Location="https://www.google.com.hk/")
        with (patch.object(worker, "pick_kind", return_value="search"),
              patch.object(worker, "load_keywords", return_value=(["sample"], "seed"))):
            for tail in ([reply(IP4)], [ip, reply(status=429)], [ip, hk, reply(status=503), TimeoutError()]):
                with self.subTest(tail=tail):
                    self.stopped([ip, hk, *tail], "--ipv6", *CITY)
            self.stopped([ip, hk], "--ipv6", *CITY, "--no-probe")
            del os.environ["GIP_DUAL_FAMILY"]
            self.stopped([ip, hk], "--ipv6", *CITY)

    def test_redirects_require_every_response_even_beyond_diagnostic_storage(self):
        ip = reply(IP6)
        hk = reply(status=302, Location="https://www.google.com.hk/search")
        news = reply(status=302, Location="/home?hl=en&gl=US&ceid=US:en")
        with (patch.object(worker, "load_keywords", return_value=(["sample"], "seed")),
              patch.object(worker.time, "sleep")):
            with patch.object(worker, "pick_kind", return_value="search"):
                self.stopped([ip, *([hk] * 32), reply(status=503)], "--ipv6", "--region",
                             "US-Los_Angeles", "--actions", "33")
            with patch.object(worker, "pick_kind", return_value="news"):
                for last in (reply(status=302, Location="//unrelated.example/"), reply(status=429),
                             reply(status=503), TimeoutError(PRIVATE)):
                    with self.subTest(last=last):
                        self.stopped([ip, news, last], "--ipv6", *CITY)

    def test_confirmed_news_during_redirects_is_not_an_empty_round(self):
        ip = reply(IP6)
        hk = reply(status=302, Location="https://www.google.com.hk/search")
        news = reply(status=302, Location="/home?hl=en&gl=US&ceid=US:en")
        google = reply('{"userLocationCountryCode":"US"}')
        yt = reply('{"INNERTUBE_CONTEXT_GL":"US"}')
        with (patch.object(worker, "pick_kind", side_effect=["search", "news"]),
              patch.object(worker, "load_keywords", return_value=(["sample"], "seed")),
              patch.object(worker.time, "sleep")):
            self.cli([ip, hk, news, reply(), ip, google, yt, yt, ip],
                     "--ipv6", "--region", "US-Los_Angeles", "--actions", "2")
        row, = [r for r, _ in worker.history.records(self.state)]
        self.assertEqual((row["session"], row["requests"]["final_succeeded"]), ("partial", 1))

    def test_redirects_never_mark_complete_maintenance_despite_matching_probe_results(self):
        ip = reply(IP6)
        hk = reply(status=302, Location="https://www.google.com.hk/search")
        google = reply('{"userLocationCountryCode":"US"}')
        yt = reply('{"INNERTUBE_CONTEXT_GL":"US"}')
        with (patch.object(worker, "pick_kind", return_value="search"),
              patch.object(worker, "load_keywords", return_value=(["sample"], "seed")),
              patch.object(worker, "decide_maintain", return_value="full")):
            self.cli([ip, hk, ip, google, yt, yt, ip], "--ipv6", *CITY)
        record, = worker.history.read_json(self.state / "maintain_state.json").values()
        self.assertEqual(set(record), {"attempt_light", "attempt_full"})

    def test_only_first_connection_failures_allow_rotation(self):
        for error, reason in ((TimeoutError(PRIVATE), "timeout"), (ConnectionRefusedError(PRIVATE), "connect"),
                              (FakeCurlError(6), "dns"), (FakeCurlError(7), "connect"), (FakeCurlError(28), "timeout")):
            with self.subTest(error=error), patch.object(worker.time, "sleep") as wait:
                self.stopped([error] * 3, "--ipv6", code=75)
                wait.assert_called_once_with(1)
                row = worker.history.read_health(self.state)["dual"]["6"]
                self.assertEqual((row["exit_check"], row["exit_error"]), ("unreachable", reason))
                self.assertEqual([c.kwargs["timeout"] for c in self.curl.get.call_args_list], [15, 4, 4])
        os.environ["GIP_DUAL_FAMILY"] = "4"
        with patch.object(worker.time, "sleep"):
            self.stopped([TimeoutError(PRIVATE)] * 3, "--ipv4", *CITY, code=75)
        self.assertFalse((self.state / worker.history.HISTORY).exists())
        self.assertFalse((self.state / "active-identity.json").exists())

    def test_first_lookup_recovers_once_without_switching_family_or_replaying_actions(self):
        google = reply('{"userLocationCountryCode":"US"}')
        yt = reply('{"INNERTUBE_CONTEXT_GL":"US"}')
        for family, ip, host in (("4", IP4, "api"), ("6", IP6, "api6")):
            os.environ["GIP_DUAL_FAMILY"] = family
            url = f"https://{host}.ipify.org/"
            for count, check in enumerate(("primary", "retry", "backup")):
                state = self.state / (family + check)
                with (self.subTest(family=family, check=check), patch.object(worker, "STATE_DIR", state),
                      patch.object(worker.time, "sleep") as wait,
                      patch.object(worker, "load_keywords", return_value=(["sample"], "seed"))):
                    errors = [FakeCurlError(6), FakeCurlError(28)][:count]
                    self.cli([*errors, reply(ip), reply(), reply(ip), google, yt, yt, reply(ip)],
                             "--ipv" + family, *CITY)
                    calls = self.curl.get.call_args_list
                    self.assertEqual(wait.call_count, int(bool(count)))
                    observed = [c for c in calls if ".ipify.org/" in c.args[0]]
                    selected = "https://api64.ipify.org/" if check == "backup" else url
                    self.assertEqual([c.args[0] for c in observed], [url] * count + [selected] * 3)
                    for call in observed:
                        self.assertEqual(call.kwargs["curl_options"]["family"], int(family))
                        self.assertFalse(call.kwargs["allow_redirects"])
                        self.assertEqual(call.kwargs["headers"], {"User-Agent": worker.HTTP_USER_AGENT})
                    row = worker.history.read_health(state)["dual"][family]
                    self.assertEqual((row["exit_check"], row.get("exit_error")), (check, "dns" if count else None))
                    sample, = [r for r, _ in worker.history.records(state)]
                    self.assertEqual((sample["requests"]["attempted"], sample["verdict"]), (1, "OK"))

    def test_retry_and_backup_stop_on_any_response_or_invalid_address(self):
        with patch.object(worker.time, "sleep"):
            for count in (1, 2):
                for failure in (reply(status=429), reply(status=403), reply(status=302, Location="/elsewhere"),
                                reply("<html>consent</html>"), reply(IP4), reply("::1"), reply("::ffff:" + IP4),
                                reply(IP6 + "\n" + IP6), FakeCurlError(60), FakeCurlError(28, 200)):
                    with self.subTest(count=count, failure=failure):
                        self.stopped([FakeCurlError(7)] * count + [failure], "--ipv6", *CITY)
                        row = worker.history.read_health(self.state)["dual"]["6"]
                        self.assertEqual((row["exit_check"], row["exit_error"]), ("rejected", "connect"))
        self.assertFalse((self.state / worker.history.HISTORY).exists())

    def test_backup_route_change_or_lost_recheck_never_retries_or_counts_a_sample(self):
        ip = reply(IP6)
        google = reply('{"userLocationCountryCode":"US"}')
        yt = reply('{"INNERTUBE_CONTEXT_GL":"US"}')
        with (patch.object(worker.time, "sleep"),
              patch.object(worker, "load_keywords", return_value=(["sample"], "seed"))):
            for probes in ([], [ip, google, yt, yt]):
                for failure in (reply("2001:4860:4860::8844"), FakeCurlError(28), reply(status=429)):
                    with self.subTest(probes=bool(probes), failure=failure):
                        self.stopped([FakeCurlError(7), FakeCurlError(7), ip, reply(), *probes, failure],
                                     "--ipv6", *CITY)
                        self.assertEqual(self.curl.get.call_args.args[0], "https://api64.ipify.org/")
                        self.assertFalse((self.state / worker.history.HISTORY).exists())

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
