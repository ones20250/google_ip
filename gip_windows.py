"""Read-only rolling dual-stack statistics. Never influence the maintenance streak."""
from collections import Counter
from datetime import datetime, timedelta, timezone

import gip_http


def _samples(state, now):
    import gip_history as history
    for row, stamp in history.dual_records(state):
        if not stamp or stamp > now or row.get("route") != "dual" or row.get("session") == "probe":
            continue
        family, target = row.get("ip_version"), row.get("expected_country")
        if family not in ("4", "6") or "expected_country" not in row:
            continue
        if target is not None and history._country(target) == "-":
            continue
        key = row.get("exit_id"), row.get("location_source"), row.get("region")
        if all(isinstance(field, str) and field for field in key):
            yield family, (*key, target), row, stamp


def _ratio(num, den):
    return f"{num}/{den}（{num / den:.1%}）" if den else "—"


def _span(first, last):
    minutes = int((last - first).total_seconds() // 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时 {minutes} 分" if hours else f"{minutes} 分钟"


def _legacy_details(summary, kind, tried, totals):
    events = summary.get("events")
    if not isinstance(events, list):
        return
    items = [e for e in events[:gip_http.MAX_EVENTS] if isinstance(e, dict) and e.get("kind") == kind]
    if len(items) != tried:
        return
    for event in items:
        if not gip_http.known_response(event):
            continue
        totals["known_target"] += 1
        if event["http"] in gip_http.REDIRECTS:
            info = event["redirect"]
            if kind == "search":
                totals["hk"] += int(gip_http.is_hk(info))
            elif info.get("host") == "news.google.com" and info.get("ceid_added") is True:
                totals["ceid"] += 1


def _add_requests(summary, kind, counts, totals):
    tried, ok = counts["attempted"], counts["succeeded"]
    totals["attempted"] += tried
    totals["succeeded"] += ok
    redirects = counts.get("http_302")
    if type(redirects) is int and 0 <= redirects <= tried - ok:
        totals["known_302"] += tried
        totals["302"] += redirects
    outcome = gip_http.outcome(summary, kind, counts)
    if outcome is not None:
        for key in ("final_succeeded", "hk", "ceid", "checked", "verified", "known_target"):
            totals[key] += outcome[key]
    else:
        # Before follow-up checks existed only direct 2xx were confirmed.
        totals["final_succeeded"] += ok
        _legacy_details(summary, kind, tried, totals)


class _Window:
    def __init__(self):
        self.first = self.last = None
        self.hk_first = self.hk_last = None
        self.google_first = self.google_last = None
        self.rounds = Counter()
        self.requests = {"search": Counter(), "news": Counter()}

    def add(self, row, stamp, target):
        import gip_history as history
        self.first = min(self.first or stamp, stamp)
        self.last = max(self.last or stamp, stamp)
        summary = row.get("requests")
        for kind, counts in history._valid_counts(summary).items():
            if kind not in self.requests:
                continue
            totals = self.requests[kind]
            previous = totals["hk"]
            _add_requests(summary, kind, counts, totals)
            if kind == "search" and totals["hk"] > previous:
                self.hk_first = min(self.hk_first or stamp, stamp)
                self.hk_last = max(self.hk_last or stamp, stamp)
        totals = self.rounds
        totals["all"] += 1
        verdict = row.get("verdict")
        if verdict == "NO_PROBE" or row.get("session") == "failed":
            totals["failed"] += 1
            return
        totals["samples"] += 1
        if row.get("session") == "redirect_only":
            totals["redirect_only"] += 1
        if history.consistent(row, target):
            totals["matched"] += 1
        elif verdict in ("PARTIAL", "CONFLICT", "BLOCKED"):
            totals[verdict] += 1
        elif verdict in ("CN_LOCKED", "DRIFT") and history._target_result(row) == f"{target} 未达标":
            totals["mismatch"] += 1
        else:
            totals["unknown"] += 1

        signals = row.get("signals")
        music = signals.get("yt_music") if isinstance(signals, dict) else None
        if isinstance(music, dict) and history._country(row.get("yt_music")) == "-":
            source = music.get("source")
            if source in ("unsupported", "unknown", "error", "http_error", "blocked", "redirect"):
                totals["music_" + source] += 1
        google = signals.get("google", {}) if isinstance(signals, dict) else {}
        if not isinstance(google, dict):
            return
        home = google.get("homepage", google)
        if isinstance(home, dict) and gip_http.known_response(home):
            totals["home_known"] += 1
            if home["http"] in gip_http.REDIRECTS and gip_http.is_hk(home["redirect"]):
                totals["home_hk"] += 1
        country = history._country(row.get("jump"))
        if country == "-" or not history._signals_match({"jump": country, "signals": {"google": google}}):
            return
        totals["google"] += 1
        if self.google_first is None or stamp < self.google_first[0]:
            self.google_first = stamp, country
        if self.google_last is None or stamp >= self.google_last[0]:
            self.google_last = stamp, country

    def display(self, family, hours, target, limited):
        r = self.rounds
        title = f"IPv{family} 最近 {hours} 小时"
        if not self.first:
            print(title, "暂无记录")
            return
        suffix = "（记录未满窗口）" if limited else ""
        print(title, f"{r['all']} 轮  首末跨度 {_span(self.first, self.last)}{suffix}")
        label = f"三路符合 {target}" if target else "未设期望，三路一致"
        states = (("PARTIAL", "部分"), ("CONFLICT", "冲突"), ("BLOCKED", "受限"),
                  ("mismatch", "未达标"), ("unknown", "未知"), ("failed", "失败未探测"))
        detail = "".join(f"  {text} {r[key]}" for key, text in states if r[key])
        print("  " + label, _ratio(r["matched"], r["samples"]) + detail)
        if r["redirect_only"]:
            print(f"  其中仅普通 302 仍继续探测 {r['redirect_only']} 轮")
        trend = "—"
        if self.google_first:
            trend = self.google_first[1]
            if r["google"] > 1:
                trend += " → " + self.google_last[1]
        if r["samples"]:
            print(f"  Google 有效国家首末 {trend}（{r['google']}/{r['samples']} 条）  首页跳香港",
                  _ratio(r["home_hk"], r["home_known"]))
        reasons = (("unsupported", "页面提示地区不可用"), ("unknown", "未找到国家字段"),
                   ("error", "请求异常"), ("http_error", "HTTP 异常"), ("blocked", "访问受限"),
                   ("redirect", "跳转未取得国家"))
        missing = [f"{label} {r['music_' + key]}" for key, label in reasons if r["music_" + key]]
        if missing:
            print("  YouTube Music", "  ".join(missing))
        for kind, counts in self.requests.items():
            label = "  " + gip_http.KINDS[kind]
            n = counts["attempted"]
            if not n:
                print(label, "无请求记录")
                continue
            detail = (f"首跳 2xx {_ratio(counts['succeeded'], n)}  302 {_ratio(counts['302'], counts['known_302'])}"
                      f"  最终确认 2xx {_ratio(counts['final_succeeded'], n)}")
            if kind == "search":
                detail += "\n       跳香港 " + _ratio(counts["hk"], counts["known_target"])
                if self.hk_first and self.hk_first != self.hk_last:
                    detail += f"  首末相隔 {_span(self.hk_first, self.hk_last)}"
            else:
                detail += "\n       新增 ceid " + _ratio(counts["ceid"], counts["known_target"])
                if counts["checked"]:
                    detail += "  校验成功 " + _ratio(counts["verified"], counts["checked"])
            print(label, detail)


def show(state, *, now=None):
    """Two streaming passes retain only four windows, even with rotating histories."""
    now = now or datetime.now(timezone.utc)
    latest = {}
    for family, key, _, stamp in _samples(state, now):
        if family not in latest or latest[family][0] <= stamp:
            latest[family] = stamp, key
    if not latest:
        return
    cutoffs = {h: now - timedelta(hours=h) for h in (24, 72)}
    windows = {(f, h): _Window() for f in ("4", "6") for h in cutoffs}
    earliest = {}
    for family, key, row, stamp in _samples(state, now):
        if family not in latest or key != latest[family][1]:
            continue
        earliest[family] = min(earliest.get(family, stamp), stamp)
        for hours, start in cutoffs.items():
            if stamp >= start:
                windows[family, hours].add(row, stamp, key[-1])

    print(f"\n双栈效果（截至 {now.astimezone(timezone.utc):%Y-%m-%d %H:%M:%S} UTC）")
    print("每条线路只看最近一次双栈运行的同一出口、期望和定位。首末跨度不代表连续运行。")
    print("2xx 按实际尝试统计，未确认不等于不可用。302 和跳转比例只统计有对应明细的请求，— 表示缺少读数。")
    for (family, hours), window in windows.items():
        target = latest[family][1][-1] if family in latest else None
        window.display(family, hours, target, earliest.get(family, now) > cutoffs[hours])
