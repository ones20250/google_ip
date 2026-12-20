"""Bounded HTTP observations. Never persist Location, cookies or request URLs."""
import re
from urllib.parse import urljoin, urlsplit

REDIRECTS = (301, 302, 303, 307, 308)
CONSENT_HOSTS = ("consent.google.com", "consent.youtube.com")
MAX_EVENTS = 32
KINDS = {"search": "搜索", "maps": "地图", "news": "新闻", "eco": "其他", "netprobe": "连通检查"}
_HOSTS = frozenset((*CONSENT_HOSTS, "accounts.google.com", "google.com", "www.google.com",
                    "news.google.com", "music.youtube.com", "www.youtube.com", "about.google",
                    "safety.google", "support.google.com", "connectivitycheck.gstatic.com"))
_REGIONAL = re.compile(r"(?:(?:www|news)\.)?google\.(?:(?:co|com)\.)?[a-z]{2}")
_REASONS = {
    "regional": "区域域名，不能判定国家", "same_path": "同源同路径", "same_origin": "同源换路径",
    "consent": "同意页", "sorry": "访问限制页", "login": "登录页", "other_google": "其他已知主机",
    "external": "其他目标已隐藏", "missing": "缺少 Location", "invalid": "目标格式异常",
    "downgrade": "目标为非加密 HTTP",
}


def location(headers):
    return next((v for k, v in (headers or {}).items() if k.lower() == "location"), None)


def resolve(url, value):
    """Return only a transient URL for checking origin and classifying the response."""
    if (not isinstance(value, str) or not value.strip() or not value.isprintable()
            or "\\" in value or value.strip().startswith("///")):
        return None
    try:
        raw = urlsplit(value.strip())
        if (raw.scheme or value.strip().startswith("//")) and not raw.hostname:
            return None
        target = urljoin(url, value.strip())
        parts = urlsplit(target)
        if (parts.scheme in ("http", "https") and parts.hostname and parts.username is None
                and parts.port != 0 and not any(c.isspace() for c in parts.netloc)):
            return target
    except ValueError:
        pass
    return None


def _safe_host(host):
    return isinstance(host, str) and (host in _HOSTS or bool(_REGIONAL.fullmatch(host)))


def redirect_info(url, headers):
    value = location(headers)
    if not value:
        return {"reason": "missing"}
    target = resolve(url, value)
    if not target:
        return {"reason": "invalid"}
    src, dst = urlsplit(url), urlsplit(target)
    host = dst.hostname.rstrip(".")
    info = {}
    if _safe_host(host) and dst.port in (None, 443 if dst.scheme == "https" else 80):
        info["host"] = host
    if host in CONSENT_HOSTS:
        reason = "consent"
    elif dst.path.startswith("/sorry"):
        reason = "sorry"
    elif dst.scheme != "https":
        reason = "downgrade"
    elif "host" not in info:
        reason = "external"
    elif host == "accounts.google.com":
        reason = "login"
    elif _REGIONAL.fullmatch(host) and host != src.hostname:
        reason = "regional"
    elif host != src.hostname or src.scheme != dst.scheme or (src.port or 443) != (dst.port or 443):
        reason = "other_google"
    else:
        reason = "same_path" if src.path == dst.path else "same_origin"
        if (host == "news.google.com" and re.search(r"(?:^|&)ceid=", dst.query)
                and not re.search(r"(?:^|&)ceid=", src.query)):
            info["ceid_added"] = True
    return dict(info, reason=reason)


def redirect_label(info):
    # History can come from a different version or a restored file.
    if not isinstance(info, dict):
        return "未记录跳转目标"
    host, reason = info.get("host"), info.get("reason")
    label = _REASONS.get(reason) if isinstance(reason, str) else None
    if not label:
        return "跳转类型未知"
    if host == "news.google.com" and info.get("ceid_added") is True:
        label += "，新增 ceid 参数"
    return f"{host}（{label}）" if _safe_host(host) else label


def event(kind, url, status, headers, blocked):
    if blocked:
        code = "blocked"
    elif 200 <= status < 300:
        code = "ok"
    else:
        code = "redirect" if status in REDIRECTS else "http_error"
    result = {"kind": kind, "http": status, "result": code}
    if status in REDIRECTS:
        result["redirect"] = redirect_info(url, headers)
    return result


def describe(event):
    status = event.get("http")
    if type(status) is not int or not 100 <= status <= 599:
        return "请求异常"
    label = f"HTTP {status}"
    if status in REDIRECTS:
        label += " → " + redirect_label(event.get("redirect"))
    if event.get("result") == "blocked":
        label += " 受限停止"
    return label
