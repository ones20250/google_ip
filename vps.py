"""Manage a bounded Linux VPS trial without installing a service or editing cron."""

import argparse
import ipaddress
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
from vps_children import child_guard
import vps_source

HOME = BASE / ".google-ip-vps"
OWNER = HOME / ".owner"
MARKER = "google-ip-vps-v1\n"
STATE = HOME / "state"
PYTHON = HOME / "venv/bin/python"
STOP = HOME / "stop"
UNTIL = HOME / "until"
HALTED = HOME / "halted"
BROWSER_READY = HOME / ".browser-ready"
INTERVAL = 20 * 60

HELP = """~/google-ip/vps.sh                      打开中文菜单
bash vps.sh setup                       首次安装专用副本，卸载时核对并清除未改源码
bash vps.sh install                     安装隔离环境，不启动任务
bash vps.sh install --browser           加装独立 Chromium 及离线启动检查
bash vps.sh exits                       查看 IPv4、IPv6 和默认出口
bash vps.sh regions                     查看地区列表
bash vps.sh probe                       按 IP 出口定位并探测一次
bash vps.sh start 7                     按出口定位，后台试跑 7 天
bash vps.sh probe --region US-Los_Angeles  按洛杉矶预设探测
bash vps.sh probe --lat 34.0522 --lon -118.2437 --gl US  手动设置经纬度
bash vps.sh upstream regions            调用上游原脚本，使用独立数据目录
bash vps.sh status                      查看状态与计划结束时间
bash vps.sh logs                        查看运行日志和错误
bash vps.sh history                     查看最近的探测记录
bash vps.sh stop                        停止后台任务，保留数据
bash vps.sh uninstall                   停止并删除本副本的环境和全部试跑数据
probe、run、start 可加 --expect-ip 地址、--browser 和 --allow-location。
浏览器仅用系统路由，不能配合 --bind。定位需显式开启，每次临时授权。
"""


def managed(create=False):
    if HOME.is_symlink():
        raise SystemExit("拒绝操作符号链接目录")
    if not HOME.exists():
        if not create:
            return False
        HOME.mkdir(mode=0o700)
        OWNER.write_text(MARKER, encoding="ascii")
    if (not HOME.is_dir() or HOME.stat().st_uid != os.getuid()
            or OWNER.is_symlink() or not OWNER.is_file()
            or OWNER.read_text(encoding="ascii") != MARKER):
        raise SystemExit(f"拒绝操作非本工具创建或非当前用户的目录 {HOME}")
    return True


def lock(fd):
    import fcntl
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def runtime_environment():
    # Keep Playwright, Chrome, pip and font caches under this copy, even if interrupted.
    for name in ("profile", "tmp", "browsers"):
        directory = HOME / name
        if directory.is_symlink():
            raise SystemExit("运行目录不能是符号链接")
        directory.mkdir(mode=0o700, exist_ok=True)
    profile = HOME / "profile"
    os.environ.update(HOME=str(profile), TMPDIR=str(HOME / "tmp"),
                      PLAYWRIGHT_BROWSERS_PATH=str(HOME / "browsers"),
                      XDG_CACHE_HOME=str(profile / ".cache"), XDG_CONFIG_HOME=str(profile / ".config"),
                      XDG_DATA_HOME=str(profile / ".local/share"), XDG_STATE_HOME=str(profile / ".local/state"))


