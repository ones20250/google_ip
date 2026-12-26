"""离线解析页面中的地区证据。输入无需、也不应包含账号或 Cookie。"""

import re
import unicodedata
from html.parser import HTMLParser


# 只在定位来源旁识别国家/地区标签。城市重名，不能单凭城市推断国家。
_LABELS = {
    "AE": "United Arab Emirates|الإمارات العربية المتحدة|阿联酋|阿聯酋", "AR": "Argentina|阿根廷",
    "AT": "Austria|Österreich|奥地利|奧地利", "AU": "Australia|澳大利亚|澳洲|澳大利亞",
    "AZ": "Azerbaijan|Azərbaycan|阿塞拜疆|亞塞拜然",
    "BD": "Bangladesh|বাংলাদেশ|孟加拉国|孟加拉國", "BG": "Bulgaria|България|保加利亚|保加利亞",
    "BE": "Belgium|Belgique|België|Belgien|比利时|比利時", "BR": "Brazil|Brasil|巴西",
    "CA": "Canada|加拿大", "CH": "Switzerland|Schweiz|Suisse|Svizzera|瑞士", "CL": "Chile|智利",
    "CN": "China|Mainland China|中国|中國|中国大陆|中國大陸|Cina|Çin|Chine|Китай|중국|الصين",
    "CO": "Colombia|哥伦比亚|哥倫比亞",
    "CZ": "Czechia|Czech Republic|Česko|Česká republika|捷克",
    "DE": "Germany|Deutschland|德国|德國", "DK": "Denmark|Danmark|丹麦|丹麥",
    "EE": "Estonia|Eesti|爱沙尼亚|愛沙尼亞", "EG": "Egypt|مصر|埃及",
    "ES": "Spain|España|西班牙", "FI": "Finland|Suomi|芬兰|芬蘭", "FR": "France|法国|法國",
    "GB": "United Kingdom|UK|英国|英國", "GR": "Greece|Ελλάδα|希腊|希臘",
    "HK": "Hong Kong|Hong Kong SAR|香港|香港特别行政区|香港特別行政區",
    "HR": "Croatia|Hrvatska|克罗地亚|克羅埃西亞", "HU": "Hungary|Magyarország|匈牙利",
    "ID": "Indonesia|印度尼西亚|印尼", "IE": "Ireland|Éire|爱尔兰|愛爾蘭",
    "IL": "Israel|ישראל|以色列", "IN": "India|भारत|印度", "IS": "Iceland|Ísland|冰岛|冰島",
    "IT": "Italy|Italia|意大利|義大利", "JP": "Japan|日本", "KE": "Kenya|肯尼亚|肯亞",
    "KH": "Cambodia|柬埔寨", "KR": "South Korea|대한민국|韩国|韓國|南韓", "LA": "Laos|老挝|寮國",
    "LT": "Lithuania|Lietuva|立陶宛", "LV": "Latvia|Latvija|拉脱维亚|拉脫維亞",
    "MM": "Myanmar|缅甸|緬甸", "MN": "Mongolia|Монгол|Монгол Улс|蒙古", "MO": "Macao|Macau|澳门|澳門",
    "MX": "Mexico|México|墨西哥",
    "MY": "Malaysia|马来西亚|馬來西亞", "NG": "Nigeria|尼日利亚|奈及利亞",
    "NL": "Netherlands|Nederland|荷兰|荷蘭", "NO": "Norway|Norge|Noreg|挪威", "NP": "Nepal|尼泊尔|尼泊爾",
    "NZ": "New Zealand|Aotearoa|新西兰|紐西蘭", "PE": "Peru|Perú|秘鲁|秘魯",
    "PH": "Philippines|菲律宾|菲律賓", "PK": "Pakistan|پاکستان|巴基斯坦",
    "PL": "Poland|Polska|波兰|波蘭", "PT": "Portugal|葡萄牙", "RO": "Romania|România|罗马尼亚|羅馬尼亞",
    "RS": "Serbia|Србија|Srbija|塞尔维亚|塞爾維亞", "RU": "Russia|Россия|俄罗斯|俄羅斯",
    "SA": "Saudi Arabia|المملكة العربية السعودية|沙特阿拉伯|沙烏地阿拉伯",
    "SE": "Sweden|Sverige|瑞典", "SG": "Singapore|新加坡",
    "SI": "Slovenia|Slovenija|斯洛文尼亚|斯洛維尼亞", "SK": "Slovakia|Slovensko|斯洛伐克",
    "TH": "Thailand|ประเทศไทย|ไทย|泰国|泰國", "TR": "Turkey|Türkiye|土耳其", "TW": "Taiwan|台湾|台灣|臺灣|臺湾",
    "UA": "Ukraine|Україна|乌克兰|烏克蘭",
    "US": ("United States|United States of America|USA|美国|美國|Stati Uniti|Estados Unidos|États-Unis"
           "|Amerika Birleşik Devletleri|Vereinigte Staaten|アメリカ合衆国|미국|الولايات المتحدة"),
    "UY": "Uruguay|乌拉圭|烏拉圭", "VN": "Vietnam|Việt Nam|越南", "ZA": "South Africa|南非",
}
_COUNTRY = {label.casefold(): code for code, labels in _LABELS.items() for label in labels.split("|")}
_STATES = set("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT "
              "NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split())
# Explicit source phrases only. In each language the three fields are IP,
# device and activity respectively. A bare mention of IP is not evidence.
_SOURCE_PHRASES = {
    "ar": ("من عنوان IP الخاص بك|استنادًا إلى عنوان IP الخاص بك|بناءً على عنوان IP الخاص بك",
           "من جهازك|استنادًا إلى جهازك", "من نشاطك السابق|استنادًا إلى نشاطك السابق"),
    "az": ("IP ünvanınıza əsasən|IP ünvanınızdan",
           "Cihazınızdan", "Əvvəlki fəaliyyətinizə əsasən"),
    "bg": ("Въз основа на IP адреса ви|От IP адреса ви",
           "От устройството ви", "Въз основа на предишната ви активност"),
    "cs": ("Podle vaší IP adresy|Z vaší IP adresy|Na základě vaší IP adresy",
           "Z vašeho zařízení", "Podle vaší předchozí aktivity"),
    "da": ("Ud fra din IP-adresse|Baseret på din IP-adresse|Fra din IP-adresse",
           "Fra din enhed", "Baseret på din tidligere aktivitet"),
    "de": ("Anhand deiner IP-Adresse|Anhand Ihrer IP-Adresse|Von deiner IP-Adresse|Von Ihrer IP-Adresse",
           "Von deinem Gerät|Von Ihrem Gerät|Anhand deines Geräts|Anhand Ihres Geräts",
           "Anhand deiner bisherigen Aktivitäten|Anhand Ihrer bisherigen Aktivitäten"),
    "el": ("Με βάση τη διεύθυνση IP σας|Από τη διεύθυνση IP σας",
           "Από τη συσκευή σας", "Με βάση την προηγούμενη δραστηριότητά σας"),
    "en": ("From your internet address|From your IP address|Based on your internet address|Based on your IP address|Based on your IP",
           "From your device|Based on your device|From your precise location|Based on your precise location",
           "From your past activity|From your recent activity|From your search history|Based on your past activity|Based on your recent activity|Based on your search history"),
    "es": ("Según tu dirección IP|Según su dirección IP|De tu dirección IP|De su dirección IP|Basado en tu dirección IP|Basado en su dirección IP",
           "Desde tu dispositivo|De tu dispositivo|De su dispositivo|Según tu dispositivo",
           "Según tu actividad anterior|Según tu actividad pasada|De tu actividad anterior|De tu actividad pasada"),
    "et": ("Teie IP-aadressi põhjal|Teie IP-aadressi järgi",
           "Teie seadmest", "Teie varasema tegevuse põhjal"),
    "fi": ("IP-osoitteesi perusteella|IP-osoitteen perusteella",
           "Laitteeltasi|Laitteesi perusteella", "Aiemman toimintasi perusteella"),
    "fr": ("D'après votre adresse IP|Selon votre adresse IP|À partir de votre adresse IP",
           "Depuis votre appareil|D'après votre appareil|À partir de votre appareil",
           "D'après votre activité passée|Selon votre activité passée|À partir de votre activité passée"),
    "he": ("לפי כתובת ה-IP שלך|על סמך כתובת ה-IP שלך|מכתובת ה-IP שלך",
           "מהמכשיר שלך", "על סמך הפעילות הקודמת שלך"),
    "hr": ("Na temelju vaše IP adrese|Prema vašoj IP adresi",
           "S vašeg uređaja", "Na temelju vaše prethodne aktivnosti"),
    "hu": ("Az Ön IP-címe alapján|Az IP-címed alapján|Az IP-cím alapján",
           "Az Ön eszközéről|Az eszközödről", "Korábbi tevékenységei alapján"),
    "id": ("Berdasarkan alamat IP Anda|Dari alamat IP Anda",
           "Dari perangkat Anda", "Berdasarkan aktivitas Anda sebelumnya|Dari aktivitas Anda sebelumnya"),
    "is": ("Byggt á IP-tölunni þinni|Út frá IP-tölunni þinni",
           "Úr tækinu þínu", "Byggt á fyrri virkni þinni"),
    "it": ("In base al tuo indirizzo IP|Dal tuo indirizzo IP",
           "Dal tuo dispositivo|In base al tuo dispositivo",
           "In base alle tue attività passate|In base alla tua attività passata|Dalle tue attività passate"),
    "ja": ("IP アドレスから|IPアドレスから", "デバイスから|デバイスに基づく|お使いのデバイスから",
           "過去のアクティビティに基づく|過去のアクティビティから"),
    "ko": ("IP 주소에서", "기기에서|내 기기에서|기기 기반", "이전 활동 기반|과거 활동 기반"),
    "lt": ("Pagal jūsų IP adresą|Remiantis jūsų IP adresu",
           "Iš jūsų įrenginio", "Pagal ankstesnę jūsų veiklą"),
    "lv": ("Pamatojoties uz jūsu IP adresi|Pēc jūsu IP adreses",
           "No jūsu ierīces", "Pamatojoties uz jūsu iepriekšējām darbībām"),
    "mn": ("Таны IP хаягт үндэслэн|Таны IP хаягаас",
           "Таны төхөөрөмжөөс", "Таны өмнөх үйл ажиллагаанд үндэслэн"),
    "nb": ("Basert på IP-adressen din|Fra IP-adressen din",
           "Fra enheten din", "Basert på tidligere aktivitet"),
    "nl": ("Op basis van je IP-adres|Op basis van uw IP-adres|Via je IP-adres",
           "Via je apparaat|Vanaf je apparaat|Vanaf uw apparaat", "Op basis van je eerdere activiteit"),
    "pl": ("Na podstawie Twojego adresu IP|Na podstawie adresu IP",
           "Z Twojego urządzenia", "Na podstawie Twojej wcześniejszej aktywności"),
    "pt": ("Com base no seu endereço IP|Do seu endereço IP|Com base no seu endereço de IP",
           "Do seu dispositivo|Com base no seu dispositivo",
           "Com base na sua atividade anterior|Com base nas suas atividades anteriores"),
    "ro": ("Pe baza adresei tale IP|Pe baza adresei IP|De la adresa ta IP",
           "De pe dispozitivul tău", "Pe baza activității tale anterioare"),
    "ru": ("По вашему IP-адресу|По IP-адресу|На основе вашего IP-адреса|На основе IP-адреса",
           "С вашего устройства|По данным вашего устройства",
           "На основе ваших предыдущих действий|На основе предыдущих действий"),
    "sk": ("Na základe vašej adresy IP|Podľa vašej adresy IP",
           "Z vášho zariadenia", "Na základe vašej predchádzajúcej aktivity"),
    "sl": ("Na podlagi vašega naslova IP|Glede na vaš naslov IP",
           "Iz vaše naprave", "Na podlagi vaše pretekle dejavnosti"),
    "sr": ("На основу ваше IP адресе|Na osnovu vaše IP adrese",
           "Са вашег уређаја|Sa vašeg uređaja", "На основу ваших претходних активности|Na osnovu vaših prethodnih aktivnosti"),
    "sv": ("Baserat på din IP-adress|Utifrån din IP-adress|Från din IP-adress",
           "Från din enhet", "Baserat på din tidigare aktivitet"),
    "th": ("จากที่อยู่ IP ของคุณ|อิงตามที่อยู่ IP ของคุณ",
           "จากอุปกรณ์ของคุณ", "จากกิจกรรมที่ผ่านมาของคุณ"),
    "tr": ("IP adresinizden|IP adresinize göre|IP adresinize dayanarak|IP adresinize dayalı olarak",
           "Cihazınızdan|Cihazınıza göre",
           "Geçmiş etkinliğinize göre|Geçmiş etkinliklerinize göre|Geçmiş etkinliklerinizden|Geçmiş etkinliğinizden"),
    "uk": ("За вашою IP-адресою|За IP-адресою",
           "З вашого пристрою", "На основі ваших попередніх дій"),
    "ur": ("آپ کے IP پتے کی بنیاد پر|آپ کے IP پتے سے",
           "آپ کے آلے سے", "آپ کی پچھلی سرگرمی کی بنیاد پر"),
    "vi": ("Dựa trên địa chỉ IP của bạn|Từ địa chỉ IP của bạn",
           "Từ thiết bị của bạn", "Dựa trên hoạt động trước đây của bạn"),
}


def _source_words(index):
    phrases = {text for row in _SOURCE_PHRASES.values() for text in row[index].split("|")}
    choices = (re.escape(s).replace("IP\\-", "IP[-‐‑ ]").replace("'", "['’]")
               for s in sorted(phrases, key=lambda s: (-len(s), s)))
    return r"(?<!\w)(?:" + "|".join(choices) + r")(?!\w)"


# CJK labels may be adjacent to the place, without word boundaries.
_ZH_PREFIX = r"(?:是?根[据據]|[来來]自|依[据據])\s*[您你]?的?\s*"
_SOURCE = re.compile(
    rf"(?P<ip>{_source_words(0)}|{_ZH_PREFIX}IP\s*(?:地址|位址)"
    r"|IP\s*アドレスに基づく|IP\s*주소(?:\s*기반|를 기반으로))"
    rf"|(?P<device>{_source_words(1)}|{_ZH_PREFIX}(?:设备|設備|装置|裝置))"
    rf"|(?P<activity>{_source_words(2)}|{_ZH_PREFIX}(?:[过過]去|[过過]往|先前|以往)的?活[动動])",
    re.I,
)


def _location_codes(place: str) -> set[str]:
    # Hong Kong SAR, China 等复合名称不能被末尾的 China 覆盖。
    place = re.sub(r"\b(Hong Kong|Macao|Macau|Taiwan)(?: SAR)?(?: *, *| +)(?:Province of )?China$",
                   r"\1", place, flags=re.I)
    place = re.sub(r"(香港|澳[门門]|[台臺][湾灣]) *, *中[国國]$", r"\1", place)
    # 「China, Maine」的首段是地名，不能当国家。
    _, comma, last = place.rpartition(",")
    last = last.strip()
    if comma and last in _STATES:
        # DE、IN、CA 等既可能是美国州缩写，也可能是国家码。须有独立的国家标签。
        return {"US", last}
    if comma and last == "California":
        return {"US"}
    code = _COUNTRY.get(last.casefold())
    return {code} if code else set()


def _location(before: str, source: str) -> dict:
    before = before.rstrip(" \n-–—·•|")
    lines = [s.strip() for s in re.split(r"[\n·•|]+|\s+[-–—]\s+", before) if s.strip()]
    place = lines[-1] if lines else ""
    heading = _COUNTRY.get(lines[-2].casefold()) if len(lines) > 1 else None
    normalized = re.sub(r"^中[国國]\s*(?=香港|澳[门門]|[台臺][湾灣])", "", place)
    # 同一行的中文地址只有带行政区划才拆开国家和地点。
    match = re.fullmatch(r"(美[国國]|中[国國]|日本|香港|[台臺][湾灣]|澳[门門])\s*"
                         r"([\u3400-\u9fff]{1,12}[省州市都縣县區区][\u3400-\u9fff ]{0,32})", normalized)
    if match and normalized not in _COUNTRY:
        codes = {_COUNTRY[match[1]]}
        place = match[2]
    else:
        codes = _location_codes(normalized)
    if heading:
        if codes and heading not in codes:
            return {"source": "conflict" if source == "ip" else source, "country": "", "place": ""}
        codes = {heading}
    # 不输出原始 IP、坐标、URL 或超长段落。
    if len(place) > 80 or any(not (c.isalpha() or c in " ,.'’-") for c in place):
        place = ""
    return {"source": source, "country": codes.pop() if len(codes) == 1 else "", "place": place}


def _footer_locations(text: str) -> list[dict]:
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("،", ",").replace("־", "-")
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069]", "", text)
    text = re.sub(r"[^\S\n]+", " ", text)
    locations = []
    start = 0
    for marker in _SOURCE.finditer(text):
        fragment = text[start:marker.start()]
        item = _location(fragment, marker.lastgroup)
        # Two competing attributions for a single label are not independent
        # observations. Keep separate, explicitly located sections compatible.
        if locations and (locations[-1]["source"] == "ip") != (marker.lastgroup == "ip"):
            if not item["country"] and (not item["place"] or not re.search(r"[\n·•|]|\s[-–—]\s", fragment)):
                return [{"source": "conflict", "country": "", "place": ""}]
        locations.append(item)
        start = marker.end()
    return locations


