"""No network or real worker is used in these tests."""

import contextlib
import importlib.util
import io
import subprocess
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

spec = importlib.util.spec_from_file_location("vps", Path(__file__).resolve().parents[1] / "vps.py")
vps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vps)


class ScheduleTest(unittest.TestCase):
    def test_offline_identity_accepts_one_family_and_rejects_ambiguous_flags(self):
        with (patch.object(vps, "dispatch") as dispatch, patch.object(vps, "lock", return_value=True),
              patch.object(vps.os, "umask"), patch.object(vps.os, "O_DIRECTORY", 0, create=True),
              patch.object(vps.os, "open", return_value=42), patch.object(vps.os, "close")):
            for args in (["--offline", "--ipv4"], ["--ipv6", "--offline"], ["--offline", "--browser", "--ipv6"]):
                vps.main(["identity", *args])
                dispatch.assert_called_once_with("identity", args, 42, False)
                dispatch.reset_mock()
            for args in (["--offline", "--ipv4", "--ipv6"], ["--offline", "--offline"],
                         ["--ipv4", "--ipv4"], ["--offline", "--unknown"]):
                with self.subTest(args=args), self.assertRaisesRegex(SystemExit, "gip identity"):
                    vps.main(["identity", *args])
                dispatch.assert_not_called()

    def test_scheduler_settings_never_reach_the_worker(self):
        for options in (["--region", "US-Los_Angeles", "--ipv4"],
                        ["--lat", "34.0522", "--lon", "-118.2437", "--gl", "US", "--ip-version", "6"]):
            self.assertEqual(vps.schedule(["7", *options]), (7, options, 20, 180))
            self.assertEqual(vps.schedule([*options, "--interval-minutes=28", "--jitter-seconds", "0"]),
                             (None, options, 28, 0))
        self.assertEqual(vps.schedule([]), (None, [], 20, 180))
        self.assertEqual(vps.schedule(["1", "--interval-minutes", "30", "--jitter-seconds", "90"]),
                         (1, [], 30, 90))
        self.assertEqual(vps.schedule(["--region", "US-Los_Angeles"], original=True).jitter_seconds, 0)

    def test_invalid_settings_are_rejected_before_start(self):
        for args in (["0"], ["7", "--region", "not-a-region"], ["--interval-minutes", "0"],
                     ["2", "--lat", "35"], ["3", "--lat", "95", "--lon", "11"],
                     ["--lat", "49.28", "--lon", "-123.12"],
                     ["--ipv4", "--ipv6"], ["--interval-minutes", "1441"], ["--jitter-seconds", "-1"],
                     ["--jitter-seconds", "3601"], ["--jitter-seconds", "2.3"], ["9" * 99]):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    vps.schedule(args)

    def test_slow_round_skips_elapsed_slots_and_zero_disables_randomness(self):
        with patch.object(vps.random, "randint") as draw:
            self.assertEqual(vps.next_slot(100, 2500, 20, 0), (3700, 0))
            draw.assert_not_called()
            draw.return_value = 180
            self.assertEqual(vps.next_slot(5, 6, 20, 180), (1385, 180))
            draw.assert_called_once_with(0, 180)

    def test_deadline_stops_only_own_child(self):
        job = MagicMock()
        job.poll.return_value = None
        job.wait.side_effect = [subprocess.TimeoutExpired("worker", 5), 0]
        with patch.object(vps, "STOP") as stop, patch.object(vps.time, "monotonic",
             side_effect=[0, 0, 10]), patch.object(vps.subprocess, "Popen") as spawn:
            stop.exists.return_value = False
            spawn.return_value.__enter__.return_value = job
            vps.supervise(["--region", "JP-Tokyo"], 10, 42)
            spawn.assert_called_once()
            job.terminate.assert_called_once()
            job.kill.assert_called_once()

    def test_random_delay_is_per_round_and_deadline_wins(self):
        starts, states = [], []
        now = [0]
        def advance(seconds):
            now[0] += seconds
        def worker(*args, **kwargs):
            starts.append(now[0])
            self.assertEqual(kwargs["env"]["REANCHOR_MANAGED"], "1")
            handle = MagicMock()
            job = handle.__enter__.return_value
            job.poll.return_value = job.returncode = 0
            advance(15)
            return handle

        with patch.object(vps, "STOP") as stop, patch.object(vps.time, "monotonic", lambda: now[0]), \
                patch.object(vps.time, "sleep", advance), patch.object(vps.subprocess, "Popen", worker), \
                patch.object(vps.random, "randint", side_effect=[35, 0, 180]) as draw:
            stop.exists.return_value = False
            vps.supervise([], 2600, 42, publish=states.append)
        self.assertEqual(starts, [0, 1235, 2435])
        self.assertEqual(draw.call_count, 3)
        self.assertEqual(now[0], 2600)
        self.assertIn("35 秒", states[1])
        self.assertIn("最后一轮", states[-1])

    def test_ongoing_job_stops_while_waiting(self):
        with patch.object(vps, "STOP") as stop, patch.object(vps.subprocess, "Popen") as spawn, \
                patch.object(vps.time, "sleep") as sleep:
            stop.exists.return_value = False
            sleep.side_effect = lambda *_: setattr(stop.exists, "return_value", True)
            job = spawn.return_value.__enter__.return_value
            job.poll.return_value = job.returncode = 0
            vps.supervise([], float("inf"), 42)
            spawn.assert_called_once()
            sleep.assert_called_once()
