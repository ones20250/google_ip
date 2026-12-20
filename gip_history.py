"""Local, bounded diagnostics. No network access or browser dependencies."""
import json
import os
import stat
import tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path

HISTORY = "probe_history.jsonl"
HEALTH = "health.json"
HISTORY_LIMIT = 8 * 1024 * 1024
LOG_LIMIT = 2 * 1024 * 1024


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


def save_json(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    file = tempfile.NamedTemporaryFile(dir=path.parent, delete=False, encoding="utf-8", mode="w")
    tmp = Path(file.name)
    try:
        with file:
            json.dump(data, file, ensure_ascii=False)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def rotate(path, limit=LOG_LIMIT):
    if path.is_symlink():
        raise OSError("拒绝写入链接")
    if path.is_file() and path.stat().st_size >= limit:
        path.replace(path.with_name(path.name + ".1"))


def records(state):
    """Read a previous segment first. A malformed line breaks a success streak."""
    for name in (HISTORY + ".1", HISTORY):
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
                        yield value, stamp
                    except (ValueError, TypeError, KeyError, RecursionError):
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
        if not isinstance(row, dict) or set(row) - {"phase", "reason", "verdict", "attempt", "evidence", "failures"}:
            return {}
        if row.get("phase") not in ("开始", "完成", "部分完成", "降频跳过", "资源等待", "失败",
                                    "已停止", "线路未通", "未取得结果"):
            return {}
        if type(row.get("failures", 0)) is not int or row.get("failures", 0) < 0:
            return {}
        if any(not isinstance(v, str) or not v.isprintable() or len(v) > 100
               for k, v in row.items() if k != "failures"):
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


def health(state, phase, *, reason="", verdict="", evidence=False, family=None):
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
    if evidence:
        old["evidence"] = stamp
    if phase in ("失败", "线路未通"):
        count = old.get("failures")
        old["failures"] = (count if isinstance(count, int) else 0) + 1
    elif phase in ("完成", "部分完成", "降频跳过"):
        old["failures"] = 0
    old.update(phase=phase, reason=reason, verdict=verdict)
    if dual:
        routes[family] = old
        save_json(path, {"dual": routes})
    else:
        save_json(path, old)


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


def show_health(state):
    info = read_health(state)
    if not info:
        return
    routes = info.get("dual")
    if isinstance(routes, dict):
        for family in ("4", "6"):
            row = routes.get(family)
            if isinstance(row, dict):
                _show_one("IPv" + family, row)
            else:
                print("IPv" + family, "本次计划尚无记录")
        return
    _show_one("增强版", info)


def _show_one(label, info):
    print(label + "最近尝试", _text(info.get("attempt")), _text(info.get("phase")),
          _text(info.get("verdict")), _text(info.get("reason")))
    count = info.get("failures", 0)
    print("最近取得地区读数", _text(info.get("evidence")), "连续失败", count if type(count) is int else "-")


def reading(row):
    signals = row.get("signals")
    google = signals.get("google") if isinstance(signals, dict) else None
    source = google.get("source") if isinstance(google, dict) else None
    return row.get("jump"), row.get("yt_premium"), row.get("yt_music"), source or "unknown"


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
        key = (rec.get("exit_id"), rec.get("ip_version"), target or "", rec.get("location_source", ""),
               source or "unknown", legacy)
        if not all(isinstance(field, str) for field in key[:-1]) or not key[0]:
            invalid += 1
            recent.clear()
            continue
        group = groups.setdefault(key, dict(first=rec, start=stamp, count=0, last=rec, end=stamp))
        gap = stamp - group["end"]
        last = group["last"]
        if (recent.get(key[:4]) != key or not timedelta(0) <= gap <= timedelta(hours=12)
                or rec.get("verdict") not in ("OK", "ALIGNED")
                or any(rec.get(k) != last.get(k) for k in ("jump", "yt_premium", "yt_music", "verdict"))):
            group["start"] = stamp
        recent[key[:4]] = key
        group.update(last=rec, end=stamp, count=group["count"] + 1)
    return groups, invalid


def report(state):
    show_health(state)
    groups, bad = summary(state)
    if bad:
        print("已跳过不完整记录", bad)
    if not groups:
        print("暂无可比较的增强版记录。")
        return
    print("本地记录按出口、协议族、期望、定位方式和 Google 来源分组，显示最近 10 组。")
    print("读数顺序为 Google / YouTube Premium / YouTube Music。时间为 UTC。")
    for key, item in sorted(groups.items(), key=lambda pair: pair[1]["end"], reverse=True)[:10]:
        exit_id, family, target, mode, source, legacy = key
        print("\n出口", _text(exit_id), "IPv" + _text(family), "定位方式", _text(mode),
              "旧版当时目标" if legacy else "固定期望", _text(target) if target else "未设置",
              "Google 来源", _text(source), "共", item["count"], "条")
        for name, row in (("最早", item["first"]), ("最近", item["last"])):
            observed = "/".join(_text(row.get(k)) for k in ("jump", "yt_premium", "yt_music"))
            print(name, _text(row.get("ts")), "IP 库", _text(row.get("ip_country")),
                  observed, _text(row.get("verdict")))
        row = item["last"]
        if row.get("verdict") in ("OK", "ALIGNED"):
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
