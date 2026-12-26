"""Read-only rolling dual-stack statistics. Never influence the maintenance streak."""
from collections import Counter
from datetime import datetime, timedelta, timezone

import gip_http
import gip_observations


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


def _search_stops(summary, outcome, details, totals):
    # A 2xx from a separately visited homepage is unresolved for search, but
    # it is not a stopped redirect. Count just one terminal reason per action.
    stopped = details["unresolved"] - (outcome or {}).get("landing_ok", 0)
    if stopped <= 0:
        return
    totals["stopped"] += stopped
    if summary.get("compat") is True:
        totals["compat_stopped"] += stopped
    if outcome is None:
        return
    followed = outcome.get("followed_then_stopped")
    if type(followed) is int and 0 < followed <= min(stopped, outcome["checked"] - outcome["verified"]):
        totals["followed_then_stopped"] += followed
    for reason, count in gip_http.stop_counts(outcome).items():
        totals["stop", reason] += count


def add_requests(summary, kind, counts, totals):
    """Use identical denominators for the time windows and grouped histories."""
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
    if kind == "search":
        if outcome is not None:
            if summary.get("compat") is True:
                totals["compat_tried"] += tried
                totals["compat_ok"] += outcome["final_succeeded"]
            for key in gip_http.SEARCH_FOLLOWUPS:
                totals[key] += outcome.get(key, 0)
            # A Hong Kong redirect alone does not prove a /url wrapper was
            # present. Only newer records distinguish it at any hop.
            wrappers = gip_http.wrapper_counts(outcome)
            if wrappers and wrappers["wrapper_seen"] <= counts["redirected"]:
                totals.update(wrappers)
            for key, count in gip_http.adjusted_counts(outcome).items():
                totals["adjust", key] += count
        details = gip_http.search_breakdown(summary, counts, outcome)
        if details is None:
            totals["unclassified"] += tried - (outcome["final_succeeded"] if outcome else ok)
        else:
            totals.update(details)
            _search_stops(summary, outcome, details, totals)
    return outcome


def search_detail(counts):
    parts = []
    if counts["compat_tried"]:
        parts.append("仅兼容模式搜索最终 2xx " + _ratio(counts["compat_ok"], counts["compat_tried"]))
    if counts["checked"]:
        parts.append(f"跟随 {counts['checked']} 次，其中跨域跟随 {counts['cross_followed']} 次")
        parts.append("跟随后 2xx " + _ratio(counts["verified"], counts["checked"]))
        adjusted = [f"{label} {counts['adjust', key]}" for key, label in gip_http.ADJUST_LABELS.items()
                    if counts["adjust", key]]
        if adjusted:
            parts.append("调整后已跟随（每个搜索动作仅计首次调整）  " + "  ".join(adjusted))
    if counts["landing_only"]:
        parts.append("独立首页 2xx " + _ratio(counts["landing_ok"], counts["landing_only"])
                     + "，不计搜索成功")
    labels = (("cross_origin", "末跳跨域未跟随"), ("error", "请求异常"), ("http_error", "HTTP 错误"),
              ("blocked", "访问受限"), ("unclassified", "旧记录或明细不足"))
    parts.extend(f"{label} {counts[key]}" for key, label in labels if counts[key])
    other = counts["unresolved"] - counts["cross_origin"] - counts["landing_ok"]
    if other > 0:
        parts.append(f"其他未确认跳转 {other}")
    detail = "  ".join(parts)
    if counts["wrapper_seen"]:
        seen, followed, ok = counts["wrapper_seen"], counts["wrapper_followed"], counts["wrapper_ok"]
        detail += (f"\n       香港站 /url 中转（按搜索动作）  命中 {seen} 次  实际跟随 {followed} 次"
                   f"  最终 2xx 占命中 {_ratio(ok, seen)}  占实际跟随 {_ratio(ok, followed)}")
    if counts["stopped"]:
        # Use local labels only. A missing reason on an old cross-site redirect
        # is not evidence of a disabled compatibility setting or rejected URL.
        reasons = [(label, counts["stop", key]) for key, label in gip_http.STOP_LABELS.items()
                   if counts["stop", key]]
        old = counts["stopped"] - sum(value for _, value in reasons)
        if old:
            reasons.append(("旧版未记录或明细无效", old))
        text = f"共 {counts['stopped']} 次"
        if counts["compat_stopped"]:
            text += f"，其中兼容模式 {counts['compat_stopped']} 次"
        if counts["followed_then_stopped"]:
            text += f"，已跟随后再次跳转 {counts['followed_then_stopped']} 次"
        detail += f"\n       末跳未跟随原因（{text}）  "
        detail += "  ".join(f"{label} {value}" for label, value in reasons)
    return detail


