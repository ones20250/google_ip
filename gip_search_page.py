"""Passive observations of a search response, separate from the clean region probe."""

from html.parser import HTMLParser
import re
from typing import NamedTuple

import evidence_check


KIND_LABELS = {
    "results": "有结果结构", "no_results": "明确无结果", "empty": "空白页",
    "enablejs": "要求启用 JavaScript（enablejs）", "refresh": "其他 HTML 刷新",
    "captcha": "验证码页", "consent": "同意页", "denied": "拒绝访问或异常流量提示",
    "interstitial": "中间页或异常页", "unknown": "页面未确认",
}
SOURCE_LABELS = {"ip": "IP 来源", "other": "设备或活动来源", "conflict": "来源冲突", "unknown": "来源未知"}
KINDS = tuple(KIND_LABELS)
SOURCES = tuple(SOURCE_LABELS)


def valid(item):
    """Use a closed schema even when reading historical files."""
    if not isinstance(item, dict) or item.keys() != {"kind", "source", "country"}:
        return False
    kind, source, country = item["kind"], item["source"], item["country"]
    if kind not in KINDS or source not in SOURCES or not isinstance(country, str):
        return False
    if kind not in ("results", "no_results", "unknown") and source != "unknown":
        return False
    return country == "" or (source == "ip" and country in evidence_check._LABELS)


_MAX_HTML = 4 * 1024 * 1024
_MAX_FOOTER = 16 * 1024
_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
_HIDDEN = re.compile(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.I)
_NO_RESULTS = re.compile(
    r"\bdid not match any documents\b|\bno results (?:were )?found(?: for\b|[.!]|$)"
    r"|找不到[^\n]{0,100}(?:相關|相关|符合)的?(?:結果|结果|網頁|网页)"
    r"|没有找到[^\n]{0,100}(?:结果|网页)|沒有找到[^\n]{0,100}(?:結果|網頁)", re.I)
# Match the refresh destination itself, never a query value, script or arbitrary link.
_ENABLEJS = re.compile(
    r"""[0-9]+(?:\.[0-9]+)?\s*;\s*(?i:url)\s*=\s*(['"]?)"""
    r"""(?:(?i:https://(?:www\.)?google\.com(?:\.hk)?))?/(?:httpservice/retry/)?enablejs(?:[?#][^\s'"<>]*)?\1""")
_GATE = re.compile(
    r"(?P<enablejs>(?:^|\bplease |\bmust |\bneed to |[.!:,] )(?:enable|turn on) javascript\b"
    r"|(?:^|请|請|需|須)(?:启用|啟用|开启|開啟)\s*javascript)"
    r"|(?P<consent>before you continue to google|在(?:继续访问|繼續使用)\s*google)"
    r"|(?P<denied>unusual traffic from|^access denied\b|不寻常的流量|不尋常的流量)"
    r"|(?P<interstitial>trouble accessing google search|your client has issued|that['’]s an error)", re.I)
_CONSENT = re.compile(r"(?:https?:)?//consent\.google\.com(?:[/?#]|$)", re.I)
_QUERY_TITLE = re.compile(r"[-–—] Google (?:Search|搜索|搜尋)$", re.I)


class _Frame(NamedTuple):
    tag: str = ""
    hidden: bool = False
    content: bool = False
    snippet: bool = False
    heading: bool = False
    link: bool = False
    footer: list | None = None
    inert: bool = False
    noscript: bool = False


