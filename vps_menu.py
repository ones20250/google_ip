"""Interactive front end. Each action acquires its own lock through vps.sh."""

from datetime import datetime, timezone
from decimal import Decimal
import json
import math
import os
from pathlib import Path
import subprocess


_MENU = """
Google IP 地区检查
  1  查询公网出口（联网）    2  单次探测       3  默认出口后台运行（HTTP）
  4  查看运行状态            5  运行日志（按时间排序）   6  探测历史
  7  停止运行并保留数据      8  安装或修复 Chromium
  9  卸载整个工具           10  HTTP 核对当前出口与运行环境（联网）
 11  查看地区变化报告（双栈 24 / 72 小时、7 天，本机）
 12  双栈后台运行（IPv4 和 IPv6 轮流检查，仅 HTTP）
 13  HTTP 和 Chromium 联合自检（联网）    14  单独卸载 Chromium
 15  查看词库状态（离线）                 16  查看运行质量（离线）
 17  开机自启（默认开启，查看或修改）
 18  检查更新（联网）                     19  一键更新并继续运行
 20  手动恢复上次任务（保留原截止时间）
 21  一键脱敏诊断（离线，可复制分享）    22  单独核验 Google 首页跳转（联网）
 23  上游兼容模式（默认开启，查看、切换、清理 Cookie）
 24  快速检查双栈搜索跳转（联网，空闲或轮次之间）
 25  双栈兼容模式搜索终页核验（联网，无后台 Cookie）
 26  Chromium 核验搜索渲染结果（联网，仅系统默认出口）
  0  退出菜单（后台继续运行）

选项 10 和 13 会查询 ipify 和 ipwho.is。仅检查本机可用 gip identity --offline。
选项 13 在浏览器出口一致时自动适配临时会话的语言和时区，不改系统设置。
选项 3、10、12 不启动浏览器。按 8 安装 Chromium 后，可在 2、13 或 26 手动使用。
选项 24、25、26 可在轮次之间运行，时间或内存不足时自动取消，不改变后台计划。
后台运行时可直接选 10、11、15、16、17、18、19、21、23。选项 2、8、13、14、22 仅在后台停止时可用。
按国家或地区查看词库状态，可在终端输入 gip keywords US（以美国为例）。"""

_COMMANDS = {
    "1": ["exits"], "4": ["status"], "5": ["logs"], "6": ["history"],
    "7": ["stop"], "8": ["install", "--browser"], "10": ["identity"],
    "11": ["report"], "13": ["identity", "--browser"],
    "15": ["keywords"], "16": ["quality"], "18": ["check-update"], "21": ["diagnose"],
}


def _browser_ready(base: Path) -> bool:
    return (base / ".google-ip-vps" / ".browser-ready").is_file()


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


def _country(label: str) -> str | None:
    while True:
        code = input(f"{label}代码（如 US，0 返回）> ").strip()
        if code == "0":
            return None
        if len(code) == 2 and code.isascii() and code.isalpha():
            return "GB" if code.upper() == "UK" else code.upper()
        print("请填写两位英文字母。")


def _target(base: Path) -> tuple[str, list[str]] | None:
    print("1 按出口 IP 自动定位（默认）   2 手动输入坐标   3 选择城市")
    print("4 自动定位并固定期望国家（例如美国 US）   0 返回")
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
        if source == "4":
            country = _country("期望国家或地区")
            if not country:
                return None
            return f"出口 IP 自动定位，期望国家 {country}", ["--auto-location", "--expect-country", country]
        print("请输入 0 到 4 之间的数字。")

    print("建议使用城市中心坐标，请勿填写家庭住址。以下示例为美国洛杉矶。")
    lat = _coordinate("纬度", 90, "34.0522")
    if lat is None:
        return None
    lon = _coordinate("经度", 180, "-118.2437")
    if lon is None:
        return None
    gl = _country("手动坐标所属国家或地区")
    if not gl:
        return None
    return f"手动坐标（{gl}）", ["--lat", lat, "--lon", lon, "--gl", gl]


def _number(prompt: str, low: int, high: int, default: int | None) -> int | None:
    while True:
        raw = input(prompt).strip()
        if not raw:
            return default
        if len(raw) <= len(str(high)) and raw.isascii() and raw.isdecimal():
            value = int(raw)
            if low <= value <= high and (value or raw == "0"):
                return value
        print(f"请输入 {low} 到 {high} 之间的整数。")


