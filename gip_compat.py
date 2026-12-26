"""Upstream compatibility for ordinary HTTP actions of managed installations."""
from contextlib import contextmanager
import hashlib
import json
import os
import re
import secrets
from urllib.parse import parse_qsl, urlencode, urlsplit

import gip_history as history
import gip_http


SETTING = "compat.json"
SEARCH_HOSTS = ("www.google.com", *gip_http.HK_HOSTS)
MAX_FOLLOWS = gip_http.MAX_FOLLOWUPS
NOTICE = ("兼容模式使用上游 HTTP 预设和设备池，允许向 Google 香港站发送相同搜索词，"
          "同源 Referer 只带站点。未登录偏好 Cookie 最长使用 24 小时，可关联多轮请求。"
          "地图偏移仅在已授权发送坐标时使用。")


def _preference(state):
    """Only a genuinely absent setting gets the default. Invalid settings fail closed."""
    path = state / SETTING
    try:
        if state.is_symlink():
            return "invalid", None
        path.lstat()
    except FileNotFoundError:
        return "default", None
    except OSError:
        return "invalid", None
    config = history.read_json(path, limit=256, private=True)
    if type(config.get("version")) is not int or config["version"] != 1:
        return "invalid", None
    if config.get("enabled") is False:
        return "off", None
    token = config.get("generation")
    if config.get("enabled", True) is True and isinstance(token, str) and re.fullmatch("[a-f0-9]{32}", token):
        return "on", token
    return "invalid", None


def generation(state):
    return _preference(state)[1]


def search_check_enabled(state):
    """Read the managed preference without creating a session or touching cookies."""
    mode, _ = _preference(state)
    return mode == "on" or (mode == "default" and os.environ.get("GIP_COMPAT_DEFAULT") == "1")


@contextmanager
def _exclusive(state):
    # Serialize a disable/clear with the worker's final write, never with HTTP I/O.
    if state.is_symlink():
        raise OSError("拒绝链接目录")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not hasattr(os, "O_DIRECTORY"):
        yield
        return
    import fcntl
    fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _enable(state):
    import gip_cookies
    if not gip_cookies.clear(state):
        raise OSError("旧偏好文件异常")
    token = secrets.token_hex(16)
    history.save_json(state / SETTING, {"version": 1, "generation": token}, durable=True)
    return token


def worker_generation(state, log):
    """Create a key only at the first managed round, serialized with on/off."""
    try:
        mode, token = _preference(state)
        if mode == "default" and os.environ.get("GIP_COMPAT_DEFAULT") == "1":
            with _exclusive(state):
                mode, token = _preference(state)
                if mode == "default":
                    return _enable(state)
        if mode != "invalid":
            return token
    except OSError:
        pass
    log("WARN", "无法安全读取或初始化上游兼容设置，本轮使用标准 HTTP。请检查 gip compat。")
    return None


def describe(state):
    mode, _ = _preference(state)
    print({"default": "上游兼容模式已开启（默认，增强版常规 HTTP）。",
           "on": "上游兼容模式已开启（增强版常规 HTTP）。",
           "off": "上游兼容模式已关闭（标准 HTTP）。",
           "invalid": "上游兼容设置异常，已回退至标准 HTTP，请检查设置文件和权限。"}[mode])


def update_notice(state):
    if _preference(state)[0] != "default":
        return False
    print("隐私提示：本次更新后上游兼容模式将默认开启。旧版未设置和已关闭无法区分。", flush=True)
    print(NOTICE, flush=True)
    print("如需保留标准 HTTP，请先停止任务再更新，更新后执行 gip compat off，再按需恢复。", flush=True)
    return True


