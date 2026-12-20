"""Offline IP location tests with documentation addresses and synthetic responses."""

import json
from pathlib import Path
import sys
import traceback
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import ip_location
    from ip_location import LocationError, lookup


IP = "192.0.2.24"
LOS_ANGELES = {
    "success": True, "ip": IP, "latitude": 34.0522, "longitude": -118.2437,
    "country_code": "US", "city": "Los Angeles", "other": "private response",
}


class LocationTest(unittest.TestCase):
    def setUp(self):
        self.transport = Mock(spec=["get"])

    def query(self, expected_ip=IP, **changes):
        text = json.dumps({**LOS_ANGELES, **changes})
        self.transport.get.return_value = (200, {}, text, {})
        return lookup(self.transport, expected_ip)

    def test_only_requests_exit_once_and_returns_coordinates_and_country(self):
        self.assertEqual(self.query(), {"lat": 34.0522, "lon": -118.2437, "gl": "US"})
        self.transport.get.assert_called_once_with("https://ipwho.is/", allow_redirects=False)

    def test_timezone_is_optional_and_checked_only_after_address_match(self):
        zone = "America/Los_Angeles"
        with patch.object(ip_location, "ZoneInfo") as validate:
            with self.assertRaises(LocationError):
                self.query(ip="192.0.2.25", timezone={"id": zone})
            validate.assert_not_called()
            result = self.query(timezone={"id": zone, "extra": "private"})
            validate.assert_called_once_with(zone)
            self.assertEqual(result, {"lat": 34.0522, "lon": -118.2437, "gl": "US", "timezone": zone})
        for value in (None, [], zone, {}, {"id": "../etc/passwd"}, {"id": "Not/AZone"}):
            with self.subTest(value=value):
                self.assertEqual(self.query(timezone=value), {"lat": 34.0522, "lon": -118.2437, "gl": "US"})

    def test_ipv6_and_country_normalization(self):
        result = self.query("2001:db8::1", ip="2001:0DB8:0000:0000:0:0:0:1",
                            country_code="us", city=None)
        self.assertEqual(result, {"lat": 34.0522, "lon": -118.2437, "gl": "US"})

    def test_coordinate_boundaries_and_zero_are_valid(self):
        for lat, lon in ((-90, 180), (90, -180), (0, 0)):
            result = self.query(latitude=lat, longitude=lon)
            self.assertEqual((result["lat"], result["lon"]), (lat, lon))
            self.assertIs(type(result["lat"]), float)
            self.assertIs(type(result["lon"]), float)

    def test_mismatched_address_is_never_used(self):
        for address in ("192.0.2.25", "2001:db8::2", "::ffff:192.0.2.24"):
            with self.subTest(address=address), self.assertRaisesRegex(ip_location.ExitMismatch, "不符") as error:
                self.query(ip=address)
            self.assertIsInstance(error.exception, LocationError)
            self.assertNotIn(IP, str(error.exception))
            self.assertNotIn(address, str(error.exception))

    def test_invalid_expected_address_prevents_request(self):
        for address in ("unknown", "2001:db8::1%eth0", "192.0.2.24%1", None, 123):
            with self.subTest(address=address), self.assertRaises(LocationError):
                self.query(address)
        self.transport.get.assert_not_called()

    def test_invalid_response_fields(self):
        invalid = {
            "success": (False, 1, "true", None),
            "ip": ("2001:db8::1%eth0", "192.0.2.24/24", "", None, 3221226008),
            "country_code": ("", "USA", "U1", "ＵＳ", "ß", None, ["US"]),
            "latitude": (-90.01, 90.01, True, None, "34.0522", float("nan")),
            "longitude": (-180.01, 180.01, False, [], float("inf"), -float("inf"), 10**500),
        }
        for key, values in invalid.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(LocationError):
                    self.query(**{key: value})

    def test_no_retry_or_sensitive_output_on_failure(self):
        private = "private response " + IP
        for status, text, reason in (
            (429, private, "限流"), (302, private, "请求失败"), (503, private, "请求失败"),
            (200, private, "格式"), (200, "[]", "未能"), (200, "{}", "未能"),
            (200, json.dumps({"success": False, "message": private}), "未能"),
        ):
            with self.subTest(status=status, reason=reason):
                self.transport.get.reset_mock()
                self.transport.get.return_value = (status, {}, text, {})
                with self.assertRaisesRegex(LocationError, reason) as error:
                    lookup(self.transport, IP)
                self.assertNotIsInstance(error.exception, ip_location.ExitMismatch)
                self.transport.get.assert_called_once_with("https://ipwho.is/", allow_redirects=False)
                self.assertNotIn(private, str(error.exception))

    def test_network_exception_is_sanitized(self):
        self.transport.get.side_effect = TimeoutError("private failure " + IP)
        try:
            lookup(self.transport, IP)
        except LocationError as error:
            self.assertIn("网络", str(error))
            self.assertNotIn(IP, traceback.format_exc())
            self.assertNotIn("private failure", traceback.format_exc())
        else:
            self.fail("Expected a location error")
        self.transport.get.assert_called_once()
