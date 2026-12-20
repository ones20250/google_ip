"""Offline checks for the enhanced HTTP client. Both network backends are mocked."""

from contextlib import redirect_stdout
from email.message import Message
from io import BytesIO, StringIO
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import reanchor as worker


def response(*fields, status=200, text=""):
    return SimpleNamespace(status_code=status, headers=SimpleNamespace(multi_items=lambda: fields),
                           text=text)


class HttpIdentityTest(unittest.TestCase):
    def setUp(self):
        self.curl = Mock()
        self.curl.get.return_value = response()
        self.config = patch.multiple(
            worker, create=True, HAVE_CFFI=True, cffi_requests=self.curl,
            CurlOpt=SimpleNamespace(PROXY="proxy", IPRESOLVE="family"),
            CurlIpResolve=SimpleNamespace(V4=4, V6=6))
        self.config.start()
        self.addCleanup(self.config.stop)
        self.regions = worker.load_regions()

    def test_only_tool_identity_and_explicit_preferences(self):
        transport = worker.Transport("eth0", "6", trust_env=False)
        headers = {"user-agent": "forged", "Referer": "private", "Cookie": "private",
                   "Sec-CH-UA": "forged", "Accept-Language": "en"}
        transport.get("https://example.org/", headers=headers)
        sent = self.curl.get.call_args.kwargs
        self.assertEqual(sent["headers"], {"User-Agent": worker.HTTP_USER_AGENT, "Accept-Language": "en"})
        self.assertTrue(worker.HTTP_USER_AGENT.startswith("Google-IP-Checker/"))
        self.assertNotIn("impersonate", sent)
        self.assertEqual(sent["interface"], "eth0")
        self.assertEqual(sent["curl_options"], {"proxy": b"", "family": 6})
        self.assertFalse(sent["allow_redirects"])
        with self.assertRaises(ValueError):
            transport.get("https://example.org/", headers={"Accept-Language": "en\r\nCookie: private"})
        self.curl.get.assert_called_once()

    def test_urllib_identity_and_proxy_opt_out(self):
        data = BytesIO(b"ok")
        data.code, data.headers = 200, Message()
        with patch.object(worker, "HAVE_CFFI", False), \
                patch.object(worker.urllib.request, "build_opener") as factory:
            factory.return_value.open.return_value = data
            self.assertEqual(worker.Transport(trust_env=False).get("http://127.0.0.1/"),
                             (200, {}, "ok", {}))
            request = factory.return_value.open.call_args.args[0]
            self.assertEqual(request.get_header("User-agent"), worker.HTTP_USER_AGENT)
            self.assertEqual(factory.call_args.args[-1].proxies, {})
        self.curl.get.assert_not_called()

    def test_egress_lookup_trends_and_probe_use_the_same_ua(self):
        ip = "8.8.8.8"
        self.curl.get.side_effect = [
            response(text=ip),
            response(text='{"ip":"8.8.8.8","success":true,"country_code":"US","latitude":34,"longitude":-118}'),
            response(text="<rss><channel><item><title>test</title></item></channel></rss>"),
            response(text='{"userLocationCountryCode":"US"}'),
        ]
        self.assertEqual(worker.public_ip(), ip)
        region = worker.region_from_exit(SimpleNamespace(bind=None, ip_version=None), ip, self.regions)
        self.assertEqual(worker.fetch_trending(region), ["test"])
        signal = worker.read_signal(worker.Transport(), *worker.PROBES[0][1:])
        self.assertEqual(signal["country"], "US")
        for call in self.curl.get.call_args_list:
            self.assertEqual(call.kwargs["headers"], {"User-Agent": worker.HTTP_USER_AGENT})
            self.assertNotIn("impersonate", call.kwargs)

    def test_body_cap_for_rss_does_not_truncate_ordinary_requests(self):
        def chunks(url, **kwargs):
            for chunk in (b"ab", b"cdef", b"gone"):
                kwargs["content_callback"](chunk)
            return response(status=429)

        self.curl.get.side_effect = chunks
        url = "https://example.org/"
        self.assertEqual(worker.Transport(body_limit=3).get(url), (429, {}, "abcd", {}))
        def oversized(url, **kwargs):
            kwargs["content_callback"](b"long response")
            return response()
        self.curl.get.side_effect = oversized
        with self.assertRaises(worker.ResponseTooLarge):
            worker.Transport(body_limit=3).get(url)
        with patch.object(worker.gip_keywords, "MAX_RSS_BYTES", 3), self.assertRaisesRegex(
                worker.gip_keywords.RefreshError, "oversize"):
            worker.fetch_trending(self.regions["US-Los_Angeles"])
        self.curl.get.side_effect = None
        self.curl.get.return_value = response(text="abcdef")
        self.assertEqual(worker.Transport().get(url)[2], "abcdef")
        self.assertNotIn("content_callback", self.curl.get.call_args.kwargs)
        data = BytesIO(b"abcdef")
        data.code, data.headers = 200, Message()
        with patch.object(worker, "HAVE_CFFI", False), patch.object(worker.urllib.request, "build_opener") as factory:
            factory.return_value.open.return_value = data
            with self.assertRaises(worker.ResponseTooLarge):
                worker.Transport(body_limit=3).get(url)

    def test_urllib_refusal_keeps_protective_stop_even_when_body_would_time_out(self):
        data = BytesIO(b"")
        data.code, data.headers = 429, Message()
        with (patch.object(worker, "HAVE_CFFI", False), patch.object(worker.urllib.request, "build_opener") as factory,
              patch.object(data, "read", side_effect=TimeoutError) as read, patch.object(sys, "stderr", StringIO())):
            factory.return_value.open.return_value = data
            with self.assertRaises(SystemExit) as stopped:
                worker.fetch_trending(self.regions["US-Los_Angeles"])
            self.assertEqual(stopped.exception.code, 3)
            read.assert_not_called()

    def test_in_memory_cookies_respect_origin_path_deletion_and_lifetime(self):
        transport = worker.Transport()
        url = "https://a.example.org/account/profile"
        self.curl.get.return_value = response(
            ("Set-Cookie", "session=local; Secure; Path=/account; Domain=example.org"),
            ("Set-Cookie", "expired=old; Max-Age=0; Path=/"))
        self.assertEqual(transport.get(url, cookies=True), (200, {}, "", {}))
        self.curl.get.return_value = response()
        for other in ("https://a.example.org/other", "https://b.example.org/account/profile",
                      "https://a.example.org:8443/account/profile", "http://a.example.org/account/"):
            with self.subTest(other=other):
                transport.get(other, cookies=True)
                self.assertNotIn("Cookie", self.curl.get.call_args.kwargs["headers"])
        transport.get(url)
        self.assertNotIn("Cookie", self.curl.get.call_args.kwargs["headers"])
        worker.Transport().get(url, cookies=True)
        self.assertNotIn("Cookie", self.curl.get.call_args.kwargs["headers"])
        self.curl.get.return_value = response(
            ("Set-Cookie", "session=; Max-Age=0; Path=/account; Domain=example.org"))
        transport.get(url, cookies=True)
        self.assertEqual(self.curl.get.call_args.kwargs["headers"]["Cookie"], "session=local")
        self.curl.get.return_value = response()
        transport.get(url, cookies=True)
        self.assertNotIn("Cookie", self.curl.get.call_args.kwargs["headers"])

    def test_redirects_stop_at_origin_boundary(self):
        transport = worker.Transport()
        self.curl.get.side_effect = [
            response(("Location", "/step"), status=302),
            response(("Location", "https://other.example.org/"), status=302),
        ]
        self.assertEqual(transport.get("https://a.example.org/")[0], 302)
        self.assertEqual([call.args[0] for call in self.curl.get.call_args_list],
                         ["https://a.example.org/", "https://a.example.org/step"])
        self.assertEqual(transport.final_url, "https://other.example.org/")

    def test_language_tags_are_unique_and_validated(self):
        for region in self.regions.values():
            raw = worker.accept_language(region)
            tags = [item.split(";")[0].lower() for item in raw.split(",")]
            self.assertEqual(len(tags), len(set(tags)), raw)
        self.assertEqual(worker.accept_language(self.regions["US-Los_Angeles"]), "en-US,en;q=0.9")
        self.assertEqual(worker.validate_language("zh-Hant-TW"), "zh-Hant-TW")
        for bad in ("en\r\nOther: value", "en&gl=US", "en-US;q=0", "en,fr", "en_", "", "法语"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                worker.build_custom_region(1, 2, "US", bad, self.regions)

    def test_manual_coordinates_and_queries_are_not_logged(self):
        point = ("34.0522", "-118.2437")
        argv = ["cli", "run", "--lat", point[0], "--lon", point[1], "--gl", "US",
                "--actions", "2", "--fast", "--no-maintain", "--no-probe", "--share-coordinates"]
        for dry in (True, False):
            with self.subTest(dry=dry), patch.object(sys, "argv", argv + (["--dry-run"] if dry else [])), \
                    patch.object(worker, "make_logger") as logger, patch.object(worker.history, "health"), \
                    patch.object(worker, "public_ip", return_value="192.0.2.1"), \
                    patch.object(worker, "load_keywords", return_value=(["secretword"], "seed")), \
                    patch.object(worker, "pick_kind", return_value="maps"), \
                    patch.object(worker.random, "choice", return_value="secretword"), \
                    patch.object(worker.time, "sleep"):
                worker.main()
                logged = str(logger.mock_calls)
                for private in (*point, "secretword", "人设", "虚拟住址"):
                    self.assertNotIn(private, logged)
                if dry:
                    self.curl.get.assert_not_called()
                else:
                    self.assertEqual(self.curl.get.call_count, 2)
                    for call in self.curl.get.call_args_list:
                        self.assertIn("secretword/@34.0522,-118.2437", call.args[0])
                        self.assertNotIn("Referer", call.kwargs["headers"])

    def test_external_preset_diagnostic_is_explicit(self):
        out = StringIO()
        self.curl.get.return_value = response(text='{"user_agent":"sample"}')
        with patch.object(sys, "argv", ["cli", "fingerprint"]), \
                patch.object(worker, "public_ip", return_value="192.0.2.1"), redirect_stdout(out):
            worker.main()
        self.assertIn("外部预设测试", out.getvalue())
        self.assertIn("披露出口 IP", out.getvalue())
        self.assertEqual(self.curl.get.call_count, 3)
        for call in self.curl.get.call_args_list:
            self.assertIn("impersonate", call.kwargs)