def configure(state, mode):
    import gip_cookies

    if mode is None:
        describe(state)
        print(NOTICE)
        print("开启用 gip compat on，关闭并清理兼容 Cookie 用 gip compat off。")
        return
    if mode not in ("on", "off"):
        raise SystemExit("用法：gip compat [on|off]")
    try:
        with _exclusive(state):
            path = state / SETTING
            if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
                raise OSError("设置文件异常")
            if mode == "off":
                # Missing means the default. Persist a negative choice before
                # clearing the jar so an interrupted cleanup cannot re-enable it.
                history.save_json(path, {"version": 1, "enabled": False}, durable=True)
                if not gip_cookies.clear(state):
                    raise SystemExit("兼容模式已关闭，但偏好文件未能安全清理，请检查文件权限。")
            elif not generation(state):
                _enable(state)
    except OSError:
        raise SystemExit("无法安全修改上游兼容设置，请检查运行目录或文件权限。") from None
    describe(state)
    if mode == "on":
        print(NOTICE)
    else:
        print("兼容 Cookie 已清理。")
    print("从下一轮常规请求生效，当前轮次、原计划、坐标授权和地区判据不变。")


def _params(text):
    if len(text) > 4096 or re.search(r"%(?![0-9a-fA-F]{2})", text):
        return None
    try:
        pairs = parse_qsl(text, keep_blank_values=True, strict_parsing=True, errors="strict", max_num_fields=10)
    except (ValueError, UnicodeError):
        return None
    if len(pairs) != len(dict(pairs)) or any(not k.isprintable() or not v.isprintable() for k, v in pairs):
        return None
    return dict(pairs)


_SENSITIVE = frozenset({
    "authuser", "account", "accounts", "login", "signin", "logout", "session", "sid",
    "token", "access_token", "code", "oauth", "state", "password", "pass", "key",
    "continue", "next", "return", "returnto", "return_to", "returnurl", "redirect",
    "redirect_uri", "redirect_url", "redirecturl", "dest", "destination", "target",
    "link", "url", "u", "uri", "goto", "callback", "followup", "service", "consent",
    "captcha", "sorry", "challenge", "flowname", "flowentry", "uule", "location",
})


def _search_fields(before, query, *, layer="direct"):
    """Decode exactly one layer. Reject ambiguous targets before interpreting q."""
    if len(query) > 4096 or query.count("&") >= 32:
        return None, "length"
    if re.search(r"%(?![0-9a-fA-F]{2})", query):
        return None, "encoding"
    # A trailing separator or more than ten fields used to invalidate even
    # an otherwise identical search. Keep duplicate and malformed values out.
    normalized = query.rstrip("&")
    change = "format" if normalized != query or query.count("&") >= 10 else None
    try:
        pairs = parse_qsl(normalized, keep_blank_values=True, strict_parsing=True,
                          errors="strict", max_num_fields=32)
    except (ValueError, UnicodeError):
        return None, "encoding"
    if len({k.lower() for k, _ in pairs}) != len(pairs):
        return None, "duplicate"
    after = dict(pairs)
    wrapper = layer == "outer"
    if not after.get("q"):
        return None, "wrapper_missing" if wrapper else "query_missing"
    if not wrapper and after["q"] != before.get("q"):
        return None, "query_changed"
    clean = {"q": after["q"] if wrapper else before["q"]}
    changed = set()
    for key, value in pairs:
        if key == "q":
            continue
        if key in ("hl", "gl"):
            original = before.get(key)
            if not original or value.lower() != original.lower() or not value.isascii():
                if layer == "direct":
                    return None, "locale"
                # A wrapper can localize the intermediary and the embedded
                # search independently. Neither is authority for our region.
                pattern = r"[A-Za-z]{2}" if key == "gl" else r"[A-Za-z]{2,3}(?:[-_][a-zA-Z0-9]{2,8}){0,3}"
                if value and not re.fullmatch(pattern, value):
                    return None, layer + "_invalid_" + key
                changed.add(key)
            if wrapper or not original:
                continue
            clean[key] = original
            if original != value:
                change = change or "locale"
            continue
        if key == "gws_rd" and re.fullmatch(r"(?:cr|ssl)(?:,(?:cr|ssl))?", value):
            clean[key] = value
            continue
        if key in ("ei", "ved") and re.fullmatch(r"[a-zA-Z0-9_=-]{1,256}", value):
            continue
        # Drop inert metadata even if a new name is introduced. Never replay
        # an arbitrary key, nested URL, account directive or opaque token.
        if key.lower() in _SENSITIVE:
            return None, "navigation"
        if (key.lower() in ("q", "hl", "gl", "gws_rd") and key != "gws_rd"
                or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", key)
                or not re.fullmatch(r"[A-Za-z0-9_.=,~-]{0,512}", value)):
            return None, "parameter"
        change = "flags" if key == "gws_rd" and change != "extra" else "extra"
    if changed:
        change = layer + "_" + ("both" if len(changed) == 2 else changed.pop())
    return clean, change


