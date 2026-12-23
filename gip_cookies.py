"""Bounded storage for explicitly enabled, unauthenticated HTTP preferences."""

from contextlib import contextmanager
from http.cookiejar import Cookie, CookieJar, DefaultCookiePolicy
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from urllib.parse import urlsplit

import gip_history


FILE = "anonymous-preferences.json"
TTL = 24 * 3600
MAX_BYTES = 128 * 1024
MAX_PROFILES = 32
MAX_COOKIES = 12
_PARENTS = {
    "google.com": "google.com",
    "www.google.com": "google.com",
    "news.google.com": "google.com",
    "google.com.hk": "google.com.hk",
    "www.google.com.hk": "google.com.hk",
}
_KEY = re.compile(r"[0-9a-f]{64}")
# A default cookie path can contain a map query or coordinates. Never persist
# user-controlled path segments or broaden a narrower path to the root.
_PATHS = frozenset(("/", "/search", "/home", "/maps", "/maps/", "/maps/search", "/maps/search/"))
# RFC 6265 cookie-octet. In particular reject header delimiters and controls.
_VALUE = re.compile(r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]{1,2048}")


class _OriginPolicy(DefaultCookiePolicy):
    """Keep Domain intact for replacement/deletion without allowing sibling hosts."""

    def __init__(self, origin):
        super().__init__()
        self.origin = origin

    def _same(self, request):
        parts = urlsplit(request.get_full_url())
        return (parts.scheme, parts.hostname, parts.port) == self.origin and parts.username is None

    def return_ok(self, cookie, request):
        return self._same(request) and super().return_ok(cookie, request)

    def set_ok(self, cookie, request):
        return self._same(request) and super().set_ok(cookie, request)


def _valid(row, now):
    if not isinstance(row, list) or len(row) != 7:
        return False
    host, port, domain, path, name, value, expires = row
    return (isinstance(host, str) and host in _PARENTS
            and (port is None or type(port) is int and port == 443)
            and domain in (host, "." + host, "." + _PARENTS[host])
            and isinstance(path, str) and path in _PATHS
            and name in ("NID", "PREF") and isinstance(value, str) and _VALUE.fullmatch(value)
            and type(expires) is int and now < expires <= now + TTL)


def _collect(jars, now):
    rows = []
    for origin, jar in jars.items():
        if (not isinstance(origin, tuple) or len(origin) != 3 or origin[0] != "https"
                or not isinstance(jar, CookieJar)):
            continue
        for cookie in jar:
            if (cookie.version != 0 or cookie.discard or type(cookie.expires) is not int
                    or cookie.port is not None
                    or any(field.lower() == "partitioned" for field in cookie._rest)):
                continue
            row = [origin[1], origin[2], cookie.domain, cookie.path, cookie.name,
                   cookie.value, min(cookie.expires, now + TTL)]
            if _valid(row, now):
                rows.append(row)
                if len(rows) >= MAX_COOKIES:
                    return rows
    return rows


@contextmanager
def _store(state):
    # The caller holds the manager lock. Pin the state directory on Linux even
    # while writing a temporary file and atomically replacing its predecessor.
    directory = Path(state)
    fd = None
    try:
        if sys.platform == "linux":
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            directory = Path(f"/proc/self/fd/{fd}")
            info = os.fstat(fd)
        else:
            info = directory.lstat()
        if (not stat.S_ISDIR(info.st_mode) or
                (hasattr(os, "getuid") and (info.st_uid != os.getuid() or info.st_mode & 0o022))):
            raise OSError("unsafe state directory")
        path = directory / FILE
        try:
            info = path.lstat()
        except FileNotFoundError:
            pass
        else:
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                    (hasattr(os, "getuid") and (info.st_uid != os.getuid() or info.st_mode & 0o077))):
                raise OSError("unsafe preference file")
        yield path
    finally:
        if fd is not None:
            os.close(fd)


def _read(path, now):
    data = gip_history.read_json(path, limit=MAX_BYTES, private=True)
    profiles = data.get("profiles")
    if data.get("version") != 1 or not isinstance(profiles, dict) or len(profiles) > MAX_PROFILES:
        return {}
    result = {}
    for key, entries in profiles.items():
        if not _KEY.fullmatch(key) or not isinstance(entries, list) or len(entries) > MAX_COOKIES:
            continue
        rows = [row for row in entries if _valid(row, now)]
        if rows:
            result[key] = rows
    return result


def load(state, key):
    """Read only the requested profile. Never import browser or legacy cookie files."""
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        return {}
    try:
        with _store(state) as path:
            rows = _read(path, int(time.time())).get(key, [])
    except OSError:
        return {}
    jars = {}
    for host, port, domain, path, name, value, expires in rows:
        origin = ("https", host, port)
        jar = jars.setdefault(origin, CookieJar(_OriginPolicy(origin)))
        explicit = domain.startswith(".")
        jar.set_cookie(Cookie(0, name, value, None, False, domain, explicit, explicit, path, True,
                              True, expires, False, None, None, {"HttpOnly": None}))
    return jars


def save(state, key, jars):
    """Replace the whole profile, including an empty jar after server-side deletion."""
    if not isinstance(key, str) or not _KEY.fullmatch(key) or not isinstance(jars, dict):
        return False
    try:
        state = Path(state)
        state.mkdir(mode=0o700, exist_ok=True)
        with _store(state) as path:
            now = int(time.time())
            profiles = _read(path, now)
            previous = {tuple(row[:-1]): row[-1] for row in profiles.pop(key, [])}
            rows = _collect(jars, now)
            if rows:
                for row in rows:
                    row[-1] = min(row[-1], previous.get(tuple(row[:-1]), row[-1]))
                profiles[key] = rows
            if not profiles:
                path.unlink(missing_ok=True)
                return True
            data = {"version": 1, "profiles": profiles}
            while len(profiles) > MAX_PROFILES or len(json.dumps(data)) > MAX_BYTES:
                del profiles[next(iter(profiles))]
            gip_history.save_json(path, data)
        return True
    except (OSError, ValueError, TypeError):
        return False


def clear(state):
    """Clear only this cache. Do not remove the state directory or other records."""
    try:
        with _store(state) as path:
            path.unlink(missing_ok=True)
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False
