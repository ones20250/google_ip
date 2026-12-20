#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ip-reanchor — Google「送中」拉回工具（从 IP-Sentinel 的 mod_google 拆出并重写）

机制（和 IP-Sentinel 的 Google 模块一致）：
  一个 IP 被 Google 判到中国，多半是被长期流量喂出来的行为画像。
  本工具反着喂：以目标城市的语言、坐标、当天热搜词，用这个 IP 持续发出
  「本地居民在用 Google」的请求（搜索 / 新闻 / 地图 / 平台探针），
  并用持久 Cookie 保持身份连续，让画像慢慢往目标地区漂。

与原版的差别（针对原版三个硬伤做的修正）：
  1. 传输层用 curl_cffi 的 impersonate：TLS(JA3/JA4) 与 HTTP/2 指纹跟真浏览器
     对齐，且 UA 与指纹目标严格同版本，不再出现 curl 指纹配 Chrome UA 的穿帮。
  2. 人设按真实居民构成配比（桌面 Chrome 为主），不再是 1/3 Linux Firefox。
  3. 只保留 Google 纠偏这一条线：没有 Telegram 中枢、没有 OTA 远程执行、
     没有「信用净化」那种证据链最弱的模块。单机、cron 跑、日志可查。

用法：
  python3 reanchor.py regions                     # 列出可选区域
  python3 reanchor.py exits                       # 并行检查双栈及默认出口
  python3 reanchor.py probe                       # 默认按出口 IP 定位
  python3 reanchor.py probe   --region US-Los_Angeles   # 按洛杉矶预设核对
  python3 reanchor.py run     --region US-Los_Angeles --dry-run   # 只打印计划
  python3 reanchor.py fingerprint                 # 自查出口 IP + TLS 指纹

  也可以不用城市、直接给经纬度（语言/国家没给时自动借最近城市的）：
  python3 reanchor.py run --lat 34.0522 --lon -118.2437 --gl US --hl en-US

  --ipv4 / --ipv6 仅约束 curl_cffi。可选 Chromium 使用系统路由，先复核出口。
