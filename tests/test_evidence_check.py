"""Synthetic pages and visible footers only. No network access or browser needed."""

import importlib.util
import unittest
from itertools import permutations
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "evidence_check", Path(__file__).resolve().parents[1] / "evidence_check.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class FooterTest(unittest.TestCase):
    def test_ip_location(self):
        cases = (
            ("United States\nSan Jose, CA - From your internet address - Update location",
             "US", "San Jose, CA"),
            ("Japan\nTokyo, Japan\n - From your IP address - Update location\nHelp",
             "JP", "Tokyo, Japan"),
            ("日本\n東京都\n - IP アドレスに基づく - 現在地を更新", "JP", "東京都"),
            ("美国\n圣何塞 - 来自您的 IP 地址 - 更新位置", "US", "圣何塞"),
            ("美国 加利福尼亚州圣何塞 - 是根据您的 IP 地址推断出来的", "US", "加利福尼亚州圣何塞"),
            ("中国\n深圳市 - 是根据您的IP地址推断出来的", "CN", "深圳市"),
            ("香港\n九龍 - 來自您的 IP 位址", "HK", "九龍"),
            ("台灣\n臺北市 - 根據你的 IP 位址推測出來的", "TW", "臺北市"),
            ("San Jose, California • Based on your IP", "US", "San Jose, California"),
            ("Hong Kong SAR, China - From your IP address", "HK", "Hong Kong SAR, China"),
            ("中國香港特別行政區 - 來自你的 IP 位址", "HK", "中國香港特別行政區"),
            ("中国台湾 - 来自您的 IP 地址", "TW", "中国台湾"),
            ("中國 臺灣臺北市 - 根據你的 IP 位址", "TW", "臺北市"),
            ("中国澳门 - 来自您的 IP 地址", "MO", "中国澳门"),
            ("Taipei, Taiwan - Based on your IP", "TW", "Taipei, Taiwan"),
        )
        for text, code, place in cases:
            with self.subTest(text=text):
                self.assertEqual(check.parse_footer(text),
                                 {"country": code, "source": "ip", "place": place})

    def test_regional_names_allow_missing_spaces_after_commas(self):
        for place, expected in (("Hong Kong,China", "HK"), ("Hong Kong SAR ,China", "HK"),
                                ("Macao SAR,China", "MO"), ("Macau,China", "MO"),
                                ("Taipei, Taiwan,China", "TW"), ("Taiwan,Province of China", "TW"),
                                ("香港，中國", "HK"), ("台灣，中國", "TW"), ("澳门，中国", "MO"),
                                ("Beijing,China", "CN")):
            with self.subTest(place=place):
                text = f"{place} - From your IP address"
                self.assertEqual(check.parse_footer(text)["country"], expected)
                self.assertEqual(check.google_signal(f"<footer>{text}</footer>")["country"], expected)

    def test_non_ip_source(self):
        for text, source in (("From your device", "device"), ("来自您的设备", "device"),
                             ("根據你的裝置位置", "device"), ("From your past activity", "activity"),
                             ("根据您过去的活动", "activity"), ("根據您的過往活動", "activity")):
            with self.subTest(text=text):
                location = check.parse_footer(f"Japan - {text}")
                self.assertEqual(location["source"], source)
                self.assertEqual(check.google_signal(f"<footer>Japan - {text}</footer>")["country"], "")

    def test_ambiguous_or_missing(self):
        for text in ("San Jose", "China", "China travel guide - From your IP address",
                     "San Jose - From your IP address", "Beijing - From your IP address",
                     "China, Maine - Based on your IP",
                     "China\nSan Jose, CA - Based on your IP", ""):
            with self.subTest(text=text):
                self.assertEqual(check.parse_footer(text)["country"], "")

    def test_state_or_country_abbreviation_needs_context(self):
        for place, code in (("Berlin, DE", ""), ("Mumbai, IN", ""), ("San Jose, CA", ""),
                            ("Germany\nBerlin, DE", "DE"), ("India\nMumbai, IN", "IN"),
                            ("United States\nBerlin, DE", "US"), ("Canada\nOttawa, ON", "CA")):
            with self.subTest(place=place):
                text = f"{place} - From your IP address"
                self.assertEqual(check.parse_footer(text)["country"], code)
                self.assertEqual(check.google_signal(f"<footer>{text}</footer>")["country"], code)

    def test_country_language_table_has_explicit_country_names(self):
        names = ("AR Argentina|AT Austria|AZ Azerbaijan|BE Belgium|BR Brazil|CH Switzerland|CL Chile|"
                 "CN China|CO Colombia|CZ Czechia|DK Denmark|EE Estonia|EG Egypt|FI Finland|GR Greece|"
                 "HR Croatia|HU Hungary|IE Ireland|IL Israel|IS Iceland|IT Italy|KE Kenya|LT Lithuania|"
                 "LV Latvia|MX Mexico|NO Norway|NZ New Zealand|PE Peru|PK Pakistan|PL Poland|PT Portugal|"
                 "RO Romania|RS Serbia|RU Russia|SE Sweden|SI Slovenia|SK Slovakia|UA Ukraine|UY Uruguay|"
                 "ZA South Africa")
        for pair in names.split("|"):
            code, name = pair.split(" ", 1)
            with self.subTest(name=name):
                text = f"City, {name} - From your IP address"
                self.assertEqual(check.parse_footer(text)["country"], code)

    def test_localized_markers(self):
        for text, expected in (
            ("Roma, Italia - In base al tuo indirizzo IP", "IT"),
            ("Berlin, Deutschland - Anhand deiner IP-Adresse", "DE"),
            ("Ciudad de México, México - Según tu dirección IP", "MX"),
            ("Genève, Suisse - D’après votre adresse IP", "CH"),
            ("Lisboa, Portugal - Com base no seu endereço IP", "PT"),
            ("Amsterdam, Nederland - Op basis van je IP-adres", "NL"),
            ("Warszawa, Polska - Na podstawie Twojego adresu IP", "PL"),
            ("Москва, Россия - По IP-адресу", "RU"),
            ("Київ, Україна - За вашою IP-адресою", "UA"),
            ("서울, 대한민국 - IP 주소 기반", "KR"),
            ("Rome, Italy - IP address settings", ""),
        ):
            with self.subTest(text=text):
                self.assertEqual(check.parse_footer(text)["country"], expected)
                self.assertEqual(check.google_signal(f"<footer>{text}</footer>")["country"], expected)

    def test_multiple_sources_have_the_same_scope_in_html_and_visible_text(self):
        for text, expected, source in (
            ("Japan - From your IP address • China - From your device", "JP", "ip"),
            ("China - From your past activity • Japan - From your IP address", "JP", "ip"),
            ("Japan - From your IP address • Japan - Based on your IP", "JP", "ip"),
            ("Japan - From your IP address • China - Based on your IP", "", "conflict"),
            ("Japan - From your device • China - From your past activity", "", "unknown"),
            ("Japan\nRome, Italy - From your IP address", "", "conflict"),
        ):
            with self.subTest(text=text):
                location = check.parse_footer(text)
                self.assertEqual((location["country"], location["source"]), (expected, source))
                html = f"<footer>{text}</footer>"
                self.assertEqual(check.google_signal(html),
                                 {"country": expected, "source": "footer_ip" if source == "ip" else source})

    def test_does_not_echo_ip_or_coordinates(self):
        for value in ("198.51.100.42", "2001:db8::1", "35.685, 139.76", "A" * 81):
            self.assertEqual(check.parse_footer(value + " - From your IP address")["place"], "")


