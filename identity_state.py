"""A short-lived, local summary of the enhanced worker's last resolved target."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import tempfile

NAME = "active-identity.json"


def _valid_expected(value):
    return value is None or (isinstance(value, str) and re.fullmatch(r"[A-Z]{2}", value) is not None)


def publish(directory: Path, region, exit_id, family):
    import reanchor
    expected = region.get("expected_country")
    if not _valid_expected(expected):
        raise ValueError("期望国家代码无效")
    record = {
        "observed": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "country": reanchor.geo_code(region),
        "expected_country": expected,
        "mode": region.get("location_source", "preset"),
        "language": reanchor.accept_language(region),
        "source": region["language_source"],
        "exit_id": exit_id,
        "family": family,
    }
    # Never serialize coordinates, IP, interface, cookies or the full command line.
    if directory.is_symlink():
        raise ValueError("运行目录异常")
    directory.mkdir(mode=0o700, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream)
        os.replace(name, directory / NAME)
    finally:
        Path(name).unlink(missing_ok=True)


def read(directory: Path):
    if directory.is_symlink():
        return None
    try:
        path = directory / NAME
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        if path.is_symlink():
            return None
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 1024
                    or (hasattr(os, "getuid") and (info.st_uid != os.getuid() or info.st_mode & 0o077))):
                return None
            data = json.loads(stream.read(1025))
        if (not isinstance(data, dict) or data["family"] not in ("4", "6")
                or data["mode"] not in ("manual", "preset", "ip")
                or data["source"] not in ("manual", "country", "preset", "fallback")
                or not re.fullmatch(r"[A-Z]{2}", data["country"])
                or not _valid_expected(data.get("expected_country"))
                or not re.fullmatch(r"[a-f0-9]{16}", data["exit_id"])
                or not re.fullmatch(r"[a-zA-Z0-9,.;=\-]{1,128}", data["language"])
                or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00", data["observed"])):
            return None
        return data
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return None
