"""Exercise the identity report offline. The Linux fixture uses loopback only."""

from contextlib import nullcontext, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import MagicMock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import browser_check
    import identity_check as identity


URL = "http://127.0.0.1:8080/local"
HEADERS = {"ua": "HeadlessChrome/129.0", "language": "en-US"}
STANDARD = {"profile": "standard", "wire": {
    "preset": "standard", "ja3": "d" * 32,
    "ua": identity.hashlib.sha256(identity.reanchor.HTTP_USER_AGENT.encode()).hexdigest()}}
PAGE = {**HEADERS, "platform": "Linux", "timezone": "UTC", "viewport": [1280, 720],
        "screen": [1280, 720], "touch": 0, "webdriver": True, "activated": False,
        "permission": "prompt", "same_exit": True}


class IdentityTest(unittest.TestCase):
    def test_transport_uses_only_loopback_without_proxies_or_redirects(self):
        with patch.object(identity, "_probe_page", return_value=nullcontext((URL, HEADERS))), \
                patch.object(identity.reanchor, "Transport") as transport:
            transport.return_value.get.return_value = (200, {}, "", {})
            self.assertEqual(identity._http_identity("en-US"), HEADERS)
            transport.assert_called_once_with(trust_env=False)
            transport.return_value.get.assert_called_once_with(
                URL, headers={"Accept-Language": "en-US"}, allow_redirects=False)
            transport.return_value.get.return_value = (302, {}, "", {})
            with self.assertRaises(RuntimeError):
                identity._http_identity("en-US")

    def test_browser_only_allows_local_document_and_never_sets_identity(self):
        driver = MagicMock()
        launch = driver.return_value.__enter__.return_value.chromium.launch
        browser = launch.return_value
        browser.version = "129.0"
        context = browser.new_context.return_value
        page = context.new_page.return_value
        page.goto.return_value.status = 200
        page.url = URL
        page.evaluate.return_value = PAGE
        with patch.object(identity, "_probe_page", return_value=nullcontext((URL, HEADERS))), \
                patch.dict(sys.modules, {"playwright.sync_api": MagicMock(sync_playwright=driver)}), \
                patch.dict(os.environ, {"http_proxy": "disabled", "ALL_PROXY": "disabled",
                                       "GITHUB_TOKEN": "private", "XDG_TOKEN": "private",
                                       "LD_LIBRARY_PATH": "/tmp/native", "LC_ALL": "C.UTF-8"}):
            self.assertEqual(identity._browser_identity(), ("129.0", HEADERS, PAGE))
            self.assertEqual(launch.call_args.kwargs["env"], browser_check.chromium_environment())
        kwargs = launch.call_args.kwargs
        self.assertTrue(kwargs["headless"] and kwargs["chromium_sandbox"])
        self.assertIn("--no-proxy-server", kwargs["args"])
        self.assertFalse(any(k.lower().endswith("_proxy") for k in kwargs["env"]))
        self.assertNotIn("private", kwargs["env"].values())
        self.assertEqual(kwargs["env"]["LD_LIBRARY_PATH"], "/tmp/native")
        self.assertEqual(kwargs["env"]["LC_ALL"], "C.UTF-8")
        browser.new_context.assert_called_once_with(service_workers="block")
        context.grant_permissions.assert_not_called()
        context.set_geolocation.assert_not_called()
        page.evaluate.assert_called_once_with(identity._OBSERVE)
        self.assertNotIn("getCurrentPosition", identity._OBSERVE)
        self.assertEqual(context.route.call_args.args[0], "**/*")
        guard = context.route.call_args.args[1]
        for method, url in (("GET", URL), ("POST", URL), ("GET", "https://example.invalid/")):
            route = MagicMock()
            route.request.url, route.request.method = url, method
            guard(route)
            self.assertEqual(route.continue_.called, method == "GET" and url == URL)
            self.assertNotEqual(route.continue_.called, route.abort.called)
        context.close.assert_called_once()
        browser.close.assert_called_once()

    def report(self, browser=None, *, http=None, task=None, point=None, argv=(), active=False):
        out = StringIO()
        family = "6" if "--ipv6" in argv else "4" if "--ipv4" in argv else None
        address = "2001:db8::8" if family == "6" else "192.0.2.8"
        if browser is not None:
            argv = [*argv, "--browser"]
        if point is None:
            point = {"gl": "US", "lat": 34.05, "lon": -118.24, "timezone": "UTC"}
        if http is None:
            http = lambda language: {"ua": identity.reanchor.HTTP_USER_AGENT, "language": language}
        else:
            http = [http]

        def read_browser(address, **settings):
            if isinstance(browser, Exception):
                raise browser
            version, headers, page = browser
            applied = settings if page.get("same_exit") is True else {}
            return version, headers, {"regional": applied, **page}

        with patch.object(identity.reanchor, "public_ip", return_value=address) as public, \
                patch.object(identity.ip_location, "lookup", side_effect=[point]) as geo, \
                patch.object(identity.ip_location, "ZoneInfo"), \
                patch.object(identity.ip_location, "system_timezone", return_value="UTC"), \
                patch.object(identity, "_system_locale", return_value=("C.UTF-8", "")), \
                patch.object(identity.identity_state, "read", return_value=task) as task_reader, \
                patch.dict(os.environ, GIP_ACTIVE="1" if task or active else "0"), \
                patch.object(identity, "_http_identity", side_effect=http), \
                patch.object(identity, "_browser_identity", side_effect=read_browser) as inspect, \
                redirect_stdout(out):
            status = identity.main(argv)
        self.output = out.getvalue()
        if task or active:
            task_reader.assert_called_once_with(identity.reanchor.STATE_DIR,
                                                None if "--offline" in argv else family or "4")
        self.assertNotIn(address, self.output)
        self.assertNotIn("118.24", self.output)
        if "--offline" in argv:
            public.assert_not_called()
            geo.assert_not_called()
        else:
            public.assert_called_once_with(ip_version=family)
            self.assertEqual(geo.call_args.args[1], address)
        if browser is not None:
            inspect.assert_called_once()
            self.assertEqual(inspect.call_args.args, (None if "--offline" in argv else address,))
            self.settings = inspect.call_args.kwargs
            if "--offline" in argv or isinstance(point, Exception):
                self.assertEqual(self.settings, {})
        else:
            inspect.assert_not_called()
        return status

    def test_http_modes_do_not_import_or_start_playwright(self):
        with patch.object(sys, "path", list(sys.path)), patch("builtins.__import__", wraps=__import__) as imports:
            runpy.run_path(identity.__file__)
            for argv in ([], ["--offline"], ["--ipv4"], ["--ipv6"]):
                with self.subTest(argv=argv):
                    self.assertEqual(self.report(argv=argv), 4 if "--offline" in argv else 0, self.output)
                    self.assertIn("HTTP UA 与配置    一致", self.output)
                    self.assertIn("未启动浏览器", self.output)
                    self.assertNotIn("浏览器检查未完成", self.output)
            self.assertFalse(any(call.args[0].split(".")[0] in {"playwright", "browser_check"}
                                 for call in imports.call_args_list))

    def test_http_only_keeps_differences_and_incomplete_results(self):
        self.assertEqual(self.report(http=HEADERS), 3)
        self.assertIn("HTTP UA 与配置    有差异", self.output)
        self.assertNotIn(HEADERS["ua"], self.output)
        self.assertEqual(self.report(active=True, argv=["--ipv6"]), 4)
        self.assertIn("IPv6", self.output)
        self.assertEqual(self.report(point=identity.ip_location.ExitMismatch("出口不符")), 3)
        self.assertEqual(self.report(point=identity.ip_location.LocationError("限流")), 4)

    def test_task_transport_profile_is_not_the_standard_loopback_ua(self):
        task = {"mode": "ip", "family": "6", "observed": "2026-12-20T08:00:00+00:00",
                "country": "US", "language": "en-US", "source": "preset",
                "exit_id": identity.hashlib.sha256(b"2001:db8::8").hexdigest()[:16]}
        for profile, label in (({}, "摘要未记录有效预设"),
                               ({"profile": "standard"}, "标准 HTTP"),
                               ({"profile": "iphone-safari"}, "上游内置 Safari（iOS）"),
                               ({"profile": "private"}, "摘要未记录有效预设")):
            with self.subTest(label=label):
                self.assertEqual(self.report(task={**task, **profile}, argv=["--ipv6"]), 4)
                self.assertIn("任务传输预设   " + label, self.output)
                self.assertIn("标准 HTTP 客户端回环自检", self.output)
                self.assertIn("HTTP UA 与配置    一致", self.output)
                self.assertNotIn("private", self.output)
                self.assertIn("未实测后台 UA 或 TLS 指纹", self.output)
                self.assertNotIn("Mozilla/", self.output)
                self.assertNotIn("TLS 指纹 JA3", self.output)

    def test_missing_or_ambiguous_http_language_does_not_certify_agreement(self):
        for language in ("", "*", "en-US,fr", "en-US;q=0", "en;q=1.5"):
            with self.subTest(language=language):
                request = {"ua": identity.reanchor.HTTP_USER_AGENT, "language": language}
                self.assertEqual(self.report(http=request), 4)
                self.assertIn("HTTP 语言与配置    无法确定", self.output)
        self.assertEqual(self.report(http=dict(HEADERS, language="")), 3)
        self.assertIn("HTTP UA 与配置    有差异", self.output)
        self.assertIn("HTTP 语言与配置    无法确定", self.output)
        self.assertEqual(self.report(http={"ua": identity.reanchor.HTTP_USER_AGENT, "language": "fr"}), 3)
        self.assertIn("HTTP 语言与配置    有差异", self.output)

    def test_ipv6_browser_compares_against_ipv6_http_and_task(self):
        task = {**STANDARD, "mode": "ip", "family": "6", "observed": "2026-12-20T08:00:00+00:00",
                "country": "US", "language": "en-US", "source": "preset",
                "exit_id": identity.hashlib.sha256(b"2001:db8::8").hexdigest()[:16]}
        self.assertEqual(self.report(task=task, argv=["--ipv6"]), 0)
        self.assertIn("任务与本次 HTTP 出口    一致", self.output)
        self.assertEqual(self.report(("129.0", HEADERS, dict(PAGE, same_exit=False)),
                                     task=task, argv=["--ipv6"]), 3)
        self.assertIn("浏览器与 HTTP 出口    有差异", self.output)
        self.assertIn("出口与浏览器时区    无法确定", self.output)

    def test_reports_browser_signals_and_header_mismatch(self):
        self.assertEqual(self.report(("129.0", HEADERS, PAGE)), 0, self.output)
        for text in ("navigator.webdriver", "合成检查", "尚未授权", "UTC", "Linux", "1280×720"):
            self.assertIn(text, self.output)
        self.assertEqual(self.report(("129.0", HEADERS, dict(PAGE, ua="different"))), 3)
        self.assertIn("浏览器请求与页面 UA    有差异", self.output)
        self.assertEqual(self.report(("129.0", HEADERS, PAGE), http=HEADERS), 3)

    def test_incomplete_results_do_not_expose_errors(self):
        self.assertEqual(self.report(ImportError("private path")), 4)
        self.assertIn("浏览器检查未完成", self.output)
        self.assertIn("菜单 8", self.output)
        self.assertNotIn("private", self.output)
        self.assertEqual(self.report(ImportError(), http=HEADERS), 3)
        self.assertEqual(self.report(RuntimeError("private browser")), 1)
        self.assertEqual(self.report(http=OSError("private path")), 1)
        self.assertNotIn("private", self.output)
        self.assertIn("HTTP 实测未完成", self.output)

    def test_quality_weight_and_ambiguous_values(self):
        for header, status in (("fr;q=0.2,en-US;q=1.0", 0), ("en-US;q=0,fr;q=1.0", 3),
                               ("en-us,en;q=0.9", 0), ("fr", 3), ("", 4),
                               ("*;q=1,en;q=0.5", 4), ("en-US,fr", 4), ("en-US;q=0", 4),
                               ("en-US;q=1.5", 4), ("en-US;q=1.0000", 4)):
            with self.subTest(header=header):
                self.assertEqual(self.report(("129.0", dict(HEADERS, language=header), PAGE)), status)
        self.assertEqual(self.report(("129.0", HEADERS, dict(PAGE, languages=["fr", "en-US"]))), 3)

    def test_online_uses_actual_country_and_timezone_never_sample(self):
        rome = {"lat": 41.9028, "lon": 12.4964, "gl": "IT", "timezone": "Europe/Rome"}
        self.assertEqual(self.report(("129.0", HEADERS, PAGE), point=rome, argv=["--ipv4"]), 3)
        self.assertIn("it-IT", self.output)
        self.assertIn("Europe/Rome", self.output)
        self.assertEqual(self.settings, {"locale": "it-IT", "timezone_id": "Europe/Rome"})
        self.assertIn("出口与运行环境时区    有差异", self.output)
        self.assertNotIn("洛杉矶", self.output)
        self.assertNotIn("41.9028", self.output)
        self.assertEqual(self.report(("129.0", HEADERS, dict(PAGE, same_exit=False))), 3)
        self.assertIn("出口与浏览器时区    无法确定", self.output)

    def test_localized_session_reports_host_separately_and_never_fakes_success(self):
        point = {"lat": 41.90, "lon": 12.49, "gl": "IT", "timezone": "Europe/Rome"}
        headers = dict(HEADERS, language="it-IT,it;q=0.9")
        page = dict(PAGE, language="it-IT", timezone="Europe/Rome", languages=["it-IT"])
        self.assertEqual(self.report(("129.0", headers, page), point=point), 3)
        for line in ("出口与浏览器时区    一致", "浏览器首选语言与页面语言    一致",
                     "出口与运行环境时区    有差异", "出口语言参考与页面语言    一致"):
            self.assertIn(line, self.output)
        self.assertEqual(self.report(("129.0", HEADERS, dict(PAGE, regional={}))), 4)
        self.assertIn("浏览器未接受地区设置", self.output)
        self.assertEqual(self.report(("129.0", HEADERS, dict(PAGE, same_exit=False))), 3)
        self.assertNotIn("本次会话设置", self.output)

    def test_invalid_or_absent_timezone_does_not_prevent_language_selection(self):
        for zone in (None, "../outside", "/etc/localtime", "UTC\n"):
            point = {"lat": 41.90, "lon": 12.49, "gl": "IT", "timezone": zone}
            self.report(("129.0", HEADERS, PAGE), point=point, argv=["--ipv6"])
            self.assertEqual(self.settings, {"locale": "it-IT"})

    def test_no_task_or_manual_location_can_substitute_for_the_current_browser_exit(self):
        task = {"mode": "manual", "family": "4", "observed": "2026-12-20T08:00:00+00:00",
                "country": "CA", "language": "fr-CA,fr;q=0.9", "source": "manual",
                "exit_id": "0" * 16, "expected_country": "GB"}
        self.assertEqual(self.report(("129.0", HEADERS, PAGE), task=task), 3)
        self.assertEqual(self.settings, {"locale": "en-US", "timezone_id": "UTC"})
        self.report(("129.0", HEADERS, PAGE), point={"gl": "ZZ", "lat": 0, "lon": 0, "timezone": "UTC"})
        self.assertEqual(self.settings, {"timezone_id": "UTC"})

    def test_failed_lookup_never_falls_back_to_a_city(self):
        error = identity.ip_location.LocationError("出口地址不符")
        self.assertEqual(self.report(("129.0", HEADERS, PAGE), point=error), 4)
        self.assertIn("出口地址不符", self.output)
        self.assertIn("配置语言       未指定", self.output)
        with patch.object(identity.reanchor, "public_ip", return_value="unknown"), \
                patch.object(identity.ip_location, "lookup") as lookup, redirect_stdout(StringIO()):
            self.assertEqual(identity._exit_region(None), (None, None))
            lookup.assert_not_called()

    def test_known_exit_conflict_is_a_difference_even_if_country_is_unknown(self):
        mismatch = identity.ip_location.ExitMismatch("定位服务看到的出口 IP 与预期地址不符。")
        self.assertEqual(self.report(("129.0", HEADERS, PAGE), point=mismatch), 3)
        self.assertIn("两个查询服务的出口    有差异", self.output)
        self.assertIn("出口地区    无法确定", self.output)
        self.assertIn("配置语言       未指定", self.output)
        unavailable = identity.ip_location.LocationError("IP 定位服务已限流。")
        self.assertEqual(self.report(("129.0", HEADERS, PAGE), point=unavailable), 4)
        self.assertNotIn("存在差异", self.output)

    def test_expected_country_distinct_from_resolved_country_and_content(self):
        task = {**STANDARD, "mode": "ip", "family": "4", "observed": "2026-12-20T08:00:00+00:00",
                "country": "US", "language": "en-US,en;q=0.9", "source": "preset",
                "exit_id": identity.hashlib.sha256(b"192.0.2.8").hexdigest()[:16]}
        for expected, status in (("CA", 3), ("US", 0), (None, 0)):
            with self.subTest(expected=expected):
                current = dict(task, expected_country=expected)
                self.assertEqual(self.report(("129.0", HEADERS, PAGE), task=current), status)
                self.assertIn("任务定位国家   US", self.output)
                self.assertIn("任务期望国家   " + (expected or "未指定"), self.output)
                self.assertIn("未核实城市或手动坐标", self.output)
                if expected == "CA":
                    self.assertIn("期望国家与当前出口国家    有差异", self.output)
                    self.assertIn("配置语言       en-US", self.output)
        self.assertEqual(self.report(("129.0", HEADERS, PAGE), task=task), 0)
        self.assertIn("旧版摘要未记录", self.output)
        self.assertEqual(self.report(("129.0", HEADERS, PAGE), task=dict(task, expected_country="CA"),
                                     argv=["--offline"]), 0)
        self.assertNotIn("期望国家与当前出口国家", self.output)

    def test_offline_uses_no_network_and_no_fixed_region(self):
        self.assertEqual(self.report(("129.0", HEADERS, PAGE), argv=["--offline"]), 4)
        self.assertIn("离线自检", self.output)
        self.assertIn("配置语言       未指定", self.output)
        self.assertIn("HTTP 语言与配置    无法确定", self.output)
        self.assertNotIn("本次已核对的项目一致", self.output)

    def test_running_task_changes_and_missing_snapshot(self):
        task = {"mode": "manual", "family": "4", "observed": "2026-12-20T08:00:00+00:00",
                "country": "CA", "language": "fr-CA,fr;q=0.9", "source": "manual", "exit_id": "0"*16,
                "expected_country": "CA"}
        self.assertEqual(self.report(task=task), 3)
        self.assertIn("任务与本次 HTTP 出口    有差异", self.output)
        self.assertIn("任务国家与当前出口国家    无法确定", self.output)
        self.assertIn("期望国家与当前出口国家    无法确定", self.output)
        self.assertIn("fr-CA", self.output)
        self.assertNotIn(task["exit_id"], self.output)
        same = dict(task, exit_id=identity.hashlib.sha256(b"192.0.2.8").hexdigest()[:16])
        self.assertEqual(self.report(task=same), 3)
        self.assertIn("任务国家与当前出口国家    有差异", self.output)
        self.assertIn("期望国家与当前出口国家    有差异", self.output)
        self.assertEqual(self.report(("129.0", HEADERS, PAGE), active=True), 4)

    def test_browser_egress_is_checked_without_following_redirects(self):
        page = MagicMock()
        for body, expected in (("192.0.2.1", True), ("192.0.2.2", False), ("%scope", None),
                               ("invalid", None), ("x" * 100, None)):
            page.evaluate.return_value = body
            self.assertIs(identity._browser_exit(page, "192.0.2.1"), expected)
            self.assertIn("redirect:'error'", page.evaluate.call_args.args[0])
        page.evaluate.side_effect = RuntimeError("private")
        self.assertIsNone(identity._browser_exit(page, "192.0.2.1"))

    @unittest.skipUnless(os.environ.get("REANCHOR_BROWSER_TEST") == "1", "optional Chromium fixture")
    def test_actual_http_and_chromium_report_only_on_loopback(self):
        out = StringIO()
        with patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:1",
                                    "ALL_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}), \
                patch.object(identity.reanchor, "public_ip", side_effect=AssertionError), \
                redirect_stdout(out):
            self.assertIn(identity.main(["--offline", "--browser"]), (0, 3, 4), out.getvalue())
        self.assertIn(identity.reanchor.HTTP_USER_AGENT, out.getvalue())
        self.assertIn("浏览器请求与页面 UA    一致", out.getvalue())
        available = identity._system_locale()[1]
        self.assertIn("HTTP 语言与配置    " + ("一致" if available else "无法确定"), out.getvalue())

    @unittest.skipUnless(os.environ.get("REANCHOR_BROWSER_TEST") == "1", "optional Chromium fixture")
    def test_real_chromium_online_flow_with_an_intercepted_egress_endpoint(self):
        from playwright.sync_api import BrowserContext
        original = BrowserContext.route
        hits = []
        responses = ["192.0.2.8"] * 6 + ["192.0.2.9"]

        def install_guard(context, pattern, guard):
            def intercept(route):
                if route.request.url == identity._IP:
                    hits.append(route.request.method)
                    route.fulfill(status=200, content_type="text/plain", body=responses[len(hits)-1])
                else:
                    guard(route)
            return original(context, pattern, intercept)

        before = {k: os.environ.get(k) for k in ("LANG", "TZ", "LC_ALL")}
        with patch.object(BrowserContext, "route", install_guard):
            for locale, zone in (("it-IT", "Europe/Rome"), ("en-US", "America/Los_Angeles")):
                with self.subTest(locale=locale):
                    _, headers, page = identity._browser_identity("192.0.2.8", locale=locale, timezone_id=zone)
                    self.assertIs(page["same_exit"], True)
                    self.assertTrue(page["rechecked"])
                    self.assertEqual(page["timezone"], zone)
                    self.assertEqual(page["language"], locale)
                    self.assertEqual(page["languages"][0], locale)
                    self.assertEqual(identity.preferred_language(headers["language"]), locale.lower())
                    self.assertEqual(headers["ua"], page["ua"])
                    self.assertTrue(page["webdriver"])
                    self.assertNotEqual(page["permission"], "granted")
                    print("Verified isolated Chromium locale, language header and timezone", locale, zone)
            _, _, page = identity._browser_identity("192.0.2.7", locale="it-IT", timezone_id="Europe/Rome")
            self.assertIs(page["same_exit"], False)
            self.assertEqual(page["regional"], {})
            self.assertFalse(page["rechecked"])
            _, _, page = identity._browser_identity("192.0.2.8", locale="it-IT", timezone_id="Europe/Rome")
            self.assertIs(page["same_exit"], False)
            self.assertTrue(page["rechecked"])
        self.assertEqual(hits, ["GET"] * 7)
        self.assertEqual(before, {k: os.environ.get(k) for k in before})