class SignalTest(unittest.TestCase):
    def test_no_weak_signals(self):
        html = """
            <a href="https://www.google.com.hk/">China www.google.cn</a>
            <p>China - From your IP address</p>
            <pre>"userLocationCountryCode":"CN"</pre>
            <script>{"gl":"CN", "GL":"CN", "countryCode":"CN"}</script>
            <footer><div hidden>China - From your IP address</div>Help</footer>
        """
        for parse in (check.google_signal, check.youtube_signal):
            self.assertEqual(parse(html), {"country": "", "source": "unknown"})

    def test_google_uses_scoped_footer(self):
        html = """
            <main>China - From your IP address</main>
            <div id="fbar"><div>United Kingdom</div>
            <span>London</span> - <span>From your IP&nbsp;address</span></div>
        """
        self.assertEqual(check.google_signal(html), {"country": "GB", "source": "footer_ip"})

    def test_specific_fields(self):
        html = """<!doctype html><html><head>
            <script>{"userLocationCountryCode" : "jp", "contentRegion" : "us",
                     "countryCode":"CN","GL":"CN"}</script></head>
            <body><template><script>{"contentRegion":"CN"}</script></template></body></html>"""
        self.assertEqual(check.google_signal(html), {"country": "JP", "source": "userLocationCountryCode"})
        self.assertEqual(check.youtube_signal(html), {"country": "US", "source": "contentRegion"})
        self.assertEqual(check.youtube_signal('{"INNERTUBE_CONTEXT_GL":"TW"}'),
                         {"country": "TW", "source": "INNERTUBE_CONTEXT_GL"})
        for value in ("123", "1A", "ZZ", "XX"):
            self.assertEqual(check.google_signal('{"userLocationCountryCode":"' + value + '"}')["country"], "")

    def test_explicit_ip_source_survives_agreeing_script(self):
        script = '<script>{"userLocationCountryCode":"JP"}</script>'
        footer = '<footer>Japan - From your IP address</footer>'
        self.assertEqual(check.google_signal(script + footer), {"country": "JP", "source": "footer_ip"})

    def test_conflicting_evidence(self):
        for parse, html in (
            (check.google_signal, '{"userLocationCountryCode":"US","userLocationCountryCode":"CN"}'),
            (check.google_signal, '<script>{"userLocationCountryCode":"JP"}</script>'
                                  '<footer>United States - From your IP address</footer>'),
            (check.google_signal, '<div id="footcnt">Japan - From your IP address'
                                  '<br>China - Based on your IP</div>'),
            (check.youtube_signal, '{"contentRegion":"JP","INNERTUBE_CONTEXT_GL":"HK"}'),
        ):
            with self.subTest(html=html):
                self.assertEqual(parse(html), {"country": "", "source": "conflict"})

    def test_unsupported_overrides_configuration(self):
        config = '<script>ytcfg.set({"INNERTUBE_CONTEXT_GL":"US"});</script>'
        for text in ("not available in your country", "isn't available in your area",
                     "unavailable in your region", "not supported in your country",
                     "您所在国家/地区暂不支持", "您所在的國家/地區暫不支援"):
            with self.subTest(text=text):
                self.assertEqual(check.youtube_signal(config + f"<p>{text}</p>"),
                                 {"country": "", "source": "unsupported"})
        hidden = """
            <script>{"error":"not available in your country"}</script>
            <div aria-hidden="true">not supported in your region</div>
            <div style="display:none">您所在国家/地区暂不支持</div>
        """
        self.assertEqual(check.youtube_signal(config + hidden)["country"], "US")


