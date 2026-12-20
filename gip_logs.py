"""Merge bounded tails from the worker and supervisor. Never infer liveness from text."""
from collections import deque
from datetime import datetime, timezone
import os
import re
import stat

import gip_history


BOUNDARY = "log-session.json"
TAIL_BYTES = 128 * 1024
LINES = 20
_ACTION = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) UTC\]\s*")
_SUPERVISOR = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d))\s+")
_START = {"start": "启动", "update": "更新续跑", "manual": "手动恢复", "restore": "恢复运行"}


def _paths(home, original):
    return ((home / ("upstream" if original else "state") / "reanchor.log", "运行"),
            (home / "worker.log", "调度"))


def _key(active):
    info = os.fstat(active)
    # launch stamps the active marker before forking. Opening a view never writes it.
    return [info.st_dev, info.st_ino, info.st_mtime_ns]


def _position(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise OSError("日志类型异常")
    return [info.st_dev, info.st_ino, info.st_size]


def begin(home, active, original, kind):
    """Record only byte positions, before the first action or update wait."""
    try:
        files = {source: [_position(path), _position(path.with_suffix(".log.1"))]
                 for path, source in _paths(home, original)}
        gip_history.save_json(home / "state" / BOUNDARY, {
            "key": _key(active), "original": original, "files": files, "kind": kind,
            "start": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        })
    except OSError:
        # Losing diagnostics must never terminate a job or block an upgrade.
        return


def _session(home, active):
    if active is None:
        return None
    data = gip_history.read_json(home / "state" / BOUNDARY, private=True, limit=2048)
    if (data.get("key") != _key(active) or type(data.get("original")) is not bool
            or not isinstance(data.get("kind"), str) or data["kind"] not in _START
            or not isinstance(data.get("start"), str) or not _ACTION.fullmatch("[" + data["start"] + "]")
            or not isinstance(data.get("files"), dict)):
        return None
    for _, source in _paths(home, False):
        positions = data["files"].get(source)
        if not isinstance(positions, list) or len(positions) != 2:
            return None
        for p in positions:
            if p is not None and not (isinstance(p, list) and len(p) == 3
                                      and all(type(n) is int and n >= 0 for n in p)):
                return None
    return data


def _parse(line):
    match = _ACTION.match(line) or _SUPERVISOR.match(line)
    if match:
        try:
            stamp = datetime.fromisoformat(match[1].replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            return stamp.astimezone(timezone.utc), line[match.end():]
        except (ValueError, OverflowError):
            pass
    return None, line


def _tail(path, positions, view, seen):
    """The boundary follows the inode into .1, even for two jobs in one second."""
    if path.is_symlink() or not path.is_file():
        return []
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        key = info.st_dev, info.st_ino
        if (key in seen or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or (hasattr(os, "getuid") and info.st_uid != os.getuid())):
            return []
        seen.add(key)
        end = info.st_size
        boundary = end
        if positions is not None:
            # Rotation can reuse the former .1 inode for a fresh main log.
            # Only the original main can move to .1, never the reverse.
            candidates = positions if path.suffix == ".1" else positions[:1]
            boundary = next((p[2] for p in candidates if p and tuple(p[:2]) == key and p[2] <= end), 0)
        if view == "--history":
            end = boundary
        start = max(0, end - TAIL_BYTES, boundary if view == "--current" else 0)
        stream.seek(start)
        raw = stream.read(end - start)
    if start and start != boundary:
        skip = raw.find(b"\n") + 1
        if not skip:
            return []
        raw, start = raw[skip:], start + skip
    # A legacy process might have left a partial line at the end of its file.
    split = max(0, boundary - start)
    rows = deque(maxlen=LINES)
    for current, part in ((False, raw[:split]), (True, raw[split:])):
        for row in part.split(b"\n")[-(LINES + 1):]:
            if row.strip():
                line = row.decode("utf-8", errors="replace").rstrip()
                rows.append((current, *_parse(line)))
    return list(rows)


def show(home, active, original=False, view=""):
    """Caller holds the management lock and has checked the actual background lock."""
    session = _session(home, active)
    if active is None:
        status = "已保护停止" if (home / "halted").is_file() else "后台未运行"
    else:
        status = "正在停止" if (home / "stop").exists() else "后台运行中"
    print("当前状态", status, "｜ 日志按 UTC 从早到晚，每个来源最近 20 条")
    if session:
        mode = "上游原版" if session["original"] else "增强版"
        print(f"本次任务（{mode}）从 {session['start']} {_START[session['kind']]}起计，此前的记录归入历史。")
    elif active is not None:
        print("无法确认本次任务的日志起点，未分组的记录不能用于判断当前状态。")
    if not session and view and (active is not None or view == "--current"):
        print("暂无可确认的本次任务日志。" if view == "--current" else "没有可确认的历史记录。")
        return
    timed, unknown = [], []
    for path, source in _paths(home, original):
        positions = session["files"][source] if session and (source == "调度" or session["original"] == original) else None
        seen = set()
        records = []
        for segment in (path, path.with_suffix(".log.1")):
            if len(records) >= LINES:
                break
            try:
                records = _tail(segment, positions, view, seen) + records
            except OSError:
                print(source + "日志有片段暂时无法读取。")
        for current, stamp, message in records[-LINES:]:
            label = "本次任务" if current else "历史记录"
            if active is not None and not session:
                label = "未分组"
            text = f"[{label}] [{source}] " + "".join(c if c.isprintable() else " " for c in message)
            if stamp is None:
                unknown.append(text)
            else:
                timed.append((stamp, text))
    if unknown:
        print("以下记录缺少有效时间，单独列出。")
        for text in unknown:
            print("[时间未知]", text)
    for stamp, text in sorted(timed, key=lambda pair: pair[0]):
        print(f"[{stamp.replace(tzinfo=None).isoformat(sep=' ')} UTC]", text)
    if not timed and not unknown:
        print("本次任务尚无新日志，等待下一轮。" if session and view == "--current" else "暂无符合条件的日志。")
