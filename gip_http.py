"""Bounded HTTP observations. Never persist Location, cookies or request URLs."""
import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

REDIRECTS = (301, 302, 303, 307, 308)
CONSENT_HOSTS = ("consent.google.com", "consent.youtube.com")
MAX_EVENTS = 32
MAX_FOLLOWUPS = 2
HK_HOSTS = ("www.google.com.hk", "google.com.hk")
KINDS = {"search": "搜索", "maps": "地图", "news": "新闻", "eco": "其他", "netprobe": "连通检查"}
_HOSTS = frozenset((*CONSENT_HOSTS, "accounts.google.com", "google.com", "www.google.com",
                    "news.google.com", "music.youtube.com", "www.youtube.com", "about.google",
                    "safety.google", "support.google.com", "connectivitycheck.gstatic.com"))
_REGIONAL = re.compile(r"(?:(?:www|news)\.)?google\.(?:(?:co|com)\.)?[a-z]{2}")
_CEID = re.compile(r"(?:^|&)ceid=")
# All diagnostics are codes from these tables. Do not use URL parts,
# query names, response bodies or exception messages as labels.
STOP_LABELS = {
    "standard": "标准模式", "status": "非 302 跳转", "location": "目标头缺失、为空或不唯一",
    "invalid": "目标格式异常", "length": "地址或参数数量超限", "fragment": "带片段标记",
    "https": "非 HTTPS", "host": "站点未获准", "port": "端口异常", "path": "非搜索或首页路径",
    "query_missing": "缺少搜索词", "query_changed": "搜索词不一致", "duplicate": "参数重复",
    "locale": "语言或国家不一致", "encoding": "查询编码或格式异常",
    "outer_invalid_hl": "中转语言格式异常", "outer_invalid_gl": "中转国家格式异常",
    "inner_invalid_hl": "内层搜索语言格式异常", "inner_invalid_gl": "内层搜索国家格式异常",
    "navigation": "跳转或账号参数", "parameter": "附加参数不合规",
    "loop": "跳转循环", "limit": "达到跟随上限", "landing": "首页核验到此结束",
    "wrapper_missing": "中转缺少目标", "wrapper_invalid": "中转目标格式异常",
    "wrapper_https": "中转目标不是绝对 HTTPS 地址", "wrapper_host": "中转目标站点不符",
    "wrapper_path": "中转目标不是搜索路径", "wrapper_nested": "重复嵌套中转",
    "unknown": "未记录原因",
}
ADJUST_LABELS = {
    "extra": "清除附加参数", "locale": "语言或国家大小写归一",
    "outer_hl": "忽略中转语言", "outer_gl": "忽略中转国家", "outer_both": "忽略中转语言和国家",
    "inner_hl": "搜索沿用原语言", "inner_gl": "搜索沿用原国家",
    "inner_both": "搜索沿用原语言和国家", "both_layers": "忽略中转地区，搜索沿用原设置",
    "format": "查询格式归一", "flags": "跳转标记归一",
}


def _category(event, key, labels):
    code = event.get(key)
    return code if isinstance(code, str) and code in labels else None


def _categories(data, labels, maximum, *, exact=False):
    if (not isinstance(data, dict) or len(data) > len(labels) or type(maximum) is not int
            or any(k not in labels or type(n) is not int or not 0 < n <= maximum
                   for k, n in data.items())):
        return {}
    total = sum(data.values())
    if total > maximum or (exact and total != maximum):
        return {}
    return data


def stop_counts(outcome):
    if not isinstance(outcome, dict):
        return {}
    unresolved, landing = outcome.get("unresolved"), outcome.get("landing_ok", 0)
    if type(unresolved) is not int or type(landing) is not int or not 0 <= landing <= unresolved:
        return {}
    return _categories(outcome.get("stop_reasons"), STOP_LABELS, unresolved - landing, exact=True)


def adjusted_counts(outcome):
    if not isinstance(outcome, dict):
        return {}
    return _categories(outcome.get("adjustments"), ADJUST_LABELS, outcome.get("checked"))


