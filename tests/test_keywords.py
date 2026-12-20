"""Exercise keyword refresh, failure handling and diagnostics without any network traffic."""

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT), *sys.path]):
    import gip_keywords as kw
    import reanchor


class KeywordsTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.state = self.base / "state"
        self.state.mkdir()
        self.path = self.state / "kw_US.json"
        self.seed = self.base / "seed_keywords/kw_US.txt"
        self.seed.parent.mkdir()
        self.seed.write_text("FIRST\nlocal-only 2026\nthird\n", encoding="utf-8")
        self.log = Mock()
        self.fetch = Mock(return_value=["first"])

    def load(self, code="US"):
        return kw.load(self.base, self.state, {"country": code}, self.log, self.fetch)

    def report(self, code=None):
        output = StringIO()
        with redirect_stdout(output):
            kw.report(self.base, self.state, code,
                      regions={"city": {"country": "US", "hl": "en-US"}}, map_terms={})
        return output.getvalue()

    def test_mixed_sources_sanitized_before_caching_and_counted_without_terms(self):
        self.fetch.return_value = ["  first ", "ＦＩＲＳＴ", "a   b", "a b", " ", "\n", "bad\x00",
                                   "bad\u202e", "a" * (kw.MAX_LENGTH + 1), None]
        actual = ["first", "a b", "local-only 2026", "third"]
        self.assertEqual(self.load(), (actual, "trends+seed"))
        self.assertEqual(self.load(), (actual, "cache"))
        self.fetch.assert_called_once()
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(data["words"], ["first", "a b"])
        self.assertEqual((data["duplicates"], data["rejected"]), (2, 6))
        output = self.report()
        for text in ("热搜 2 条，种子 2 条", "合计 4 条", "含年份待复核 1 条", "地图设施词"):
            self.assertIn(text, output)
        for private in ("first", "local-only", "third", "bad"):
            self.assertNotIn(private, output + str(self.log.call_args_list))

    def test_shared_ttl_and_country_alias(self):
        now = time.time() + 2
        with patch.object(kw.time, "time", return_value=now) as clock:
            self.assertEqual(self.load("gb"), (["first"], "trends-live"))
            self.assertTrue((self.state / "kw_UK.json").is_file())
            clock.return_value = now + kw.TTL - 1
            self.assertEqual(self.load("UK"), (["first"], "cache"))
            self.fetch.assert_called_once()
            clock.return_value = now + kw.TTL
            self.assertEqual(self.load("GB"), (["first"], "trends-live"))
            self.assertEqual(self.fetch.call_count, 2)
            self.assertIn("国家 GB", self.report("uk"))

    def test_legacy_list_rejects_future_and_expired_cache_and_sanitizes_without_rewriting(self):
        old = json.dumps(["first", "FIRST", 0, "x\ty"] + [str(i) for i in range(101)])
        self.path.write_text(old)
        words, source = self.load()
        self.assertEqual((len(words), words[0], words[1], source), (100, "first", "0", "cache-legacy"))
        self.fetch.assert_not_called()
        self.assertEqual(self.path.read_text(), old)
        self.assertIn("数量未知", self.report())
        for offset in (-kw.TTL - 5, 3600):
            self.path.write_text(old)
            at = time.time() + offset
            os.utime(self.path, (at, at))
            self.assertEqual(self.load()[1], "trends+seed")
        self.assertEqual(self.fetch.call_count, 2)

    def test_refresh_failure_backoff_with_seeds_and_no_private_detail(self):
        self.fetch.side_effect = kw.RefreshError("private address and content")
        now = time.time() + 2
        with patch.object(kw.time, "time", return_value=now) as clock:
            self.assertEqual(self.load()[1], "seed")
            clock.return_value = now + kw.BACKOFF - 1
            self.assertEqual(self.load()[1], "seed")
            self.fetch.assert_called_once()
            self.assertNotIn("private", self.path.read_text() + self.report() + str(self.log.call_args_list))
            clock.return_value = now + kw.BACKOFF
            self.fetch.side_effect = None
            self.assertEqual(self.load()[1], "trends+seed")
            self.assertEqual(self.fetch.call_count, 2)

    def test_packaged_seeds_cover_all_languages_and_work_during_an_outage(self):
        regions = reanchor.load_regions()
        presets = {kw._country(region["country"]) for region in regions.values()}
        supported = presets | {kw._country(code) for code in reanchor.COUNTRY_LANGUAGE}
        self.fetch.side_effect = kw.RefreshError("network")
        total = 0
        with patch("socket.socket", side_effect=AssertionError("offline only")):
            for code in sorted(supported):
                with self.subTest(country=code):
                    path = ROOT / "seed_keywords" / f"kw_{code}.txt"
                    expected = path.read_text(encoding="utf-8").splitlines()
                    self.assertGreaterEqual(len(expected), 16)
                    self.assertLessEqual(len(expected), kw.MAX_WORDS)
                    total += len(expected)
                    region = {"country": code}
                    for _ in range(2):
                        words, source = kw.load(ROOT, self.state, region, self.log, self.fetch)
                        self.assertEqual(source, "seed")
                        self.assertEqual(words, expected)
                    snap = json.loads((self.state / f"kw_{code}.json").read_text(encoding="utf-8"))
                    self.assertEqual(snap["words"], [])
                    self.assertEqual(snap["error"], "network")
            self.assertEqual(self.fetch.call_count, len(supported))
            out = StringIO()
            with redirect_stdout(out):
                kw.report(ROOT, self.state, regions=regions, map_terms=reanchor.MAP_LOCAL_TERMS,
                          country_languages=reanchor.COUNTRY_LANGUAGE)
        self.assertIn(f"预设国家及地区种子覆盖 {len(presets)}/{len(presets)}", out.getvalue())
        self.assertIn(f"全部适配国家及地区种子覆盖 {len(supported)}/{len(supported)} 共 {total} 条",
                      out.getvalue())
        self.assertNotIn("无可用本地种子", out.getvalue())

    def test_report_distinguishes_country_fallback_from_presets_and_handles_missing_files(self):
        regions = {"city": {"country": "US", "hl": "en-US"}}
        extra = {"US": "fr", "IT": "it-IT", "GB": "en-GB", "UK": "en-GB"}
        out = StringIO()
        with redirect_stdout(out):
            kw.report(self.base, self.state, regions=regions, map_terms={"en": ()}, country_languages=extra)
        self.assertIn("预设国家及地区种子覆盖 1/1 共 3 条", out.getvalue())
        self.assertIn("全部适配国家及地区种子覆盖 1/3 共 3 条", out.getvalue())
        self.assertIn("缺少地图设施词的全部适配语言 1 种", out.getvalue())
        self.assertIn("无可用本地种子 GB、IT", out.getvalue())
        self.assertNotIn("local-only", out.getvalue())
        self.assertEqual(list(self.state.iterdir()), [])

    def test_invalid_and_empty_rss_do_not_create_empty_queries(self):
        self.fetch.return_value = ["  ", "\x01", ""]
        self.assertEqual(self.load("IT"), ([], "none"))
        self.assertIn("无有效词条", self.report("IT"))
        self.fetch.side_effect = kw.RefreshError("HTTP 503")
        self.assertEqual(self.load("BR"), ([], "none"))
        self.assertIn("HTTP 503", self.report("BR"))

    def test_protective_stops_do_not_use_seeds_or_record_retry(self):
        self.fetch.side_effect = SystemExit(3)
        with self.assertRaises(SystemExit) as caught:
            self.load()
        self.assertEqual(caught.exception.code, 3)
        self.assertFalse(self.path.exists())

    def test_cache_write_failure_keeps_round_available(self):
        with patch.object(kw.history, "save_json", side_effect=OSError("private")):
            self.assertEqual(self.load()[1], "trends+seed")
        self.assertFalse(self.path.exists())
        self.assertIn("缓存未写入", str(self.log.call_args_list))
        self.assertNotIn("private", str(self.log.call_args_list))

    def test_offline_report_lists_ten_recent_countries_or_one_explicit_country(self):
        for i, code in enumerate(("US", "CA", "HK", "MX", "AR", "BR", "NZ", "DE", "FR", "AU", "TH")):
            path = self.state / f"kw_{code}.json"
            path.write_text('["example"]')
            stamp = time.time() - 100 + i
            os.utime(path, (stamp, stamp))
        with patch("socket.socket", side_effect=AssertionError("offline only")):
            output = self.report()
            self.assertEqual(output.count("国家 "), 10)
            self.assertNotIn("国家 US", output)
            self.assertLess(output.index("国家 TH"), output.index("国家 CA"))
            explicit = self.report("us")
            self.assertIn("国家 US", explicit)
            self.assertIn("预设语言缺少地图设施词", explicit)
            self.assertNotIn("国家 CA", explicit)
            self.assertNotIn("example", output + explicit)

    def test_unreadable_and_stale_data_are_not_sent_or_displayed(self):
        initial = self.report()
        self.assertIn("暂无词库缓存", initial)
        self.assertIn("预设国家及地区种子覆盖 1/1 共 3 条", initial)
        self.assertIn("缺少地图设施词的预设语言 1 种", initial)
        self.assertIn("本地种子 3 条", self.report("us"))
        self.assertEqual(list(self.state.iterdir()), [])
        with self.assertRaises(SystemExit):
            self.report("../private")
        self.load()
        data = json.loads(self.path.read_text())
        for raw in (b"\xff", b" " * (kw.MAX_FILE_BYTES + 1), b"[" * 3000,
                    json.dumps(dict(data, country="CA")).encode(),
                    json.dumps(dict(data, updated=time.time() + 60)).encode()):
            self.path.write_bytes(raw)
            self.assertIn("无有效缓存", self.report("US"))
            self.assertEqual(self.load()[1], "trends+seed")

    @unittest.skipUnless(sys.platform == "linux", "Linux owner, links and special files")
    def test_links_and_fifo_are_not_read_or_replaced(self):
        other = self.base / "private"
        other.write_text('["private"]')
        for action in (lambda: self.path.symlink_to(other), lambda: self.path.hardlink_to(other),
                       lambda: os.mkfifo(self.path)):
            action()
            stat = self.path.lstat()
            self.assertEqual(self.load()[1], "trends+seed")
            self.assertEqual(stat.st_ino, self.path.lstat().st_ino)
            self.assertNotIn("private", self.report("US"))
            self.assertEqual(other.read_text(), '["private"]')
            self.path.unlink()
