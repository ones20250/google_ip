"""Run the enhanced CLI against synthetic responses and a disposable state directory."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT), *sys.path]):
    import browser_check
    import reanchor as worker


IP = "192.0.2.72"
CITY = ("--region", "US-Los_Angeles")
OK = (200, {}, "")
WORDS = (200, {}, "<rss><channel><item><title>example</title></item></channel></rss>")


def location(code):
    return 200, {}, json.dumps({"success": True, "ip": IP, "country_code": code,
                                "latitude": 41.9028, "longitude": 12.4964})


def pages(code):
    google = (200, {}, json.dumps({"userLocationCountryCode": code}))
    youtube = (200, {}, json.dumps({"INNERTUBE_CONTEXT_GL": code}))
    return [google, youtube, youtube]


class WorkerHealthTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.state = Path(stack.enter_context(TemporaryDirectory()))
        # No seed files, regardless of what countries are added to the package later.
        (self.state / "regions.json").write_bytes((ROOT / "regions.json").read_bytes())
        stack.enter_context(patch.object(sys, "path", [str(ROOT), *sys.path]))
        stack.enter_context(patch.dict(os.environ, REANCHOR_MANAGED="1"))
        stack.enter_context(patch.object(worker, "BASE_DIR", self.state))
        stack.enter_context(patch.object(worker, "STATE_DIR", self.state))
        stack.enter_context(patch.object(worker, "HAVE_CFFI", True))
        stack.enter_context(patch.object(worker.time, "sleep"))
        stack.enter_context(patch.object(worker.random, "randint", side_effect=lambda low, high: low))
        stack.enter_context(patch.object(worker, "pick_kind", return_value="maps"))
        self.address = stack.enter_context(patch.object(worker, "public_ip", return_value=IP))
        self.request = stack.enter_context(patch.object(worker.Transport, "_request"))
        self.browser = stack.enter_context(patch.object(browser_check, "verify",
                                                        return_value={"status": "no_footer"}))
        self.history = self.state / "probe_history.jsonl"
        self.maintenance = self.state / "maintain_state.json"

    def cli(self, *args):
        with (patch.object(sys, "argv", ["reanchor.py", *args]),
              redirect_stdout(StringIO()), redirect_stderr(StringIO())):
            worker.main()

    def stopped(self, *args):
        with self.assertRaises(SystemExit) as error:
            self.cli(*args)
        self.assertEqual(error.exception.code, 3)
        self.assertEqual(self.health()["phase"], "失败")

    def health(self):
        return json.loads((self.state / "health.json").read_text(encoding="utf-8"))

    def records(self):
        return [json.loads(line) for line in self.history.read_text(encoding="utf-8").splitlines()]

    def test_auto_location_cannot_redefine_the_expected_country(self):
        self.request.side_effect = [location("US"), *pages("CN"), location("CN"), *pages("CN"),
                                    location("CN"), *pages("CN")]
        self.cli("probe", "--expect-country", "us")
        self.cli("probe", "--expect-country", "US")
        self.cli("probe")
        actual = [(r["ip_country"], r["expected_country"], r["verdict"]) for r in self.records()]
        self.assertEqual(actual, [("US", "US", "CN_LOCKED"), ("CN", "US", "CN_LOCKED"),
                                  ("CN", None, "ALIGNED")])

    def test_empty_keywords_still_collects_evidence_without_actions(self):
        self.request.side_effect = [location("IT"), (200, {}, "<rss/>"), *pages("IT")]
        self.cli("run", "--expect-country", "IT")
        urls = [call.args[0] for call in self.request.call_args_list]
        self.assertEqual(urls[2:], [url for _, url, _ in worker.PROBES])
        record, = self.records()
        self.assertEqual((record["session"], record["verdict"]), ("no_keywords", "OK"))
        self.assertEqual(self.health()["phase"], "部分完成")
        self.assertTrue(self.health()["evidence"])
        self.assertFalse(self.maintenance.exists())

    def test_timeouts_stop_actions_and_probes_and_track_failures(self):
        self.request.side_effect = [WORDS, TimeoutError(), TimeoutError()]
        self.stopped("run", *CITY, "--actions", "2")
        self.assertEqual(self.request.call_count, 3)
        self.assertFalse(self.history.exists())
        self.assertEqual(self.health()["failures"], 1)
        self.request.side_effect = TimeoutError()
        self.stopped("probe", *CITY)
        self.assertEqual(self.records()[0]["verdict"], "UNKNOWN")
        self.assertEqual(self.health()["failures"], 2)
        self.assertFalse(self.health().get("evidence"))
        self.request.side_effect = [TimeoutError(), *pages("CN")[1:]]
        self.cli("probe", *CITY)
        self.assertEqual(self.health()["verdict"], "PARTIAL")
        self.assertEqual(self.health()["phase"], "部分完成")
        self.assertEqual(self.health()["failures"], 0)

    def test_exit_change_after_collection_excludes_the_sample(self):
        for cmd, addresses, responses in (("probe", [IP, "192.0.2.73"], pages("US")),
                                          ("run", [IP, IP, "unknown"], [WORDS] + [OK] * 5 + pages("US"))):
            with self.subTest(cmd=cmd):
                self.address.side_effect = addresses
                self.request.reset_mock()
                self.request.side_effect = responses
                self.stopped(cmd, *CITY)
                self.assertEqual(self.request.call_count, len(responses))
                self.assertFalse(self.history.exists())
                self.assertFalse(self.health().get("evidence"))

    def test_map_coordinates_need_independent_opt_in(self):
        coords = ("--lat", "34.0522", "--lon", "-118.2437", "--gl", "US")
        for options, shared in (((), False), (("--browser", "--allow-location"), False),
                                (("--share-coordinates",), True)):
            with self.subTest(options=options):
                self.request.reset_mock()
                self.request.side_effect = [OK, *pages("US")]
                with patch.object(worker, "load_keywords", return_value=(["test"], "cache")):
                    self.cli("run", *coords, "--actions", "1", *options)
                url = self.request.call_args_list[0].args[0]
                self.assertIn("/maps/search/", url)
                for coordinate in (coords[1], coords[3]):
                    self.assertEqual(coordinate in url, shared)
                    for name in ("reanchor.log", "active-identity.json", "probe_history.jsonl"):
                        self.assertNotIn(coordinate, (self.state / name).read_text(encoding="utf-8"))
        self.browser.assert_called_once()

    def test_maintenance_is_committed_only_after_a_successful_round(self):
        self.request.side_effect = pages("US")
        self.cli("probe", *CITY)
        row, = self.records()
        now = datetime.now(timezone.utc)
        with self.history.open("w", encoding="utf-8") as stream:
            for hours in range(78, 0, -6):
                row["ts"] = (now - timedelta(hours=hours)).isoformat()
                print(json.dumps(row), file=stream)
        self.request.side_effect = [WORDS] + [TimeoutError() for _ in range(5)]
        self.stopped("run", *CITY)
        self.assertFalse(self.maintenance.exists())
        self.request.side_effect = [OK] * 5 + pages("US")
        self.cli("run", *CITY)
        state, = json.loads(self.maintenance.read_text(encoding="utf-8")).values()
        self.assertEqual(state["last_full"], state["last_light"])
        self.request.reset_mock()
        self.cli("run", *CITY)
        self.request.assert_not_called()
        self.assertEqual(self.health()["phase"], "降频跳过")
