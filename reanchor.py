#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Google IP 地区核对工具，基于 IP-Sentinel 的 Google 模块。

gip 默认将上游兼容模式用于常规动作。独立探针仍用标准客户端。
fingerprint 是第三方预设测试，结果仅描述测试请求。

用法：
  python3 reanchor.py regions                     # 列出可选区域
  python3 reanchor.py exits                       # 并行检查双栈及默认出口
  python3 reanchor.py probe                       # 默认按出口 IP 定位
  python3 reanchor.py probe   --region US-Los_Angeles   # 按洛杉矶预设核对
  python3 reanchor.py run     --region US-Los_Angeles --dry-run   # 只打印计划
  python3 reanchor.py fingerprint                 # 向第三方测试外部预设

  也可以直接给经纬度和国家代码，语言可选：
  python3 reanchor.py run --lat 34.0522 --lon -118.2437 --gl US --hl en-US

  --ipv4 / --ipv6 仅约束 curl_cffi。可选 Chromium 使用系统路由，先复核出口。
"""

import argparse
import hashlib
import ipaddress
import json
import os
import random
import re
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.message import Message
from html.parser import HTMLParser
from http.cookiejar import CookieJar
from pathlib import Path
from types import SimpleNamespace

BASE_DIR = Path(__file__).resolve().parent
# Python -I omits the script directory. Only trust modules next to this script.
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
import evidence_check
import ip_location
import gip_history as history
import gip_http
import gip_observations
import gip_search_page
import gip_keywords
import gip_compat
STATE_DIR = Path(os.environ.get("REANCHOR_HOME", Path.home() / ".ip-reanchor"))
TIMEOUT = 15
PAGE_BYTES = 8 * 1024 * 1024
LOCATION_BYTES = 128 * 1024
HTTP_USER_AGENT = "Google-IP-Checker/1.0 (+https://github.com/ones20250/google_ip)"

# --------------------------------------------------------------------------
# 传输层：优先 curl_cffi，未安装时允许普通 urllib 查询
# --------------------------------------------------------------------------
try:
    from curl_cffi import CurlError, requests as cffi_requests
    from curl_cffi.const import CurlOpt, CurlIpResolve
    HAVE_CFFI = True
except ImportError:
    HAVE_CFFI = False
    CurlError = None


def _ipresolve(ip_version):
    """--ip-version 4/6 → libcurl 的 IPRESOLVE（等同 curl -4 / -6）。"""
    if ip_version == "4":
        return {CurlOpt.IPRESOLVE: CurlIpResolve.V4}
    if ip_version == "6":
        return {CurlOpt.IPRESOLVE: CurlIpResolve.V6}
    return None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _origin(url):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username is not None:
        raise ValueError("无效 HTTP 地址")
    return parsed.scheme, parsed.hostname, parsed.port


class ResponseTooLarge(Exception):
    """The truncated body must not be used as a successful response or as evidence."""


class Transport:
    """每个来源单独管理 Cookie。只有兼容会话可加载和保存受限的跨轮偏好。"""

    def __init__(self, interface: str | None = None, ip_version: str | None = None,
                 *, trust_env: bool = True, body_limit=None, timeout=None):
        self.interface = interface
        self.ip_version = ip_version
        self.trust_env = trust_env
        self.body_limit = body_limit
        self.timeout = TIMEOUT if timeout is None else timeout
        self._jars = {}
        self.session = None
        self.identity = None
        self.previous_origin = None
        self.final_url = ""

    def get(self, url, headers=None, cookies=False, allow_redirects=True):
        origin = _origin(url)
        # 仅接收本工具需要的内容偏好，拒绝外部 Cookie、Referer 和设备身份头。
        headers = {k: v for k, v in (headers or {}).items() if k.lower() in ("accept", "accept-language")}
        if any(not isinstance(v, str) or not v.isprintable() for v in headers.values()):
            raise ValueError("请求头含无效字符")
        headers["User-Agent"] = HTTP_USER_AGENT
        if self.session is not None:
            headers["User-Agent"] = self.session.ua
            if origin[0] == "https" and origin == self.previous_origin and origin[2] is None:
                headers["Referer"] = "https://" + origin[1] + "/"
        jar = None
        if cookies is True and origin[0] == "https":
            jar = self._jars.setdefault(origin, CookieJar())
        # 两种传输都关闭自动重定向，逐跳限制同源，避免把 Cookie 带到其他主机。
        for hop in range(6):
            self.response_url = self.final_url = url
            status, response_headers, text = self._request(url, headers, jar)
            if not allow_redirects or status not in gip_http.REDIRECTS:
                break
            if is_blocked(status, url, text, response_headers):
                break
            url = gip_http.resolve(url, gip_http.location(response_headers))
            if not url:
                break
            if _origin(url) != origin or hop == 5:
                self.final_url = url
                break
        return status, response_headers, text, {}

    def _request(self, url, headers, jar):
        req = urllib.request.Request(url, headers=headers)
        if jar is not None:
            jar.add_cookie_header(req)
        if HAVE_CFFI:
            request_headers = dict(headers)
            if req.has_header("Cookie"):
                request_headers["Cookie"] = req.get_header("Cookie")
            kw = dict(headers=request_headers, allow_redirects=False, timeout=self.timeout)
            if self.session is not None:
                # One of the six bundled profiles. Do not add another set of
                # default client hints that may describe a different platform.
                kw.update(impersonate=self.session.preset, default_headers=False)
            if self.interface:
                kw["interface"] = self.interface
            opts = _ipresolve(self.ip_version) or {}
            if not self.trust_env:
                opts[CurlOpt.PROXY] = b""
            sample = None
            if self.identity is not None and url.startswith("https://"):
                # Observe the existing transfer. Never enable curl's default
                # verbose printer or issue an extra request for diagnostics.
                try:
                    from identity_wire import Sample
                    sample = Sample()
                    opts.update({CurlOpt.DEBUGFUNCTION: sample, CurlOpt.VERBOSE: 1})
                except (ImportError, AttributeError):
                    self.identity = sample = None
            if opts:
                kw["curl_options"] = opts
            # Bound the decompressed body while receiving it. Keep the
            # response code and headers so even an oversized 429 stops the job.
            if self.body_limit is not None:
                data = bytearray()

                def receive(chunk):
                    data.extend(chunk[:self.body_limit + 1 - len(data)])

                kw["content_callback"] = receive
            response = cffi_requests.get(url, **kw)
            if sample is not None:
                observe, self.identity = self.identity, None
                try:
                    observe(sample.summary(kw.get("impersonate", "standard")))
                except Exception:
                    # Diagnostic storage failure must not alter response handling.
                    pass
            status = response.status_code
            text = data.decode("utf-8", "replace") if self.body_limit is not None and data else response.text
            # 保留独立的 Set-Cookie 字段，让 CookieJar 处理路径、过期与删除。
            fields = Message()
            raw = response.headers
            for key, value in (raw.multi_items() if hasattr(raw, "multi_items") else raw.items()):
                fields[key] = value
        else:
            handlers = [NoRedirect()]
            if not self.trust_env:
                handlers.append(urllib.request.ProxyHandler({}))
            opener = urllib.request.build_opener(*handlers)
            try:
                response = opener.open(req, timeout=self.timeout)
            except urllib.error.HTTPError as error:
                response = error
            with response:
                status, fields = response.code, response.headers
                size = -1 if self.body_limit is None else self.body_limit + 1
                # A timeout reading a refusal body must not hide its status code.
                raw_body = b"" if status in (401, 403, 429) else response.read(size)
                text = raw_body.decode("utf-8", "replace")
        if self.body_limit is not None and 200 <= status < 300:
            received = len(data) if HAVE_CFFI else len(raw_body)
            if received > self.body_limit and not is_blocked(status, url, text):
                raise ResponseTooLarge
        if jar is not None:
            jar.extract_cookies(SimpleNamespace(info=lambda: fields), req)
        public = {k.lower(): v for k, v in fields.items() if k.lower() not in ("set-cookie", "set-cookie2")}
        locations = fields.get_all("Location", [])
        if status in gip_http.REDIRECTS and len(locations) > 1:
            # An ambiguous target must never be followed. Preserve a refusal
            # even when a different Location appeared later in the response.
            public["location"] = next((value for value in locations
                                       if is_blocked(status, url, "", {"location": value})), "")
        return status, public, text


# --------------------------------------------------------------------------
# 区域与词库
# --------------------------------------------------------------------------
# 仅用于没有本国城市预设的内容语言偏好，不作为出口或系统语言的实测证据。
COUNTRY_LANGUAGE = {
    "AR": "es-AR", "AT": "de-AT", "AZ": "az-AZ", "BE": "nl-BE", "BR": "pt-BR",
    "CH": "de-CH", "CL": "es-CL", "CN": "zh-CN", "CO": "es-CO", "CZ": "cs-CZ",
    "DK": "da-DK", "EE": "et-EE", "EG": "ar-EG", "FI": "fi-FI", "GR": "el-GR",
    "HR": "hr-HR", "HU": "hu-HU", "IE": "en-IE", "IL": "he-IL", "IS": "is-IS",
    "IT": "it-IT", "KE": "en-KE", "LT": "lt-LT", "LV": "lv-LV", "MX": "es-MX",
    "NO": "nb-NO", "NZ": "en-NZ", "PE": "es-PE", "PK": "ur-PK", "PL": "pl-PL",
    "PT": "pt-PT", "RO": "ro-RO", "RS": "sr-RS", "RU": "ru-RU", "SE": "sv-SE",
    "SI": "sl-SI", "SK": "sk-SK", "UA": "uk-UA", "UY": "es-UY", "ZA": "en-ZA",
}


def load_regions():
    data = json.loads((BASE_DIR / "regions.json").read_text(encoding="utf-8"))
    for region in data["regions"]:
        # 上游部分预设引用邻近地区的标签（例如澳门的 zh-HK）。只保留其语言和文字。
        parts = validate_language(region["hl"]).split("-")
        if len(parts) > 1 and len(parts[-1]) == 2 and parts[-1].upper() != geo_code(region):
            region["hl"] = "-".join([*parts[:-1], geo_code(region)])
        region["language_source"] = "preset"
    return {r["code"]: r for r in data["regions"]}


def validate_language(hl: str) -> str:
    """接收单个语言标记，支持可选文字和地区，如 zh-Hant-TW。"""
    if not isinstance(hl, str) or not re.fullmatch(
            r"[a-zA-Z]{2,3}(?:-[a-zA-Z]{4})?(?:-(?:[a-zA-Z]{2}|[0-9]{3}))?", hl):
        raise ValueError("--hl 需要单个语言代码，如 en、en-US 或 zh-Hant-TW")
    return hl


def build_custom_region(lat, lon, gl, hl, regions):
    """国家来自已核对的出口或用户明确输入。坐标只用于在同一国家内选择语言。"""
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("经纬度超出范围")
    if not isinstance(gl, str) or not re.fullmatch("[a-zA-Z]{2}", gl):
        raise ValueError("手动坐标须用 --gl 指定两位国家代码，例如 --gl US")
    gl = "GB" if gl.upper() == "UK" else gl.upper()
    if hl is not None:
        source = "manual"
    else:
        nearest = min((r for r in regions.values() if geo_code(r) == gl),
                      key=lambda r: (r["lat"] - lat) ** 2 + (r["lon"] - lon) ** 2,
                      default=None)
        if nearest is not None:
            hl, source = nearest["hl"], "preset"
        elif gl in COUNTRY_LANGUAGE:
            hl, source = COUNTRY_LANGUAGE[gl], "country"
        else:
            hl, source = "en", "fallback"
    hl = validate_language(hl)
    country = "UK" if gl == "GB" else gl
    # 保留原有四位小数分组精度，日志和历史记录使用不含明文坐标的标识。
    point_id = hashlib.sha256(f"{lat:.4f},{lon:.4f}".encode()).hexdigest()[:16]
    return {"code": f"CUSTOM-{point_id}", "country": country, "city": "Custom",
            "name": "自定义位置", "lat": lat, "lon": lon, "hl": hl, "gl": gl,
            "language_source": source}


def accept_language(region):
    hl = validate_language(region["hl"])
    if "-" not in hl and region.get("language_source") not in ("manual", "fallback"):
        hl = validate_language(f"{hl}-{geo_code(region)}")
    seen = set()
    values = []
    for tag, quality in ((hl, ""), (hl.split("-")[0], ";q=0.9"), ("en", ";q=0.5")):
        if tag.lower() not in seen:
            seen.add(tag.lower())
            values.append(tag + quality)
    return ",".join(values)


def geo_code(region):
    return "GB" if region["gl"] == "UK" else region["gl"]


def browser_preferences(region):
    """Derive only temporary context settings from this round's verified egress."""
    if not region or region.get("location_source") != "ip":
        return {}
    settings = {}
    if region.get("language_source") in ("country", "preset"):
        settings["locale"] = accept_language(region).split(",", 1)[0]
    zone = ip_location.valid_timezone(region.get("timezone"))
    if zone:
        settings["timezone_id"] = zone
    return settings


