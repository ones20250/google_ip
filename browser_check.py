"""One optional, unauthenticated Chromium check. Never persist the browser profile."""

from contextlib import ExitStack, closing, contextmanager
from ipaddress import ip_address
import os
import re
from urllib.parse import parse_qs, urlsplit

from browser_labels import CAPTCHA as _CAPTCHA, CONSENT as _CONSENT, LOCATION as _LOCATION
from evidence_check import parse_footer

try:
    from playwright.sync_api import Error as BrowserError
    from playwright.sync_api import TimeoutError as BrowserTimeout, sync_playwright
except ImportError:
    sync_playwright = None
    BrowserError = RuntimeError
    BrowserTimeout = TimeoutError


_IP = "https://api64.ipify.org/"
_GOOGLE = "https://www.google.com"
_SEARCH = _GOOGLE + "/search?q=calendar"
_MAPS = _GOOGLE + "/maps"
_FOOTER = ":is(#fbar, #footcnt, #foot, #footer, footer, [role=contentinfo]):visible"

# Discard the position in the browser. The outer timer also bounds a stalled provider.
_READING = """() => new Promise(resolve => {
    if (!navigator.geolocation) return resolve("unavailable")
    const timer = setTimeout(() => resolve("timeout"), 5000)
    const done = state => { clearTimeout(timer); resolve(state) }
    navigator.geolocation.getCurrentPosition(
        () => done("available"),
        e => done(e.code === 1 ? "denied" : e.code === 3 ? "timeout" : "unavailable"),
        {timeout: 5000}
    )
})"""


class _Stop(Exception):
    """Only fixed status codes may be reported to the caller."""


def chromium_environment():
    """Both browser checks inherit the native locale and runtime, without shell credentials."""
    fields = {
        "PATH", "HOME", "TMPDIR", "LD_LIBRARY_PATH", "TZ", "TZDIR", "LANG", "LANGUAGE",
        "LC_ALL", "LC_CTYPE", "LC_MESSAGES", "LC_TIME", "LC_COLLATE", "LC_NUMERIC", "LC_MONETARY",
        "LC_ADDRESS", "LC_IDENTIFICATION", "LC_MEASUREMENT", "LC_NAME", "LC_PAPER", "LC_TELEPHONE",
        "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR",
        "XDG_DATA_DIRS", "XDG_CONFIG_DIRS",
    }
    return {name: value for name, value in os.environ.items() if name in fields}


@contextmanager
def _session(*, search_only=False):
    options = {"timeout": 8_000} if search_only else {}
    settings = {"accept_downloads": False} if search_only else {}
    with sync_playwright() as engine, closing(
        engine.chromium.launch(headless=True, chromium_sandbox=True, env=chromium_environment(), **options)
    ) as browser, closing(browser.new_context(service_workers="block", **settings)) as context:
        context.set_default_navigation_timeout(20_000)
        context.set_default_timeout(5_000)
        yield context


@contextmanager
def regional_page(context, page, *, locale=None, timezone_id=None):
    """Use only after verifying the browser egress. Never retry a navigation."""
    settings = {}
    if locale:
        settings["locale"] = locale
    if timezone_id:
        settings["timezone_id"] = timezone_id
    if not settings:
        yield context, page, {}
        return
    with ExitStack() as cleanup:
        try:
            # An ICU setting may be rejected at page creation, even if zoneinfo accepted it.
            local = cleanup.enter_context(closing(context.browser.new_context(
                service_workers="block", **settings)))
            local.set_default_navigation_timeout(20_000)
            local.set_default_timeout(5_000)
            tab = local.new_page()
        except BrowserError:
            cleanup.close()
            if not context.browser.is_connected() or page.is_closed():
                raise
            yield context, page, {}
        else:
            # Keep only one live tab while loading the diagnostic pages.
            page.close()
            yield local, tab, settings


