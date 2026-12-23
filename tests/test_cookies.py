"""All cookie fixtures are synthetic. No network or user directories are read."""

from email.message import Message
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.request import Request

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import gip_cookies as cache


KEY = "a" * 64
OTHER = "b" * 64
GOOGLE = ("https", "www.google.com", None)
NEWS = ("https", "news.google.com", None)
HK = ("https", "www.google.com.hk", None)
SEARCH = "https://www.google.com/search"


def receive(jar, *cookies, url=SEARCH):
    fields = Message()
    for value in cookies:
        fields["Set-Cookie"] = value
    jar.extract_cookies(SimpleNamespace(info=lambda: fields), Request(url))
    return jar


def sent(jar, url=SEARCH):
    request = Request(url)
    jar.add_cookie_header(request)
    return request.get_header("Cookie")


class PreferenceTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / "state"
        self.state.mkdir(mode=0o700)
        self.path = self.state / cache.FILE
        self.google = receive(CookieJar(), "PREF=anon; Domain=google.com; Path=/search; Secure; Max-Age=300")

    def test_round_trip_keep_path_and_delete_domain_cookie(self):
        self.assertTrue(cache.save(self.state, KEY, {GOOGLE: self.google}))
        if os.name == "posix":
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(cache.load(self.state, OTHER), {})
        loaded = cache.load(self.state, KEY)
        self.assertEqual(set(loaded), {GOOGLE})
        self.assertEqual(sent(loaded[GOOGLE], SEARCH + "/test"), "PREF=anon")
        for url in ("https://www.google.com/maps", SEARCH + "ing", "http://www.google.com/search",
                    "https://www.google.com:8443/search", "https://news.google.com/search",
                    "https://www.google.com.hk/search", "https://www.google.com.example/search",
                    "https://sub.www.google.com/search"):
            self.assertIsNone(sent(loaded[GOOGLE], url), url)
        receive(loaded[GOOGLE], "PREF=; Domain=.google.com; Path=/search; Max-Age=0")
        self.assertTrue(cache.save(self.state, KEY, loaded))
        self.assertEqual(cache.load(self.state, KEY), {})
        self.assertFalse(self.path.exists())

    def test_each_host_and_profile_uses_a_different_jar_even_for_same_domain(self):
        news = receive(CookieJar(), "PREF=news; Domain=.google.com; Path=/; Max-Age=300",
                       url="https://news.google.com/home")
        regional = receive(CookieJar(), "NID=hk; Domain=.google.com.hk; Path=/; Max-Age=300",
                           url="https://www.google.com.hk/search")
        self.assertTrue(cache.save(self.state, KEY, {GOOGLE: self.google, NEWS: news, HK: regional}))
        self.assertTrue(cache.save(self.state, OTHER, {NEWS: news}))
        restored = cache.load(self.state, KEY)
        self.assertEqual(sent(restored[GOOGLE]), "PREF=anon")
        self.assertEqual(sent(restored[NEWS], "https://news.google.com/home"), "PREF=news")
        self.assertEqual(sent(restored[HK], "https://www.google.com.hk/search"), "NID=hk")
        self.assertTrue(cache.save(self.state, KEY, {}))
        self.assertEqual(cache.load(self.state, KEY), {})
        self.assertEqual(set(cache.load(self.state, OTHER)), {NEWS})
        self.assertTrue(cache.save(self.state, OTHER, {NEWS: CookieJar()}))
        self.assertEqual(cache.load(self.state, OTHER), {})

    def test_ignore_auth_session_consent_partitioned_and_untrusted_host(self):
        cookies = [name + "=sensitive; Path=/; Secure; Max-Age=300" for name in
                   ("SID", "HSID", "SAPISID", "CONSENT", "SOCS", "__Secure-1PSID", "GOOGLE_ABUSE_EXEMPTION")]
        receive(self.google, *cookies, "PREF=sensitive; Secure; Path=/", "NID=sensitive; partitioned; Max-Age=600",
                "PREF=sensitive; Path=/maps/search/term/@51.23,0.5; Max-Age=600")
        jars = {GOOGLE: self.google, ("http", GOOGLE[1], None): self.google,
                ("https", "accounts.google.com", None): self.google,
                ("https", GOOGLE[1], 8443): self.google, HK: self.google}
        self.assertTrue(cache.save(self.state, KEY, jars))
        self.assertNotIn("sensitive", self.path.read_text())
        self.assertEqual(set(cache.load(self.state, KEY)), {GOOGLE})
        self.assertEqual(sent(cache.load(self.state, KEY)[GOOGLE]), "PREF=anon")

    def test_ttl_and_original_expiry_are_not_extended(self):
        now = int(time.time())
        with patch.object(cache.time, "time", return_value=now) as clock:
            jar = receive(CookieJar(), "PREF=short; Max-Age=60", "NID=long; Max-Age=999999")
            self.assertTrue(cache.save(self.state, KEY, {GOOGLE: jar}))
            clock.return_value = now + 60
            self.assertEqual(sent(cache.load(self.state, KEY)[GOOGLE]), "NID=long")
            self.assertTrue(cache.save(self.state, KEY, {GOOGLE: jar}))
            clock.return_value = now + cache.TTL
            self.assertEqual(cache.load(self.state, KEY), {})
            self.assertTrue(cache.save(self.state, OTHER, {}))
            self.assertFalse(self.path.exists())

    def test_do_not_restore_raw_headers_or_extend_tampered_expiry(self):
        self.assertTrue(cache.save(self.state, KEY, {GOOGLE: self.google}))
        data = json.loads(self.path.read_text())
        row = data["profiles"][KEY][0]
        for i, payload in ((0, "unknown.example"), (1, True), (2, ".com"), (3, "/?secret"),
                           (4, "SID"), (5, "x;SID=secret"), (5, "a\r\nCookie: next"),
                           (5, "a"*2050), (6, int(time.time()) + cache.TTL * 2)):
            altered = row.copy()
            altered[i] = payload
            data["profiles"][KEY] = [altered]
            self.path.write_text(json.dumps(data))
            self.assertEqual(cache.load(self.state, KEY), {})
        for val in (b"not json", b"[]" * cache.MAX_BYTES):
            self.path.write_bytes(val)
            self.assertEqual(cache.load(self.state, KEY), {})
        self.assertFalse(cache.save(self.state, "unhashed address", {GOOGLE: self.google}))
        self.assertTrue(cache.save(self.state, KEY, {GOOGLE: self.google}))
        self.assertEqual(sent(cache.load(self.state, KEY)[GOOGLE]), "PREF=anon")

    def test_limits_and_cleanup_touch_no_other_data(self):
        for filename in ("cookies_legacy.json", "health.json", "resume.json", "probe_history.jsonl"):
            (self.state / filename).write_text("untouched")
        jar = CookieJar()
        for path in ("/", "/search", "/home", "/maps", "/maps/", "/maps/search", "/maps/search/"):
            for name in ("NID", "PREF"):
                receive(jar, f"{name}={'A'*1900}; Path={path}; Max-Age=600")
        for number in range(40):
            self.assertTrue(cache.save(self.state, f"{number:064x}", {GOOGLE: jar}))
        self.assertLessEqual(self.path.stat().st_size, cache.MAX_BYTES)
        self.assertEqual(cache.load(self.state, "0"*64), {})
        self.assertEqual(len(cache.load(self.state, f"{39:064x}")[GOOGLE]), cache.MAX_COOKIES)
        self.assertTrue(cache.clear(self.state))
        self.assertTrue(cache.clear(self.state))
        self.assertEqual(len(list(self.state.iterdir())), 4)
        for path in self.state.iterdir():
            self.assertEqual(path.read_text(), "untouched")

    def test_persistence_failure_does_not_discard_prior_data(self):
        self.assertTrue(cache.save(self.state, KEY, {GOOGLE: self.google}))
        before = self.path.read_bytes()
        with patch.object(Path, "replace", side_effect=OSError("disk full")):
            self.assertFalse(cache.save(self.state, OTHER, {GOOGLE: self.google}))
        self.assertEqual([self.path], list(self.state.iterdir()))
        self.assertEqual(self.path.read_bytes(), before)

    @unittest.skipUnless(os.name == "posix", "Unix permissions")
    def test_reject_links_and_unsafe_permissions(self):
        self.assertTrue(cache.save(self.state, KEY, {GOOGLE: self.google}))
        target = self.state.parent / "private"
        original = self.path.read_bytes()
        self.path.rename(target)
        for link in (os.symlink, os.link):
            link(target, self.path)
            self.assertEqual(cache.load(self.state, KEY), {})
            self.assertFalse(cache.save(self.state, KEY, {}))
            self.assertFalse(cache.clear(self.state))
            self.assertEqual(target.read_bytes(), original)
            self.path.unlink()
        target.rename(self.path)
        linkdir = self.state.parent / "link"
        linkdir.symlink_to(self.state)
        self.assertEqual(cache.load(linkdir, KEY), {})
        self.assertFalse(cache.save(linkdir, KEY, {}))
        self.assertFalse(cache.clear(linkdir))
        self.path.chmod(0o644)
        self.assertEqual(cache.load(self.state, KEY), {})
        self.assertFalse(cache.save(self.state, KEY, {}))
        self.assertEqual(self.path.read_bytes(), original)