def fetch_trending(region, ip_version=None, interface=None):
    """读取当前地区热搜，使用与常规请求相同的出口设置。"""
    url = f"https://trends.google.com/trending/rss?geo={geo_code(region)}"
    t = Transport(interface, ip_version, body_limit=gip_keywords.MAX_RSS_BYTES)
    try:
        status, headers, text, _ = _checked_get(t, url)
    except ResponseTooLarge:
        raise gip_keywords.RefreshError("oversize") from None
    except Exception:
        raise gip_keywords.RefreshError("network") from None
    if is_blocked(status, t.final_url, text, headers):
        print("热搜请求受限，已停止。", file=sys.stderr)
        sys.exit(3)
    if status != 200:
        raise gip_keywords.RefreshError(f"HTTP {status}")
    if len(text.encode("utf-8")) > gip_keywords.MAX_RSS_BYTES:
        raise gip_keywords.RefreshError("oversize")
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise gip_keywords.RefreshError("xml")
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError):
        raise gip_keywords.RefreshError("xml") from None
    return [(title.text or "").strip(" \t\r\n") for title in root.iterfind("./channel/item/title")]


def load_keywords(region, log, ip_version=None, interface=None):
    """优先读取 24h 缓存，再尝试热搜，网络故障时回退到种子词库。"""
    return gip_keywords.load(BASE_DIR, STATE_DIR, region, log,
                             lambda: fetch_trending(region, ip_version, interface))


# --------------------------------------------------------------------------
# 日志与状态
# --------------------------------------------------------------------------
def make_logger(region_code):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    log_file = STATE_DIR / "reanchor.log"

    def log(level, msg):
        line = f"[{datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S} UTC] [{level:<5}] [{region_code}] {msg}"
        try:
            print(line, flush=True)
        except BrokenPipeError:
            pass
        history.rotate(log_file)
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    return log


class InitialExitUnreachable(Exception):
    """仅供受管双栈任务报告首查出口时的连接故障。"""


def _connection_failure(error):
    """Only these no-response failures are eligible for the initial dual-stack retry."""
    # 超时也可能发生在服务器已经返回限流或重定向响应之后。
    if getattr(getattr(error, "response", None), "status_code", None) not in (None, 0):
        return ""
    if CurlError is not None and isinstance(error, CurlError):
        return {6: "dns", 7: "connect", 28: "timeout"}.get(getattr(error, "code", None), "")
    if isinstance(error, TimeoutError):
        return "timeout"
    return "connect" if isinstance(error, ConnectionRefusedError) else ""


def _matches_family(ip, family):
    return str(ip.version) == family and getattr(ip, "ipv4_mapped", None) is None


def public_ip(interface=None, ip_version=None, *, initial_dual=False, backup=False, timeout=None):
    """Validate the reply and address family before using an egress identity."""
    # The universal endpoint changes only the hostname, never curl's IPRESOLVE.
    url = {"4": "https://api.ipify.org/", "6": "https://api6.ipify.org/"}.get(
        None if backup else ip_version, "https://api64.ipify.org/")
    if not HAVE_CFFI and (interface or ip_version):
        return "unknown"
    try:
        status, _, body, _ = Transport(interface, ip_version, body_limit=1024, timeout=timeout).get(
            url, allow_redirects=False)
    except Exception as error:
        if initial_dual and (reason := _connection_failure(error)):
            raise InitialExitUnreachable(reason) from None
        return "unknown"
    if status != 200 or not isinstance(body, str) or len(body) > 64 or "%" in body:
        return "unknown"
    try:
        ip = ipaddress.ip_address(body.strip())
    except ValueError:
        return "unknown"
    # An egress service must report global unicast, even for the default route.
    # Local interface bindings are independent and may still use private addresses.
    if (not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_link_local
            or getattr(ip, "is_site_local", False) or getattr(ip, "ipv4_mapped", None) is not None
            or (ip_version and not _matches_family(ip, ip_version))):
        return "unknown"
    return str(ip)


def _initial_dual_exit(interface, family):
    # Preserve the original 15 s first attempt. At most one 1 s wait and two
    # 4 s calls, sequentially. Never retry a reply, a TLS error or a recheck.
    first_error = ""
    for check, timeout in (("primary", TIMEOUT), ("retry", 4), ("backup", 4)):
        if check == "retry":
            time.sleep(1)
        try:
            ip = public_ip(interface, family, initial_dual=True, backup=check == "backup", timeout=timeout)
        except InitialExitUnreachable as exc:
            first_error = first_error or str(exc)
            continue
        return ip, check, first_error
    history.exit_check(STATE_DIR, family, "unreachable", first_error)
    raise InitialExitUnreachable


