"""Offline checks of timezone identity, including hosts without a zoneinfo database."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import mock_open, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import ip_location as location


class TimezoneTests(unittest.TestCase):
    def test_invalid_timezone_shape_does_not_reach_database(self):
        with patch.object(location, "ZoneInfo") as load:
            for key in (None, True, 42, [], "", "A" * 129, "US/../UTC", "/etc/passwd",
                        "America//Chicago", "UTC\n", "UTC\x00", r"A\B", "C:/tmp", "localtime",
                        "posixrules", "right/UTC", "posix/UTC", "Europe/Ｐaris"):
                with self.subTest(key=key):
                    self.assertIsNone(location.valid_timezone(key))
            load.assert_not_called()

    def test_missing_database_and_unavailable_zone_are_unknown(self):
        for exc in (location.ZoneInfoNotFoundError("missing"), ValueError(), OSError()):
            with patch.object(location, "ZoneInfo", side_effect=exc):
                self.assertIsNone(location.timezone_match("Europe/Rome", "Europe/Rome"))
                self.assertIsNone(location.valid_timezone("America/Los_Angeles"))

    def test_aliases_and_regions_that_share_an_offset(self):
        location._aliases.cache_clear()
        self.addCleanup(location._aliases.cache_clear)
        zones = "L Asia/Kolkata Asia/Calcutta\nLink Europe/Kyiv Europe/Kiev\n"
        with patch.object(location, "ZoneInfo"), patch.object(Path, "open", mock_open(read_data=zones)):
            self.assertTrue(location.timezone_match("UTC", "Etc/UTC"))
            self.assertTrue(location.timezone_match("US/Pacific", "America/Los_Angeles"))
            self.assertTrue(location.timezone_match("Asia/Calcutta", "Asia/Kolkata"))
            self.assertTrue(location.timezone_match("Europe/Kyiv", "Europe/Kiev"))
            self.assertFalse(location.timezone_match("Europe/Berlin", "Europe/Rome"))
            self.assertFalse(location.timezone_match("America/New_York", "America/Los_Angeles"))
            self.assertIsNone(location.timezone_match(None, "Etc/UTC"))

    def test_process_tz_has_precedence_and_does_not_open_external_paths(self):
        cases = (("Europe/Rome", "Europe/Rome"), (":US/Pacific", "US/Pacific"),
                 ("UTC0", "Etc/UTC"), (":/tmp/private", None), ("../../UTC", None),
                 (str(location._ZONE_ROOT) + "/America/Chicago", "America/Chicago"))
        with patch.object(location, "ZoneInfo"), patch.object(Path, "resolve") as resolve:
            for tz, expected in cases:
                with patch.dict(os.environ, {"TZ": tz}, clear=True):
                    self.assertEqual(location.system_timezone(), expected)
            with patch.dict(os.environ, {"TZ": "UTC", "TZDIR": "/tmp/other"}):
                self.assertIsNone(location.system_timezone())
            resolve.assert_not_called()

    def test_system_zone_symlink_or_verified_copy(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(location, "ZoneInfo"), \
                patch.object(Path, "resolve") as resolve, patch.object(Path, "read_text") as read:
            resolve.return_value = location._ZONE_ROOT / "Europe/Rome"
            self.assertEqual(location.system_timezone(), "Europe/Rome")
            resolve.return_value = Path("/tmp/external")
            self.assertIsNone(location.system_timezone())
            read.assert_not_called()
            resolve.return_value = location._LOCALTIME
            read.return_value = "Europe/Rome\n"
            with patch.object(Path, "is_file", return_value=True), patch.object(location.filecmp, "cmp") as cmp:
                cmp.return_value = False
                self.assertIsNone(location.system_timezone())
                cmp.return_value = True
                self.assertEqual(location.system_timezone(), "Europe/Rome")
            resolve.side_effect = OSError()
            self.assertIsNone(location.system_timezone())

    @unittest.skipUnless(sys.platform == "linux" and (location._ZONE_ROOT / "Etc/UTC").is_file(),
                         "requires system tzdata")
    def test_installed_zone_database(self):
        self.assertTrue(location.timezone_match("Etc/UTC", "UTC"))
        self.assertTrue(location.timezone_match("US/Pacific", "America/Los_Angeles"))
        self.assertFalse(location.timezone_match("Europe/Rome", "America/Los_Angeles"))
        self.assertIsNone(location.valid_timezone("America/Unknown"))