class _Check:
    def __init__(self, page):
        self.page = page
        self.limited = False
        page.on("response", self._observe)

    def _observe(self, response):
        if response.status == 429:
            self.limited = True

    def guard(self, target, status=200):
        page = self.page
        url = urlsplit(page.url)
        if self.limited or status in (401, 403, 429) or url.path.startswith("/sorry"):
            raise _Stop("blocked")
        if (url.hostname or "").startswith("consent.google."):
            raise _Stop("consent")
        if not 200 <= status < 300:
            raise _Stop("http_error")
        if target == _IP:
            if page.url != _IP:
                raise _Stop("unexpected_page")
            return
        self.check_warnings()
        path = urlsplit(target).path
        if (url.scheme != "https" or url.netloc != "www.google.com"
                or not (url.path == path or url.path.startswith(path + "/"))):
            raise _Stop("unexpected_page")

    def check_warnings(self):
        page = self.page
        if (page.locator('#captcha-form, .g-recaptcha, iframe[src*="/recaptcha/"]').count()
                or page.get_by_text(_CAPTCHA).first.is_visible()):
            raise _Stop("blocked")
        if (page.locator('form[action*="consent.google."], iframe[src*="consent.google."]').count()
                or page.get_by_text(_CONSENT).first.is_visible()):
            raise _Stop("consent")
        # A response callback can run while Playwright is reading the page.
        if self.limited:
            raise _Stop("blocked")

    def visit(self, target):
        if self.limited:
            raise _Stop("blocked")
        response = self.page.goto(target, wait_until="domcontentloaded")
        self.guard(target, response.status if response else 0)
        return response

    def confirm_exit(self, expected):
        raw = self.visit(_IP).text().strip()
        if not raw or len(raw) > 64 or "%" in raw:
            raise _Stop("exit_unknown")
        try:
            actual = ip_address(raw)
        except ValueError:
            raise _Stop("exit_unknown") from None
        if actual != expected:
            raise _Stop("exit_mismatch")

    def visible(self, locator, target):
        try:
            locator.wait_for(state="visible")
        except BrowserTimeout:
            self.guard(target)
            return False
        self.guard(target)
        return True

    def footer(self):
        self.visit(_SEARCH)
        footer = self.page.locator(_FOOTER).last
        if not self.visible(footer, _SEARCH):
            return None
        footer.scroll_into_view_if_needed()
        self.guard(_SEARCH)
        text = footer.inner_text().strip()
        self.guard(_SEARCH)
        return parse_footer(text) if text else None

    def locate(self, context, result, position):
        self.visit(_MAPS)
        button = self.page.get_by_role("button", name=_LOCATION)
        ready = self.visible(button.first, _MAPS) and button.count() == 1 and button.is_enabled()
        self.guard(_MAPS)
        if not ready:
            result["location"] = "unavailable"
            return
        # Set only the selected city point and only after recording Search evidence.
        context.set_geolocation({"latitude": position[0], "longitude": position[1], "accuracy": 5000})
        self.guard(_MAPS)
        context.grant_permissions(["geolocation"], origin=_GOOGLE)
        result["permission"] = "granted"
        self.guard(_MAPS)
        result["location"] = "failed"
        button.click()
        result["location"] = "clicked"
        self.guard(_MAPS)
        state = self.page.evaluate(_READING)
        if state in ("available", "unavailable", "timeout", "denied"):
            result["reading"] = state
        self.guard(_MAPS)


