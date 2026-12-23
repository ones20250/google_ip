"""Compare the host, verified egress and the effective settings of an isolated session."""

import argparse
from contextlib import closing, contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
import locale
import os
from pathlib import Path
import re
import secrets
import socketserver
import sys
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reanchor
import identity_state
import ip_location

_IP = "https://api64.ipify.org/"


_OBSERVE = """async () => {
    let permission = 'unknown';
    try {
        permission = (await navigator.permissions.query({name:'geolocation'})).state;
    } catch {}
    return {
        ua: navigator.userAgent, language: navigator.language, languages: navigator.languages,
        platform: navigator.platform,
        timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
        webdriver: navigator.webdriver, permission,
        viewport: [innerWidth, innerHeight], screen: [screen.width, screen.height],
        touch: navigator.maxTouchPoints, activated: navigator.userActivation?.hasBeenActive
    };
}"""


class _LocalServer(ThreadingHTTPServer):
    def server_bind(self):
        # HTTPServer's default bind also performs a hostname lookup. No DNS is needed.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address

    def handle_error(self, request, client_address):
        pass  # Never print connection details.


@contextmanager
def _probe_page():
    path = "/" + secrets.token_hex(16)
    observed = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path != path:
                self.send_error(404)
                return
            observed.update(ua=self.headers.get("User-Agent", ""),
                            language=self.headers.get("Accept-Language", ""))
            body = b"<!doctype html><title>Local check</title>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(body)

    with _LocalServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{path}", observed
        finally:
            server.shutdown()
            thread.join()


def _http_identity(language):
    with _probe_page() as (url, observed):
        status, *_ = reanchor.Transport(trust_env=False).get(
            url, headers={"Accept-Language": language} if language else {}, allow_redirects=False)
        if status != 200 or not observed.get("ua"):
            raise RuntimeError("missing local HTTP request")
        return observed


def _browser_exit(page, expected):
    # A local document on the fixed origin permits a same-origin fetch with no
    # redirects, credentials, referrer, or remote HTML executing in the page.
    try:
        page.goto(_IP + "gip-local", wait_until="domcontentloaded", timeout=5000)
        body = page.evaluate("""async () => {
            const r = await fetch('/', {redirect:'error', credentials:'omit', cache:'no-store',
                referrerPolicy:'no-referrer', signal:AbortSignal.timeout(8000)});
            return r.status === 200 ? (await r.text()).slice(0, 65) : '';
        }""")
        if not isinstance(body, str) or len(body) > 64 or "%" in body:
            return None
        return ip_address(body.strip()) == ip_address(expected)
    except Exception:
        return None


def _browser_identity(expected_ip=None, *, locale=None, timezone_id=None):
    from browser_check import chromium_environment, regional_page
    from playwright.sync_api import sync_playwright

    options = {}
    if expected_ip is None:
        options["args"] = [
            "--no-proxy-server", "--disable-background-networking",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ]
    with _probe_page() as (url, observed), sync_playwright() as pw, closing(
        pw.chromium.launch(headless=True, chromium_sandbox=True, env=chromium_environment(), **options)
    ) as browser, closing(browser.new_context(service_workers="block")) as context:
        def allowed_request(route):
            request = route.request
            if request.method != "GET":
                route.abort()
            elif request.url == url:
                route.continue_()
            elif expected_ip and request.url == _IP + "gip-local":
                route.fulfill(status=200, content_type="text/html", body="<!doctype html>")
            elif expected_ip and request.url == _IP and request.resource_type == "fetch":
                route.continue_()
            else:
                route.abort()

        context.route("**/*", allowed_request)
        page = context.new_page()
        same = _browser_exit(page, expected_ip) if expected_ip else None
        if same is not True:
            locale = timezone_id = None
        with regional_page(context, page, locale=locale, timezone_id=timezone_id) as (active, tab, settings):
            if active is not context:
                active.route("**/*", allowed_request)
                # Report the address comparison for the page being measured.
                same = _browser_exit(tab, expected_ip)
            response = tab.goto(url, wait_until="domcontentloaded", timeout=8000)
            if not response or response.status != 200 or tab.url != url or not observed.get("ua"):
                raise RuntimeError("missing local browser request")
            readings = tab.evaluate(_OBSERVE)
            if expected_ip:
                readings.update(same_exit=same, regional=settings, rechecked=active is not context)
            return browser.version, observed, readings


def _flag(value):
    return {True: "是", False: "否"}.get(value, "未知")


