"""Synthetic pages and visible footers only. No network access or browser needed."""

import importlib.util
import unittest
from itertools import permutations
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "evidence_check", Path(__file__).resolve().parents[1] / "evidence_check.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

labels_spec = importlib.util.spec_from_file_location("browser_labels", Path(check.__file__).with_name("browser_labels.py"))
labels = importlib.util.module_from_spec(labels_spec)
labels_spec.loader.exec_module(labels)


# Offline interface examples. An exact button name is separate from the
# attribution needed to accept a country. Neither is proof of online coverage.
SAMPLES = (
    ("ar", "EG", "مصر", "من عنوان IP الخاص بك", "موقعك"),
    ("az", "AZ", "Azərbaycan", "IP ünvanınıza əsasən", "Məkanınız"),
    ("bg", "BG", "България", "От IP адреса ви", "Моето местоположение"),
    ("cs", "CZ", "Česko", "Podle vaší IP adresy", "Moje poloha"),
    ("da", "DK", "Danmark", "Ud fra din IP-adresse", "Din placering"),
    ("de", "DE", "Deutschland", "Anhand Ihrer IP-Adresse", "Mein Standort"),
    ("el", "GR", "Ελλάδα", "Με βάση τη διεύθυνση IP σας", "Η τοποθεσία σας"),
    ("en", "US", "United States", "From your IP address", "Your location"),
    ("es", "MX", "México", "Según tu dirección IP", "Tu ubicación"),
    ("et", "EE", "Eesti", "Teie IP-aadressi põhjal", "Teie asukoht"),
    ("fi", "FI", "Suomi", "IP-osoitteesi perusteella", "Oma sijainti"),
    ("fr", "FR", "France", "D’après votre adresse IP", "Votre position"),
    ("he", "IL", "ישראל", "לפי כתובת ה־IP שלך", "המיקום שלך"),
    ("hr", "HR", "Hrvatska", "Na temelju vaše IP adrese", "Moja lokacija"),
    ("hu", "HU", "Magyarország", "Az IP-címed alapján", "Saját pozíció"),
    ("id", "ID", "Indonesia", "Berdasarkan alamat IP Anda", "Lokasi Anda"),
    ("is", "IS", "Ísland", "Byggt á IP-tölunni þinni", "Staðsetning þín"),
    ("it", "IT", "Italia", "In base al tuo indirizzo IP", "La tua posizione"),
    ("ja", "JP", "日本", "IP アドレスに基づく", "現在地"),
    ("ko", "KR", "대한민국", "IP 주소 기반", "내 위치"),
    ("lt", "LT", "Lietuva", "Pagal jūsų IP adresą", "Jūsų vieta"),
    ("lv", "LV", "Latvija", "Pamatojoties uz jūsu IP adresi", "Jūsu atrašanās vieta"),
    ("mn", "MN", "Монгол Улс", "Таны IP хаягаас", "Таны байршил"),
    ("nb", "NO", "Norge", "Basert på IP-adressen din", "Posisjonen din"),
    ("nl", "NL", "Nederland", "Op basis van je IP-adres", "Je locatie"),
    ("pl", "PL", "Polska", "Na podstawie twojego adresu IP", "Twoja lokalizacja"),
    ("pt", "BR", "Brasil", "Com base no seu endereço IP", "Sua localização"),
    ("ro", "RO", "România", "Pe baza adresei tale IP", "Locația ta"),
    ("ru", "RU", "Россия", "По вашему IP-адресу", "Моё местоположение"),
    ("sk", "SK", "Slovensko", "Podľa vašej adresy IP", "Vaša poloha"),
    ("sl", "SI", "Slovenija", "Na podlagi vašega naslova IP", "Vaša lokacija"),
    ("sr", "RS", "Србија", "На основу ваше IP адресе", "Ваша локација"),
    ("sv", "SE", "Sverige", "Baserat på din IP-adress", "Din plats"),
    ("th", "TH", "ประเทศไทย", "จากที่อยู่ IP ของคุณ", "ตำแหน่งของคุณ"),
    ("tr", "TR", "Türkiye", "IP adresinizden", "Konumunuz"),
    ("uk", "UA", "Україна", "За вашою IP-адресою", "Ваше місцезнаходження"),
    ("ur", "PK", "پاکستان", "آپ کے IP پتے سے", "آپ کا مقام"),
    ("vi", "VN", "Việt Nam", "Dựa trên địa chỉ IP của bạn", "Vị trí của bạn"),
    ("zh", "TW", "臺灣", "根據您的 IP 位址", "我的位置"),
)


