"""离线解析页面中的地区证据。输入无需、也不应包含账号或 Cookie。"""

import re
import unicodedata
from html.parser import HTMLParser


# 只在定位来源旁识别国家/地区标签。城市重名，不能单凭城市推断国家。
_LABELS = {
    "AE": "United Arab Emirates|阿联酋|阿聯酋", "AU": "Australia|澳大利亚|澳洲|澳大利亞",
    "BD": "Bangladesh|孟加拉国|孟加拉國", "BG": "Bulgaria|保加利亚|保加利亞",
    "CA": "Canada|加拿大", "CN": "China|Mainland China|中国|中國|中国大陆|中國大陸",
    "DE": "Germany|德国|德國", "ES": "Spain|西班牙", "FR": "France|法国|法國",
    "GB": "United Kingdom|UK|英国|英國", "HK": "Hong Kong|Hong Kong SAR|香港|香港特别行政区|香港特別行政區",
    "ID": "Indonesia|印度尼西亚|印尼", "IN": "India|印度", "JP": "Japan|日本",
    "KH": "Cambodia|柬埔寨", "KR": "South Korea|韩国|韓國|南韓", "LA": "Laos|老挝|寮國",
    "MM": "Myanmar|缅甸|緬甸", "MN": "Mongolia|蒙古", "MO": "Macao|Macau|澳门|澳門",
    "MY": "Malaysia|马来西亚|馬來西亞", "NG": "Nigeria|尼日利亚|奈及利亞",
    "NL": "Netherlands|荷兰|荷蘭", "NP": "Nepal|尼泊尔|尼泊爾",
    "PH": "Philippines|菲律宾|菲律賓", "SA": "Saudi Arabia|沙特阿拉伯|沙烏地阿拉伯",
    "SG": "Singapore|新加坡", "TH": "Thailand|泰国|泰國", "TR": "Turkey|Türkiye|土耳其",
    "TW": "Taiwan|台湾|台灣|臺灣|臺湾", "US": "United States|United States of America|USA|美国|美國",
    "VN": "Vietnam|越南",
}
_COUNTRY = {label.casefold(): code for code, labels in _LABELS.items() for label in labels.split("|")}
_STATES = set("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT "
              "NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split())
_SOURCE = re.compile(
    r"(?P<ip>\b(?:(?:from|based on) your (?:internet|IP) address|based on your IP)\b"
    r"|(?:是?根[据據]|[来來]自|依[据據])\s*[您你]?的?\s*IP\s*(?:地址|位址)"
    r"|IP\s*アドレスに基づく)"
    r"|(?P<device>\b(?:from|based on) your (?:device|precise location)\b"
    r"|(?:是?根[据據]|[来來]自|依[据據])\s*[您你]?的?\s*(?:设备|設備|装置|裝置))"
    r"|(?P<activity>\b(?:from|based on) your (?:past activity|recent activity|search history)\b"
    r"|(?:是?根[据據]|[来來]自|依[据據])\s*[您你]?的?\s*(?:[过過]去|[过過]往|先前|以往)的?活[动動])",
    re.I,
)


def _location_code(place: str) -> str:
    # Hong Kong SAR, China 等复合名称不能被末尾的 China 覆盖。
    place = re.sub(r"\b(Hong Kong|Macao|Macau|Taiwan)(?: SAR)?(?: *, *| +)(?:Province of )?China$",
                   r"\1", place, flags=re.I)
    place = re.sub(r"(香港|澳[门門]|[台臺][湾灣]) *, *中[国國]$", r"\1", place)
    # 「China, Maine」的首段是地名，不能当国家。
    _, comma, last = place.rpartition(",")
    last = last.strip()
    if comma and (last in _STATES or last == "California"):
        return "US"
    return _COUNTRY.get(last.casefold(), "")


def _location(before: str, source: str) -> dict:
    before = before.rstrip(" \n-–—·•|")
    lines = [s.strip() for s in re.split(r"[\n·•|]+|\s+[-–—]\s+", before) if s.strip()]
    place = lines[-1] if lines else ""
    codes = {_COUNTRY.get(lines[-2].casefold(), "")} if len(lines) > 1 else set()
    normalized = re.sub(r"^中[国國]\s*(?=香港|澳[门門]|[台臺][湾灣])", "", place)
    # 同一行的中文地址只有带行政区划才拆开国家和地点。
    match = re.fullmatch(r"(美[国國]|中[国國]|日本|香港|[台臺][湾灣]|澳[门門])\s*"
                         r"([\u3400-\u9fff]{1,12}[省州市都縣县區区][\u3400-\u9fff ]{0,32})", normalized)
    if match and normalized not in _COUNTRY:
        codes.add(_COUNTRY[match[1]])
        place = match[2]
    else:
        codes.add(_location_code(normalized))
    codes.discard("")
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
    if len(locations) != 1:
        return {"source": "unknown", "country": "", "place": ""}
    return locations[0]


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
    readings = _fields(page, ("userLocationCountryCode",))
    for footer in page.footers:
        for location in _footer_locations(" ".join(footer)):
            if location["source"] == "ip" and location["country"]:
                readings.append(("footer_ip", location["country"]))
    return _resolve(readings)


def youtube_signal(html: str) -> dict:
    """明确的地区不可用提示优先于默认配置。不可用不表示已定位到某国。"""
    page = _Page(html)
    if _UNSUPPORTED.search(" ".join(" ".join(page.text).split())):
        return {"country": "", "source": "unsupported"}
    return _resolve(_fields(page, ("INNERTUBE_CONTEXT_GL", "contentRegion")))


def verdict(target: str, google: str, premium: str, music: str) -> str:
    readings = [code for code in (google, premium, music) if code]
    if not readings:
        return "UNKNOWN"
    if len(set(readings)) > 1:
        return "CONFLICT"
    if len(readings) >= 2 and readings[0] == "CN" and target != "CN":
        return "CN_LOCKED"
    if len(readings) < 3:
        return "PARTIAL"
    return "OK" if readings[0] == target else "DRIFT"