def preferred_language(header):
    """Return the unique highest-weight specific language, or unknown."""
    choices = {}
    for item in header.split(","):
        match = re.fullmatch(
            r"\s*(\*|[a-z]{1,8}(?:-[a-z0-9]{1,8})*)\s*"
            r"(?:;\s*q\s*=\s*(0(?:\.\d{0,3})?|1(?:\.0{0,3})?))?\s*", item, re.I | re.ASCII)
        if not match:
            return None
        tag, quality = match.groups()
        tag = tag.lower()
        weight = float(quality or "1")
        if tag in choices and choices[tag] != weight:
            return None
        choices[tag] = weight
    top = max(choices.values())
    winners = [tag for tag, weight in choices.items() if weight == top]
    if not top or len(winners) != 1 or winners[0] == "*":
        return None
    return winners[0]


def _system_locale():
    raw = locale.setlocale(locale.LC_CTYPE)
    if not re.fullmatch(r"[a-zA-Z0-9_@.\-]{1,80}", raw):
        return "未知", ""
    tag = raw.split(".")[0].split("@")[0].replace("_", "-")
    try:
        return raw, reanchor.validate_language(tag)
    except ValueError:
        return raw, ""


def _exit_region(family, checks=None):
    address = reanchor.public_ip(ip_version=family)
    if address == "unknown":
        print("未测通当前出口，未执行 IP 定位。")
        return None, None
    version = str(ip_address(address).version)
    print("HTTP 出口      IPv" + version + "（地址已隐藏）")
    try:
        point = ip_location.lookup(reanchor.Transport(ip_version=version, body_limit=reanchor.LOCATION_BYTES), address)
    except ip_location.LocationError as error:
        print("出口位置      ", error)
        if isinstance(error, ip_location.ExitMismatch) and checks is not None:
            checks.compare("两个查询服务的出口", False)
        return address, None
    return address, reanchor.region_from_point(point, reanchor.load_regions())


_SOURCES = {"country": "国家语言预设", "preset": "同国城市预设",
            "manual": "手动指定", "fallback": "通用英语，缺少当地依据"}


def _language_country(tag):
    parts = tag.split("-") if tag else []
    if len(parts) > 1 and len(parts[-1]) == 2 and parts[-1].isalpha():
        return parts[-1].upper()
    return None


class Checks:
    def __init__(self):
        self.unknown = []
        self.different = []

    def compare(self, name, result):
        if result is None:
            self.unknown.append(name)
        elif not result:
            self.different.append(name)
        print(f"{name}    " + ("无法确定" if result is None else "一致" if result else "有差异"))

    def finish(self):
        if self.unknown:
            print("无法确定的项目    " + "、".join(self.unknown))
        if self.different:
            print("存在差异    " + "、".join(self.different))
            print("语言属于内容偏好，服务器也可能使用 UTC。差异本身不能证明定位错误。")
            return 3
        if self.unknown:
            print("核对未完成，缺少可比较的数据。")
            return 4
        print("本次已核对的项目一致。")
        return 0


def _worker_identity(task, checks):
    label = "IPv" + task["family"]
    mode = {"ip": "按 IP 定位", "manual": "手动坐标", "preset": "预设城市"}[task["mode"]]
    print(f"{label} 后台常规请求    {task['observed']}  {mode}")
    print("任务定位国家  " if task["mode"] == "ip" else "任务配置国家  ", task["country"])
    print("任务期望国家  ", task.get("expected_country") or
          ("未指定" if "expected_country" in task else "旧版摘要未记录"))
    print("任务内容语言  ", task["language"])
    name = task.get("profile")
    profile = identity_state.profile_label(name)
    print("任务传输预设  ", f"{profile}  {name}" if profile else "摘要未记录有效预设")
    wire = task.get("wire")
    if not wire:
        print("本条摘要未实测后台 UA 或 TLS 指纹。请等该线路下一次常规 HTTPS 请求。")
        checks.unknown.append(label + " 后台请求实测")
        return

    # Match digests to local constants only. A changed or unknown header
    # must never be copied from traffic or guessed from the configured UA.
    import reanchor_upstream
    profiles = {key: (preset, ua) for _, key, preset, ua, _ in reanchor_upstream.PERSONAS}
    profiles["standard"] = ("standard", reanchor.HTTP_USER_AGENT)
    expected_preset, expected_ua = profiles.get(name, (None, None))
    observed = next((ua for _, ua in profiles.values()
                     if hashlib.sha256(ua.encode("ascii")).hexdigest() == wire["ua"]), None)
    print("后台实发 UA   ", observed or ("未匹配内置 UA，已隐藏" if wire["ua"] else "未取得"))
    checks.compare(label + " 实发 UA 与设备预设",
                   observed == expected_ua if wire["ua"] and expected_ua else None)
    print("TLS 传输预设  ", wire["preset"])
    checks.compare(label + " 传输参数与设备预设",
                   wire["preset"] == expected_preset if expected_preset else None)
    print("TLS 指纹 JA3  ", wire["ja3"] or "未取得明确的 ClientHello")
    if not wire["ja3"]:
        checks.unknown.append(label + " TLS 指纹")


