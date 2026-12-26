"""Exercise menu choices without installing packages or contacting any service."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import call, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import vps_menu


BASE = Path("test project")
REGIONS = '{"regions":[{"code":"US-Los_Angeles"}]}'


def command(*args):
    return call(["bash", str(BASE / "vps.sh"), *args], check=False)


def private_command(*args):
    return call(["bash", str(BASE / "vps.sh"), "--private"], input=json.dumps(args),
                text=True, check=False)


class MenuTest(unittest.TestCase):
    def test_managed_uninstall_only_signals_after_confirmation_and_success(self):
        with patch.dict("os.environ", GIP_ROOT_MENU="1"):
            for answers in (("0",), (EOFError,), ("9", "0", "0")):
                self.assertEqual(self.interact(*answers), [])
            self.assertEqual(self.interact("9", "9", "0", status=1), [command("uninstall")])
            with self.assertRaises(SystemExit) as result:
                self.interact("9", "9")
            self.assertEqual(result.exception.code, 79)

    def interact(self, *answers, ready=False, status=0):
        output = StringIO()
        with redirect_stdout(output), patch("builtins.input", side_effect=answers) as prompt, \
                patch.object(Path, "read_text", return_value=REGIONS), \
                patch.object(Path, "is_file", return_value=ready), \
                patch.object(vps_menu.subprocess, "run") as run:
            run.return_value.returncode = status
            vps_menu.menu(BASE)
        self.output = output.getvalue()
        self.prompts = [item.args[0] for item in prompt.call_args_list]
        return run.call_args_list

    def test_entering_and_leaving_runs_nothing(self):
        for answer in ("0", EOFError, KeyboardInterrupt):
            with self.subTest(answer=answer):
                self.assertEqual(self.interact(answer), [])

    def test_shortcuts_forward_only_the_selected_commands(self):
        self.assertEqual(self.interact("1", "4", "5", "6", "7", "8", "10", "11", "0"), [
            command("exits"), command("status"), command("logs"), command("history"),
            command("stop"), command("install", "--browser"), command("identity"), command("report"),
        ])

    def test_update_checks_and_confirmation_do_not_stop_or_uninstall(self):
        for managed in ("0", "1"):
            with patch.dict("os.environ", GIP_ROOT_MENU=managed):
                self.assertEqual(self.interact("18", "19", "0", "4", "0"),
                                 [command("check-update"), command("status")])
                self.assertEqual(self.interact("19", "1"), [command("update")])
                self.assertIn("原截止时间不变", self.output)
                self.assertEqual(self.interact("19", "1", "0", status=1), [command("update")])

    def test_autostart_shows_status_before_each_explicit_change(self):
        for managed in ("0", "1"):
            with self.subTest(managed=managed), patch.dict("os.environ", GIP_ROOT_MENU=managed):
                self.assertEqual(self.interact("17", "2", "17", "1", "4", "0"), [
                    command("autostart"), command("autostart", "off"),
                    command("autostart"), command("autostart", "on"), command("status"),
                ])
                for text in ("17  开机自启", "默认开启", "随机等待 1–3 分钟", "手动启动",
                             "手动停止", "保护停止", "已到期"):
                    self.assertIn(text, self.output)

    def test_autostart_never_changes_on_cancel_or_failed_query(self):
        for reply in ("0", "", EOFError, KeyboardInterrupt):
            with self.subTest(reply=reply):
                self.assertEqual(self.interact("17", reply, "0"), [command("autostart")])
        self.assertEqual(self.interact("17", "3", "０", "0", "0"), [command("autostart")])
        self.assertEqual(self.interact("17", "4", "0", status=1),
                         [command("autostart"), command("status")])
        self.assertIn("退出码 1", self.output)

    def test_compat_menu_discloses_settings_before_changing_a_running_job(self):
        for managed in ("0", "1"):
            with self.subTest(managed=managed), patch.dict("os.environ", GIP_ROOT_MENU=managed):
                self.assertEqual(self.interact("23", "1", "23", "2", "4", "0"), [
                    command("compat"), command("compat", "on"),
                    command("compat"), command("compat", "off"), command("status"),
                ])
                self.assertIn("23  上游兼容模式", self.output)
                self.assertIn("同意上述请求和本地保存", self.prompts[1])
                self.assertIn("关闭并清理 Cookie", self.prompts[1])

    def test_compat_never_changes_on_cancel_or_failed_query(self):
        for reply in ("0", "", "3", "１", EOFError, KeyboardInterrupt):
            with self.subTest(reply=reply):
                self.assertEqual(self.interact("23", reply, "0"), [command("compat")])
        self.assertEqual(self.interact("23", "4", "0", status=1),
                         [command("compat"), command("status")])

    def test_manual_resume_and_clear_require_confirmation(self):
        self.assertEqual(self.interact("20", "", "0"), [command("status")])
        self.assertEqual(self.interact("20", "1", "0"), [command("status"), command("resume")])
        self.assertIn("坐标授权", self.output)
        self.assertEqual(self.interact("20", "2", "", "0"), [command("status")])
        self.assertEqual(self.interact("20", "2", "2", "0"), [command("status"), command("resume", "--forget")])
        self.assertEqual(self.interact("20", "0", status=1), [command("status")])

    def test_background_confirmation_explains_private_resume_settings(self):
        for choice in ("3", "12"):
            with self.subTest(choice=choice):
                self.assertEqual(self.interact(choice, "", "", "", "0", "0"), [])
                self.assertIn("手动坐标", self.output)
                self.assertIn("本机私有文件", self.output)

    def test_offline_reports_need_no_prompts_or_browser_in_either_menu(self):
        for managed in ("0", "1"):
            with patch.dict("os.environ", GIP_ROOT_MENU=managed):
                for ready in (False, True):
                    with self.subTest(managed=managed, ready=ready):
                        self.assertEqual(self.interact("15", "16", "4", "0", ready=ready), [
                            command("keywords"), command("quality"), command("status"),
                        ])
                        self.assertEqual(self.prompts, ["请选择 > "] * 4)
        for label in ("15  查看词库状态（离线）", "16  查看运行质量（离线）",
                      "后台运行时可直接选 10、11、15、16", "gip keywords US"):
            self.assertIn(label, self.output)

    def test_identity_discloses_network_and_offline_option_before_selection(self):
        self.assertEqual(self.interact("0"), [])
        for label in ("10  HTTP 核对当前出口与运行环境（联网）", "13  HTTP 和 Chromium 联合自检（联网）",
                      "ipify", "ipwho.is", "gip identity --offline", "3、10、12 不启动浏览器",
                      "后台运行时可直接选 10", "2、8、13、14、22 仅在后台停止时可用"):
            self.assertIn(label, self.output)

    def test_local_diagnostics_and_google_check_are_separate(self):
        self.assertEqual(self.interact("21", "22", "0", "0"), [command("diagnose")])
        self.assertEqual(self.interact("22", "1", "22", "2", "0"),
                         [command("check-google", "--ipv4"), command("check-google", "--ipv6")])

    def test_dual_search_check_is_explicit_and_takes_no_private_arguments(self):
        self.assertEqual(self.interact("24", "0", "24", "us", "0"), [command("check-search", "US")])
        self.assertIn("各搜索一次 weather", self.output)
        self.assertEqual(self.interact("25", "us", "26", "0"), [command("check-search", "US", "--compat")])
        self.assertIn("独立 Chromium 未安装", self.output)
        self.assertEqual(self.interact("26", "US", "0", ready=True), [command("check-search", "US", "--browser")])
        self.assertIn("默认出口搜索一次", self.output)

    def test_browser_identity_needs_explicit_choice_and_installed_browser(self):
        self.assertEqual(self.interact("13", "10", "0"), [command("identity")])
        self.assertIn("请先选菜单 8", self.output)
        for status in (3, 4):
            for choice, options in (("10", ()), ("13", ("--browser",))):
                with self.subTest(status=status, choice=choice):
                    self.assertEqual(self.interact(choice, "0", ready=True, status=status),
                                     [command("identity", *options)])
                    self.assertIn("检查不会更改系统或后台任务", self.output)
                    self.assertNotIn("命令退出码", self.output)

    def test_browser_changes_take_effect_without_reopening_the_menu(self):
        with patch.object(vps_menu, "_browser_ready", side_effect=[False, True, False]):
            self.assertEqual(self.interact("13", "8", "13", "10", "14", "14", "13", "10", "0"), [
                command("install", "--browser"), command("identity", "--browser"), command("identity"),
                command("browser-uninstall"), command("identity"),
            ])

    def test_probe_by_number_or_code_without_browser(self):
        self.assertEqual(self.interact("2", "3", "99", "1", "2", "3", "us-los_angeles", "0"), [
            command("probe", "--region", "US-Los_Angeles"),
            command("probe", "--region", "US-Los_Angeles"),
        ])
        self.assertIn("当前使用轻量模式", self.output)

    def test_default_uses_auto_location_only_after_selecting_probe(self):
        self.assertEqual(self.interact("2", "", "0"), [command("probe", "--auto-location")])
        for warning in ("ipify", "ipwho.is", "城市级估计"):
            self.assertIn(warning, self.output)

    def test_expectation_is_optional_for_auto_mode_and_not_reused(self):
        self.assertEqual(self.interact("2", "4", "USA", "ＵＳ", "us", "2", "", "0"), [
            command("probe", "--auto-location", "--expect-country", "US"),
            command("probe", "--auto-location"),
        ])
        self.assertEqual(self.interact("3", "4", "ca", "", "", "1", "0"), [
            command("start", "--auto-location", "--expect-country", "CA"),
        ])
        self.assertIn("期望国家 CA", self.prompts[-2])
        self.assertEqual(self.interact("3", "4", "0", "0"), [])

    def test_coordinates_must_be_finite_in_range_and_country_required(self):
        actions = self.interact("2", "2", "oops", "nan", "-91", "34.0522", "inf", "181",
                                "-118.2437", "12", "USA", "us", "2", "2", "-90", "180", "", "au", "0")
        self.assertEqual(actions, [
            private_command("probe", "--lat", "34.0522", "--lon", "-118.2437", "--gl", "US"),
            private_command("probe", "--lat", "-90.0", "--lon", "180.0", "--gl", "AU"),
        ])

    def test_manual_country_does_not_default_across_borders_or_echo_coordinates(self):
        coords = ("49.28", "-123.12")
        self.assertEqual(self.interact("2", "2", *coords, "", "0", "0"), [])
        self.assertEqual(self.interact("2", "2", *coords, "", "ＣＡ", "ca", "2", "1", "0", ready=True), [
            private_command("probe", "--lat", coords[0], "--lon", coords[1], "--gl", "CA", "--browser"),
        ])
        self.assertIn("手动坐标（CA）", self.prompts[-2])
        for coord in coords:
            self.assertNotIn(coord, self.output + "".join(self.prompts))

    def test_start_defaults_to_continuous_lightweight_even_if_browser_ready(self):
        self.assertEqual(self.interact("3", "", "", "", "", "1", "0", ready=True), [
            command("start", "--auto-location"),
        ])
        self.assertIn("自动搜索", self.output)
        self.assertIn("0–180 秒", self.output)
        self.assertIn("系统默认出口", self.output)
        self.assertIn("仅用轻量 HTTP，不启动浏览器", self.output)
        self.assertNotIn("选择模式 > ", self.prompts)

    def test_old_background_browser_choices_cannot_confirm_coordinate_sharing(self):
        for mode in ("2", "3"):
            for consent in ("1", "2"):
                with self.subTest(mode=mode, consent=consent):
                    self.assertEqual(self.interact("3", "", "", "", mode, consent, "0", "0", ready=True), [])
        self.assertEqual(self.interact("3", "", "", "", "1", "2", "0", ready=True), [
            command("start", "--auto-location", "--share-coordinates"),
        ])

    def test_dual_stack_skips_browser_and_explains_rotation_before_confirmation(self):
        for ready in (False, True):
            with self.subTest(ready=ready):
                self.assertEqual(self.interact("12", "", "", "", "1", "0", ready=ready), [
                    command("start", "--dual-stack", "--auto-location"),
                ])
                self.assertNotIn("选择模式 > ", self.prompts)
                self.assertIn("双栈", self.prompts[-2])
                for label in ("IPv4", "IPv6", "40–46 分钟", "跳过", "受限", "停止"):
                    self.assertIn(label, self.output)

    def test_dual_stack_custom_schedule_and_country_do_not_change_normal_start(self):
        actions = self.interact("12", "4", "ca", "7", "2", "30", "0", "1",
                                "3", "", "", "", "1", "1", "0", ready=True)
        self.assertEqual(actions, [
            command("start", "7", "--dual-stack", "--interval-minutes", "30", "--jitter-seconds", "0",
                    "--auto-location", "--expect-country", "CA"),
            command("start", "--auto-location"),
        ])

    def test_dual_stack_keeps_coordinates_private_and_asks_each_time(self):
        coords = ("49.28", "-123.12")
        actions = self.interact("12", "2", *coords, "ca", "", "", "2",
                                "12", "3", "1", "", "", "1", "0", ready=True)
        self.assertEqual(actions, [
            private_command("start", "--dual-stack", "--lat", coords[0], "--lon", coords[1],
                            "--gl", "CA", "--share-coordinates"),
            command("start", "--dual-stack", "--region", "US-Los_Angeles"),
        ])
        for coord in coords:
            self.assertNotIn(coord, self.output + "".join(self.prompts))

    def test_custom_schedule_defaults_and_bounds(self):
        for days, interval, jitter, expected in [
                ("", "", "", ["--interval-minutes", "20", "--jitter-seconds", "180"]),
                ("7", "1", "0", ["7", "--interval-minutes", "1", "--jitter-seconds", "0"]),
                ("", "1440", "3600", ["--interval-minutes", "1440", "--jitter-seconds", "3600"])]:
            with self.subTest(expected=expected):
                self.assertEqual(self.interact("3", "", days, "2", interval, jitter, "1", "0"), [
                    command("start", *expected, "--auto-location"),
                ])

    def test_oversized_or_invalid_numbers_prompt_again(self):
        huge = "9" * 5000
        actions = self.interact("3", "", huge, "2", "bad", "2", "0", "1441", huge, "30",
                                "-1", "3601", huge, "90", "1", "0")
        self.assertEqual(actions, [
            command("start", "2", "--interval-minutes", "30", "--jitter-seconds", "90", "--auto-location")
        ])

    def test_rejects_unlisted_regions_invalid_days_and_non_numeric_modes(self):
        actions = self.interact("3", "3", "--browser", "1", "-1", "00", "5", "", "--allow-location",
                                "1", "1", "0", ready=True)
        self.assertEqual(actions, [command("start", "5", "--region", "US-Los_Angeles")])

    def test_location_explicit_and_does_not_persist_across_probes(self):
        actions = self.interact("2", "2", "34.0522", "-118.2437", "US", "3", "1",
                                "2", "1", "", "0", ready=True)
        self.assertEqual(actions, [
            private_command("probe", "--lat", "34.0522", "--lon", "-118.2437", "--gl", "US",
                            "--browser", "--allow-location"),
            command("probe", "--auto-location"),
        ])
        self.assertIn("模拟选定坐标", self.output)
        self.assertIn("家庭住址", self.output)

    def test_http_coordinate_consent_is_separate_and_not_reused(self):
        self.assertEqual(self.interact("3", "", "", "", "2", "3", "", "", "", "1", "0"), [
            command("start", "--auto-location", "--share-coordinates"),
            command("start", "--auto-location"),
        ])
        self.assertIn("发送坐标", self.output)
        self.assertEqual(self.interact("2", "", "3", "2", "0", ready=True), [])

    def test_cancel_or_interrupt_before_confirmation_runs_nothing(self):
        for replies in (("2", "0"), ("2", "3", "0"), ("2", "2", ""), ("2", "2", "34", ""),
                        ("12", "0"), ("12", "", "0"), ("12", "", "", "0"), ("12", "", "", "", ""),
                        ("3", "1", "0"), ("3", "1", "", "0"),
                        ("3", "1", "", "", "", ""), ("2", "1", "2", ""),
                        ("3", "", "", "2", EOFError), ("3", "", "", "2", "30", KeyboardInterrupt),
                        ("3", "1", "7", "", "3", KeyboardInterrupt), ("2", "1", "3", EOFError)):
            with self.subTest(replies=replies):
                self.assertEqual(self.interact(*replies, "0", ready=True), [])

    def test_uninstall_needs_one_explicit_confirmation_then_exits(self):
        self.assertEqual(self.interact("9", "", "9", "1", "0"), [])
        self.assertEqual(self.interact("9", "9"), [command("uninstall")])
        self.assertIn("备份", self.output)

    def test_browser_uninstall_confirms_separately_and_keeps_root_menu(self):
        with patch.dict("os.environ", GIP_ROOT_MENU="1"):
            for answer in ("", "0", "1", "9", EOFError, KeyboardInterrupt):
                with self.subTest(answer=answer):
                    self.assertEqual(self.interact("14", answer, "0", ready=True), [])
            # An interrupted installation may leave files without the browser-ready marker.
            for ready in (False, True):
                self.assertEqual(self.interact("14", "14", "4", "0", ready=ready),
                                 [command("browser-uninstall"), command("status")])
                self.assertIn("浏览器私有运行库和缓存", self.output)
                self.assertIn("保留轻量功能、日志和历史", self.output)

    def test_failed_browser_actions_never_stop_or_uninstall_the_tool(self):
        for answers, expected in [(("8",), command("install", "--browser")),
                                  (("13",), command("identity", "--browser")),
                                  (("14", "14"), command("browser-uninstall"))]:
            with self.subTest(answers=answers):
                self.assertEqual(self.interact(*answers, "4", "0", ready=True, status=1),
                                 [expected, command("status")])
                self.assertIn("退出码 1", self.output)

    def test_failed_command_returns_to_menu(self):
        self.assertEqual(self.interact("9", "9", "4", "0", status=1),
                         [command("uninstall"), command("status")])
        self.assertIn("退出码 1", self.output)