def wrapper_counts(outcome):
    """Old data cannot distinguish /url from a direct HK search redirect."""
    keys = ("wrapper_seen", "wrapper_followed", "wrapper_ok")
    if not isinstance(outcome, dict) or any(
            type(outcome.get(key)) is not int for key in (*keys, "known_target", "checked", "verified")):
        return {}
    seen, followed, ok = (outcome[key] for key in keys)
    if (not 0 <= ok <= followed <= seen <= outcome["known_target"]
            or ok > outcome["verified"] or followed > outcome["checked"]
            or followed - ok > outcome["checked"] - outcome["verified"]):
        return {}
    return {key: outcome[key] for key in keys}


_REASONS = {
    "regional": "区域域名，不能判定国家", "same_path": "同源同路径", "same_origin": "同源换路径",
    "consent": "同意页", "sorry": "访问限制页", "login": "登录页", "other_google": "其他已知主机",
    "external": "其他目标已隐藏", "missing": "缺少 Location", "invalid": "目标格式异常",
    "downgrade": "目标为非加密 HTTP",
}


def location(headers):
    values = [v for k, v in (headers or {}).items() if k.lower() == "location"]
    return values[0] if len(values) == 1 else None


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
        if host == "news.google.com" and _CEID.search(dst.query) and not _CEID.search(src.query):
            info["ceid_added"] = True
    return dict(info, reason=reason)


def is_hk(info):
    return (isinstance(info, dict) and info.get("reason") == "regional"
            and info.get("host") in HK_HOSTS)


def is_hk_wrapper(parts):
    return (parts.scheme == "https" and parts.hostname in HK_HOSTS and parts.path == "/url"
            and parts.netloc.lower() in (parts.hostname, parts.hostname + ":443"))


def restricted_wrapper(query):
    """Detect a refusal even when unrelated wrapper fields fail validation.

    This parse can only stop requests. Never use these values as destinations.
    """
    if len(query) > 4608:
        return False
    for key, value in parse_qsl(query, keep_blank_values=True):
        if key.lower() != "q":
            continue
        try:
            target = urlsplit(value)
            host = (target.hostname or "").rstrip(".")
        except ValueError:
            continue
        if target.scheme in ("", "https", "http") and (
                host in CONSENT_HOSTS or
                (host in ("www.google.com", "google.com", *HK_HOSTS) and target.path.startswith("/sorry"))):
            return True
    return False


def _news_edition(url, headers, *, observe_only):
    """Check edition identity. Only a complete new edition can be requested."""
    raw = location(headers)
    if not isinstance(raw, str) or len(raw) > 1024 or not raw.isascii() or "#" in raw:
        return None
    target = resolve(url, raw)
    if not target:
        return None
    src, dst = urlsplit(url), urlsplit(target)
    # Require the same explicit field as the first-hop diagnostics. Its value
    # may still use percent encoding, e.g. US%3Aen.
    if not _CEID.search(dst.query):
        return None
    for part in (src, dst):
        if (part.scheme != "https" or part.netloc.lower() not in ("news.google.com", "news.google.com:443")
                or part.path != "/home" or part.fragment):
            return None
    try:
        original, changed = (parse_qsl(part.query, strict_parsing=True, keep_blank_values=True,
                                       max_num_fields=3, errors="strict") for part in (src, dst))
    except ValueError:
        return None
    before, after = dict(original), dict(changed)
    # A repeated 302 can echo an edition we already checked. An observed
    # edition may omit hl/gl. Neither case grants permission to follow it.
    required = {"hl", "gl"}
    fields = required | {"ceid"}
    if (len(original) != len(before) or len(changed) != len(after)
            or not required <= before.keys() <= fields or not {"ceid"} <= after.keys() <= fields
            or (not observe_only and (before.keys() != required or after.keys() != fields))):
        return None
    gl, hl = before["gl"], before["hl"]
    if not re.fullmatch("[A-Z]{2}", gl) or not re.fullmatch(r"[a-zA-Z]{2,3}(?:-[A-Za-z0-9]{2,4}){0,2}", hl):
        return None
    language = hl.split("-")[0].lower()
    # An unqualified en may be expanded to en-US, never to another region.
    valid = {hl.lower()}
    if "-" not in hl:
        valid.add(f"{language}-{gl.lower()}")
    edition = f"{gl}:{language}"
    if (after.get("gl", gl) != gl or after.get("hl", hl).lower() not in valid
            or after["ceid"] != edition or before.get("ceid", edition) != edition):
        return None
    return after