def verify(expected_ip: str, allow_location: bool = False, position=None, *,
           locale=None, timezone_id=None) -> dict:
    """Compare exits before observing Search. A Maps click only records an attempt."""
    allow_location = allow_location is True
    result = {"status": "error", "footer": {"source": "unknown", "country": "", "place": ""},
              "permission": "not_granted" if allow_location else "off", "reading": "not_requested",
              "location": "not_attempted" if allow_location else "off"}
    try:
        expected = ip_address((expected_ip or "").strip())
    except ValueError:
        return dict(result, status="exit_unknown")
    if allow_location and not (
            isinstance(position, tuple) and len(position) == 2
            and all(type(number) in (int, float) for number in position)
            and -90 <= position[0] <= 90 and -180 <= position[1] <= 180):
        return dict(result, error="invalid_position")
    if sync_playwright is None:
        return dict(result, error="playwright_missing")

    stage = "browser_start"
    try:
        with _session() as context:
            check = _Check(context.new_page())
            stage = "exit_check"
            check.confirm_exit(expected)
            stage = "browser_region"
            with regional_page(context, check.page, locale=locale, timezone_id=timezone_id) as (active, tab, settings):
                if check.limited:
                    raise _Stop("blocked")
                if locale or timezone_id:
                    result["regional"] = "applied" if settings else "fallback"
                if settings:
                    check = _Check(tab)
                    # A new context can use a different connection on a dual-stack host.
                    stage = "regional_exit"
                    check.confirm_exit(expected)
                    result["regional"] = "verified"
                stage = "search"
                footer = check.footer()
                if footer:
                    result["footer"] = footer
                if allow_location:
                    stage = "maps"
                    check.locate(active, result, position)
                stage = "browser_close"
        result["status"] = "ok" if footer else "no_footer"
    except _Stop as stop:
        result["status"] = str(stop)
    except Exception:
        # Playwright exceptions can include raw addresses, page text and URLs.
        result["error"] = stage
    return result


_SEARCH_HOSTS = ("www.google.com", "www.google.com.hk")
_STATIC_HOSTS = ("www.gstatic.com", "ssl.gstatic.com")
_WEATHER = re.compile(r"https://www\.google\.com/search\?q=weather&hl=[A-Za-z-]{2,16}&gl=[A-Z]{2}")

# Read a single, bounded snapshot of the rendered page. No script or fallback
# markup, full HTML, link targets or result titles are returned to Python.
_SNAPSHOT = """() => {
    const visible = e => !e.closest('[hidden],[aria-hidden=true],noscript,template') &&
        e.checkVisibility({opacityProperty:true, visibilityProperty:true});
    const link = 'a:is([href^="https://"],[href^="http://"],[href^="//"],[href^="/url?"])';
    const headings = document.querySelectorAll(
        ':is(main,[role=main],#main,#search,#rso,#ires,#res,#topstuff) :is(h3,[role=heading])');
    let result = false;
    for (const heading of Array.from(headings).slice(0, 128)) {
        const anchor = heading.closest(link) || heading.querySelector(link);
        if (anchor && visible(heading) && visible(anchor) &&
            (heading.contains(anchor) ? anchor : heading).innerText.trim()) {
            result = true;
            break;
        }
    }
    const footers = [];
    let remaining = 16384;
    for (const element of document.querySelectorAll('footer,[role=contentinfo],#fbar,#footcnt,#foot,#footer')) {
        if (!visible(element) || element.closest('article,aside,blockquote,#search,#rso,#ires,#res,h3,[role=heading],a'))
            continue;
        const text = element.innerText;
        if (text.length > remaining || footers.length >= 12) {
            footers.length = 0;
            break;
        }
        footers.push(text);
        remaining -= text.length;
    }
    return {result, body: result ? '' : document.body.innerText.slice(0,8192), footers};
}"""


def _navigation(initial, url, *, final=False):
    """Allow only the fixed search, including its existing validated HK wrapper."""
    try:
        parsed = urlsplit(url)
        if parsed.path.startswith("/sorry"):
            return "blocked"
        if (parsed.hostname or "").startswith("consent.google."):
            return "consent"
        if parsed.scheme == "https" and parsed.netloc in _SEARCH_HOSTS and len(url) <= 4608:
            if parsed.path == "/search" and parse_qs(
                    parsed.query, keep_blank_values=True, max_num_fields=64).get("q") == ["weather"]:
                return None
            if not final and parsed.path == "/url" and parsed.netloc == "www.google.com.hk":
                import gip_compat
                step, reason = gip_compat.search_redirect(initial, initial, {"location": url})
                if step:
                    return None
                if reason == "wrapper_blocked":
                    return "blocked"
    except ValueError:
        pass
    return "unexpected_page"


