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
SEARCH_HOSTS = ("www.google.com", "www.google.com.hk", "google.com.hk")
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


def follow_target(kind, initial, current, headers):
    """Rebuild approved HTTPS destinations. Do not fetch arbitrary Location strings."""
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
    if kind == "search":
        if src.hostname != "www.google.com" or src.path != "/search" or dst.hostname not in SEARCH_HOSTS:
            return None
        if dst.path in ("", "/"):
            # A homepage is not a search result. Discard the entire query.
            return "https://" + dst.hostname + "/", True
        if dst.path != "/search":
            return None
    elif kind in ("maps", "eco", "netprobe"):
        # No cross-site coordinates or paths derived from an untrusted response.
        if src.hostname != dst.hostname or prev.hostname != dst.hostname or src.path != dst.path:
            return None
    else:
        return None  # news has a separate, stricter edition validator
    before, after = _params(src.query), _params(dst.query)
    if before is None or after is None:
        return None
    if kind == "search" and (not before.get("q") or after.get("q") != before["q"]):
        return None
    # Preserve the literal search and locale. Never forward new navigation
    # targets, account parameters, tracking tokens or nested URLs.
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


class Session:
    """Reuse only the original preset and location helpers, never its cookie files or transport."""
    def __init__(self, state, token, ip, region, args):
        import reanchor_upstream as upstream
        import gip_cookies

        self.state, self.token = state, token
        profile = upstream.pick_persona(upstream.persona_pool_for_ip(ip))
        _, self.name, self.preset, self.ua, self.platform = profile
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