def parse_footer(text: str) -> dict:
    """输入已经提取的可见页脚。设备和活动位置仅供展示，不能视作 IP 地区。"""
    locations = _footer_locations(text)
    ip = [item for item in locations if item["source"] == "ip"]
    known = [item for item in ip if item["country"]]
    if any(item["source"] == "conflict" for item in locations) or len({item["country"] for item in known}) > 1:
        return {"source": "conflict", "country": "", "place": ""}
    if ip:
        return (known or ip)[0]
    if len(locations) == 1:
        return locations[0]
    return {"source": "unknown", "country": "", "place": ""}


class _Page(HTMLParser):
    """区分脚本配置、页脚与正文，防止搜索结果和语言包参与判断。"""

    def __init__(self, html: str):
        super().__init__()
        self.scripts = []
        self.text = []
        self.footers = []
        self.captcha = False
        self._stack = []
        self._hidden = False
        self._footer = None
        self.feed(html)
        self.close()
        if "<" not in html and html.lstrip().startswith(("{", '"', "ytcfg.set(")):
            self.scripts.append(html)
            self.text.clear()

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.handle_data("\n")
        if tag in ("area", "base", "br", "col", "embed", "hr", "img", "input", "link",
                   "meta", "param", "source", "track", "wbr"):
            return
        self._stack.append((tag, self._hidden, self._footer))
        attrs = dict(attrs)
        if (attrs.get("id") == "captcha-form" or "g-recaptcha" in (attrs.get("class") or "").split()
                or (tag == "iframe" and "/recaptcha/" in (attrs.get("src") or ""))):
            self.captcha = True
        self._hidden = (self._hidden or tag in ("script", "style", "template", "noscript")
                        or "hidden" in attrs or attrs.get("aria-hidden") == "true"
                        or re.search(r"display\s*:\s*none|visibility\s*:\s*hidden",
                                     attrs.get("style") or "", re.I) is not None)
        if not self._hidden and self._footer is None and (
            tag == "footer" or attrs.get("role") == "contentinfo"
            or attrs.get("id") in ("foot", "footcnt", "fbar", "footer")
        ):
            self._footer = []
            self.footers.append(self._footer)

    def handle_endtag(self, tag):
        if self._stack and self._stack[-1][0] == tag:
            if tag in ("div", "p", "li"):
                self.handle_data("\n")
            _, self._hidden, self._footer = self._stack.pop()

    def handle_data(self, data):
        if self._stack and self._stack[-1][:2] == ("script", False):
            self.scripts.append(data)
        elif not self._hidden:
            self.text.append(data)
            if self._footer is not None:
                self._footer.append(data)


