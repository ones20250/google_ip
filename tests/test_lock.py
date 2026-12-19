"""Offline checks for the VPS requirements export (Python 3.11+)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class LockTest(unittest.TestCase):
    @unittest.skipIf(sys.version_info < (3, 11), "tomllib requires Python 3.11+")
    def test_vps_requirements_match_locked_wheels(self):
        import tomllib

        with (ROOT / "uv.lock").open("rb") as stream:
            packages = tomllib.load(stream)["package"]
        markers = {
            (dep["name"], dep["version"]): dep["marker"]
            for pkg in packages
            for dep in pkg.get("dependencies", [])
            if "marker" in dep
        }
        expected = {}
        for pkg in packages:
            if "virtual" in pkg["source"]:
                continue
            key = pkg["name"], pkg["version"]
            pin = "==".join(key)
            if key in markers:
                pin += " ; " + markers[key]
            expected[pin] = sorted(w["hash"] for w in pkg["wheels"])
            self.assertTrue(expected[pin], pin)
        self.assertEqual(len(expected), 5)

        requirements = (ROOT / "requirements-vps.txt").read_text(encoding="utf-8")
        actual = {}
        for line in requirements.replace("\\\n", "").splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            pin, *hashes = line.split("--hash=")
            pin = pin.strip()
            self.assertNotIn(pin, actual)
            actual[pin] = sorted(h.strip() for h in hashes)
            for digest in actual[pin]:
                self.assertRegex(digest, r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(actual, expected)
