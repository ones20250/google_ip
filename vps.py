"""Manage Linux background jobs and resume eligible jobs once per boot."""

import argparse
import ipaddress
import json
import os
import random
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections import deque
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
from vps_children import child_guard
import identity_state
import vps_launcher
import vps_libs
import vps_source
import vps_resume as resume
import gip_history as history
import gip_logs
import gip_diagnostics
import gip_compat


def _paths(base):
    # During the first upgrade this module is loaded from the staged release.
    global BASE, HOME, OWNER, STATE, PYTHON, STOP, UNTIL, HALTED, BROWSER_READY, PLAN
    BASE = base
    HOME = BASE / ".google-ip-vps"
    OWNER = HOME / ".owner"
    STATE = HOME / "state"
    PYTHON = HOME / "venv/bin/python"
    STOP = HOME / "stop"
    UNTIL = HOME / "until"
    HALTED = HOME / "halted"
    BROWSER_READY = HOME / ".browser-ready"
    PLAN = HOME / "schedule.txt"


_paths(BASE)
MARKER = "google-ip-vps-v1\n"
BROWSER_PACKAGES = ("playwright", "greenlet")
PENDING = b"1"
DEFAULT_INTERVAL = 20
DEFAULT_JITTER = 180
DUAL_DESCRIPTION = "IPv4 / IPv6 双栈轮流运行（仅轻量 HTTP）"

HELP = """gip                                     打开中文菜单
gip check-update                        检查一键安装版是否有更新（联网）
gip update                              更新并按原截止时间继续运行
gip identity                            仅用 HTTP 核对当前出口、后台目标和本机环境（联网）
gip identity --browser                  另开独立 Chromium 自检，可配合下列选项
gip identity --offline [--ipv4|--ipv6]  仅在本机检查，可指定线路，不查询出口
gip identity --ipv4 或 --ipv6           指定 HTTP 协议族，浏览器沿用系统路由
gip report                              查看地区变化与双栈 24 / 72 小时、7 天统计（离线）
gip diagnose                            一键脱敏诊断，仅输出本地汇总（离线）
gip compat [on|off]                     上游兼容默认开启，关闭时清理兼容 Cookie 并记住设置
gip check-google --ipv4 或 --ipv6        单独核验 Google 首页和香港站落地（联网，后台停止时）
gip check-search US                     独立双栈搜索跳转检查（联网，空闲或轮次之间）
gip check-search US --compat            双栈兼容预设核验搜索终页，不加载后台 Cookie
gip check-search US --browser           手动 Chromium 核验系统默认出口，需先安装
gip keywords [US]                       查看最近或指定国家的词库状态（离线）
gip quality                             分线路查看请求完成率和地区核对结果（离线）
gip probe --expect-country US           按出口定位，与固定期望美国对照
gip start --dual-stack                  双栈轻量后台，IPv4、IPv6 按轮次交替
gip resume                              手动恢复上次停止的任务，保留原截止时间
gip resume --forget                     清除上次任务的手动恢复配置，保留历史
gip resume --until 时间 --dual-stack …    旧版保护停止且无恢复记录时，按原时间和参数重建
bash vps.sh setup                       首次安装专用副本，卸载时核对并清除未改源码
bash vps.sh install                     安装轻量 HTTP 环境，兼容 --light，保留已装的浏览器
gip install --browser                   安装或修复独立 Chromium，验证沙箱，随后关闭
gip browser-uninstall                   单独清除浏览器，保留轻量功能和历史
bash vps.sh exits                       查看 IPv4、IPv6 和默认出口
bash vps.sh regions                     查看地区列表
bash vps.sh probe                       按 IP 出口定位并探测一次
bash vps.sh start                       立即启动后台任务
gip autostart                           查看开机自启状态（菜单 17）
gip autostart on / off                  开启或关闭重启恢复，默认开启，延迟 1–3 分钟
bash vps.sh start 7                     运行 7 天后自动停止
bash vps.sh start --interval-minutes 30 --jitter-seconds 90
                                        每隔 30 分钟再随机延迟 0–90 秒
bash vps.sh probe --region US-Los_Angeles  按洛杉矶预设探测
bash vps.sh probe --lat 34.0522 --lon -118.2437 --gl US  手动设置经纬度
bash vps.sh upstream regions            调用上游原脚本，使用独立数据目录
bash vps.sh status                      查看状态与计划结束时间
gip logs                                按 UTC 合并运行和调度日志，标注当前状态和记录归属
gip logs --current                      只看本次后台任务的日志
gip logs --history                      只看本次任务之前的日志
bash vps.sh history                     查看最近的探测记录
bash vps.sh stop                        停止后台任务，保留数据
bash vps.sh uninstall                   停止并清除运行环境和数据
默认从每轮开始计时，间隔 20 分钟并额外等待 0–180 秒。设 --jitter-seconds 0 关闭随机等待。
probe、run、start 可加 --expect-ip 地址、--browser 和 --allow-location。
run、start 可选 --share-coordinates 同意在普通地图请求中传送经纬度，默认关闭。
手动坐标建议在菜单中输入，避免保留在 Shell 历史。
双栈仅用于增强版 start，不与指定单栈、绑定、出口锁定或浏览器参数混用。
浏览器仅用系统路由，不能配合 --bind。定位需显式开启，每次临时授权。
"""


def managed(create=False):
    if HOME.is_symlink():
        raise SystemExit("拒绝操作符号链接目录")
    if not HOME.exists():
        if not create:
            return False
        HOME.mkdir(mode=0o700)
        with vps_launcher.create_exclusive(OWNER) as stream:
            stream.write(MARKER.encode("ascii"))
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


def runtime_environment(browser=False):
    # Keep Playwright, Chrome, pip and font caches under this copy, even if interrupted.
    for name in ("profile", "tmp"):
        directory = HOME / name
        if directory.is_symlink():
            raise SystemExit("运行目录不能是符号链接")
        directory.mkdir(mode=0o700, exist_ok=True)
    profile = HOME / "profile"
    # Both foreground actions and supervisors restored by an update or boot
    # pass through here. Standalone source invocations retain their old default.
    os.environ.update(HOME=str(profile), TMPDIR=str(HOME / "tmp"), GIP_COMPAT_DEFAULT="1",
                      PLAYWRIGHT_BROWSERS_PATH=str(HOME / "browsers"),
                      XDG_CACHE_HOME=str(profile / ".cache"), XDG_CONFIG_HOME=str(profile / ".config"),
                      XDG_DATA_HOME=str(profile / ".local/share"), XDG_STATE_HOME=str(profile / ".local/state"))
    os.environ.pop("LD_LIBRARY_PATH", None)
    if browser:
        if (HOME / "browsers").is_symlink():
            raise SystemExit("浏览器目录不能是符号链接")
        (HOME / "browsers").mkdir(mode=0o700, exist_ok=True)
        vps_libs.configure(HOME)


