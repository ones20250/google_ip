"""End-to-end offline checks for scheduling, browser evidence and exit selection."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import ipaddress
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import browser_check
    import reanchor as worker
    import vps


IP = "192.0.2.15"
REGION = worker.load_regions()["JP-Tokyo"]
YOUTUBE = '<script>{"INNERTUBE_CONTEXT_GL":"JP"}</script>'
GOOGLE = '<script>{"userLocationCountryCode":"JP"}</script>'


class WorkerTest(unittest.TestCase):
    def test_supported_languages_have_local_map_terms_and_safe_fallback(self):
        languages = {row["hl"].split("-")[0] for row in worker.load_regions().values()}
        languages.update(tag.split("-")[0] for tag in worker.COUNTRY_LANGUAGE.values())
        for lang in languages:
            with self.subTest(language=lang):
                terms = worker.MAP_LOCAL_TERMS[lang]
                self.assertGreaterEqual(len(set(terms)), 4)
                self.assertTrue(all(term.isprintable() and term == term.strip() for term in terms))
                self.assertIn(worker.map_local_term({"hl": lang}), terms)
        self.assertIn(worker.map_local_term({"hl": "xx"}), worker.MAP_LOCAL_TERMS["en"])

    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.state = Path(work.name)
        self.history = self.state / "probe_history.jsonl"
        self.args = SimpleNamespace(cmd="probe", ip_version="4", exit_id="id", bind=None,
                                    expect_ip=None, browser=True, allow_location=True)
        self.log = Mock()
        for item in (patch.object(worker, "STATE_DIR", self.state),
                     patch.object(worker, "HAVE_CFFI", True),
                     patch.object(worker, "Transport"),
                     patch.object(browser_check, "verify")):
            item.start()
            self.addCleanup(item.stop)
        self.get = worker.Transport.return_value.get
        del worker.Transport.return_value.final_url
        self.verify = browser_check.verify

    def probe(self, google="", source="ip", country="JP", status="ok"):
        self.get.side_effect = [(200, {}, text, {}) for text in (google, YOUTUBE, YOUTUBE)]
        self.verify.return_value = {"status": status, "location": "clicked", "permission": "granted",
                                    "reading": "unavailable", "footer": {
                                        "source": source, "country": country, "place": "Private district"}}
        with patch.object(worker, "public_ip", return_value=IP):
            return worker.run_probe(REGION, self.args, IP, self.log)

    def test_browser_ip_footer_fills_only_missing_google(self):
        rec = self.probe()
        self.assertEqual(rec["verdict"], "OK")
        self.assertEqual(rec["signals"]["google"]["source"], "browser_footer_ip")
        self.verify.assert_called_once_with(IP, allow_location=True, position=(REGION["lat"], REGION["lon"]))
        raw = self.history.read_text(encoding="utf-8")
        self.assertNotIn("Private district", raw)
        self.assertNotIn(IP, raw)
        self.assertEqual(json.loads(raw), rec)
        self.assertEqual(self.probe(google=GOOGLE, country="US")["verdict"], "CONFLICT")

    def test_only_current_automatic_exit_supplies_browser_settings(self):
        point = {"lat": 41.90, "lon": 12.49, "gl": "IT", "timezone": "Europe/Rome"}
        region = worker.region_from_point(point, worker.load_regions())
        region["expected_country"] = "US"
        self.args.allow_location = False
        self.verify.return_value = {"status": "ok"}
        with patch.object(worker.ip_location, "ZoneInfo"):
            worker.browser_evidence(self.args, IP, region)
        self.verify.assert_called_once_with(IP, allow_location=False, position=None,
                                             locale="it-IT", timezone_id="Europe/Rome")
        for mode in ("manual", "city"):
            self.assertEqual(worker.browser_preferences(dict(region, location_source=mode)), {})

    def test_location_permission_or_click_never_proves_ip(self):
        for source in ("device", "activity", "unknown"):
            rec = self.probe(source=source)
            self.assertEqual((rec["jump"], rec["verdict"]), ("", "PARTIAL"))
        self.assertEqual(self.probe(status="no_footer")["verdict"], "PARTIAL")

    def test_failed_browser_preserves_http_country_conflicts(self):
        with self.assertRaises(SystemExit) as failed:
            self.probe(google=GOOGLE.replace("JP", "US"), status="exit_mismatch")
        self.assertEqual(failed.exception.code, 3)
        row = json.loads(self.history.read_text(encoding="utf-8"))
        self.assertEqual(row["verdict"], "CONFLICT")

    def test_failed_browser_halts_and_does_not_skip_next_check(self):
        self.args.cmd = "run"
        with self.assertRaises(SystemExit) as failed:
            self.probe(google=GOOGLE, status="exit_mismatch")
        self.assertEqual(failed.exception.code, 3)
        self.assertEqual(json.loads(self.history.read_text(encoding="utf-8"))["verdict"], "PARTIAL")
        self.assertEqual(self.probe()["verdict"], "OK")
        skipped = self.probe()["browser"]
        self.assertEqual(skipped["status"], "not_due")
        self.assertEqual(datetime.fromisoformat(skipped["next_check"]) -
                         datetime.fromisoformat(skipped["last_check"]), timedelta(days=1))
        self.args.cmd = "probe"
        self.assertEqual(self.probe()["browser"]["status"], "ok")
        self.assertEqual(self.verify.call_count, 3)

    def test_http_limit_halts_remaining_probes_and_browser(self):
        self.get.return_value = (429, {}, "", {})
        with self.assertRaises(SystemExit) as failed:
            worker.run_probe(REGION, self.args, IP, self.log)
        self.assertEqual(failed.exception.code, 3)
        self.assertEqual(json.loads(self.history.read_text(encoding="utf-8"))["verdict"], "BLOCKED")
        self.get.assert_called_once()
        self.verify.assert_not_called()

    def test_transport_error_does_not_invent_us_or_drop_other_signals(self):
        self.args.browser = False
        self.get.side_effect = [OSError("network"), (200, {}, YOUTUBE, {}), (200, {}, YOUTUBE, {})]
        with patch.object(worker, "public_ip", return_value=IP):
            result = worker.run_probe(REGION, self.args, IP, self.log)
        self.assertEqual((result["jump"], result["yt_music"], result["verdict"]), ("", "JP", "PARTIAL"))
        self.verify.assert_not_called()

    def test_ip_checks_family_and_complete_address(self):
        for bad in ("2001:db8::1", "not an address", "0.0.0.0", "192.0.2.1%eth0"):
            self.get.return_value = (200, {}, bad, {})
            self.assertEqual(worker.public_ip("eth0", "4"), "unknown")
        self.args.ip_version = None
        self.args.expect_ip = ipaddress.ip_address("2001:4860:4860::8888")
        self.get.return_value = (200, {}, "2001:4860:4860:0::8888\n", {})
        self.assertEqual(worker.confirm_exit(self.args), "2001:4860:4860::8888")
        self.assertEqual(self.args.ip_version, "6")
        self.get.return_value = (200, {}, "2001:4860:4860::8844", {})
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as failed:
            worker.confirm_exit(self.args)
        self.assertEqual(failed.exception.code, 3)
        self.verify.assert_not_called()

    def test_exits_displays_independent_results(self):
        def address(interface, family):
            return {"4": IP, "6": "unknown", None: IP}[family]
        out = StringIO()
        with patch.object(worker, "public_ip", side_effect=address), redirect_stdout(out):
            worker.show_exits("eth0")
        self.assertEqual(out.getvalue().splitlines(), ["IPv4  " + IP, "IPv6  未测通", "默认  " + IP])

    def test_egress_must_be_public_unicast_even_if_family_was_not_specified(self):
        for bad in ("127.0.0.1", "10.11.0.1", "192.168.1.1", "100.64.0.1", "169.254.0.1",
                    "192.0.2.1", "224.0.0.1", "255.255.255.255", "::1", "::", "::ffff:8.8.8.8",
                    "fe80::1", "fd00::1", "fec0::1", "ff02::1", "2001:db8::1"):
            self.get.return_value = (200, {}, bad, {})
            for family in (None, str(ipaddress.ip_address(bad).version)):
                with self.subTest(ip=bad, family=family):
                    self.assertEqual(worker.public_ip(ip_version=family), "unknown")
        self.get.return_value = (200, {}, "8.8.8.8", {})
        self.assertEqual(worker.public_ip(interface="10.0.0.1"), "8.8.8.8")

    def test_offline_preview_does_not_probe_or_launch_browser(self):
        argv = ["reanchor.py", "run", "--region", "JP-Tokyo", "--actions", "1",
                "--browser", "--allow-location", "--dry-run"]
        with patch.object(sys, "argv", argv), redirect_stdout(StringIO()):
            worker.main()
        self.get.assert_not_called()
        self.verify.assert_not_called()
        self.assertFalse(self.history.exists())

    def test_exit_change_excludes_round_from_history(self):
        argv = ["reanchor.py", "run", "--region", "JP-Tokyo", "--browser", "--fast"]
        with patch.object(sys, "argv", argv), patch.object(worker, "run_session", return_value=True), \
             patch.object(worker, "public_ip", side_effect=[IP, "192.0.2.16"]), \
             redirect_stdout(StringIO()), self.assertRaises(SystemExit) as failed:
            worker.main()
        self.assertEqual(failed.exception.code, 3)
        self.assertFalse(self.history.exists())
        self.verify.assert_not_called()

    def test_maintenance_ignores_unrelated_history_and_gaps(self):
        row = {"region": "JP-Tokyo", "target": "JP", "ip_version": "4", "exit_id": "id", "verdict": "OK",
               "jump": "JP", "yt_premium": "JP", "yt_music": "JP"}
        now = datetime.now(timezone.utc)
        with self.history.open("w", encoding="utf-8") as stream:
            for hours, changes in [(48, {}), (24, {}), (5, {}), (4, {"exit_id": "other"}),
                                   (3, {"target": "US"}), (2, {"ip_version": "6"}), (1, {})]:
                stamp = (now - timedelta(hours=hours)).isoformat()
                print(json.dumps({**row, "ts": stamp, **changes}), file=stream)
        self.assertEqual(worker._ok_streak(REGION, self.args),
                         (2, now - timedelta(hours=5), now - timedelta(hours=1)))

    def test_schedule_checks_browser_and_protective_stop(self):
        base = ["7", "--region", "JP-Tokyo"]
        opts = ["--browser", "--allow-location", "--expect-ip", IP]
        self.assertEqual(vps.schedule(base + opts)[:2], (7, base[1:] + opts))
        for invalid in (["--allow-location"], ["--browser", "--bind", "eth0"],
                        ["--ipv6", "--expect-ip", IP]):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                vps.schedule(base + invalid)
        with patch.object(vps, "STOP", self.state / "stop"), patch.object(vps, "HALTED", self.state / "halted"), \
             patch.object(vps.subprocess, "Popen") as spawn, redirect_stderr(StringIO()):
            job = spawn.return_value.__enter__.return_value
            job.poll.return_value = job.returncode = 3
            vps.supervise(base[1:] + opts, vps.time.monotonic() + 5, 42)
            spawn.assert_called_once()
            self.assertTrue(vps.HALTED.is_file())
