"""按已核实的出口查询 IP 的近似位置，不保存响应或地址。"""

from ipaddress import ip_address
import json


class LocationError(RuntimeError):
    """仅包含可以直接展示的错误信息。"""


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
        raise LocationError("定位服务看到的出口 IP 与预期地址不符。")
    country = data.get("country_code")
    if not (isinstance(country, str) and len(country) == 2 and country.isascii() and country.isalpha()):
        raise LocationError("IP 定位服务返回的国家代码无效。")
    return {
        "lat": _coordinate(data.get("latitude"), 90),
        "lon": _coordinate(data.get("longitude"), 180),
        "gl": country.upper(),
    }