class _RenderedSearch(_Check):
    """A single sandbox tab on the default route, with no saved session."""

    def __init__(self, context, initial):
        super().__init__(context.new_page())
        self.initial = initial
        self.refusal = None
        self.status = 0
        self.documents = 0
        self.page.set_default_timeout(2_000)
        context.on("page", lambda popup: popup.close())
        # Intercept each redirect as well as the first request. A high-level
        # Playwright route callback only sees the first URL of an HTTP chain.
        self.cdp = context.new_cdp_session(self.page)
        self.frame = self.cdp.send("Page.getFrameTree")["frameTree"]["frame"]["id"]
        self.cdp.on("Fetch.requestPaused", self._paused)
        self.cdp.send("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})

    def _observe(self, response):
        if response.status in (401, 403, 429):
            self.refusal = "blocked"
        if response.request.resource_type == "document" and response.frame == self.page.main_frame:
            self.status = response.status

    def _permit(self, event):
        if self.refusal or event.get("frameId") != self.frame:
            return False
        req, kind = event["request"], event["resourceType"]
        if req["method"] != "GET":
            return False
        if kind == "Document":
            self.documents += 1
            self.refusal = _navigation(self.initial, req["url"])
            if self.documents > 4:
                self.refusal = self.refusal or "unexpected_page"
            return self.refusal is None
        dest = urlsplit(req["url"])
        if dest.scheme != "https":
            return False
        if kind in ("Script", "Stylesheet"):
            return dest.netloc in _SEARCH_HOSTS + _STATIC_HOSTS
        return kind in ("XHR", "Fetch") and dest.netloc in _SEARCH_HOSTS

    def _paused(self, event):
        params = {"requestId": event["requestId"]}
        try:
            if self._permit(event):
                self.cdp.send("Fetch.continueRequest", params)
            else:
                self.cdp.send("Fetch.failRequest", dict(params, errorReason="BlockedByClient"))
        except (BrowserError, ValueError, KeyError):
            self.refusal = self.refusal or "error"

    def _guard(self, *, final=True):
        if self.refusal:
            raise _Stop(self.refusal)
        if not 200 <= self.status < 300:
            raise _Stop("http_error")
        self.check_warnings()
        reason = self.refusal or _navigation(self.initial, self.page.url, final=final)
        if reason:
            raise _Stop(reason)

    def read(self):
        import gip_search_page
        self.page.goto(self.initial, wait_until="domcontentloaded", timeout=12_000)
        # A valid wrapper may still be the current document at DOMContentLoaded.
        # Observe the browser's own navigation only. Never open its target here.
        self._guard(final=False)
        try:
            self.page.locator('a[href] h3:visible, h3 a[href]:visible, a[href] [role=heading]:visible').first.wait_for(
                state="visible", timeout=1800)
        except BrowserTimeout:
            pass
        self._guard()
        observation = gip_search_page.rendered(**self.page.evaluate(_SNAPSHOT))
        self._guard()
        if observation["kind"] in ("denied", "captcha", "consent"):
            raise _Stop("consent" if observation["kind"] == "consent" else "blocked")
        if not gip_search_page.valid(observation):
            raise _Stop("error")
        return {"status": "ok", "page": observation, "http": self.status}


def verify_search(url: str) -> dict:
    """One independent, unauthenticated observation. Never retry or store it."""
    if not isinstance(url, str) or not _WEATHER.fullmatch(url):
        return {"status": "unexpected_page"}
    if sync_playwright is None:
        return {"status": "unavailable"}
    check = None
    try:
        with _session(search_only=True) as context:
            check = _RenderedSearch(context, url)
            return check.read()
    except _Stop as stop:
        return {"status": str(stop)}
    except Exception as error:
        # An aborted navigation can raise before goto returns its response.
        if check and check.refusal:
            return {"status": check.refusal}
        return {"status": "timeout" if isinstance(error, BrowserTimeout) else "error"}