def _wrapped_search(before, query):
    """Unwrap only HK /url?q=<absolute HTTPS HK /search>. Never request the wrapper."""
    outer, reason = _search_fields(before, query, layer="outer")
    if outer is None:
        return None, "wrapper_blocked" if gip_http.restricted_wrapper(query) else reason
    value = outer["q"]
    # urlsplit can silently strip some control characters. Check before parsing.
    if (not value.isprintable() or value != value.strip()
            or "\\" in value or "#" in value):
        return None, "wrapper_invalid"
    try:
        inner = urlsplit(value)
    except ValueError:
        return None, "wrapper_invalid"
    if inner.scheme != "https" or not inner.netloc:
        return None, "wrapper_https"
    if ((inner.hostname or "").rstrip(".") in gip_http.CONSENT_HOSTS
            or (inner.hostname in SEARCH_HOSTS and inner.path.startswith("/sorry"))):
        return None, "wrapper_blocked"
    if inner.hostname not in gip_http.HK_HOSTS:
        return None, "wrapper_host"
    if inner.netloc.lower() not in (inner.hostname, inner.hostname + ":443"):
        return None, "wrapper_invalid"
    if inner.path == "/url":
        return None, "wrapper_nested"
    if inner.path != "/search":
        return None, "wrapper_path"
    return inner, reason if reason and reason.startswith("outer_") else None


def search_redirect(initial, current, headers):
    """Return (approved step, adjustment) or (None, fixed refusal category)."""
    value = gip_http.location(headers)
    if not isinstance(value, str) or not value.strip():
        return None, "location"
    if len(value) > 4608:
        return None, "length"
    if "#" in value:
        return None, "fragment"
    destination = gip_http.resolve(current, value)
    if not destination:
        return None, "invalid"
    src, dst = urlsplit(initial), urlsplit(destination)
    if src.scheme != "https" or dst.scheme != "https":
        return None, "https"
    if src.netloc.lower() not in ("www.google.com", "www.google.com:443") or dst.hostname not in SEARCH_HOSTS:
        return None, "host"
    if dst.netloc.lower() not in (dst.hostname, dst.hostname + ":443"):
        return None, "port"
    if src.path != "/search":
        return None, "path"
    if dst.path in ("", "/"):
        return ("https://" + dst.hostname + "/", True), None
    before = _params(src.query)
    if not before or not before.get("q"):
        return None, "encoding"
    wrapped = gip_http.is_hk_wrapper(dst)
    outer_adjustment = None
    if wrapped:
        dst, outer_adjustment = _wrapped_search(before, dst.query)
        if dst is None:
            return None, outer_adjustment
    elif dst.path != "/search":
        return None, "path"
    # The keyword always has to match. Never forward a supplied locale,
    # and never add a field absent from the inner search.
    fields, code = _search_fields(before, dst.query, layer="inner" if wrapped else "direct")
    if fields is None:
        return None, code
    if outer_adjustment:
        code = "both_layers" if code and code.startswith("inner_") else outer_adjustment
    return ("https://" + dst.hostname + "/search?" + urlencode(fields), False), code