def _round_exit(args, family):
    # The pre- and post-probe checks must query the same endpoint as this
    # round's first successful lookup. Never switch providers mid-round.
    if getattr(args, "_backup_exit", False):
        return public_ip(args.bind, family, backup=True)
    return public_ip(args.bind, family)


def show_exits(interface):
    if not HAVE_CFFI:
        sys.exit("双栈检测需要 curl_cffi，请先安装依赖")
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda family: public_ip(interface, family), ("4", "6", None)))
    for name, result in zip(("IPv4", "IPv6", "默认"), results):
        print(f"{name}  {result if result != 'unknown' else '未测通'}")
    if all(result == "unknown" for result in results):
        sys.exit("未能核实出口，请检查网络和绑定参数")


def confirm_exit(args, *, initial_dual=False):
    if not HAVE_CFFI and (args.bind or args.ip_version or args.expect_ip or args.browser):
        sys.exit("需要 curl_cffi 才能确保指定的出口生效")
    expected = ipaddress.ip_address(args.expect_ip) if args.expect_ip else None
    if expected and args.ip_version and not _matches_family(expected, args.ip_version):
        sys.exit("--expect-ip 与指定协议族不一致")
    family = args.ip_version or (str(expected.version) if expected else None)
    if family and args.bind:
        try:
            bound = ipaddress.ip_address(args.bind)
        except ValueError:
            pass  # 允许使用网卡名。
        else:
            if not _matches_family(bound, family):
                sys.exit("--bind 与指定协议族不一致")
    if initial_dual:
        ip, check, error = _initial_dual_exit(args.bind, family)
        args._backup_exit = check == "backup"
    else:
        ip = _round_exit(args, family)
    rejected = ip == "unknown" or (expected is not None and ipaddress.ip_address(ip) != expected)
    if initial_dual:
        history.exit_check(STATE_DIR, family, "rejected" if rejected else check, error)
    if rejected:
        print("出口未测通或与登记地址不同，已中止。请运行 exits 复核。", file=sys.stderr)
        sys.exit(3)
    args.exit_id = hashlib.sha256(ip.encode()).hexdigest()[:16]
    if HAVE_CFFI:
        args.ip_version = str(ipaddress.ip_address(ip).version)
    return ip


# --------------------------------------------------------------------------
# Regional evidence is collected without user cookies or a forced locale.
PROBES = (
    ("google", "https://www.google.com/", evidence_check.google_signal),
    ("yt_premium", "https://www.youtube.com/premium", evidence_check.youtube_signal),
    ("yt_music", "https://music.youtube.com/", evidence_check.youtube_music_signal),
)


_REFUSALS = (401, 403, 429)
_CONSENT_HOSTS = gip_http.CONSENT_HOSTS


def _checked_get(transport, url, **kwargs):
    """Keep a known refusal even if the client failed while reading the body."""
    try:
        return transport.get(url, **kwargs)
    except Exception as error:
        # A bare curl error code is not an HTTP status.
        status = (error.code if isinstance(error, urllib.error.HTTPError)
                  else getattr(getattr(error, "response", None), "status_code", None))
        if status in _REFUSALS:
            return status, {}, "", {}
        raise


class _ConsentPage(HTMLParser):
    """Match actual consent forms or frames, not JS bundles or ordinary links."""
    found = False

    def handle_starttag(self, tag, attrs):
        if tag not in ("form", "iframe"):
            return
        target = dict(attrs).get("action" if tag == "form" else "src")
        if target:
            try:
                parsed = urllib.parse.urlsplit(target)
            except ValueError:
                return
            if parsed.scheme in ("", "http", "https") and parsed.hostname in _CONSENT_HOSTS:
                self.found = True


def _block_reason(status, url, text, headers=None):
    """Keep the refusal test and its redacted explanation on the same code path."""
    def restricted(target):
        try:
            parts = urllib.parse.urlsplit(target)
        except ValueError:
            return None
        if (parts.hostname or "").rstrip(".") in _CONSENT_HOSTS:
            return "consent"
        if parts.path.startswith("/sorry") or (gip_http.is_hk_wrapper(parts)
                                               and gip_http.restricted_wrapper(parts.query)):
            return "denied"

    if status in _REFUSALS:
        return "denied"
    if reason := restricted(url):
        return reason
    if 300 <= status < 400 and headers:
        for key, value in headers.items():
            if key.lower() == "location":
                try:
                    target = urllib.parse.urljoin(url, value)
                except (ValueError, TypeError):
                    continue
                if reason := restricted(target):
                    return reason
    folded = text.lower()
    if "consent." in folded and ("<form" in folded or "<iframe" in folded):
        page = _ConsentPage()
        page.feed(text)
        page.close()
        if page.found:
            return "consent"
    if "unusual traffic from your computer network" in folded or "检测到您的计算机网络发出了不寻常的流量" in text:
        return "denied"
    if evidence_check.has_captcha(text):
        return "captcha"
    return None


def is_blocked(status, url, text, headers=None):
    return _block_reason(status, url, text, headers) is not None


def read_signal(transport, url, parser):
    try:
        status, headers, text, _ = _checked_get(transport, url)
        final_url = getattr(transport, "final_url", url)
        if is_blocked(status, final_url, text, headers):
            source = "blocked"
        elif status in gip_http.REDIRECTS or _origin(final_url) != _origin(url):
            source = "redirect"
        elif status != 200:
            source = "http_error"
        else:
            return {**parser(text), "http": status}
        signal = {"country": "", "source": source, "http": status}
        if status in gip_http.REDIRECTS:
            origin = getattr(transport, "response_url", None)
            signal["redirect"] = gip_http.redirect_info(origin if isinstance(origin, str) else url, headers)
        return signal
    except Exception as exc:
        return {"country": "", "source": "error", "error": type(exc).__name__}


def check_google(family):
    """Optional independent home-page check. Never replay a Location or a search."""
    from vps_resume import proxy_settings

    if family not in ("4", "6") or not HAVE_CFFI or proxy_settings():
        print("无法确保直连指定协议族。请检查代理环境变量和 curl_cffi 安装。")
        return 4
    print(f"IPv{family} 独立首页核验，不携带搜索词、坐标、Cookie 或指定地区。")
    before = public_ip(None, family)
    if before == "unknown":
        print("未核实本次出口，未访问 Google。")
        return 4
    target = "https://www.google.com/"
    result = None
    for label in ("Google 首页", "香港站独立首页"):
        client = Transport(None, family, trust_env=False, body_limit=PAGE_BYTES)
        try:
            code, headers, text, _ = _checked_get(client, target, allow_redirects=False)
            if is_blocked(code, target, text, headers):
                print(label, f"HTTP {code}，遇到访问限制或同意页，停止核验。")
                return 3
            if code == 200:
                result = evidence_check.google_signal(text)
                print(label, "HTTP 200")
                break
            if code not in gip_http.REDIRECTS:
                print(label, f"HTTP {code}，没有可核对的页面。")
                return 4
            info = gip_http.redirect_info(target, headers)
            print(label, f"HTTP {code} →", gip_http.redirect_label(info))
            # Only an unambiguous HTTPS root redirect can trigger one new, fixed
            # public URL. Discard the entire query, even for the same host.
            location = gip_http.resolve(target, gip_http.location(headers))
            if not location or code != 302 or target != "https://www.google.com/" or not gip_http.is_hk(info):
                break
            parts = urllib.parse.urlsplit(location)
            if (parts.netloc.lower() not in ("www.google.com.hk", "www.google.com.hk:443",
                                            "google.com.hk", "google.com.hk:443")
                    or parts.path not in ("", "/") or parts.fragment):
                break
            target = "https://" + info["host"] + "/"
        except Exception:
            print(label, "读取失败，无法确认。")
            return 4
    if not result:
        print("未继续跳转，域名不能判定国家。")
        return 4
    if public_ip(None, family) != before:
        print("核验前后无法确认同一出口，舍弃本次读数。")
        return 4
    if result["source"] == "footer_ip" and result["country"]:
        print("明确标注 IP 来源的页脚国家", result["country"])
    elif result["source"] == "userLocationCountryCode" and result["country"]:
        print("页面地区字段", result["country"], "（没有明确的 IP 来源，不能据此确认 IP 地区）")
    else:
        print("页面读数冲突。" if result["source"] == "conflict" else "页面没有明确的国家读数。")
        return 4
    print("仅代表本次页面。ipify 前后读数一致，不保证所有站点的出口相同。未写入后台或保养统计。")
    return 0