class _Window:
    def __init__(self, *, versions=None):
        self.first = self.last = None
        self.hk_first = self.hk_last = None
        self.google_first = self.google_last = None
        self.rounds = Counter()
        self.requests = {"search": Counter(), "news": Counter()}
        self.trends = gip_observations.Trends()
        self.versions = versions

    def add(self, row, stamp, target, redacted=False):
        import gip_history as history
        self.first = min(self.first or stamp, stamp)
        self.last = max(self.last or stamp, stamp)
        summary = row.get("requests")
        search_known = search_hk = complete_http = False
        attempts = confirmed = 0
        for kind, counts in history._valid_counts(summary).items():
            if kind not in self.requests or (redacted and counts["attempted"] > 1_000_000):
                continue
            totals = self.requests[kind]
            prior_ok = totals["final_succeeded"]
            previous, known = totals["hk"], totals["known_target"]
            outcome = add_requests(summary, kind, counts, totals)
            if kind == "search" and counts["attempted"]:
                attempts = counts["attempted"]
                confirmed = totals["final_succeeded"] - prior_ok
                complete_http = outcome is not None
                search_known = totals["known_target"] - known == counts["attempted"]
            if kind == "search" and totals["hk"] > previous:
                search_hk = True
                self.hk_first = min(self.hk_first or stamp, stamp)
                self.hk_last = max(self.hk_last or stamp, stamp)
        totals = self.rounds
        totals["all"] += 1
        verdict = row.get("verdict")
        failed = verdict == "NO_PROBE" or row.get("session") == "failed"
        matched = not failed and history.consistent(row, target)
        observation = history.google_observation(row) if not failed else None
        pages = gip_observations.pages(summary, attempts, confirmed) if confirmed else []
        rates = gip_observations.search_counts(attempts, confirmed, pages, complete_http=complete_http)
        self.trends.add(row, stamp, target, observation, pages, rates)
        if self.versions:
            self.versions.add(row, rates, pages, matched)
        if failed:
            totals["failed"] += 1
            return
        totals["samples"] += 1
        if row.get("session") == "redirect_only":
            totals["redirect_only"] += 1
        if matched:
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
            if (source in ("unsupported", "unknown", "error", "http_error", "blocked", "redirect")
                    and not gip_observations.music_scope(row)):
                totals["music_" + source] += 1
        google = signals.get("google", {}) if isinstance(signals, dict) else {}
        if not isinstance(google, dict):
            return
        home = google.get("homepage", google)
        if isinstance(home, dict) and gip_http.known_response(home):
            totals["home_known"] += 1
            totals["both_known"] += int(search_known)
            if home["http"] in gip_http.REDIRECTS and gip_http.is_hk(home["redirect"]):
                totals["home_hk"] += 1
                totals["both_hk"] += int(search_known and search_hk)
        if observation is None:
            return
        country, source = observation
        totals["google"] += 1
        totals["google_match"] += int(country == target)
        if source in ("footer_ip", "browser_footer_ip"):
            totals["google_ip"] += 1
            totals["google_ip_match"] += int(country == target)
        if self.google_first is None or stamp < self.google_first[0]:
            self.google_first = stamp, country
        if self.google_last is None or stamp >= self.google_last[0]:
            self.google_last = stamp, country

    def display(self, family, hours, target, limited, redacted):
        r = self.rounds
        period = "7 天" if hours == 168 else f"{hours} 小时"
        title = f"IPv{family} 最近 {period}"
        if not self.first:
            print(title, "暂无记录")
            return
        suffix = "（记录未满窗口）" if limited else ""
        checked = "符合期望" if redacted else f"符合 {target}"
        result = (f"{checked} {r['google_match']}  不符 {r['google'] - r['google_match']}"
                  if target else f"未设期望  有效 {r['google']}")
        result += f"  未知 {r['samples'] - r['google']}  有效 IP 页脚 {r['google_ip']}"
        if target and r["google_ip"]:
            result += f"（其中符合 {r['google_ip_match']}）"
        homepage = _ratio(r["home_hk"], r["home_known"])
        paired = _ratio(r["both_hk"], r["both_known"])
        if redacted or hours == 168:
            # Keep the compact week summary. Only local reports add countries and times below.
            search, news = self.requests["search"], self.requests["news"]
            criterion = "三路符合" if target else "三路一致"
            print(title, f"{r['all']} 轮{suffix}", criterion, _ratio(r["matched"], r["samples"]),
                  f"  未探测 {r['failed']}  受限 {r['BLOCKED']}")
            print("  Google", result, " 首页跳香港", homepage, " 同轮搜索与首页均跳香港", paired)
            print("  搜索首跳 2xx", _ratio(search["succeeded"], search["attempted"]),
                  " 搜索首跳 302", _ratio(search["302"], search["known_302"]),
                  " 搜索跳香港", _ratio(search["hk"], search["known_target"]),
                  " 搜索最终 2xx", _ratio(search["final_succeeded"], search["attempted"]),
                  " 新闻最终 2xx", _ratio(news["final_succeeded"], news["attempted"]))
            details = search_detail(search)
            if details:
                print("  搜索明细", details)
            self._observations(target, redacted)
            return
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
            print(f"  Google 有效国家首末 {trend}（{r['google']}/{r['samples']} 条）  首页跳香港", homepage)
            print("  Google 独立判断", result)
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
                detail += "  同轮搜索与首页均跳香港 " + paired
                extra = search_detail(counts)
                if extra:
                    detail += "\n       " + extra
            else:
                detail += "\n       新增 ceid " + _ratio(counts["ceid"], counts["known_target"])
                if counts["checked"]:
                    detail += "  校验成功 " + _ratio(counts["verified"], counts["checked"])
            print(label, detail)
        self._observations(target, redacted)

    def _observations(self, target, redacted):
        self.trends.display(self.rounds, target, redacted, self.versions is not None)
        if self.versions:
            self.versions.display(redacted, target)


