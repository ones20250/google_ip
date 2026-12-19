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
    def test_keeps_original_options(self):
        for options in (["--region", "JP-Tokyo", "--ipv4"],
                        ["--lat", "47", "--lon", "-122", "--ip-version", "6"]):
            self.assertEqual(vps.schedule(["7", *options]), (7, options))

    def test_invalid_trials_are_rejected_before_start(self):
        for args in (["0", "--region", "JP-Tokyo"], ["7", "--region", "not-a-region"],
                     ["2", "--lat", "35"], ["3", "--lat", "95", "--lon", "11"],
                     ["7", "--region", "JP-Tokyo", "--ipv4", "--ipv6"]):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    vps.schedule(args)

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

    def test_completed_round_waits_for_next_slot_and_expires(self):
        with patch.object(vps, "STOP") as stop, patch.object(vps.time, "monotonic",
             side_effect=[0, 0, 3, 1200, 1200, 1200, 1203, 1300, 1300]), \
                patch.object(vps.subprocess, "Popen") as spawn:
            stop.exists.return_value = False
            job = spawn.return_value.__enter__.return_value
            job.poll.return_value = job.returncode = 0
            vps.supervise([], 1300, 42)
            self.assertEqual(spawn.call_count, 2)
            job.terminate.assert_not_called()
