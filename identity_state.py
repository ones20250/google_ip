"""A short-lived, local summary of the enhanced worker's last resolved target."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import tempfile

NAME = "active-identity.json"
FAMILIES = {"4": "active-identity-4.json", "6": "active-identity-6.json"}
# Only the local identifier is saved. Never serialize a UA, a device pool or
# untrusted display text from an optional transport.
_PROFILES = {
    "standard": "标准 HTTP",
    "win-chrome": "上游内置 Chrome（Windows）",
    "mac-chrome": "上游内置 Chrome（macOS）",
    "android-chrome": "上游内置 Chrome（Android）",
    "iphone-safari": "上游内置 Safari（iOS）",
    "win-firefox": "上游内置 Firefox（Windows）",
    "mac-safari": "上游内置 Safari（macOS）",
}


def profile_label(profile):
    return _PROFILES.get(profile) if isinstance(profile, str) else None


_PRESETS = {"standard", "chrome142", "chrome131_android", "safari184_ios", "firefox133", "safari184"}
_FIELDS = {"observed", "country", "expected_country", "mode", "language", "source",
           "exit_id", "family", "profile", "wire"}


def _valid_wire(wire):
    return (isinstance(wire, dict) and set(wire) == {"preset", "ua", "ja3"}
            and isinstance(wire["preset"], str) and wire["preset"] in _PRESETS
            and all(wire[k] is None or (isinstance(wire[k], str)
                    and re.fullmatch(r"[a-f0-9]+", wire[k]) and len(wire[k]) == n)
                    for k, n in (("ua", 64), ("ja3", 32))))


def clear_family(directory, family):
    (directory / FAMILIES[family]).unlink(missing_ok=True)
    current = read(directory)
    if current and current["family"] == family:
        (directory / NAME).unlink(missing_ok=True)


def clear(directory):
    for name in (NAME, *FAMILIES.values()):
        (directory / name).unlink(missing_ok=True)


def _valid_expected(value):
    return value is None or (isinstance(value, str) and re.fullmatch(r"[A-Z]{2}", value) is not None)


def publish(directory: Path, region, exit_id, family, *, profile="standard"):
    import reanchor
    expected = region.get("expected_country")
    if not _valid_expected(expected):
        raise ValueError("期望国家代码无效")
    if not profile_label(profile):
        raise ValueError("未知的任务传输预设")
    record = {
        "observed": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "country": reanchor.geo_code(region),
        "expected_country": expected,
        "mode": region.get("location_source", "preset"),
        "language": reanchor.accept_language(region),
        "source": region["language_source"],
        "exit_id": exit_id,
        "family": family,
        "profile": profile,
    }
    # Never serialize coordinates, IP, interface, cookies or the full command line.
    if directory.is_symlink():
        raise ValueError("运行目录异常")
    directory.mkdir(mode=0o700, exist_ok=True)
    names = [NAME]
    if os.environ.get("REANCHOR_MANAGED") == "1" and os.environ.get("GIP_DUAL_FAMILY") == family:
        names.insert(0, FAMILIES[family])
    for target in names:
        _write(directory, target, record)

    def observe(wire):
        # The supervisor may have cleared the session. Never recreate a
        # cleared slot or attach a measurement to a different worker.
        if _valid_wire(wire):
            for target in names:
                if _read(directory, target) == record:
                    _write(directory, target, dict(record, wire=wire))
    return observe


def _write(directory, target, record):
    fd, name = tempfile.mkstemp(dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream)
        os.replace(name, directory / target)
    finally:
        Path(name).unlink(missing_ok=True)


def snapshot(directory, *, dual):
    """In-memory handoff from a verified live task only, before the old worker stops."""
    result = {}
    slots = {None: NAME}
    if dual:
        slots.update(FAMILIES)
    for family, name in slots.items():
        record = _read(directory, name)
        if record and (family is None or family == record["family"]):
            result[name] = record
    return result


def restore(directory, snapshot):
    if directory.is_symlink():
        raise ValueError("运行目录异常")
    directory.mkdir(mode=0o700, exist_ok=True)
    for name in (NAME, *FAMILIES.values()):
        if name in snapshot and _valid(snapshot[name]):
            _write(directory, name, snapshot[name])


def read(directory: Path, family=None):
    if family is not None:
        if family not in FAMILIES:
            return None
        for name in (FAMILIES[family], NAME):
            record = _read(directory, name)
            if record and record["family"] == family:
                return record
        return None
    return _read(directory, NAME)


def _read(directory, name):
    if directory.is_symlink():
        return None
    try:
        path = directory / name
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        if path.is_symlink():
            return None
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 1024
                    or (hasattr(os, "getuid") and (info.st_uid != os.getuid() or info.st_mode & 0o077))):
                return None
            data = json.loads(stream.read(1025))
        return data if _valid(data) else None
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return None


def _valid(data):
    try:
        return bool(isinstance(data, dict) and data.keys() <= _FIELDS
                    and data["family"] in ("4", "6")
                    and ("wire" not in data or ("profile" in data and _valid_wire(data["wire"])))
                    and ("profile" not in data or profile_label(data["profile"]))
                    and data["mode"] in ("manual", "preset", "ip")
                    and data["source"] in ("manual", "country", "preset", "fallback")
                    and re.fullmatch(r"[A-Z]{2}", data["country"])
                    and _valid_expected(data.get("expected_country"))
                    and re.fullmatch(r"[a-f0-9]{16}", data["exit_id"])
                    and re.fullmatch(r"[a-zA-Z0-9,.;=\-]{1,128}", data["language"])
                    and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00", data["observed"], re.ASCII))
    except (ValueError, TypeError, KeyError):
        return False
