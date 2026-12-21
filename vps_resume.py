"""One private restart plan per managed installation. Never store shell commands."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re

import gip_history


PLAN = "resume.json"
LAST = "last-plan.json"  # only an explicit manual command may consume this file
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


def forget_last(home):
    path = home / LAST
    if os.path.lexists(path):
        path.unlink()
        sync(home)


def last(home):
    """Return only a private, unexpired manual plan. Never grant boot permission."""
    if not os.path.lexists(home / LAST):
        return None
    data = gip_history.read_json(home / LAST, private=True, limit=LIMIT + 1024)
    if (not valid_plan(data) or data.get("manual") is not True or home.stat().st_mode & 0o077
            or (data["until"] != "持续运行" and not re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}\+00:00", data["until"]))
            or not isinstance(data.get("slot", ""), str)):
        raise ValueError("上次任务配置不完整或权限异常")
    try:
        seconds = remaining(data["until"])
    except (ValueError, OverflowError):
        raise ValueError("原截止时间异常") from None
    if seconds is not None and seconds <= 0:
        forget_last(home)
        raise ValueError("原计划已到期，已清除恢复记录")
    return data


def explicit_deadline(value):
    """An old stopped release discarded its settings. Never guess an absolute end."""
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:Z|[+-]\d\d:\d\d)", value):
        raise ValueError
    if value[-1] != "Z" and (int(value[-5:-3]) >= 24 or int(value[-2:]) >= 60):
        raise ValueError
    when = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    left = when - datetime.now(timezone.utc)
    if left.total_seconds() <= 0:
        raise ValueError
    # The existing v1 format expects a positive day count for any timed job.
    # launch always uses the exact, separately supplied deadline.
    return when.isoformat(timespec="seconds"), str(left.days + 1)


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
    elif valid_plan(data) and not data["original"] and "--dual-stack" in data["args"]:
        # status can run before the delayed timer. Keep its schedule and deadline
        # together until restore() verifies both under the job and control locks.
        return True
    return False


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


def boot_slot(text, end, interval, jitter, routes, now):
    """A waiting dual job keeps its next turn. Never replay a half-run request."""
    if not routes or all(routes.get(f, {}).get("phase") == "线路未通" for f in ("4", "6")):
        raise ValueError("双栈线路状态异常")
    slot = update_slot(text, end, True, jitter)
    if slot:
        # A normal next_slot() is never further away than one full interval.
        # Reject impossible future times, including a large backwards clock step.
        if slot[1] is not None and slot[1] > now + interval * 60 + jitter + 1:
            raise ValueError("下一轮时间异常")
        return (text, *slot)
    match = re.fullmatch(r"IPv([46]) 本轮执行中", text)
    if not match:
        raise ValueError("无法核实中断的线路")
    current = match[1]
    phase = routes.get(current, {}).get("phase")
    if phase == "失败":
        raise ValueError("上次运行失败")
    # A memory wait did not advance the rotation. In all other cases the
    # interrupted worker might have reached the network before power was lost.
    family = current if phase == "资源等待" else ("6" if current == "4" else "4")
    stamp = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")
    return f"下次启动 IPv{family} {stamp}，本次额外等待 0 秒", family, now


def remaining(end):
    if end == "持续运行":
        return None
    when = datetime.fromisoformat(end)
    if when.tzinfo is None:
        raise ValueError("缺少时区")
    return (when - datetime.now(timezone.utc)).total_seconds()