def browser_evidence(args, ip, region):
    from browser_check import verify

    # User-initiated checks always run. Scheduled checks share a daily limit per exit.
    marker = STATE_DIR / f"browser_{args.exit_id}_{geo_code(region)}.time"
    if args.cmd == "run":
        if marker.exists() and time.time() - marker.stat().st_mtime < 86400:
            previous = marker.stat().st_mtime
            return {"status": "not_due",
                    "last_check": datetime.fromtimestamp(previous, timezone.utc).isoformat(),
                    "next_check": datetime.fromtimestamp(previous + 86400, timezone.utc).isoformat()}
    position = (region["lat"], region["lon"]) if args.allow_location else None
    result = verify(ip, allow_location=args.allow_location, position=position, **browser_preferences(region))
    if args.cmd == "run" and result["status"] in ("ok", "no_footer"):
        marker.touch()
    footer = result.get("footer") or {}
    # No need to retain a neighbourhood name, even when the source is an IP.
    footer.pop("place", None)
    return result


def _log_browser(log, result):
    if result.get("regional") == "fallback":
        log("WARN", "Chromium 未接受临时地区设置，本次沿用原生环境。")
    elif result.get("regional") == "verified":
        log("BROWSER", "临时会话已再次核对出口，仅代表到 ipify 的线路。")
    if result.get("status") == "not_due":
        log("BROWSER", f"距上次检查不足 24 小时，上次 {result['last_check']}，下次最早 {result['next_check']}")
        return
    footer = result.get("footer") or {}
    log("BROWSER", f"浏览器={result['status']} 页脚来源={footer.get('source', 'unknown')} "
        f"地区={footer.get('country') or '未知'} 定位操作={result.get('location', 'off')} "
        f"权限={result.get('permission', 'off')} 读数={result.get('reading', 'not_requested')} "
        f"{result.get('error', '')}".strip())


def expected_country(region):
    return region.get("expected_country", None if region.get("location_source") == "ip" else geo_code(region))


def run_probe(region, args, ip, log, *, blocked=False):
    t = Transport(args.bind, args.ip_version, body_limit=PAGE_BYTES)
    target = expected_country(region)
    signals = {}
    for name, url, parser in PROBES:
        if blocked:
            signals[name] = {"country": "", "source": "skipped"}
        else:
            signals[name] = read_signal(t, url, parser)
            blocked = signals[name]["source"] == "blocked"

    browser = {}
    conflict = any(s["source"] == "conflict" for s in signals.values())
    if args.browser and not blocked:
        browser = browser_evidence(args, ip, region)
        footer = browser.get("footer") or {}
        if footer.get("source") == "conflict":
            conflict = True
        if browser["status"] == "ok" and footer.get("source") == "ip" and footer.get("country"):
            original = signals["google"]["country"]
            if original and original != footer["country"]:
                conflict = True
            elif not original:
                signals["google"] = {"country": footer["country"], "source": "browser_footer_ip",
                                     "homepage": signals["google"]}
        blocked = browser["status"] == "blocked"
    google, prem, music = (signals[name]["country"] for name, *_ in PROBES)
    browser_failed = browser.get("status") not in (None, "ok", "not_due", "no_footer")
    if blocked:
        result = "BLOCKED"
    elif conflict:
        result = "CONFLICT"
    else:
        result = evidence_check.verdict(target, google, prem, music)
        if browser_failed and result not in ("UNKNOWN", "CONFLICT"):
            result = "PARTIAL"
    unavailable = all(s["source"] in ("http_error", "error", "redirect") for s in signals.values())
    if not (blocked or browser_failed or unavailable):
        # A route change during collection invalidates this sample for the initial exit.
        observed = _round_exit(args, args.ip_version)
        if observed != ip:
            log("WARN", "采集后无法确认同一出口，本轮不计入历史，已停止。")
            args.failure_reason = "采集后出口改变或无法核对"
            sys.exit(3)
    rec = {"ts": datetime.now(timezone.utc).isoformat(), "region": region["code"],
           "expected_country": target,
           "ip_country": geo_code(region) if region.get("location_source") == "ip" else None,
           "session": getattr(args, "session_status", "probe"),
           "target": target, "ip_version": args.ip_version or "any", "exit_id": args.exit_id,
           "route": getattr(args, "route", "unknown"),
           "jump": google, "yt_premium": prem, "yt_music": music, "verdict": result,
           "location_source": region.get("location_source", "city"),
           "signals": signals, "browser": browser}
    if hasattr(args, "request_summary"):
        rec["requests"] = args.request_summary
    if rec["route"] == "dual":
        gip_observations.tag_revision(rec, BASE_DIR)
    stop = blocked or browser_failed or unavailable
    if stop:
        args.failure_reason = ("访问受限" if blocked else "浏览器检查失败" if browser_failed else "所有探针请求失败")
    try:
        history.append_record(STATE_DIR, rec)
        if browser:
            _log_browser(log, browser)
        detail = " ".join(f"{name}={item['country'] or '-'}({item['source']})"
                          for name, item in signals.items())
        log("PROBE", f"{result} 期望={target or '未设置'} 出口={args.exit_id} {detail}")
        for name, signal in signals.items():
            response = signal.get("homepage", signal)
            if "redirect" in response:
                log("PROBE", f"{name} 探针 {gip_http.describe(response)}")
        if stop:
            log("WARN", args.failure_reason + "，已停止。请人工检查。")
    finally:
        # The supervisor must receive the protective exit code even if logging failed.
        if stop:
            sys.exit(3)
    return rec


# --------------------------------------------------------------------------
# 保养模式按同一线路首末两次有效观测的跨度判断，等待时间不计入。
#   - 每 6 小时一轮轻动作（2 个动作 + 探针），每天一轮全量动作压舱
#   - 其他轮次核对出口后跳过
#   - 探针一旦不再 OK，连续 OK 中断，自动回到每轮全量，直到重新连续 OK 满 3 天
# 唤醒间隔由外层调度器决定。降频决策在脚本内。手动跑（终端）和
# 显式 --actions 的运行不降频；--no-maintain 可整体关掉。
# --------------------------------------------------------------------------
MAINTAIN_SPAN = history.MAINTAIN_SPAN
MAINTAIN_MIN_OK_RECORDS = history.MAINTAIN_MIN_OK_RECORDS
MAINTAIN_LIGHT_HOURS = 6      # 保养期轻动作间隔
MAINTAIN_FULL_HOURS = 24      # 保养期全量压舱间隔
MAINTAIN_LIGHT_ACTIONS = 2


def _maintain_key(region, args):
    # Older keys have no selection mode. Never guess a route or inherit its wait.
    return (f"{getattr(args, 'route', 'unknown')}|{region['code']}|{expected_country(region) or '-'}|"
            f"{args.ip_version or 'any'}|{args.exit_id}")


def _ok_streak(region, args):
    """Return count and measured UTC endpoints, never extrapolating to the current time."""
    streak = history.MaintenanceStreak(
        region["code"], expected_country(region), args.ip_version or "any", args.exit_id,
        getattr(args, "route", "unknown"), automatic=region.get("location_source") == "ip")
    for rec, stamp in history.records(STATE_DIR):
        streak.observe(rec, stamp)
    return streak.result(datetime.now(timezone.utc))


def decide_maintain(region, args, log):
    """返回 None=照常全量 / 'full'=保养期全量压舱 / 'light'=轻动作 / 'skip'=本轮跳过。"""
    if (getattr(args, "no_maintain", False) or args.dry_run or args.actions
            or sys.stdout.isatty()):
        return None
    count, start, last = _ok_streak(region, args)
    if not history.maintenance_ready(count, start, last):
        return None
    state = history.read_json(STATE_DIR / "maintain_state.json")
    mine = state.get(_maintain_key(region, args), {})
    if not isinstance(mine, dict):
        mine = {}
    now = datetime.now(timezone.utc)

    def _hours_ago(field):
        raw = mine.get(field)
        if not raw:
            return None
        try:
            hours = (now - datetime.fromisoformat(raw)).total_seconds() / 3600
            return hours if hours >= 0 else None
        except Exception:
            return None

    # A partial attempt must not claim completion or trigger an extra round.
    def since(kind):
        ages = (_hours_ago("last_" + kind), _hours_ago("attempt_" + kind))
        return min((age for age in ages if age is not None), default=None)

    since_full = since("full")
    since_light = since("light")
    if since_full is None or since_full >= MAINTAIN_FULL_HOURS:
        mode = "full"
    elif since_light is None or since_light >= MAINTAIN_LIGHT_HOURS:
        mode = "light"
    else:
        mode = "skip"
    log("INFO", f"保养模式：首末有效观测相隔 {(last - start).total_seconds() / 3600:.1f} 小时（{count} 条），本轮={mode}"
                + ("（每天一次全量压舱）" if mode == "full" else
                   "（轻动作）" if mode == "light" else "（距上次保养动作不足 6 小时）"))
    return mode


