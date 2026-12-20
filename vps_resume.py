"""One private restart plan per managed installation. Never store shell commands."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re

import gip_history


PLAN = "resume.json"
OFF = "autostart.off"
LIMIT = 16384


def installation(home):
    # Disallow arbitrary development copies, temporary HOMEs and root workers.
    import pwd
    try:
        user = pwd.getpwuid(os.getuid())
    except KeyError:
        return None
    if not user.pw_uid or home.parent != Path(user.pw_dir) / "google-ip":
        return None
    checkout = home / "checkout.json"
    if checkout.is_symlink() or not checkout.is_file():
        return None
    if user.pw_name == "gip-runner" and user.pw_dir == "/var/lib/google-ip/home":
        return "dedicated"
    return "user"


def timer(home, action, *, interactive=False):
    kind = installation(home)
    if kind is None or (kind == "dedicated" and action != "status"):
        return False
    from gip_root import system_timer
    return system_timer(action, interactive=interactive)


def enabled(home):
    return not os.path.lexists(home / OFF) and timer(home, "status")


def configure(home, on, *, idle):
    if on:
        if not timer(home, "status") and not timer(home, "install", interactive=True):
            raise SystemExit("无法开启。需使用一键安装和运行中的 systemd，普通用户需 sudo。请检查权限和同名服务。")
        if os.path.lexists(home / OFF):
            if idle:
                forget(home)
            (home / OFF).unlink()
            sync(home)
    else:
        if not os.path.lexists(home / OFF):
            with (home / OFF).open("xb"):
                pass
            sync(home)
        if idle:
            forget(home)


def describe(home):
    if os.path.lexists(home / OFF):
        print("开机自启已关闭。手动启动和当前任务不受影响。")
    elif timer(home, "status"):
        print("开机自启已开启。仅恢复未停止的后台任务，开机后随机等待 1–3 分钟。")
    else:
        print("开机自启默认开启，当前未生效。需一键安装和 systemd，普通用户可在菜单 17 用 sudo 开启。")


def unregister(home):
    if installation(home) == "user" and timer(home, "present") and not timer(home, "remove"):
        raise SystemExit("未能清理开机自启，请核对 sudo 权限和 systemd 文件，再运行 gip uninstall。")


def boot():
    # Compare boots without persisting the system's raw boot ID.
    value = Path("/proc/sys/kernel/random/boot_id").read_bytes().strip()
    if not value:
        raise OSError("无法确认本次系统启动")
    return hashlib.sha256(value).hexdigest()


def proxy_settings():
    # Do not silently switch a proxied job to a direct connection on reboot.
    names = ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY")
    return any(os.environ.get(k) for name in names for k in (name, name.lower()))


def sync(home):
    folder = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def forget(home):
    try:
        (home / PLAN).unlink()
    except FileNotFoundError:
        return
    sync(home)


def prepare(home, args, original, end):
    # A running managed job also needs its private arguments for a live update.
    # Only candidate() grants permission to start the job after a reboot.
    if not installation(home):
        return None
    if proxy_settings():
        print("当前终端指定了代理环境，无法保证开机出口一致，本次任务只手动运行。")
        return None
    payload = json.dumps(dict(version=1, boot=boot(), args=args, original=original,
                              until=end), ensure_ascii=True)
    if len(payload) > LIMIT or home.stat().st_mode & 0o077:
        raise OSError("无法生成私有启动配置")
    return payload


def discard_inactive(home):
    """Called only with an idle job lock. A confirmed same-boot crash isn't a reboot."""
    if not os.path.lexists(home / PLAN):
        return
    data = gip_history.read_json(home / PLAN, private=True, limit=LIMIT)
    if os.path.lexists(home / OFF) or data.get("boot") == boot():
        forget(home)


def valid_plan(data):
    if not isinstance(data, dict):
        return False
    args = data.get("args")
    return (data.get("version") == 1 and type(data.get("original")) is bool
            and isinstance(args, list) and isinstance(data.get("until"), str)
            and all(isinstance(a, str) and "\0" not in a for a in args)
            and isinstance(data.get("boot"), str) and bool(re.fullmatch("[0-9a-f]{64}", data["boot"])))


def interrupted(home):
    return any(os.path.lexists(home / name) for name in ("stop", "halted", ".uninstalling"))


def candidate(home):
    if not enabled(home) or interrupted(home):
        return None
    data = gip_history.read_json(home / PLAN, private=True, limit=LIMIT)
    if not valid_plan(data) or data["boot"] == boot() or home.stat().st_mode & 0o077:
        return None
    return data


def update_slot(text, end, dual, jitter):
    """Parse the existing supervisor's published wait, including pre-update v1 jobs."""
    if text == "已完成最后一轮，等待计划结束" and end != "持续运行":
        return "4", None
    if re.fullmatch(r"(?:IPv[46] )?本轮执行中", text):
        return None
    match = re.fullmatch(
        r"下次启动 (?:IPv([46]) )?([0-9-]{10}T[0-9:]{8}\+00:00)，本次额外等待 ([0-9]{1,4}) 秒", text)
    if not match or bool(match[1]) != dual or int(match[3]) > jitter:
        raise ValueError("无法核实下一轮计划")
    when = datetime.fromisoformat(match[2])
    if end != "持续运行" and when > datetime.fromisoformat(end):
        raise ValueError("下次时间超过原截止时间")
    return match[1] or "4", when.timestamp()


def remaining(end):
    if end == "持续运行":
        return None
    when = datetime.fromisoformat(end)
    if when.tzinfo is None:
        raise ValueError("缺少时区")
    return (when - datetime.now(timezone.utc)).total_seconds()