def news_target(url, headers):
    """Accept only an observed edition matching this /home request. Rebuild locally."""
    edition = _news_edition(url, headers, observe_only=False)
    if not edition:
        return None
    params = {key: edition[key] for key in ("hl", "gl", "ceid")}
    return "https://news.google.com/home?" + urlencode(params, safe=":")


def _ordinary_redirect(kind, url, headers, info):
    """This classification only decides whether independent probes can continue."""
    if kind == "news" and info["reason"] == "same_path":
        return _news_edition(url, headers, observe_only=True) is not None
    if kind != "search" or not is_hk(info):
        return False
    target = resolve(url, location(headers))
    if not target:
        return False
    dst = urlsplit(target)
    host = info["host"]
    return (dst.scheme == "https" and dst.netloc.lower() in (host, host + ":443")
            and dst.path in ("", "/", "/search") and not dst.fragment)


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
        if kind == "search" and result["redirect"].get("host") in HK_HOSTS:
            target = resolve(url, location(headers))
            parts = urlsplit(target) if target else None
            if parts and is_hk_wrapper(parts):
                if status == 302:
                    result["hk_wrapper"] = True
                if not blocked and restricted_wrapper(parts.query):
                    result["result"] = "blocked"
        if status == 302 and result["result"] == "redirect" and _ordinary_redirect(kind, url, headers, result["redirect"]):
            result["ordinary_302"] = True
    return result


_BLOCK_LABELS = {"consent": "同意页", "captcha": "验证码", "denied": "访问限制"}


def describe(event):
    status = event.get("http")
    if type(status) is not int or not 100 <= status <= 599:
        return "请求异常"
    label = f"HTTP {status}"
    if status in REDIRECTS:
        label += " → " + redirect_label(event.get("redirect"))
        if event.get("hk_wrapper") is True:
            label += " [香港站 /url]"
    if event.get("result") == "blocked":
        label += " 受限停止"
        reason = _category(event, "block_reason", _BLOCK_LABELS)
        if reason:
            label += "（" + _BLOCK_LABELS[reason] + "）"
    return label


def _chain(item):
    """Bound historical data as well as live observations."""
    path = [item]
    for _ in range(MAX_FOLLOWUPS):
        if path[-1].get("result") == "blocked" or path[-1].get("landing_only") is True:
            break
        nxt = path[-1].get("followup")
        if not isinstance(nxt, dict):
            break
        path.append(nxt)
    return path


def last_event(item):
    return _chain(item)[-1]


def saw_hk_wrapper(item):
    return any(hop.get("hk_wrapper") is True for hop in _chain(item))


def _cross_followed(item):
    info = item.get("redirect")
    return (item.get("cross_followed") is True
            or isinstance(info, dict) and info.get("reason") in ("regional", "other_google"))


def describe_action(item):
    path = _chain(item)
    label = describe(item)
    for current, nxt in zip(path, path[1:]):
        if nxt.get("landing_only") is True:
            step = "独立核验首页（不计搜索成功）"
        elif item.get("kind") == "news":
            step = "同站校验"
        else:
            step = "跨站跟随" if _cross_followed(current) else "同站跟随"
            adjustment = _category(current, "adjustment", ADJUST_LABELS)
            if adjustment:
                step += "（" + ADJUST_LABELS[adjustment] + "）"
        label += f"，{step} " + describe(nxt)
    if path[-1].get("result") == "redirect":
        label += "，未跟随"
        if item.get("kind") == "search":
            reason = _category(path[-1], "stop_reason", STOP_LABELS)
            label += "（" + STOP_LABELS[reason or "unknown"] + "）"
            if path[-1].get("language_variant") is True:
                label += "，同一语言的地区标签变化，按普通 302 记录"
    if item.get("edition_reused") is True:
        label += "（本轮复用已核验的新闻地址）"
    return label