def _workers(active, args, family, checks):
    if not active:
        print("无运行中的后台任务。")
        return None
    dual = not args.family and os.environ.get("GIP_DUAL_ACTIVE") == "1"
    tasks = {}
    for version in ("4", "6") if dual else (family,):
        task = identity_state.read(reanchor.STATE_DIR, version)
        if task:
            tasks[task["family"]] = task
            _worker_identity(task, checks)
        else:
            label = f"IPv{version} 后台" if version else "后台"
            print(label + "任务尚无可用的增强版摘要，请等该线路下一轮运行。")
            checks.compare(label + "任务", None)
    if any(t.get("wire") for t in tasks.values()):
        print("JA3 取自本轮一次本机出站握手。扩展顺序可能变化，指纹不用于判定地区或真实设备。")
    if family:
        return tasks.get(family)
    return max(tasks.values(), key=lambda row: row["observed"], default=None)


def main(argv=()) -> int:
    parser = argparse.ArgumentParser(prog="gip identity", allow_abbrev=False)
    parser.add_argument("--browser", action="store_true", help="另启动 Chromium 核对浏览器环境（系统路由）")
    mode = parser.add_mutually_exclusive_group()
    parser.add_argument("--offline", action="store_true")
    mode.add_argument("--ipv4", action="store_const", dest="family", const="4")
    mode.add_argument("--ipv6", action="store_const", dest="family", const="6")
    args = parser.parse_args(argv)
    checks = Checks()
    active = os.environ.get("GIP_ACTIVE") == "1"
    address = region = None
    system_tz = ip_location.system_timezone()
    system_locale, local_tag = _system_locale()
    print("1  当前运行环境与出口")
    print("运行时区域设置", system_locale, "  系统时区", system_tz or "未知")
    print("地区核对范围为国家或地区，未核实城市或手动坐标。")
    if args.offline:
        print("离线自检，仅访问本机回环地址，未核对公网出口或实际地区。")
    else:
        print("查询 ipify、ipwho.is，不访问 Google，不显示完整 IP 或坐标。")
        address, region = _exit_region(args.family, checks)
        if region:
            print("出口国家 / 时区", region["gl"], "/", region["timezone"] or "未知")
            print("出口语言参考  ", reanchor.accept_language(region), "·", _SOURCES[region["language_source"]])
            checks.compare("出口与运行环境时区", ip_location.timezone_match(region["timezone"], system_tz))
        else:
            checks.compare("出口地区", None)

    family = args.family or (str(ip_address(address).version) if address else None)
    print("\n2  当前后台任务与普通 HTTP 客户端")
    task = _workers(active, args, family, checks)
    if task:
        expected = task.get("expected_country")
        language = task["language"]
        source = task["source"]
        if not args.offline:
            print("当前出口核对    IPv" + task["family"])
            same = hashlib.sha256(address.encode()).hexdigest()[:16] == task["exit_id"] if address else None
            checks.compare("任务与本次 HTTP 出口", same)
            if same is False:
                print("任务可能绑定了其他线路，当前出口的定位结果不可代表该任务。")
            checks.compare("任务国家与当前出口国家",
                           task["country"] == region["gl"] if same and region else None)
            if expected:
                checks.compare("期望国家与当前出口国家",
                               expected == region["gl"] if same and region else None)
    else:
        language = reanchor.accept_language(region) if region else local_tag
        source = region["language_source"] if region else "local"
    print("\n标准 HTTP 客户端回环自检（独立于后台常规请求）")
    if task:
        print("本机自检语言取自 IPv" + task["family"] + " 摘要。")
    print("内容语言来源  ", _SOURCES.get(source, "当前运行时设置（仅本机自检）"))
    if source == "fallback":
        checks.compare("内容语言的地区依据", None)
    target = task["country"] if task else region["gl"] if region else None
    content_tag = preferred_language(language)
    tag_country = _language_country(content_tag)
    if tag_country and target:
        checks.compare("内容语言标签地区与配置国家", tag_country == target)
    try:
        actual = _http_identity(language)
        print("配置 UA       ", reanchor.HTTP_USER_AGENT)
        print("配置语言      ", language or "未指定")
        match = actual["ua"] == reanchor.HTTP_USER_AGENT
        print("本机实测 UA   ", reanchor.HTTP_USER_AGENT if match else "与标准配置不同，已隐藏")
        print("本机实测语言  ", actual["language"] or "未发送")
        checks.compare("HTTP UA 与配置", match)
        observed_tag = preferred_language(actual["language"])
        checks.compare("HTTP 语言与配置", actual["language"] == language if content_tag and observed_tag else None)
    except Exception:
        print("HTTP 实测未完成，请检查本机回环访问和依赖。")
        return 1

    if not args.browser:
        print("仅检查 HTTP，未启动浏览器。如需核对 Chromium，请加 --browser。")
        return checks.finish()

    print("\n3  Chromium（独立临时会话，系统路由）")
    try:
        settings = reanchor.browser_preferences(region)
        version, headers, page = _browser_identity(address, **settings)
        match = bool(page["ua"]) and headers["ua"] == page["ua"]
        permission = {"granted": "已授权", "denied": "已拒绝", "prompt": "尚未授权"}
        print("浏览器版本    ", version)
        print("HTTP UA       ", headers["ua"])
        print("页面 UA       ", page["ua"])
        checks.compare("浏览器请求与页面 UA", match)
        if not args.offline:
            checks.compare("浏览器与 HTTP 出口", page.get("same_exit"))
        if page.get("rechecked"):
            print("已在临时会话重新检查出口，仅代表到 ipify 的线路。")
        applied = page.get("regional", {})
        if applied and page.get("same_exit") is not True:
            print("临时会话未能核实同一出口，其地区设置不能代表当前线路。")
        elif applied:
            print("本次会话设置  语言", applied.get("locale", "沿用浏览器默认值"),
                  " 时区", applied.get("timezone_id", "沿用浏览器默认值"))
            if applied.get("timezone_id"):
                print("系统时区单独核对。服务器使用 UTC 时，系统与临时会话的时区可能不同。")
        elif settings and page.get("same_exit") is True:
            print("浏览器未接受地区设置，本次沿用原生环境。")
            checks.compare("临时地区设置", None)
        else:
            print("未取得可用于本次浏览器会话的出口设置，沿用原生环境。")
        primary = preferred_language(headers["language"])
        page_tag = page["language"].lower()
        print("请求语言      ", headers["language"] or "未发送")
        print("页面语言      ", page["language"])
        print("语言列表      ", ", ".join(page.get("languages") or []) or "未知")
        checks.compare("浏览器首选语言与页面语言", primary == page_tag if primary and page_tag else None)
        if page.get("languages"):
            checks.compare("浏览器语言列表首项与页面语言", page["languages"][0].lower() == page_tag)
        if content_tag and source != "fallback":
            checks.compare("内容首选语言与页面语言", content_tag == page_tag if page_tag else None)
        if applied.get("locale") and page.get("same_exit") is True:
            checks.compare("出口语言参考与页面语言", applied["locale"].lower() == page_tag if page_tag else None)
        print("时区 / 平台   ", page["timezone"], "/", page["platform"])
        checks.compare("运行环境与浏览器时区", ip_location.timezone_match(system_tz, page["timezone"]))
        if region:
            comparable = page.get("same_exit") is True
            checks.compare("出口与浏览器时区", ip_location.timezone_match(region["timezone"], page["timezone"])
                           if comparable else None)
            browser_country = _language_country(page_tag)
            checks.compare("页面语言标签地区与出口国家", browser_country == region["gl"]
                           if comparable and browser_country else None)
        print("视口 / 屏幕   ", "%d×%d" % tuple(page["viewport"]), "/", "%d×%d" % tuple(page["screen"]))
        print("最大触控点数  ", page["touch"])
        print("无头模式       是   UA 含 HeadlessChrome 标志", _flag("HeadlessChrome" in page["ua"]))
        print("自动化标志     navigator.webdriver =", _flag(page.get("webdriver")))
        print("页面激活标志  ", _flag(page.get("activated")), "（自动化也可能触发）")
        print("定位权限      ", permission.get(page["permission"], "未知"), "（仅本地页面，未请求坐标）")
    except ImportError:
        print("未能加载 Playwright，浏览器检查未完成。请从 gip 菜单 8 安装 Chromium。")
        checks.compare("浏览器", None)
        return checks.finish()
    except Exception:
        print("浏览器检查未完成，请检查 Chromium 安装、系统库和沙箱。")
        return 1
    print("合成检查只在临时会话内设置有依据的语言和时区，保留系统设置、原生 UA 和定位权限。")
    return checks.finish()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