def ordinary_language_variant(initial, current, headers):
    """Classify a refused follow-up only. Never issue an extra request.

    A regional site can expand a language tag (en to en-US) or shorten
    it. Require the same HTTPS host, search path, term and local country.
    Revalidate all fields since the strict pass stopped at the first mismatch.
    """
    target = gip_http.resolve(current, gip_http.location(headers))
    if not target:
        return False
    previous, dst = urlsplit(current), urlsplit(target)
    if (previous.hostname not in gip_http.HK_HOSTS or previous.scheme != "https"
            or dst.scheme != "https" or dst.hostname != previous.hostname
            or dst.netloc.lower() not in (dst.hostname, dst.hostname + ":443")
            or previous.path != "/search" or dst.path != "/search" or dst.fragment):
        return False
    before = _params(urlsplit(initial).query)
    if not before or not before.get("q"):
        return False
    country = before.get("gl", "")
    language = before.get("hl", "")
    if not re.fullmatch("[A-Za-z]{2}", country):
        return False
    base, sep, suffix = language.partition("-")
    if not re.fullmatch("[A-Za-z]{2,3}", base) or (sep and suffix.lower() != country.lower()):
        return False
    alternate = base if sep else base + "-" + country
    fields, _ = _search_fields(dict(before, hl=alternate), dst.query)
    return fields is not None and fields.get("hl") == alternate


def follow_target(kind, initial, current, headers):
    """Rebuild approved HTTPS destinations. Do not fetch arbitrary Location strings."""
    if kind == "search":
        return search_redirect(initial, current, headers)[0]
    value = gip_http.location(headers)
    if not isinstance(value, str) or len(value) > 4608 or "#" in value:
        return None
    destination = gip_http.resolve(current, value)
    if not destination:
        return None
    src, prev, dst = map(urlsplit, (initial, current, destination))
    if (dst.scheme != "https" or src.scheme != "https" or not dst.hostname
            or dst.netloc.lower() not in (dst.hostname, dst.hostname + ":443")):
        return None
    if kind in ("maps", "eco", "netprobe"):
        # No cross-site coordinates or paths derived from an untrusted response.
        if src.hostname != dst.hostname or prev.hostname != dst.hostname or src.path != dst.path:
            return None
    else:
        return None  # news has a separate, stricter edition validator
    before, after = _params(src.query), _params(dst.query)
    if before is None or after is None:
        return None
    # Non-search actions retain the stricter same-site parameter policy.
    clean = {}
    for key, v in after.items():
        if key in ("q", "hl", "gl") and before.get(key) == v:
            clean[key] = v
        elif key == "gws_rd" and re.fullmatch(r"(?:cr|ssl)(?:,(?:cr|ssl))?", v):
            clean[key] = v
        elif key in ("ei", "ved") and re.fullmatch(r"[a-zA-Z0-9_=-]{1,256}", v):
            continue
        else:
            return None
    query = urlencode(clean)
    return "https://" + dst.hostname + dst.path + ("?" + query if query else ""), False


class Profile:
    """Select the same upstream HTTP defaults without opening any persistent session."""
    def __init__(self, ip):
        import reanchor_upstream as upstream
        profile = upstream.pick_persona(upstream.persona_pool_for_ip(ip))
        _, self.name, self.preset, self.ua, self.platform = profile


class Session(Profile):
    """Reuse only the original preset and location helpers, never its cookie files or transport."""
    def __init__(self, state, token, ip, region, args):
        import reanchor_upstream as upstream
        import gip_cookies

        self.state, self.token = state, token
        super().__init__(ip)
        share = bool(getattr(args, "share_coordinates", False))
        parts = [token, args.exit_id, args.ip_version, args.route, region["code"], region["gl"],
                 region["hl"], region.get("location_source"), region.get("expected_country"), share, self.name]
        self.key = hashlib.sha256(json.dumps(parts).encode()).hexdigest()
        self.jars = gip_cookies.load(state, self.key)
        self.origins = {}
        self.point = upstream.home_for_ip(ip, region) if share else None

    def kind(self):
        import reanchor_upstream as upstream
        return upstream.pick_kind(self.platform)

    def map_region(self, region):
        if not self.point:
            return region
        import reanchor_upstream as upstream
        lat, lon = (upstream.jitter_coord(v, 1) for v in self.point)
        return dict(region, lat=max(-90, min(90, lat)), lon=max(-180, min(180, lon)))

    def save(self):
        import gip_cookies
        try:
            with _exclusive(self.state):
                if generation(self.state) != self.token:
                    return True  # Disabled, or disabled and enabled again, during this run.
                return gip_cookies.save(self.state, self.key, self.jars)
        except OSError:
            return False
