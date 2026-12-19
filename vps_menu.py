"""Interactive front end. Each action acquires its own lock through vps.sh."""

from decimal import Decimal
import json
import math
from pathlib import Path
import subprocess


_MENU = """
Google IP 地区检查
  1  查询公网出口（联网）    2  单次探测       3  限时试跑
  4  查看运行状态            5  运行日志       6  探测历史
  7  停止试跑并保留数据      8  下载并安装浏览器
  9  卸载                    0  退出菜单（后台继续运行）"""

_COMMANDS = {
    "1": ["exits"], "4": ["status"], "5": ["logs"], "6": ["history"],
    "7": ["stop"], "8": ["install", "--browser"],
}


def _region(base: Path) -> str | None:
    data = json.loads((base / "regions.json").read_text(encoding="utf-8"))
    codes = [item["code"] for item in data["regions"]]
    labels = [f"{i:2}. {code}" for i, code in enumerate(codes, 1)]
    for i in range(0, len(labels), 3):
        print("".join(label.ljust(24) for label in labels[i:i + 3]).rstrip())
    while True:
        choice = input("输入地区编号或代码（如 US-Los_Angeles），0 返回 > ").strip().casefold()
        if choice == "0":
            return None
        for i, code in enumerate(codes, 1):
            if choice in (str(i), code.casefold()):
                return code
        print("地区无效，请按上表选择。")


def _coordinate(label: str, limit: int, example: str) -> str | None:
    while True:
        raw = input(f"{label}（例如 {example}，回车返回）> ").strip()
        if not raw:
            return None
        try:
            value = float(raw)
            if math.isfinite(value) and -limit <= value <= limit:
                # argparse can mistake negative exponents for command-line options.
                return format(Decimal(str(value)), "f")
        except ValueError:
            pass
        print(f"{label}必须是 -{limit} 到 {limit} 之间的有限数字。")


def _target(base: Path) -> tuple[str, list[str]] | None:
    print("1 按出口 IP 自动定位（默认）   2 手动输入坐标   3 选择城市   0 返回")
    print("自动定位会查询 ipify 和 ipwho.is，结果仅为城市级估计。")
    while True:
        source = input("选择定位来源 > ").strip() or "1"
        if source == "0":
            return None
        if source == "1":
            return "出口 IP 自动定位", ["--auto-location"]
        if source == "2":
            break
        if source == "3":
            code = _region(base)
            return (code, ["--region", code]) if code else None
        print("请输入 0、1、2 或 3。")

    print("建议使用城市中心坐标，请勿填写家庭住址。以下示例为美国洛杉矶。")
    lat = _coordinate("纬度", 90, "34.0522")
    if lat is None:
        return None
    lon = _coordinate("经度", 180, "-118.2437")
    if lon is None:
        return None
    while True:
        gl = input("两位国家代码（如 US，回车按最近城市）> ").strip()
        if not gl or (len(gl) == 2 and gl.isascii() and gl.isalpha()):
            break
        print("请输入两个英文字母或留空。")
    args = ["--lat", lat, "--lon", lon]
    if gl:
        args.extend(["--gl", gl.upper()])
    return f"坐标 {lat}, {lon}", args


def _check_args(base: Path, trial: bool) -> list[str] | None:
    target = _target(base)
    if not target:
        return None
    region, options = target
    args = ["probe"]
    action = "单次探测"
    if trial:
        while True:
            days = input("试跑天数，回车默认 7 天，0 返回 > ").strip() or "7"
            if days == "0":
                return None
            if days.isascii() and days.isdecimal() and days.strip("0"):
                break
            print("请填写正整数天数。")
        args = ["start", days]
        action = f"后台试跑 {days} 天"
    args.extend(options)

    mode = "1"
    if (base / ".google-ip-vps" / ".browser-ready").is_file():
        print("1 轻量（默认）   2 浏览器   3 浏览器并临时授权定位   0 返回")
        while True:
            mode = input("选择模式 > ").strip() or "1"
            if mode == "0":
                return None
            if mode in ("1", "2", "3"):
                break
            print("请输入 0、1、2 或 3。")
    else:
        print("当前使用轻量模式，可从菜单 8 安装浏览器。")
    if mode in ("2", "3"):
        args.append("--browser")
    if mode == "3":
        args.append("--allow-location")
        print("浏览器会模拟选定坐标并将其提供给 Google 地图，不读取设备实际位置。请勿使用家庭住址。")
    if trial or mode != "1":
        if trial:
            print("试跑中的地图请求可能向 Google 发送目标区域坐标。")
        print("自动搜索可能触发验证码或限流，也可能影响同一出口的其他用户。")
        if input(f"{region} {action}，确认有权运行请输入 1，其他键取消 > ").strip() != "1":
            return None
    return args


def menu(base: Path) -> None:
    try:
        while True:
            print(_MENU)
            choice = input("请选择 > ").strip()
            if choice == "0":
                return
            if choice in ("2", "3"):
                args = _check_args(base, trial=choice == "3")
                if not args:
                    continue
            elif choice == "9":
                print("卸载将停止试跑并删除环境、Cookie、日志和历史。请先备份所需数据。")
                print("一键安装且未改动的源码也将清理，手动安装的源码保留。")
                if input("确认卸载请输入 1，其他键取消 > ").strip() != "1":
                    continue
                if input("此操作无法撤销。再次确认请输入 9 > ").strip() != "9":
                    continue
                args = ["uninstall"]
            elif choice in _COMMANDS:
                args = _COMMANDS[choice]
            else:
                print("请输入菜单中的数字。")
                continue
            result = subprocess.run(["bash", str(base / "vps.sh"), *args], check=False)
            if result.returncode:
                print(f"命令退出码 {result.returncode}，请查看上方提示。")
            elif choice == "9":
                return
    except (EOFError, KeyboardInterrupt):
        print("\n已退出菜单。")