def _start_args(*, dual_stack: bool = False) -> tuple[str, list[str]] | None:
    limit = (datetime.max.date() - datetime.now(timezone.utc).date()).days
    days = _number("运行天数（回车持续运行，0 返回）> ", 0, limit, None)
    if days == 0:
        return None
    args = ["start"]
    action = "后台持续运行"
    if days is not None:
        args.append(str(days))
        action = f"后台运行 {days} 天"
    if dual_stack:
        args.append("--dual-stack")
        action = "双栈轻量模式，" + action
        print("下方设置的是每轮间隔。按推荐值，每条线路约 40–46 分钟检查一次。")
    print("1 推荐（每 20 分钟再随机延迟 0–180 秒）   2 自定义   0 返回")
    while True:
        choice = input("运行间隔（回车使用推荐值）> ").strip() or "1"
        if choice == "0":
            return None
        if choice == "1":
            return action, args
        if choice == "2":
            break
        print("请输入 0、1 或 2。")
    interval = _number("基础间隔（1–1440 分钟，默认 20）> ", 1, 1440, 20)
    jitter = _number("额外随机延迟上限（0–3600 秒，默认 180，0 关闭）> ", 0, 3600, 180)
    args.extend(["--interval-minutes", str(interval), "--jitter-seconds", str(jitter)])
    delay = f"再随机延迟 0–{jitter} 秒" if jitter else "关闭随机延迟"
    print(f"每轮从开始计时，基础间隔 {interval} 分钟，{delay}。")
    return action, args


def _check_args(base: Path, background: bool, *, dual_stack: bool = False) -> list[str] | None:
    if dual_stack:
        print("每轮只用一条线路，先 IPv4 后 IPv6，轮流检查，不启动浏览器。")
        print("出口首查连接不通时，重试一次再检查同族备用地址。仍不通就跳过，下一轮检查另一条线路。")
        print("两条线路接连不通，或任意一条访问受限，整个任务都会停止。")
        print("已识别的普通 302 仍会核对地区。连续 3 轮只有这类跳转且地区未达标或待确认，暂缓该线路一次。")
    elif background:
        print("后台使用系统默认出口，仅用轻量 HTTP，不启动浏览器。单次浏览器探测请选菜单 2。")
    target = _target(base)
    if not target:
        return None
    region, options = target
    args = ["probe"]
    action = "单次探测"
    if background:
        schedule = _start_args(dual_stack=dual_stack)
        if not schedule:
            return None
        action, args = schedule
    args.extend(options)

    mode = 1
    if not dual_stack and _browser_ready(base):
        # Keep the former mode prompt so a previous browser choice (2) cannot grant coordinate sharing.
        if background:
            print("1 继续设置 HTTP 后台（默认）   0 返回")
            mode = _number("是否继续 > ", 0, 1, 1)
        else:
            print("1 轻量 HTTP（默认）   2 浏览器   3 浏览器并临时授权定位   0 返回")
            mode = _number("选择模式 > ", 0, 3, 1)
        if mode == 0:
            return None
    elif not background:
        print("当前使用轻量模式，可从菜单 8 安装浏览器。")
    if mode in (2, 3):
        args.append("--browser")
    if mode == 3:
        args.append("--allow-location")
        print("浏览器会模拟选定坐标并将其提供给 Google 地图，不读取设备实际位置。请勿使用家庭住址。")
    if background or mode != 1:
        print("自动搜索可能触发验证码或限流，也可能影响同一出口的其他用户。")
        if background:
            print("菜单 23 可关闭默认的上游兼容模式。开启时可能向 Google 香港站发送同一搜索词，"
                  "并在本机保存最长使用 24 小时的偏好 Cookie。授权的地图请求会在基准位置附近偏移。")
            print("一键安装版将运行参数（含手动坐标）存入本机私有文件。停止后可在 20 恢复或清除。自启开关见 17。")
            print("1 运行，普通 HTTP 地图请求不发送坐标（推荐）")
            print("2 运行，同意普通 HTTP 地图请求向 Google 发送坐标。请勿使用家庭住址。")
            choice = input(f"{region} {action}，确认有权运行请选择 1 或 2，其他键取消 > ").strip()
            if choice == "2":
                args.append("--share-coordinates")
            elif choice != "1":
                return None
        elif input(f"{region} {action}，确认有权运行请输入 1，其他键取消 > ").strip() != "1":
            return None
    return args


