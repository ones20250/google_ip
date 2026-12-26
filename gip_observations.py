"""Supplementary diagnostics only. Never supply inputs to the maintenance decision."""
from collections import Counter
from datetime import timedelta
import os
from pathlib import Path
import re
import stat

import gip_http
import gip_search_page as search


MUSIC = {"service": "整站提示不可用", "content": "单项内容受限", "ambiguous": "提示范围不明",
         "hidden": "已排除隐藏提示"}
_VERDICTS = ("OK", "PARTIAL", "DRIFT", "CN_LOCKED", "UNKNOWN", "ALIGNED", "BLOCKED", "CONFLICT")


def _revision(value):
    return value if isinstance(value, str) and re.fullmatch("[a-f0-9]{40}", value) else None


def _read_ref(path):
    if path.is_symlink() or not path.is_file():
        return ""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            return ""
        return f.read(96).decode("ascii").strip()


def installed_revision(base):
    """One-click installs have a loose main ref. Do not invoke git or follow arbitrary refs."""
    git = base / ".git"
    try:
        if git.is_symlink() or not git.is_dir():
            return None
        head = _read_ref(git / "HEAD")
        if head == "ref: refs/heads/main":
            if (git / "refs").is_symlink() or (git / "refs/heads").is_symlink():
                return None
            head = _read_ref(git / "refs/heads/main")
        return _revision(head)
    except (OSError, ValueError):
        return None


def tag_revision(row, base):
    value = installed_revision(base)
    if value:
        row["revision"] = value


def _code(value):
    if isinstance(value, str) and re.fullmatch("[A-Z]{2}", value) and value not in ("ZZ", "XX"):
        return value
    return ""


def replay(row):
    """Apply upstream afd275b's verdict order to exactly the recorded three readings."""
    target = _code(row.get("expected_country"))
    if (not target or row.get("verdict") not in _VERDICTS or row.get("verdict") == "BLOCKED"
            or row.get("session") == "failed"):
        return None
    values = [row.get(k) for k in ("jump", "yt_premium", "yt_music")]
    if any(v not in ("", None) and not _code(v) for v in values):
        return None
    if not any(values):
        return "PROBE_FAIL"
    if "CN" in values:
        return "CN_LOCKED"
    return "OK" if target in values[1:] else "DRIFT"


def comparison(row):
    def label(code):
        if code == "CN_LOCKED":
            return "地区锁定"
        return code if code in (*_VERDICTS, "PROBE_FAIL") else "—"
    return f"上游判据回放 {label(replay(row))}（同一组读数）  增强版 {label(row.get('verdict'))}"


def _page(last):
    http = last.get("http")
    if (last.get("kind") == "search" and last.get("result") == "ok" and not last.get("landing_only")
            and type(http) is int and 200 <= http < 300 and search.valid(last.get("page"))):
        return last["page"]
    return None


def print_page(last):
    page = _page(last)
    if page:
        print_page_item(page)


def print_page_item(page):
    print("  搜索终页", search.KIND_LABELS[page["kind"]], search.SOURCE_LABELS[page["source"]],
          page["country"] or "—", "（仅辅助观察）")


def pages(summary, attempted, confirmed):
    """Accept only complete action lists. An old/missing page is not an empty page."""
    events = summary.get("events") if isinstance(summary, dict) else None
    if not isinstance(events, list) or len(events) > gip_http.MAX_EVENTS:
        return []
    items = [item for item in events if isinstance(item, dict) and item.get("kind") == "search"]
    if len(items) != attempted:
        return []
    ends = [gip_http.last_event(item) for item in items]
    ok = [end for end in ends if end.get("result") == "ok" and not end.get("landing_only")]
    if len(ok) != confirmed:
        return []
    return [page for end in ok if (page := _page(end))]


def search_counts(attempted, confirmed, page_list, *, complete_http):
    """Keep unknown pages and pre-outcome records out of the decidable denominator."""
    counts = Counter(search=attempted, ok=confirmed, pages=len(page_list))
    if complete_http:
        # A blocked request, unresolved redirect or independent homepage never
        # yielded a usable search response. Older first-hop totals can't tell.
        counts["miss"] = attempted - confirmed
    for page in page_list:
        counts["page", page["kind"]] += 1
    return counts