def record_maintenance(region, args, mode, *, complete):
    if mode not in ("full", "light"):
        return
    path = STATE_DIR / "maintain_state.json"
    state = history.read_json(path)
    key = _maintain_key(region, args)
    mine = state.get(key)
    if not isinstance(mine, dict):
        mine = {}
    prefix = "last_" if complete else "attempt_"
    stamp = history.now()
    mine[prefix + "light"] = stamp
    if mode == "full":
        mine[prefix + "full"] = stamp
    state[key] = mine
    history.save_json(path, state)


# --------------------------------------------------------------------------
# 常规 HTTP 操作。只使用所选地区和本轮临时状态。
# --------------------------------------------------------------------------
CONNECTIVITY_URL = "https://connectivitycheck.gstatic.com/generate_204"
ECO_URLS = ["https://about.google/", "https://safety.google/",
            "https://support.google.com/?hl={hl}"]


# 地图查询按选定语言选择设施词。
MAP_LOCAL_TERMS = {
    "ar": ["صيدلية قريبة", "مقهى قريب", "مخبز قريب", "مكتبة عامة قريبة"],
    "az": ["yaxınlıqdakı aptek", "yaxınlıqdakı kafe", "yaxınlıqdakı kitabxana", "yaxınlıqdakı çörək sexi"],
    "bg": ["аптека наблизо", "кафене наблизо", "пекарна наблизо", "библиотека наблизо"],
    "cs": ["lékárna v okolí", "kavárna v okolí", "pekárna v okolí", "knihovna v okolí"],
    "da": ["apotek i nærheden", "café i nærheden", "bageri i nærheden", "bibliotek i nærheden"],
    "el": ["φαρμακείο κοντά μου", "καφετέρια κοντά μου", "φούρνος κοντά μου", "βιβλιοθήκη κοντά μου"],
    "et": ["apteek lähedal", "kohvik lähedal", "pagarikoda lähedal", "raamatukogu lähedal"],
    "fi": ["apteekki lähellä", "kahvila lähellä", "leipomo lähellä", "kirjasto lähellä"],
    "he": ["בית מרקחת קרוב", "בית קפה קרוב", "מאפייה קרובה", "ספרייה קרובה"],
    "hr": ["ljekarna u blizini", "kafić u blizini", "pekarnica u blizini", "knjižnica u blizini"],
    "hu": ["gyógyszertár a közelben", "kávézó a közelben", "pékség a közelben", "könyvtár a közelben"],
    "id": ["apotek terdekat", "kedai kopi terdekat", "toko roti terdekat", "perpustakaan terdekat"],
    "is": ["apótek í nágrenninu", "kaffihús í nágrenninu", "bakarí í nágrenninu", "bókasafn í nágrenninu"],
    "it": ["farmacia vicino a me", "bar nelle vicinanze", "panificio vicino a me", "biblioteca nelle vicinanze"],
    "lt": ["vaistinė netoliese", "kavinė netoliese", "kepykla netoliese", "biblioteka netoliese"],
    "lv": ["aptieka tuvumā", "kafejnīca tuvumā", "maiznīca tuvumā", "bibliotēka tuvumā"],
    "mn": ["ойролцоох эмийн сан", "ойролцоох кофе шоп", "ойролцоох талх нарийн боовны дэлгүүр", "ойролцоох номын сан"],
    "nb": ["apotek i nærheten", "kafé i nærheten", "bakeri i nærheten", "bibliotek i nærheten"],
    "nl": ["apotheek in de buurt", "café in de buurt", "bakker in de buurt", "bibliotheek in de buurt"],
    "pl": ["apteka w pobliżu", "kawiarnia w pobliżu", "piekarnia w pobliżu", "biblioteka w pobliżu"],
    "pt": ["farmácia perto de mim", "café perto de mim", "padaria perto de mim", "biblioteca perto de mim"],
    "ro": ["farmacie în apropiere", "cafenea în apropiere", "brutărie în apropiere", "bibliotecă în apropiere"],
    "ru": ["аптека рядом", "кофейня рядом", "пекарня рядом", "библиотека рядом"],
    "sk": ["lekáreň v okolí", "kaviareň v okolí", "pekáreň v okolí", "knižnica v okolí"],
    "sl": ["lekarna v bližini", "kavarna v bližini", "pekarna v bližini", "knjižnica v bližini"],
    "sr": ["апотека у близини", "кафић у близини", "пекара у близини", "библиотека у близини"],
    "sv": ["apotek i närheten", "kafé i närheten", "bageri i närheten", "bibliotek i närheten"],
    "th": ["ร้านขายยาใกล้ฉัน", "ร้านกาแฟใกล้ฉัน", "ร้านเบเกอรี่ใกล้ฉัน", "ห้องสมุดใกล้ฉัน"],
    "tr": ["yakınımdaki eczaneler", "yakınımdaki kafeler", "yakınımdaki fırınlar", "yakınımdaki kütüphaneler"],
    "uk": ["аптека поруч", "кав’ярня поруч", "пекарня поруч", "бібліотека поруч"],
    "ur": ["قریبی فارمیسی", "قریبی کافی شاپ", "قریبی بیکری", "قریبی لائبریری"],
    "vi": ["nhà thuốc gần đây", "quán cà phê gần đây", "tiệm bánh gần đây", "thư viện gần đây"],
    "en": ["coffee near me", "pharmacy near me", "gas station near me",
           "grocery store near me", "restaurants near me", "parking near me",
           "post office near me", "bakery near me", "gym near me", "hardware store near me"],
    "ja": ["近くのコンビニ", "近くのカフェ", "近くの薬局", "近くのガソリンスタンド",
           "近くのスーパー", "近くの駐車場", "近くの郵便局", "近くのパン屋"],
    "de": ["Tankstelle in der Nähe", "Apotheke in der Nähe", "Supermarkt in der Nähe",
           "Café in der Nähe", "Parkplatz in der Nähe", "Post in der Nähe", "Bäckerei in der Nähe"],
    "fr": ["pharmacie à proximité", "café à proximité", "station-service à proximité",
           "supermarché à proximité", "parking à proximité", "boulangerie à proximité"],
    "es": ["farmacia cerca de mí", "cafetería cerca de mí", "gasolinera cerca de mí",
           "supermercado cerca de mí", "aparcamiento cerca de mí", "panadería cerca de mí"],
    "ko": ["근처 편의점", "근처 카페", "근처 약국", "근처 주유소", "근처 마트", "근처 주차장", "근처 우체국"],
    "zh": ["附近的便利店", "附近的咖啡店", "附近的药店", "附近的加油站",
           "附近的超市", "附近的停车场", "附近的邮局", "附近的面包店"],
}


def map_local_term(region):
    base = region["hl"].split("-")[0].lower()
    return random.choice(MAP_LOCAL_TERMS.get(base, MAP_LOCAL_TERMS["en"]))


def pick_kind():
    return random.choice(("search", "news", "maps", "eco", "netprobe"))


def build_action(kind, region, kw, lang_qs, *, share_coordinates=False):
    q = urllib.parse.quote_plus(kw)
    if kind == "search":
        return f"https://www.google.com/search?q={q}&{lang_qs}"
    if kind == "news":
        return f"https://news.google.com/home?{lang_qs}"
    if kind == "maps":
        point = f"/@{region['lat']},{region['lon']},17z" if share_coordinates else ""
        return f"https://www.google.com/maps/search/{q}{point}?{lang_qs}"
    if kind == "eco":
        return random.choice(ECO_URLS).format(hl=region["hl"])
    return CONNECTIVITY_URL


def _action_response(transport, kind, url, headers, *, cookies=True):
    try:
        code, received, text, _ = _checked_get(
            transport, url, headers=headers, cookies=cookies, allow_redirects=False)
        reason = _block_reason(code, transport.final_url, text, received)
        event = gip_http.event(kind, url, code, received, reason is not None)
        if reason and kind == "search":
            event["block_reason"] = reason
    except Exception as error:
        # Never persist the exception message, which can contain the whole URL.
        return {"kind": kind, "http": 0, "result": "error", "error": type(error).__name__}, {}
    if kind == "search" and event["result"] == "ok":
        try:
            # The independent root landing used for some redirects is not a search.
            if urllib.parse.urlsplit(url).path == "/search":
                page = gip_search_page.classify(text)
                if gip_search_page.valid(page):
                    if page["kind"] in ("captcha", "consent", "denied"):
                        # A refusal can be served as an HTTP 200 interstitial.
                        # Only the same explicit refusal classes stop the session.
                        event.update(result="blocked", block_reason=page["kind"])
                    else:
                        event["page"] = page
        except Exception:
            # An optional observation must never turn a completed action into
            # an error or log a page fragment from a parser exception.
            pass
    return event, received