class BrowserLabelTest(unittest.TestCase):
    def test_button_must_be_a_whole_localized_label(self):
        self.assertEqual(set(labels._LOCATION_NAMES), {row[0] for row in SAMPLES})
        for lang, _, _, _, label in SAMPLES:
            with self.subTest(lang=lang):
                self.assertRegex(label, labels.LOCATION)
                self.assertNotRegex("Share " + label, labels.LOCATION)
                self.assertNotRegex(label + " settings", labels.LOCATION)
        for name in ("位置", "位置设置", "Location", "Konum", "Konumunuzu paylaşın", "Condividi la tua posizione",
                     "Partager ma position", "Mi ubicación actualizada", "La mia posizione\nAccetta tutto"):
            self.assertNotRegex(name, labels.LOCATION)

    def test_consent_and_challenge_are_only_stop_signals(self):
        for message in ("Google’a devam etmeden önce", "Prima di continuare su Google", "Antes de ir a Google"):
            self.assertRegex(message, labels.CONSENT)
            self.assertNotRegex(message, labels.LOCATION)
        for message in ("Ben robot değilim", "Traffico insolito", "No soy un robot"):
            self.assertRegex(message, labels.CAPTCHA)
            self.assertNotRegex(message, labels.LOCATION)


class FooterTest(unittest.TestCase):
    def test_explicit_localized_marker_in_visible_footer_and_html(self):
        for lang, code, name, ip, _ in SAMPLES:
            with self.subTest(lang=lang):
                text = f"{name}\n{ip}"
                self.assertEqual(check.parse_footer(text)["country"], code)
                self.assertEqual(check.google_signal(f"<footer>{name}<br>{ip}</footer>"),
                                 {"country": code, "source": "footer_ip"})
                self.assertEqual(check.google_signal(f"<main>{text}</main>")["country"], "")
        self.assertEqual(check.parse_footer("Ankara, Türkiye - IP adresinizden")["country"], "TR")
        self.assertEqual(check.parse_footer("القاهرة، \u200fمصر - من عنوان IP الخاص بك")["country"], "EG")

    def test_localized_device_or_activity_is_never_ip_evidence(self):
        for language, (_, devices, activity) in check._SOURCE_PHRASES.items():
            for kind, phrases in (("device", devices), ("activity", activity)):
                for phrase in phrases.split("|"):
                    with self.subTest(language=language, phrase=phrase):
                        text = f"Türkiye - {phrase}"
                        self.assertEqual(check.parse_footer(text)["source"], kind)
                        self.assertEqual(check.google_signal(f"<footer>{text}</footer>")["country"], "")

    def test_localized_ambiguity_does_not_override_a_clear_source(self):
        for value in ("Türkiye - IP adresinizden veya cihazınızdan",
                      "Italia - Dal tuo indirizzo IP / dal tuo dispositivo",
                      "Italia - Dal tuo indirizzo IP • Türkiye - IP adresinizden"):
            self.assertEqual(check.parse_footer(value)["source"], "conflict")
            self.assertEqual(check.google_signal(f"<footer>{value}</footer>")["country"], "")
        text = "Türkiye - IP adresinizden • Italia - Dal tuo dispositivo"
        self.assertEqual(check.parse_footer(text)["country"], "TR")
        for value in ("Roma, Italia - Indirizzo IP", "Ankara, Türkiye - IP adresi ayarları",
                      "Ankara - IP adresinizden", "Türkiye - IP adresinizdenden"):
            self.assertEqual(check.parse_footer(value)["country"], "")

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
                     "YouTube Music is not available in your location.",
                     "YouTube Music isn’t available in your current location yet.",
                     "YouTube Music 在您所在的国家/地区尚无法使用",
                     "YouTube Music 在您所在的國家或地區目前無法使用",
                     "您所在国家/地区暂不支持", "您所在的國家/地區暫不支援"):
            with self.subTest(text=text):
                self.assertEqual(check.youtube_signal(config + f"<p>{text}</p>"),
                                 {"country": "", "source": "unsupported"})
        hidden = """
            <script>{"error":"not available in your country"}</script>
            <template>YouTube Music is not available in your location.</template>
            <div aria-hidden="true">not supported in your region</div>
            <div style="display:none">您所在国家/地区暂不支持</div>
            <p>YouTube Music is available in your location.</p>
        """
        self.assertEqual(check.youtube_signal(config + hidden)["country"], "US")


