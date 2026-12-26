"""Exercise the Linux VPS wrapper offline with a temporary home and fake worker."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKER = """
import fcntl, json, os, sys, time
from pathlib import Path

with Path(__file__).with_name("calls.jsonl").open("a") as calls:
    fcntl.flock(calls, fcntl.LOCK_SH)
    print("offline worker ready", file=sys.stderr, flush=True)
    print(json.dumps([os.environ["REANCHOR_HOME"], sys.argv[1:]]), file=calls, flush=True)
    time.sleep(30)
"""


@unittest.skipUnless(sys.platform == "linux", "requires Linux process management")
class VpsLinuxTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="vps test ")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.project = self.home / "project"
        self.project.mkdir()
        for filename in ("vps.sh", "vps.py", "vps_children.py", "vps_source.py", "vps_menu.py",
                         "vps_launcher.py", "vps_libs.py", "identity_state.py", "identity_wire.py", "gip_history.py", "gip_http.py",
                         "gip_windows.py", "gip_logs.py", "gip_diagnostics.py", "gip_compat.py", "gip_cookies.py", "vps_memory.py",
                         "vps_resume.py", "gip_root.py", "gip_search_page.py", "gip_observations.py", "evidence_check.py"):
            shutil.copyfile(ROOT / filename, self.project / filename)
        (self.project / "regions.json").write_text('{"regions":[{"code":"JP-Tokyo"}]}')
        (self.project / "reanchor.py").write_text(WORKER)
        self.data = self.project / ".google-ip-vps"
        (self.data / "state").mkdir(parents=True)
        (self.data / ".owner").write_text("google-ip-vps-v1\n")
        (self.data / ".ready").touch()
        env = self.data / "venv"
        venv.EnvBuilder(with_pip=False, symlinks=True).create(env)
        package = next(env.glob("lib/python*/site-packages")) / "curl_cffi"
        package.mkdir()
        (package / "__init__.py").write_text("requests = None\n")
        (package / "const.py").write_text("CurlOpt = CurlIpResolve = None\n")
        self.legacy = self.home / ".ip-reanchor"
        self.legacy.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), REANCHOR_HOME=str(self.legacy))
        for name in ("HTTPS_PROXY", "ALL_PROXY", "https_proxy", "all_proxy"):
            self.env.pop(name, None)

    def cli(self, *args, success=True):
        result = subprocess.run(
            ["bash", str(self.project / "vps.sh"), *args],
            cwd=self.home, env=self.env, timeout=15,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        self.assertEqual(result.returncode == 0, success, (args, result.stdout))
        return result.stdout

    def browser_fixture(self):
        if os.geteuid() == 0:
            self.skipTest("Browser commands run under the unprivileged service account")
        (self.data / ".browser-ready").touch()
        (self.data / "browsers").mkdir()
        (self.data / "browsers/shell").write_text("fixture")
        (self.project / "identity_check.py").write_text(
            "import json, os, sys\n"
            "assert 'LD_LIBRARY_PATH' not in os.environ\n"
            "print(json.dumps([os.environ['GIP_ACTIVE'], os.environ['GIP_DUAL_ACTIVE'], sys.argv[1:]]))\n")

    def test_search_check_only_uses_a_confirmed_idle_window(self):
        import fcntl
        from datetime import datetime, timezone
        (self.project / "reanchor.py").write_text(
            "import sys,os\nassert os.environ['GIP_COMPAT_DEFAULT']=='1'\n"
            "assert sys.argv[1:]==['check-search','US']\nprint('fixture search')\n")
        args = ("check-search", "US")
        self.assertIn("fixture search", self.cli(*args))
        (self.data / "halted").touch()
        self.assertIn("保护停止", self.cli(*args, success=False))
        (self.data / "halted").unlink()
        plan = self.data / "schedule.txt"
        with (self.data / "active.lock").open("r+b") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            stream.write(b"1")
            stream.flush()
            (self.data / "until").write_text("持续运行")
            label = "IPv4 / IPv6 双栈轮流运行（仅轻量 HTTP）。"
            plan.write_text(label + "IPv4 本轮执行中")
            self.assertIn("未搜索", self.cli(*args, success=False))
            for delay in (5, 120):
                stamp = datetime.fromtimestamp(time.time() + delay, timezone.utc).isoformat(timespec="seconds")
                text = label + f"下次启动 IPv6 {stamp}，本次额外等待 16 秒"
                plan.write_text(text)
                self.assertIn("未搜索" if delay == 5 else "fixture search", self.cli(*args, success=delay > 5))
                self.assertEqual(plan.read_text(), text)
        self.assertIn("待恢复", self.cli(*args, success=False))

    def test_browser_render_skips_busy_slot_and_cleans_up_after_memory_drop(self):
        import fcntl
        from datetime import datetime, timezone
        self.browser_fixture()
        (self.project / "reanchor.py").write_text(
            "import os,sys,time\nfrom pathlib import Path\n"
            "assert sys.argv[1:] == ['check-search','US','--browser']\n"
            "scratch=Path(os.environ['TMPDIR'])\n"
            "assert scratch == Path.home() and scratch.name.startswith('search-')\n"
            "(scratch/'temporary').write_text('temporary')\n"
            "print('browser fixture',flush=True)\n"
            "if Path(__file__).with_name('slow').exists(): time.sleep(30)\n")
        (self.project / "vps_memory.py").write_text(
            "def search_room(*,browser=False): return browser\n")
        args = ("check-search", "US", "--browser")
        plan = self.data / "schedule.txt"
        with (self.data / "active.lock").open("a+b") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            stream.write(b"1")
            stream.flush()
            (self.data / "until").write_text("持续运行")
            label = "IPv4 / IPv6 双栈轮流运行（仅轻量 HTTP）。"
            plan.write_text(label + "IPv4 本轮执行中")
            self.assertIn("未搜索", self.cli(*args, success=False))
            stamp = datetime.fromtimestamp(time.time() + 120, timezone.utc).isoformat(timespec="seconds")
            text = label + f"下次启动 IPv6 {stamp}，本次额外等待 16 秒"
            plan.write_text(text)
            self.assertIn("browser fixture", self.cli(*args))
            (self.project / "slow").touch()
            self.assertIn("browser fixture", self.cli(*args, success=False))
            self.assertEqual(plan.read_text(), text)
            self.assertFalse(list((self.data / "tmp").iterdir()))
            self.assertFalse(list((self.data / "state").iterdir()))

    def test_direct_search_check_serializes_stop_without_leaving_a_marker_file(self):
        import select
        (self.project / "reanchor.py").write_text(
            "import time\nfrom pathlib import Path\n"
            "print('worker ready', flush=True)\n"
            "for _ in range(120):\n"
            "    if Path(__file__).with_name('done').exists(): break\n"
            "    time.sleep(0.1)\n"
            "else: raise SystemExit(5)\n")
        cmd = ["bash", str(self.project / "vps.sh")]
        kwargs = dict(cwd=self.home, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        history = self.data / "state" / "history.jsonl"
        history.write_text("record")
        with subprocess.Popen([*cmd, "check-search", "US"], **kwargs) as check:
            try:
                self.assertTrue(select.select([check.stdout], [], [], 8)[0])
                self.assertIn("worker ready", check.stdout.readline())
                self.assertIn("其他管理命令", self.cli("status", success=False))
                with subprocess.Popen([*cmd, "stop"], **kwargs) as stop:
                    try:
                        self.assertTrue(select.select([stop.stdout], [], [], 8)[0])
                        self.assertIn("等待独立搜索检查结束", stop.stdout.readline())
                        self.assertIsNone(stop.poll())
                    finally:
                        (self.project / "done").touch()
                    self.assertIn("已停止", stop.communicate(timeout=8)[0])
                    self.assertEqual(stop.returncode, 0)
            finally:
                (self.project / "done").touch()
            self.assertEqual(check.wait(timeout=8), 0)
        self.assertEqual(history.read_text(), "record")
        self.assertIn("后台未运行", self.cli("status"))

    def test_dual_keeps_running_during_http_identity_and_rejects_browser_commands(self):
        import fcntl
        self.browser_fixture()
        (self.data / "native").mkdir()
        (self.data / "native/unexpected").touch()  # Browser library validation would fail.
        self.env["LD_LIBRARY_PATH"] = str(self.home / "outside")
        (self.project / "vps_memory.py").write_text("RESERVE_MIB = 192\ndef available_mib(): return 450\n")
        (self.project / "reanchor.py").write_text("import os\nassert 'LD_LIBRARY_PATH' not in os.environ\n" + WORKER)
        calls = self.project / "calls.jsonl"
        try:
            self.cli("start", "--dual-stack")
            deadline = time.monotonic() + 5
            while not (calls.exists() and calls.stat().st_size):
                if time.monotonic() >= deadline:
                    self.fail(self.cli("logs"))
                time.sleep(0.05)
            self.assertEqual(json.loads(self.cli("identity")), ["1", "1", []])
            for args in (("install", "--browser"), ("browser-uninstall",), ("identity", "--browser")):
                with self.subTest(args=args):
                    self.assertIn("已有后台任务", self.cli(*args, success=False))
            self.assertEqual(json.loads(self.cli("identity", "--ipv6")), ["1", "1", ["--ipv6"]])
            for args in (("--offline", "--ipv4"), ("--ipv6", "--offline")):
                self.assertEqual(json.loads(self.cli("identity", *args)), ["1", "1", list(args)])
            self.assertIn("后台运行中", self.cli("status"))
            self.assertEqual(json.loads(calls.read_text())[1], ["run", "--ipv4"])
            with calls.open() as stream, self.assertRaises(BlockingIOError):
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertTrue((self.data / ".browser-ready").is_file())
            self.assertTrue((self.data / "native/unexpected").is_file())
        finally:
            self.cli("stop")
        self.assertEqual(json.loads(self.cli("identity", "--offline")), ["0", "0", ["--offline"]])

    def test_browser_uninstall_without_pip_keeps_http_and_history(self):
        self.browser_fixture()
        for name in ("native", "profile", "tmp"):
            (self.data / name).mkdir()
            (self.data / name / "leftover").touch()
        (self.data / "upstream").mkdir()
        for name in ("state", "upstream"):
            (self.data / name / "probe_history.jsonl").write_text(name + "\n")
        for _ in range(2):
            self.cli("browser-uninstall")
            for name in (".browser-ready", "browsers", "native", "profile", "tmp"):
                self.assertFalse((self.data / name).exists(), name)
        self.assertTrue((self.data / ".ready").is_file())
        self.assertEqual(self.cli("history").strip(), "state")
        self.assertEqual(self.cli("upstream", "history").strip(), "upstream")
        self.assertEqual(json.loads(self.cli("identity", "--offline")), ["0", "0", ["--offline"]])
        self.assertIn("gip install --browser", self.cli("identity", "--browser", success=False))
        self.assertFalse((self.data / "browsers").exists())

    def test_browser_uninstall_protects_foreign_files_links_and_broken_venv(self):
        self.browser_fixture()
        unrelated = self.data / "personal.txt"
        unrelated.write_text("keep")
        self.cli("browser-uninstall", success=False)
        self.assertEqual(unrelated.read_text(), "keep")
        unrelated.unlink()
        link = self.data / "native"
        link.symlink_to(self.legacy, target_is_directory=True)
        (self.legacy / "keep").touch()
        self.cli("browser-uninstall", success=False)
        self.assertTrue(link.is_symlink())
        self.assertTrue((self.legacy / "keep").is_file())
        link.unlink()
        (self.data / "venv/pyvenv.cfg").unlink()
        self.assertIn("无法确认项目虚拟环境", self.cli("browser-uninstall", success=False))
        self.assertTrue((self.data / ".browser-ready").is_file())
        self.assertEqual((self.data / "browsers/shell").read_text(), "fixture")

    def test_browser_arguments_require_explicit_unambiguous_commands(self):
        self.browser_fixture()
        for args in (("--browser", "--offline"), ("--ipv4", "--browser"), ("--browser", "--ipv6"),
                     ("--browser", "--offline", "--ipv4"), ("--ipv6", "--offline", "--browser")):
            self.assertEqual(json.loads(self.cli("identity", *args)), ["0", "0", list(args)])
        for args in (("identity", "--browser", "--browser"), ("identity", "--offline", "--ipv4", "--ipv6"),
                     ("identity", "--offline", "--offline"), ("identity", "--offline", "--ipv4", "--ipv4"),
                     ("install", "--light", "--browser"), ("browser-uninstall", "--force"),
                     ("uninstall", "--browser")):
            with self.subTest(args=args):
                self.cli(*args, success=False)
                self.assertTrue((self.data / ".browser-ready").is_file())

    def test_dual_deferral_releases_manager_and_stops_without_worker(self):
        (self.project / "vps_memory.py").write_text("RESERVE_MIB = 192\ndef available_mib(): return 40\n")
        try:
            self.cli("start", "--dual-stack")
            self.assertIn("资源等待", self.cli("status"))
            self.assertIn("资源等待", self.cli("report"))
            self.assertFalse((self.project / "calls.jsonl").exists())
            self.cli("start", success=False)
        finally:
            self.cli("stop")
        self.assertIn("后台未运行", self.cli("status"))
        self.cli("uninstall")
        self.assertFalse(self.data.exists())

    def test_dual_uninstall_in_resource_wait(self):
        (self.project / "vps_memory.py").write_text("RESERVE_MIB = 192\ndef available_mib(): return None\n")
        try:
            self.cli("start", "--dual-stack")
            self.assertIn("资源等待", self.cli("status"))
            self.cli("uninstall")
            self.assertFalse(self.data.exists())
        finally:
            self.cli("stop")

    def test_dual_uninstall_while_worker_active(self):
        (self.project / "vps_memory.py").write_text("RESERVE_MIB = 192\ndef available_mib(): return 450\n")
        try:
            self.cli("start", "--dual-stack", "--expect-country", "US")
            path = self.project / "calls.jsonl"
            deadline = time.monotonic() + 5
            while not (path.exists() and path.stat().st_size):
                if time.monotonic() > deadline:
                    self.fail(self.cli("logs"))
                time.sleep(0.05)
            self.assertEqual(json.loads(path.read_text())[1], ["run", "--expect-country", "US", "--ipv4"])
            self.cli("uninstall")
            self.assertFalse(self.data.exists())
        finally:
            self.cli("stop")

    def test_start_once_and_stop_worker(self):
        import fcntl
        snapshot = self.data / "state/active-identity.json"
        snapshot.write_text("stale")
        self.env["GIP_DUAL_ACTIVE"] = "1"
        (self.project / "identity_check.py").write_text(
            'import os, sys\nassert os.environ["GIP_DUAL_ACTIVE"] == "0"\n'
            'print(os.environ["GIP_ACTIVE"], sys.argv[1])\n')

        start = ("start", "7", "--region", "JP-Tokyo", "--ipv4")
        calls = self.project / "calls.jsonl"
        try:
            self.cli(*start)
            deadline = time.monotonic() + 5
            while not (calls.exists() and calls.stat().st_size):
                if time.monotonic() >= deadline:
                    self.fail("worker did not start")
                time.sleep(0.05)
            end = (self.data / "until").read_text()
            self.assertIn(end, self.cli("status"))
            self.assertFalse(snapshot.exists())
            snapshot.write_text("temporary")
            self.assertEqual(self.cli("identity", "--offline").strip(), "1 --offline")
            self.cli(*start, success=False)
            self.assertIn("offline worker ready", self.cli("logs"))
        finally:
            self.cli("stop")
        self.assertNotIn(end, self.cli("status"))
        self.assertFalse(snapshot.exists())
        self.assertEqual(self.cli("identity", "--ipv6").strip(), "0 --ipv6")
        self.assertEqual(self.cli("identity", "--offline", "--ipv4").strip(), "0 --offline")
        # The worker holds a shared lock until it exits. An orphan would block this.
        with calls.open() as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual([json.loads(line) for line in stream], [
                [str(self.data / "state"), ["run", "--region", "JP-Tokyo", "--ipv4"]]
            ])

    def test_logs_merge_old_stop_and_actions_without_touching_the_live_schedule(self):
        self.data.chmod(0o700)
        actions = self.data / "state/reanchor.log"
        errors = self.data / "worker.log"
        calls = self.project / "calls.jsonl"
        actions.write_text(
            "[2001-12-20 11:43:39 UTC] [EXEC ] [AUTO-US] prior-search HTTP 302\n"
            "[2001-12-20 12:23:57 UTC] [EXEC ] [AUTO-US] prior-maps HTTP 200\n")
        errors.write_text("2001-12-20T11:44:33.209510+00:00 IPv6 运行退出码 3，已停止\n")
        (self.project / "reanchor.py").write_text("""