def menu(base: Path) -> None:
    try:
        while True:
            print(_MENU)
            choice = input("请选择 > ").strip()
            if choice == "0":
                return
            command = ["bash", str(base / "vps.sh")]
            if choice in ("2", "3", "12"):
                args = _check_args(base, background=choice != "2", dual_stack=choice == "12")
                if not args:
                    continue
            elif choice == "9":
                print("卸载将停止运行并删除环境、Cookie、日志和历史。请先备份所需数据。")
                print("一键安装且未改动的源码也将清理，手动安装的源码保留。")
                if os.environ.get("GIP_ROOT_MENU") == "1":
                    print("专属目录清空后也会移除 gip-runner 系统账号和 gip 命令。")
                if input("此操作无法撤销。确认卸载请输入 9，其他键取消 > ").strip() != "9":
                    continue
                args = ["uninstall"]
            elif choice == "14":
                print("清理本工具的独立 Chromium、浏览器私有运行库和缓存。保留轻量功能、日志和历史。")
                if input("确认单独卸载 Chromium 请输入 14，其他键取消 > ").strip() != "14":
                    continue
                args = ["browser-uninstall"]
            elif choice == "13" and not _browser_ready(base):
                print("Chromium 未就绪，请先选菜单 8 安装或修复。只做 HTTP 自检请选 10。")
                continue
            elif choice == "17":
                status = subprocess.run([*command, "autostart"], check=False)
                if status.returncode:
                    print(f"命令退出码 {status.returncode}，请查看上方提示。")
                    continue
                print("开机后随机等待 1–3 分钟，按原配置恢复你手动启动且重启前仍在运行的后台任务。")
                print("手动停止、保护停止或已到期的任务不会恢复。修改设置不影响当前任务。")
                setting = _number("1 开启   2 关闭   0 返回 > ", 0, 2, 0)
                if not setting:
                    continue
                args = ["autostart", "on" if setting == 1 else "off"]
            elif choice == "19":
                print("从公开仓库 main 更新。保留历史和配置，仅续跑正在运行的任务，原截止时间不变。")
                print("如本轮尚未完成，更新会等待。请保持终端连接。")
                if input("1 更新   其他键取消 > ").strip() != "1":
                    continue
                args = ["update"]
            elif choice == "20":
                if subprocess.run([*command, "status"], check=False).returncode:
                    continue
                print("请先核实停止原因。恢复沿用原配置及已有坐标授权，停机时间不顺延。")
                selection = input("1 手动恢复   2 清除手动恢复记录并保留历史   其他键返回 > ").strip()
                if selection == "1":
                    args = ["resume"]
                elif selection == "2" and input("确认清除恢复记录请输入 2 > ").strip() == "2":
                    args = ["resume", "--forget"]
                else:
                    continue
            elif choice == "22":
                print("核对 ipify 和 Google 首页，若跳到香港站才独立检查该站首页。不提交搜索词和坐标。")
                version = input("1 IPv4   2 IPv6   其他键返回 > ").strip()
                if version not in ("1", "2"):
                    continue
                args = ["check-google", "--ipv4" if version == "1" else "--ipv6"]
            elif choice == "23":
                if subprocess.run([*command, "compat"], check=False).returncode:
                    continue
                choice_compat = input("1 开启并同意上述请求和本地保存   2 关闭并清理 Cookie   其他键返回 > ").strip()
                if choice_compat not in ("1", "2"):
                    continue
                args = ["compat", "on" if choice_compat == "1" else "off"]
            elif choice in ("24", "25", "26"):
                if choice == "26":
                    if not _browser_ready(base):
                        print("独立 Chromium 未安装。请在后台停止后通过菜单 8 安装。")
                        continue
                    print("临时 Chromium 用默认出口搜索一次 weather，可能跳转香港站。不授权定位，不写入后台历史。")
                else:
                    mode = "兼容 HTTP，ipify 查询出口，独立选择预设" if choice == "25" else "标准 HTTP"
                    print(f"使用{mode}，IPv4、IPv6 各搜索一次 weather，可能跟随至香港站。不写入后台历史。")
                country = _country("搜索国家或地区")
                if not country:
                    continue
                args = ["check-search", country] + {"24": [], "25": ["--compat"], "26": ["--browser"]}[choice]
            elif choice in _COMMANDS:
                args = _COMMANDS[choice]
            else:
                print("请输入菜单中的数字。")
                continue
            if any(arg.split("=", 1)[0] in ("--lat", "--lon", "--expect-ip") for arg in args):
                # Keep coordinates and addresses out of the shell and worker command lines.
                result = subprocess.run([*command, "--private"], input=json.dumps(args), text=True, check=False)
            else:
                result = subprocess.run([*command, *args], check=False)
            if choice in ("10", "13", "24", "25", "26") and result.returncode in (3, 4):
                print("请参考上方核对结果，检查不会更改系统或后台任务。")
            elif result.returncode:
                print(f"命令退出码 {result.returncode}，请查看上方提示。")
            elif choice == "19":
                print("本次检查或更新已结束，请输入 gip 打开当前版本的菜单。")
                return
            elif choice == "9":
                if os.environ.get("GIP_ROOT_MENU") == "1":
                    raise SystemExit(79)  # distinct from normal exit, EOF and cancellation
                return
    except (EOFError, KeyboardInterrupt):
        print("\n已退出菜单。")