def _search_step(initial, current, received, event):
    """Classify a search redirect without making a request or recording its target."""
    step, reason = gip_compat.search_redirect(initial, current, received)
    if step:
        event["ordinary_302"] = True
    elif reason == "wrapper_blocked":
        event["result"] = "blocked"
    else:
        event["stop_reason"] = reason
        if (reason == "locale" and current != initial
                and gip_compat.ordinary_language_variant(initial, current, received)):
            event["ordinary_302"] = True
            event["language_variant"] = True
    return step, reason


def _follow_action(t, kind, url, headers, event, received, *, cookies=True):
    """Never hand a remote Location to curl or carry the first host's headers across."""
    visited = {url}
    current = url
    for hop in range(gip_compat.MAX_FOLLOWS + 1):
        if event["result"] != "redirect":
            break
        if event["http"] != 302:
            if kind == "search":
                event["stop_reason"] = "status"
            break
        if kind == "search":
            next_step, reason = _search_step(url, current, received, event)
        else:
            next_step = gip_compat.follow_target(kind, url, current, received)
        if not next_step:
            break
        target, landing = next_step
        # Classify the final response even at the loop/depth boundary.
        if hop == gip_compat.MAX_FOLLOWS or target in visited:
            if kind == "search":
                event["stop_reason"] = "limit" if hop == gip_compat.MAX_FOLLOWS else "loop"
            break
        if kind == "search" and reason:
            event["adjustment"] = reason
        visited.add(target)
        previous = _origin(current)
        if previous != _origin(target):
            event["cross_followed"] = True
        t.previous_origin = None if landing else previous
        follow, received = _action_response(t, kind, target, headers, cookies=cookies and not landing)
        event["followup"] = follow
        current, event = target, follow
        if landing:
            follow["landing_only"] = True
            if follow["result"] == "redirect":
                follow["stop_reason"] = "landing"
            break
    return current


def _render_search(url):
    from browser_check import verify_search
    from vps_memory import search_room

    if not search_room(browser=True):
        return 4
    print("独立 Chromium 仅核验系统默认出口，搜索一次 weather。无定位授权，不加入双栈统计。", flush=True)
    result = verify_search(url)
    status = result.get("status")
    labels = {"blocked": "访问受限或验证码", "consent": "同意页", "unexpected_page": "未到达搜索页",
              "http_error": "HTTP 响应异常", "timeout": "超时", "unavailable": "浏览器不可用"}
    page = result.get("page")
    if status != "ok" or not gip_search_page.valid(page):
        print("Chromium 核验未完成", labels.get(status, "未取得可靠页面"))
        return 3 if status in ("blocked", "consent") else 4
    gip_observations.print_page_item(page)
    if page["kind"] in ("captcha", "consent", "denied"):
        return 3
    return 0 if page["kind"] == "results" else 4


def check_search(country, *, compat=False, browser=False):
    """Run a bounded independent check, never read a worker session or write history."""
    from vps_memory import search_room
    from vps_resume import proxy_settings

    if compat and browser:
        print("兼容 HTTP 和 Chromium 请分开核验。")
        return 4
    if not re.fullmatch("[a-zA-Z]{2}", country):
        print("请指定两位国家代码。")
        return 4
    if not HAVE_CFFI or proxy_settings():
        print("无法确保直连指定协议族。请检查代理环境变量和 curl_cffi 安装。")
        return 4
    if not gip_compat.search_check_enabled(STATE_DIR):
        print("兼容模式已关闭或设置不可用，未发起搜索。可用 gip compat 查看。")
        return 4
    code = "GB" if country.upper() == "UK" else country.upper()
    # A country may have both "en" and "en-US" presets. Prefer an existing
    # short tag and keep Accept-Language regional, independent of file order.
    region = min((item for item in load_regions().values() if geo_code(item) == code),
                 key=lambda item: (len(item["hl"]), item["hl"]), default=None)
    if region is None:
        region = {"hl": COUNTRY_LANGUAGE.get(code, "en"), "gl": code, "language_source": "fallback"}
    params = urllib.parse.urlencode({"hl": region["hl"], "gl": code})
    url = build_action("search", region, "weather", params)
    headers = {"Accept-Language": accept_language(region)}
    if os.environ.get("GIP_ROOT_MENU") == "1":
        print("root 专属账号直连，不继承登录终端代理。若其他终端提示忙，可按 Ctrl+C 取消核验并退出菜单。")
    if browser:
        return _render_search(url)
    mode = "兼容 HTTP（通过 ipify 核对出口，按后台规则独立选择预设）" if compat else "标准 HTTP"
    print(f"独立双栈检查，{mode}，每条线路搜索一次 weather，可能跟随至香港站。"
          "不读取后台身份、Cookie 或坐标，不计入后台统计。", flush=True)
    complete = True
    results = 0
    for family in ("4", "6"):
        if not search_room():
            return 4
        client = Transport(ip_version=family, trust_env=False, timeout=4 if compat else 5, body_limit=PAGE_BYTES)
        if compat:
            ip = public_ip(None, family, timeout=3)
            if ip == "unknown":
                print(f"IPv{family} 出口未核实，已跳过该线路。")
                complete = False
                continue
            client.session = gip_compat.Profile(ip)
            print(f"IPv{family} 本次兼容预设 {client.session.name}", flush=True)
        event, received = _action_response(client, "search", url, headers, cookies=False)
        _follow_action(client, "search", url, headers, event, received, cookies=False)
        print(f"IPv{family}", gip_http.describe_action(event), flush=True)
        last = gip_http.last_event(event)
        if last["result"] == "blocked":
            print("遇到访问限制或同意页，本次核验停止。")
            return 3
        ok = last["result"] == "ok" and not last.get("landing_only")
        complete = complete and ok
        if not ok:
            print("  未确认搜索成功。")
        elif gip_http.saw_hk_wrapper(event):
            print("  香港站 /url 已跟随，搜索最终 2xx。")
        else:
            print("  搜索最终 2xx，本次未遇到香港站 /url。")
        if ok:
            gip_observations.print_page(last)
            kind = last.get("page", {}).get("kind")
            if kind == "results":
                results += 1
            elif kind == "enablejs":
                print("  HTTP 客户端不执行 JavaScript，本次未取得结果结构。")
    print(f"两条线路中取得搜索结果结构 {results} 条。后台实绩和地区读数请看 gip diagnose。")
    # Preserve the original HTTP-only command's exit-code contract.
    return 0 if complete and (not compat or results == 2) else 4


def run_session(region, args, log, ip):
    ipv = args.ip_version
    fam = f"IPv{ipv}" if ipv else "系统默认"
    client = "curl_cffi" if HAVE_CFFI else "urllib"
    session = getattr(args, "_compat", None)
    profile = f"上游兼容预设 {session.name}" if session else f"UA {HTTP_USER_AGENT}"
    log("INFO", f"出口标识 {args.exit_id} | 协议族 {fam} | HTTP 客户端 {client} | {profile}")

    if args.dry_run:
        seed = BASE_DIR / "seed_keywords" / f"kw_{region['country']}.txt"
        keywords = seed.read_text(encoding="utf-8").splitlines() if seed.exists() else ["preview"]
        src = "offline"
    else:
        keywords, src = load_keywords(region, log, ipv, args.bind)
    summary = args.request_summary = {"source": src, "keywords": len(keywords), "planned": 0,
                                      "attempted": 0, "succeeded": 0, "kinds": {}, "events": [],
                                      "final_succeeded": 0, "outcomes": {}}
    if not keywords:
        log("WARN", "无可用词库，已跳过常规请求。")
        return None
    log("INFO", f"词库: {len(keywords)} 条（来源 {src}）")
    lang_qs = urllib.parse.urlencode({"hl": region["hl"], "gl": region["gl"]})
    total = args.actions if args.actions else random.randint(5, 8)
    summary["planned"] = total
    headers = {"Accept-Language": accept_language(region)}
    t = Transport(args.bind, ipv, body_limit=PAGE_BYTES)
    t.identity = getattr(args, "_identity", None)
    if session:
        t.session = session
        t._jars = session.jars
        summary["compat"] = True
    news_checked = False
    edition = None

    for i in range(1, total + 1):
        kind = session.kind() if session else pick_kind()
        if kind == "maps" and random.random() < 0.75:
            kw = map_local_term(region)
        else:
            kw = random.choice(keywords)
        action_region = session.map_region(region) if session and kind == "maps" else region
        url = build_action(kind, action_region, kw, lang_qs,
                           share_coordinates=getattr(args, "share_coordinates", False))
        if args.dry_run:
            log("DRY", f"动作[{i}/{total}] {kind:<8} 主机 {urllib.parse.urlsplit(url).hostname}")
            continue
        reused = kind == "news" and edition is not None
        current = edition if reused else url
        if session:
            t.previous_origin = session.origins.get(kind)
        event, received = _action_response(t, kind, current, headers)
        if reused:
            event["edition_reused"] = True
            if event["result"] != "ok":
                edition = None
        # News retains its single edition check. Search terms may go to the
        # approved Google HK search host only when compatibility is enabled.
        if kind == "news" and not news_checked and event["http"] == 302 and event["result"] == "redirect":
            target = gip_http.news_target(url, received)
            if target:
                news_checked = True
                if session:
                    t.previous_origin = _origin(current)
                followup, _ = _action_response(t, kind, target, headers)
                event["followup"] = followup
                if followup["result"] == "ok":
                    edition = target
        elif session and kind != "news":
            current = _follow_action(t, kind, current, headers, event, received)
        elif kind == "search" and event["result"] == "redirect":
            # Recognize a valid HK wrapper for the ordinary-302 schedule even
            # when compatibility is off. Never send the search to another site.
            if event.get("hk_wrapper"):
                _search_step(url, current, received, event)
            if event["result"] == "redirect":
                event["stop_reason"] = "standard"
        gip_http.count_action(summary, event)
        last = gip_http.last_event(event)
        if session and last["result"] == "ok":
            session.origins[kind] = _origin(current)
        detail = f"动作[{i}/{total}] {kind:<8} {gip_http.describe_action(event)}"
        if kind == "search" and gip_search_page.valid(last.get("page")):
            detail += "，搜索终页 " + gip_search_page.KIND_LABELS[last["page"]["kind"]]
        if last["result"] == "blocked":
            args.session_status = "blocked"
            args.failure_reason = f"访问受限，常规请求 {summary['final_succeeded']}/{i} 成功，计划 {total}"
            try:
                log("WARN", detail + "，动作请求返回限制或验证码，停止运行")
                if not args.no_probe:
                    run_probe(region, args, ip, log, blocked=True)
            finally:
                sys.exit(3)
        if last["result"] == "error":
            log("WARN", detail + " " + last["error"])
        else:
            log("EXEC", detail)
        if i < total:
            wait = random.randint(1, 3) if args.fast else random.randint(45, 75)
            log("WAIT", f"请求间隔 {wait}s")
            time.sleep(wait)

    return args.dry_run or summary["final_succeeded"] > 0