"""

import argparse
import hashlib
import ipaddress
import json
import os
import random
import signal
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
# Python -I omits the script directory. Only trust modules next to this script.
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
import evidence_check
import ip_location
STATE_DIR = Path(os.environ.get("REANCHOR_HOME", Path.home() / ".ip-reanchor"))
TIMEOUT = 15

# --------------------------------------------------------------------------
# 传输层：优先 curl_cffi（浏览器指纹），缺失时降级 urllib 并明确警告
# --------------------------------------------------------------------------
try:
    from curl_cffi import requests as cffi_requests
    from curl_cffi.const import CurlOpt, CurlIpResolve
    HAVE_CFFI = True
except ImportError:
    HAVE_CFFI = False


def _ipresolve(ip_version):
    """--ip-version 4/6 → libcurl 的 IPRESOLVE（等同 curl -4 / -6）。"""
    if ip_version == "4":
        return {CurlOpt.IPRESOLVE: CurlIpResolve.V4}
    if ip_version == "6":
        return {CurlOpt.IPRESOLVE: CurlIpResolve.V6}
    return None


class Transport:
    """按 impersonate 目标发请求；cookies 用普通 dict 由上层持久化。"""

    def __init__(self, impersonate: str, interface: str | None = None,
                 ip_version: str | None = None):
        self.impersonate = impersonate
        self.interface = interface
        self.ip_version = ip_version

    def get(self, url, headers=None, cookies=None, allow_redirects=True):
        headers = headers or {}
        if HAVE_CFFI:
            kw = dict(headers=headers, cookies=cookies or {},
                      allow_redirects=allow_redirects, timeout=TIMEOUT,
                      impersonate=self.impersonate)
            if self.interface:
                kw["interface"] = self.interface
            opts = _ipresolve(self.ip_version)
            if opts:
                kw["curl_options"] = opts
            r = cffi_requests.get(url, **kw)
            self.final_url = r.url
            new_cookies = {}
            try:
                new_cookies = r.cookies.get_dict()
            except Exception:
                pass
            return r.status_code, dict(r.headers), r.text, new_cookies
        # 降级路径：指纹对不齐，只保证功能
        req = urllib.request.Request(url, headers=headers)
        if cookies:
            req.add_header("Cookie", "; ".join(f"{k}={v}" for k, v in cookies.items()))
        opener = urllib.request.build_opener(NoRedirect() if not allow_redirects else urllib.request.HTTPRedirectHandler())
        try:
            with opener.open(req, timeout=TIMEOUT) as resp:
                self.final_url = resp.geturl()
                return resp.status, dict(resp.headers), resp.read().decode("utf-8", "replace"), {}
        except urllib.error.HTTPError as e:
            self.final_url = e.geturl()
            body = e.read().decode("utf-8", "replace") if e.fp else ""
            return e.code, dict(e.headers or {}), body, {}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# --------------------------------------------------------------------------
# 人设：UA 与 impersonate 目标同版本绑定；配比贴近真实居民（桌面 Chrome 为主）
# platform 决定行为矩阵与平台探针
# --------------------------------------------------------------------------
PERSONAS = [
    # (权重, 名称, impersonate, UA, platform)
    (34, "win-chrome", "chrome142",
     "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36",
     "windows"),
    (22, "mac-chrome", "chrome142",
     "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36",
     "macos"),
    (18, "android-chrome", "chrome131_android",
     "Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.6778.104 Mobile Safari/537.36",
     "android"),
    (10, "iphone-safari", "safari184_ios",
     "Mozilla/5.0 (iPhone; CPU iPhone OS 18_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.4 Mobile/15E148 Safari/604.1",
     "ios"),
    (10, "win-firefox", "firefox133",
     "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0",
     "windows"),
    (6, "mac-safari", "safari184",
     "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.4 Safari/605.1.15",
     "macos"),
]


def persona_pool_for_ip(ip: str):
    """哈希锚定：同一个 IP 固定映射到 3 台「家庭设备」，与原版同思路。
    按 md5(ip+人设名) 排序取前 3，保证不撞车、且换 IP 就换一套设备。"""
    ranked = sorted(PERSONAS,
                    key=lambda p: hashlib.md5(f"{ip}|{p[1]}".encode()).hexdigest())
    return ranked[:3]


def pick_persona(pool):
    weights = [p[0] for p in pool]
    return random.choices(pool, weights=weights, k=1)[0]


# --------------------------------------------------------------------------
# 区域与词库
# --------------------------------------------------------------------------
def load_regions():
    data = json.loads((BASE_DIR / "regions.json").read_text(encoding="utf-8"))
    return {r["code"]: r for r in data["regions"]}


def build_custom_region(lat, lon, gl, hl, regions):
    """经纬度自定义区域：--gl/--hl 没给时，借地理上最近的内置城市的国家与语言。"""
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError(f"经纬度超出范围: lat={lat}, lon={lon}")
    same_country = [r for r in regions.values() if gl and geo_code(r) == gl.upper()]
    nearest = min(same_country or regions.values(),
                  key=lambda r: (r["lat"] - lat) ** 2 + (r["lon"] - lon) ** 2)
    borrowed = gl is None or hl is None
    gl = (gl or nearest["gl"]).upper()
    hl = hl or nearest["hl"]
    # 种子词库按 IP-Sentinel 的国家码存（英国是 UK），热搜 geo 用 GB，统一在这里对齐
    country = "UK" if gl == "GB" else gl
    name = f"自定义坐标 {lat},{lon}" + (f"（国家/语言借 {nearest['code']}）" if borrowed else "")
    return {"code": f"CUSTOM-{lat:.4f},{lon:.4f}", "country": country, "city": "Custom",
            "name": name, "lat": lat, "lon": lon, "hl": hl, "gl": gl}


def accept_language(region):
    hl = region["hl"]
    base = hl.split("-")[0]
    if "-" in hl:
        return f"{hl},{base};q=0.9,en-US;q=0.6,en;q=0.5"
    return f"{hl}-{region['gl']},{hl};q=0.9,en-US;q=0.6,en;q=0.5"


def geo_code(region):
    return "GB" if region["gl"] == "UK" else region["gl"]


def fetch_trending(region, ip_version=None, interface=None):
    """当天热搜：Google Trends RSS（与原版兵工厂同一数据源）。
    也走 impersonate 传输并跟随 --ip-version，免得词库请求从另一条协议栈漏出去。"""
    url = f"https://trends.google.com/trending/rss?geo={geo_code(region)}"
    try:
        t = Transport("chrome142", interface, ip_version)
        status, headers, text, _ = t.get(url, headers={"User-Agent": PERSONAS[0][3]})
        if is_blocked(status, t.final_url, text, headers):
            print("热搜请求受限，已停止。", file=sys.stderr)
            sys.exit(3)
        if status != 200:
            return []
        root = ET.fromstring(text.encode())
        words = [it.find("title").text.strip() for it in root.findall("./channel/item")
                 if it.find("title") is not None and it.find("title").text]
        return words
    except Exception:
        return []


def load_keywords(region, log, ip_version=None, interface=None):
    """优先读取 24h 缓存，再尝试热搜，网络故障时回退到种子词库。"""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    cache = STATE_DIR / f"kw_{region['country']}.json"
    if cache.exists() and time.time() - cache.stat().st_mtime < 24 * 3600:
        words = json.loads(cache.read_text(encoding="utf-8"))
        if words:
            return words, "cache"
    words = fetch_trending(region, ip_version, interface)
    if words:
        seed = []
        seed_file = BASE_DIR / "seed_keywords" / f"kw_{region['country']}.txt"
        if seed_file.exists():
            seed = [l.strip() for l in seed_file.read_text(encoding="utf-8").splitlines() if l.strip()]
        merged = words + [w for w in seed if w not in words]
        cache.write_text(json.dumps(merged[:100], ensure_ascii=False), encoding="utf-8")
        return merged[:100], "trends-live"
    seed_file = BASE_DIR / "seed_keywords" / f"kw_{region['country']}.txt"
    if seed_file.exists():
        return [l.strip() for l in seed_file.read_text(encoding="utf-8").splitlines() if l.strip()], "seed"
    log("ERROR", "词库为空（热搜拉取失败且无种子词库）")
    return [], "none"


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
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    return log


def public_ip(interface=None, ip_version=None):
    """Validate the reply and address family before using an egress identity."""
    url = {"4": "https://api.ipify.org/", "6": "https://api6.ipify.org/"}.get(
        ip_version, "https://api64.ipify.org/")
    if not HAVE_CFFI and (interface or ip_version):
        return "unknown"
    try:
        status, _, body, _ = Transport("chrome", interface, ip_version).get(
            url, allow_redirects=False)
        if status != 200 or len(body) > 64 or "%" in body:
            return "unknown"
        ip = ipaddress.ip_address(body.strip())
        if ip.is_unspecified or ip.is_multicast or (ip_version and str(ip.version) != ip_version):
            return "unknown"
        return str(ip)
    except Exception:
        return "unknown"


def show_exits(interface):
    if not HAVE_CFFI:
        sys.exit("双栈检测需要 curl_cffi，请先安装依赖")
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda family: public_ip(interface, family), ("4", "6", None)))
    for name, result in zip(("IPv4", "IPv6", "默认"), results):
        print(f"{name}  {result if result != 'unknown' else '未测通'}")
    if all(result == "unknown" for result in results):
        sys.exit("未能核实出口，请检查网络和绑定参数")


def confirm_exit(args):
    if not HAVE_CFFI and (args.bind or args.ip_version or args.expect_ip or args.browser):
        sys.exit("需要 curl_cffi 才能确保指定的出口生效")
    expected = ipaddress.ip_address(args.expect_ip) if args.expect_ip else None
    if expected and args.ip_version and str(expected.version) != args.ip_version:
        sys.exit("--expect-ip 与指定协议族不一致")
    family = args.ip_version or (str(expected.version) if expected else None)
    ip = public_ip(args.bind, family)
    if ip == "unknown" or (expected and ipaddress.ip_address(ip) != expected):
        print("出口未测通或与登记地址不同，已中止。请运行 exits 复核。", file=sys.stderr)
        sys.exit(3)
    args.exit_id = hashlib.sha256(ip.encode()).hexdigest()[:16]
    if HAVE_CFFI:
        args.ip_version = str(ipaddress.ip_address(ip).version)
    return ip


def jitter_coord(base, range_units):
    """range_units 以 1/10000 度为单位（270 ≈ ±3km，1 ≈ ±11m），与原版一致。"""
    offset = random.randint(-range_units, range_units) / 10000.0
    return round(base + offset, 6)


def home_for_ip(ip, region):
    """按 IP 哈希在锚点 ±0.012 度（约 ±1.3km）内定死一个住址，跨轮不变。
    原版每轮在 ±3km 里重掷住址，等于这家人每 20 分钟搬一次家；真住户的家是固定的，
    固定的家 + 逐动作 ±11m 漂移才像真人。IP 拿不到时退回随机。"""
    if ip == "unknown":
        return jitter_coord(region["lat"], 120), jitter_coord(region["lon"], 120)
    h = hashlib.md5(f"home|{ip}|{region['code']}".encode()).hexdigest()
    off_lat = (int(h[:4], 16) % 241 - 120) / 10000.0
    off_lon = (int(h[4:8], 16) % 241 - 120) / 10000.0
    return round(region["lat"] + off_lat, 6), round(region["lon"] + off_lon, 6)


# --------------------------------------------------------------------------
# Regional evidence is collected without user cookies or a forced locale.
PROBES = (
    ("google", "https://www.google.com/", evidence_check.google_signal),
    ("yt_premium", "https://www.youtube.com/premium", evidence_check.youtube_signal),
    ("yt_music", "https://music.youtube.com/", evidence_check.youtube_signal),
)


def is_blocked(status, url, text, headers=None):
    if status in (401, 403, 429) or urllib.parse.urlsplit(url).path.startswith("/sorry"):
        return True
    if 300 <= status < 400 and headers:
        for key, value in headers.items():
            if key.lower() == "location":
                target = urllib.parse.urljoin(url, value)
                if urllib.parse.urlsplit(target).path.startswith("/sorry"):
                    return True
    return ("unusual traffic from your computer network" in text.lower()
            or "检测到您的计算机网络发出了不寻常的流量" in text
            or evidence_check.has_captcha(text))


def read_signal(transport, url, parser):
    try:
        status, headers, text, _ = transport.get(url)
        final_url = getattr(transport, "final_url", url)
        if is_blocked(status, final_url, text, headers):
            source = "blocked"
        elif urllib.parse.urlsplit(final_url).hostname != urllib.parse.urlsplit(url).hostname:
            source = "redirect"
        elif status != 200:
            source = "http_error"
        else:
            return {**parser(text), "http": status}
        return {"country": "", "source": source, "http": status}
    except Exception as exc:
        return {"country": "", "source": "error", "error": type(exc).__name__}


def browser_evidence(args, ip, region):
    from browser_check import verify

    # User-initiated checks always run. Scheduled checks share a daily limit per exit.
    marker = STATE_DIR / f"browser_{args.exit_id}_{geo_code(region)}.time"
    if args.cmd == "run":
        if marker.exists() and time.time() - marker.stat().st_mtime < 86400:
            return {"status": "not_due"}
    position = (region["lat"], region["lon"]) if args.allow_location else None
    result = verify(ip, allow_location=args.allow_location, position=position)
    if args.cmd == "run" and result["status"] in ("ok", "no_footer"):
        marker.touch()
    footer = result.get("footer") or {}
    # No need to retain a neighbourhood name, even when the source is an IP.
    footer.pop("place", None)
    return result


def _log_browser(log, result):
    footer = result.get("footer") or {}
    log("BROWSER", f"浏览器={result['status']} 页脚来源={footer.get('source', 'unknown')} "
        f"地区={footer.get('country') or '未知'} 定位操作={result.get('location', 'off')} "
        f"权限={result.get('permission', 'off')} 读数={result.get('reading', 'not_requested')} "
        f"{result.get('error', '')}".strip())


def run_probe(region, args, ip, log, *, blocked=False):
    t = Transport("chrome142", args.bind, args.ip_version)
    target = geo_code(region)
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
        if result == "OK" and browser_failed:
            result = "PARTIAL"
    rec = {"ts": datetime.now(timezone.utc).isoformat(), "region": region["code"],
           "target": target, "ip_version": args.ip_version or "any", "exit_id": args.exit_id,
           "jump": google, "yt_premium": prem, "yt_music": music, "verdict": result,
           "location_source": region.get("location_source", "city"),
           "signals": signals, "browser": browser}
    stop = blocked or browser_failed
    try:
        with open(STATE_DIR / "probe_history.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if browser and browser["status"] != "not_due":
            _log_browser(log, browser)
        detail = " ".join(f"{name}={item['country'] or '-'}({item['source']})"
                          for name, item in signals.items())
        log("PROBE", f"{result} 目标={target} 出口={args.exit_id} {detail}")
        if stop:
            log("WARN", "检测受限、浏览器出错或出口无法核实，已停止。请人工检查。")
    finally:
        # The supervisor must receive the protective exit code even if logging failed.
        if stop:
            sys.exit(3)
    return rec


# --------------------------------------------------------------------------
# 保养模式（自动降频）：探针连续 OK 满 3 天后，治疗频自动降为保养频
#   - 每 6 小时一轮轻动作（2 个动作 + 探针），每天一轮全量动作压舱
#   - 其他轮次核对出口后跳过
#   - 探针一旦不再 OK，连续 OK 中断，自动回到每轮全量，直到重新连续 OK 满 3 天
# 唤醒间隔由外层调度器决定。降频决策在脚本内。手动跑（终端）和
# 显式 --actions 的运行不降频；--no-maintain 可整体关掉。
# --------------------------------------------------------------------------
MAINTAIN_OK_DAYS = 3          # 连续 OK 满几天进入保养
MAINTAIN_MIN_OK_RECORDS = 6   # 且至少几条 OK 记录，防止两三条记录误判
MAINTAIN_LIGHT_HOURS = 6      # 保养期轻动作间隔
MAINTAIN_FULL_HOURS = 24      # 保养期全量压舱间隔
MAINTAIN_LIGHT_ACTIONS = 2


def _maintain_key(region, args):
    return f"{region['code']}|{geo_code(region)}|{args.ip_version or 'any'}|{args.exit_id}"


def _ok_streak(region, args):
    """Require recent, continuous evidence from the same exit, country and IP family."""
    path = STATE_DIR / "probe_history.jsonl"
    if not path.exists():
        return 0, None
    last = start = None
    count = 0
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    rec = json.loads(line)
                    stamp = datetime.fromisoformat(rec["ts"])
                    if stamp.tzinfo is None:
                        raise ValueError("missing time zone")
                except (ValueError, TypeError, KeyError):
                    last = start = None
                    count = 0
                    continue
                if (rec.get("region"), rec.get("target"), rec.get("ip_version"), rec.get("exit_id")) != (
                        region["code"], geo_code(region), args.ip_version or "any", args.exit_id):
                    continue
                if last is not None and not 0 <= (stamp - last).total_seconds() <= 12 * 3600:
                    start, count = None, 0
                last = stamp
                if rec.get("verdict") == "OK":
                    start = start or stamp
                    count += 1
                else:
                    start, count = None, 0
        if last and 0 <= (datetime.now(timezone.utc) - last).total_seconds() <= 12 * 3600:
            return count, start
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return 0, None


def decide_maintain(region, args, log):
    """返回 None=照常全量 / 'full'=保养期全量压舱 / 'light'=轻动作 / 'skip'=本轮跳过。"""
    if (getattr(args, "no_maintain", False) or args.dry_run or args.actions
            or sys.stdout.isatty()):
        return None
    count, start = _ok_streak(region, args)
    if count < MAINTAIN_MIN_OK_RECORDS or start is None:
        return None
    ok_days = (datetime.now(timezone.utc) - start).total_seconds() / 86400
    if ok_days < MAINTAIN_OK_DAYS:
        return None
    state_file = STATE_DIR / "maintain_state.json"
    state = {}
    if state_file.exists():
        try:
            state = json.loads(state_file.read_text(encoding="utf-8"))
        except Exception:
            state = {}
    key = _maintain_key(region, args)
    mine = state.get(key, {})
    now = datetime.now(timezone.utc)

    def _hours_ago(field):
        raw = mine.get(field)
        if not raw:
            return None
        try:
            return (now - datetime.fromisoformat(raw)).total_seconds() / 3600
        except Exception:
            return None

    since_full = _hours_ago("last_full")
    since_light = _hours_ago("last_light")
    if since_full is None or since_full >= MAINTAIN_FULL_HOURS:
        mode = "full"
        mine["last_full"] = now.isoformat()
    elif since_light is None or since_light >= MAINTAIN_LIGHT_HOURS:
        mode = "light"
        mine["last_light"] = now.isoformat()
    else:
        mode = "skip"
    if mode != "skip":
        state[key] = mine
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    log("INFO", f"保养模式：探针已连续 OK {ok_days:.1f} 天（{count} 条），本轮={mode}"
                + ("（每天一次全量压舱）" if mode == "full" else
                   "（轻动作）" if mode == "light" else "（距上次保养动作不足 6 小时）"))
    return mode


# --------------------------------------------------------------------------
# 养护会话（原版 mod_google 的动作轮盘，换成 curl_cffi 传输）
# --------------------------------------------------------------------------
PLATFORM_PROBES = {
    "android": "https://connectivitycheck.gstatic.com/generate_204",
    "ios": "https://captive.apple.com/hotspot-detect.html",
    "macos": "https://captive.apple.com/hotspot-detect.html",
    "windows": "https://www.msftconnecttest.com/connecttest.txt",
    "linux": "https://connectivitycheck.gstatic.com/generate_204",
}
ECO_URLS = ["https://about.google/", "https://safety.google/",
            "https://support.google.com/?hl={hl}"]


# Maps 动作的本地词：真人在地图里搜的是附近的店和设施，不是热搜赛事词。
# 按界面语言给一小组，抽不到对应语言时用英文（游客/双语环境也成立）。
MAP_LOCAL_TERMS = {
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


def pick_kind(persona_platform):
    dice = random.randint(0, 99)
    if persona_platform in ("android", "ios", "macos"):
        cuts = [(25, "search"), (55, "news"), (85, "maps"), (100, "netprobe")]
    else:
        cuts = [(25, "search"), (60, "news"), (80, "eco"), (100, "maps")]
    return next(k for cut, k in cuts if dice < cut)


def build_action(kind, persona_platform, region, kw, lat, lon, lang_qs):
    q = urllib.parse.quote_plus(kw)
    if kind == "search":
        return f"https://www.google.com/search?q={q}&{lang_qs}"
    if kind == "news":
        return f"https://news.google.com/home?{lang_qs}"
    if kind == "maps":
        return f"https://www.google.com/maps/search/{q}/@{lat},{lon},17z?{lang_qs}"
    if kind == "eco":
        return random.choice(ECO_URLS).format(hl=region["hl"])
    return PLATFORM_PROBES[persona_platform]


def run_session(region, args, log, ip):
    ipv = args.ip_version
    pool = persona_pool_for_ip(ip)
    _, pname, impersonate, ua, platform = pick_persona(pool)
    fam = f"IPv{ipv}" if ipv else "跟随系统（未指定 v4/v6）"
    log("INFO", f"出口标识: {args.exit_id} | 协议族: {fam} | 人设: {pname} | 指纹: {impersonate}")
    if not HAVE_CFFI:
        log("WARN", "未装 curl_cffi，当前是降级传输，指纹与 UA 对不齐，--ip-version 也不会生效。先 uv sync")

    if args.dry_run:
        seed = BASE_DIR / "seed_keywords" / f"kw_{region['country']}.txt"
        keywords = seed.read_text(encoding="utf-8").splitlines() if seed.exists() else ["preview"]
        src = "offline"
    else:
        keywords, src = load_keywords(region, log, ipv, args.bind)
    if not keywords:
        return False
    log("INFO", f"词库: {len(keywords)} 条（来源 {src}）")

    fixed = region.get("location_source") in ("ip", "manual")
    if fixed:
        home_lat, home_lon = region["lat"], region["lon"]
    else:
        home_lat, home_lon = home_for_ip(ip, region)
    log("INFO", f"地图基准坐标 {home_lat}, {home_lon}")

    lang_qs = f"hl={urllib.parse.quote(region['hl'])}&gl={region['gl']}"
    # Never reuse the former unscoped cookie dictionary across unrelated sites.
    cookie_file = STATE_DIR / f"cookies_by_host_{args.exit_id}.json"
    by_host = {}
    if not args.dry_run and cookie_file.exists():
        try:
            by_host = json.loads(cookie_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass

    total = args.actions if args.actions else random.randint(5, 8)
    headers_base = {"User-Agent": ua, "Accept-Language": accept_language(region)}
    referers = {}
    t = Transport(impersonate, args.bind, ipv)

    for i in range(1, total + 1):
        kind = pick_kind(platform)
        # Maps 动作 75% 用本地设施词（真人在地图里的搜法），热搜词留给 Search/News
        if kind == "maps" and random.random() < 0.75:
            kw = map_local_term(region)
        else:
            kw = random.choice(keywords)
        lat = home_lat if fixed else jitter_coord(home_lat, 1)
        lon = home_lon if fixed else jitter_coord(home_lon, 1)
        url = build_action(kind, platform, region, kw, lat, lon, lang_qs)
        headers = dict(headers_base)
        if kind in referers and random.random() < 0.7:
            headers["Referer"] = referers[kind]
        if args.dry_run:
            log("DRY", f"动作[{i}/{total}] {kind:<8} {url[:110]}")
            continue
        try:
            host = urllib.parse.urlsplit(url).hostname
            cookies = by_host.setdefault(host, {})
            code, response_headers, text, new_cookies = t.get(
                url, headers=headers, cookies=cookies, allow_redirects=False)
            if is_blocked(code, t.final_url, text, response_headers):
                try:
                    log("WARN", f"动作请求返回限制或验证码 (HTTP {code})，停止运行")
                    if not args.no_probe:
                        run_probe(region, args, ip, log, blocked=True)
                finally:
                    sys.exit(3)
            cookies.update({k: v for k, v in new_cookies.items() if v})
            if 200 <= code < 400:
                referers[kind] = url
            log("EXEC", f"动作[{i}/{total}] {kind:<8} HTTP {code} | {kw[:24]} | {lat},{lon}")
        except Exception as e:
            log("WARN", f"动作[{i}/{total}] {kind} 失败: {type(e).__name__}")
        if i < total:
            wait = random.randint(1, 3) if args.fast else random.randint(45, 75)
            log("WAIT", f"模拟阅读停留 {wait}s")
            time.sleep(wait)

    if not args.dry_run:
        cookie_file.write_text(json.dumps(by_host, ensure_ascii=False), encoding="utf-8")
        log("INFO", f"Cookie 按站点保存（{len(by_host)} 个主机）")
    return True


def region_from_exit(args, ip, regions):
    try:
        point = ip_location.lookup(Transport("chrome", args.bind, args.ip_version), ip)
    except ip_location.LocationError as error:
        print(f"{error} 请核对出口，或手动选择城市、经纬度。", file=sys.stderr)
        sys.exit(3)
    region = build_custom_region(point["lat"], point["lon"], point["gl"], None, regions)
    region.update(code="AUTO-" + point["gl"], location_source="ip")
    return region


def main():
    ap = argparse.ArgumentParser(description="Google 送中拉回（IP-Sentinel Google 模块的独立重写版）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("regions")
    exits = sub.add_parser("exits", help="检查双栈和默认出口")
    exits.add_argument("--bind", help="可选网络接口")

    def add_ip_version(p):
        ip = p.add_mutually_exclusive_group()
        ip.add_argument("--ip-version", choices=["4", "6"], help="指定 HTTP 传输协议族")
        ip.add_argument("--ipv4", dest="ip_version", action="store_const", const="4")
        ip.add_argument("--ipv6", dest="ip_version", action="store_const", const="6")

    fp = sub.add_parser("fingerprint")
    add_ip_version(fp)
    for name in ("probe", "run"):
        p = sub.add_parser(name, allow_abbrev=False)
        p.add_argument("--auto-location", action="store_true", help="按出口 IP 估算经纬度（默认）")
        p.add_argument("--expect-ip", type=ipaddress.ip_address, help="核验完整公网 IP，不符即停止")
        p.add_argument("--browser", action="store_true", help="使用独立 Chromium 核实搜索页脚")
        p.add_argument("--allow-location", action="store_true", help="仅在核实页脚后临时允许地图读取位置")
        add_ip_version(p)
        p.add_argument("--region", default=None, help="如 US-Los_Angeles，与 --lat/--lon 二选一")
        p.add_argument("--lat", type=float, default=None, help="自定义纬度，如 34.0522（须与 --lon 成对）")
        p.add_argument("--lon", type=float, default=None, help="自定义经度，如 -118.2437（须与 --lat 成对）")
        p.add_argument("--gl", default=None, help="自定义坐标的目标国家码，如 US（默认借最近城市的）")
        p.add_argument("--hl", default=None, help="自定义坐标的语言，如 en-US（默认借最近城市的）")
        p.add_argument("--bind", default=None, help="绑定出口 IP 或网卡名（多 IP 机器用）")
        if name == "run":
            p.add_argument("--actions", type=int, default=0, help="本轮动作数，默认随机 5-8")
            p.add_argument("--dry-run", action="store_true")
            p.add_argument("--fast", action="store_true", help="仅调试，停留缩到 1-3 秒")
            p.add_argument("--no-probe", action="store_true", help="跑完不做三核自检")
            p.add_argument("--no-maintain", action="store_true",
                           help="关掉保养模式自动降频，每轮都全量跑")
    args = ap.parse_args()

    if args.cmd == "exits":
        show_exits(args.bind)
        return
    regions = load_regions()
    if args.cmd == "regions":
        for r in regions.values():
            print(f"{r['code']:<28} {r['name']:<34} {r['lat']},{r['lon']}  hl={r['hl']} gl={r['gl']}")
        return
    if args.cmd == "fingerprint":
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
                    print(f"{target}: 失败 {e}")
        else:
            print("未装 curl_cffi，无法做指纹自查")
        return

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
        ip = confirm_exit(args)
        region = region_from_exit(args, ip, regions)
    log = make_logger(region["code"])
    source = {"manual": "手动", "ip": "出口 IP 估算"}.get(region.get("location_source"), "预设城市")
    log("INFO", f"定位来源 {source}，目标 {geo_code(region)}，纬度 {region['lat']}，经度 {region['lon']}")
    if args.cmd == "run" and args.dry_run:
        args.exit_id = "offline"
        run_session(region, args, log, "unknown")
        return
    if ip is None:
        ip = confirm_exit(args)
    if args.cmd == "run":
        mode = decide_maintain(region, args, log)
        if mode == "skip":
            return
        if mode == "light":
            args.actions = MAINTAIN_LIGHT_ACTIONS
    # Direct cron calls still use the old offset. Managed runs are scheduled only by vps.py.
    if (args.cmd == "run" and os.environ.get("REANCHOR_MANAGED") != "1"
            and not sys.stdout.isatty() and not args.fast and not args.dry_run):
        jitter = random.randint(0, 180)
        log("INFO", f"后台唤醒，随机错峰休眠 {jitter}s")
        time.sleep(jitter)
    if args.cmd == "run":
        if not run_session(region, args, log, ip) or args.no_probe:
            return
        if confirm_exit(args) != ip:
            log("WARN", "本轮出口发生变化，不将结果写入原出口历史")
            sys.exit(3)
    run_probe(region, args, ip, log)


if __name__ == "__main__":
    # Allow temporary Playwright contexts to close on supervisor stop.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    main()
