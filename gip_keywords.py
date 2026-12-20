"""A bounded, per-country Trends cache and local diagnostics for the enhanced worker."""

from dataclasses import dataclass
from datetime import datetime, timezone
from heapq import nlargest
import json
import os
import re
import stat
import time
import unicodedata

import gip_history as history

MAX_RSS_BYTES = 512 * 1024
MAX_FILE_BYTES = 128 * 1024
MAX_WORDS = 100
MAX_LENGTH = 160
TTL = 24 * 3600
BACKOFF = 3600
_ERRORS = {"network": "网络异常", "xml": "RSS 格式异常", "oversize": "响应过大",
           "empty": "无有效词条", "unknown": "刷新失败"}


class RefreshError(Exception):
    """Recoverable fetch errors only. A protective SystemExit must propagate."""


def _reason(reason):
    if isinstance(reason, str):
        if reason in _ERRORS or re.fullmatch(r"HTTP [1-5][0-9]{2}", reason):
            return reason
    return "unknown"


def _country(value):
    if not isinstance(value, str) or not re.fullmatch("[a-zA-Z]{2}", value):
        raise SystemExit("请指定两位国家代码，如 gip keywords US。")
    return "UK" if value.upper() == "GB" else value.upper()


def _key(word):
    return unicodedata.normalize("NFKC", word).casefold()


def _clean(raw):
    words, seen = [], set()
    duplicates = rejected = 0
    for item in raw:
        if not isinstance(item, str) or len(item) > MAX_LENGTH or not item.strip():
            rejected += 1
            continue
        # Accept typographic spaces (e.g. non-breaking spaces) but never embedded controls.
        if not item.isprintable() and any(not c.isprintable() and unicodedata.category(c) != "Zs" for c in item):
            rejected += 1
            continue
        word = " ".join(item.split())
        key = _key(word)
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        words.append(word)
        if len(words) == MAX_WORDS:
            break
    return words, duplicates, rejected


def _safe_file(info):
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and (not hasattr(os, "getuid") or info.st_uid == os.getuid()))


