"""Offline checks for protective stops. No real requests, browser, or state files."""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import browser_check
    import reanchor as worker


class LimitTest(unittest.TestCase):
    def setUp(self):
        self.args = SimpleNamespace(ip_version="4", exit_id="example", dry_run=False,
                                    bind=None, actions=2, no_probe=False, browser=False, fast=True)
        self.region = worker.load_regions()["JP-Tokyo"]
        self.log = Mock()
        self.transport = Mock(final_url="https://www.google.com/")
        for item in (patch.object(worker, "Transport", return_value=self.transport),
                     patch.object(worker.history, "rotate"),
                     patch.object(worker, "STATE_DIR", MagicMock()),
                     patch.object(worker, "load_keywords", return_value=(["demo"], "seed")),
                     patch.object(worker.time, "sleep")):
            item.start()
            self.addCleanup(item.stop)
        worker.STATE_DIR.__truediv__.return_value.exists.return_value = False

    def test_captcha_overrides_country_field(self):
        field = '<script>{"userLocationCountryCode":"JP"}</script>'
        for challenge in ("<FORM method=post id='captcha-form'></FORM>",
                          '<div class="other g-recaptcha"></div>',
                          '<iframe src="https://www.google.com/recaptcha/api2/anchor"></iframe>'):
            with self.subTest(challenge=challenge):
                self.transport.get.return_value = (200, {}, field + challenge, {})
                result = worker.read_signal(self.transport, *worker.PROBES[0][1:])
                self.assertEqual((result["source"], result["country"]), ("blocked", ""))
        self.assertFalse(worker.is_blocked(200, self.transport.final_url,
                                          '<script>let name = "captcha-form"</script>'))

    def test_redirect_to_challenge_stops_even_without_probe(self):
        self.args.no_probe = True
        for url in ("/sorry?continue=example", "https://www.google.com/sorry", "/sorry/index"):
            with self.subTest(url=url):
                self.transport.get.reset_mock()
                self.transport.get.return_value = (302, {"LOCATION": url}, "", {})
                with self.assertRaises(SystemExit) as stopped:
                    worker.run_session(self.region, self.args, self.log, "192.0.2.1")
                self.assertEqual(stopped.exception.code, 3)
                self.transport.get.assert_called_once()

    def test_action_limit_stops_even_if_recording_raises(self):
        self.transport.get.return_value = (429, {}, "", {})
        with patch.object(worker, "run_probe", side_effect=PermissionError("private")) as probe, \
                self.assertRaises(SystemExit) as stopped:
            worker.run_session(self.region, self.args, self.log, "192.0.2.1")
        self.assertEqual(stopped.exception.code, 3)
        probe.assert_called_once()
        self.transport.get.assert_called_once()

    def test_probe_limit_stops_even_if_history_cannot_be_written(self):
        self.transport.get.return_value = (429, {}, "", {})
        with patch("builtins.open", side_effect=OSError("private")), self.assertRaises(SystemExit) as stopped:
            worker.run_probe(self.region, self.args, "192.0.2.1", self.log)
        self.assertEqual(stopped.exception.code, 3)
        self.transport.get.assert_called_once()

    def test_browser_limit_stops_even_if_browser_log_fails(self):
        self.args.browser = True
        self.args.cmd = "probe"
        self.args.allow_location = False
        self.transport.get.return_value = (200, {}, "", {})
        self.log.side_effect = OSError("private")
        with patch.object(browser_check, "verify", return_value={"status": "blocked"}), \
                patch("builtins.open", MagicMock()), self.assertRaises(SystemExit) as stopped:
            worker.run_probe(self.region, self.args, "192.0.2.1", self.log)
        self.assertEqual(stopped.exception.code, 3)
        self.assertEqual(self.log.call_args.args[0], "BROWSER")