def known_response(item):
    """Exclude connection errors and redirects without a usable target."""
    status = item.get("http")
    if type(status) is not int or not 100 <= status <= 599:
        return False
    if status not in REDIRECTS:
        return True
    info = item.get("redirect")
    reason = info.get("reason") if isinstance(info, dict) else None
    return (isinstance(reason, str) and reason in _REASONS and reason not in ("missing", "invalid")
            and (reason in ("external", "downgrade", "sorry") or _safe_host(info.get("host"))))


_TOTALS = ("final_succeeded", "unresolved", "hk", "ceid", "checked", "verified", "known_target")
_SEARCH_ERRORS = ("cross_origin", "error", "http_error", "blocked")
SEARCH_FOLLOWUPS = ("cross_followed", "landing_only", "landing_ok")


def _search_result(item):
    """Classify the terminal response, giving a refusal precedence over status."""
    result = item.get("result")
    status = item.get("http")
    if type(status) is not int:
        return None
    if result == "error" and status == 0:
        return result
    if not 100 <= status <= 599:
        return None
    if result == "blocked":
        return result
    expected = "ok" if 200 <= status < 300 else "redirect" if status in REDIRECTS else "http_error"
    if result != expected:
        return None
    if result == "redirect":
        info = item.get("redirect")
        if known_response(item) and info.get("reason") in (
                "regional", "other_google", "external", "login", "downgrade"):
            return "cross_origin"
    return result


def search_breakdown(summary, counts, outcome):
    """Recover old counters only if the complete search event list agrees."""
    n, ok = counts["attempted"], counts["succeeded"]
    if outcome is not None and all(type(outcome.get(k)) is int and outcome[k] >= 0 for k in _SEARCH_ERRORS):
        failed = sum(outcome[k] for k in ("error", "http_error", "blocked"))
        if (outcome["cross_origin"] <= min(outcome["unresolved"] - outcome.get("landing_ok", 0),
                                           outcome["known_target"])
                and failed + outcome["unresolved"] == n - outcome["final_succeeded"]):
            return {k: outcome[k] for k in (*_SEARCH_ERRORS, "unresolved")}
    events = summary.get("events")
    if not isinstance(events, list):
        return None
    items = [e for e in events[:MAX_EVENTS] if isinstance(e, dict) and e.get("kind") == "search"]
    if len(items) != n or any("followup" in e for e in items):
        return None
    values = [_search_result(e) for e in items]
    if values.count("ok") != ok or any(v not in (*_SEARCH_ERRORS, "ok", "redirect") for v in values):
        return None
    totals = {k: values.count(k) for k in _SEARCH_ERRORS}
    totals["unresolved"] = totals["cross_origin"] + values.count("redirect")
    if outcome is not None and outcome["unresolved"] != totals["unresolved"]:
        return None
    return totals


