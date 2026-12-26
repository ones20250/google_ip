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

    def test_all_http_paths_stop_on_consent_and_refusal_body_failure(self):
        cases = []
        for status in (401, 403, 429):
            error = TimeoutError("private details")
            error.response = SimpleNamespace(status_code=status)
            cases.append(error)
        for tag in ('<form action="https://consent.google.com/save"></form>',
                    '<IFRAME SRC="//Consent.YouTube.com/"></IFRAME>'):
            cases.append((200, {}, '<script>{"userLocationCountryCode":"US"}</script>' + tag, {}))
        self.args.browser = True
        for case in cases:
            for path in ("action", "probe", "rss"):
                with (self.subTest(case=type(case).__name__, path=path),
                      patch("builtins.open", MagicMock()), patch.object(sys, "stderr", MagicMock()),
                      patch.object(worker, "browser_evidence") as browser):
                    self.transport.get.reset_mock()
                    self.transport.get.side_effect = [case, (200, {}, "unexpected", {})]
                    with self.assertRaises(SystemExit) as stopped:
                        if path == "action":
                            worker.run_session(self.region, self.args, self.log, "192.0.2.1")
                        elif path == "probe":
                            worker.run_probe(self.region, self.args, "192.0.2.1", self.log)
                        else:
                            worker.fetch_trending(self.region)
                    self.assertEqual(stopped.exception.code, 3)
                    self.transport.get.assert_called_once()
                    worker.time.sleep.assert_not_called()
                    browser.assert_not_called()
                    self.assertNotIn("private details", str(self.log.call_args_list))

    def test_search_stops_on_explicit_refusal_but_not_noscript_refresh(self):
        self.args.no_probe = True
        with patch.object(worker, "pick_kind", return_value="search"):
            for html, reason in (("<title>Access denied</title>", "denied"),
                                 ("<p>Before you continue to Google</p>", "consent")):
                self.transport.get.reset_mock()
                self.transport.get.side_effect = [(200, {}, html, {}), (200, {}, "unexpected", {})]
                with self.assertRaises(SystemExit) as stopped:
                    worker.run_session(self.region, self.args, self.log, "192.0.2.1")
                self.assertEqual(stopped.exception.code, 3)
                self.transport.get.assert_called_once()
                self.assertEqual(self.args.request_summary["events"][0]["block_reason"], reason)
            self.transport.get.reset_mock()
            js = '<noscript><meta http-equiv="refresh" content="0;url=/httpservice/retry/enablejs"></noscript>'
            self.transport.get.side_effect = [(200, {}, js, {})] * 2
            worker.run_session(self.region, self.args, self.log, "192.0.2.1")
            self.assertEqual(self.transport.get.call_count, 2)
            self.assertEqual(self.args.request_summary["final_succeeded"], 2)
            self.assertTrue(all(event["page"]["kind"] == "enablejs" for event in self.args.request_summary["events"]))

    def test_consent_references_are_not_interstitials(self):
        for text in (
            """<script>let sample = '<form action="https://consent.google.com/save">';</script>""",
            '<!-- <iframe src="//consent.youtube.com/"></iframe> -->',
            '<a href="https://consent.google.com/save">Privacy</a>',
            '<form action="https://consent.google.com.example.org/save"></form>',
            '<form action="/save?ref=https://consent.google.com"></form>',
            '<form action="https://[bad/"></form>consent.google.com',
        ):
            with self.subTest(text=text):
                self.assertFalse(worker.is_blocked(200, self.transport.final_url, text))

    def test_ordinary_timeout_keeps_each_existing_fallback(self):
        error = TimeoutError("private details")
        error.code = 429  # No actual response.
        self.transport.get.side_effect = [error, (204, {}, "", {}), error, error]
        self.assertTrue(worker.run_session(self.region, self.args, self.log, "192.0.2.1"))
        self.assertEqual(self.args.request_summary["succeeded"], 1)
        signal = worker.read_signal(self.transport, *worker.PROBES[0][1:])
        self.assertEqual(signal["source"], "error")
        with self.assertRaisesRegex(worker.gip_keywords.RefreshError, "network"):
            worker.fetch_trending(self.region)
        self.assertNotIn("private details", str(self.log.call_args_list))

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
        with patch.object(worker.history, "append_record", side_effect=OSError("private")), self.assertRaises(SystemExit) as stopped:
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
                patch.object(worker.history, "append_record"), self.assertRaises(SystemExit) as stopped:
            worker.run_probe(self.region, self.args, "192.0.2.1", self.log)
        self.assertEqual(stopped.exception.code, 3)
        self.assertEqual(self.log.call_args.args[0], "BROWSER")