_FIELD = re.compile(r'"(userLocationCountryCode|INNERTUBE_CONTEXT_GL|contentRegion)"\s*:\s*"([a-zA-Z]{2})"')
_UNSUPPORTED = re.compile(
    r"\b(?:not available|isn['’]t available|unavailable|not supported) in your "
    r"(?:current )?(?:country|area|region|location)\b"
    r"|所在的?(?:[国國]家(?:[/或]地[区區])?|地[区區])(?:目前|[暂暫]|尚)?"
    r"(?:不(?:支持|支援|提供)|[无無]法使用)", re.I)


def has_captcha(html: str) -> bool:
    """仅采信实际标签，避免把脚本中的字符串当作验证码。"""
    return ("captcha" in html and _Page(html).captcha)


def _fields(page: _Page, names: tuple[str, ...]) -> list[tuple[str, str]]:
    return [(key, value.upper()) for script in page.scripts for key, value in _FIELD.findall(script)
            if key in names and value.upper() not in ("ZZ", "XX")]


def _resolve(readings: list[tuple[str, str]]) -> dict:
    if not readings:
        return {"country": "", "source": "unknown"}
    if len({country for _, country in readings}) > 1:
        return {"country": "", "source": "conflict"}
    source, country = readings[0]
    return {"country": country, "source": source}


