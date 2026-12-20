"""Local, read-only observations of this tool's HTTP client and a fresh Chromium."""

from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import secrets
import socketserver
import sys
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reanchor

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


_OBSERVE = """async () => {
    let permission = 'unknown';
    try {
        permission = (await navigator.permissions.query({name:'geolocation'})).state;
    } catch {}
    return {
        ua: navigator.userAgent, language: navigator.language, platform: navigator.platform,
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
            url, headers={"Accept-Language": language}, allow_redirects=False)
        if status != 200 or not observed.get("ua"):
            raise RuntimeError("missing local HTTP request")
        return observed


def _browser_identity():
    # The browser needs its normal locale, home and runtime, never proxy credentials.
    fields = {"PATH", "HOME", "LANG", "LANGUAGE", "TZ", "TZDIR", "TMPDIR", "LD_LIBRARY_PATH"}
    env = {k: v for k, v in os.environ.items() if k in fields or k.startswith(("LC_", "XDG_"))}
    with _probe_page() as (url, observed), sync_playwright() as pw, closing(
        pw.chromium.launch(headless=True, chromium_sandbox=True, env=env, args=[
            "--no-proxy-server", "--disable-background-networking",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
    ) as browser, closing(browser.new_context(service_workers="block")) as context:
        def local_only(route):
            if route.request.url == url and route.request.method == "GET":
                route.continue_()
            else:
                route.abort()

        context.route("**/*", local_only)
        page = context.new_page()
        response = page.goto(url, wait_until="domcontentloaded", timeout=8000)
        if not response or response.status != 200 or page.url != url or not observed.get("ua"):
            raise RuntimeError("missing local browser request")
        return browser.version, observed, page.evaluate(_OBSERVE)


def _flag(value):
    return {True: "是", False: "否"}.get(value, "未知")


def main() -> int:
    print("本机身份检查  ·  仅使用回环地址，不访问外部网站，不保存结果")
    print("\n1  普通 HTTP 客户端（洛杉矶语言配置示例）")
    http_ok = False
    try:
        language = reanchor.accept_language(reanchor.load_regions()["US-Los_Angeles"])
        print("配置 UA       ", reanchor.HTTP_USER_AGENT)
        print("配置语言      ", language)
        actual = _http_identity(language)
        http_ok = actual["ua"] == reanchor.HTTP_USER_AGENT and actual["language"] == language
        print("实测 UA       ", actual["ua"])
        print("实测语言      ", actual["language"])
        print("与配置一致    ", _flag(http_ok))
    except Exception:
        print("HTTP 实测未完成，请检查本机回环访问和依赖。")
    print("此客户端直接发送 HTTP 请求，没有浏览器页面或设备传感器。")

    print("\n2  原生 Chromium（新建的独立会话）")
    if sync_playwright is None:
        print("未安装 Playwright，浏览器检查未完成。")
        return 1
    try:
        version, headers, page = _browser_identity()
        match = bool(page["ua"]) and headers["ua"] == page["ua"]
        permission = {"granted": "已授权", "denied": "已拒绝", "prompt": "尚未授权"}
        print("浏览器版本    ", version)
        print("HTTP UA       ", headers["ua"])
        print("页面 UA       ", page["ua"])
        print("两项 UA 一致  ", _flag(match))
        print("请求语言      ", headers["language"] or "未发送")
        print("页面语言      ", page["language"])
        if not headers["language"]:
            print("语言核对       请求未带 Accept-Language，页面语言来自浏览器设置，无法对照。")
        else:
            first = headers["language"].split(",")[0].split(";")[0].strip()
            print("首选语言一致  ", _flag(first.lower() == page["language"].lower()))
        print("时区 / 平台   ", page["timezone"], "/", page["platform"])
        print("视口 / 屏幕   ", "%d×%d" % tuple(page["viewport"]), "/", "%d×%d" % tuple(page["screen"]))
        print("最大触控点数  ", page["touch"])
        print("无头模式       是   UA 含 HeadlessChrome 标志", _flag("HeadlessChrome" in page["ua"]))
        print("自动化标志     navigator.webdriver =", _flag(page.get("webdriver")))
        print("页面激活标志  ", _flag(page.get("activated")), "（自动化也可能触发）")
        print("定位权限      ", permission.get(page["permission"], "未知"), "（仅本地页面，未请求坐标）")
    except Exception:
        print("浏览器检查未完成，请检查 Chromium 安装、系统库和沙箱。")
        return 1
    print("合成检查       是。浏览器由程序启动，设备参数来自临时会话，无法证明真人操作或实际设备位置。")
    return 0 if http_ok and match else 1


if __name__ == "__main__":
    raise SystemExit(main())
