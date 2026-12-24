"""Managed defaults, manual choices and HTTP failure behavior. No live traffic."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import gip_compat as compat
    import gip_cookies
    import reanchor as worker
    import reanchor_upstream as upstream


SEARCH = "https://www.google.com/search?q=sample+word&hl=en&gl=US"
HK = "https://www.google.com.hk"
IP = "8.8.8.8"


def wrap(target, host=HK):
    return host + "/url?" + urlencode({"q": target})


def reply(status=200, target=None, text="ok", cookie=False):
    fields = [("Location", target)] if target else []
    if cookie:
        fields.append(("Set-Cookie", "NID=value-in-fixture; Secure; Path=/; Max-Age=3600"))
    return SimpleNamespace(status_code=status, text=text, headers=SimpleNamespace(multi_items=lambda: fields))


class ManagedDefaultTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.path = self.state / compat.SETTING
        self.log = Mock()
        env = patch.dict(os.environ, GIP_COMPAT_DEFAULT="1")
        env.start()
        self.addCleanup(env.stop)

    def test_upgrade_notice_and_status_are_read_only_until_first_action(self):
        with redirect_stdout(StringIO()) as text:
            self.assertTrue(compat.update_notice(self.state))
            compat.configure(self.state, None)
        self.assertIn("上游兼容模式将默认开启", text.getvalue())
        self.assertIn("香港站", text.getvalue())
        self.assertIn("24 小时", text.getvalue())
        self.assertIn("gip compat off", text.getvalue())
        self.assertFalse(self.path.exists())
        with patch.dict(os.environ, GIP_COMPAT_DEFAULT=""):
            self.assertIsNone(compat.worker_generation(self.state, self.log))
        self.assertFalse(self.path.exists())
        first = compat.worker_generation(self.state, self.log)
        self.assertRegex(first, "^[0-9a-f]{32}$")
        self.assertEqual(compat.generation(self.state), first)
        self.assertEqual(compat.worker_generation(self.state, self.log), first)
        self.assertFalse(compat.update_notice(self.state))
        self.log.assert_not_called()

    def test_remember_off_even_before_first_round_and_after_cleanup_error(self):
        with redirect_stdout(StringIO()), patch.object(gip_cookies, "clear", return_value=False):
            with self.assertRaises(SystemExit):
                compat.configure(self.state, "off")
        self.assertEqual(json.loads(self.path.read_text(encoding="utf8")), {"version": 1, "enabled": False})
        self.assertFalse(compat.update_notice(self.state))
        self.assertIsNone(compat.worker_generation(self.state, self.log))
        self.log.assert_not_called()
        with redirect_stdout(StringIO()):
            compat.configure(self.state, "on")
        self.assertIsNotNone(compat.worker_generation(self.state, self.log))

    def test_damaged_or_unsafe_setting_never_silently_enables(self):
        for raw in ("", "{}", "garbled", '{"version":2}', '{"version":1,"enabled":true}'):
            self.path.write_text(raw, encoding="utf8")
            self.assertIsNone(compat.worker_generation(self.state, self.log))
            self.assertEqual(self.path.read_text(encoding="utf8"), raw)
            self.assertFalse(compat.update_notice(self.state))
        self.path.unlink()
        self.path.mkdir()
        self.assertIsNone(compat.worker_generation(self.state, self.log))
        self.assertTrue(self.path.is_dir())
        self.log.assert_called()

    def test_manual_disable_before_lazy_initialization_wins(self):
        with redirect_stdout(StringIO()):
            compat.configure(self.state, "off")
        with patch.object(compat, "_preference", side_effect=[("default", None), ("off", None)]):
            self.assertIsNone(compat.worker_generation(self.state, self.log))
        self.assertIsNone(compat.generation(self.state))

    def test_original_enabled_state_reuses_key_and_cache(self):
        token = "8" * 32
        worker.history.save_json(self.path, {"version": 1, "generation": token})
        with patch.object(gip_cookies, "clear") as clear:
            self.assertEqual(compat.worker_generation(self.state, self.log), token)
            self.assertFalse(compat.update_notice(self.state))
            clear.assert_not_called()


class SessionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.region = worker.load_regions()["US-Los_Angeles"]
        self.args = SimpleNamespace(exit_id="exit", ip_version="4", route="dual", share_coordinates=False)
        self.output = StringIO()
        stdout = redirect_stdout(self.output)
        stdout.__enter__()
        self.addCleanup(stdout.__exit__, None, None, None)
        self.assertIsNone(compat.generation(self.state))
        compat.configure(self.state, "on")
        self.token = compat.generation(self.state)
        self.assertTrue(self.token)
        self.client = Mock()
        curl = patch.multiple(worker, create=True, STATE_DIR=self.state, HAVE_CFFI=True, cffi_requests=self.client,
                              CurlOpt=SimpleNamespace(PROXY="proxy", IPRESOLVE="family"),
                              CurlIpResolve=SimpleNamespace(V4=4, V6=6))
        curl.start()
        self.addCleanup(curl.stop)

    def session(self):
        return compat.Session(self.state, self.token, IP, self.region, self.args)

    def test_opt_out_revokes_inflight_saves_and_can_be_repeated(self):
        compat.configure(self.state, "on")
        self.assertEqual(compat.generation(self.state), self.token)
        previous = self.session()
        transport = worker.Transport(ip_version="4")
        transport.session, transport._jars = previous, previous.jars
        self.client.get.return_value = reply(cookie=True)
        transport.get(SEARCH, cookies=True)
        self.assertTrue(previous.save())
        cache = self.state / gip_cookies.FILE
        self.assertTrue(cache.is_file())
        for _ in range(2):
            compat.configure(self.state, "off")
            self.assertIsNone(compat.generation(self.state))
            self.assertTrue(previous.save())
            self.assertFalse(cache.exists())
        compat.configure(self.state, "on")
        self.assertNotEqual(compat.generation(self.state), self.token)
        self.assertTrue(previous.save())
        self.assertFalse(cache.exists())

    def test_upstream_pool_is_scoped_and_location_requires_consent(self):
        pool = upstream.persona_pool_for_ip(IP)
        self.assertEqual(len(pool), 3)
        with patch.object(upstream, "pick_persona", return_value=pool[0]) as select:
            normal = self.session()
            select.assert_called_once_with(pool)
            self.assertEqual((normal.name, normal.preset, normal.ua, normal.platform), pool[0][1:])
            self.assertIsNone(normal.point)
            self.assertIs(normal.map_region(self.region), self.region)
            self.args.share_coordinates = True
            changed = self.session()
            self.assertNotEqual(changed.key, normal.key)
            self.assertEqual(changed.point, upstream.home_for_ip(IP, self.region))
            actual = changed.map_region(self.region)
            for k, value in zip(("lat", "lon"), changed.point):
                self.assertLessEqual(abs(actual[k] - value), 0.000101)
            self.args.share_coordinates = False
            for field, value in (("route", "fixed"), ("ip_version", "6"), ("exit_id", "other")):
                with patch.object(self.args, field, value):
                    self.assertNotEqual(normal.key, self.session().key)
            with patch.dict(self.region, {"code": "CUSTOM-somewhere"}):
                self.assertNotEqual(normal.key, self.session().key)
        with patch.object(upstream, "pick_persona", return_value=pool[1]):
            self.assertNotEqual(normal.key, self.session().key)

    def test_redirect_targets_rebuilt_or_rejected(self):
        def target(value):
            return compat.follow_target("search", SEARCH, SEARCH, {"Location": value})

        path = "/search?q=sample%20word"
        self.assertEqual(target(HK + path + "&gws_rd=cr&ei=private&ved=id"),
                         (HK + "/search?q=sample+word&gws_rd=cr", False))
        self.assertEqual(target(HK + "/?q=private"), (HK + "/", True))
        for value in ("http://www.google.com.hk" + path, "https://www.google.com.hk.example" + path,
                      "https://other@www.google.com.hk" + path, HK + ":8443" + path, HK + "/sorry",
                      HK + "/search?q=changed", HK + path + "&q=sample+word", HK + path + "&gl=HK",
                      HK + path + "&next=https://example.org", HK + path + "#fragment",
                      HK + path + "&%FF", HK + path + "&url=a", HK + path + "\n"):
            with self.subTest(value=value):
                self.assertIsNone(target(value))
        maps = "https://www.google.com/maps/search/test/@34,-118,17z?hl=en&gl=US"
        self.assertIsNone(compat.follow_target("maps", maps, maps, {"location": maps.replace(".com", ".com.hk")}))
        self.assertIsNone(compat.follow_target("maps", maps, maps, {"location": maps.replace("34", "50")}))

    def test_redirect_loop_and_depth_limit(self):
        t = worker.Transport(ip_version="4")
        t.session = self.session()
        for second, expected in ((SEARCH, 2), (HK + "/search?q=sample+word&hl=en", 3)):
            self.client.get.reset_mock()
            self.client.get.side_effect = [reply(302, HK + "/search?q=sample+word"), reply(302, second),
                                           reply(302, SEARCH + "&gws_rd=cr")]
            event, fields = worker._action_response(t, "search", SEARCH, {})
            worker._follow_action(t, "search", SEARCH, {}, event, fields)
            self.assertEqual(self.client.get.call_count, expected)
            self.assertEqual(worker.gip_http.last_event(event)["result"], "redirect")
            stats = dict(attempted=0, succeeded=0, final_succeeded=0, kinds={}, outcomes={}, events=[])
            worker.gip_http.count_action(stats, event)
            self.assertEqual((stats["ordinary_302"], stats["final_succeeded"]), (1, 0))
            reason = "loop" if expected == 2 else "limit"
            self.assertEqual(worker.gip_http.stop_counts(stats["outcomes"]["search"]), {reason: 1})

    def test_search_metadata_is_removed_and_never_replayed(self):
        dest = HK + "/search?q=sample%20word"
        for suffix, clean, reason in (
                ("&sei=secret&sourceid=chrome&ie=UTF-8&extra=secret", "", "extra"),
                ("&gl=us&hl=EN", "&gl=US&hl=en", "locale"),
                ("&ei=secret&gws_rd=ssl,cr", "&gws_rd=ssl%2Ccr", None),
                ("&gws_rd=ssl,new", "", "flags"), ("&", "", "format"),
                ("&" + "&".join(f"x{i}=value" for i in range(15)), "", "extra")):
            with self.subTest(suffix=suffix):
                step, code = compat.search_redirect(SEARCH, SEARCH, {"Location": dest + suffix})
                self.assertEqual(step, (HK + "/search?q=sample+word" + clean, False))
                self.assertEqual(code, reason)
        original = SEARCH.replace("sample+word", "%E7%90%83%E8%B5%9B%2Btest%26test")
        step, code = compat.search_redirect(original, original, {
            "Location": "//google.com.hk:443/search?q=球赛%2btest%26test&client=secret"})
        self.assertEqual(step, ("https://google.com.hk/search?q=%E7%90%83%E8%B5%9B%2Btest%26test", False))
        self.assertEqual(code, "extra")

    def test_hk_wrapper_rebuilds_one_checked_search_without_borrowing_outer_fields(self):
        for word in ("weather", "a+b & c%", "球赛 2026", "C# 语言", "a/b?x=1"):
            fields = urlencode({"q": word, "hl": "en", "gl": "US"})
            src = "https://www.google.com/search?" + fields
            inner = HK + "/search?" + fields
            for host in (HK, "https://google.com.hk", HK + ":443"):
                target = wrap(inner + "&ei=secret-id&opaque=private", host) + "&sa=U&usg=secret-token"
                step, adjustment = compat.search_redirect(src, src, {"Location": target})
                self.assertEqual(step, (inner, False))
                self.assertEqual(adjustment, "extra")
        short = HK + "/search?q=sample+word"
        step, code = compat.search_redirect(SEARCH, SEARCH,
            {"Location": wrap(short) + "&hl=en&gl=US&gws_rd=ssl"})
        self.assertEqual((step, code), ((short, False), None))

    def test_hk_wrapper_rejects_untrusted_or_ambiguous_destinations_without_network_io(self):
        short = HK + "/search?q=sample+word"
        good = wrap(short)
        cases = [
            (HK + "/url?url=private", "wrapper_missing"),
            (good + "&%71=duplicate", "duplicate"),
            (good + "&next=private", "navigation"),
            (good + "&authuser=private", "navigation"),
            (good + "&gl=H%26K", "outer_invalid_gl"),
            (good + "&hl=zh-CN%0Atest", "outer_invalid_hl"),
            (good + "&hl=zh&HL=en", "duplicate"),
            (good + "&gl=HK&gl=US", "duplicate"),
            (good + "#private", "fragment"),
            (good.replace(HK, "https://www.google.com", 1), "path"),
            (wrap("http://www.google.com.hk/search?q=sample+word"), "wrapper_https"),
            (wrap("//www.google.com.hk/search?q=sample+word"), "wrapper_https"),
            (wrap("/search?q=sample+word"), "wrapper_https"),
            (wrap("https://www.google.com.hk.other.invalid/search?q=sample+word"), "wrapper_host"),
            (wrap(SEARCH), "wrapper_host"),
            (wrap(short.replace("https://", "https://private@")), "wrapper_invalid"),
            (wrap(short.replace(".hk/", ".hk:8443/")), "wrapper_invalid"),
            (wrap(short + "#private"), "wrapper_invalid"),
            (wrap(short + "\nprivate"), "wrapper_invalid"),
            (wrap("https://[invalid"), "wrapper_invalid"),
            (wrap(HK + "/"), "wrapper_path"), (wrap(HK + "/%73earch?q=sample+word"), "wrapper_path"),
            (wrap(good), "wrapper_nested"), (wrap(HK + "/search?hl=en"), "query_missing"),
            (wrap(HK + "/search?q=private"), "query_changed"),
            (wrap(short + "&q=sample+word"), "duplicate"),
            (wrap(short + "&hl=zh%26next%3Dx"), "inner_invalid_hl"),
            (wrap(short + "&gl=US%2F"), "inner_invalid_gl"),
            (wrap(short + "&gl=HK&%67l=US"), "duplicate"),
            (wrap(short + "&hl=zh&gl=HK&authuser=1") + "&gl=HK", "navigation"),
            (wrap(short + "&continue=private"), "navigation"),
            (wrap(short + "&next=%FF"), "encoding"),
        ]
        for target, reason in cases:
            with self.subTest(reason=reason):
                fields = {"Location": target}
                item = worker.gip_http.event("search", SEARCH, 302, fields, False)
                worker._follow_action(worker.Transport(), "search", SEARCH, {}, item, fields)
                self.client.get.assert_not_called()
                self.assertEqual(item["stop_reason"], reason)
                rendered = json.dumps(item) + worker.gip_http.describe_action(item)
                for part in ("sample", "private", "other.invalid", "%3A"):
                    self.assertNotIn(part, rendered)
        for kind in ("news", "maps", "eco", "netprobe"):
            self.assertIsNone(compat.follow_target(kind, SEARCH, SEARCH, {"Location": good}))

    def test_wrapper_locale_matrix_only_sends_original_values_present_in_inner_link(self):
        # The same 22b3082 refusal covered all four fields. Vary them
        # independently, including a wrapper with no locale of its own.
        languages = (None, "", "en", "EN", "en-US", "en_US", "zh", "zh-CN", "zh-Hant-HK")
        countries = (None, "", "US", "us", "HK", "CA")
        locales = [{k: v for k, v in (("hl", h), ("gl", g)) if v is not None}
                   for h in languages for g in countries]
        local = {"hl": "en", "gl": "US"}
        base = HK + "/search?q=sample+word"
        for outer in locales:
            for inner in locales:
                target = wrap(base + "&" + urlencode(inner) + ("&" if inner else "") + "source=private")
                target += "&" + urlencode(outer) + ("&" if outer else "") + "usg=private"
                expected = base + "".join(f"&{key}={local[key]}" for key in inner)
                step, label = compat.search_redirect(SEARCH, SEARCH, {"Location": target})
                self.assertEqual(step, (expected, False), (outer, inner))
                self.assertIn(label, worker.gip_http.ADJUST_LABELS)
        self.client.get.assert_not_called()

    def test_wrapper_locale_changes_are_reported_without_weakening_other_checks(self):
        base = HK + "/search?q=sample+word"
        for outer, inner, code in (
                ("&hl=zh-CN", "", "outer_hl"), ("&gl=HK", "", "outer_gl"),
                ("&hl=zh&gl=HK", "", "outer_both"), ("", "&hl=en-US", "inner_hl"),
                ("", "&gl=HK", "inner_gl"), ("", "&hl=zh&gl=HK", "inner_both"),
                ("&hl=zh", "&hl=en-US&gl=HK", "both_layers")):
            step, actual = compat.search_redirect(SEARCH, SEARCH, {"location": wrap(base + inner) + outer})
            self.assertIsNotNone(step)
            self.assertEqual(actual, code)
        # Never invent local fields, even when the reply asserts a locale.
        src = SEARCH.split("&hl=")[0]
        step, _ = compat.search_redirect(src, src, {"location": wrap(base + "&hl=zh&gl=HK")})
        self.assertEqual(step, (base, False))
        for bad in (base.replace("sample+word", "different"), base.replace(".hk", ".hk.other.invalid"),
                    base + "&next=secret", base + "&q=extra", wrap(base)):
            step, _ = compat.search_redirect(SEARCH, SEARCH, {"location": wrap(bad + "&hl=zh") + "&gl=HK"})
            self.assertIsNone(step)
        self.client.get.assert_not_called()

    def test_wrapper_locale_differences_cannot_make_a_redirect_loop_look_successful(self):
        same = HK + "/search?q=sample+word&hl=en&gl=US"
        self.client.get.side_effect = [
            reply(302, wrap(same.replace("gl=US", "gl=HK")) + "&hl=zh"),
            reply(302, wrap(same.replace("hl=en", "hl=zh")) + "&gl=HK"),
        ]
        t = worker.Transport(ip_version="4")
        t.session = self.session()
        event, fields = worker._action_response(t, "search", SEARCH, {})
        worker._follow_action(t, "search", SEARCH, {}, event, fields)
        self.assertEqual([c.args[0] for c in self.client.get.call_args_list], [SEARCH, same])
        self.assertEqual(event["followup"]["stop_reason"], "loop")
        summary = dict(attempted=0, succeeded=0, final_succeeded=0, kinds={}, outcomes={}, events=[])
        worker.gip_http.count_action(summary, event)
        result = summary["outcomes"]["search"]
        self.assertEqual((result["wrapper_seen"], result["wrapper_followed"], result["wrapper_ok"]), (1, 1, 0))
        self.assertEqual(worker.gip_http.adjusted_counts(result), {"both_layers": 1})
        self.assertNotIn("sample", worker.gip_http.describe_action(event))

    def test_hk_wrapped_search_cannot_expand_budget_or_override_a_protected_stop(self):
        short = HK + "/search?q=sample+word"
        self.client.get.side_effect = [reply(302, wrap(short)), reply(302, wrap(short) + "&usg=private")]
        t = worker.Transport(ip_version="6")
        t.session = self.session()
        item, fields = worker._action_response(t, "search", SEARCH, {})
        worker._follow_action(t, "search", SEARCH, {}, item, fields)
        self.assertEqual([call.args[0] for call in self.client.get.call_args_list], [SEARCH, short])
        self.assertEqual(item["followup"]["stop_reason"], "loop")
        summary = dict(attempted=0, succeeded=0, final_succeeded=0, kinds={}, outcomes={}, events=[])
        worker.gip_http.count_action(summary, item)
        self.assertEqual(worker.gip_http.wrapper_counts(summary["outcomes"]["search"]),
                         dict(wrapper_seen=1, wrapper_followed=1, wrapper_ok=0))
        for target in ("https://consent.google.com/m", HK + "/sorry/index"):
            with self.assertRaises(SystemExit) as stopped:
                self.run_worker([reply(302, wrap(target))], [IP])
            self.assertEqual(stopped.exception.code, 3)
            self.assertEqual(self.client.get.call_count, 1)
            self.assertIn("受限停止", self.output.getvalue())

    def test_same_host_language_variant_keeps_probes_without_follow_or_success(self):
        for initial, query, ordinary in (
            (SEARCH, "hl=en-US&gl=US", True),
            (SEARCH.replace("hl=en", "hl=en-US"), "hl=en&gl=US", True),
            (SEARCH, "hl=en-GB&gl=US", False),
            (SEARCH, "hl=en-US&gl=HK", False),
            (SEARCH, "hl=en-US&gl=US&next=private", False),
            (SEARCH, "hl=en-US&gl=US&authuser=1", False),
            (SEARCH, "hl=en-US&hl=en", False),
            (SEARCH, "hl=en-US&gl=US&bad=%", False),
        ):
            first = initial.replace("https://www.google.com", HK)
            target = HK + "/search?q=sample+word&" + query
            with self.subTest(query=query):
                self.client.get.reset_mock()
                self.client.get.side_effect = [reply(302, first), reply(302, target)]
                t = worker.Transport(ip_version="4")
                t.session = self.session()
                item, headers = worker._action_response(t, "search", initial, {})
                worker._follow_action(t, "search", initial, {}, item, headers)
                self.assertEqual(self.client.get.call_count, 2)
                summary = dict(attempted=0, succeeded=0, final_succeeded=0, kinds={}, outcomes={}, events=[])
                worker.gip_http.count_action(summary, item)
                self.assertEqual(summary.get("ordinary_302", 0), int(ordinary))
                self.assertEqual(summary["final_succeeded"], 0)
                self.assertEqual("按普通 302 记录" in worker.gip_http.describe_action(item), ordinary)
        for target in (HK + "/search?q=changed&hl=en-US", "https://google.com.hk/search?q=sample+word&hl=en-US"):
            self.assertFalse(compat.ordinary_language_variant(SEARCH, first, {"location": target}))

    def test_wrapped_refusal_precedes_bad_metadata_and_ambiguous_locations(self):
        good = wrap(HK + "/search?q=sample+word")
        for inner in ("https://consent.google.com/m", HK + "/sorry/index"):
            blocked = wrap(inner) + "&continue=private"
            for values in ([blocked], [good, blocked], [blocked, good], [blocked + "&q=duplicate"]):
                with self.subTest(values=values):
                    response = reply(302)
                    response.headers.multi_items = lambda: [("Location", value) for value in values]
                    self.client.get.reset_mock()
                    self.client.get.side_effect = [response]
                    t = worker.Transport(ip_version="6")
                    item, headers = worker._action_response(t, "search", SEARCH, {})
                    worker._follow_action(t, "search", SEARCH, {}, item, headers)
                    self.assertEqual(item["result"], "blocked")
                    self.assertNotIn("ordinary_302", item)
                    self.assertNotIn("private", json.dumps(item))
                    self.assertEqual(self.client.get.call_count, 1)

    def test_hk_wrapped_search_with_compat_off_never_sends_the_second_request(self):
        compat.configure(self.state, "off")
        with patch.object(worker, "run_session", wraps=worker.run_session) as run:
            with self.assertRaises(SystemExit):
                self.run_worker([reply(302, wrap(HK + "/search?q=sample+word"))], [IP])
        self.assertEqual(self.client.get.call_count, 1)
        stats = run.call_args.args[1].request_summary
        self.assertEqual(stats["ordinary_302"], 1)
        self.assertEqual(stats["events"][0]["stop_reason"], "standard")
        self.assertEqual(stats["outcomes"]["search"]["wrapper_followed"], 0)

    def test_rejection_reasons_are_fixed_and_have_no_user_data(self):
        dest = HK + "/search?q=sample+word"
        for location, code in (
                (None, "location"), (dest + "#secret", "fragment"),
                ("https://private@www.google.com.hk/search", "invalid"),
                (dest.replace("https:", "http:"), "https"),
                (dest.replace(".hk", ".hk.example"), "host"),
                (dest.replace(".hk", ".hk:123"), "port"), (HK + "/secret", "path"),
                (HK + "/search?ei=secret", "query_missing"), (HK + "/search?q=secret", "query_changed"),
                (dest + "&%71=sample+word", "duplicate"), (dest + "&hl=en&HL=en", "duplicate"),
                (dest + "&gl=HK", "locale"), (dest + "&hl=zh", "locale"),
                (dest + "&next=secret", "navigation"), (dest + "&%61uthuser=secret", "navigation"),
                (dest + "&noturl=https%3A%2F%2Fsecret.invalid", "parameter"),
                (dest + "&secret=value%0D%0A", "parameter"), (dest + "&broken%", "encoding"),
                (dest + "&broken=%ff", "encoding"), (dest + "&nested=%252F", "parameter"),
                (dest + "&flag", "encoding"), (dest + "&x" * 33, "length"),
                (dest + "&long=" + "s" * 4608, "length")):
            with self.subTest(code=code):
                t = worker.Transport(ip_version="4")
                t.session = self.session()
                fields = {"Location": location} if location else {}
                item = worker.gip_http.event("search", SEARCH, 302, fields, False)
                worker._follow_action(t, "search", SEARCH, {}, item, fields)
                self.assertEqual(item["stop_reason"], code)
                self.client.get.assert_not_called()
                label = worker.gip_http.describe_action(item)
                self.assertIn(worker.gip_http.STOP_LABELS[code], label)
                for private in ("secret", "sample+word", "noturl", "private@", "nested", "://"):
                    self.assertNotIn(private, json.dumps(item) + label)
        self.assertEqual(compat.search_redirect(SEARCH, SEARCH, {"Location": dest, "location": dest}),
                         (None, "location"))

    def test_non_search_policy_and_protected_stops_are_unchanged(self):
        for kind in ("news", "netprobe", "eco", "maps"):
            self.assertIsNone(compat.follow_target(kind, SEARCH, SEARCH, {"Location": SEARCH + "&extra=value"}))
        for response, expected in ((reply(301, HK + "/search?q=sample+word"), "status"),
                                   (reply(302, "https://consent.google.com/"), None),
                                   (reply(302, HK + "/sorry/"), None), (reply(429), None)):
            self.client.get.reset_mock()
            self.client.get.return_value = response
            t = worker.Transport(ip_version="4")
            t.session = self.session()
            event, fields = worker._action_response(t, "search", SEARCH, {})
            worker._follow_action(t, "search", SEARCH, {}, event, fields)
            self.assertEqual(self.client.get.call_count, 1)
            self.assertEqual(event.get("stop_reason"), expected)
            if expected is None:
                self.assertEqual(event["result"], "blocked")

    def test_homepage_redirect_only_and_reason_redaction(self):
        t = worker.Transport(ip_version="4")
        t.session = self.session()
        self.client.get.side_effect = [reply(302, HK + "/?q=secret"), reply(302, SEARCH)]
        item, fields = worker._action_response(t, "search", SEARCH, {})
        worker._follow_action(t, "search", SEARCH, {}, item, fields)
        self.assertEqual(self.client.get.call_count, 2)
        self.assertEqual(item["followup"]["stop_reason"], "landing")
        summary = dict(attempted=0, succeeded=0, final_succeeded=0, kinds={}, outcomes={}, events=[])
        worker.gip_http.count_action(summary, item)
        out = summary["outcomes"]["search"]
        self.assertEqual(worker.gip_http.stop_counts(out), {"landing": 1})
        self.assertEqual((out["checked"], out["verified"], out["landing_ok"]), (0, 0, 0))
        for bad in ([], "secret", {"secret": 1}, False):
            item["followup"]["stop_reason"] = item["adjustment"] = bad
            self.assertNotIn("secret", worker.gip_http.describe_action(item))

    def test_hk_back_to_home_is_not_a_failed_round_or_completed_search(self):
        t = worker.Transport(ip_version="4")
        t.session = self.session()
        self.client.get.side_effect = [reply(302, HK + "/search?q=sample+word", cookie=True),
                                       reply(302, "https://www.google.com/?q=secret"), reply()]
        event, fields = worker._action_response(t, "search", SEARCH, {})
        worker._follow_action(t, "search", SEARCH, {}, event, fields)
        last = self.client.get.call_args_list[-1]
        self.assertEqual(last.args[0], "https://www.google.com/")
        self.assertNotIn("Cookie", last.kwargs["headers"])
        self.assertNotIn("Referer", last.kwargs["headers"])
        stats = dict(attempted=0, succeeded=0, final_succeeded=0, kinds={}, outcomes={}, events=[])
        worker.gip_http.count_action(stats, event)
        self.assertEqual((stats["ordinary_302"], stats["final_succeeded"]), (1, 0))
        self.assertEqual(stats["outcomes"]["search"]["landing_ok"], 1)

    def test_maintenance_skip_does_not_load_session_or_change_profile(self):
        with patch.object(worker, "decide_maintain", return_value="skip"), patch.object(compat, "Session") as new:
            self.run_worker([], [IP])
            new.assert_not_called()
            self.client.get.assert_not_called()

    def run_worker(self, responses, ips):
        self.client.get.reset_mock()
        self.client.get.side_effect = responses
        with patch.object(worker, "public_ip", side_effect=ips), \
                patch.object(worker, "load_keywords", return_value=(["sample word"], "seed")), \
                patch.object(compat.Session, "kind", return_value="search"), \
                patch.object(worker, "pick_kind", return_value="search"), patch.object(worker.time, "sleep"), \
                patch.object(sys, "argv", ["worker", "run", "--ipv4", "--actions", "1", "--region", "US-Los_Angeles"]):
            worker.main()

    def test_protect_on_followed_refusal_and_exit_change(self):
        for last in (reply(429), reply(302, "https://consent.google.com/"), reply(403),
                     reply(text="unusual traffic from your computer network")):
            with self.assertRaises(SystemExit) as stopped:
                self.run_worker([reply(302, HK + "/search?q=sample+word", cookie=True), last], [IP])
            self.assertEqual(stopped.exception.code, 3)
            self.assertEqual(self.client.get.call_count, 2)
            self.assertFalse((self.state / gip_cookies.FILE).exists())
        with self.assertRaises(SystemExit) as stopped:
            self.run_worker([reply(cookie=True)], [IP, "1.1.1.1"])
        self.assertEqual(stopped.exception.code, 3)
        self.assertFalse((self.state / gip_cookies.FILE).exists())

    def test_compat_success_does_not_replace_independent_probe(self):
        probes = [reply(302, HK + "/"), reply(text='{"INNERTUBE_CONTEXT_GL":"US"}'),
                  reply(text="Not available in your country")]
        self.run_worker([reply(302, HK + "/search?q=sample+word", cookie=True), reply(), *probes], [IP] * 3)
        calls = self.client.get.call_args_list
        self.assertEqual(len(calls), 5)
        self.assertIn("impersonate", calls[0].kwargs)
        self.assertNotIn("Cookie", calls[1].kwargs["headers"])
        self.assertNotIn("Referer", calls[1].kwargs["headers"])
        for call in calls[2:]:
            self.assertNotIn("impersonate", call.kwargs)
            self.assertEqual(call.kwargs["headers"], {"User-Agent": worker.HTTP_USER_AGENT})
        raw = (self.state / worker.history.HISTORY).read_text(encoding="utf-8")
        record = json.loads(raw)
        self.assertEqual(record["requests"]["final_succeeded"], 1)
        self.assertEqual(record["requests"]["succeeded"], 0)
        self.assertEqual(record["verdict"], "PARTIAL")
        self.assertFalse(record["jump"])
        self.assertTrue((self.state / gip_cookies.FILE).is_file())
        for text in (raw, self.output.getvalue(), (self.state / "reanchor.log").read_text(encoding="utf-8")):
            for secret in ("sample", "value-in-fixture", self.token):
                self.assertNotIn(secret, text)
        compat.configure(self.state, "off")
        self.run_worker([reply(cookie=True), *probes], [IP] * 3)
        self.assertNotIn("impersonate", self.client.get.call_args_list[0].kwargs)
        self.assertFalse((self.state / gip_cookies.FILE).exists())