def _search_rates(c):
    def rate(n, total):
        return f"{n}/{total}（{n / total:.1%}）" if total else "—"

    n, results = c["search"], c["page", "results"]
    known_pages = c["pages"] - c["page", "unknown"]
    known = c["miss"] + known_pages
    text = "搜索结果结构获取率 " + (rate(results, n) if known == n else "—")
    if known < n:
        text += f"  可判动作 {known}/{n}  其中有结果 {rate(results, known)}  未判明 {n - known}"
    # Generic interstitial records predate the explicit enablejs subtype.
    hits = c["page", "enablejs"] if known_pages > c["page", "interstitial"] else "—"
    return text + f"  明确 enablejs {hits}"


def print_search_rates(summary, attempted, confirmed):
    """Single-round view, called with validated final HTTP counts."""
    if attempted:
        data = pages(summary, attempted, confirmed)
        print("  " + _search_rates(search_counts(attempted, confirmed, data, complete_http=True)))


def music_scope(row):
    signals = row.get("signals")
    music = signals.get("yt_music") if isinstance(signals, dict) else None
    scope = music.get("scope") if isinstance(music, dict) else None
    return scope if isinstance(scope, str) and scope in MUSIC else None


def _youtube(row, channel):
    country = _code(row.get(channel))
    signals = row.get("signals")
    signal = signals.get(channel) if isinstance(signals, dict) else None
    if (not country or not isinstance(signal, dict) or signal.get("country") != country
            or signal.get("http") != 200 or signal.get("source") not in ("INNERTUBE_CONTEXT_GL", "contentRegion")
            or (channel == "yt_music" and music_scope(row) in ("service", "ambiguous"))):
        return ""
    return country


class Trends:
    """Keep counters and endpoints only, regardless of the number of rounds."""
    def __init__(self):
        self.counts = Counter()
        self.countries = Counter()
        self.first_match = {}
        self.missing = 0
        self.since = self.last = None

    def _observe(self, channel, country, stamp, target):
        if not country:
            return
        self.countries[channel, country] += 1
        self.counts[channel] += 1
        if country == target:
            self.counts[channel, "match"] += 1
            self.first_match[channel] = min(self.first_match.get(channel, stamp), stamp)

    def add(self, row, stamp, target, observation, page_list, counts):
        c = self.counts
        c.update(counts)
        for page in page_list:
            c["source", page["source"]] += 1
            self._observe("footer", page["country"], stamp, target)
        if row.get("verdict") == "NO_PROBE" or row.get("session") == "failed":
            return
        old = replay(row)
        if old:
            c["replayed"] += 1
            c["old", old] += 1
        c["scope", music_scope(row)] += 1
        if row.get("verdict") != "BLOCKED":
            for name in ("yt_premium", "yt_music"):
                self._observe(name, _youtube(row, name), stamp, target)
        if observation:
            self._observe("google", observation[0], stamp, target)
        # Count recorded consecutive probe samples, not wall time or scheduled slots.
        if observation or (self.last and stamp < self.last):
            self.missing, self.since = 0, None
        if not observation:
            self.since = self.since or stamp
            self.missing += 1
        self.last = stamp

    def _country_text(self, name, total, target, redacted):
        n, matches = self.counts[name], self.counts[name, "match"]
        if target:
            text = f"符合 {matches} 不符 {n - matches} 无有效读数 {total - n}"
        else:
            text = f"有效 {n} 无有效读数 {total - n}"
        if not redacted and n:
            values = [(code, number) for (channel, code), number in self.countries.items() if channel == name]
            text += "（" + "、".join(f"{code} {number}" for code, number in sorted(values)[:8]) + "）"
        return text

    def display(self, rounds, target, redacted, week):
        c, total = self.counts, rounds["samples"]
        if total:
            if c["replayed"]:
                labels = {"OK": "OK", "CN_LOCKED": "地区锁定", "DRIFT": "DRIFT", "PROBE_FAIL": "PROBE_FAIL"}
                result = "  ".join(f"{label} {c['old', key]}" for key, label in labels.items() if c["old", key])
            else:
                result = "—"
            strict = "严格达标" if target else "三路一致"
            print(f"  上游判据回放 {result}  不适用 {total - c['replayed']}  增强版{strict} {rounds['matched']}/{total}")
            if not redacted and c["google"]:
                print("  Google 独立国家分布", self._country_text("google", total, target, False))
            print("  Premium", self._country_text("yt_premium", total, target, redacted),
                  "  Music", self._country_text("yt_music", total, target, redacted))
            scopes = [f"{label} {c['scope', k]}" for k, label in MUSIC.items() if c["scope", k]]
            if rounds["music_unsupported"]:
                scopes.append(f"旧版不可用提示（未核实范围） {rounds['music_unsupported']}")
            if scopes:
                print("  Music 提示分类", "  ".join(scopes))
        if c["search"]:
            print("  " + _search_rates(c))
        if c["ok"]:
            labels = [f"{label} {c['page', k]}" for k, label in search.KIND_LABELS.items() if c["page", k]]
            print(f"  搜索终页 已分类 {c['pages']}/{c['ok']}", "  ".join(labels) or "缺少页面明细")
            if c["pages"]:
                print("    搜索 IP 页脚", self._country_text("footer", c["pages"], target, redacted),
                      f"  来源冲突 {c['source', 'conflict']}  设备或活动来源 {c['source', 'other']}")
        if week and self.missing:
            stale = self.last - self.since >= timedelta(hours=24)
            print(f"  近 7 天末尾连续 {self.missing} 条样本没有 Google 独立读数。"
                  + ("首末已跨 24 小时，建议核对页面来源。" if stale else ""))
        if not redacted and self.first_match:
            names = (("google", "Google 独立"), ("yt_premium", "Premium"), ("yt_music", "Music"),
                     ("footer", "搜索 IP 页脚（辅助）"))
            print("  窗口内首次符合期望（UTC）", "  ".join(
                f"{label} {self.first_match[key]:%m-%d %H:%M}" for key, label in names if key in self.first_match))


