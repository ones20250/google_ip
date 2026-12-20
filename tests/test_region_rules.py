"""Offline checks for the shared region and content-language selection."""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import reanchor as worker


class RegionRulesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.regions = worker.load_regions()

    def test_exit_and_diagnostics_share_verified_point(self):
        point = {"lat": 41.9028, "lon": 12.4964, "gl": "IT", "timezone": "Europe/Rome"}
        with patch.object(worker.ip_location, "lookup", return_value=point):
            region = worker.region_from_exit(SimpleNamespace(bind=None, ip_version=None),
                                             "192.0.2.1", self.regions)
        self.assertEqual(region, worker.region_from_point(point, self.regions))
        self.assertEqual((region["gl"], region["code"], region["timezone"]),
                         ("IT", "AUTO-IT", "Europe/Rome"))
        self.assertEqual((region["hl"], region["language_source"]), ("it-IT", "country"))
        self.assertEqual(worker.accept_language(region), "it-IT,it;q=0.9,en;q=0.5")

    def test_border_city_never_defers_country_to_a_nearby_preset(self):
        for code in (None, "", "CA ", "C", "CAN", "12", "中文", "U\n", True):
            with self.subTest(code=code), self.assertRaisesRegex(ValueError, "--gl"):
                worker.build_custom_region(49.28, -123.12, code, None, self.regions)
        region = worker.build_custom_region(49.28, -123.12, "ca", None, self.regions)
        self.assertEqual((region["gl"], region["language_source"]), ("CA", "preset"))
        self.assertEqual(worker.accept_language(region), "en-CA,en;q=0.9")

    def test_unknown_content_language_has_no_country_tag(self):
        # A country with no configured language. Even exact preset coordinates cannot override it.
        point = {"lat": 34.0522, "lon": -118.2437, "gl": "AD"}
        region = worker.region_from_point(point, self.regions)
        self.assertEqual((region["language_source"], region["gl"]), ("fallback", "AD"))
        self.assertEqual(worker.accept_language(region), "en")
        self.assertIsNone(region["timezone"])

    def test_explicit_language_preferences_do_not_change_geography(self):
        for hl in ("fr", "fr-CA", "zh-Hant-TW"):
            with self.subTest(hl=hl):
                region = worker.build_custom_region(45.50, -73.57, "CA", hl, self.regions)
                self.assertEqual((region["gl"], region["language_source"]), ("CA", "manual"))
                self.assertEqual(worker.accept_language(region).split(",")[0], hl)

    def test_preset_defaults_do_not_add_another_country(self):
        for region in self.regions.values():
            with self.subTest(code=region["code"]):
                auto = worker.region_from_point(region, self.regions)
                self.assertEqual(auto["language_source"], "preset")
                self.assertEqual(worker.accept_language(auto), worker.accept_language(region))
                for item in worker.accept_language(auto).split(","):
                    parts = item.split(";")[0].split("-")
                    if len(parts) > 1 and len(parts[-1]) == 2:
                        self.assertEqual(parts[-1], worker.geo_code(region))

    def test_uk_alias_keeps_existing_seed_keys(self):
        for code in ("GB", "UK"):
            region = worker.build_custom_region(51.5, -0.1, code, None, self.regions)
            self.assertEqual((region["gl"], region["country"]), ("GB", "UK"))
            self.assertEqual(worker.accept_language(region), "en-GB,en;q=0.9")