def region_from_point(point, regions):
    """将已核实的 IP 定位结果转换为运行和诊断共用的地区配置。"""
    region = build_custom_region(point["lat"], point["lon"], point["gl"], None, regions)
    region.update(code="AUTO-" + region["gl"], location_source="ip", timezone=point.get("timezone"))
    return region


def region_from_exit(args, ip, regions):
    try:
        point = ip_location.lookup(Transport(args.bind, args.ip_version, body_limit=LOCATION_BYTES), ip)
    except ip_location.LocationError as error:
        print(f"{error} 请核对出口，或手动选择城市、经纬度。", file=sys.stderr)
        sys.exit(3)
    return region_from_point(point, regions)


def main():
    ap = argparse.ArgumentParser(description="Google IP 地区核对与运行工具")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("regions")
    exits = sub.add_parser("exits", help="检查双栈和默认出口")
    exits.add_argument("--bind", help="可选网络接口")

    def add_ip_version(p):
        ip = p.add_mutually_exclusive_group()
        ip.add_argument("--ip-version", choices=["4", "6"], help="指定 HTTP 传输协议族")
        ip.add_argument("--ipv4", dest="ip_version", action="store_const", const="4")
        ip.add_argument("--ipv6", dest="ip_version", action="store_const", const="6")

    fp = sub.add_parser("fingerprint", help="使用外部服务测试 TLS 预设，会向第三方披露出口 IP")
    add_ip_version(fp)
    google = sub.add_parser("check-google", allow_abbrev=False, help="独立核验 Google 首页跳转")
    add_ip_version(google)
    search = sub.add_parser("check-search", allow_abbrev=False, help="独立核验双栈搜索跳转")
    search.add_argument("country", help="内容地区的两位代码")
    search_mode = search.add_mutually_exclusive_group()
    search_mode.add_argument("--compat", action="store_true", help="双栈兼容预设，不加载后台会话")
    search_mode.add_argument("--browser", action="store_true", help="Chromium 单次核验系统默认出口")
    for name in ("probe", "run"):
        p = sub.add_parser(name, allow_abbrev=False)
        p.add_argument("--auto-location", action="store_true", help="按出口 IP 估算经纬度（默认）")
        p.add_argument("--expect-ip", type=ipaddress.ip_address, help="核验完整公网 IP，不符即停止")
        p.add_argument("--expect-country", help="固定预期国家，两位代码，如 US。独立于出口定位")
        p.add_argument("--browser", action="store_true", help="使用独立 Chromium 核实搜索页脚")
        p.add_argument("--allow-location", action="store_true", help="仅在核实页脚后临时允许地图读取位置")
        add_ip_version(p)
        p.add_argument("--region", default=None, help="如 US-Los_Angeles，与 --lat/--lon 二选一")
        p.add_argument("--lat", type=float, default=None, help="自定义纬度，如 34.0522（须与 --lon 成对）")
        p.add_argument("--lon", type=float, default=None, help="自定义经度，如 -118.2437（须与 --lat 成对）")
        p.add_argument("--gl", default=None, help="手动坐标须指定两位国家代码，如 US")
        p.add_argument("--hl", default=None, help="手动坐标的内容语言，如 en-US，留空按本国预设选择")
        p.add_argument("--bind", default=None, help="绑定出口 IP 或网卡名（多 IP 机器用）")
        if name == "run":
            p.add_argument("--share-coordinates", action="store_true", help="允许普通地图请求包含目标坐标")
            p.add_argument("--actions", type=int, default=0, help="本轮动作数，默认随机 5-8")
            p.add_argument("--dry-run", action="store_true")
            p.add_argument("--fast", action="store_true", help="仅调试，停留缩到 1-3 秒")
            p.add_argument("--no-probe", action="store_true", help="跑完不做三核自检")
            p.add_argument("--no-maintain", action="store_true",
                           help="关掉保养模式自动降频，每轮都全量跑")
    args = ap.parse_args()

    if args.cmd == "check-google":
        sys.exit(check_google(args.ip_version))
    if args.cmd == "check-search":
        if args.browser:
            # Chromium reserves virtual address space beyond the HTTP-only limit.
            sys.exit(check_search(args.country, browser=True))
        # Limit the short-lived CLI worker only, never the manager or a caller
        # that imports the checking function into another running process.
        from vps_memory import limit_worker
        try:
            limit_worker()
        except (OSError, ValueError):
            print("无法设置独立检查的内存上限，未搜索。")
            sys.exit(4)
        sys.exit(check_search(args.country, compat=True) if args.compat else check_search(args.country))
    if args.cmd == "exits":
        show_exits(args.bind)
        return
    regions = load_regions()
    if args.cmd == "regions":
        for r in regions.values():
            print(f"{r['code']:<28} {r['name']:<34} {r['lat']},{r['lon']}  hl={r['hl']} gl={r['gl']}")
        return
    if args.cmd == "fingerprint":
        print("外部预设测试会向 ipify 和 BrowserLeaks 披露出口 IP，仅反映测试请求，不代表常规 HTTP 或 Chromium 会话。", flush=True)
        ip = public_ip(None, args.ip_version)
        fam = f"（强制 IPv{args.ip_version}）" if args.ip_version else ""
        print(f"出口 IP: {ip}{fam}")
        if HAVE_CFFI:
            for target in ("chrome142", "firefox133", "safari184_ios"):
                try:
                    kw = dict(impersonate=target, timeout=12)
                    opts = _ipresolve(args.ip_version)
                    if opts:
                        kw["curl_options"] = opts
                    r = cffi_requests.get("https://tls.browserleaks.com/json", **kw)
                    d = json.loads(r.text)
                    print(f"{target:<16} UA={d.get('user_agent')[:70]}...")
                    print(f"{'':<16} JA4={d.get('ja4')}  JA3={d.get('ja3_hash')}")
                except Exception as e:
                    print(f"{target} 测试失败 {type(e).__name__}")
        else:
            print("未装 curl_cffi，无法做指纹自查")
        return

    if args.expect_country is not None:
        if not re.fullmatch(r"[A-Za-z]{2}", args.expect_country):
            ap.error("--expect-country 需要两位国家代码")
        args.expect_country = "GB" if args.expect_country.upper() == "UK" else args.expect_country.upper()
    if getattr(args, "actions", 0) < 0:
        ap.error("--actions 不能为负数")
    if args.allow_location and not args.browser:
        ap.error("--allow-location 必须同时使用 --browser")
    if args.browser and (args.bind or getattr(args, "no_probe", False)):
        ap.error("浏览器使用系统路由，不能搭配 --bind 或 --no-probe")
    if args.gl is not None and not (len(args.gl) == 2 and args.gl.isascii() and args.gl.isalpha()):
        ap.error("--gl 需要两位国家代码")
    if args.region and args.lat is not None:
        ap.error("地区和坐标只能选择一组")
    if args.auto_location and (args.region is not None or args.lat is not None):
        ap.error("--auto-location 不能与地区、手动坐标同时使用")
    if args.lat is None and (args.gl is not None or args.hl is not None):
        ap.error("--gl 和 --hl 仅用于手动坐标")
    if (args.lat is None) != (args.lon is None):
        print("--lat 和 --lon 必须成对给")
        sys.exit(2)
    if getattr(args, "dry_run", False):
        return execute(args, ap, regions)
    history.health(STATE_DIR, "开始")
    try:
        return execute(args, ap, regions)
    except InitialExitUnreachable:
        history.health(STATE_DIR, "线路未通", reason="初次出口连接失败")
        sys.exit(75)
    except (SystemExit, Exception) as error:
        if isinstance(error, SystemExit) and error.code == 143:
            history.health(STATE_DIR, "已停止", reason="本轮中断")
            raise
        reason = getattr(args, "failure_reason", None)
        if reason is None:
            reason = ("出口、定位或访问受限" if isinstance(error, SystemExit) and error.code == 3
                      else "参数或运行异常，请查日志")
        history.health(STATE_DIR, "失败", reason=reason)
        raise


