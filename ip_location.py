"""按已核实的出口查询 IP 的近似位置，不保存响应或地址。"""

import filecmp
from functools import lru_cache
from ipaddress import ip_address
import json
import os
from pathlib import Path
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


_ZONE_ROOT = Path("/usr/share/zoneinfo")
_LOCALTIME = Path("/etc/localtime")


def valid_timezone(value) -> str | None:
    """只接受本机时区库可加载的时区名，不接受任意路径或 POSIX 规则。"""
    if not (isinstance(value, str) and 0 < len(value) <= 128
            and re.fullmatch(r"[A-Za-z][A-Za-z0-9_+-]*(?:/[A-Za-z0-9_+-]+)*", value)):
        return None
    if value.split("/", 1)[0] in {"localtime", "posix", "posixrules", "right"}:
        return None
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None
    return value


def system_timezone() -> str | None:
    """读取当前进程的时区来源。未能验证名字时不根据当前 UTC 偏移猜测。"""
    if "TZ" in os.environ:
        value = os.environ["TZ"].removeprefix(":")
        if value in ("", "UTC0", "GMT0"):
            return valid_timezone("Etc/UTC")
        if value != str(_LOCALTIME):
            if os.environ.get("TZDIR", str(_ZONE_ROOT)) != str(_ZONE_ROOT):
                return None
            return valid_timezone(value.removeprefix(str(_ZONE_ROOT) + "/"))
    try:
        target = _LOCALTIME.resolve(strict=True)
        if target.is_relative_to(_ZONE_ROOT):
            return valid_timezone(target.relative_to(_ZONE_ROOT).as_posix())
        if target != _LOCALTIME or not target.is_file():
            return None
        # 某些系统复制了时区文件。仅在文件内容相同时采用 /etc/timezone 的名称。
        name = valid_timezone(Path("/etc/timezone").read_text(encoding="ascii").strip())
        if name and filecmp.cmp(target, _ZONE_ROOT / name, shallow=False):
            return name
    except (OSError, RuntimeError, ValueError):
        pass
    return None


@lru_cache(maxsize=1)
def _aliases():
    # 精简系统可能仅保留编译后的时区文件。
    links = {"UTC": "Etc/UTC", "UCT": "Etc/UTC", "US/Pacific": "America/Los_Angeles"}
    try:
        with (_ZONE_ROOT / "tzdata.zi").open(encoding="utf-8") as stream:
            for line in stream:
                parts = line.split()
                if len(parts) >= 3 and parts[0] in ("L", "Link"):
                    links[parts[2]] = parts[1]
    except (OSError, UnicodeError):
        pass
    return links


def timezone_match(a, b) -> bool | None:
    """比较 IANA 名称及其别名，两地当前偏移相同不足以证明时区相同。"""
    if not valid_timezone(a) or not valid_timezone(b):
        return None
    links = _aliases()
    return links.get(a, a) == links.get(b, b)


class LocationError(RuntimeError):
    """仅包含可以直接展示的错误信息。"""


class ExitMismatch(LocationError):
    """两个服务均返回合法的 IP 地址，但实际地址不同。"""


def _address(value):
    if isinstance(value, str) and "%" not in value:
        try:
            return ip_address(value)
        except ValueError:
            pass
    raise LocationError("无法核实出口 IP，地址格式无效。")


def _coordinate(value, limit: int) -> float:
    # JSON 布尔值不是坐标。闭区间比较也会拒绝 NaN 和正负无穷。
    if type(value) not in (int, float) or not -limit <= value <= limit:
        raise LocationError("IP 定位服务返回的经纬度无效。")
    return float(value)


def lookup(transport, expected_ip: str) -> dict:
    """仅查询本次连接的出口，不将预期 IP 拼入请求。"""
    expected = _address(expected_ip)
    try:
        status, _, text, _ = transport.get("https://ipwho.is/", allow_redirects=False)
    except Exception:
        raise LocationError("IP 定位请求失败，请检查网络连接。") from None
    if status == 429:
        raise LocationError("IP 定位服务已限流，请稍后再试。")
    if status != 200:
        raise LocationError("IP 定位服务请求失败，请检查网络或稍后再试。")

    try:
        data = json.loads(text)
    except (TypeError, ValueError, RecursionError):
        raise LocationError("IP 定位服务返回的数据格式无效。") from None
    if not isinstance(data, dict) or data.get("success") is not True:
        raise LocationError("IP 定位服务未能确定出口位置。")
    if _address(data.get("ip")) != expected:
        raise ExitMismatch("定位服务看到的出口 IP 与预期地址不符。")
    country = data.get("country_code")
    if not (isinstance(country, str) and len(country) == 2 and country.isascii() and country.isalpha()):
        raise LocationError("IP 定位服务返回的国家代码无效。")
    point = {
        "lat": _coordinate(data.get("latitude"), 90),
        "lon": _coordinate(data.get("longitude"), 180),
        "gl": country.upper(),
    }
    zone = data.get("timezone")
    if isinstance(zone, dict) and (name := valid_timezone(zone.get("id"))):
        point["timezone"] = name
    return point