def active_file(*, create=True):
    flags = os.O_RDWR | os.O_CREAT if create else os.O_RDONLY
    fd = os.open(HOME / "active.lock", flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
        os.close(fd)
        raise SystemExit("拒绝使用异常的运行锁文件")
    return os.fdopen(fd, "r+b" if create else "rb")


def pending_job(active):
    # Only inspect this marker while holding the lock. It never proves liveness.
    return os.pread(active, len(PENDING) + 1, 0) == PENDING


def clear_job(active, *, acknowledge=True):
    """Drop only ephemeral job data, keeping history and protective stops."""
    if not pending_job(active):
        return
    waiting = False
    if acknowledge or STOP.exists() or HALTED.exists():
        resume.forget(HOME)
    else:
        waiting = resume.discard_inactive(HOME)
    vps_source.reject_mounts(STATE)
    if STATE.is_symlink():
        raise SystemExit("运行目录不能是符号链接")
    identity_state.clear(STATE)
    if waiting:
        return
    for path in (PLAN, UNTIL, STOP):
        path.unlink(missing_ok=True)
    if acknowledge:
        os.ftruncate(active, 0)
        os.fsync(active)


def clear_runtime(*, keep_metadata=False):
    vps_source.reject_mounts(HOME)
    if not managed() or HOME.is_mount():
        raise SystemExit("无法确认运行目录归属")
    if not os.access(BASE, os.W_OK):
        raise SystemExit("源码目录不可写，无法卸载。请检查权限后重试。")
    identity = HOME.stat()
    # Keep ownership and checkout verification data until all other removal succeeds.
    checkout = HOME / "checkout.json"
    manifest = checkout.read_bytes() if checkout.is_file() and not checkout.is_symlink() else None
    keep = {OWNER, checkout}
    if keep_metadata:
        keep.update(HOME / name for name in ("active.lock", "launcher.json", ".uninstalling"))
    for item in vps_source.runtime_entries(HOME):
        if item not in keep:
            if not item.is_symlink() and item.is_dir():
                shutil.rmtree(item)
            else:
                item.unlink()
    if keep_metadata:
        return
    try:
        checkout.unlink(missing_ok=True)
        OWNER.unlink()
        HOME.rmdir()
    except OSError:
        if not HOME.is_symlink() and HOME.exists() and os.path.samestat(identity, HOME.stat()):
            if not os.path.lexists(OWNER):
                with OWNER.open("x", encoding="ascii") as marker:
                    marker.write(MARKER)
            if manifest is not None and not os.path.lexists(checkout):
                with checkout.open("xb") as saved:
                    saved.write(manifest)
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
    subprocess.run([PYTHON, "-I", "-B", "-m", "pip", "--isolated", "--require-virtualenv", "--no-cache-dir",
                    "--disable-pip-version-check", "--no-input", "install", "--no-deps",
                    "--only-binary=:all:", "--require-hashes", "-r", BASE / name], check=True)


def install(browser=False):
    if sys.version_info < (3, 10) or sys.implementation.name != "cpython":
        raise SystemExit("需要 CPython 3.10+ 和 venv")
    if (HOME / "venv").is_symlink() or STATE.is_symlink():
        raise SystemExit("拒绝使用链接作为虚拟环境或状态目录")
    STATE.mkdir(mode=0o700, exist_ok=True)
    ready = HOME / ".ready"
    # Adding an optional component must not take a working HTTP installation offline.
    reuse = browser and ready.is_file() and PYTHON.is_file()
    if reuse:
        try:
            check_env()
        except subprocess.CalledProcessError:
            reuse = False
    if not reuse:
        if not PYTHON.is_file():
            BROWSER_READY.unlink(missing_ok=True)
        ready.unlink(missing_ok=True)
        subprocess.run([sys.executable, "-I", "-B", "-m", "venv", HOME / "venv"], check=True)
        install_wheels("requirements-vps.txt")
        check_env()
        ready.touch()
    if browser:
        BROWSER_READY.unlink(missing_ok=True)
        runtime_environment(browser=True)
        install_wheels("requirements-browser.txt")
        vps_libs.ensure_node(HOME)
        subprocess.run([PYTHON, "-I", "-B", "-m", "playwright", "install",
                        "--only-shell", "chromium"], check=True,
                       env=dict(os.environ, PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS="1"))
        vps_libs.ensure_chromium(HOME)
        # An empty launch checks shared libraries and sandbox support without network access.
        subprocess.run([PYTHON, "-I", "-B", "-c",
                        "import sys\n"
                        "sys.path.insert(0, sys.argv[1])\n"
                        "from browser_check import chromium_environment\n"
                        "from playwright.sync_api import sync_playwright\n"
                        "with sync_playwright() as pw:\n"
                        "    pw.chromium.launch(chromium_sandbox=True, env=chromium_environment()).close()",
                        BASE], check=True)
        BROWSER_READY.touch()
        print("独立 Chromium 沙箱已验证。仅在手动选择浏览器时使用。")
    elif BROWSER_READY.is_file():
        print("轻量环境已就绪。已保留现有 Chromium，默认不启动。")
    else:
        print("轻量环境已就绪。需要 Chromium 时可在菜单选 8。")
    print("安装完成，未启动后台任务。")
    gip_compat.describe(STATE)
    print(gip_compat.NOTICE)
    print("可在菜单 23 或用 gip compat off 关闭并清理兼容 Cookie。")


def has_browser_packages():
    # Never pass an uninstall request to a system interpreter, even if pyvenv.cfg is lost.
    script = (
        "import sys, importlib.util, importlib.metadata, pathlib\n"
        "if sys.prefix == sys.base_prefix or pathlib.Path(sys.prefix) != pathlib.Path(sys.argv[1]):\n"
        "    sys.exit('无法确认项目虚拟环境，已停止清理。')\n"
        "for name in sys.argv[2:]:\n"
        "    try: importlib.metadata.distribution(name)\n"
        "    except importlib.metadata.PackageNotFoundError:\n"
        "        if importlib.util.find_spec(name) is None: continue\n"
        "    print(name)\n"
    )
    return bool(subprocess.check_output([PYTHON, "-I", "-B", "-c", script, HOME / "venv", *BROWSER_PACKAGES]))


def uninstall_browser():
    """Remove only this copy's optional components, even after a partial download."""
    vps_source.reject_mounts(HOME)
    entries = vps_source.runtime_entries(HOME)
    venv = HOME / "venv"
    packages = False
    if venv in entries:
        if not PYTHON.is_file() or (venv / "bin").is_symlink():
            raise SystemExit("虚拟环境不完整，请先运行 gip install 修复后再清理浏览器。")
        packages = has_browser_packages()
    BROWSER_READY.unlink(missing_ok=True)
    if packages:
        subprocess.run([PYTHON, "-I", "-B", "-m", "pip", "--isolated", "--require-virtualenv",
                        "--disable-pip-version-check", "--no-cache-dir", "--no-input",
                        "uninstall", "-y", *BROWSER_PACKAGES], check=True)
    if (packages and has_browser_packages()) or os.path.lexists(venv / "bin/playwright"):
        raise SystemExit("浏览器组件清理未完成，请用菜单 8 修复后重试。")
    for item in entries:
        if item.name in {"browsers", "native", "profile", "tmp"}:
            shutil.rmtree(item)
    print("已清理独立 Chromium 及其依赖，保留轻量环境、配置和历史。")


class Schedule(NamedTuple):
    days: int | None
    options: list[str]
    interval_minutes: int
    jitter_seconds: int


def schedule(args, original=False):
    # Only worker arguments may be forwarded, including the original spelling of addresses.
    timing = argparse.ArgumentParser(prog="bash vps.sh start", add_help=False, allow_abbrev=False)
    timing.add_argument("--interval-minutes", type=int, default=DEFAULT_INTERVAL,
                        help="基础间隔，1–1440 分钟，默认 20")
    if not original:
        timing.add_argument("--jitter-seconds", type=int, default=DEFAULT_JITTER,
                            help="每轮额外随机等待上限，0–3600 秒，默认 180")
    clock, args = timing.parse_known_args(args)
    parser = argparse.ArgumentParser(prog="bash vps.sh start", parents=[timing], allow_abbrev=False)
    parser.add_argument("days", nargs="?", type=int, help="运行天数，省略则持续运行")
    target = parser.add_mutually_exclusive_group(required=original)
    target.add_argument("--region")
    target.add_argument("--lat", type=float)
    if not original:
        target.add_argument("--auto-location", action="store_true")
        parser.add_argument("--expect-country")
        parser.add_argument("--share-coordinates", action="store_true")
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
    if not original:
        ip.add_argument("--dual-stack", action="store_true", help="轻量后台交替使用 IPv4、IPv6")
    opts = parser.parse_args(args)
    if not original and opts.dual_stack:
        if opts.bind is not None or opts.expect_ip or opts.browser or opts.allow_location:
            parser.error("双栈轻量模式不能指定 --bind、--expect-ip、--browser 或 --allow-location")
        if any(os.environ.get(key) for key in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy")):
            parser.error("当前运行环境指定了出站代理，无法确保双栈线路。请检查代理配置或使用原来的默认出口。")
    if not original and opts.expect_country is not None:
        code = opts.expect_country
        if not (len(code) == 2 and code.isascii() and code.isalpha()):
            parser.error("--expect-country 需要两位国家代码")
    if original and (opts.browser or opts.allow_location or opts.expect_ip):
        parser.error("上游原版不支持浏览器或出口锁定参数")
    if opts.allow_location and not opts.browser:
        parser.error("--allow-location 需要 --browser")
    if opts.browser and opts.bind:
        parser.error("Chromium 不能使用 --bind")
    family = "4" if opts.ipv4 else "6" if opts.ipv6 else opts.ip_version
    if not original and family and opts.bind:
        try:
            address = ipaddress.ip_address(opts.bind)
        except ValueError:
            pass  # An interface name is also accepted.
        else:
            if str(address.version) != family or getattr(address, "ipv4_mapped", None):
                parser.error("绑定地址与指定协议族不一致")
    if opts.expect_ip and family and str(opts.expect_ip.version) != family:
        parser.error("--expect-ip 与指定协议族不一致")
    if not 1 <= clock.interval_minutes <= 1440:
        parser.error("基础间隔须为 1–1440 分钟")
    jitter = 0 if original else clock.jitter_seconds
    if not 0 <= jitter <= 3600:
        parser.error("随机延迟上限须为 0–3600 秒")
    if opts.days is not None:
        limit = (datetime.max.date() - datetime.now(timezone.utc).date()).days
        if not 1 <= opts.days <= limit or not args[0].isascii() or not args[0].isdecimal():
            parser.error("运行天数须为有效正整数，并且放在定位参数前。省略天数可持续运行。")
        args = args[1:]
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
    elif not original and not opts.gl:
        parser.error("手动坐标须用 --gl 指定国家代码")
    if opts.gl is not None and not (len(opts.gl) == 2 and opts.gl.isascii() and opts.gl.isalpha()):
        parser.error("--gl 需要两位国家代码")
    if not original and opts.hl is not None:
        from reanchor import validate_language
        try:
            validate_language(opts.hl)
        except ValueError as error:
            parser.error(str(error))
    return Schedule(opts.days, args, clock.interval_minutes, jitter)


def command(args, original=False):
    script = "reanchor_upstream.py" if original else "reanchor.py"
    return [PYTHON, "-I", "-B", BASE / script, *args]


def sensitive(args):
    return any(value.partition("=")[0] in ("--lat", "--lon", "--expect-ip", "--bind") for value in args)


def private_pipe(args):
    # One bounded, anonymous pipe per process. No arguments in environment or on disk.
    payload = json.dumps(args).encode("ascii")
    if len(payload) > 4096:
        raise SystemExit("参数过长")
    reader, writer = os.pipe()
    try:
        with os.fdopen(writer, "wb") as stream:
            stream.write(payload)
    except BaseException:
        os.close(reader)
        raise
    return os.fdopen(reader, "rb")


@contextmanager
def worker_command(args, original):
    if not sensitive(args):
        yield command(args, original), None
        return
    script = command([], original)[-1]
    bootstrap = ("import json,runpy,sys; path=sys.argv[1]; "
                 "sys.argv=[path,*json.load(sys.stdin)]; runpy.run_path(path,run_name='__main__')")
    with private_pipe(args) as stream:
        yield [PYTHON, "-I", "-B", "-c", bootstrap, script], stream


def next_slot(started, finished, interval_minutes, jitter_seconds):
    """Use one nonnegative offset per round. A slow job never triggers catch-up jobs."""
    extra = random.randint(0, jitter_seconds) if jitter_seconds else 0
    interval = interval_minutes * 60 + extra
    slot = started + interval
    if slot <= finished:
        slot += (1 + int((finished - slot) // interval)) * interval
    return slot, extra


def run_child(options, deadline, active, original, env, on_start):
    # Only the supervisor signals its own child. Never kill a PID read from disk.
    with child_guard(), worker_command(["run", *options], original) as (cmd, stream), \
            subprocess.Popen(cmd, pass_fds=(active,), stdin=stream,
                             stdout=subprocess.DEVNULL, env=env) as job:
        if on_start:
            on_start()
        while job.poll() is None:
            if STOP.exists() or time.monotonic() >= deadline:
                job.terminate()
                try:
                    job.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    job.kill()
                    job.wait()
                return None
            time.sleep(1)
        return job.returncode


def _wait_for_slot(wake_at):
    while not STOP.exists():
        remaining = wake_at - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(1, remaining))


def supervise(args, deadline, active, original=False, *, interval_minutes=DEFAULT_INTERVAL,
              jitter_seconds=DEFAULT_JITTER, publish=None, on_start=None, handoff=None):
    env = dict(os.environ, REANCHOR_MANAGED="1")
    env.pop("GIP_DUAL_FAMILY", None)
    dual = not original and "--dual-stack" in args
    family = "4"
    if dual:
        from vps_memory import available_mib, RESERVE_MIB
        args = [arg for arg in args if arg != "--dual-stack"]
    unavailable = set()
    first_turn = not handoff
    if handoff:
        text, family, when = handoff
        if dual:
            routes = history.read_health(STATE).get("dual", {})
            unavailable = {key for key, item in routes.items() if item["phase"] == "线路未通"}
        publish(text)
        on_start()
        on_start = None
        wake = deadline if when is None else min(deadline, time.monotonic() + when - time.time())
        _wait_for_slot(wake)
    while time.monotonic() < deadline and not STOP.exists():
        label = "IPv" + family + " " if dual else ""
        if publish:
            publish(label + "本轮执行中")
        started = time.monotonic()
        room = available_mib() if dual else None
        prior = history.read_health(STATE).get("dual", {}).get(family, {}) if dual else {}
        if dual and history.cooldown_due(prior):
            history.health(STATE, "跳转暂缓", reason="连续多轮仅普通跳转，本次暂缓，下次轮到该线路再检查",
                           family=family)
            gip_diagnostics.record(STATE, family)
            if on_start:
                on_start()
            family = "6" if family == "4" else "4"
        elif dual and (room is None or room < RESERVE_MIB):
            reason = "无法估算可用内存" if room is None else f"可用内存约 {room} MiB，低于 {RESERVE_MIB} MiB"
            history.health(STATE, "资源等待", reason=reason, family=family)
            gip_diagnostics.record(STATE, family)
            if on_start:
                on_start()
        else:
            if dual:
                env["GIP_DUAL_FAMILY"] = family
                # The last observed identity remains useful while the next
                # turn is resolving its exit, or if it obtains no new sample.
                history.health(STATE, "开始", family=family)
            options = [*args, "--ipv" + family] if dual else args
            rc = run_child(options, deadline, active, original, env.copy(), on_start)
            if dual:
                history.end_turn(STATE, family, rc)
                gip_diagnostics.record(STATE, family, previous=prior.get("partials"), first=first_turn)
            if rc is None:
                return
            if dual and rc == 75:
                unavailable.add(family)
            elif rc == 0:
                unavailable.discard(family)
            if len(unavailable) == 2 or (rc and not (dual and rc == 75)):
                reason = ("IPv4 和 IPv6 初次出口检查均未测通" if len(unavailable) == 2
                          else f"{label}运行退出码 {rc}")
                print(f"{datetime.now(timezone.utc).isoformat()} {reason}，已停止", file=sys.stderr, flush=True)
                HALTED.write_text(reason, encoding="utf-8")
                return
            if dual:
                family = "6" if family == "4" else "4"
        on_start = None
        first_turn = False
        finished = time.monotonic()
        next_run, extra = next_slot(started, finished, interval_minutes, jitter_seconds)
        if publish:
            if next_run >= deadline:
                publish("已完成最后一轮，等待计划结束")
            else:
                next_utc = datetime.fromtimestamp(time.time() + next_run - finished, timezone.utc)
                next_label = "IPv" + family + " " if dual else ""
                publish(f"下次启动 {next_label}{next_utc.isoformat(timespec='seconds')}，本次额外等待 {extra} 秒")
        wake_at = min(next_run, deadline)
        _wait_for_slot(wake_at)


def write_plan(text, *, restart=False, manual=False, durable=False):
    # Even a forced exit before publication must leave only managed scratch files.
    from contextlib import ExitStack

    vps_source.reject_mounts(HOME / "tmp")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as cleanup:
        home = os.open(HOME, flags)
        cleanup.callback(os.close, home)
        scratch = os.open("tmp", flags, dir_fd=home)
        cleanup.callback(os.close, scratch)
        for directory in (home, scratch):
            info = os.fstat(directory)
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise SystemExit("计划目录权限或归属异常，拒绝写入。")
        # Pin both directories across the atomic replace, including cleanup on failure.
        fd, name = tempfile.mkstemp(dir=f"/proc/self/fd/{scratch}", prefix="plan-")
        cleanup.callback(Path(name).unlink, missing_ok=True)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            if restart or manual or durable:
                stream.flush()
                os.fsync(stream.fileno())
        destination = resume.LAST if manual else resume.PLAN if restart else PLAN.name
        os.replace(name, destination, dst_dir_fd=home)
        if restart or manual or durable:
            os.fsync(home)


def launch(args, active, control, original=False, *, resume_until=None, handoff=None, manual=False, reboot=False,
           live_identities=None):
    if resume_until is None:
        days, options, interval, jitter = schedule(args, original)
    else:
        # argparse may echo a rejected IP or coordinate. Keep it out of journald.
        from contextlib import redirect_stderr
        with open(os.devnull, "w") as sink, redirect_stderr(sink):
            days, options, interval, jitter = schedule(args, original)
    deadline = float("inf")
    end = "持续运行"
    if days is not None:
        seconds = days * 86400
        deadline = time.monotonic() + seconds
        end = datetime.fromtimestamp(time.time() + seconds, timezone.utc).isoformat(timespec="seconds")
    if resume_until is not None:
        remaining = resume.remaining(resume_until)
        if (remaining is None) != (days is None):
            raise ValueError("计划期限不符")
        if remaining is not None:
            if remaining <= 0:
                clear_job(active)
                return False
            deadline = time.monotonic() + remaining
            end = resume_until
    mode = "上游原版，脚本内部等待 0–180 秒" if original else f"增强版，额外随机等待 0–{jitter} 秒"
    dual = not original and "--dual-stack" in options
    if dual:
        mode += "，" + DUAL_DESCRIPTION
    description = f"基础间隔 {interval} 分钟，{mode}"
    if os.fstat(active).st_size and not pending_job(active):
        raise SystemExit("运行锁内容异常，请核对安装目录。")
    if reboot and dual:
        # Both files must come from this active marker, not a previous job.
        since = os.fstat(active).st_mtime_ns
        label, _, text = _read_schedule(PLAN, since_ns=since).partition("。")
        if label != description or _read_schedule(UNTIL, since_ns=since) != end:
            raise ValueError("原任务的双栈进度不匹配")
        routes = history.read_health(STATE).get("dual")
        handoff = resume.boot_slot(text, end, interval, jitter, routes, time.time())
        for family, row in routes.items():
            if text == f"IPv{family} 本轮执行中":
                gip_diagnostics.recover_turn(STATE, family, row)
            elif row["phase"] == "开始":
                history.health(STATE, "未取得结果", reason="上次开机期间本轮中断", family=family)
    if handoff and not manual and resume.interrupted(HOME):
        return False
    resume.forget(HOME)
    try:
        restart = resume.prepare(HOME, args, original, end)
    except OSError:
        if handoff:
            raise
        restart = None
        print("无法安全保存开机配置，本次任务只手动运行。")
    if os.pwrite(active, PENDING, 0) != len(PENDING):
        raise OSError("写入任务标记失败")
    os.fsync(active)
    identity_state.clear(STATE)
    if live_identities and handoff and not (original or manual or reboot):
        try:
            identity_state.restore(STATE, live_identities)
        except (OSError, ValueError):
            print("未能恢复全部身份摘要，后续按新的观测结果显示。", file=sys.stderr)
    if not original and not handoff and not manual:
        history.begin_job(STATE, dual)
    STOP.unlink(missing_ok=True)
    HALTED.unlink(missing_ok=True)
    durable = dual and restart is not None
    with UNTIL.open("w", encoding="utf-8") as stream:
        stream.write(end)
        if durable:
            stream.flush()
            os.fsync(stream.fileno())
    history.rotate(HOME / "worker.log")
    with open(os.devnull, "r+") as null, (HOME / "worker.log").open("a") as errors:
        reader, writer = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                os.close(reader)
                os.close(control)
                os.setsid()
                os.dup2(null.fileno(), 0)
                os.dup2(null.fileno(), 1)
                os.dup2(errors.fileno(), 2)
                if handoff:
                    # The updater may hold transaction locks or temporarily defer termination.
                    os.chdir(BASE)
                    for raw in os.listdir("/proc/self/fd"):
                        if int(raw) not in (0, 1, 2, active, writer, errors.fileno()):
                            try:
                                os.close(int(raw))
                            except OSError:
                                pass
                    signals = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)
                    for sig in signals:
                        signal.signal(sig, signal.SIG_DFL)
                    signal.pthread_sigmask(signal.SIG_UNBLOCK, signals)

                kind = "restore" if resume_until else "start"
                if manual:
                    kind = "manual"
                elif handoff and not reboot:
                    kind = "update"
                gip_logs.begin(HOME, active, original, kind)

                def notify_start():
                    result = b"1"
                    if restart is not None:
                        try:
                            write_plan(restart, restart=True)
                        except OSError:
                            resume.forget(HOME)
                            if handoff:
                                raise
                            result = b"2"
                    resume.forget_last(HOME)
                    os.write(writer, result)
                    os.close(writer)

                try:
                    supervise(options, deadline, active, original, interval_minutes=interval,
                              jitter_seconds=jitter, on_start=notify_start, handoff=handoff,
                              publish=lambda state: write_plan(f"{description}。{state}", durable=durable))
                finally:
                    if HALTED.exists():
                        remember_manual()
                    clear_job(active)
            except BaseException as error:
                # Never persist arbitrary exception text, command arguments or a stack trace.
                reason = ("后台文件或进程操作失败，请检查权限和剩余空间" if isinstance(error, OSError)
                          else "后台任务异常中止，请核对运行环境和配置")
                try:
                    HALTED.write_text(reason, encoding="utf-8")
                    print(datetime.now(timezone.utc).isoformat(), reason, file=errors, flush=True)
                finally:
                    os._exit(1)
            os._exit(0)
        os.close(writer)
        with os.fdopen(reader, "rb") as ready:
            result = ready.read(1)
            if result not in (b"1", b"2"):
                os.waitpid(pid, 0)
                raise SystemExit("未能启动后台任务，请用 logs 查看原因。")
            if result == b"2":
                print("保存开机配置失败，本次任务只手动运行。")
    print(f"已启动。{end if days is None else '计划结束时间 ' + end}。{description}。")
    if resume.installation(HOME):
        resume.describe(HOME)
    return True


def stop(active):
    # Withdraw permission before waiting for a worker, even if stop times out.
    resume.forget(HOME)
    if lock(active):
        return
    STOP.touch()
    for _ in range(100):
        if lock(active):
            return
        time.sleep(0.1)
    raise SystemExit("任务仍在运行，未删除任何数据。请检查 gip status，待子进程结束后重试。"
                     "若一直在等待，请核对内核 pidfd 和 /proc 访问权限。")


@contextmanager
def _update_context(base):
    """Caller owns the installation control lock throughout pause, swap and resume."""
    previous, env, path = BASE, dict(os.environ), sys.path[:]
    _paths(Path(base))
    try:
        if not managed() or os.geteuid() == 0 or not resume.installation(HOME):
            raise SystemExit("仅支持以安装账号更新一键版。")
        vps_source.runtime_entries(HOME)
        sys.path.insert(0, str(BASE))
        with active_file() as file:
            yield file.fileno()
    finally:
        _paths(previous)
        sys.path[:] = path
        os.environ.clear()
        os.environ.update(env)


def _update_settings(plan):
    """Validate both pre-update and restored arguments without printing values."""
    from contextlib import redirect_stderr, redirect_stdout
    if (not resume.valid_plan(plan) or HOME.stat().st_mode & 0o077
            or resume.proxy_settings() or not (HOME / ".ready").is_file()):
        raise SystemExit("无法核实原任务的私有配置或运行环境，请检查代理及安装状态。")
    args = plan["args"]
    try:
        with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
            spec = schedule(args, plan["original"])
        remaining = resume.remaining(plan["until"])
        if (remaining is None) != (spec.days is None):
            raise ValueError
    except (OverflowError, ValueError, SystemExit):
        raise SystemExit("无法核实原任务的运行参数或截止时间。") from None
    state = HOME / "upstream" if plan["original"] else STATE
    if any(p.is_symlink() for p in (state, state / "reanchor.log", state / "probe_history.jsonl")):
        raise SystemExit("运行数据路径异常，未继续。")
    if "--browser" in args and not BROWSER_READY.is_file():
        raise SystemExit("原任务需要的浏览器尚未就绪。")
    os.environ["REANCHOR_HOME"] = str(state)
    os.environ.pop("GIP_DUAL_FAMILY", None)
    return spec, remaining


def _read_schedule(path, *, since_ns=None):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or info.st_size > 1024 or (since_ns is not None and info.st_mtime_ns < since_ns)):
            raise SystemExit("任务时间记录异常。")
        return stream.read(1025).decode("utf-8")


def remember_manual():
    """Copy only a verified managed plan, never the authorization to run on boot."""
    plan = history.read_json(HOME / resume.PLAN, private=True, limit=resume.LIMIT)
    if not resume.valid_plan(plan) or HOME.stat().st_mode & 0o077:
        return
    try:
        remaining = resume.remaining(plan["until"])
        if remaining is not None and remaining <= 0:
            return
        plan["manual"] = True
        if PLAN.is_file():
            text = _read_schedule(PLAN).partition("。")[2]
            if text.startswith(("下次启动 ", "已完成最后一轮")):
                plan["slot"] = text
        write_plan(json.dumps(plan, ensure_ascii=True), manual=True)
    except (OSError, ValueError, OverflowError, SystemExit):
        # Low disk space must never prevent a stop or leave boot permission behind.
        print("无法保存手动恢复记录，仍会停止任务。", file=sys.stderr, flush=True)


def manual_resume(args, active, control):
    if args == ["--forget"]:
        resume.forget_last(HOME)
        print("已清除手动恢复记录，历史保留。")
        return
    if not resume.installation(HOME):
        raise SystemExit("手动恢复需要一键安装版。")
    if pending_job(active):
        raise SystemExit("仍有待核对的开机或中断任务，请先查看 gip status。")
    try:
        plan = resume.last(HOME)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    if args:
        if plan or not HALTED.is_file():
            raise SystemExit("仅旧版保护停止且没有恢复记录时可补填原计划。已有记录请直接运行 gip resume。")
        if len(args) < 3 or args[0] != "--until" or "--dual-stack" not in args[2:]:
            raise SystemExit("用法：gip resume --until 原截止时间 --dual-stack [原启动参数，不含天数]")
        try:
            end, days = resume.explicit_deadline(args[1])
        except (ValueError, OverflowError):
            raise SystemExit("请提供尚未到期、带时区的原截止时间，如 YYYY-MM-DDTHH:MM:SS+00:00。") from None
        plan = dict(version=1, args=[days, *args[2:]], original=False, until=end, boot=resume.boot())
    elif not plan:
        raise SystemExit("没有可恢复的任务。旧版保护停止已删除原参数和截止时间，请用 gip resume --until 补填原计划。")
    spec, _ = _update_settings(plan)
    handoff = None
    if "slot" in plan:
        try:
            slot = resume.update_slot(plan["slot"], plan["until"], "--dual-stack" in spec.options,
                                      spec.jitter_seconds)
        except (ValueError, OverflowError):
            slot = None
        if not slot:
            raise SystemExit("无法核实上次任务的下一轮安排，保持停止。")
        handoff = (plan["slot"], *slot)
    runtime_environment(browser="--browser" in spec.options)
    check_env()
    if not launch(plan["args"], active, control, plan["original"], resume_until=plan["until"],
                  handoff=handoff, manual=not args):
        raise SystemExit("原计划已到期，保持停止。")


class _LivePlan(dict):
    """Keep observations in memory only. A plan loaded from disk cannot supply them."""

    def __init__(self, plan, identities):
        super().__init__(plan)
        self.identities = identities


def update_pause(base, *, save=None):
    """Quiesce only a live, validated job, after the worker reaches a safe boundary."""
    with _update_context(base) as active:
        if gip_compat.update_notice(STATE) and sys.stdout.isatty():
            print("5 秒后继续更新，按 Ctrl+C 可取消并保留原任务。", flush=True)
            time.sleep(5)
        if lock(active):
            return None
        plan = history.read_json(HOME / resume.PLAN, private=True, limit=resume.LIMIT)
        if not plan or plan.get("boot") != resume.boot() or not pending_job(active):
            raise SystemExit("当前任务没有可核实的运行配置，未中断任务。请等计划结束或手动停止后再更新。")
        spec, _ = _update_settings(plan)
        dual = "--dual-stack" in spec.options
        until = time.monotonic() + 900
        notice = 0
        while True:
            if lock(active):
                return None
            try:
                if resume.interrupted(HOME) or _read_schedule(UNTIL) != plan["until"]:
                    raise SystemExit("任务正在停止或截止时间已变更，请稍后重试。")
                text = _read_schedule(PLAN).partition("。")[2]
                slot = resume.update_slot(text, plan["until"], dual, spec.jitter_seconds)
            except (FileNotFoundError, ValueError):
                if lock(active):
                    return None
                raise SystemExit("无法核实运行进度，未中断原任务。") from None
            # Never race a newly starting turn or terminate an outstanding request.
            if slot and (slot[1] is None or slot[1] - time.time() >= 3):
                break
            now = time.monotonic()
            if now >= until:
                raise SystemExit("本轮仍未结束，未中断任务。请于两轮之间重新更新。")
            if now >= notice:
                print("等待当前轮次结束，按 Ctrl+C 可取消更新并保留原任务。", flush=True)
                notice = now + 30
            time.sleep(0.5)
        if history.read_json(HOME / resume.PLAN, private=True, limit=resume.LIMIT) != plan:
            raise SystemExit("任务配置已变化，请重新检查运行状态。")
        # Even an old supervisor clears every summary on STOP. Read while
        # paused between turns, then recheck the slot and lock before stopping.
        identities = {} if plan["original"] else identity_state.snapshot(STATE, dual=dual)
        plan["slot"] = text
        if save:
            save(plan)
        if (lock(active) or resume.interrupted(HOME) or not PLAN.exists()
                or _read_schedule(PLAN).partition("。")[2] != text
                or (slot[1] is not None and slot[1] <= time.time() + 1)):
            if save:
                save(None)
            if lock(active):
                return None
            raise SystemExit("任务轮次已变化，未中断任务。请稍后重新更新。")
        stop(active)
        if resume.interrupted(HOME) or pending_job(active):
            if save:
                save(None)
            if HALTED.exists():
                return None
            raise SystemExit("未能确认任务已正常暂停，请先查看 gip status。")
        return _LivePlan(plan, identities)


def update_resume(base, control, plan):
    """Resume exactly the saved wait, never start a new period or a concurrent worker."""
    if plan is None:
        return False
    with _update_context(base) as active:
        if not lock(active) or resume.interrupted(HOME) or pending_job(active):
            return False
        spec, remaining = _update_settings(plan)
        if remaining is not None and remaining <= 0:
            print("原运行计划已到期，保持停止。")
            return False
        same_boot = plan["boot"] == resume.boot()
        if not same_boot and not resume.enabled(HOME):
            print("系统已重启且自启未生效，保持停止。")
            return False
        text = plan.get("slot")
        slot = resume.update_slot(text, plan["until"], "--dual-stack" in spec.options,
                                  spec.jitter_seconds) if isinstance(text, str) else None
        if not slot:
            raise SystemExit("无法核实更新前的下次执行时间。")
        runtime_environment(browser="--browser" in spec.options)
        check_env()
        return launch(plan["args"], active, control, plan["original"],
                      resume_until=plan["until"], handoff=(text, *slot),
                      live_identities=plan.identities if same_boot and isinstance(plan, _LivePlan) else None)


def tail(path):
    if path.is_file():
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line in deque(stream, 20):
                print(line.rstrip())


def restore(active, control):
    """With both locks held, consume a previous boot's plan at most once."""
    if not pending_job(active):
        return
    plan = resume.candidate(HOME)
    if not plan:
        return
    resume.forget(HOME)
    try:
        args, original, end = plan["args"], plan["original"], plan["until"]
        remaining = resume.remaining(end)
        if remaining is not None and remaining <= 0:
            clear_job(active)
            return
        if resume.proxy_settings() or not (HOME / ".ready").is_file():
            raise ValueError("运行环境变化")
        browser = "--browser" in args
        if browser and not BROWSER_READY.is_file():
            raise ValueError("浏览器未就绪")
        if original:
            state = HOME / "upstream"
            if any(p.is_symlink() for p in (state, state / "reanchor.log", state / "probe_history.jsonl")):
                raise ValueError("上游路径异常")
            os.environ["REANCHOR_HOME"] = str(state)
        runtime_environment(browser=browser)
        check_env()
        launch(args, active, control, original, resume_until=end, reboot=True)
    except (OSError, ValueError, OverflowError, SystemExit, subprocess.CalledProcessError):
        if not HALTED.exists():
            with vps_launcher.create_exclusive(HALTED) as stream:
                stream.write("开机恢复失败，请检查环境与参数后手动启动".encode())
        raise SystemExit("开机恢复失败，请查看 gip status。") from None


def _check_search_window(active, idle):
    """The manager lock serializes manual checks, but the supervisor keeps its own clock."""
    if HALTED.exists() or (not idle and STOP.exists()) or (idle and pending_job(active)):
        raise SystemExit("后台正在停止、已保护停止或待恢复，未搜索。请查看 gip status。")
    if not idle:
        try:
            since = os.fstat(active).st_mtime_ns
            label, _, text = _read_schedule(PLAN, since_ns=since).partition("。")
            slot = resume.update_slot(text, _read_schedule(UNTIL), DUAL_DESCRIPTION in label, 3600)
        except (OSError, ValueError, OverflowError):
            raise SystemExit("无法确认后台空闲时间，未搜索。请查看 gip status。") from None
        if not slot or slot[1] is None or slot[1] - time.time() < 45:
            raise SystemExit("后台没有足够的空闲时间，未搜索。请在一轮结束后核验，无需停止后台。")


def _render_worker(args, active, idle):
    """Keep all one-shot browser data private, including on timeout or memory pressure."""
    from vps_memory import search_room

    # The HTTP worker's address-space limit cannot be applied to Chromium.
    # Watch available memory throughout the render and reclaim this child tree only.
    with tempfile.TemporaryDirectory(prefix="search-", dir=HOME / "tmp") as scratch, child_guard():
        env = dict(os.environ, HOME=scratch, TMPDIR=scratch)
        for key in ("XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
            env[key] = scratch
        _check_search_window(active, idle)
        deadline = time.monotonic() + 35
        with subprocess.Popen(command(["check-search", *args]), env=env, pass_fds=(active,)) as proc:
            try:
                while True:
                    try:
                        return proc.wait(timeout=0.5)
                    except subprocess.TimeoutExpired:
                        if time.monotonic() >= deadline:
                            print("浏览器核验超时，后台计划不变。")
                            return 4
                        if not search_room():
                            return 4
            finally:
                if proc.poll() is None:
                    proc.kill()


def _live_dual(active):
    # Only use the public schedule label from this active marker. Do not
    # inspect private resume arguments or infer a running job from old data.
    try:
        plan = _read_schedule(PLAN, since_ns=os.fstat(active).st_mtime_ns)
    except (OSError, ValueError, SystemExit):
        return False
    return DUAL_DESCRIPTION in plan.partition("。")[0]


def dispatch(action, args, control, original=False):
    if action not in ("uninstall", "stop", "status") and os.path.lexists(HOME / ".uninstalling"):
        raise SystemExit("上次卸载未完成，请继续执行 gip uninstall。")
    if action in ("check-update", "update"):
        import vps_update
        return vps_update.command(BASE, control, check_only=action == "check-update")
    first = action == "setup"
    browser = "--browser" in args
    if (browser or action == "browser-uninstall") and os.geteuid() == 0:
        raise SystemExit("请用普通用户执行，保留 Chromium 沙箱。")
    checkout = vps_source.record_install(BASE, HOME) if first else None
    if first:
        action = "install"
    if not managed(create=action == "install"):
        if action in ("stop", "status", "uninstall"):
            print("未安装，无后台任务。")
            return
        raise SystemExit("请先运行 bash vps.sh install")
    if first:
        with vps_launcher.create_exclusive(HOME / "checkout.json") as stream:
            stream.write(json.dumps(checkout).encode("utf-8"))
    state = HOME / "upstream" if original else STATE
    os.environ["REANCHOR_HOME"] = str(state)
    os.environ.pop("GIP_DUAL_FAMILY", None)
    for path in (STATE, state, HOME / "venv", HOME / "worker.log", STOP, UNTIL, HALTED, PLAN,
                 HOME / resume.PLAN, HOME / resume.LAST, HOME / resume.OFF,
                 BROWSER_READY, HOME / ".ready", state / "reanchor.log", state / "probe_history.jsonl"):
        if path.is_symlink():
            raise SystemExit("拒绝访问链接文件 " + path.name)
    if action == "history":
        return tail(state / "probe_history.jsonl")
    if action == "compat":
        return gip_compat.configure(state, args[0] if args else None)
    if action in ("report", "quality", "diagnose"):
        dual = False
        try:
            with active_file(create=False) as current:
                idle = lock(current)
                if action == "diagnose" and not idle and not original:
                    dual = _live_dual(current.fileno())
        except FileNotFoundError:
            idle = True
        if action == "diagnose":
            return gip_diagnostics.diagnose(state, idle=idle, halted=HALTED.exists(), stopping=STOP.exists(),
                                            dual=dual)
        if action == "report" and (state / gip_diagnostics.TURNS).is_file():
            gip_diagnostics.turns(state, datetime.now(timezone.utc))
        show = history.report if action == "report" else history.quality
        return show(state, idle=idle)
    if action == "keywords":
        import gip_keywords
        from reanchor import COUNTRY_LANGUAGE, MAP_LOCAL_TERMS, load_regions
        return gip_keywords.report(BASE, state, args[0] if args else None,
                                   regions=load_regions(), map_terms=MAP_LOCAL_TERMS,
                                   country_languages=COUNTRY_LANGUAGE)
    if action == "logs":
        view = args[0] if args else ""
        try:
            current = active_file(create=False)
        except FileNotFoundError:
            return gip_logs.show(HOME, None, original, view)
        with current:
            running = not lock(current)
            return gip_logs.show(HOME, current.fileno() if running else None, original, view)
    with active_file() as file:
        active = file.fileno()
        if action in ("stop", "uninstall"):
            if action == "stop" and pending_job(active):
                remember_manual()
            stop(active)
            if action == "uninstall":
                resume.unregister(HOME)
                vps_source.uninstall(BASE, HOME, clear_runtime)
            else:
                clear_job(active)
                print("已停止，数据保留。")
                if (HOME / resume.LAST).is_file():
                    print("可用 gip resume 手动恢复，原截止时间不变。")
            return
        idle = lock(active)
        if action == "_resume":
            if idle and os.geteuid() != 0:
                return restore(active, control)
            return
        if action == "autostart":
            if args:
                resume.configure(HOME, args == ["on"], idle=idle)
            if not idle and not (HOME / resume.PLAN).is_file() and resume.enabled(HOME):
                print("当前任务没有可用的恢复配置，请停止后重新启动任务以应用自启。")
            return resume.describe(HOME)
        if action == "status":
            if idle:
                ready = (HOME / ".ready").is_file() and PYTHON.is_file()
                interrupted = pending_job(active)
                if interrupted:
                    clear_job(active, acknowledge=False)
                if HALTED.exists():
                    print("已保护停止，请查看 logs，核实出口、定位和访问限制。")
                    if HALTED.is_file() and HALTED.stat().st_size <= 128:
                        reason = HALTED.read_text(encoding="utf-8", errors="replace").strip()
                        if reason and reason.isprintable():
                            print("停止原因", reason)
                elif interrupted and resume.candidate(HOME):
                    print("后台未运行。已有上次开机的恢复计划，等待定时器检查。可用 gip stop 取消。")
                elif interrupted:
                    print("后台未运行。上次任务异常中断（可能是系统重启），请核对后手动启动。")
                else:
                    print("已安装，后台未运行。" if ready else "安装未完成。")
                try:
                    last = resume.last(HOME)
                except ValueError as exc:
                    print(str(exc))
                else:
                    if last:
                        mode = "双栈 HTTP" if "--dual-stack" in last["args"] else "上游原版" if last["original"] else "增强版"
                        sharing = "，含坐标授权" if any(k in last["args"] for k in ("--share-coordinates", "--allow-location")) else ""
                        print(f"可手动恢复 {mode}{sharing}，原计划 {last['until']}。核实后运行 gip resume 或选择菜单 20。")
                    elif HALTED.exists():
                        print("无手动恢复记录。旧版双栈计划可用 gip resume --until 补填原截止时间和参数。")
            else:
                end = UNTIL.read_text(encoding="utf-8") if UNTIL.is_file() else ""
                if STOP.exists():
                    print("正在停止，等待受管进程退出。完成前不会删除运行数据。")
                else:
                    print("后台运行中。", end if end == "持续运行" else "计划结束时间 " + end)
                if not STOP.exists() and PLAN.is_file():
                    print(PLAN.read_text(encoding="utf-8"))
            print("浏览器已安装。" if BROWSER_READY.is_file() else "浏览器未安装。")
            gip_compat.describe(STATE)
            resume.describe(HOME)
            info = history.read_health(STATE)
            history.show_health(STATE, idle=idle, info=info)
            if not (idle or original or STOP.exists() or HALTED.exists()) and _live_dual(active):
                gip_diagnostics.show_progress(STATE, info.get("dual", {}), datetime.now(timezone.utc))
            if os.path.lexists(HOME / ".uninstalling"):
                print("上次卸载未完成，请继续执行 gip uninstall。")
            return
        if not idle and action != "check-search" and (action != "identity" or browser):
            raise SystemExit("已有后台任务，请先运行 gip stop 或在菜单选 7 停止。")
        if (idle and not original and action in ("probe", "run") and "--dry-run" not in args
                and pending_job(active)):
            waiting = resume.candidate(HOME)
            if waiting and not waiting["original"] and "--dual-stack" in waiting["args"]:
                # A foreground probe would replace the per-family health state
                # used to verify the pending boot slot.
                raise SystemExit("双栈任务正在等待开机恢复。请等待恢复，或用 gip stop 取消后单独检查。")
        if action == "resume":
            return manual_resume(args, active, control)
        if action != "install" and browser and not BROWSER_READY.is_file():
            print("独立 Chromium 未就绪。请先选菜单 8 或运行 gip install --browser。", file=sys.stderr)
            raise SystemExit(4 if action in ("identity", "check-search") else 1)
        if action == "install" and "--gip" in args:
            vps_launcher.install(BASE, HOME)
        runtime_environment(browser=browser and action != "install")
        if action in ("install", "browser-uninstall"):
            with child_guard():
                if action == "browser-uninstall":
                    return uninstall_browser()
                install(browser=browser)
                if "--gip" in args and not os.path.lexists(HOME / resume.OFF):
                    resume.timer(HOME, "install", interactive=sys.stdout.isatty())
                    resume.describe(HOME)
                return
        if not (HOME / ".ready").is_file():
            raise SystemExit("安装未完成，请重新执行 bash vps.sh install")
        if action == "check-search":
            from vps_memory import search_room
            _check_search_window(active, idle)
            if not search_room(browser=browser):
                raise SystemExit(4)
        check_env()
        if action == "check-search" and browser:
            raise SystemExit(_render_worker(args, active, idle))
        if action == "start":
            return launch(args, active, control, original)
        with child_guard():
            if action == "check-search":
                _check_search_window(active, idle)
                try:
                    rc = subprocess.call(command([action, *args]), pass_fds=(active,), timeout=35)
                except subprocess.TimeoutExpired:
                    raise SystemExit("独立检查已超时，后台计划不变。") from None
                raise SystemExit(rc)
            if action == "identity":
                dual = False
                if not idle:
                    try:
                        # Use the live schedule, never a previous job's health file.
                        dual = DUAL_DESCRIPTION in _read_schedule(PLAN).partition("。")[0]
                    except (OSError, ValueError):
                        pass  # The task can finish during this read.
                raise SystemExit(subprocess.call(
                    [PYTHON, "-I", "-B", BASE / "identity_check.py", *args],
                    env=dict(os.environ, GIP_ACTIVE="0" if idle else "1",
                             GIP_DUAL_ACTIVE="1" if dual else "0"), pass_fds=(active,)))
            with worker_command([action, *args], original) as (cmd, stream):
                raise SystemExit(subprocess.call(cmd, stdin=stream, pass_fds=(active,)))


def main(argv):
    os.umask(0o077)
    if argv == ["--private"]:
        try:
            argv = json.loads(sys.stdin.buffer.read(4097))
        except (ValueError, RecursionError):
            raise SystemExit("无法读取任务参数") from None
        if (not isinstance(argv, list) or not argv or not all(isinstance(a, str) and "\0" not in a for a in argv)
                or argv[0] not in ("start", "resume", "probe", "run", "upstream")
                or (argv[0] == "upstream" and argv[1:2] not in (["run"], ["start"], ["probe"]))):
            raise SystemExit("无效任务参数")
    elif argv and sensitive(argv) and argv[0] in ("start", "resume", "probe", "run", "upstream"):
        # Replace the original argv before forking the long-lived supervisor.
        with private_pipe(argv) as stream:
            os.dup2(stream.fileno(), 0, inheritable=True)
            os.execv(sys.executable, [sys.executable, "-I", "-B", str(BASE / "vps.py"), "--private"])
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
        if (set(args) - {"--browser", "--light", "--gip"} or len(args) != len(set(args))
                or ("--browser" in args and "--light" in args)):
            raise SystemExit(HELP)
    elif action == "identity":
        modes = set(args)
        if (len(modes) != len(args) or modes - {"--browser", "--offline", "--ipv4", "--ipv6"}
                or {"--ipv4", "--ipv6"} <= modes):
            raise SystemExit("用法：gip identity [--offline] [--ipv4 | --ipv6] [--browser]")
    elif action == "check-google":
        if args not in (["--ipv4"], ["--ipv6"]):
            raise SystemExit("用法：gip check-google --ipv4 或 gip check-google --ipv6")
    elif action == "check-search":
        if (not args or args[1:] not in ([], ["--compat"], ["--browser"])
                or not (len(args[0]) == 2 and args[0].isascii() and args[0].isalpha())):
            raise SystemExit("用法：gip check-search US [--compat | --browser]")
    elif action == "keywords":
        if len(args) > 1 or (args and not (len(args[0]) == 2 and args[0].isascii() and args[0].isalpha())):
            raise SystemExit("用法：gip keywords [US]")
    elif action == "logs":
        if args not in ([], ["--current"], ["--history"]):
            raise SystemExit("用法：gip logs [--current | --history]")
    elif action == "compat":
        if args not in ([], ["on"], ["off"]):
            raise SystemExit("用法：gip compat [on|off]")
    elif action == "autostart":
        if args not in ([], ["on"], ["off"]):
            raise SystemExit("用法：gip autostart [on|off]")
    elif action not in ("start", "resume", "regions", "probe", "exits", "fingerprint", "run"):
        if args or action not in ("stop", "uninstall", "browser-uninstall", "status", "_resume", "history",
                                  "report", "quality", "diagnose", "check-update", "update"):
            raise SystemExit(HELP)
    # A menu action spawns its own manager. Never keep this lock or its private HOME in the menu.
    previous = dict(os.environ)
    try:
        with ExitStack() as stack:
            control = os.open(BASE, os.O_RDONLY | os.O_DIRECTORY)
            stack.callback(os.close, control)
            # A status/menu call during the one-shot boot window must not lose the job.
            if action == "_resume":
                import fcntl
                fcntl.flock(control, fcntl.LOCK_EX)
            # A minimal checkout can lack the standalone root launcher. Keep
            # its original exclusive lock, including during uninstall retries.
            elif action in ("check-search", "stop", "update", "uninstall") and (BASE / "gip_root.py").is_file():
                from gip_root import manager_lock
                try:
                    manager_lock(control, action, __file__, stack)
                except BlockingIOError:
                    raise SystemExit("有其他管理命令正在执行，请稍后重试。") from None
                if not os.path.samestat(os.fstat(control), BASE.stat()):
                    raise SystemExit("安装目录已变化，请重新运行命令。")
            elif not lock(control):
                raise SystemExit("有其他管理命令正在执行，请稍后重试。")
            dispatch(action, args, control, original)
    finally:
        os.environ.clear()
        os.environ.update(previous)
    if action == "setup" and "--gip" not in args and os.environ.get("GIP_ROOT_MENU") != "1":
        print("以后打开菜单请运行 ~/google-ip/vps.sh")
        if sys.stdin.isatty():
            from vps_menu import menu
            menu(BASE)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, subprocess.CalledProcessError, OverflowError):
        sys.exit("操作失败，请检查 Python、venv、网络、可用空间和文件权限。")
