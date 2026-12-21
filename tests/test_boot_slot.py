"""Dual-stack cold-start scheduling, with no external requests or real waits."""
from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import vps_resume as resume


class BootSlotTest(unittest.TestCase):
    now = 1_800_000_000
    previous = {"4": {"phase": "线路未通"}}

    def wait(self, seconds):
        target = datetime.fromtimestamp(self.now + seconds, timezone.utc).isoformat()
        return f"下次启动 IPv6 {target}，本次额外等待 45 秒"

    def test_keep_published_family_and_time_even_if_missed(self):
        for seconds in (800, 0, -35_000):
            with self.subTest(seconds=seconds):
                entry = self.wait(seconds)
                saved = resume.boot_slot(entry, "持续运行", 20, 180, self.previous, self.now)
                self.assertEqual(saved, (entry, "6", self.now + seconds))
        text = "已完成最后一轮，等待计划结束"
        until = datetime.fromtimestamp(self.now + 500, timezone.utc).isoformat()
        self.assertEqual(resume.boot_slot(text, until, 20, 180, self.previous, self.now),
                         (text, "4", None))

    def test_no_replay_for_interrupted_turn_and_no_rotation_for_memory_wait(self):
        for current, phase, expected in (("4", "开始", "6"), ("6", "部分完成", "4"),
                                        ("6", "资源等待", "6"), ("4", "跳转暂缓", "6")):
            with self.subTest(current=current, phase=phase):
                routes = {current: {"phase": phase}}
                saved = resume.boot_slot(f"IPv{current} 本轮执行中", "持续运行", 20, 180, routes, self.now)
                self.assertEqual(saved[1:], (expected, self.now))
                self.assertEqual(resume.update_slot(saved[0], "持续运行", True, 180), saved[1:])

    def test_invalid_progress_does_not_fall_back_to_ipv4(self):
        both = {"4": {"phase": "线路未通"}, "6": {"phase": "线路未通"}}
        for entry, rows in ((self.wait(2500), self.previous), (self.wait(0), both),
                            (self.wait(0), {}), ("本轮执行中", self.previous),
                            ("IPv4 本轮执行中", {"4": {"phase": "失败"}}),
                            ("已完成最后一轮，等待计划结束", self.previous),
                            (self.wait(0).replace("45 秒", "200 秒"), self.previous)):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                resume.boot_slot(entry, "持续运行", 20, 180, rows, self.now)