class Versions:
    """Bound the number of distinct revisions, always keeping the installed build separate."""
    def __init__(self, numbers):
        self.current = installed_revision(Path(__file__).resolve().parent)
        self.numbers = numbers
        self.groups = {}

    def add(self, row, counts, page_list, matched):
        key = _revision(row.get("revision"))
        if key and key != self.current and key not in self.numbers:
            if len(self.numbers) >= 8:
                key = "other"
            else:
                self.numbers[key] = len(self.numbers) + 1
        c = self.groups.setdefault(key, Counter())
        c["rounds"] += 1
        c.update(counts)
        for page in page_list:
            if page["country"]:
                c["footer"] += 1
                c["match"] += int(page["country"] == row.get("expected_country"))
        c["probes"] += int(row.get("verdict") != "NO_PROBE" and row.get("session") != "failed")
        c["matched"] += int(matched)

    def display(self, redacted, target):
        def ratio(n, total):
            return f"{n}/{total}" if total else "—"
        print("  按版本（近 7 天）")
        if self.current and self.current not in self.groups:
            print("    本机版本尚无本线路记录")
        for key, c in self.groups.items():
            if key is None:
                label = "版本未知"
            elif key == "other":
                label = "其他版本合计"
            elif key == self.current:
                label = "本机版本"
            else:
                label = f"历史版本 {self.numbers[key]}"
            if not redacted and key not in (None, "other"):
                label += " " + key[:12]
            ip = "搜索 IP 页脚符合 " + ratio(c["match"], c["footer"]) if target else f"搜索 IP 页脚有效 {c['footer']}"
            strict = "严格达标" if target else "三路一致"
            rates = "  " + _search_rates(c) if c["search"] else ""
            print(f"    {label}  共 {c['rounds']} 轮  搜索 2xx {ratio(c['ok'], c['search'])}"
                  f"  有结果结构/已分类 {ratio(c['page', 'results'], c['pages'])}{rates}"
                  f"  {ip}  {strict} {ratio(c['matched'], c['probes'])}")