def google_signal(html: str) -> dict:
    """仅使用专用定位字段和明确注明 IP 来源的页脚。"""
    page = _Page(html)
    readings = []
    for footer in page.footers:
        location = parse_footer(" ".join(footer))
        if location["source"] == "conflict":
            return {"country": "", "source": "conflict"}
        if location["source"] == "ip" and location["country"]:
            readings.append(("footer_ip", location["country"]))
    # 读数一致时保留明确标注的 IP 来源，字段与页脚不一致仍由 _resolve 报冲突。
    readings.extend(_fields(page, ("userLocationCountryCode",)))
    return _resolve(readings)


def youtube_signal(html: str) -> dict:
    """明确的地区不可用提示优先于默认配置。不可用不表示已定位到某国。"""
    page = _Page(html)
    if _UNSUPPORTED.search(" ".join(" ".join(page.text).split())):
        return {"country": "", "source": "unsupported"}
    return _resolve(_fields(page, ("INNERTUBE_CONTEXT_GL", "contentRegion")))


_MUSIC_NAME = r"(?<![a-z0-9])YouTube\s*(?:Music(?![a-z0-9])|音[乐樂])"
_MUSIC_ITEM = (r"(?:\b(?:songs?|tracks?|videos?|albums?|playlists?|podcasts?|episodes?|content)\b"
               r"|歌曲|首歌|曲目|[专專][辑輯]|视频|影片|播放列表|播放清單|播客|[内內]容)")
