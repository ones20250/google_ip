"""Only the latest running worker's non-coordinate summary may be read."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import identity_state
    import reanchor


class SummaryTests(unittest.TestCase):
    def test_expected_country_is_optional_and_independently_validated(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            region = dict(reanchor.load_regions()["US-Los_Angeles"], expected_country="CA")
            identity_state.publish(folder, region, "a"*16, "6")
            record = identity_state.read(folder)
            self.assertEqual((record["country"], record["expected_country"]), ("US", "CA"))
            path = folder / identity_state.NAME
            del record["expected_country"]
            path.write_text(json.dumps(record), encoding="utf-8")
            self.assertEqual(identity_state.read(folder), record)
            for bad in ("USA", "cn", "", "US\n", 1, ["CA"]):
                with self.assertRaises(ValueError):
                    identity_state.publish(folder, dict(region, expected_country=bad), "a"*16, "6")
                path.write_text(json.dumps(dict(record, expected_country=bad)), encoding="utf-8")
                self.assertIsNone(identity_state.read(folder))

    def test_summary_does_not_contain_coordinates_or_raw_parameters(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            region = reanchor.build_custom_region(49.28, -123.12, "CA", "fr-CA", reanchor.load_regions())
            region.update(location_source="manual", private="secret")
            self.assertIsNone(identity_state.read(folder))
            identity_state.publish(folder, region, "a"*16, "4")
            data = identity_state.read(folder)
            self.assertEqual(data["country"], "CA")
            self.assertEqual(data["language"], "fr-CA,fr;q=0.9,en;q=0.5")
            self.assertEqual(data["mode"], "manual")
            for field in ("secret", "49.28", "-123.12", "CUSTOM-"):
                self.assertNotIn(field, json.dumps(data))
            identity_state.publish(folder, region, "b"*16, "6")
            self.assertEqual(identity_state.read(folder)["family"], "6")
            self.assertEqual(len(list(folder.iterdir())), 1)
            path = folder / identity_state.NAME
            for invalid in ("{}", "x"*2048, json.dumps(dict(data, language="en\r\nPrivate: secret"))):
                path.write_text(invalid, encoding="utf-8")
                self.assertIsNone(identity_state.read(folder))

    @unittest.skipUnless(sys.platform == "linux", "Linux file permissions")
    def test_symlinks_and_shared_files_are_ignored(self):
        with tempfile.TemporaryDirectory() as work:
            base = Path(work)
            folder = base / "state"
            identity_state.publish(folder, reanchor.load_regions()["US-Los_Angeles"], "a"*16, "6")
            path = folder / identity_state.NAME
            path.chmod(0o644)
            self.assertIsNone(identity_state.read(folder))
            path.chmod(0o600)
            path.rename(base / "target")
            path.symlink_to(base / "target")
            self.assertIsNone(identity_state.read(folder))
            path.unlink()
            os.mkfifo(path)
            self.assertIsNone(identity_state.read(folder))
