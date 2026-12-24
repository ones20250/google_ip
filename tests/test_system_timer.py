"""Exercise the fixed timer helper in a private directory without sudo or a real service."""
import ast
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class IsolatedProgramTest(unittest.TestCase):
    def test_helper_compiles_without_checkout_imports(self):
        module = ast.parse((ROOT / "gip_root.py").read_text(encoding="utf-8"))
        code, = [ast.literal_eval(node.value) for node in module.body if isinstance(node, ast.Assign)
                 and node.targets[0].id == "_TIMER_HELPER"]
        compile(code, "system_timer", "exec")
        self.assertNotIn("import gip_", code)
        self.assertNotIn("import vps", code)


@unittest.skipUnless(sys.platform == "linux", "requires Linux filesystem semantics")
class SystemTimerTest(unittest.TestCase):
    def test_lock_waits_only_for_a_direct_check_with_a_deadline(self):
        import fcntl
        from contextlib import ExitStack
        entry = self.base / "gip"
        entry.touch()
        with ExitStack() as stack:
            def directory():
                fd = os.open(self.base, os.O_RDONLY | os.O_DIRECTORY)
                stack.callback(os.close, fd)
                return fd
            owner, waiter = directory(), directory()
            fcntl.flock(owner, fcntl.LOCK_EX)
            with patch.object(self.manager.time, "sleep") as sleep:
                with self.assertRaises(BlockingIOError):
                    self.manager.manager_lock(waiter, "update", entry, stack)
                sleep.assert_not_called()
            for action in ("stop", "update", "uninstall"):
                with ExitStack() as running:
                    self.manager.manager_lock(owner, "check-search", entry, running)
                    with patch.object(self.manager.time, "monotonic", side_effect=[0, 39]), \
                         patch.object(self.manager.time, "sleep") as sleep:
                        with self.assertRaises(BlockingIOError):
                            self.manager.manager_lock(waiter, action, entry, stack)
                        sleep.assert_called_once()
                    def finish(_):
                        running.close()
                        fcntl.flock(owner, fcntl.LOCK_UN)
                    with patch.object(self.manager.time, "sleep", side_effect=finish):
                        self.manager.manager_lock(waiter, action, entry, stack)
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(waiter, fcntl.LOCK_UN)

    def setUp(self):
        with patch.object(sys, "path", [str(ROOT), *sys.path]):
            import gip_root
        self.manager = gip_root
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.units = self.base / "etc/systemd/system"
        self.target = self.units / "timers.target.wants"
        self.target.mkdir(parents=True)
        self.boot = self.base / "run/systemd/system"
        self.boot.mkdir(parents=True)
        self.ctl = self.base / "usr/bin/systemctl"
        self.ctl.parent.mkdir(parents=True)
        self.ctl.touch()
        self.account = SimpleNamespace(pw_uid=1001, pw_dir="/home/tester")
        self.runner = SimpleNamespace(pw_uid=997, pw_dir="/var/lib/google-ip/home")
        self.service = self.units / "gip-resume-1001.service"
        self.timer = self.service.with_suffix(".timer")
        self.link = self.target / self.timer.name
        self.calls = []

    def helper(self, action, *, dedicated=False, fail=False):
        # Map every absolute path literal into the fixture. No systemctl is executed.
        def local(path):
            return self.base / path.lstrip("/")

        def command(argv, **kwargs):
            self.assertEqual(argv[0], self.ctl)
            self.calls.append(argv[1:])
            if fail:
                raise subprocess.CalledProcessError(1, argv)

        lstat = Path.lstat

        def stat_as_root(path):
            info = list(lstat(path))
            info[4] = 0
            return os.stat_result(info)

        argv = ["-c", action, "root" if dedicated else "user"]
        old = os.umask(0o022)
        try:
            with (patch("pathlib.Path", local), patch.object(Path, "lstat", stat_as_root),
                  patch("subprocess.run", command), patch("os.geteuid", return_value=0),
                  patch("pwd.getpwnam", return_value=self.runner), patch("pwd.getpwuid", return_value=self.account),
                  patch.dict(os.environ, SUDO_UID="1001", HOME="/untrusted"),
                  patch.object(sys, "argv", argv), self.assertRaises(SystemExit) as result):
                exec(self.manager._TIMER_HELPER, {})
            return result.exception.code == 0
        finally:
            os.umask(old)

    def test_boot_timer_restores_only_eligible_jobs_using_the_account_uid(self):
        self.assertFalse(self.helper("status"))
        self.assertTrue(self.helper("install"))
        self.assertTrue(self.helper("install"))
        self.assertTrue(self.helper("status"))
        self.assertEqual(self.calls, [["daemon-reload"]])
        self.assertEqual(self.link.resolve(), self.timer)
        timer = self.timer.read_text()
        for setting in ("OnBootSec=60s", "RandomizedDelaySec=120s", "AccuracySec=1s"):
            self.assertIn(setting, timer)
        service = self.service.read_text()
        for setting in ("User=1001", "NoNewPrivileges=yes", "RemainAfterExit=yes",
                        "ExecStart=/usr/bin/python3 -I -B /home/tester/google-ip/vps.py _resume",
                        "ConditionPathExists=/home/tester/google-ip/.google-ip-vps/resume.json"):
            self.assertIn(setting, service)
        for name in ("autostart.off", "halted", "stop", ".uninstalling"):
            self.assertIn("ConditionPathExists=!/home/tester/google-ip/.google-ip-vps/" + name, service)
        self.assertTrue(self.helper("remove"))
        self.assertTrue(self.helper("remove"))
        self.assertFalse(self.helper("status"))
        self.assertEqual(self.calls[1:], [["stop", self.timer.name], ["stop", self.service.name],
                                         ["daemon-reload"]])
        self.assertEqual(list(self.units.iterdir()), [self.target])
        self.assertEqual(list(self.target.iterdir()), [])

    def test_root_ignores_sudo_uid_and_home(self):
        self.assertTrue(self.helper("install", dedicated=True))
        entry = (self.units / "gip-resume-997.service").read_text()
        self.assertIn("User=997", entry)
        self.assertIn("/var/lib/google-ip/home/google-ip/vps.py _resume", entry)
        self.assertNotIn("/home/tester", entry)
        self.assertTrue(self.helper("remove", dedicated=True))

    def test_replacement_or_override_is_never_activated_or_deleted(self):
        self.assertTrue(self.helper("install"))
        original = self.service.read_bytes()
        self.calls.clear()
        self.service.write_bytes(b"foreign")
        self.assertFalse(self.helper("remove"))
        self.assertFalse(self.helper("install"))
        self.assertFalse(self.helper("status"))
        self.assertEqual(self.service.read_bytes(), b"foreign")
        self.service.write_bytes(original)
        self.service.with_suffix(".service.d").mkdir()
        self.assertFalse(self.helper("remove"))
        self.assertEqual(self.calls, [])

    def test_links_and_shared_files_are_not_adopted(self):
        outside = self.base / "foreign"
        outside.write_bytes(b"preserve")
        self.service.symlink_to(outside)
        self.assertFalse(self.helper("install"))
        self.assertTrue(self.service.is_symlink())
        self.service.unlink()
        self.timer.hardlink_to(outside)
        self.assertFalse(self.helper("install"))
        self.assertEqual(outside.read_bytes(), b"preserve")
        self.assertEqual(self.calls, [])

    def test_reload_failure_rolls_back_and_stop_failure_preserves_entries(self):
        self.assertFalse(self.helper("install", fail=True))
        self.assertFalse(self.service.exists())
        self.assertFalse(self.timer.exists())
        self.assertFalse(os.path.lexists(self.link))
        self.assertTrue(self.helper("install"))
        self.assertFalse(self.helper("remove", fail=True))
        self.assertTrue(self.helper("status"))
        self.boot.rmdir()
        self.assertTrue(self.helper("remove"))
        self.assertFalse(self.service.exists())

    def test_rejects_unsafe_systemd_fields(self):
        for path in ("/home/a%u", "/home/a\nUser=0", "/home/../root", "/home/a$USER"):
            self.account.pw_dir = path
            self.assertFalse(self.helper("install"))
        self.assertEqual(self.calls, [])

    def test_no_systemd_or_entry_never_attempts_sudo(self):
        with (patch("os.geteuid", return_value=1001), patch.object(self.manager, "exists", return_value=False),
              patch.object(Path, "is_dir", return_value=False), patch("subprocess.run") as run):
            self.assertFalse(self.manager.system_timer("install"))
            self.assertFalse(self.manager.system_timer("status"))
            self.assertFalse(self.manager.system_timer("present"))
            self.assertTrue(self.manager.system_timer("remove"))
            run.assert_not_called()