_MUSIC_NOTICE = re.compile(
    _UNSUPPORTED.pattern
    + r"|\b(?:not|isn['’]t) (?:(?:yet|currently) )?(?:available|supported) in your "
      r"(?:current )?(?:country|area|region|location)\b"
      r"|所在的?(?:[国國]家(?:[/或]地[区區])?|地[区區])(?:目前|[暂暫][时時]?|尚)?"
      r"(?:不可用|未推出|未提供|未[开開]放)", re.I)
_BEFORE_NOTICE = r"(?:\s+(?:is|are))?(?:\s+(?:currently|still))?\s*(?:目前|[暂暫][时時])?(?:在|於)?\s*[您你]?$"
_SERVICE_NOTICE = re.compile(_MUSIC_NAME + _BEFORE_NOTICE, re.I)
_ITEM_NOTICE = re.compile(_MUSIC_ITEM + _BEFORE_NOTICE, re.I)
_ITEM_AFTER = re.compile(r"\s*(?:播放)?(?:[这這该該此])?" + _MUSIC_ITEM, re.I)


def hidden_selectors(css_text: str) -> set[str]:
    """Handle simple class/id rules only. Conflicting declarations cannot prove invisibility."""
    if len(css_text) > 65536 or "@" in css_text or "/*" in css_text:
        return set()
    selectors = {}
    for rule in css_text.split("}"):
        names, _, body = rule.partition("{")
        declarations = re.findall(r"(?:^|;)\s*(display|visibility)\s*:\s*([^;]+)", body.lower())
        if not declarations:
            continue
        hidden = all(value.replace("!important", "").strip() == ("none" if key == "display" else "hidden")
                     for key, value in declarations)
        for name in names.split(","):
            name = name.strip()
            if re.fullmatch(r"[.#][\w-]{1,100}", name):
                selectors[name] = selectors.get(name, True) and hidden
                if len(selectors) > 256:
                    return set()
    return {name for name, hidden in selectors.items() if hidden}


