"""Local, bounded diagnostics. No network access or browser dependencies."""
from collections import Counter
import json
import os
import stat
import tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path

import gip_http
import gip_observations
import gip_windows

HISTORY = "probe_history.jsonl"
FAILURES = "dual_failures.jsonl"
HEALTH = "health.json"
HISTORY_LIMIT = 8 * 1024 * 1024
LOG_LIMIT = 2 * 1024 * 1024
REDIRECT_LIMIT = 3
EXIT_CHECKS = ("primary", "retry", "backup", "unreachable", "rejected")
EXIT_ERRORS = ("dns", "connect", "timeout")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_json(path, *, limit=1024 * 1024, private=False):
    try:
        if path.is_symlink() or not path.is_file():
            return {}
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as handle:
            info = os.fstat(handle.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit
                    or (hasattr(os, "getuid") and (info.st_uid != os.getuid()
                                                  or (private and info.st_mode & 0o077)))):
                return {}
            raw = handle.read(limit + 1)
            if len(raw) > limit:
                return {}
            value = json.loads(raw)
        if isinstance(value, dict):
            return value
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def save_json(path, data, *, durable=False):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    file = tempfile.NamedTemporaryFile(dir=path.parent, delete=False, encoding="utf-8", mode="w")
    tmp = Path(file.name)
    durable = (durable or (path.name == HEALTH and "dual" in data)) and hasattr(os, "O_DIRECTORY")
    try:
        with file:
            json.dump(data, file, ensure_ascii=False)
            if durable:
                file.flush()
                os.fsync(file.fileno())
        tmp.replace(path)
        if durable:
            # Persist the name replacement, too, for boot state and privacy choices.
            folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
    finally:
        tmp.unlink(missing_ok=True)


def rotate(path, limit=LOG_LIMIT):
    if path.is_symlink():
        raise OSError("拒绝写入链接")
    if path.is_file() and path.stat().st_size >= limit:
        path.replace(path.with_name(path.name + ".1"))


def append_record(state, record):
    _append(state / HISTORY, record, HISTORY_LIMIT)


def append_failure(state, record):
    # A failed action-only round must never enter the region or maintenance data.
    _append(state / FAILURES, record, LOG_LIMIT)


def _append(path, record, limit):
    line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
    rotate(path, limit)
    flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags, 0o600), "a+b") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or (hasattr(os, "getuid") and info.st_uid != os.getuid())):
            raise OSError("历史文件归属或类型异常")
        # A power loss can leave even a partial UTF-8 character at the end.
        # Preserve that line as a streak break without losing the new sample.
        if stream.seek(0, os.SEEK_END):
            stream.seek(-1, os.SEEK_END)
            if stream.read(1) != b"\n":
                line = b"\n" + line
        stream.write(line)


def records(state):
    """Read a previous segment first. A malformed line breaks a success streak."""
    yield from _records(state, HISTORY)


def dual_records(state):
    yield from records(state)
    for row, stamp in _records(state, FAILURES):
        if stamp and row.get("session") == "failed" and row.get("route") == "dual":
            yield row, stamp