def _read(path):
    if path.parent.is_symlink() or not _safe_file(path.lstat()):
        raise ValueError("unsafe keyword file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not _safe_file(info) or info.st_size > MAX_FILE_BYTES:
            raise ValueError("unsafe keyword file")
        data = stream.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise ValueError("oversized keyword file")
        return data.decode("utf-8-sig"), info.st_mtime


def _seeds(base, code):
    try:
        text, _ = _read(base / "seed_keywords" / f"kw_{code}.txt")
        return _clean(text.splitlines())[0]
    except (OSError, ValueError):
        return []


@dataclass
class _Snapshot:
    updated: float
    words: list[str]
    duplicates: int = 0
    rejected: int = 0
    error: str = ""
    legacy: bool = False

    def current(self):
        return 0 <= time.time() - self.updated < (BACKOFF if self.error else TTL)

    def combine(self, seeds):
        if self.legacy:
            return self.words, "旧版混合缓存，热搜与种子数量未知"
        seen = {_key(w) for w in self.words}
        extra = [w for w in seeds if _key(w) not in seen][:MAX_WORDS - len(self.words)]
        detail = (f"热搜 {len(self.words)} 条，种子 {len(extra)} 条，"
                  f"热搜去重 {self.duplicates} 条，无效 {self.rejected} 条")
        if self.error:
            detail += "，" + _ERRORS.get(self.error, self.error)
        return self.words + extra, detail


def _cached(path, code):
    try:
        text, modified = _read(path)
        data = json.loads(text)
        if not 0 <= modified <= time.time():
            return None
        if isinstance(data, list):  # Old cache held both sources without a breakdown.
            words, _, _ = _clean(data)
            return _Snapshot(modified, words, legacy=True) if words else None
        if not isinstance(data, dict) or data.get("version") != 1 or data.get("country") != code:
            return None
        updated = data.get("updated")
        if type(updated) not in (int, float) or not 0 <= updated <= time.time():
            return None
        if not isinstance(data.get("words"), list):
            return None
        words, duplicates, rejected = _clean(data["words"])
        error = data.get("error")
        if not isinstance(error, str) or bool(words) == bool(error):
            return None
        for key in ("duplicates", "rejected"):
            if type(data.get(key)) is not int or not 0 <= data[key] <= MAX_RSS_BYTES:
                return None
        return _Snapshot(updated, words, duplicates + data["duplicates"], rejected + data["rejected"],
                         _reason(error) if error else "")
    except (OSError, ValueError, RecursionError):
        return None


def _save(path, code, snapshot, log):
    try:
        if path.parent.is_symlink() or (os.path.lexists(path) and not _safe_file(path.lstat())):
            raise ValueError("unsafe cache")
        history.save_json(path, dict(version=1, country=code, updated=snapshot.updated,
                                     words=snapshot.words, duplicates=snapshot.duplicates,
                                     rejected=snapshot.rejected, error=snapshot.error))
    except (OSError, ValueError):
        log("WARN", "词库缓存未写入，请检查权限、文件类型和磁盘空间，本轮继续。")


def load(base, state, region, log, fetch):
    """Cache RSS only. Seed files stay local, shared with the original CLI and unmodified."""
    code = _country(region["country"])
    path = state / f"kw_{code}.json"
    snapshot = _cached(path, code)
    hit = snapshot is not None and snapshot.current()
    if not hit:
        try:
            words, duplicates, rejected = _clean(fetch())
            snapshot = _Snapshot(time.time(), words, duplicates, rejected, "" if words else "empty")
        except RefreshError as error:
            snapshot = _Snapshot(time.time(), [], error=_reason(str(error)))
        _save(path, code, snapshot, log)
    merged, detail = snapshot.combine(_seeds(base, code))
    if snapshot.error:
        source = "seed" if merged else "none"
        detail += "，刷新间隔 60 分钟"
    elif hit:
        source = "cache-legacy" if snapshot.legacy else "cache"
    else:
        source = "trends+seed" if len(merged) > len(snapshot.words) else "trends-live"
    log("WARN" if snapshot.error else "INFO", f"词库 {code} {detail}")
    return merged, source


def _recent(state):
    if state.is_symlink():
        return []

    def candidates():
        for path in state.glob("kw_??.json"):
            if re.fullmatch(r"kw_[A-Z]{2}\.json", path.name):
                try:
                    info = path.lstat()
                except OSError:
                    continue
                if _safe_file(info):
                    yield info.st_mtime, path.stem[3:]

    return [code for _, code in nlargest(10, candidates())]


def _dated(words):
    return sum(bool(re.search(r"(?<!\d)(?:19|20)\d\d(?!\d)", word)) for word in words)


def report(base, state, country=None, *, regions, map_terms, country_languages=None):
    """Read only local metadata. Never print a query, location, file name or remote error body."""
    print("词库状态（本机离线，按国家共用，时间为 UTC）")
    codes = [_country(country)] if country is not None else _recent(state)
    # A same-country city preset takes precedence over the national fallback.
    languages = {}
    for region in regions.values():
        languages.setdefault(_country(region["country"]), set()).add(region["hl"].split("-")[0].lower())
    presets = set(languages)
    for code, tag in (country_languages or {}).items():
        languages.setdefault(_country(code), {tag.split("-")[0].lower()})
    if country is None:
        stats = {}
        for code in languages:
            words = _seeds(base, code)
            stats[code] = len(words), _dated(words)

        def coverage(label, group):
            counts = [stats[code][0] for code in group]
            dated = sum(stats[code][1] for code in group)
            print(label + "国家及地区种子覆盖", f"{sum(map(bool, counts))}/{len(counts)}",
                  "共", sum(counts), "条，含年份待复核", dated, "条")
            tags = {tag for code in group for tag in languages[code]}
            print("缺少地图设施词的" + label + "语言", len(tags - map_terms.keys()), "种")

        coverage("预设", presets)
        if presets != languages.keys():
            coverage("全部适配", languages)
        missing = sorted("GB" if code == "UK" else code for code, (count, _) in stats.items() if not count)
        if missing:
            print("无可用本地种子", "、".join(missing))
    if not codes:
        print("暂无词库缓存。可用 gip keywords US 等命令查看本地种子。")
        return
    if country is None:
        print("最近更新的词库，最多显示 10 个国家。")
    for code in codes:
        seeds = _seeds(base, code)
        print("国家", "GB" if code == "UK" else code, "本地种子", len(seeds), "条，含年份待复核", _dated(seeds), "条")
        if languages.get(code, set()) - map_terms.keys():
            print("预设语言缺少地图设施词，会使用英语。")
        snap = _cached(state / f"kw_{code}.json", code)
        if snap is None:
            print("无有效缓存，未进行在线刷新。")
            continue
        status = "刷新失败，等待重试" if snap.error else "缓存有效"
        if not snap.current():
            status = "已到刷新时间"
        print(status, "最近写入", datetime.fromtimestamp(snap.updated, timezone.utc).isoformat(timespec="seconds"))
        words, detail = snap.combine(seeds)
        print(detail, "合计", len(words), "条")