class _MusicPage(_Page):
    """Recognize only unconditional, simple inline stylesheet rules. Never fetch CSS."""

    def __init__(self, html, hidden=None):
        self.hidden = hidden
        self.styles = []
        self.style_size = 0
        self._static_style = False
        super().__init__(html)

    def handle_starttag(self, tag, attrs):
        if tag == "style":
            self._static_style = not any(key in ("media", "disabled") for key, _ in attrs)
        if self.hidden:
            properties = dict(attrs)
            classes = (properties.get("class") or "").split()
            if ("#" + (properties.get("id") or "") in self.hidden
                    or any("." + name in self.hidden for name in classes)):
                if not re.search(r"(?:display|visibility)\s*:", properties.get("style") or "", re.I):
                    attrs = [*attrs, ("hidden", None)]
        super().handle_starttag(tag, attrs)
        if tag in ("aside", "article", "main", "nav", "section", "header", "footer", "li") and not self._hidden:
            # A page title preceding an unrelated notice is not its subject.
            self.text.append("|")

    def handle_data(self, data):
        if self.hidden is None and self._static_style and self._stack and self._stack[-1][:2] == ("style", False):
            self.style_size += len(data)
            if self.style_size <= 65536:
                self.styles.append(data)
        super().handle_data(data)


def _music_scope(page):
    text = " ".join(" ".join(page.text).split())
    scope = None
    for match in _MUSIC_NOTICE.finditer(text):
        before = text[max(0, match.start() - 100):match.start()]
        after = text[match.end():match.end() + 40] if match[0].startswith("所在") else ""
        if _ITEM_NOTICE.search(before) or _ITEM_AFTER.match(after):
            scope = scope or "content"
        elif _SERVICE_NOTICE.search(before) or re.match(_MUSIC_NAME, after.lstrip(), re.I):
            return "service"
        else:
            scope = "ambiguous"
    return scope