def count_action(summary, item):
    """Count one logical action regardless of how many responses were observed."""
    kind = item["kind"]
    first_ok = item["result"] == "ok"
    path = _chain(item)
    last = path[-1]
    landing = kind == "search" and len(path) > 1 and last.get("landing_only") is True
    # An actual search follow-up may itself redirect to a homepage. Track
    # that request in both buckets, but never credit homepage 2xx as a search.
    followed = path[:-2] if landing else path[:-1]
    checked = bool(followed)
    done = last["result"] == "ok" and not landing
    counts = summary["kinds"].setdefault(kind, dict(attempted=0, succeeded=0, redirected=0, http_302=0))
    counts["attempted"] += 1
    counts["succeeded"] += int(first_ok)
    counts["redirected"] += int(item["http"] in REDIRECTS)
    counts["http_302"] += int(item["http"] == 302)
    summary["attempted"] += 1
    summary["succeeded"] += int(first_ok)
    summary["final_succeeded"] += int(done)
    # An independent homepage can never complete a search. Only an unblocked
    # 2xx there leaves an otherwise ordinary redirect chain eligible for probes.
    if landing:
        ordinary = last["result"] == "ok" and all(
            hop["result"] == "redirect" and hop["http"] == 302
            and (hop.get("ordinary_302") is True
                 or hop.get("redirect", {}).get("reason") in ("same_path", "same_origin"))
            for hop in path[:-1])
    else:
        ordinary = all(hop.get("ordinary_302") is True for hop in path)
    if ordinary:
        summary["ordinary_302"] = summary.get("ordinary_302", 0) + 1
    totals = summary["outcomes"].setdefault(kind, dict.fromkeys(_TOTALS, 0))
    totals["known_target"] += int(known_response(item))
    totals["final_succeeded"] += int(done)
    pending = (last["result"] == "redirect" or landing and last["result"] == "ok"
               or kind != "search" and last["result"] == "error")
    totals["unresolved"] += int(item["result"] == "redirect" and pending)
    info = item.get("redirect", {})
    totals["hk"] += int(kind == "search" and is_hk(info))
    totals["ceid"] += int(kind == "news" and info.get("ceid_added") is True)
    totals["checked"] += int(checked)
    totals["verified"] += int(checked and done)
    if kind == "search":
        crossed = any(_cross_followed(hop) for hop in followed)
        totals["cross_followed"] = totals.get("cross_followed", 0) + int(crossed)
        # Count an action once, even on a repeated wrapper. The HTTP client
        # requests the verified search, never the intermediary URL itself.
        if any(hop.get("hk_wrapper") is True for hop in path):
            sent = any(hop.get("hk_wrapper") is True for hop in followed)
            totals["wrapper_seen"] = totals.get("wrapper_seen", 0) + 1
            totals["wrapper_followed"] = totals.get("wrapper_followed", 0) + int(sent)
            totals["wrapper_ok"] = totals.get("wrapper_ok", 0) + int(sent and done)
        totals["landing_only"] = totals.get("landing_only", 0) + int(landing)
        totals["landing_ok"] = totals.get("landing_ok", 0) + int(landing and last["result"] == "ok")
        if last["result"] == "redirect":
            reason = _category(last, "stop_reason", STOP_LABELS) or "unknown"
            reasons = totals.setdefault("stop_reasons", {})
            reasons[reason] = reasons.get(reason, 0) + 1
            if checked:
                totals["followed_then_stopped"] = totals.get("followed_then_stopped", 0) + 1
        for hop in followed:
            code = _category(hop, "adjustment", ADJUST_LABELS)
            if code:
                adjustments = totals.setdefault("adjustments", {})
                adjustments[code] = adjustments.get(code, 0) + 1
                break
        result = _search_result(last)
        for key in _SEARCH_ERRORS:
            totals[key] = totals.get(key, 0) + int(result == key)
    if len(summary["events"]) < MAX_EVENTS:
        summary["events"].append(item)


def outcome(summary, kind, counts):
    """Keep malformed or older data out of the new denominators."""
    table = summary.get("outcomes")
    data = table.get(kind) if isinstance(table, dict) else None
    if not isinstance(data, dict) or not all(type(data.get(k)) is int and data[k] >= 0 for k in _TOTALS):
        return None
    n, ok = counts["attempted"], counts["succeeded"]
    redirects = counts.get("redirected")
    if (type(redirects) is not int or not 0 <= redirects <= n - ok
            or not max(ok, data["hk"], data["ceid"]) <= data["known_target"] <= n
            or data["final_succeeded"] != ok + data["verified"]
            or data["verified"] > data["checked"] or data["checked"] > min(redirects, data["known_target"])
            or kind == "news" and data["checked"] > min(1, data["ceid"])
            or data["unresolved"] + data["verified"] > redirects
            or data["hk"] > (redirects if kind == "search" else 0)
            or data["ceid"] > (redirects if kind == "news" else 0)):
        return None
    if kind == "search" and (data["checked"] or any(key in data for key in SEARCH_FOLLOWUPS)):
        if (not all(type(data.get(k)) is int and data[k] >= 0 for k in SEARCH_FOLLOWUPS)
                or data["cross_followed"] > data["checked"]
                or data["landing_only"] + data["verified"] > min(redirects, data["known_target"])
                or data["landing_ok"] > min(data["landing_only"], data["unresolved"])):
            return None
    return data