import os
from datetime import datetime, timezone
from pathlib import Path
with (Path(os.environ["REANCHOR_HOME"]) / "reanchor.log").open("a") as log:
    print(f"[{datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S} UTC] [EXEC ] [AUTO-US] live-maps HTTP 200", file=log)
""" + WORKER)
        try:
            self.cli("start", "7", "--ipv4")
            deadline = time.monotonic() + 5
            while not (calls.exists() and calls.stat().st_size):
                if time.monotonic() >= deadline:
                    self.fail(self.cli("logs"))
                time.sleep(0.05)
            paths = [self.data / name for name in ("until", "schedule.txt", "active.lock")]
            paths.extend((actions, errors, calls))
            before = [p.read_bytes() for p in paths]
            merged = self.cli("logs")
            self.assertIn("后台运行中", merged)
            tokens = ("prior-search", "退出码 3", "prior-maps", "live-maps")
            positions = []
            for token in tokens:
                rows = [line for line in merged.splitlines() if token in line]
                self.assertEqual(len(rows), 1, merged)
                self.assertIn("本次任务" if token == "live-maps" else "历史", rows[0])
                positions.append(merged.index(token))
            self.assertEqual(positions, sorted(positions))
            current = self.cli("logs", "--current")
            self.assertIn("live-maps", current)
            for token in tokens[:-1]:
                self.assertNotIn(token, current)
            self.assertEqual([p.read_bytes() for p in paths], before)
            self.assertIn("后台运行中", self.cli("status"))
        finally:
            self.cli("stop")
        self.assertNotIn("live-maps", self.cli("logs", "--current"))
        self.assertNotIn("后台运行中", self.cli("logs"))

    def test_history_reads_only_managed_state(self):
        (self.legacy / "probe_history.jsonl").write_text('{"region":"legacy"}\n')
        (self.data / "state/probe_history.jsonl").write_text('{"region":"JP-Tokyo"}\n')
        self.assertEqual(self.cli("history").strip(), '{"region":"JP-Tokyo"}')

    def test_sensitive_options_absent_from_supervisor_and_worker_argv(self):
        worker = self.project / "reanchor.py"
        worker.write_text("""
