"""Short-command lifecycle, without network access or elevated permissions."""

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import vps_launcher as launcher


class CreationTest(unittest.TestCase):
    def test_sync_failure_allows_retry_without_overwriting_existing_records(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / launcher.RECORD
            with patch.object(os, "fsync", side_effect=OSError("disk full")), self.assertRaises(OSError):
                with launcher.create_exclusive(path) as stream:
                    stream.write(b"partial")
            self.assertFalse(path.exists())
            with launcher.create_exclusive(path) as stream:
                stream.write(b"complete")
            with self.assertRaises(FileExistsError):
                with launcher.create_exclusive(path):
                    self.fail("existing file opened for writing")
            self.assertEqual(path.read_bytes(), b"complete")

    def test_rollback_does_not_unlink_a_replacement(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / launcher.RECORD

            with self.assertRaises(OSError):
                with launcher.create_exclusive(path) as stream:
                    stream.write(b"first")
                    stream.close()
                    path.rename(path.with_suffix(".backup"))
                    path.write_bytes(b"keep")
                    raise OSError("interrupted")
            self.assertEqual(path.read_bytes(), b"keep")


@unittest.skipUnless(sys.platform == "linux" and os.geteuid() != 0, "requires an ordinary Linux user")
class LauncherTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve() / "test user's home"
        self.base = self.home / "google-ip"
        self.runtime = self.base / ".google-ip-vps"
        self.runtime.mkdir(parents=True, mode=0o700)
        (self.runtime / "checkout.json").write_text("{}")
        (self.base / "vps.sh").write_text('printf "%s\\n" "$@"\n')
        self.link = self.home / ".local/bin/gip"
        env = patch.dict(os.environ, HOME=str(self.home), PATH=str(self.link.parent))
        env.start()
        self.addCleanup(env.stop)
        console = redirect_stdout(StringIO())
        console.__enter__()
        self.addCleanup(console.__exit__, None, None, None)

    def test_command_reaches_checkout_and_uninstalls_without_profile_edits(self):
        launcher.install(self.base, self.runtime)
        launcher.install(self.base, self.runtime)
        result = subprocess.check_output(["gip", "probe", "--region", "two words"], text=True)
        self.assertEqual(result.splitlines(), ["probe", "--region", "two words"])
        launcher.uninstall(self.runtime)
        launcher.uninstall(self.runtime)
        self.assertEqual(list(self.home.iterdir()), [self.base])

    def test_user_bin_and_other_commands_survive(self):
        self.link.parent.mkdir(parents=True)
        other = self.link.with_name("unrelated")
        other.write_text("keep")
        launcher.install(self.base, self.runtime)
        launcher.uninstall(self.runtime)
        self.assertEqual(other.read_text(), "keep")
        self.assertFalse(self.link.exists())

    def test_launcher_and_record_failures_allow_reinstall(self):
        for stage, failure in (("launcher", [OSError("disk full")]),
                               ("record", [None, OSError("disk full")])):
            with self.subTest(stage=stage), patch.object(os, "fsync", side_effect=failure), \
                    self.assertRaises(OSError):
                launcher.install(self.base, self.runtime)
            self.assertFalse((self.runtime / launcher.RECORD).exists())
            self.assertEqual(list(self.home.iterdir()), [self.base])
        launcher.install(self.base, self.runtime)
        launcher.uninstall(self.runtime)
        self.assertEqual(list(self.home.iterdir()), [self.base])

    def test_replacement_empty_directory_survives_uninstall(self):
        launcher.install(self.base, self.runtime)
        self.link.unlink()
        self.link.parent.rename(self.home / "old-bin")
        self.link.parent.mkdir()
        launcher.uninstall(self.runtime)
        self.assertTrue(self.link.parent.is_dir())

    def test_legacy_record_without_directory_ids_still_uninstalls(self):
        launcher.install(self.base, self.runtime)
        marker = self.runtime / launcher.RECORD
        record = json.loads(marker.read_bytes())
        record.pop("directories")
        marker.write_text(json.dumps(record))
        launcher.uninstall(self.runtime)
        self.assertEqual(list(self.home.iterdir()), [self.base])

    def test_changed_or_replaced_command_is_not_deleted(self):
        launcher.install(self.base, self.runtime)
        self.link.write_text("modified")
        launcher.uninstall(self.runtime)
        self.assertEqual(self.link.read_text(), "modified")
        self.link.unlink()
        target = self.base / "vps.sh"
        self.link.symlink_to(target)
        launcher.uninstall(self.runtime)
        self.assertTrue(self.link.is_symlink())
        self.assertTrue(target.is_file())

    def test_existing_command_is_never_overwritten(self):
        self.link.parent.mkdir(parents=True)
        self.link.write_text("other tool")
        with self.assertRaises(SystemExit):
            launcher.install(self.base, self.runtime)
        self.assertEqual(self.link.read_text(), "other tool")
        self.assertFalse((self.runtime / launcher.RECORD).exists())

    def test_marker_cannot_target_an_arbitrary_path(self):
        victim = self.home / "user-file"
        victim.write_text("keep this")
        (self.runtime / launcher.RECORD).write_text('{"entry":"../user-file","created":[]}')
        with self.assertRaises(SystemExit):
            launcher.uninstall(self.runtime)
        self.assertEqual(victim.read_text(), "keep this")

    def test_symlinked_directory_rejected(self):
        (self.home / ".local").symlink_to(self.base, target_is_directory=True)
        with self.assertRaises(SystemExit):
            launcher.install(self.base, self.runtime)
        self.assertFalse((self.base / "bin").exists())
