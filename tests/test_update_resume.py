"""Offline regression checks for the running job hand-off during managed updates."""
from contextlib import ExitStack, nullcontext, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import vps
    import vps_memory
    import vps_resume as resume


def stamp(seconds):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="seconds")


class UpdateResumeTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(TemporaryDirectory()))
        self.state = self.home / "state"
        self.state.mkdir()
        self.halted = self.home / "halted"
        self.stop = self.home / "stop"
        self.until = self.home / "until"
        self.schedule = self.home / "schedule.txt"
        self.settings = self.home / resume.PLAN
        stack.enter_context(patch.multiple(vps, HOME=self.home, STATE=self.state, HALTED=self.halted,
                                          STOP=self.stop, UNTIL=self.until, PLAN=self.schedule))
        stack.enter_context(patch.dict(os.environ, {}, clear=True))
        stack.enter_context(patch.object(resume, "boot", return_value="a" * 64))
        self.plan = dict(version=1, args=["14", "--dual-stack", "--expect-country", "US",
                                         "--share-coordinates"], original=False, boot="a" * 64, until=stamp(600))
        self.slot = f"下次启动 IPv6 {stamp(90)}，本次额外等待 92 秒"

    def test_legacy_deadline_is_timezone_aware_and_never_starts_a_new_period(self):
        date = (datetime.now(timezone.utc) + timedelta(days=8)).date().isoformat()
        for suffix in ("T06:55:30Z", "T06:55:30+00:00", "T14:55:30+08:00"):
            end, days = resume.explicit_deadline(date + suffix)
            self.assertEqual(end, date + "T06:55:30+00:00")
            self.assertIn(int(days), (8, 9))
        for bad in (date, date + "T12:00:00", date + "T12:00:00+00:60",
                    "2000-01-01T00:00:00Z", "持续运行", date + "T12:00:00+24:00"):
            with self.assertRaises(ValueError):
                resume.explicit_deadline(bad)

    @unittest.skipUnless(sys.platform == "linux", "requires Linux private files")
    def test_archived_job_is_separate_from_boot_and_cannot_override_expiry(self):
        last = self.home / resume.LAST
        data = dict(self.plan, manual=True, slot=self.slot)
        vps.history.save_json(last, data)
        self.assertEqual(resume.last(self.home), data)
        with patch.object(resume, "enabled", return_value=True), patch.object(resume, "boot", return_value="b"*64):
            self.assertIsNone(resume.candidate(self.home))
        self.halted.touch()
        with patch.object(resume, "installation", return_value="user"), patch.object(vps, "launch") as launch, \
                patch.object(vps, "pending_job", return_value=False):
            with self.assertRaises(SystemExit):
                vps.manual_resume(["--until", stamp(7000), "--dual-stack"], 42, 12)
            vps.history.save_json(last, dict(data, until=stamp(-2)))
            with self.assertRaises(SystemExit):
                vps.manual_resume([], 42, 12)
            self.assertFalse(last.exists())
            launch.assert_not_called()

    def test_waiting_last_round_and_unknown_formats(self):
        self.assertEqual(resume.update_slot(self.slot, self.plan["until"], True, 180)[0], "6")
        self.assertEqual(resume.update_slot("已完成最后一轮，等待计划结束",
                                           self.plan["until"], True, 180), ("4", None))
        self.assertIsNone(resume.update_slot("IPv4 本轮执行中", "持续运行", True, 180))
        for text, dual in ((self.slot, False), (self.slot.replace("92 秒", "181 秒"), True),
                           ("已完成最后一轮，等待计划结束", True), ("下次启动", False)):
            with self.subTest(text=text), self.assertRaises(ValueError):
                resume.update_slot(text, "持续运行", dual, 180)

    def test_preserve_family_slot_and_failure_stop_after_update(self):
        schedule = []
        now = [0]
        def sleep(t):
            now[0] += t
        def run(options, *args):
            schedule.append((now[0], options))
            return 75

        vps.history.begin_job(self.state, True)
        vps.history.health(self.state, "线路未通", family="4")
        started, published = Mock(), Mock()
        with patch.object(vps.time, "monotonic", lambda: now[0]), patch.object(vps.time, "time", return_value=200), \
                patch.object(vps.time, "sleep", sleep), patch.object(vps, "run_child", run), \
                patch.object(vps_memory, "available_mib", return_value=512), redirect_stderr(StringIO()):
            vps.supervise(["--dual-stack"], 90, 42, publish=published, on_start=started,
                          handoff=(self.slot, "6", 235))
        started.assert_called_once()
        self.assertEqual(published.call_args_list[0].args[0], self.slot)
        self.assertEqual(schedule, [(35, ["--ipv6"])])
        self.assertIn("IPv4 和 IPv6", self.halted.read_text(encoding="utf-8"))

    def test_no_extra_round_when_deadline_wins(self):
        for when in (None, 220):
            clock = [0]
            def sleep(t):
                clock[0] += t
            with patch.object(vps.time, "monotonic", lambda: clock[0]), patch.object(vps.time, "time", return_value=200), \
                    patch.object(vps.time, "sleep", sleep), patch.object(vps, "run_child") as run:
                vps.supervise([], 10, 42, publish=Mock(), on_start=Mock(), handoff=(self.slot, "4", when))
            run.assert_not_called()
            self.assertEqual(clock[0], 10)

    @unittest.skipUnless(sys.platform == "linux", "requires Linux private files")
    def test_managed_install_without_timer_saves_config_but_cannot_boot(self):
        args = ["--dual-stack"]
        with patch.object(resume, "installation", return_value="user"), patch.object(resume, "timer", return_value=False):
            payload = resume.prepare(self.home, args, False, "持续运行")
            self.assertEqual(json.loads(payload)["args"], args)
            self.settings.write_text(payload, encoding="utf-8")
            self.settings.chmod(0o600)
            self.assertIsNone(resume.candidate(self.home))

    def job(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(vps, "_update_context", side_effect=lambda _: nullcontext(42)))
        stack.enter_context(patch.object(vps, "lock", return_value=False))
        stack.enter_context(patch.object(vps, "pending_job", return_value=True))
        self.stop_job = stack.enter_context(patch.object(vps, "stop"))
        (self.home / ".ready").touch()
        self.until.write_text(self.plan["until"], encoding="utf-8")
        self.schedule.write_text("说明。" + self.slot, encoding="utf-8")
        vps.history.save_json(self.settings, self.plan)

    @unittest.skipUnless(sys.platform == "linux", "requires Linux private files")
    def test_pause_only_after_journal_is_saved_and_wait_has_started(self):
        self.job()
        order = []
        def stop(active):
            self.assertEqual(active, 42)
            order.append("stop")
            vps.pending_job.return_value = False
        def save(plan):
            self.assertEqual(plan, dict(self.plan, slot=self.slot))
            order.append("save")
        self.stop_job.side_effect = stop
        self.schedule.write_text("说明。IPv4 本轮执行中", encoding="utf-8")
        def sleep(_):
            self.schedule.write_text("说明。" + self.slot, encoding="utf-8")
        with patch.object(vps.time, "sleep", sleep), redirect_stdout(StringIO()):
            captured = vps.update_pause(self.home, save=save)
        self.assertEqual(captured["until"], self.plan["until"])
        self.assertEqual(order, ["save", "stop"])

    @unittest.skipUnless(sys.platform == "linux", "requires Linux private files")
    def test_protection_during_handoff_cancels_the_saved_plan(self):
        self.job()
        self.stop_job.side_effect = lambda _: self.halted.touch()
        saved = []
        self.assertIsNone(vps.update_pause(self.home, save=saved.append))
        self.assertEqual(saved, [dict(self.plan, slot=self.slot), None])
        vps.lock.return_value = True
        vps.pending_job.return_value = False
        self.assertFalse(vps.update_resume(self.home, 41, saved[0]))

    @unittest.skipUnless(sys.platform == "linux", "requires Linux private files")
    def test_unusable_settings_do_not_interrupt_an_existing_job_or_leak(self):
        self.job()
        with self.assertRaises(OSError):
            vps.update_pause(self.home, save=Mock(side_effect=OSError))
        for payload in (dict(self.plan, args=["--expect-ip", "private-bad-address"]), {},
                        dict(self.plan, until="持续运行"), dict(self.plan, boot="b"*64)):
            vps.history.save_json(self.settings, payload)
            with self.assertRaises(SystemExit) as error, redirect_stderr(StringIO()) as err, redirect_stdout(StringIO()) as out:
                vps.update_pause(self.home)
            self.assertNotIn("private-bad-address", str(error.exception) + err.getvalue() + out.getvalue())
        self.stop_job.assert_not_called()

    @unittest.skipUnless(sys.platform == "linux", "requires Linux private files")
    def test_stopped_expired_and_concurrent_jobs_never_start(self):
        self.job()
        with patch.object(vps, "launch") as launch, redirect_stdout(StringIO()):
            self.assertFalse(vps.update_resume(self.home, 40, self.plan))
            vps.lock.return_value = True
            self.assertIsNone(vps.update_pause(self.home))
            self.assertFalse(vps.update_resume(self.home, 40, self.plan))
            vps.pending_job.return_value = False
            self.assertFalse(vps.update_resume(self.home, 40, dict(self.plan, until=stamp(-1))))
            self.stop.touch()
            self.assertFalse(vps.update_resume(self.home, 40, self.plan))
            launch.assert_not_called()
