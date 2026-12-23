"""Exercise in-place replacement and recovery with temporary, offline installations."""
from contextlib import ExitStack, nullcontext, redirect_stdout
from datetime import datetime, timedelta, timezone
import hashlib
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
    import vps
    import vps_source
    import vps_update as update


class EntryTest(unittest.TestCase):
    def test_privacy_notice_can_be_cancelled_before_touching_the_job(self):
        with (TemporaryDirectory() as tmp, redirect_stdout(StringIO()) as output,
              patch.object(vps, "STATE", Path(tmp)), patch.object(vps, "_update_context"),
              patch.object(vps, "lock") as lock, patch.object(output, "isatty", return_value=True),
              patch.object(vps.time, "sleep", side_effect=KeyboardInterrupt) as sleep):
            with self.assertRaises(KeyboardInterrupt):
                vps.update_pause(ROOT)
            self.assertIn("上游兼容模式将默认开启", output.getvalue())
            sleep.assert_called_once_with(5)
            lock.assert_not_called()
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_bootstrap_pins_the_helper_and_dedicated_manager(self):
        script = (ROOT / "update.sh").read_text("utf-8")
        for filename in ("gip_root.py", "vps_update.py"):
            self.assertIn(hashlib.sha256((ROOT / filename).read_bytes()).hexdigest(), script)
        python = script.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        compile(python, "embedded update", "exec")
        compile(python.split("worker = r'''", 1)[1].split("'''", 1)[0], "worker", "exec")

    def test_cli_rejects_arguments_and_manual_copies(self):
        for name in ("update", "check-update"):
            with self.assertRaises(SystemExit):
                vps.main([name, "--revision", "a"*40])
        if sys.platform != "linux":
            return
        with self.assertRaises(SystemExit), patch.object(update, "remote") as remote:
            update.command(ROOT, -1)
        remote.assert_not_called()

    def test_current_or_check_only_never_pauses(self):
        with TemporaryDirectory() as tmp, patch.object(update, "layout", return_value=Path(tmp)), \
                patch.object(update, "head", return_value="a"*40), patch.object(update, "_reject_mounts"), \
                patch.object(update, "fetch") as fetch, patch.object(update, "remote") as remote, \
                patch.object(vps, "update_pause") as pause, redirect_stdout(StringIO()):
            remote.return_value = "a"*40
            update.command(ROOT, 0)
            remote.return_value = "b"*40
            update.command(ROOT, 0, check_only=True)
            pause.assert_not_called()
            fetch.assert_not_called()
            self.assertFalse(list(Path(tmp).iterdir()))


class LiveIdentityTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(TemporaryDirectory()))
        self.state = self.home / "state"
        self.state.mkdir()
        self.sample = dict(observed=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                           family="4", exit_id="abcd0123"*2, mode="ip", source="country",
                           country="US", language="en-US", profile="win-chrome")
        self.path = self.state / vps.identity_state.FAMILIES["4"]
        vps.history.save_json(self.path, self.sample)
        self.schedule = self.home / "schedule.txt"
        self.plan = dict(version=1, args=["--dual-stack"], original=False, until="持续运行", boot="a"*64)
        when = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(timespec="seconds")
        self.schedule.write_text(f"说明。下次启动 IPv6 {when}，本次额外等待 0 秒", encoding="utf-8")
        until = self.home / "until"
        until.write_text(self.plan["until"], encoding="utf-8")
        vps.history.save_json(self.home / vps.resume.PLAN, self.plan)
        stack.enter_context(redirect_stdout(StringIO()))
        stack.enter_context(patch.multiple(vps, STATE=self.state, PLAN=self.schedule, UNTIL=until, HOME=self.home))
        stack.enter_context(patch.object(vps, "_update_context", side_effect=lambda _: nullcontext(42)))
        stack.enter_context(patch.object(vps, "_read_schedule", lambda path: path.read_text(encoding="utf-8")))
        schedule = vps.Schedule(None, self.plan["args"], 20, 0)
        stack.enter_context(patch.object(vps, "_update_settings", return_value=(schedule, None)))
        self.boot = stack.enter_context(patch.object(vps.resume, "boot", return_value=self.plan["boot"]))
        stack.enter_context(patch.object(vps.resume, "enabled", return_value=True))
        stack.enter_context(patch.object(vps, "runtime_environment"))
        stack.enter_context(patch.object(vps, "check_env"))
        self.launch = stack.enter_context(patch.object(vps, "launch", return_value=True))
        self.idle = False
        stack.enter_context(patch.object(vps, "lock", side_effect=lambda _: self.idle))
        stack.enter_context(patch.object(vps, "pending_job", side_effect=lambda _: not self.idle))
        self.stop = stack.enter_context(patch.object(vps, "stop", side_effect=self.old_stop))
        self.snapshot = stack.enter_context(patch.object(vps.identity_state, "snapshot", wraps=vps.identity_state.snapshot))

    def old_stop(self, _):
        self.snapshot.assert_called_once_with(self.state, dual=True)
        vps.identity_state.clear(self.state)
        self.idle = True

    def test_only_the_live_pause_result_can_carry_observations(self):
        saved = []
        plan = vps.update_pause(ROOT, save=saved.append)
        self.stop.assert_called_once()
        self.assertFalse(self.path.exists())
        self.assertEqual(saved, [plan])
        self.assertNotIn(self.sample["exit_id"], json.dumps(plan))
        self.assertTrue(vps.update_resume(ROOT, 41, plan))
        records = self.launch.call_args.kwargs["live_identities"]
        self.assertEqual(records, {self.path.name: self.sample})
        # Even a plan with injected extra fields cannot restore observations.
        disk_plan = dict(plan, identities=records)
        self.assertTrue(vps.update_resume(ROOT, 41, disk_plan))
        self.assertIsNone(self.launch.call_args.kwargs["live_identities"])
        self.boot.return_value = "b"*64
        self.assertTrue(vps.update_resume(ROOT, 41, plan))
        self.assertIsNone(self.launch.call_args.kwargs["live_identities"])

    def test_slot_change_during_snapshot_does_not_stop_the_task(self):
        self.snapshot.side_effect = lambda *a, **kw: self.schedule.write_text("说明。IPv6 本轮执行中", encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "轮次已变化"):
            vps.update_pause(ROOT)
        self.stop.assert_not_called()
        self.launch.assert_not_called()