def show(state, *, now=None, redacted=False):
    """Two streaming passes retain only six windows, even with rotating histories."""
    now = now or datetime.now(timezone.utc)
    latest = {}
    for family, key, _, stamp in _samples(state, now):
        if family not in latest or latest[family][0] <= stamp:
            latest[family] = stamp, key
    if not latest:
        return
    cutoffs = {h: now - timedelta(hours=h) for h in (24, 72, 168)}
    numbers = {}  # The same revision gets the same anonymous ID on both routes.
    windows = {(f, h): _Window(versions=gip_observations.Versions(numbers) if h == 168 else None)
               for f in ("4", "6") for h in cutoffs}
    earliest = {}
    for family, key, row, stamp in _samples(state, now):
        if family not in latest or key != latest[family][1]:
            continue
        earliest[family] = min(earliest.get(family, stamp), stamp)
        for hours, start in cutoffs.items():
            if stamp >= start:
                windows[family, hours].add(row, stamp, key[-1], redacted)

    if redacted:
        print("双栈效果（仅汇总，同一线路最近出口与定位分组）")
        print("Google 独立读数包括页面国家字段和 IP 页脚。同轮比对要求首页及全部搜索都有明细。")
    else:
        print(f"\n双栈效果（截至 {now.astimezone(timezone.utc):%Y-%m-%d %H:%M:%S} UTC）")
        print("每条线路只看最近一次双栈运行的同一出口、期望和定位。首末跨度不代表连续运行。")
        print("Google 独立判断只计明确的 IP 页脚和页面国家字段，香港域名、手动坐标和期望国家不作为地区证据。")
        print("页面国家字段未注明 IP 来源。旧记录缺少来源时仍保留三路历史结果，Google 独立判断列为未知。")
        print("同轮比对只计首页与全部搜索都有明细的轮次，任一搜索跳香港且首页也跳香港时计入分子。")
    print("2xx 按动作计数，跟随不增加分母，成功不能证明地区。302 和跳香港比例只统计有首跳明细的请求，— 表示缺少读数。")
    print("搜索结果结构获取率按全部搜索动作计算。明细不足或页面未确认时只列可判动作的比例。旧中间页不追认 enablejs。")
    print("上游判据回放只比较同一组三路读数。搜索终页可能带地区参数，仅供参考，两者均不计入保养。")
    for (family, hours), window in windows.items():
        target = latest[family][1][-1] if family in latest else None
        window.display(family, hours, target, earliest.get(family, now) > cutoffs[hours], redacted)
