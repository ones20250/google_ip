"""Check the fresh checkout guard, retained original engine and offline location selection."""

import builtins
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import hashlib
from io import BytesIO, StringIO
import json
import os
import re
from pathlib import Path, PurePosixPath
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(BASE), *sys.path]):
    import identity_state
    import reanchor
    import vps
    import vps_source


class EnhancedTest(unittest.TestCase):
    def setUp(self):
        health = patch.object(reanchor.history, "health")
        health.start()
        self.addCleanup(health.stop)

    def test_only_browser_wheels_are_uninstalled(self):
        def packages(name):
            pins = (BASE / name).read_text(encoding="utf-8")
            return set(re.findall(r"^([\w-]+)==", pins, re.M))

        self.assertEqual(set(vps.BROWSER_PACKAGES), packages("requirements-browser.txt"))
        self.assertFalse(packages("requirements-vps.txt").intersection(vps.BROWSER_PACKAGES))

    def test_default_install_and_failed_browser_addition_preserve_http(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            python = home / "venv/bin/python"
            marker = home / ".browser-ready"
            with (patch.multiple(vps, HOME=home, STATE=home / "state", PYTHON=python, BROWSER_READY=marker),
                  patch.object(vps, "install_wheels") as wheels, patch.object(vps, "check_env"),
                  patch.object(vps, "runtime_environment") as env, patch.object(subprocess, "run") as run,
                  redirect_stdout(StringIO())):
                vps.install()
                wheels.assert_called_once_with("requirements-vps.txt")
                env.assert_not_called()
                self.assertFalse(marker.exists())
                python.parent.mkdir(parents=True)
                python.touch()
                marker.touch()
                ready = home / ".ready"
                ready.write_text("untouched")
                run.reset_mock()
                wheels.reset_mock()
                wheels.side_effect = subprocess.CalledProcessError(1, "pip")
                with self.assertRaises(subprocess.CalledProcessError):
                    vps.install(browser=True)
                wheels.assert_called_once_with("requirements-browser.txt")
                run.assert_not_called()
                self.assertFalse(marker.exists())
                self.assertEqual(ready.read_text(), "untouched")

    def test_pinned_initial_checkout_history_is_git_version_independent(self):
        head = "a" * 40
        self.assertTrue(vps_source._initial_history(head, [head]))
        self.assertTrue(vps_source._initial_history(head, [head, head]))
        for entries in ([], [head, "b" * 40], [head] * 3, ["b" * 40]):
            self.assertFalse(vps_source._initial_history(head, entries))

    def test_root_bootstrap_pins_exact_standalone_manager(self):
        bootstrap = (BASE / "install.sh").read_text(encoding="utf-8")
        manager = (BASE / "gip_root.py").read_bytes()
        compile(manager, "gip_root.py", "exec")
        digest = hashlib.sha256(manager).hexdigest()
        self.assertIn(f"local digest={digest} work", bootstrap)
        self.assertLess(bootstrap.index("sha256sum --check"), bootstrap.index("--provision"))

    def test_original_cli_exact_blob_and_schedule(self):
        original = BASE / "reanchor_upstream.py"
        self.assertEqual(hashlib.sha256(original.read_bytes()).hexdigest(),
                         "2cad3dc50ca4a9813a82b7f3192ecc0b66bd02a0bdeea72a2dac32f0eb9171f5")
        self.assertEqual(vps.command(["regions"], original=True)[3], original)
        options = ["--region", "US-Los_Angeles", "--ipv6"]
        self.assertEqual(vps.schedule(["7", *options], original=True)[:2], (7, options))
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            vps.schedule(["7"], original=True)
        self.assertEqual(vps.schedule(["7"])[:2], (7, []))
        self.assertEqual(vps.schedule(["7", "--auto-location"])[:2], (7, ["--auto-location"]))

    def test_default_and_manual_location(self):
        la = {"lat": 34.0522, "lon": -118.2437, "gl": "US"}
        for source, flags in [("ip", []), ("ip", ["--auto-location"]),
                              ("manual", ["--lat", "34.0522", "--lon", "-118.2437", "--gl", "US"]),
                              ("city", ["--region", "US-Los_Angeles"])]:
            with self.subTest(source=source), patch.object(sys, "argv", ["cli", "probe", *flags]), \
                    patch.object(reanchor, "make_logger"), patch.object(reanchor, "run_probe", return_value={
                        "jump": "", "yt_premium": "", "yt_music": "", "session": "", "verdict": "UNKNOWN",
                    }) as probe, \
                    patch.object(reanchor, "public_ip", return_value="192.0.2.1") as exit_ip, \
                    patch.object(reanchor.ip_location, "lookup", return_value=la) as lookup:
                reanchor.main()
                region = probe.call_args.args[0]
                self.assertEqual({k: region[k] for k in la}, la)
                self.assertEqual(region.get("location_source", "city"), source)
                self.assertEqual(lookup.called, source == "ip")
                exit_ip.assert_called_once()

    def test_failed_ip_lookup_or_ambiguous_flags_never_start_actions(self):
        for args in ([], ["--auto-location", "--region", "US-Los_Angeles"],
                     ["--lat", "nan", "--lon", "0", "--gl", "US"], ["--lon", "1"], ["--dry-run"],
                     ["--lat", "49.28", "--lon", "-123.12"]):
            with patch.object(sys, "argv", ["cli", "run", *args]), redirect_stderr(StringIO()), \
                    redirect_stdout(StringIO()), patch.object(reanchor, "run_session") as run, \
                    patch.object(reanchor, "public_ip", return_value="192.0.2.1") as exit_ip, \
                    patch.object(reanchor.ip_location, "lookup",
                                 side_effect=reanchor.ip_location.LocationError("测试失败")):
                with self.assertRaises(SystemExit) as failure:
                    reanchor.main()
                self.assertEqual(failure.exception.code, 2 if args else 3)
                self.assertEqual(exit_ip.called, not args)
                run.assert_not_called()

    def test_supervised_worker_does_not_add_a_second_random_delay(self):
        args = ["cli", "run", "--region", "US-Los_Angeles", "--no-probe", "--no-maintain"]
        with patch.object(sys, "argv", args), patch.dict(os.environ, {"REANCHOR_MANAGED": "1"}), \
                patch.object(reanchor, "public_ip", return_value="192.0.2.1"), \
                patch.object(identity_state, "publish") as publish, \
                patch.object(reanchor, "make_logger"), patch.object(reanchor, "run_session") as run, \
                patch.object(reanchor.time, "sleep") as delay, patch.object(sys.stdout, "isatty", return_value=False):
            reanchor.main()
            run.assert_called_once()
            region, opts, *_ = run.call_args.args
            publish.assert_called_once_with(reanchor.STATE_DIR, region, opts.exit_id, opts.ip_version)
            delay.assert_not_called()

    def test_malformed_history_allows_future_streaks(self):
        region = reanchor.load_regions()["US-Los_Angeles"]
        args = SimpleNamespace(ip_version="4", exit_id="test")
        row = json.dumps(dict(region=region["code"], target="US", ip_version="4", exit_id="test",
                              jump="US", yt_premium="US", yt_music="US",
                              ts=datetime.now(timezone.utc).isoformat(), verdict="OK"))
        with TemporaryDirectory() as tmp, patch.object(reanchor, "STATE_DIR", Path(tmp)):
            (Path(tmp) / "probe_history.jsonl").write_text("\n".join([row, "{", row, row]))
            self.assertEqual(reanchor._ok_streak(region, args)[0], 2)

    def test_mount_guard_with_escaped_space_and_path_boundary(self):
        root = PurePosixPath("/tmp/a b")
        line = b"36 35 0:1 / /tmp/a\\040b/state rw - tmpfs tmpfs rw\n"
        with patch.object(builtins, "open", return_value=BytesIO(line)), self.assertRaises(SystemExit):
            vps_source.reject_mounts(root)
        with patch.object(builtins, "open", return_value=BytesIO(line.replace(b"b/state", b"b2/state"))):
            vps_source.reject_mounts(root)


@unittest.skipUnless(sys.platform == "linux", "requires Linux directory and process semantics")
class SourceTest(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.home = Path(work.name).resolve()
        self.project = self.home / "google-ip"
        self.project.mkdir(mode=0o700)
        self.state = self.project / ".google-ip-vps"
        for name in ("vps.sh", "vps_source.py", "vps_children.py", "vps_launcher.py", "vps_libs.py",
                     "vps.py", "identity_state.py", "identity_wire.py", "gip_history.py", "gip_http.py", "gip_windows.py", "vps_resume.py",
                     "gip_logs.py", "gip_diagnostics.py", "gip_compat.py", "gip_cookies.py",
                     "gip_search_page.py", "gip_observations.py", "evidence_check.py"):
            (self.project / name).write_bytes((BASE / name).read_bytes())
        self.env = dict(os.environ, HOME=str(self.home))

    def provision(self):
        with patch.dict(os.environ, {"HOME": str(self.home)}):
            files = vps_source._inventory(self.project, self.state)
        self.state.mkdir(mode=0o700)
        (self.state / ".owner").write_text(vps.MARKER)
        (self.state / "checkout.json").write_text(json.dumps(files))

    def call(self, action):
        return subprocess.run(["bash", self.project / "vps.sh", action], env=self.env,
                              capture_output=True, text=True, timeout=15, cwd=self.home)

    def test_changes_and_additions_protect_entire_checkout(self):
        for kind in ("added", "edited", "mode", "link"):
            with self.subTest(kind=kind):
                self.provision()
                file = self.project / ("vps.sh" if kind in ("edited", "mode") else "notes-" + kind)
                if kind == "link":
                    file.symlink_to(self.home)
                elif kind == "mode":
                    file.chmod(file.stat().st_mode ^ 0o100)
                else:
                    with file.open("a") as stream:
                        stream.write("# user content\n")
                result = self.call("uninstall")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(file.exists())
                self.assertTrue((self.project / "vps.py").exists())
                self.assertFalse(self.state.exists())

    def test_unmodified_checkout_and_runtime_are_removed(self):
        self.provision()
        result = self.call("uninstall")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_uninstall_journal_write_failure_can_be_retried(self):
        self.provision()
        with patch.dict(os.environ, HOME=str(self.home)), \
                patch.multiple(vps, BASE=self.project, HOME=self.state, OWNER=self.state / ".owner"), \
                patch.object(os, "fsync", side_effect=OSError("disk full")), self.assertRaises(OSError):
            vps_source.uninstall(self.project, self.state, vps.clear_runtime)
        self.assertFalse((self.state / ".uninstalling").exists())
        self.assertTrue((self.state / "checkout.json").is_file())
        result = self.call("uninstall")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_unknown_runtime_item_preserves_everything_until_moved(self):
        self.provision()
        backup = self.state / "my-backup"
        backup.write_text("keep")
        cache = self.state / "browsers"
        cache.mkdir()
        self.assertNotEqual(self.call("uninstall").returncode, 0)
        self.assertEqual(backup.read_text(), "keep")
        self.assertTrue(cache.exists())
        backup.rename(self.home / "saved")
        self.assertEqual(self.call("uninstall").returncode, 0)
        self.assertEqual((self.home / "saved").read_text(), "keep")
        self.assertFalse(self.project.exists())

    def test_uninstall_failures_keep_manager_and_allow_second_uninstall(self):
        # Exercise the real cleanup paths and the unprivileged launcher. No sudo.
        if os.getuid() == 0:
            self.skipTest("ordinary launcher requires an unprivileged account")
        import vps_launcher
        source_data = self.project / "data"
        source_data.mkdir()
        (source_data / "seed").write_text("example")
        self.provision()
        cache = self.state / "browsers"
        cache.mkdir()
        launcher = self.home / ".local/bin/gip"
        with patch.dict(os.environ, HOME=str(self.home), PATH=str(launcher.parent)), \
                patch.multiple(vps, BASE=self.project, HOME=self.state, OWNER=self.state / ".owner"):
            vps_launcher.install(self.project, self.state)
            original = Path.rmdir
            rmtree = vps.shutil.rmtree
            for failed in (cache, source_data, self.state, self.project):
                def remove(path):
                    if path == failed:
                        raise PermissionError("simulated I/O failure")
                    return original(path)

                def clear(path):
                    if path == failed:
                        raise PermissionError("simulated I/O failure")
                    return rmtree(path)

                with self.subTest(failed=failed), patch.object(Path, "rmdir", remove), \
                        patch.object(vps.shutil, "rmtree", clear), \
                        self.assertRaises(PermissionError):
                    vps_source.uninstall(self.project, self.state, vps.clear_runtime)
                for path in (launcher, self.project / "vps.sh", self.project / "vps.py",
                             self.state / ".owner", self.state / "checkout.json", self.state / "launcher.json"):
                    self.assertTrue(path.is_file(), path.name)
            with patch.object(vps_launcher, "_remove", side_effect=SystemExit("sudo declined")), \
                    self.assertRaises(SystemExit):
                vps_source.uninstall(self.project, self.state, vps.clear_runtime)
        self.assertTrue(launcher.is_file())
        result = subprocess.run([launcher, "uninstall"], env=self.env, capture_output=True, text=True,
                                cwd=self.home, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_root_mode_change_preserves_source(self):
        self.provision()
        self.project.chmod(0o750)
        self.assertEqual(self.call("uninstall").returncode, 0)
        self.assertTrue((self.project / "vps.sh").is_file())
        self.assertFalse(self.state.exists())

    def test_nonwritable_parent_rejects_before_removal(self):
        self.provision()
        with patch.dict(os.environ, {"HOME": str(self.home)}), \
                patch.object(vps_source.os, "access", side_effect=lambda p, *_: p != self.home), \
                self.assertRaises(SystemExit):
            vps_source.cleanup_plan(self.project, self.state)
        self.assertTrue((self.project / "vps.sh").is_file())
        self.assertTrue(self.state.exists())

    def test_failed_delete_retains_owner_and_allows_retry(self):
        self.provision()
        marker = self.state / ".owner"
        with patch.multiple(vps, BASE=self.project, HOME=self.state, OWNER=marker), \
                patch.object(Path, "rmdir", side_effect=PermissionError), self.assertRaises(PermissionError):
            vps.clear_runtime()
        self.assertEqual(marker.read_text(), vps.MARKER)
        self.assertTrue((self.state / "checkout.json").is_file())
        self.assertEqual(self.call("uninstall").returncode, 0)
        self.assertFalse(self.state.exists())
        self.assertFalse(self.project.exists())