class _Search(HTMLParser):
    """Look for static structure. Never evaluate scripts or infer a location from links."""

    def __init__(self, selectors=None):
        super().__init__()
        self.stack = [_Frame()]
        self.selectors = selectors if selectors is not None else set()
        self.static_style = self.late_style = False
        self.result = self.challenge = self.script = False
        self.consent = False
        self.refresh = self.fallback = None
        self.prompts = []
        self.tags = 0
        self.body = []
        self.footers = []
        self.body_size = self.footer_size = 0

    def handle_starttag(self, tag, attrs):
        self.tags += 1
        if self.tags > 65536 or len(self.stack) > 256 or len(attrs) > 256:
            raise ValueError("page structure limit")
        parent = self.stack[-1]
        fields = dict(attrs)
        name, role = fields.get("id") or "", fields.get("role")
        classes = (fields.get("class") or "").split()
        if tag == "style":
            self.static_style = ((not parent.hidden or parent.tag == "head")
                                 and "media" not in fields and "disabled" not in fields)
        if tag == "br":
            self.handle_data("\n")
        if tag in _VOID and tag != "meta":
            return
        if tag == "script":
            self.script = True
        inert = (parent.inert or tag in ("script", "style", "template", "textarea")
                 or "hidden" in fields or (fields.get("aria-hidden") or "").lower() == "true"
                 or _HIDDEN.search(fields.get("style") or "") is not None
                 or "#" + name in self.selectors or any("." + value in self.selectors for value in classes))
        noscript = parent.noscript or tag == "noscript"
        if tag == "meta":
            if (not inert and not parent.snippet and
                    (fields.get("http-equiv") or "").strip().lower() == "refresh"):
                value = fields.get("content") or ""
                kind = "enablejs" if len(value) <= 4096 and _ENABLEJS.fullmatch(value.strip()) else "refresh"
                if noscript:
                    self.fallback = kind
                else:
                    self.refresh = kind
            return
        hidden = parent.hidden or noscript or inert or tag in ("head", "title")
        if not hidden and not parent.snippet:
            if (name == "captcha-form" or "g-recaptcha" in classes
                    or (tag == "iframe" and "/recaptcha/" in (fields.get("src") or ""))):
                self.challenge = True
            if tag in ("form", "iframe") and _CONSENT.match(fields.get("action" if tag == "form" else "src") or ""):
                self.consent = True
        content = parent.content or tag == "main" or role == "main" or name in (
            "main", "search", "rso", "ires", "res", "topstuff")
        snippet = parent.snippet or tag in ("a", "article", "aside", "blockquote") or name in (
            "search", "rso", "ires", "res")
        heading = parent.heading or tag == "h3" or role == "heading"
        link = parent.link or (tag == "a" and (fields.get("href") or "").startswith(
            ("https://", "http://", "//", "/url?")))
        footer = parent.footer
        if not (hidden or snippet or heading or link) and footer is None and (
                tag == "footer" or role == "contentinfo" or name in ("foot", "footcnt", "fbar", "footer")):
            if len(self.footers) >= 12:
                raise ValueError("too many footers")
            footer = []
            self.footers.append(footer)
        self.stack.append(_Frame(tag, hidden, content, snippet, heading, link, footer, inert, noscript))

    def handle_endtag(self, tag):
        if len(self.stack) > 1 and self.stack[-1].tag == tag:
            if tag in ("div", "p", "li"):
                self.handle_data("\n")
            self.stack.pop()

    def handle_data(self, data):
        frame = self.stack[-1]
        if frame.hidden:
            if frame.tag == "style" and self.static_style:
                extra = evidence_check.hidden_selectors(data) - self.selectors
                if extra and (self.footers or self.body or self.challenge or self.consent
                              or self.refresh or self.fallback):
                    self.late_style = True
                self.selectors.update(extra)
                if len(self.selectors) > 256:
                    raise ValueError("stylesheet limit")
            if not frame.inert and not frame.snippet and (frame.noscript or frame.tag == "title"):
                text = " ".join(data[:1024].split())
                if frame.tag == "title" and _QUERY_TITLE.search(text):
                    return
                gate = _GATE.search(text)
                if gate and not self.fallback:
                    self.fallback = gate.lastgroup
            return
        if frame.footer is not None:
            self.footer_size += len(data) + 1
            if self.footer_size > _MAX_FOOTER:
                raise ValueError("footer limit")
            frame.footer.append(data)
        elif data.strip():
            if frame.content and frame.link and frame.heading:
                self.result = True
            if self.body_size < 8192:
                part = data[:8192 - self.body_size]
                self.body.append(part)
                if not (frame.snippet or frame.link or frame.heading):
                    self.prompts.append(part)
                self.body_size += len(part) + 1

    def observation(self):
        body = " ".join(" ".join(self.body).split())
        if self.challenge:
            return _item("captcha")
        if self.consent:
            return _item("consent")
        if self.refresh:
            return _item(self.refresh)
        # A normal result can carry a noscript fallback for browsers without JS.
        if self.result:
            kind = "results"
        elif _NO_RESULTS.search(body):
            kind = "no_results"
        elif gate := _GATE.search(" ".join(" ".join(self.prompts).split())):
            # Google sometimes pairs an enablejs refresh with generic help text.
            if gate.lastgroup == "interstitial" and self.fallback == "enablejs":
                return _item("enablejs")
            return _item(gate.lastgroup)
        elif self.fallback:
            return _item(self.fallback)
        elif not (body or self.script or self.footer_size):
            return _item("empty")
        else:
            kind = "unknown"
        # Do not attribute surrounding text to an unterminated footer.
        if self.stack[-1].footer is not None:
            return _item(kind)
        locations = [evidence_check.parse_footer(" ".join(parts)) for parts in self.footers]
        sources = {loc["source"] for loc in locations}
        countries = {loc["country"] for loc in locations if loc["source"] == "ip" and loc["country"]}
        if "conflict" in sources or len(countries) > 1 or ("ip" in sources and sources & {"device", "activity"}):
            return _item(kind, "conflict")
        if "ip" in sources:
            return _item(kind, "ip", next(iter(countries), ""))
        if sources & {"device", "activity"}:
            return _item(kind, "other")
        return _item(kind)


def _item(kind, source="unknown", country=""):
    return {"kind": kind, "source": source, "country": country}


def rendered(result: bool, body: str, footers: list[str]):
    """Observe a visible DOM snapshot without interpreting rendered text as markup."""
    if (type(result) is not bool or not isinstance(body, str) or not isinstance(footers, list)
            or len(footers) > 12 or any(not isinstance(s, str) for s in footers)
            or sum(map(len, footers)) > _MAX_FOOTER):
        return _item("unknown")
    page = _Search()
    page.result = result
    page.handle_data(body[:8192])
    page.footers = [[text] for text in footers if text.strip()]
    page.footer_size = sum(len(parts[0]) for parts in page.footers)
    return page.observation()


def classify(text):
    """Only fixed categories and an explicitly IP-attributed country may leave this function."""
    if not isinstance(text, str) or len(text) > _MAX_HTML:
        return _item("unknown")
    try:
        page = _Search()
        page.feed(text)
        page.close()
        if page.late_style:
            # A stylesheet after the footer may conceal the entire location.
            page = _Search(page.selectors)
            page.feed(text)
            page.close()
        return page.observation()
    except (ValueError, AssertionError, RecursionError, OverflowError):
        return _item("unknown")