import os,sys,time,json
from pathlib import Path
cmdlines = [(Path('/proc') / str(pid) / 'cmdline').read_bytes().decode()
            for pid in (os.getpid(), os.getppid())]
Path(__file__).with_name('sample').write_text(json.dumps([sys.argv[1:], cmdlines]))
time.sleep(30)
""")
        args = ["--lat", "34.0522", "--lon=-118.2437", "--gl", "US",
                "--expect-ip", "192.0.2.13", "--expect-country", "US"]
        sample = self.project / "sample"
        try:
            self.cli("start", *args)
            deadline = time.monotonic() + 5
            while not (sample.exists() and sample.stat().st_size):
                if time.monotonic() > deadline:
                    self.fail(self.cli("logs"))
                time.sleep(0.05)
            actual, lines = json.loads(sample.read_text())
            self.assertEqual(actual, ["run", *args])
            for value in ("34.0522", "-118.2437", "192.0.2.13"):
                for line in lines:
                    self.assertNotIn(value, line)
            self.assertIn("暂无可比较", self.cli("report"))
        finally:
            self.cli("stop")

    def test_menu_private_input_never_dispatches_management_actions(self):
        for payload in (["uninstall"], ["browser-uninstall"], ["upstream", "uninstall"],
                        ["setup"], ["probe", 42], []):
            result = subprocess.run(["bash", self.project / "vps.sh", "--private"],
                                    cwd=self.home, env=self.env, timeout=15, text=True,
                                    input=json.dumps(payload), capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue((self.data / ".owner").is_file())

    def test_continuous_schedule_reports_wait_and_stops_immediately(self):
        (self.project / "reanchor.py").write_text(
            "import os,sys\n"
            "assert os.environ['REANCHOR_MANAGED']=='1'\n"
            "assert sys.argv[1:]==['run', '--auto-location']\n")
        try:
            message = self.cli("start", "--interval-minutes", "25",
                               "--auto-location", "--jitter-seconds", "15")
            self.assertIn("持续运行", message)
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline:
                status = self.cli("status")
                if "下次启动" in status:
                    break
                time.sleep(0.1)
            self.assertIn("25 分钟", status)
            self.assertIn("0–15 秒", status)
            self.assertIn("下次启动", status)
        finally:
            self.cli("stop")
        self.assertIn("后台未运行", self.cli("status"))

    def test_worker_failure_does_not_loop_forever(self):
        (self.project / "reanchor.py").write_text("raise SystemExit(2)\n")
        try:
            self.cli("start")
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline and not (self.data / "halted").exists():
                time.sleep(0.1)
            self.assertIn("已保护停止", self.cli("status"))
            self.assertIn("退出码 2", self.cli("logs"))
        finally:
            self.cli("stop")

    def test_supervisor_does_not_log_exception_details(self):
        (self.project / "vps_memory.py").write_text(
            "RESERVE_MIB=192\ndef available_mib(): raise RuntimeError('private diagnostic detail')\n")
        self.cli("start", "--dual-stack", success=False)
        status = self.cli("status")
        logs = self.cli("logs")
        self.assertIn("已保护停止", status)
        self.assertIn("后台任务异常中止", logs)
        for label in ("private diagnostic detail", "Traceback", str(self.home)):
            self.assertNotIn(label, status + logs)
        self.cli("uninstall")
        self.assertFalse(self.data.exists())

    def test_interruption_preserves_history_and_requires_manual_restart(self):
        state = self.data / "state"
        health = state / "health.json"
        health.write_text(json.dumps({"dual": {"4": {"phase": "开始"}, "6": {"phase": "完成"}}}))
        health.chmod(0o600)
        record = state / "probe_history.jsonl"
        record.write_bytes(b'{"ok":true}\n')
        marker = self.data / "active.lock"
        marker.write_bytes(b"1")
        temporary = [self.data / name for name in ("stop", "until", "schedule.txt")]
        temporary.extend(state / f"active-identity{suffix}.json" for suffix in ("", "-4", "-6"))
        for path in temporary:
            path.write_text("previous")
        for action in ("quality", "report"):
            output = self.cli(action)
            self.assertIn("已停止，未完成本轮", output)
            self.assertIn("IPv6最近尝试 - 完成", output)
            self.assertTrue(all(path.exists() for path in temporary))
        for _ in range(2):
            status = self.cli("status")
            self.assertIn("上次任务异常中断", status)
            self.assertNotIn("previous", status)
            self.assertFalse(any(path.exists() for path in temporary))
        self.assertFalse((self.project / "calls.jsonl").exists())
        self.assertEqual(record.read_bytes(), b'{"ok":true}\n')
        try:
            self.cli("start")
            self.assertIn("后台运行中", self.cli("status"))
            self.assertTrue((self.data / "until").exists())
            self.cli("start", success=False)
        finally:
            self.cli("stop")
        self.assertEqual(marker.read_bytes(), b"")
        self.assertFalse(any(path.exists() for path in temporary))
        self.assertIn("已安装，后台未运行", self.cli("status"))
        self.cli("uninstall")
        self.assertFalse(self.data.exists())

    def test_interrupted_job_does_not_override_a_protective_stop(self):
        (self.data / "active.lock").write_bytes(b"1")
        (self.data / "halted").write_text("保护原因")
        self.assertIn("保护原因", self.cli("status"))
        self.cli("stop")
        self.assertIn("保护原因", self.cli("status"))
        self.assertEqual((self.data / "active.lock").read_bytes(), b"")
        self.cli("uninstall")
        self.assertFalse(self.data.exists())

    def prepare_boot(self, args=(), *, original=False, until="持续运行"):
        # Replace only the external systemd and boot evidence in this private copy.
        helper = self.project / "vps_resume.py"
        with helper.open("a") as handle:
            handle.write("""