def _records(state, filename):
    for name in (filename + ".1", filename):
        path = state / name
        if path.is_symlink() or not path.is_file():
            continue
        try:
            with path.open(encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    try:
                        value = json.loads(line)
                        stamp = datetime.fromisoformat(value["ts"])
                        if stamp.tzinfo is None:
                            raise ValueError
                        yield value, stamp.astimezone(timezone.utc)
                    except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
                        yield {}, None
        except OSError:
            yield {}, None


def read_health(state):
    data = read_json(state / HEALTH, limit=8192, private=True)
    if "dual" not in data:
        return data
    routes = data["dual"]
    if not isinstance(routes, dict) or set(routes) - {"4", "6"}:
        return {}
    for row in routes.values():
        if not isinstance(row, dict) or set(row) - {
                "phase", "reason", "verdict", "attempt", "evidence", "failures", "partials", "redirects_only",
                "exit_check", "exit_error"}:
            return {}
        if ("exit_check" in row and row["exit_check"] not in EXIT_CHECKS
                or "exit_error" in row and row["exit_error"] not in EXIT_ERRORS):
            return {}
        if row.get("phase") not in ("开始", "完成", "部分完成", "降频跳过", "资源等待", "失败",
                                    "已停止", "线路未通", "未取得结果", "跳转暂缓"):
            return {}
        counters = ("failures", "partials", "redirects_only")
        if any(type(row.get(k, 0)) is not int or row.get(k, 0) < 0 for k in counters):
            return {}
        if any(not isinstance(v, str) or not v.isprintable() or len(v) > 100
               for k, v in row.items() if k not in counters):
            return {}
        for key in ("attempt", "evidence"):
            if key in row:
                try:
                    if datetime.fromisoformat(row[key]).tzinfo is None:
                        return {}
                except ValueError:
                    return {}
    return data


def begin_job(state, dual):
    path = state / HEALTH
    if dual:
        save_json(path, {"dual": {}})
    elif "dual" in read_json(path):
        path.unlink(missing_ok=True)


def exit_check(state, family, check, error=""):
    """Attach only bounded, non-identifying labels to the current dual-stack attempt."""
    if family not in ("4", "6") or check not in EXIT_CHECKS or error not in ("", *EXIT_ERRORS):
        return
    data = read_health(state)
    row = data.get("dual", {}).get(family)
    if not row or row.get("phase") != "开始":
        return
    row["exit_check"] = check
    if error:
        row["exit_error"] = error
    else:
        row.pop("exit_error", None)
    try:
        save_json(state / HEALTH, data)
    except OSError:
        pass  # Optional diagnostics cannot decide whether a worker may run.


def health(state, phase, *, reason="", verdict="", evidence=False, family=None, redirect_only=False):
    path = state / HEALTH
    data = read_health(state)
    if family is None and os.environ.get("REANCHOR_MANAGED") == "1":
        family = os.environ.get("GIP_DUAL_FAMILY")
    routes = data.get("dual")
    routes = routes if isinstance(routes, dict) else {}
    dual = family in ("4", "6")
    old = routes.get(family) if dual else data if "dual" not in data else {}
    if not isinstance(old, dict):
        old = {}
    stamp = now()
    if phase in ("开始", "资源等待"):
        old.update(attempt=stamp, reason="", verdict="")
    if phase in ("开始", "资源等待", "跳转暂缓"):
        old.pop("exit_check", None)
        old.pop("exit_error", None)
    if evidence:
        old["evidence"] = stamp
    if phase in ("失败", "线路未通"):
        count = old.get("failures")
        old["failures"] = (count if isinstance(count, int) else 0) + 1
    elif phase in ("完成", "部分完成", "降频跳过"):
        old["failures"] = 0
    if phase == "部分完成":
        count = old.get("partials")
        old["partials"] = (count if type(count) is int else 0) + 1
    elif phase not in ("开始", "资源等待", "跳转暂缓"):
        old.pop("partials", None)
    if dual and redirect_only and phase == "部分完成" and verdict not in ("OK", "ALIGNED"):
        old["redirects_only"] = old.get("redirects_only", 0) + 1
    elif phase not in ("开始", "资源等待", "跳转暂缓"):
        old.pop("redirects_only", None)
    old.update(phase=phase, reason=reason, verdict=verdict)
    if dual:
        routes[family] = old
        save_json(path, {"dual": routes})
    else:
        save_json(path, old)


def cooldown_due(row):
    # A skipped slot consumes the pause. The next real observation re-evaluates it.
    count = row.get("redirects_only", 0)
    return row.get("phase") == "部分完成" and type(count) is int and count >= REDIRECT_LIMIT


def end_turn(state, family, code):
    """A killed child may leave only the supervisor's initial attempt marker."""
    routes = read_health(state).get("dual")
    row = routes.get(family) if isinstance(routes, dict) else None
    if isinstance(row, dict) and row.get("phase") != "开始":
        return
    if code is None:
        health(state, "已停止", reason="本轮中断", family=family)
    elif code == 75:
        health(state, "线路未通", reason="初次出口连接失败", family=family)
    elif code == 0:
        health(state, "未取得结果", reason="缺少本轮状态", family=family)
    else:
        health(state, "失败", reason=f"运行退出码 {code}", family=family)


def _text(value):
    return "".join(c for c in value[:90] if c.isprintable()) if isinstance(value, str) and value else "-"


def show_health(state, *, idle=False, info=None):
    if info is None:
        info = read_health(state)
    if not info:
        return
    routes = info.get("dual")
    if isinstance(routes, dict):
        for family in ("4", "6"):
            row = routes.get(family)
            if isinstance(row, dict):
                _show_one("IPv" + family, row, idle)
            else:
                print("IPv" + family, "本次计划尚无记录")
        return
    _show_one("增强版", info, idle)


def _show_one(label, info, idle):
    phase = info.get("phase")
    if idle and phase in ("开始", "资源等待"):
        phase = "已停止，未完成本轮"
    print(label + "最近尝试", _text(info.get("attempt")), _text(phase),
          _text(info.get("verdict")), _text(info.get("reason")))
    count = info.get("failures", 0)
    partials = info.get("partials")
    print("最近取得地区读数", _text(info.get("evidence")), "整轮连续失败", count if type(count) is int else "-",
          f"连续部分完成 {partials}" if type(partials) is int else "")
    if info.get("exit_check") in ("retry", "backup"):
        print("  出口首查无响应，" + ("同族备用地址恢复" if info["exit_check"] == "backup" else "原站重试恢复"))
    if type(info.get("redirects_only")) is int and info["redirects_only"] > 0:
        print(f"  连续仅普通跳转且地区未达标或待确认 {info['redirects_only']} 轮",
              "下次轮到该线路时暂缓一次" if cooldown_due(info) else "")


MAX_GAP = timedelta(hours=12)
MAINTAIN_SPAN = timedelta(hours=72)
MAINTAIN_MIN_OK_RECORDS = 6


def maintenance_ready(count, start, last):
    return (count >= MAINTAIN_MIN_OK_RECORDS and start is not None and last is not None
            and last - start >= MAINTAIN_SPAN)


class MaintenanceStreak:
    """One route's measured samples. Shared by the scheduler and offline display."""

    def __init__(self, region, target, family, exit_id, route, *, automatic):
        self.key = region, target, family, exit_id, route
        self.target = target
        self.automatic = automatic
        self.start = self.last = self.sample = None
        self.count = 0
        self.broken = False

    def observe(self, row, stamp):
        if stamp is None:
            self.last = self.start = None
            self.count = 0
            self.broken = True
            return
        if (row.get("region"), row.get("target"), row.get("ip_version"), row.get("exit_id"),
                row.get("route", "unknown")) != self.key:
            return
        if self.automatic and "expected_country" not in row:
            return
        value = reading(row)
        if value != self.sample or (self.last is not None and not timedelta(0) <= stamp - self.last <= MAX_GAP):
            self.start, self.count = None, 0
        self.broken = False
        self.sample, self.last = value, stamp
        if consistent(row, self.target):
            self.start = self.start or stamp
            self.count += 1
        else:
            self.start, self.count = None, 0

    def result(self, now):
        if self.start and self.last and timedelta(0) <= now - self.last <= MAX_GAP:
            return self.count, self.start, self.last
        return 0, None, None


def reading(row):
    signals = row.get("signals")
    google = signals.get("google") if isinstance(signals, dict) else None
    source = google.get("source") if isinstance(google, dict) else None
    return row.get("jump"), row.get("yt_premium"), row.get("yt_music"), source or "unknown"


def _country(value):
    return value if isinstance(value, str) and len(value) == 2 and value.isascii() and value.isalpha() else "-"


def google_observation(row):
    """Independent, attributable Google reading. Never infer one from a target or host."""
    signals = row.get("signals")
    item = signals.get("google") if isinstance(signals, dict) else None
    country = _country(row.get("jump"))
    if (not isinstance(item, dict) or not country.isupper() or country in ("XX", "ZZ")
            or item.get("country") != country or row.get("verdict") == "BLOCKED"):
        return None
    source = item.get("source")
    browser = row.get("browser")
    footer = browser.get("footer") if isinstance(browser, dict) else None
    if not isinstance(footer, dict):
        footer = {}
    if (footer.get("source") == "conflict"
            or (footer.get("source") == "ip" and footer.get("country") not in (None, "", country))):
        return None
    if source == "browser_footer_ip":
        home = item.get("homepage")
        if (not isinstance(browser, dict) or browser.get("status") != "ok"
                or footer.get("source") != "ip" or footer.get("country") != country
                or not isinstance(home, dict) or home.get("country")
                or home.get("source") not in ("redirect", "unknown", "error", "http_error")):
            return None
    elif (source not in ("userLocationCountryCode", "footer_ip") or type(item.get("http")) is not int
          or item.get("http") != 200 or "redirect" in item or "homepage" in item):
        return None
    return country, source


def _signals_match(row):
    """Older samples may omit details. Never ignore a contradictory channel."""
    signals = row.get("signals")
    if signals is None:
        return True
    if not isinstance(signals, dict):
        return False
    for channel, field in (("google", "jump"), ("yt_premium", "yt_premium"), ("yt_music", "yt_music")):
        item = signals.get(channel, {})
        country = row.get(field)
        if not isinstance(item, dict) or item.get("country", country) != country:
            return False
        source = item.get("source")
        if source in ("blocked", "conflict") or (country and item.get("http", 200) != 200):
            return False
        if country and source not in (None, ""):
            allowed = (("footer_ip", "userLocationCountryCode", "browser_footer_ip") if channel == "google"
                       else ("INNERTUBE_CONTEXT_GL", "contentRegion"))
            if source not in allowed:
                return False
    return True


def consistent(row, target):
    """A success label alone does not establish three matching country readings."""
    if target == "":
        target = None  # report group keys represent an unset expectation with an empty string
    google, premium, music, _ = reading(row)
    if _country(google) == "-" or not google == premium == music:
        return False
    if row.get("expected_country", target) != target or not _signals_match(row):
        return False
    if not target:
        return row.get("verdict") == "ALIGNED"
    return google == target and row.get("verdict") == "OK"


def _target_result(row):
    if "expected_country" not in row:
        return "旧版记录，未核实固定期望"
    target = _country(row["expected_country"])
    if target == "-":
        return "未设置固定期望，读数一致也不代表达标"
    verdict = row.get("verdict")
    if consistent(row, target):
        return f"{target} 达标"
    google, premium, music, _ = reading(row)
    drift = verdict == "DRIFT" and google == premium == music and _country(google) not in ("-", target)
    locked = (verdict == "CN_LOCKED" and target != "CN" and google == "CN"
              and "CN" in (premium, music) and all(code in ("CN", "", None) for code in (premium, music)))
    if (drift or locked) and _signals_match(row):
        return f"{target} 未达标"
    return f"{target} 无法确定"


def _valid_counts(summary):
    """Reject incomplete or overlapping breakdowns instead of guessing denominators."""
    if not isinstance(summary, dict) or not isinstance(summary.get("kinds"), dict):
        return {}
    kinds = summary["kinds"]
    total = done = 0
    for key, counts in kinds.items():
        if key not in gip_http.KINDS or not isinstance(counts, dict):
            return {}
        ok, tried = counts.get("succeeded"), counts.get("attempted")
        if type(ok) is not int or type(tried) is not int or not 0 <= ok <= tried:
            return {}
        total += tried
        done += ok
    if (any(type(summary.get(key)) is not int for key in ("attempted", "succeeded", "planned"))
            or total > summary["planned"]
            or (total, done) != (summary["attempted"], summary["succeeded"])):
        return {}
    return kinds


def _rate(ok, attempts):
    if not attempts:
        return "未执行"
    return f"{ok}/{attempts}（{ok / attempts:.1%}）"


def _show_signals(row):
    signals = row.get("signals")
    if not isinstance(signals, dict):
        return
    labels = {"unsupported": "页面提示地区不可用，未提供国家", "conflict": "页面证据冲突",
              "unknown": "未找到国家字段", "blocked": "访问受限", "error": "请求异常",
              "skipped": "未执行", "http_error": "HTTP 异常", "redirect": "跳转未取得国家"}
    for key, title in (("google", "Google 首页"), ("yt_premium", "YouTube Premium"),
                       ("yt_music", "YouTube Music")):
        info = signals.get(key)
        if isinstance(info, dict):
            info = info.get("homepage", info)
        if not isinstance(info, dict):
            continue
        source = info.get("source")
        if key == "yt_music":
            scope = gip_observations.music_scope(row)
            if scope:
                print(title, gip_observations.MUSIC[scope])
                if scope in ("service", "ambiguous"):
                    continue
            elif source == "unsupported":
                print(title, "旧版页面提示地区不可用，范围未核实")
                continue
        if not isinstance(source, str) or source not in labels:
            continue
        http = info.get("http")
        detail = gip_http.describe(info) if type(http) is int and 100 <= http <= 599 else ""
        if source == "redirect" and http not in gip_http.REDIRECTS:
            detail = "未记录跳转目标"
        print(title, labels[source], detail)


def _show_requests(row):
    labels = {"done": "已完成", "partial": "部分完成", "blocked": "受限停止",
              "redirect_only": "仅普通 302，已继续核对地区",
              "failed": "失败", "no_keywords": "无可用词库", "probe": "仅探测"}
    session = row.get("session")
    summary = row.get("requests")
    if not isinstance(summary, dict):
        if session == "done":
            print("旧版仅确认至少一次请求成功，完整率未知。")
        elif session == "probe":
            print("常规请求未执行（单次探测）")
        else:
            print("常规请求没有分项统计")
        return
    source = summary.get("source")
    sources = {"trends-live": "在线热搜", "trends+seed": "热搜与种子混合", "seed": "本地种子",
               "none": "无可用词库", "cache": "缓存", "cache-legacy": "旧版混合缓存"}
    if isinstance(source, str) and source in sources and type(summary.get("keywords")) is int:
        print("本轮词库", sources[source], summary["keywords"], "条")
    ok, tried, plan = (summary.get(k) for k in ("succeeded", "attempted", "planned"))
    if not all(type(n) is int for n in (ok, tried, plan)) or not 0 <= ok <= tried <= plan:
        print("常规请求统计无效")
        return
    if isinstance(session, str) and session in labels:
        print("常规请求状态", labels[session])
    if summary.get("compat") is True:
        print("本轮使用上游兼容模式，独立地区探针不使用兼容会话。")
    if not plan:
        print("常规请求未执行")
        return
    print(f"首跳常规请求成功 {_rate(ok, tried)}，计划 {plan}，未受限 HTTP 2xx，含连通检查")
    kinds = _valid_counts(summary)
    if not kinds:
        print("分项统计缺失或无效")
        return
    main = [kinds[key] for key in ("search", "news") if key in kinds]
    print("首跳搜索和新闻合计", _rate(sum(c["succeeded"] for c in main), sum(c["attempted"] for c in main)))
    print("  ".join(f"{label} {_rate(kinds[key]['succeeded'], kinds[key]['attempted'])}"
                    for key, label in gip_http.KINDS.items() if key in kinds))
    results = {k: gip_http.outcome(summary, k, c) for k, c in kinds.items()}
    if all(results.values()):
        final = sum(c["final_succeeded"] for c in results.values())
        pending = sum(c["unresolved"] for c in results.values())
        print("最终确认 2xx", _rate(final, tried), " 未确认的跳转", pending, "次（校验不增加动作分母）")
        for key in ("search", "news"):
            if key not in kinds:
                continue
            c, n = results[key], kinds[key]["attempted"]
            text = f"首跳转至香港域名 {c['hk']} 次" if key == "search" else (
                f"新增 ceid {c['ceid']} 次，同站校验 " +
                (_rate(c["verified"], c["checked"]) if c["checked"] else "未执行"))
            print(f"  {gip_http.KINDS[key]}最终确认 2xx {_rate(c['final_succeeded'], n)}  {text}")
            if key == "search" and (summary.get("compat") is True or c["checked"] or n > c["final_succeeded"]):
                totals = Counter()
                gip_windows.add_requests(summary, key, kinds[key], totals)
                print("    " + gip_windows.search_detail(totals))
        for key in ("maps", "eco", "netprobe"):
            c = results.get(key)
            if c and c["checked"]:
                print(f"  {gip_http.KINDS[key]}跟随后 2xx", _rate(c["verified"], c["checked"]))
    elif "outcomes" in summary:
        print("最终统计不完整，仅显示首跳数据。")
    if "search" in kinds and results.get("search"):
        gip_observations.print_search_rates(summary, kinds["search"]["attempted"], results["search"]["final_succeeded"])
    events = summary.get("events")
    if not isinstance(events, list):
        print("旧记录未保存逐次状态码及跳转目标")
        return
    details = Counter()
    for event in events[:gip_http.MAX_EVENTS]:
        kind = event.get("kind") if isinstance(event, dict) else None
        if isinstance(kind, str) and kind in kinds:
            details[gip_http.KINDS[kind], gip_http.describe_action(event)] += 1
    for (kind, label), count in details.items():
        print(f"  {kind} {label} × {count}")
    if "search" in kinds and results.get("search"):
        for page in gip_observations.pages(summary, kinds["search"]["attempted"], results["search"]["final_succeeded"]):
            gip_observations.print_page_item(page)
    if tried > sum(details.values()):
        print("仅显示已保存的明细，成功率按全部尝试计算")


def _route(row):
    # Before route was recorded, ip_version could be either requested or inferred.
    route = row.get("route")
    return route if route in ("default", "fixed", "dual") else "unknown"


def _route_label(route, family):
    if family == "any":
        return "默认出口"
    label = {"default": "默认出口", "fixed": "指定线路", "dual": "双栈轮换", "unknown": "历史未区分线路"}
    return f"{label[route]} IPv{family}"


def quality(state, *, idle=False):
    """Keep the last run and the last manual observation separate on each route."""
    print("运行质量（本机离线，时间为 UTC）")
    show_health(state, idle=idle)
    samples = {}
    for row, stamp in dual_records(state):
        family = row.get("ip_version")
        if stamp and family in ("4", "6", "any"):
            key = _route(row), family, row.get("session") == "probe"
            if key not in samples or samples[key][0] <= stamp:
                samples[key] = (stamp, row)
    if not samples:
        print("暂无地区采样记录。")
        return
    print("以下为各线路最近写入历史的样本，失败或跳过的轮次请看上方状态。")
    for (route, family, manual), (stamp, row) in sorted(samples.items()):
        print("\n" + _route_label(route, family), "单次探测" if manual else "运行", stamp.isoformat(timespec="seconds"))
        _show_requests(row)
        if row.get("session") == "failed":
            print("常规请求全部失败，未执行地区探测。")
            continue
        codes = [_country(v) for v in reading(row)[:3]]
        print(f"地区读数 {3 - codes.count('-')}/3  Google / YouTube Premium / YouTube Music",
              "/".join(codes))
        print("IP 库估计", _country(row.get("ip_country")), " 页面判定", _text(row.get("verdict")),
              " 页面固定期望", _target_result(row))
        print(gip_observations.comparison(row))
        observation = google_observation(row)
        if observation:
            value, source = observation
            labels = {"userLocationCountryCode": "页面国家字段", "footer_ip": "IP 页脚",
                      "browser_footer_ip": "浏览器 IP 页脚"}
            print("Google 独立读数", value, labels[source])
        else:
            print("Google 独立读数未知。跳转域名、期望国家和手动坐标均不作为地区证据。")
        _show_signals(row)
        country = _country(row.get("ip_country"))
        if country != "-" and codes == [codes[0]] * 3 and codes[0] not in ("-", country):
            print("IP 库估计与三路页面读数不同，请分别核对。")
        browser = row.get("browser")
        if isinstance(browser, dict) and browser:
            footer = browser.get("footer")
            source = footer.get("source") if isinstance(footer, dict) else None
            print("浏览器", _text(browser.get("status")), "页脚来源", _text(source))
        else:
            print("浏览器无核验记录")
    print("请求完成度和页面地区分别统计，无法证明 IP 归属已更改。")


def summary(state):
    """Keep evidence separate by route, expectation and source; never merge legacy auto targets."""
    groups = {}
    recent = {}
    invalid = 0
    for rec, stamp in records(state):
        if not stamp:
            invalid += 1
            recent.clear()
            continue
        source = reading(rec)[-1]
        legacy = "expected_country" not in rec
        target = rec.get("target") if legacy else rec.get("expected_country")
        series = (rec.get("exit_id"), rec.get("ip_version"), target or "", rec.get("location_source", ""),
                  rec.get("region") or "", _route(rec))
        key = (*series, source or "unknown", legacy)
        if not all(isinstance(field, str) for field in key[:-1]) or not key[0]:
            invalid += 1
            recent.clear()
            continue
        group = groups.setdefault(key, dict(first=rec, start=stamp, count=0, last=rec, end=stamp))
        kinds = _valid_counts(rec.get("requests"))
        for kind in ("search", "news"):
            counts = kinds.get(kind)
            if not counts:
                continue
            totals = group.setdefault(kind, Counter())
            gip_windows.add_requests(rec["requests"], kind, counts, totals)
        gap = stamp - group["end"]
        last = group["last"]
        if (recent.get(series) != key or not timedelta(0) <= gap <= MAX_GAP
                or not consistent(rec, target) or not consistent(last, target)
                or any(rec.get(k) != last.get(k) for k in ("jump", "yt_premium", "yt_music", "verdict"))):
            group["start"] = stamp
        recent[series] = key
        group.update(last=rec, end=stamp, count=group["count"] + 1)
    return groups, invalid


def report(state, *, idle=False):
    show_health(state, idle=idle)
    gip_windows.show(state)
    groups, bad = summary(state)
    if bad:
        print("已跳过不完整记录", bad)
    if not groups:
        print("暂无可比较的增强版地区记录。")
        return
    print("本地记录按出口、线路选择、协议族、期望、定位方式、地区和 Google 来源分组，显示最近 10 组。")
    print("地区编号仅用于区分本次报告中的不同定位地区。")
    print("读数顺序为 Google / YouTube Premium / YouTube Music。时间为 UTC。")
    regions = {}
    for key, item in sorted(groups.items(), key=lambda pair: pair[1]["end"], reverse=True)[:10]:
        exit_id, family, target, mode, region, route, source, legacy = key
        # Legacy custom region names may contain coordinates.
        number = regions.setdefault(region, len(regions) + 1) if region else "未记录"
        print("\n出口", _text(exit_id), _route_label(route, _text(family)), "定位方式", _text(mode),
              "地区编号", number,
              "旧版当时目标" if legacy else "固定期望", _text(target) if target else "未设置",
              "Google 来源", _text(source), "共", item["count"], "条")
        for name, row in (("最早", item["first"]), ("最近", item["last"])):
            observed = "/".join(_text(row.get(k)) for k in ("jump", "yt_premium", "yt_music"))
            print(name, _text(row.get("ts")), "IP 库", _text(row.get("ip_country")),
                  observed, _text(row.get("verdict")))
        row = item["last"]
        _show_signals(row)
        for kind in ("search", "news"):
            totals = item.get(kind)
            if totals and totals["attempted"]:
                ratio = _rate(totals["succeeded"], totals["attempted"])
                known = totals["known_302"]
                redirects = f"{totals['302']}/{known}" if known else "无记录"
                final = _rate(totals["final_succeeded"], totals["attempted"])
                print(f"本组{gip_http.KINDS[kind]}成功 {ratio}，HTTP 302 / 有统计的请求 {redirects}（首跳），"
                      f"最终确认 2xx {final}")
                if kind == "search" and (totals["checked"] or totals["landing_only"] or totals["stopped"]):
                    print("  " + gip_windows.search_detail(totals))
        if not legacy:
            print("最近样本的固定期望", _target_result(row))
        if consistent(row, target):
            minutes = int((item["end"] - item["start"]).total_seconds() // 60)
            print("该组相同读数截至最近样本持续", minutes, "分钟（相邻不超过 12 小时）")
        browser = row.get("browser")
        if isinstance(browser, dict) and browser:
            footer = browser.get("footer") or {}
            print("浏览器", _text(browser.get("status")), "页脚来源",
                  _text(footer.get("source") if isinstance(footer, dict) else None),
                  "页脚国家", _text(footer.get("country") if isinstance(footer, dict) else None))
            if browser.get("next_check"):
                print("上次检查", _text(browser.get("last_check")), "下一次最早", _text(browser["next_check"]))
    print("以上为保留期内的页面观察值，不能证明 IP 归属已更改。")