class MusicScopeTest(unittest.TestCase):
    config = '<script>ytcfg.set({"INNERTUBE_CONTEXT_GL":"US"});</script>'

    def test_service_unavailable_overrides_default(self):
        for warning in ("YouTube Music is not available in your country.",
                        "YouTube Music isn’t available in your current location yet.",
                        "YouTube Music isn't supported in your country.",
                        "YouTube Music is not yet available in your region.",
                        "YouTube <b>Music</b> is not supported in your region.",
                        "YouTube Music 在您所在的国家/地区尚无法使用",
                        "YouTube Music在您所在的国家/地区尚无法使用",
                        "您所在的国家或地区暂时不可用 YouTube Music",
                        "您所在的國家或地區暫不支援 YouTube Music"):
            with self.subTest(warning=warning):
                page = self.config + f"<main>{warning}</main>"
                self.assertEqual(check.youtube_music_signal(page),
                                 dict(country="", source="unsupported", scope="service"))

    def test_single_title_does_not_describe_service_or_supply_a_country(self):
        for warning in ("This song is not available in your country.",
                        "That track isn’t available in your region.",
                        "This video is unavailable in your area.",
                        "此歌曲在您所在的国家/地区尚无法使用",
                        "您所在的國家或地區暫不支援播放這首歌"):
            with self.subTest(warning=warning):
                page = f"<h1>YouTube Music</h1><aside>{warning}</aside>"
                self.assertEqual(check.youtube_music_signal(page),
                                 dict(country="", source="unknown", scope="content"))
                self.assertEqual(check.youtube_music_signal(self.config + page),
                                 dict(country="US", source="INNERTUBE_CONTEXT_GL", scope="content"))
                conflict = self.config + '<script>{"contentRegion":"DE"}</script>'
                self.assertEqual(check.youtube_music_signal(conflict + page)["source"], "conflict")

    def test_ambiguous_warning_is_not_a_country_or_a_service_outage(self):
        page = self.config + "<p>Not available in your country</p>"
        self.assertEqual(check.youtube_music_signal(page),
                         dict(country="", source="unknown", scope="ambiguous"))
        page_title = self.config + "<h1>YouTube Music</h1><aside>Not available in your country</aside>"
        self.assertEqual(check.youtube_music_signal(page_title)["scope"], "ambiguous")
        content = "<aside>This song is unavailable in your current location</aside>"
        service = "<main>YouTube Music is not available in your country</main>"
        self.assertEqual(check.youtube_music_signal(content + page)["scope"], "ambiguous")
        self.assertEqual(check.youtube_music_signal(page + content + service)["scope"], "service")

    def test_hidden_class_and_id_do_not_override_visible_evidence(self):
        warning = "<span>YouTube Music is not available in your country.</span>"
        for rule, attrs in ((".private,.other {display: none !important}", 'class="main private"'),
                            ("#msg {visibility: hidden;}", 'id="msg"')):
            with self.subTest(rule=rule):
                page = self.config + f"<div {attrs}>{warning}</div><style>{rule}</style>"
                self.assertEqual(check.youtube_music_signal(page),
                                 dict(country="US", source="INNERTUBE_CONTEXT_GL", scope="hidden"))
                self.assertEqual(check.youtube_music_signal(page + warning)["scope"], "service")
        page = self.config + "<style>.private{display:none}</style>"
        self.assertEqual(check.youtube_music_signal(page + f'<div class="private-item">{warning}</div>')["scope"],
                         "service")
        for attrs in ('hidden', 'aria-hidden="true"', 'style="display:none"'):
            value = check.youtube_music_signal(self.config + f"<div {attrs}>{warning}</div>")
            self.assertEqual(value, dict(country="US", source="INNERTUBE_CONTEXT_GL"))

    def test_conditional_or_disabled_styles_cannot_certify_a_country(self):
        message = '<main class="notice">YouTube Music is not available in your location.</main>'
        for style in ('<style media="print">.notice{display:none}</style>',
                      '<style disabled>.notice{display:none}</style>',
                      '<style>@media print {.notice{display:none}}</style>',
                      '<style>.notice{display:none}</style><style>.notice{display:block}</style>',
                      '<template><style>.notice{display:none}</style></template>',
                      '<script>var text="<style>.notice{display:none}</style>"</script>'):
            self.assertEqual(check.youtube_music_signal(self.config + style + message)["country"], "")
        override = self.config + "<style>.notice{display:none}</style>"
        visible = message.replace("<main", '<main style="display:block"')
        self.assertEqual(check.youtube_music_signal(override + visible)["country"], "")

    def test_static_selector_limits(self):
        self.assertEqual(check.hidden_selectors(".a,#b{display:none !important}"), {".a", "#b"})
        self.assertEqual(check.hidden_selectors(".a{display:none;display:grid}"), set())
        self.assertEqual(check.hidden_selectors(".a{display:none}" + " " * 65536), set())
        many = ",".join(f".a{i}" for i in range(257))
        self.assertEqual(check.hidden_selectors(many + "{display:none}"), set())

    def test_configuration_and_scripts_keep_existing_behavior(self):
        for page in ('{"INNERTUBE_CONTEXT_GL":"US"}', self.config, "",
                     self.config + '<script>{"error":"YouTube Music is not available in your region"}</script>'):
            self.assertEqual(check.youtube_music_signal(page), check.youtube_signal(page))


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