def timer(home, action, **kwargs): return action in ('status', 'install')
def installation(home): return 'user'
def boot(): return 'b' * 64
def proxy_settings(): return {}
""")
        self.data.chmod(0o700)
        (self.data / "active.lock").write_bytes(b"1")
        plan = self.data / "resume.json"
        plan.write_text(json.dumps(dict(version=1, boot="a"*64, original=original,
                                        until=until, args=list(args))))
        plan.chmod(0o600)
        return plan

    def test_autostart_resumes_once_until_the_original_deadline(self):
        from datetime import datetime, timezone, timedelta
        end = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat(timespec="seconds")
        plan = self.prepare_boot(["1", "--interval-minutes", "32", "--jitter-seconds", "45",
                                  "--lat", "34.0522", "--lon=-118.2437", "--gl", "US"], until=end)
        self.assertIn("等待定时器", self.cli("status"))
        try:
            self.assertIn("已启动", self.cli("_resume"))
            self.assertEqual((self.data / "until").read_text(), end)
            self.assertIn("32 分钟", self.cli("status"))
            self.assertEqual(plan.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(plan.read_text())["boot"], "b"*64)
            self.assertNotIn("34.0522", self.cli("autostart") + self.cli("status") + self.cli("logs"))
            self.assertNotIn("已启动", self.cli("_resume"))
            self.assertIn("已关闭", self.cli("autostart", "off"))
            self.assertIn("后台运行中", self.cli("status"))
            self.assertIn("已开启", self.cli("autostart", "on"))
        finally:
            self.cli("stop")
        self.assertFalse(plan.exists())
        self.cli("_resume")
        self.assertIn("后台未运行", self.cli("status"))

    def prepare_dual_boot(self, text, phase="部分完成"):
        from datetime import datetime, timezone, timedelta
        end = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(timespec="seconds")
        self.prepare_boot(["1", "--dual-stack", "--expect-country", "US"], until=end)
        (self.project / "vps_memory.py").write_text("RESERVE_MIB = 192\ndef available_mib(): return 500\n")
        (self.data / "until").write_text(end)
        progress = "基础间隔 20 分钟，增强版，额外随机等待 0–180 秒，IPv4 / IPv6 双栈轮流运行（仅轻量 HTTP）。" + text
        (self.data / "schedule.txt").write_text(progress)
        health = self.data / "state" / "health.json"
        health.write_text(json.dumps({"dual": {"4": {"phase": phase, "partials": 4}}}))
        health.chmod(0o600)
        return end, progress

    def test_cold_boot_preserves_wait_across_status_and_cannot_duplicate_a_job(self):
        from datetime import datetime, timezone, timedelta
        next_at = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(timespec="seconds")
        end, progress = self.prepare_dual_boot(f"下次启动 IPv6 {next_at}，本次额外等待 20 秒")
        for cmd in ("probe", "run"):
            self.assertIn("等待开机恢复", self.cli(cmd, "--expect-country", "US", success=False))
        self.assertIn("脱敏诊断结束", self.cli("diagnose"))
        for _ in range(2):
            self.assertIn("等待定时器", self.cli("status"))
            self.assertEqual((self.data / "schedule.txt").read_text(), progress)
        try:
            stale = self.data / "state/active-identity-4.json"
            stale.write_text("old boot")
            self.assertIn("已启动", self.cli("_resume"))
            self.assertFalse(stale.exists())
            self.assertNotIn("已启动", self.cli("_resume"))
            self.assertIn("恢复运行", self.cli("logs", "--current"))
            self.assertEqual((self.data / "until").read_text(), end)
            self.assertIn("连续部分完成 4", self.cli("status"))
            self.assertEqual((self.data / "schedule.txt").read_text(), progress)
            self.assertFalse((self.project / "calls.jsonl").exists())
        finally:
            self.cli("stop")
        self.assertFalse((self.data / "resume.json").exists())

    def test_cold_boot_does_not_restart_the_interrupted_family(self):
        end, _ = self.prepare_dual_boot("IPv4 本轮执行中", phase="开始")
        calls = self.project / "calls.jsonl"
        try:
            self.assertIn("已启动", self.cli("_resume"))
            for _ in range(100):
                if calls.exists() and calls.stat().st_size:
                    break
                time.sleep(.05)
            self.assertEqual(json.loads(calls.read_text())[1], ["run", "--expect-country", "US", "--ipv6"])
            self.assertEqual((self.data / "until").read_text(), end)
            self.assertIn("上次开机期间本轮中断", self.cli("status"))
            self.assertNotIn("已启动", self.cli("_resume"))
            self.assertEqual(len(calls.read_text().splitlines()), 1)
            diagnosis = self.cli("diagnose")
            self.assertIn("IPv4 24 小时 共 1 轮  完成或部分完成 0", diagnosis)
            self.assertIn("失败或中断 1（其中开机发现中断 1）", diagnosis)
            self.assertIn("此前连续部分完成 4 轮", diagnosis)
            self.assertNotIn("开机发现中断 2", self.cli("report"))
            self.assertFalse((self.data / "state/probe_history.jsonl").exists())
            self.assertEqual(len((self.data / "state/dual_turns.jsonl").read_text().splitlines()), 1)
        finally:
            self.cli("stop")

    def test_cold_boot_must_not_adopt_stale_slots(self):
        self.prepare_dual_boot("IPv4 本轮执行中", phase="开始")
        os.utime(self.data / "schedule.txt", (1, 1))
        self.assertIn("开机恢复失败", self.cli("_resume", success=False))
        self.assertIn("已保护停止", self.cli("status"))
        self.assertFalse((self.project / "calls.jsonl").exists())
        self.assertFalse((self.data / "resume.json").exists())

    def test_private_manual_resume_preserves_config_and_does_not_grant_boot(self):
        from datetime import datetime, timezone, timedelta
        until = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(timespec="seconds")
        args = ["2", "--lat", "34.0522", "--lon=-118.2437", "--gl", "US", "--share-coordinates",
                "--expect-country", "US", "--interval-minutes", "31", "--jitter-seconds", "55"]
        active = self.prepare_boot(args, until=until)
        saved = self.data / "last-plan.json"
        try:
            self.cli("_resume")
            self.cli("stop")
            self.assertFalse(active.exists())
            self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(saved.read_text())["args"], args)
            self.assertNotIn("已启动", self.cli("_resume"))
            status = self.cli("status")
            self.assertIn("可手动恢复", status)
            self.assertIn("含坐标授权", status)
            self.assertNotIn("34.0522", status)
            self.cli("autostart", "off")
            stale = self.data / "state/active-identity-6.json"
            stale.write_text("old job")
            self.assertIn("已启动", self.cli("resume"))
            self.assertFalse(stale.exists())
            self.assertNotIn("34.0522", self.cli("status") + self.cli("logs"))
            self.assertEqual(json.loads(active.read_text())["args"], args)
            self.assertFalse(saved.exists())
            self.assertEqual((self.data / "until").read_text(), until)
            self.cli("resume", success=False)
            self.cli("stop")
            saved.chmod(0o644)
            self.cli("resume", success=False)
            saved.chmod(0o600)
            self.cli("resume", "--forget")
            self.assertFalse(saved.exists())
            self.cli("resume", success=False)
        finally:
            self.cli("stop")

    def test_stop_or_disable_during_boot_delay_cancels_the_task(self):
        plan = self.prepare_boot()
        self.cli("stop")
        self.assertFalse(plan.exists())
        self.cli("_resume")
        plan = self.prepare_boot()
        self.cli("autostart", "off")
        self.cli("_resume")
        self.cli("autostart", "on")
        self.cli("_resume")
        self.assertFalse(plan.exists())
        self.assertFalse((self.project / "calls.jsonl").exists())
        self.cli("uninstall")
        self.assertFalse(self.data.exists())

    def test_protection_invalid_permissions_same_boot_and_expiry_block_resume(self):
        for key in ("halted", "stop", "autostart.off"):
            flag = self.data / key
            flag.touch()
            self.prepare_boot()
            self.cli("_resume")
            self.assertTrue(flag.exists())
            flag.unlink()
        plan = self.prepare_boot()
        plan.chmod(0o644)
        self.cli("_resume")
        plan.chmod(0o600)
        plan.write_text(plan.read_text().replace("a"*64, "b"*64))
        self.cli("_resume")
        self.assertIn("上次任务异常中断", self.cli("status"))
        self.assertFalse(plan.exists())
        plan.write_bytes(b"{")
        self.cli("_resume")
        self.prepare_boot(["1"], until="2020-01-01T00:00:00+00:00")
        self.cli("_resume")
        self.assertFalse(plan.exists())
        self.assertFalse((self.project / "calls.jsonl").exists())
        self.assertIn("已安装，后台未运行", self.cli("status"))

    def test_protective_stop_withdraws_permission_before_next_boot(self):
        plan = self.prepare_boot()
        (self.project / "reanchor.py").write_text(
            'import os\nfrom pathlib import Path\n'
            'Path(os.environ["REANCHOR_HOME"], "active-identity.json").write_text("temporary")\n'
            'raise SystemExit(2)\n')
        self.cli("_resume")
        for _ in range(60):
            if "已保护停止" in self.cli("status"):
                break
            time.sleep(.1)
        self.assertIn("已保护停止", self.cli("status"))
        self.assertFalse(plan.exists())
        self.assertFalse((self.data / "state/active-identity.json").exists())
        self.assertIn("退出码 2", self.cli("logs"))
        self.cli("_resume")
        self.assertIn("已保护停止", self.cli("status"))

    def test_resume_refuses_linked_upstream_log(self):
        plan = self.prepare_boot(["--region", "JP-Tokyo"], original=True)
        state = self.data / "upstream"
        state.mkdir()
        target = self.home / "unrelated"
        (state / "reanchor.log").symlink_to(target)
        self.assertIn("恢复失败", self.cli("_resume", success=False))
        self.assertFalse(plan.exists())
        self.assertFalse(target.exists())

    def test_invalid_recovery_arguments_are_never_run_or_echoed(self):
        plan = self.prepare_boot(["--expect-ip", "private-corrupt-ip"])
        out = self.cli("_resume", success=False) + self.cli("status")
        self.assertNotIn("private-corrupt-ip", out)
        self.assertIn("开机恢复失败", out)
        self.assertFalse(plan.exists())
        self.assertFalse((self.project / "calls.jsonl").exists())

    def test_uninstall_preserves_other_data(self):
        unrelated = self.project / "state-backup"
        unrelated.mkdir()
        for directory in (self.legacy, unrelated):
            (directory / "keep").write_text("untouched")
        try:
            self.cli("start", "1", "--region", "JP-Tokyo")
            self.cli("uninstall")
        finally:
            self.cli("stop")
        self.cli("uninstall")
        self.assertFalse(self.data.exists())
        self.assertEqual((self.project / "reanchor.py").read_text(), WORKER)
        for directory in (self.legacy, unrelated):
            self.assertEqual((directory / "keep").read_text(), "untouched")

    def plan_writer(self, before_write=""):
        script = ("import os, sys\nsys.path.insert(0, sys.argv[1])\nimport vps\n"
                  + before_write + "\nvps.write_plan('next')\n")
        return subprocess.run([sys.executable, "-I", "-B", "-c", script, str(self.project)],
                              cwd=self.home, env=self.env, capture_output=True, text=True, timeout=15)

    def test_interrupted_plan_stays_in_managed_tmp_and_uninstalls(self):
        scratch = self.data / "tmp"
        scratch.mkdir(mode=0o700)
        plan = self.data / "schedule.txt"
        plan.write_text("previous")
        # Exit without finally blocks after writing the new plan but before publishing it.
        result = self.plan_writer("os.replace = lambda *a, **kw: os._exit(73)")
        self.assertEqual(result.returncode, 73, result.stderr)
        self.assertEqual(plan.read_text(), "previous")
        pending, = scratch.iterdir()
        self.assertEqual(pending.read_text(), "next")
        foreign = self.data / "tmp-personal"
        foreign.write_text("keep")
        self.cli("uninstall", success=False)
        self.assertEqual(foreign.read_text(), "keep")
        self.assertTrue(pending.is_file())
        foreign.unlink()
        self.cli("uninstall")
        self.assertFalse(self.data.exists())

    def test_plan_writer_rejects_replaced_or_shared_scratch(self):
        scratch = self.data / "tmp"
        scratch.symlink_to(self.legacy, target_is_directory=True)
        self.assertNotEqual(self.plan_writer().returncode, 0)
        self.assertEqual(list(self.legacy.iterdir()), [])
        scratch.unlink()
        scratch.mkdir()
        scratch.chmod(0o777)
        self.assertNotEqual(self.plan_writer().returncode, 0)
        self.assertFalse((self.data / "schedule.txt").exists())
        scratch.chmod(0o700)
        result = self.plan_writer()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.data / "schedule.txt").read_text(), "next")
        self.assertEqual(list(scratch.iterdir()), [])

    def test_uninstall_rejects_symlink_even_with_owner_marker(self):
        target = self.home / "other"
        self.data.rename(target)
        self.data.symlink_to(target, target_is_directory=True)
        self.cli("uninstall", success=False)
        self.assertTrue(self.data.is_symlink())
        self.assertEqual((target / ".owner").read_text(), "google-ip-vps-v1\n")

    def test_uninstall_rejects_unmarked_directory(self):
        (self.data / ".owner").unlink()
        self.cli("uninstall", success=False)
        self.assertTrue((self.data / "state").is_dir())

    def test_uninstall_never_creates_a_link_target(self):
        for name in ("active.lock", "stop", "worker.log"):
            link = self.data / name
            external = self.home / "unrelated"
            link.symlink_to(external)
            self.cli("uninstall", success=False)
            self.assertFalse(external.exists())
            link.unlink()
        self.cli("uninstall")
        self.assertFalse(self.data.exists())
