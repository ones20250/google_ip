"""离线解析页面中的地区证据。输入无需、也不应包含账号或 Cookie。"""

import re
import unicodedata
from html.parser import HTMLParser


# 只在定位来源旁识别国家/地区标签。城市重名，不能单凭城市推断国家。
_LABELS = {
    "AE": "United Arab Emirates|الإمارات العربية المتحدة|阿联酋|阿聯酋", "AR": "Argentina|阿根廷",
    "AT": "Austria|Österreich|奥地利|奧地利", "AU": "Australia|澳大利亚|澳洲|澳大利亞",
    "AZ": "Azerbaijan|Azərbaycan|阿塞拜疆|亞塞拜然",
    "BD": "Bangladesh|孟加拉国|孟加拉國", "BG": "Bulgaria|保加利亚|保加利亞",
    "BE": "Belgium|Belgique|België|Belgien|比利时|比利時", "BR": "Brazil|Brasil|巴西",
    "CA": "Canada|加拿大", "CH": "Switzerland|Schweiz|Suisse|Svizzera|瑞士", "CL": "Chile|智利",
    "CN": "China|Mainland China|中国|中國|中国大陆|中國大陸", "CO": "Colombia|哥伦比亚|哥倫比亞",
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
    "MM": "Myanmar|缅甸|緬甸", "MN": "Mongolia|蒙古", "MO": "Macao|Macau|澳门|澳門",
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
    "TH": "Thailand|泰国|泰國", "TR": "Turkey|Türkiye|土耳其", "TW": "Taiwan|台湾|台灣|臺灣|臺湾",
    "UA": "Ukraine|Україна|乌克兰|烏克蘭", "US": "United States|United States of America|USA|美国|美國",
    "UY": "Uruguay|乌拉圭|烏拉圭", "VN": "Vietnam|越南", "ZA": "South Africa|南非",
}
_COUNTRY = {label.casefold(): code for code, labels in _LABELS.items() for label in labels.split("|")}
_STATES = set("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT "
              "NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split())
_SOURCE = re.compile(
    r"(?P<ip>\b(?:(?:from|based on) your (?:internet|IP) address|based on your IP)\b"
    r"|(?:是?根[据據]|[来來]自|依[据據])\s*[您你]?的?\s*IP\s*(?:地址|位址)"
    r"|IP\s*アドレスに基づく|IP\s*주소(?:\s*기반|를 기반으로)"
    r"|\b(?:(?:in base al|dal) tuo indirizzo IP|(?:anhand|von) (?:deiner|Ihrer) IP[-‐‑ ]Adresse"
    r"|(?:según|de|basado en) (?:tu|su) dirección IP|(?:d['’]après|selon|à partir de) votre adresse IP"
    r"|(?:com base no|do) seu endereço IP|op basis van (?:je|uw) IP[-‐‑ ]adres"
    r"|na podstawie (?:twojego )?adresu IP|по (?:вашему )?IP[-‐‑ ]адресу"
    r"|на основе (?:вашего )?IP[-‐‑ ]адреса|за (?:вашою )?IP[-‐‑ ]адресою)\b)"
    r"|(?P<device>\b(?:from|based on) your (?:device|precise location)\b"
    r"|(?:是?根[据據]|[来來]自|依[据據])\s*[您你]?的?\s*(?:设备|設備|装置|裝置))"
    r"|(?P<activity>\b(?:from|based on) your (?:past activity|recent activity|search history)\b"
    r"|(?:是?根[据據]|[来來]自|依[据據])\s*[您你]?的?\s*(?:[过過]去|[过過]往|先前|以往)的?活[动動])",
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
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069]", "", text)
    text = re.sub(r"[^\S\n]+", " ", text)
    locations = []
    start = 0
    for marker in _SOURCE.finditer(text):
        locations.append(_location(text[start:marker.start()], marker.lastgroup))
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
    r"\b(?:not available|isn['’]t available|unavailable|not supported) in your (?:country|area|region)\b"
    r"|所在(?:的)?(?:国|國)家(?:/地[区區])?(?:暂|暫)?不(?:支持|支援|提供)"
    r"|所在地[区區](?:暂|暫)?不(?:支持|支援|提供)", re.I)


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