def youtube_music_signal(html: str) -> dict:
    """Distinguish a service warning from unavailable content. Retain no page text."""
    page = _MusicPage(html)
    scope = _music_scope(page)
    selectors = hidden_selectors("\n".join(page.styles)) if scope and page.style_size <= 65536 else set()
    if selectors:
        # Styles can follow the warning. Re-evaluate only affected pages.
        page = _MusicPage(html, selectors)
        scope = _music_scope(page) or "hidden"
    if scope in ("service", "ambiguous"):
        return {"country": "", "source": "unsupported" if scope == "service" else "unknown", "scope": scope}
    result = _resolve(_fields(page, ("INNERTUBE_CONTEXT_GL", "contentRegion")))
    if scope:
        result["scope"] = scope
    return result


def verdict(target: str | None, google: str, premium: str, music: str) -> str:
    readings = [code for code in (google, premium, music) if code]
    if not readings:
        return "UNKNOWN"
    if len(set(readings)) > 1:
        return "CONFLICT"
    if not target:
        return "ALIGNED" if len(readings) == 3 else "PARTIAL"
    if google == "CN" and len(readings) >= 2 and target != "CN":
        return "CN_LOCKED"
    if len(readings) < 3:
        return "PARTIAL"
    return "OK" if readings[0] == target else "DRIFT"