class VerdictTest(unittest.TestCase):
    def test_requires_complete_agreement(self):
        for readings, expected in (
            (("", "", ""), "UNKNOWN"),
            (("CN", "", ""), "PARTIAL"),
            (("US", "US", ""), "PARTIAL"),
            (("JP", "JP", ""), "PARTIAL"),
            (("JP", "JP", "JP"), "OK"),
            (("US", "US", "US"), "DRIFT"),
            (("CN", "CN", "CN"), "CN_LOCKED"),
            (("CN", "CN", "JP"), "CONFLICT"),
            (("US", "JP", ""), "CONFLICT"),
        ):
            for order in set(permutations(readings)):
                with self.subTest(order=order):
                    self.assertEqual(check.verdict("JP", *order), expected)
        self.assertEqual(check.verdict("CN", "CN", "CN", ""), "PARTIAL")
        self.assertEqual(check.verdict("CN", "CN", "CN", "CN"), "OK")

    def test_two_youtube_signals_cannot_speak_for_google(self):
        self.assertEqual(check.verdict("US", "", "CN", "CN"), "PARTIAL")
        self.assertEqual(check.verdict("US", "CN", "", "CN"), "CN_LOCKED")
        self.assertEqual(check.verdict("US", "CN", "CN", ""), "CN_LOCKED")

    def test_no_target_reports_only_agreement(self):
        for target in ("", None):
            self.assertEqual(check.verdict(target, "CN", "CN", "CN"), "ALIGNED")
            self.assertEqual(check.verdict(target, "US", "US", "US"), "ALIGNED")
            self.assertEqual(check.verdict(target, "CN", "CN", ""), "PARTIAL")
            self.assertEqual(check.verdict(target, "CN", "", "US"), "CONFLICT")
            self.assertEqual(check.verdict(target, "", "", ""), "UNKNOWN")
