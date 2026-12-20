"""Offline mixed-source log examples, including pre-upgrade VPS output."""
from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import gip_logs as logs
    import vps


class LogTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        (self.home / "state").mkdir()
        (self.home / "upstream").mkdir()
        lock = (self.home / "active.lock").open("w+b")
        self.addCleanup(lock.close)
        self.fd = lock.fileno()
        self.actions = self.home / "state" / "reanchor.log"
        self.errors = self.home / "worker.log"
        self.meta = self.home / "state" / logs.BOUNDARY

    def output(self, view="", running=True, original=False):
        with redirect_stdout(StringIO()) as out:
            logs.show(self.home, self.fd if running else None, original, view)
        return out.getvalue()

    def test_vps_legacy_stop_is_older_than_active_action_even_with_clock_overlap(self):
        self.actions.write_text("[2026-12-20 11:44:32 UTC] [ERROR] prior\n"
                                "[2026-12-20 12:42:46 UTC] [EXEC ] old-map\n", encoding="utf-8")
        self.errors.write_text("2026-12-20T11:44:33.209510+00:00 IPv6 运行退出码 3，已停止\n", encoding="utf-8")
        logs.begin(self.home, self.fd, False, "update")
        with self.actions.open("a", encoding="utf-8") as action:
            action.write("[2026-12-20 12:42:46 UTC] [EXEC ] live-map\n")
        before = [p.read_bytes() for p in (self.actions, self.errors, self.meta)]
        text = self.output()
        self.assertIn("后台运行中", text)
        self.assertIn("更新续跑", text)
        self.assertIn("[历史记录] [调度] IPv6 运行退出码 3，已停止", text)
        self.assertIn("[本次任务] [运行] [EXEC ] live-map", text)
        positions = [text.index(x) for x in ("prior", "退出码", "old-map", "live-map")]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn("退出码", self.output("--current"))
        self.assertNotIn("live-map", self.output("--history"))
        self.assertIn("old-map", self.output("--history"))
        self.assertEqual(before, [p.read_bytes() for p in (self.actions, self.errors, self.meta)])

    def test_offsets_fractional_seconds_and_stable_ties(self):
        self.actions.write_bytes(b"[2026-12-20 11:44:33 UTC] a1\n[2026-12-20 11:44:33 UTC] a2\n")
        self.errors.write_bytes(b"2026-12-20T19:44:32+08:00 before\n2026-12-20T11:44:33.5Z after\n")
        text = self.output(running=False)
        self.assertIn("[2026-12-20 11:44:32 UTC]", text)
        self.assertIn("[2026-12-20 11:44:33.500000 UTC]", text)
        self.assertLess(text.index("before"), text.index("a1"))
        self.assertLess(text.index("a1"), text.index("a2"))
        self.assertLess(text.index("a2"), text.index("after"))

    def test_rotation_after_start_follows_the_file_not_the_name(self):
        self.actions.write_bytes(b"prior without newline")
        logs.begin(self.home, self.fd, False, "start")
        with self.actions.open("ab") as f:
            f.write(b"[2026-12-20 12:03:00 UTC] current-A\n")
        self.actions.replace(self.actions.with_suffix(".log.1"))
        self.actions.write_bytes(b"[2026-12-20 12:04:00 UTC] current-B\n")
        current = self.output("--current")
        self.assertNotIn("prior without newline", current)
        self.assertIn("current-A", current)
        self.assertLess(current.index("current-A"), current.index("current-B"))
        history = self.output("--history")
        self.assertNotIn("current-", history)
        self.assertIn("prior without newline", history)

    def test_reused_archive_inode_does_not_hide_new_run_or_truncated_file(self):
        self.actions.write_bytes(b"previous\n" * 20)
        archive = self.actions.with_suffix(".log.1")
        archive.write_bytes(b"older\n")
        logs.begin(self.home, self.fd, False, "start")
        # Retain the old archive's file identity, as when a new main file
        # receives the inode freed by rotation.
        recycled = self.home / "recycled"
        archive.replace(recycled)
        self.actions.replace(archive)
        recycled.write_bytes(b"active after rotation\n")
        recycled.replace(self.actions)
        self.assertIn("active after rotation", self.output("--current"))
        self.assertNotIn("active after rotation", self.output("--history"))
        self.assertIn("previous", self.output("--history"))
        logs.begin(self.home, self.fd, False, "manual")
        self.actions.write_bytes(b"short\n")
        self.assertIn("short", self.output("--current"))
        self.assertNotIn("short", self.output("--history"))

    def test_old_rotated_log_and_new_segment_are_separate(self):
        self.errors.with_suffix(".log.1").write_bytes(b"old-stop\n")
        logs.begin(self.home, self.fd, False, "manual")
        self.errors.write_bytes(b"new-supervisor\n")
        self.assertIn("new-supervisor", self.output("--current"))
        self.assertNotIn("old-stop", self.output("--current"))
        self.assertIn("old-stop", self.output("--history"))
        self.assertIn("手动恢复", self.output())

    def test_stale_missing_or_corrupt_boundary_never_guesses_current(self):
        self.actions.write_bytes(b"standalone-action\n")
        for payload in (b"broken", b'{"key":[]}', b'{"kind":["malformed"]}'):
            self.meta.write_bytes(payload)
            self.assertIn("未分组", self.output())
            for view in ("--current", "--history"):
                self.assertNotIn("standalone-action", self.output(view))
        logs.begin(self.home, self.fd, False, "start")
        with patch.object(logs, "_key", return_value=[-1, 0, 0]):
            self.assertIn("未分组", self.output())
        with patch.object(logs.gip_history, "save_json", side_effect=OSError):
            logs.begin(self.home, self.fd, False, "start")

    def test_stop_status_comes_from_active_lock_and_marker(self):
        logs.begin(self.home, self.fd, False, "start")
        self.errors.write_text("2026-12-20T11:44:33Z old-stop\n", encoding="utf-8")
        (self.home / "halted").touch()
        self.assertIn("已保护停止", self.output(running=False))
        self.assertNotIn("old-stop", self.output("--current", running=False))
        self.assertIn("历史记录", self.output(running=False))
        (self.home / "stop").touch()
        self.assertIn("正在停止", self.output())

    def test_no_timestamp_is_not_given_an_invented_time_and_rows_are_bounded(self):
        self.errors.write_bytes(b"legacy stderr\x1b[31m\xff\r\n2026-25-30T15:44:33+00:00 invalid date\n")
        self.actions.write_bytes(b"long" * 60000 + b"\n" + b"".join(
            f"[2026-12-20 11:44:{n:02d} UTC] operation{n:02d}\n".encode() for n in range(40)))
        text = self.output(running=False)
        self.assertNotIn("\x1b", text)
        self.assertIn("时间未知", text)
        self.assertIn("invalid date", text)
        self.assertIn("legacy stderr", text)
        self.assertNotIn("longlong", text)
        self.assertNotIn("operation19", text)
        self.assertEqual(text.count("operation"), logs.LINES)
        self.assertIn("operation39", text.splitlines()[-1])

    def test_upstream_and_enhanced_actions_stay_separate(self):
        logs.begin(self.home, self.fd, True, "restore")
        self.actions.write_bytes(b"enhanced\n")
        (self.home / "upstream" / "reanchor.log").write_bytes(b"upstream-action\n")
        self.assertNotIn("enhanced", self.output("--current"))
        self.assertIn("upstream-action", self.output("--current", original=True))
        self.assertNotIn("upstream-action", self.output())

    @unittest.skipUnless(sys.platform == "linux", "Linux special files")
    def test_links_and_nonregular_segments_never_read(self):
        secret = self.home / "private"
        secret.write_bytes(b"do-not-print")
        self.actions.with_suffix(".log.1").symlink_to(secret)
        os.link(secret, self.errors)
        os.mkfifo(self.actions)
        self.assertNotIn("do-not-print", self.output(running=False))

    def test_cli_filters_are_exclusive(self):
        for args in (["--current", "--history"], ["--limit", "50"], ["--current", "--current"]):
            with self.assertRaisesRegex(SystemExit, "gip logs"), patch.object(vps.os, "umask"):
                vps.main(["logs", *args])