def execute(args, ap, regions):
    dual = (args.cmd == "run" and not args.dry_run and os.environ.get("REANCHOR_MANAGED") == "1"
            and "GIP_DUAL_FAMILY" in os.environ)
    # confirm_exit pins the observed family for this round. Save the original
    # selection separately, without retaining a bound interface or address.
    args.route = "dual" if dual else "fixed" if args.ip_version or args.bind or args.expect_ip else "default"
    if dual:
        if (not HAVE_CFFI or args.ip_version not in ("4", "6")
                or args.ip_version != os.environ["GIP_DUAL_FAMILY"]
                or args.browser or args.bind is not None or args.expect_ip is not None):
            args.failure_reason = "双栈任务需要明确指定同一协议族的独立 HTTP 出口"
            sys.exit(3)
        from vps_memory import limit_worker
        limit_worker()
    ip = None
    if args.lat is not None:
        try:
            region = build_custom_region(args.lat, args.lon, args.gl, args.hl, regions)
            region["location_source"] = "manual"
        except ValueError as e:
            print(str(e))
            sys.exit(2)
    elif args.region is not None:
        region = regions.get(args.region)
        if not region:
            print(f"未知区域 {args.region}，先跑: python3 reanchor.py regions")
            sys.exit(2)
    else:
        if getattr(args, "dry_run", False):
            ap.error("离线预览请指定 --region US-Los_Angeles 或手动经纬度")
        ip = confirm_exit(args, initial_dual=dual)
        region = region_from_exit(args, ip, regions)
    region["expected_country"] = args.expect_country or (None if region.get("location_source") == "ip"
                                                         else geo_code(region))
    log = make_logger(region["code"])
    source = {"manual": "手动", "ip": "出口 IP 估算"}.get(region.get("location_source"), "预设城市")
    log("INFO", f"定位来源 {source}，定位国家 {geo_code(region)}，固定期望 {expected_country(region) or '未设置'}")
    if args.cmd == "run" and args.dry_run:
        args.exit_id = "offline"
        run_session(region, args, log, "unknown")
        return
    if ip is None:
        ip = confirm_exit(args, initial_dual=dual)
    mode = None
    if args.cmd == "run":
        mode = decide_maintain(region, args, log)
        if mode == "skip":
            history.health(STATE_DIR, "降频跳过", reason="尚未到下一次检查时间")
            return
        if mode == "light":
            args.actions = MAINTAIN_LIGHT_ACTIONS
        token = gip_compat.worker_generation(STATE_DIR, log) if HAVE_CFFI else gip_compat.generation(STATE_DIR)
        if token and HAVE_CFFI:
            args._compat = gip_compat.Session(STATE_DIR, token, ip, region, args)
        elif token:
            log("WARN", "缺少 curl_cffi，本轮仅使用标准 HTTP，不加载兼容 Cookie。")
        if os.environ.get("REANCHOR_MANAGED") == "1":
            from identity_state import publish
            options = {"profile": args._compat.name} if getattr(args, "_compat", None) else {}
            try:
                args._identity = publish(STATE_DIR, region, args.exit_id, args.ip_version, **options)
            except (OSError, ValueError):
                log("WARN", "无法写入本轮身份摘要，请核对摘要时间和运行目录权限。")
    # Direct cron calls still use the old offset. Managed runs are scheduled only by vps.py.
    if (args.cmd == "run" and os.environ.get("REANCHOR_MANAGED") != "1"
            and not sys.stdout.isatty() and not args.fast and not args.dry_run):
        jitter = random.randint(0, 180)
        log("INFO", f"后台唤醒，随机错峰休眠 {jitter}s")
        time.sleep(jitter)
    if args.cmd == "run":
        done = run_session(region, args, log, ip)
        args.session_status = "done" if done else "no_keywords" if done is None else "failed"
        stats = getattr(args, "request_summary", None)
        confirmed = stats.get("final_succeeded", stats["succeeded"]) if stats else 0
        if done and stats and confirmed < stats["planned"]:
            args.session_status = "partial"
            log("WARN", f"常规请求最终确认 {confirmed}/{stats['planned']} 成功，继续核对地区。")
        if (dual and done is False and not args.no_probe and stats
                and stats.get("ordinary_302", 0) == stats["attempted"] == stats["planned"] > 0):
            args.session_status = "redirect_only"
            log("WARN", f"常规请求 0/{stats['attempted']}，全部为普通 302，继续独立核对地区。")
        elif done is False or (not done and args.no_probe):
            args.failure_reason = "常规请求全部失败" if done is False else "无可用词库且未启用探针"
            if done is False and stats:
                redirects = sum(item["redirected"] for item in stats["kinds"].values())
                args.failure_reason += f" 0/{stats['attempted']}，重定向 {redirects} 次，未探测地区"
                if dual:
                    # No region sample was taken. Never inject this into the maintenance streak.
                    try:
                        failure = {
                            "ts": datetime.now(timezone.utc).isoformat(), "route": "dual",
                            "exit_id": args.exit_id, "ip_version": args.ip_version,
                            "region": region["code"], "expected_country": expected_country(region),
                            "location_source": region.get("location_source", "city"),
                            "requests": stats, "session": "failed", "verdict": "NO_PROBE"}
                        gip_observations.tag_revision(failure, BASE_DIR)
                        history.append_failure(STATE_DIR, failure)
                    except OSError:
                        log("WARN", "未能保存失败轮次的请求统计。")
            log("ERROR", args.failure_reason + "，已停止。")
            sys.exit(3)
        if args.no_probe:
            partial = args.session_status == "partial"
            detail = f"常规请求最终确认 {confirmed}/{stats['planned']}，" if stats else ""
            history.health(STATE_DIR, "部分完成" if partial else "完成", reason=detail + "已关闭探针")
            return
        if confirm_exit(args) != ip:
            args.failure_reason = "探测前出口发生变化"
            log("WARN", "本轮出口发生变化，不将结果写入原出口历史")
            sys.exit(3)
    rec = run_probe(region, args, ip, log)
    # A protected exit raises before this point. A probe never uses the jar,
    # and only a round with the same verified exit may commit preferences.
    if getattr(args, "_compat", None) and not args._compat.save():
        log("WARN", "兼容偏好未能安全保存，下一轮将重新检查。")
    count = sum(bool(rec[key]) for key in ("jump", "yt_premium", "yt_music"))
    session = rec["session"]
    if session in ("done", "partial", "redirect_only") and rec["verdict"] in ("OK", "ALIGNED"):
        record_maintenance(region, args, mode, complete=session == "done")
    reason = "无词库，仅完成探测" if session == "no_keywords" else ""
    if session == "redirect_only":
        reason = f"常规请求 0/{rec['requests']['attempted']}，全部为普通 302，已独立探测地区"
    if session == "partial":
        stats = rec["requests"]
        reason = f"常规请求最终确认 {stats.get('final_succeeded', stats['succeeded'])}/{stats['planned']} 成功"
        redirects = sum(item.get("redirected", 0) for item in stats["kinds"].values())
        if redirects:
            reason += f" 重定向 {redirects} 次"
    if count < 3:
        reason = (reason + " " if reason else "") + f"取得 {count}/3 路国家读数"
    history.health(STATE_DIR, "部分完成" if reason else "完成", reason=reason,
                   verdict=rec["verdict"], evidence=count > 0, redirect_only=session == "redirect_only")


if __name__ == "__main__":
    # Allow temporary Playwright contexts to close on supervisor stop.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    try:
        main()
    except Exception:
        if os.environ.get("REANCHOR_MANAGED") != "1":
            raise
        sys.exit("增强版执行异常，已停止。请核对依赖、出口及运行目录权限。")