def active_file():
    fd = os.open(HOME / "active.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
        os.close(fd)
        raise SystemExit("拒绝使用异常的运行锁文件")
    return os.fdopen(fd, "r+b")


def clear_runtime():
    vps_source.reject_mounts(HOME)
    if not managed() or HOME.is_mount():
        raise SystemExit("无法确认运行目录归属")
    if not os.access(BASE, os.W_OK):
        raise SystemExit("源码目录不可写，无法卸载。请检查权限后重试。")
    identity = HOME.stat()
    # If cleanup fails, retain the ownership marker so the user can retry.
    for item in HOME.iterdir():
        if item != OWNER:
            if not item.is_symlink() and item.is_dir():
                shutil.rmtree(item)
            else:
                item.unlink()
    OWNER.unlink()
    try:
        HOME.rmdir()
    except OSError:
        if not HOME.is_symlink() and HOME.exists() and os.path.samestat(identity, HOME.stat()):
            with OWNER.open("x", encoding="ascii") as marker:
                marker.write(MARKER)
        raise
    if os.path.lexists(HOME):
        raise SystemExit("卸载检查失败，运行目录仍存在。")


def check_env():
    if not PYTHON.is_file():
        raise SystemExit("请先运行 bash vps.sh install")
    subprocess.run([PYTHON, "-I", "-B", "-c",
                    "from curl_cffi import requests; from curl_cffi.const import CurlOpt, CurlIpResolve"],
                   check=True)


def install_wheels(name):
    subprocess.run([PYTHON, "-I", "-B", "-m", "pip", "--isolated", "--no-cache-dir",
                    "--disable-pip-version-check", "--no-input", "install", "--no-deps",
                    "--only-binary=:all:", "--require-hashes", "-r", BASE / name], check=True)


def install(browser=False):
    if sys.version_info < (3, 10) or sys.implementation.name != "cpython":
        raise SystemExit("需要 CPython 3.10+ 和 venv")
    if (HOME / "venv").is_symlink() or STATE.is_symlink():
        raise SystemExit("拒绝使用链接作为虚拟环境或状态目录")
    STATE.mkdir(mode=0o700, exist_ok=True)
    ready = HOME / ".ready"
    ready.unlink(missing_ok=True)
    subprocess.run([sys.executable, "-I", "-B", "-m", "venv", HOME / "venv"], check=True)
    install_wheels("requirements-vps.txt")
    check_env()
    ready.touch()
    if browser:
        BROWSER_READY.unlink(missing_ok=True)
        install_wheels("requirements-browser.txt")
        subprocess.run([PYTHON, "-I", "-B", "-m", "playwright", "install",
                        "--only-shell", "chromium"], check=True)
        # An empty launch checks shared libraries and sandbox support without network access.
        subprocess.run([PYTHON, "-I", "-B", "-c",
                        "from playwright.sync_api import sync_playwright\n"
                        "with sync_playwright() as pw:\n"
                        "    pw.chromium.launch(chromium_sandbox=True).close()"], check=True)
        BROWSER_READY.touch()
    print("安装完成，尚未启动。执行 bash vps.sh regions 查看地区。")


def schedule(args, original=False):
    parser = argparse.ArgumentParser(prog="bash vps.sh start", allow_abbrev=False)
    parser.add_argument("days", type=int, help="试跑天数")
    target = parser.add_mutually_exclusive_group(required=original)
    target.add_argument("--region")
    target.add_argument("--lat", type=float)
    if not original:
        target.add_argument("--auto-location", action="store_true")
    parser.add_argument("--lon", type=float)
    parser.add_argument("--gl")
    parser.add_argument("--hl")
    parser.add_argument("--bind")
    parser.add_argument("--expect-ip", type=ipaddress.ip_address)
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--allow-location", action="store_true")
    ip = parser.add_mutually_exclusive_group()
    ip.add_argument("--ip-version", choices=["4", "6"])
    ip.add_argument("--ipv4", action="store_true")
    ip.add_argument("--ipv6", action="store_true")
    opts = parser.parse_args(args)
    if original and (opts.browser or opts.allow_location or opts.expect_ip):
        parser.error("上游原版不支持浏览器或出口锁定参数")
    if opts.allow_location and not opts.browser:
        parser.error("--allow-location 需要 --browser")
    if opts.browser and opts.bind:
        parser.error("Chromium 不能使用 --bind")
    family = "4" if opts.ipv4 else "6" if opts.ipv6 else opts.ip_version
    if opts.expect_ip and family and str(opts.expect_ip.version) != family:
        parser.error("--expect-ip 与指定协议族不一致")
    if opts.days <= 0:
        parser.error("天数须为正整数")
    if opts.region is not None:
        regions = json.loads((BASE / "regions.json").read_text(encoding="utf-8"))
        if opts.region not in {r["code"] for r in regions["regions"]}:
            parser.error("未知地区，请用 regions 确认")
        if opts.lon is not None or opts.gl or opts.hl:
            parser.error("--lon、--gl、--hl 仅用于坐标模式")
    elif opts.lat is None:
        if opts.lon is not None or opts.gl is not None or opts.hl is not None:
            parser.error("--lon、--gl、--hl 需要同时指定 --lat")
    elif (opts.lon is None or not -90 <= opts.lat <= 90 or not -180 <= opts.lon <= 180):
        parser.error("请指定有效的 --lat 和 --lon")
    if opts.gl is not None and not (len(opts.gl) == 2 and opts.gl.isascii() and opts.gl.isalpha()):
        parser.error("--gl 需要两位国家代码")
    if not args[0].isdecimal():
        parser.error("请将试跑天数放在 start 之后、地区选项之前")
    return opts.days, args[1:]


def command(args, original=False):
    script = "reanchor_upstream.py" if original else "reanchor.py"
    return [PYTHON, "-I", "-B", BASE / script, *args]


def supervise(args, deadline, active, original=False):
    # Only the supervisor signals its own child. Never kill a PID read from disk.
    while time.monotonic() < deadline and not STOP.exists():
        started = time.monotonic()
        with child_guard(), subprocess.Popen(command(["run", *args], original), pass_fds=(active,),
                                             stdout=subprocess.DEVNULL) as job:
            while job.poll() is None:
                if STOP.exists() or time.monotonic() >= deadline:
                    job.terminate()
                    try:
                        job.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        job.kill()
                        job.wait()
                    return
                time.sleep(1)
            if job.returncode:
                print(f"{datetime.now(timezone.utc).isoformat()} 运行退出码 {job.returncode}",
                      file=sys.stderr, flush=True)
                if job.returncode == 3:
                    HALTED.touch()
                    return
        # Keep the upstream cron cadence. Missed slots never accumulate.
        next_run = started + INTERVAL
        while next_run <= time.monotonic():
            next_run += INTERVAL
        while time.monotonic() < min(next_run, deadline) and not STOP.exists():
            time.sleep(1)


def launch(args, active, control, original=False):
    days, options = schedule(args, original)
    seconds = days * 86400
    deadline = time.monotonic() + seconds
    end = datetime.fromtimestamp(time.time() + seconds, timezone.utc).isoformat(timespec="seconds")
    STOP.unlink(missing_ok=True)
    HALTED.unlink(missing_ok=True)
    UNTIL.write_text(end, encoding="ascii")
    with open(os.devnull, "r+") as null, (HOME / "worker.log").open("a") as errors:
        pid = os.fork()
        if pid == 0:
            try:
                os.close(control)
                os.setsid()
                os.dup2(null.fileno(), 0)
                os.dup2(null.fileno(), 1)
                os.dup2(errors.fileno(), 2)
                supervise(options, deadline, active, original)
            except BaseException:
                import traceback
                traceback.print_exc(file=errors)
                errors.flush()
                os._exit(1)
            os._exit(0)
    print(f"已启动后台试跑，计划结束时间 {end}。用 bash vps.sh status 查看。")


def stop(active):
    if lock(active):
        return
    STOP.touch()
    for _ in range(100):
        if lock(active):
            return
        time.sleep(0.1)
    raise SystemExit("任务仍在运行，未删除任何数据。请稍后重试。")


def tail(path):
    if path.is_file():
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line in deque(stream, 20):
                print(line.rstrip())


def dispatch(action, args, control, original=False):
    first = action == "setup"
    checkout = vps_source.record_install(BASE, HOME) if first else None
    if first:
        action = "install"
    if not managed(create=action == "install"):
        if action in ("stop", "status", "uninstall"):
            print("未安装，无后台任务。")
            return
        raise SystemExit("请先运行 bash vps.sh install")
    if first:
        (HOME / "checkout.json").write_text(json.dumps(checkout), encoding="utf-8")
    state = HOME / "upstream" if original else STATE
    os.environ["REANCHOR_HOME"] = str(state)
    for path in (STATE, state, HOME / "venv", HOME / "worker.log", STOP, UNTIL, HALTED,
                 BROWSER_READY, HOME / ".ready", state / "reanchor.log", state / "probe_history.jsonl"):
        if path.is_symlink():
            raise SystemExit("拒绝访问链接文件 " + path.name)
    if action == "history":
        return tail(state / "probe_history.jsonl")
    if action == "logs":
        tail(state / "reanchor.log")
        return tail(HOME / "worker.log")
    with active_file() as file:
        active = file.fileno()
        if action in ("stop", "uninstall"):
            stop(active)
            if action == "uninstall":
                plan = vps_source.cleanup_plan(BASE, HOME)
                clear_runtime()
                if plan is not None:
                    vps_source.remove_checkout(BASE, HOME, plan)
                else:
                    print("卸载检查通过。后台已停止，运行目录已清除，源码保留。")
            else:
                print("已停止，数据保留。")
            return
        idle = lock(active)
        if action == "status":
            if idle:
                ready = (HOME / ".ready").is_file() and PYTHON.is_file()
                if HALTED.exists():
                    print("已保护停止，请查看 logs，核实出口、定位和访问限制。")
                else:
                    print("已安装，后台未运行。" if ready else "安装未完成。")
            else:
                print("后台运行中，计划结束时间", UNTIL.read_text(encoding="ascii"))
            print("浏览器已安装。" if BROWSER_READY.is_file() else "浏览器未安装。")
            return
        if not idle:
            raise SystemExit("已有后台任务，先用 stop 停止。")
        if "--browser" in args:
            if os.geteuid() == 0:
                raise SystemExit("浏览器模式请使用普通用户，保留 Chromium 沙箱。")
            if action != "install" and not BROWSER_READY.is_file():
                raise SystemExit("请先执行 bash vps.sh install --browser")
        runtime_environment()
        if action == "install":
            with child_guard():
                return install(browser=bool(args))
        if not (HOME / ".ready").is_file():
            raise SystemExit("安装未完成，请重新执行 bash vps.sh install")
        check_env()
        if action == "start":
            return launch(args, active, control, original)
        with child_guard():
            raise SystemExit(subprocess.call(command([action, *args], original), pass_fds=(active,)))


def main(argv):
    os.umask(0o077)
    if (not argv and sys.stdin.isatty()) or argv == ["menu"]:
        from vps_menu import menu
        return menu(BASE)
    if not argv or argv[0] in ("help", "-h", "--help"):
        print(HELP)
        return
    original = argv[0] == "upstream"
    if original:
        argv = argv[1:]
        if not argv or argv[0] not in ("start", "probe", "regions", "fingerprint", "run", "logs", "history"):
            raise SystemExit("原版可选 regions、fingerprint、probe、run、start、logs、history")
    action, *args = argv
    if action in ("install", "setup"):
        if args not in ([], ["--browser"]):
            raise SystemExit(HELP)
    elif action not in ("start", "regions", "probe", "exits", "fingerprint", "run"):
        if args or action not in ("stop", "uninstall", "status", "logs", "history"):
            raise SystemExit(HELP)
    # A menu action spawns its own manager. Never keep this lock or its private HOME in the menu.
    previous = dict(os.environ)
    control = os.open(BASE, os.O_RDONLY | os.O_DIRECTORY)
    try:
        if not lock(control):
            raise SystemExit("有其他管理命令正在执行，请稍后重试。")
        dispatch(action, args, control, original)
    finally:
        os.close(control)
        os.environ.clear()
        os.environ.update(previous)
    if action == "setup":
        print("以后打开菜单请运行 ~/google-ip/vps.sh")
        if sys.stdin.isatty():
            from vps_menu import menu
            menu(BASE)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, subprocess.CalledProcessError, OverflowError) as error:
        sys.exit(f"操作失败，请检查 Python、venv、网络和文件权限。{error}")