@unittest.skipUnless(sys.platform == "linux", "Linux directory and permission checks")
class TransactionTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        parent = Path(stack.enter_context(TemporaryDirectory())).resolve()
        stack.enter_context(patch.dict(os.environ, HOME=str(parent)))
        stack.enter_context(redirect_stdout(StringIO()))
        stack.enter_context(patch.dict(sys.modules, vps=vps, vps_source=vps_source))
        self.base = parent / "google-ip"
        self.home = self.base / update.RUNTIME
        self.work = self.home / "tmp/gip-update"
        self.stage = self.work / "release"
        for folder in (self.base, self.home, self.home / "tmp", self.work, self.stage):
            folder.mkdir(mode=0o700)
        for folder, version in ((self.base, "old"), (self.stage, "new")):
            (folder / ".git").mkdir()
            (folder / ".git/HEAD").write_text(version)
            (folder / "common").write_text(version)
            (folder / version).write_text(version)
        (self.home / "state").mkdir()
        (self.home / "state/history").write_text("preserve")
        (self.home / ".owner").write_text(vps.MARKER)
        self.old = vps_source._inventory(self.base, self.home)
        (self.home / "checkout.json").write_text(json.dumps(self.old))
        self.plan = {"example": "private-sample"}
        self.pause = stack.enter_context(patch.object(vps, "update_pause", return_value=self.plan))
        self.resume = stack.enter_context(patch.object(vps, "update_resume", return_value=True))
        self.check = stack.enter_context(patch.object(update, "_preflight"))
        stack.enter_context(patch.object(update, "head", return_value="b"*40))

    def verify(self, version):
        self.assertEqual((self.base / "common").read_text(), version)
        self.assertEqual((self.base / ".git/HEAD").read_text(), version)
        self.assertTrue((self.base / version).exists())
        self.assertEqual((self.home / "state/history").read_text(), "preserve")
        self.assertTrue(vps_source.cleanup_plan(self.base, self.home))
        self.assertFalse((self.work / "transaction.json").exists())

    def test_switch_keeps_directory_inode_and_refreshes_uninstall_inventory(self):
        inode = self.base.stat().st_ino
        update.apply(self.base, 42, self.work)
        self.verify("new")
        self.assertEqual(self.base.stat().st_ino, inode)
        self.resume.assert_called_once_with(self.base, 42, self.plan)

    def test_post_switch_failure_rolls_back_then_resumes(self):
        self.check.side_effect = [None, OSError()]
        with self.assertRaises(OSError):
            update.apply(self.base, 42, self.work)
        self.verify("old")
        self.resume.assert_called_once_with(self.base, 42, self.plan)

    def test_manual_off_survives_version_replacement(self):
        state = self.home / "state"
        vps.gip_compat.configure(state, "off")
        update.apply(self.base, 42, self.work)
        self.verify("new")
        with patch.dict(os.environ, GIP_COMPAT_DEFAULT="1"):
            self.assertIsNone(vps.gip_compat.worker_generation(state, self.fail))
        self.assertFalse(vps.gip_compat.update_notice(state))
        self.resume.assert_called_once_with(self.base, 42, self.plan)

    def test_interrupted_swap_restores_original_on_retry_without_stale_restart(self):
        real = update._move
        def fail(source, dest):
            if source == self.work / "next/common":
                raise OSError
            real(source, dest)
        with patch.object(update, "_move", side_effect=fail), patch.object(update, "_restore", side_effect=OSError):
            with self.assertRaises(OSError):
                update.apply(self.base, 42, self.work)
        self.assertNotIn("private-sample", (self.work / "transaction.json").read_text())
        update.apply(self.base, 42, self.work)
        self.verify("old")
        self.resume.assert_not_called()

    def test_user_files_are_never_claimed(self):
        extra = self.base / "user-file"
        extra.write_text("user")
        with self.assertRaises(SystemExit):
            update.apply(self.base, 42, self.work)
        self.assertEqual(extra.read_text(), "user")
        self.pause.assert_not_called()
        self.resume.assert_not_called()
