"""Offline checks for isolated browser libraries. No apt or ldd commands are executed."""

from contextlib import redirect_stdout
from io import BytesIO, StringIO
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import vps_libs as libs


def elf(machine):
    return b"\x7fELF\x02\x01" + bytes(12) + machine.to_bytes(2, "little")


class LibraryTests(unittest.TestCase):
    def test_current_architecture_only(self):
        with patch.object(Path, "open", return_value=BytesIO(elf(183))):
            libs._check_elf(Path("node"), 183)
        for data in (elf(62), b"bad", b""):
            with patch.object(Path, "open", return_value=BytesIO(data)), self.assertRaises(SystemExit):
                libs._check_elf(Path("node"), 183)

    def test_t64_and_legacy_candidates(self):
        with patch.object(libs, "_run", side_effect=["Candidate: (none)", "  Candidate: 1.2.8"]) as run:
            self.assertEqual(libs._candidate("libasound.so.2", "arm64"), "libasound2")
            self.assertEqual([item.args[0][-1] for item in run.call_args_list],
                             ["libasound2t64:arm64", "libasound2:arm64"])
        with patch.object(libs, "_run", return_value="  Candidate: 2:1.4.1\n"):
            self.assertEqual(libs._candidate("libasound.so.2", "amd64"), "libasound2t64")
        with patch.object(libs, "_run", return_value=""), self.assertRaisesRegex(SystemExit, "索引"):
            libs._candidate("libatomic.so.1", "amd64")

    def ensure(self, lines):
        base = Path.cwd()
        with patch.object(libs, "configure"), patch.object(libs, "_check_elf"), \
                patch.object(libs.platform, "machine", return_value="x86_64"), \
                patch.object(Path, "is_file", return_value=True), \
                patch.object(libs, "_run", side_effect=lines) as run, \
                patch.object(libs, "_extract") as extract, redirect_stdout(StringIO()):
            libs._ensure(base, [base / "node"], "Node")
            return run.call_args_list, [item.args[1] for item in extract.call_args_list]

    def test_no_packages_requested_for_complete_installation(self):
        calls, packages = self.ensure(["libatomic.so.1 => /usr/lib/libatomic.so.1 (0x123)"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].args[0][0], "/usr/bin/ldd")
        self.assertEqual(packages, [])

    def test_recursive_dependencies_stop_when_satisfied(self):
        _, packages = self.ensure(["libatomic.so.1 => not found", "Candidate: 1.0",
                                   "libgbm.so.1 => not found", "Candidate: 3.0", ""])
        self.assertEqual(packages, ["libatomic1", "libgbm1"])

    def test_unmapped_library_and_no_progress_fail_closed(self):
        with self.assertRaisesRegex(SystemExit, "无法自动补齐"):
            self.ensure(["../../unknown.so => not found"])
        with self.assertRaisesRegex(SystemExit, "仍缺少"):
            self.ensure(["libatomic.so.1 => not found", "Candidate: 1"] * 2)

    def test_env_rejects_unmanaged_paths(self):
        with patch.dict(os.environ, {"LD_LIBRARY_PATH": "/outside"}), \
                patch.object(Path, "is_symlink", return_value=False), \
                patch.object(Path, "exists", return_value=False):
            libs.configure(Path.cwd())
            self.assertNotIn("LD_LIBRARY_PATH", os.environ)
        with patch.dict(os.environ), patch.object(Path, "is_symlink", return_value=True), \
                self.assertRaises(SystemExit):
            libs.configure(Path.cwd())

    @unittest.skipUnless(sys.platform == "linux", "Linux package layout")
    def test_extraction_keeps_only_allowlisted_libraries_and_removes_scratch(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ):
            home = Path(folder).resolve()

            def fake_run(command, *, cwd=None):
                if command[0] == "/usr/bin/apt-get":
                    self.assertEqual(command[-2:], ["download", "libatomic1:amd64"])
                    (cwd / "test.deb").touch()
                elif command[-1] == "Package":
                    return "libatomic1"
                elif command[-1] == "Architecture":
                    return "amd64"
                else:
                    self.assertEqual(command[:2], ["/usr/bin/dpkg-deb", "-x"])
                    dest = command[-1] / "usr/lib/x86_64-linux-gnu"
                    dest.mkdir(parents=True)
                    (dest / "libatomic.so.1.2").write_bytes(elf(62))
                    (dest / "libatomic.so.1").symlink_to("libatomic.so.1.2")
                    (dest / "unrelated.so").touch()
                return ""

            (home / "tmp").mkdir()
            with patch.object(libs, "_run", side_effect=fake_run):
                libs._extract(home, "libatomic1", libs._ARCHES["x86_64"])
            self.assertEqual(set(home.iterdir()), {home / "native", home / "tmp"})
            self.assertEqual(list((home / "tmp").iterdir()), [])
            self.assertEqual(list((home / "native").iterdir()), [home / "native/libatomic.so.1"])
            self.assertEqual((home / "native/libatomic.so.1").read_bytes(), elf(62))
            self.assertEqual(os.environ.get("LD_LIBRARY_PATH"), str(home / "native"))
