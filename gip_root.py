#!/usr/bin/python3 -I
"""Root-only manager. All repository code is executed by a separate, unprivileged process."""

from contextlib import ExitStack
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time

ACCOUNT = "gip-runner"
BASE = Path("/var/lib/google-ip")
HOME = BASE / "home"
SRC = HOME / "google-ip"
RECORD = BASE / "owner.json"
DRAFT = BASE / ".owner.next"
CHECKPOINTS = {phase: BASE / (".owner." + phase)
               for phase in ("cloned", "installed", "removing", "retiring")}
COMMANDS = (Path("/usr/local/bin/gip"), Path("/usr/local/sbin/gip"))
COMMAND = COMMANDS[0]
REPO = "https://github.com/ones20250/google_ip.git"
SHELL = "/usr/sbin/nologin"
SYSTEM = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8", "HOME": "/root"}
MENU_REMOVED = 79


# Only this fixed program crosses sudo. It accepts no unit content, paths or UIDs
# from the user and never imports anything from the installed checkout.
_TIMER_HELPER = r'''
from contextlib import ExitStack
import os, pwd, re, stat, subprocess, sys
from pathlib import Path

units = Path("/etc/systemd/system")
ctl = Path("/usr/bin/systemctl")
running = Path("/run/systemd/system").is_dir() and ctl.is_file()
action, scope = sys.argv[1:]
if os.geteuid() == 0:
    if scope == "root":
        user = pwd.getpwnam("gip-runner")
        if user.pw_dir != "/var/lib/google-ip/home":
            sys.exit(1)
    else:
        user = pwd.getpwuid(int(os.environ["SUDO_UID"]))
else:
    if action not in ("status", "present"):
        sys.exit(1)
    user = pwd.getpwuid(os.getuid())

uid, home = user.pw_uid, user.pw_dir
# Reject all syntax interpreted specially in systemd paths and command lines.
if uid <= 0 or not re.fullmatch(r"(/[A-Za-z0-9_.-]+)+", home) or any(p in (".", "..") for p in home.split("/")):
    sys.exit(1)
base = home + "/google-ip"
state = base + "/.google-ip-vps"
name = f"gip-resume-{uid}"
service = units / (name + ".service")
timer = units / (name + ".timer")
wants = units / "timers.target.wants"
link = wants / timer.name
dest = "../" + timer.name
header = f"# ones20250/google_ip resume v1 uid={uid}\n"
contents = {
    service: (header + f"""[Unit]
Description=Restore a manually started gip job
Wants=network-online.target
After=network-online.target
ConditionPathExists={state}/resume.json
ConditionPathExists=!{state}/autostart.off
ConditionPathExists=!{state}/halted
ConditionPathExists=!{state}/stop
ConditionPathExists=!{state}/.uninstalling

[Service]
Type=oneshot
RemainAfterExit=yes
User={uid}
NoNewPrivileges=yes
UMask=0077
Environment=HOME={home} LANG=C.UTF-8
ExecStart=/usr/bin/python3 -I -B {base}/vps.py _resume
""").encode(),
    timer: (header + """[Unit]
Description=Check gip recovery once after boot

[Timer]
OnBootSec=60s
RandomizedDelaySec=120s
AccuracySec=1s

[Install]
WantedBy=timers.target
""").encode()
}
def trusted(path):
    st = path.lstat()
    return stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022

def matches(path):
    st = path.lstat()
    if st.st_uid != 0 or st.st_nlink != 1:
        return False
    if path == link:
        return stat.S_ISLNK(st.st_mode) and os.readlink(path) == dest
    return (stat.S_ISREG(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o644
            and st.st_size == len(contents[path]) and path.read_bytes() == contents[path])

def control(*args):
    subprocess.run([ctl, *args], check=True, timeout=30, stdin=subprocess.DEVNULL,
                   env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"})

def safe_unlink(path):
    if not matches(path):
        sys.exit("自启文件已变化，已保留。")
    path.unlink()

def discard(path, before):
    if os.path.lexists(path):
        now = path.lstat()
        if now.st_nlink == 1 and os.path.samestat(before, now):
            path.unlink()

def main():
    if not all(trusted(p) for p in (Path("/etc"), units.parent, units)):
        return False
    if os.path.lexists(wants) and not trusted(wants):
        return False
    existing = {p for p in (*contents, link) if os.path.lexists(p)}
    owned = {p for p in existing if matches(p)}
    if action == "remove" and not owned:
        if existing:
            print("存在未能核实归属的同名 systemd 文件，已保留，请核对", name, file=sys.stderr)
        return True
    if existing != owned:
        return False
    # Never shadow another unit or run local overrides when stopping ours.
    for folder in (units, Path("/run/systemd/system"), Path("/usr/local/lib/systemd/system"),
                   Path("/usr/lib/systemd/system"), Path("/lib/systemd/system")):
        for path in contents:
            other = folder / path.name
            if (other != path and os.path.lexists(other)) or os.path.lexists(str(other) + ".d"):
                return False
    if action == "status":
        return running and len(owned) == 3
    if action == "remove":
        if running:
            for path in (timer, service):
                if path in owned:
                    control("stop", path.name)
        for path in (link, timer, service):
            if path in owned:
                safe_unlink(path)
        if running:
            control("daemon-reload")
        return True
    if action != "install" or not running:
        return False
    if len(owned) == 3:
        return True
    # Publish the enable link last. Do not start this timer in the current boot.
    os.umask(0o022)
    with ExitStack() as cleanup:
        for path, data in contents.items():
            if path in owned:
                continue
            with path.open("xb") as out:
                cleanup.callback(discard, path, os.fstat(out.fileno()))
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            if not matches(path):
                return False
        if link not in owned:
            wants.mkdir(mode=0o755, exist_ok=True)
            link.symlink_to(dest)
            cleanup.callback(safe_unlink, link)
        control("daemon-reload")
        cleanup.pop_all()
    return True

try:
    sys.exit(0 if main() else 1)
except (OSError, subprocess.SubprocessError):
    sys.exit(1)
'''


def system_timer(action, *, interactive=False):
    """Manage this account's boot timer. Queries never request privileges."""
    if action not in ("status", "present", "install", "remove"):
        raise ValueError("未知自启操作")
    root = os.geteuid() == 0
    if action in ("present", "remove"):
        user = lookup(pwd.getpwnam) if root else pwd.getpwuid(os.getuid())
        if user is None:
            return action == "remove"
        folder = Path("/etc/systemd/system")
        name = f"gip-resume-{user.pw_uid}"
        paths = (folder / (name + ".service"), folder / (name + ".timer"),
                 folder / "timers.target.wants" / (name + ".timer"))
        present = any(exists(path) for path in paths)
        if action == "present":
            return present
        if not present:
            return True
    if action in ("install", "status") and not Path("/run/systemd/system").is_dir():
        return False
    command = ["/usr/bin/python3", "-I", "-B", "-c", _TIMER_HELPER, action, "root" if root else "user"]
    if not root and action in ("install", "remove"):
        command = ["/usr/bin/sudo", *([] if interactive or action == "remove" else ["-n"]), *command]
    try:
        return subprocess.run(command, cwd="/", env=SYSTEM if root else None, stdin=subprocess.DEVNULL,
                              timeout=150, stderr=subprocess.DEVNULL if not interactive and action != "remove"
                              else None).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def exists(path):
    return os.path.lexists(path)


def identity(path):
    info = path.lstat()
    return [info.st_dev, info.st_ino]


def directory(path, owner=0):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == owner and not info.st_mode & 0o022,
            f"目录权限、类型或所有者异常，已停止操作 {path}")


def root_file(path, mode):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == 0
            and stat.S_IMODE(info.st_mode) == mode, f"管理文件已变化，已保留 {path}")


def select_command():
    # A hosting provider can give a non-root user write access to /usr/local/bin.
    # Never put a privileged command there or change that directory's permissions.
    for parent in (Path("/var"), BASE.parent, Path("/usr"), Path("/usr/local")):
        directory(parent)
    if exists(BASE):
        directory(BASE)
        require(exists(RECORD), "专属目录缺少归属记录，已保留。请先核对 /var/lib/google-ip 和 gip-runner。")
        root_file(RECORD, 0o600)
        stored = json.loads(RECORD.read_text(encoding="utf-8"))["command"]
        for candidate in COMMANDS:
            if str(candidate) == stored:
                return candidate
        raise SystemExit("安装记录中的命令位置异常，已保留。")
    for candidate in COMMANDS:
        require(not exists(candidate), f"已有同名命令，已保留 {candidate}")
    for candidate in COMMANDS:
        try:
            directory(candidate.parent)
        except (OSError, SystemExit):
            continue
        return candidate
    raise SystemExit("找不到 root 独占的 /usr/local/bin 或 /usr/local/sbin。请检查目录归属和权限。")


def check_paths():
    for parent in (Path("/var"), BASE.parent, Path("/usr"), Path("/usr/local"), COMMAND.parent):
        directory(parent)
    with open("/proc/self/mountinfo", "rb") as mounts:
        for line in mounts:
            point = line.split()[4]
            require(point not in (bytes(BASE), bytes(COMMAND)) and not point.startswith(bytes(BASE) + b"/"),
                    "安装目录或命令处存在挂载点，已停止操作。")


def lookup(getter):
    try:
        return getter(ACCOUNT)
    except KeyError:
        return None


def account(check_lock=True, tag=None):
    user = lookup(pwd.getpwnam)
    group = lookup(grp.getgrnam)
    require(user and group and (tag is None or user.pw_gecos == tag) and
            user.pw_uid > 0 and user.pw_gid == group.gr_gid > 0 and
            user.pw_shell == SHELL and user.pw_dir == str(HOME) and not group.gr_mem
            and set(os.getgrouplist(ACCOUNT, user.pw_gid)) == {user.pw_gid}
            and not any(p.pw_name != ACCOUNT and p.pw_gid == user.pw_gid for p in pwd.getpwall()),
            "专属账号或组信息已变化，未接管或删除。")
    if check_lock:
        status = subprocess.check_output(["/usr/bin/passwd", "-S", ACCOUNT], env=SYSTEM).split()
        require(status[1:2] == [b"L"], "专属账号未锁定，已停止操作。")
    return [user.pw_uid, user.pw_gid]


def remove_account(ids, rollback=False, tag=None):
    if lookup(pwd.getpwnam):
        require(account(check_lock=not rollback, tag=tag) == ids, "账号标识已变化，已保留。")
        subprocess.run(["/usr/sbin/userdel", ACCOUNT], env=SYSTEM, check=True)
    require(not lookup(pwd.getpwnam) and not any(p.pw_uid == ids[0] or p.pw_gid == ids[1]
                                                for p in pwd.getpwall()), "账号或组仍在使用，已停止清理。")
    # Some distributions keep a user-private group after userdel.
    group = lookup(grp.getgrnam)
    if group:
        require(group.gr_gid == ids[1] and not group.gr_mem, "用户组发生变化，已保留。")
        subprocess.run(["/usr/sbin/groupdel", ACCOUNT], env=SYSTEM, check=True)
    require(not lookup(grp.getgrnam), "专属组仍存在，请检查账号配置。")


def write_record(stream, record):
    stream.write(json.dumps(record).encode())
    stream.flush()
    os.fsync(stream.fileno())


def checkpoint_files(record):
    files = set()
    for phase, expected in record.get("checkpoints", {}).items():
        path = CHECKPOINTS[phase]
        if record["phase"] == "retiring" and not exists(path):
            continue  # A previous teardown may have removed unused checkpoints.
        root_file(path, 0o600)
        require(identity(path) == expected, f"安装暂存记录已替换，已保留 {path}")
        files.add(path)
    return files


def save(record):
    # Each phase is entered at most once. Its empty file was registered before
    # publishing BASE, so a partial write is safe to retry on the same inode.
    if "draft" in record or "checkpoints" in record:
        if "draft" in record:
            path, expected = DRAFT, record.pop("draft")
        else:
            phase = record["phase"]
            path, expected = CHECKPOINTS[phase], record["checkpoints"].pop(phase)
        root_file(path, 0o600)
        require(identity(path) == expected, "安装暂存记录已替换，已保留。")
        with path.open("wb") as stream:
            write_record(stream, record)
        path.replace(RECORD)
        return
    # Older installations have no pre-registered files. Never claim a file by name.
    with tempfile.NamedTemporaryFile(dir=BASE, delete=False) as stream:
        path = Path(stream.name)
        try:
            write_record(stream, record)
            path.replace(RECORD)
        finally:
            path.unlink(missing_ok=True)


def publish(source, target, expected):
    # Siblings on the same filesystem. No clobber even when another installer
    # creates the destination after our initial checks. mv -n may return success on a skip.
    require(not exists(target), f"目标已存在，未覆盖 {target}")
    subprocess.run(["/usr/bin/mv", "-Tn", "--", source, target], check=True, env=SYSTEM)
    require(not exists(source) and identity(target) == expected, f"无法确认安装路径，已停止 {target}")


def provision(revision):
    require(not exists(COMMAND) and not lookup(pwd.getpwnam) and not lookup(grp.getgrnam),
            "已有 gip 命令或 gip-runner 账号、组，未覆盖。请核对已有安装。")
    # Register every inode before exposing a fixed path or creating an account.
    # A kill before publication may leave private staging paths, never an unmarked
    # /var/lib/google-ip, public command, account or source directory.
    tag = "gip-" + secrets.token_hex(16)
    stage = BASE.with_name("." + tag)
    pending = COMMAND.with_name("." + tag)
    home = stage / HOME.name
    source = home / SRC.name
    marker = stage / RECORD.name
    draft = stage / DRAFT.name
    with ExitStack() as rollback:
        for path in (stage, home, source):
            path.mkdir(mode=0o700)
            rollback.callback(path.rmdir)
        data = Path(__file__).read_bytes()
        with pending.open("xb") as target:
            rollback.callback(pending.unlink)
            target.write(data)
            target.flush()
            os.fchmod(target.fileno(), 0o700)
            os.fsync(target.fileno())
        draft.touch(mode=0o600, exist_ok=False)
        rollback.callback(draft.unlink)
        checkpoints = {}
        for phase, path in CHECKPOINTS.items():
            slot = stage / path.name
            slot.touch(mode=0o600, exist_ok=False)
            rollback.callback(slot.unlink)
            checkpoints[phase] = identity(slot)
        record = {"phase": "preparing", "tag": tag, "revision": revision,
                  "checkpoints": checkpoints,
                  "base": identity(stage), "home": identity(home), "source": identity(source), "draft": identity(draft),
                  "command": str(COMMAND), "launcher": identity(pending),
                  "digest": hashlib.sha256(data).hexdigest()}
        with marker.open("xb") as stream:
            rollback.callback(marker.unlink)
            write_record(stream, record)
        publish(stage, BASE, record["base"])
        rollback.pop_all()


def resume_provision(record, revision, pinned):
    tag = record["tag"]
    require(re.fullmatch("gip-[0-9a-f]{32}", tag) and record["base"] == identity(BASE)
            and record["command"] == str(COMMAND), "安装登记与实际路径不符，未接管。")
    require(not pinned or record["revision"] in (revision, None), "请用上次安装的提交编号重试。")
    pending = COMMAND.with_name("." + tag)
    launcher = pending if exists(pending) else COMMAND
    require(launcher == COMMAND or not exists(COMMAND), "已有同名命令，已保留。")
    root_file(DRAFT, 0o600)
    root_file(launcher, 0o700)
    require(identity(launcher) == record["launcher"] and
            hashlib.sha256(launcher.read_bytes()).hexdigest() == record["digest"]
            == hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "管理入口或版本已变化，请用上次安装脚本重试。")
    require(identity(HOME) == record["home"] and identity(SRC) == record["source"]
            and identity(DRAFT) == record["draft"]
            and set(BASE.iterdir()) == {RECORD, HOME, DRAFT} | checkpoint_files(record)
            and set(HOME.iterdir()) == {SRC}
            and not any(SRC.iterdir()), "未完成安装的目录已变化，已保留。")
    if not lookup(pwd.getpwnam):
        require(launcher == pending and not lookup(grp.getgrnam), "账号或组状态异常，已保留。")
        directory(HOME)
        directory(SRC)
        subprocess.run(["/usr/sbin/useradd", "--system", "--user-group", "--no-create-home",
                        "--no-log-init", "--shell", SHELL, "--home-dir", HOME,
                        "--comment", tag, ACCOUNT], env=SYSTEM, check=True)
        user = pwd.getpwnam(ACCOUNT)
        try:
            require(account(tag=tag) == [user.pw_uid, user.pw_gid], "账号创建后身份不一致。")
        except (SystemExit, OSError, subprocess.CalledProcessError):
            remove_account([user.pw_uid, user.pw_gid], rollback=True, tag=tag)
            SRC.rmdir()
            HOME.rmdir()
            pending.unlink()
            DRAFT.unlink()
            for path in checkpoint_files(record):
                path.unlink()
            RECORD.unlink()
            BASE.rmdir()
            raise
    # A matching name, shell and home are not ownership evidence. useradd writes
    # the unique installation tag in the same account record as the UID and GID.
    ids = account(tag=tag)
    require(record["revision"] or revision, "请重新执行一键安装命令，以核实源码版本。")
    if HOME.lstat().st_uid == 0:
        directory(HOME)
        if SRC.lstat().st_uid == 0:
            directory(SRC)
            os.chown(SRC, *ids)
        directory(SRC, ids[0])
        os.chown(HOME, *ids)
    directory(HOME, ids[0])
    directory(SRC, ids[0])
    BASE.chmod(0o711)
    if launcher == pending:
        publish(pending, COMMAND, record["launcher"])
    record.update(ids=ids, phase="cloning", revision=record["revision"] or revision)
    save(record)


def verify():
    check_paths()
    directory(BASE)
    root_file(RECORD, 0o600)
    record = json.loads(RECORD.read_text(encoding="utf-8"))
    require(record["base"] == identity(BASE) and record["command"] == str(COMMAND),
            "管理目录与原记录不符，已保留。")
    require(record["phase"] != "preparing", "首次安装尚未完成，请重新执行原安装命令。")
    checkpoint_files(record)
    retiring = record["phase"] == "retiring"
    if not retiring or exists(COMMAND):
        root_file(COMMAND, 0o700)
        require(record["launcher"] == identity(COMMAND)
                and record["digest"] == hashlib.sha256(COMMAND.read_bytes()).hexdigest(),
                "管理入口与原记录不符，已保留。")
    if not retiring or lookup(pwd.getpwnam):
        require(record["ids"] == account(tag=record.get("tag")), "账号与原记录不符，已保留。")
    if retiring:
        require(not exists(HOME), "专属家目录重新出现，已停止清理。")
        return record
    if exists(HOME):
        directory(HOME, record["ids"][0])
        require(identity(HOME) == record["home"], "专属家目录已替换，已保留。")
    else:
        require(record["phase"] == "removing", "专属家目录异常，请先检查安装记录。")
    return record


def run_as_worker(record, args, interactive=False, *, capture=False):
    uid, gid = record["ids"]
    env = {"HOME": str(HOME), "USER": ACCOUNT, "LOGNAME": ACCOUNT, "PATH": "/usr/bin:/bin",
           "LANG": "C.UTF-8", "GIT_TERMINAL_PROMPT": "0", "GIP_ROOT_MENU": "1"}
    command = ["/usr/bin/setpriv", "--reuid", str(uid), "--regid", str(gid), "--clear-groups",
               "--no-new-privs", *args]
    # Close inherited descriptors and detach from the root controlling terminal.
    with subprocess.Popen(command, env=env, cwd=HOME, start_new_session=True,
                          stdout=subprocess.PIPE if capture else None,
                          stdin=None if interactive else subprocess.DEVNULL) as child:
        try:
            if capture:
                stdout, _ = child.communicate()
                require(child.returncode == 0, "无法核实源码版本，请检查当前安装。")
                return stdout.strip().decode("ascii")
            return child.wait()
        except KeyboardInterrupt:
            child.send_signal(2)
            raise


def checked_source(record):
    directory(SRC, record["ids"][0])
    require(identity(SRC) == record["source"], f"源码目录未登记或已替换，已保留 {SRC}")


def fetch_source(record):
    # Reuse only the originally registered directory. Never reset an existing tree.
    checked_source(record)
    git = ["/usr/bin/git", "--no-optional-locks", "-C", str(SRC), "-c", "credential.helper="]

    def run(*args):
        return run_as_worker(record, [*git, *args])

    if not exists(SRC / ".git"):
        require(not any(SRC.iterdir()), f"源码目录已有额外文件，已保留 {SRC}")
        require(run("init", "--quiet", "-b", "main") == 0, "无法初始化源码目录。")
    directory(SRC / ".git", record["ids"][0])
    if run("config", "--get", "remote.origin.url", "^https://github[.]com/ones20250/google_ip[.]git$") != 0:
        require(run("remote", "add", "origin", REPO) == 0, "无法核实源码地址，已保留目录。")
    if run("show-ref", "--verify", "--quiet", "refs/heads/main") != 0:
        require(all(item.name == ".git" for item in SRC.iterdir()), f"发现未登记内容，已保留 {SRC}")
        require(run("fetch", "--quiet", "--depth", "1", "--no-tags", "origin",
                    record["revision"] + ":refs/remotes/origin/main") == 0,
                "下载失败。可重试原安装命令。")
        require(run("checkout", "--quiet", "--track", "-b", "main", "origin/main") == 0,
                "检出源码失败。请检查安装目录。")


def setup(record, mode, revision=None, pinned=False):
    if record["phase"] == "empty":
        require(revision, "请重新执行一键安装命令，以核实源码版本。")
        require(not exists(SRC), f"发现未登记的源码，已保留 {SRC}，请核对后移走。")
        SRC.mkdir(mode=0o700)
        os.chown(SRC, *record["ids"])
        record.update(source=identity(SRC), phase="cloning", revision=revision)
        save(record)
    require(record["phase"] in ("cloning", "cloned", "installed"), "已进入卸载流程，请继续执行 gip uninstall。")
    checked_source(record)
    if record["phase"] == "cloning":
        require(not pinned or record["revision"] == revision, "已有未完成的安装，请使用原提交编号重试。")
        fetch_source(record)
    actual = run_as_worker(record, ["/usr/bin/git", "--no-optional-locks", "-C", str(SRC),
                                   "rev-parse", "HEAD"], capture=True)
    require(re.fullmatch("[a-f0-9]{40}", actual) and (not pinned or actual == revision),
            "源码与指定版本不一致，未执行。请使用 gip update 更新。")
    # The root record binds the original provisioning revision, account, command and
    # directory inodes. In-place updates run entirely as the unprivileged owner.
    if actual != record.get("revision", actual):
        require(record["phase"] == "installed" and run_as_worker(record, [
            "/usr/bin/python3", "-I", "-B", str(SRC / "vps_update.py"), "--verify-installed", actual
        ]) == 0, "当前副本与受管更新清单不符，已停止修复。")
    print(f"源码版本 {actual}", flush=True)
    if record["phase"] == "cloning":
        record["phase"] = "cloned"
        save(record)
    marker = str(SRC / ".google-ip-vps/checkout.json")
    has_record = run_as_worker(record, ["/usr/bin/test", "-f", marker]) == 0
    require(has_record or record["phase"] == "cloned", "安装记录缺失，保留源码。请先核对后再卸载。")
    action = "install" if has_record else "setup"
    code = run_as_worker(record, ["/bin/bash", str(SRC / "vps.sh"), action, mode])
    require(code == 0, "安装未完成。可重试原安装命令，或用 gip uninstall 清理。")
    if record["phase"] != "installed":
        record.update(phase="installed")
        save(record)
    # An older installed manager cannot uninstall new units.
    if record.get("digest") == hashlib.sha256(Path(__file__).read_bytes()).hexdigest():
        if system_timer("install"):
            print("已登记 systemd 开机恢复。可在菜单 17 查看或切换。")
        else:
            print("未能登记开机恢复，请核对 systemd 和同名服务。手动运行不受影响。")


def finalize(record):
    require(verify() == record, "安装记录已变化，已保留。")
    require(set(BASE.iterdir()) <= {RECORD, HOME} | checkpoint_files(record),
            f"存在额外文件，已保留 {BASE}，请核对后重试。")
    if exists(HOME):
        if record["phase"] != "removing":
            record.update(phase="removing")
            save(record)
        try:
            HOME.rmdir()
        except OSError:
            raise SystemExit(f"专属目录仍有内容或正在使用，已保留账号和命令。请核对并移走需保留的文件后执行 gip uninstall。目录 {HOME}") from None
    # Record the transition before userdel. A retry may find just the private group.
    if record["phase"] != "retiring":
        record.update(phase="retiring")
        save(record)
    if lookup(pwd.getpwnam):
        require(system_timer("remove"), "开机恢复服务清理失败，请核对 systemd 配置后重试 gip uninstall。")
    remove_account(record["ids"], tag=record.get("tag"))
    for path in checkpoint_files(record):
        path.unlink()
    # Keep the ownership record until the fixed path has been retired. A kill
    # after the rename cannot strand an unmarked /var/lib/google-ip.
    require(set(BASE.iterdir()) == {RECORD}, f"存在额外文件，已保留 {BASE}，请核对后重试。")
    stage = BASE.with_name(".gip-" + secrets.token_hex(16))
    BASE.chmod(0o700)
    COMMAND.unlink(missing_ok=True)
    publish(BASE, stage, record["base"])
    (stage / RECORD.name).unlink()
    stage.rmdir()
    print("卸载完成。已清除专属账号、组、目录和 gip 命令，系统共用软件保留。")


def manager_lock(control, action, entry, stack):
    """Wait only for a one-shot check. Never run a writer without the main lock.

    Mark the check by locking the existing entry file. No lock files, user
    supplied PIDs or writable source imports are needed by the root launcher.
    """
    exclusive = fcntl.LOCK_EX | fcntl.LOCK_NB
    try:
        fcntl.flock(control, exclusive)
    except BlockingIOError:
        if action not in ("stop", "update", "uninstall"):
            raise
        with open(entry, "rb") as marker:
            deadline = time.monotonic() + 38
            announced = False
            while True:
                checking = False
                try:
                    fcntl.flock(marker, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    checking = True
                    if not announced:
                        print("等待独立搜索检查结束，按 Ctrl+C 可取消等待。", file=sys.stderr, flush=True)
                        announced = True
                    time.sleep(0.1)
                try:
                    fcntl.flock(control, exclusive)
                    break
                except BlockingIOError:
                    if not checking or time.monotonic() >= deadline:
                        raise
            if not os.path.samestat(os.fstat(marker.fileno()), os.stat(entry)):
                raise SystemExit("入口已更新，请重新运行命令。")
    if action == "check-search":
        marker = stack.enter_context(open(entry, "rb"))
        fcntl.flock(marker, exclusive)


def manage(args):
    global COMMAND
    require(os.geteuid() == os.getuid() == 0, "请用安装时的 root 账号管理此副本。")
    os.umask(0o077)
    os.chdir("/")
    COMMAND = select_command()
    check_paths()
    installing = args[:2] in (["--provision", "--light"], ["--provision", "--browser"])
    if installing:
        require(len(args) == 2 or (len(args) == 4 and re.fullmatch("[a-f0-9]{40}", args[2])
                                   and args[3] in ("yes", "no")), "提交编号或安装参数无效。")
    # Use a stable, trusted directory descriptor across creation and removal of BASE.
    with ExitStack() as stack:
        lock = os.open(BASE.parent, os.O_RDONLY | os.O_DIRECTORY)
        stack.callback(os.close, lock)
        manager_lock(lock, args[0] if args else "menu", __file__, stack)
        if installing:
            revision = args[2] if len(args) == 4 else None
            pinned = args[-1] == "yes"
            if not exists(BASE):
                provision(revision)
            directory(BASE)
            root_file(RECORD, 0o600)
            initial = json.loads(RECORD.read_text(encoding="utf-8"))
            if initial["phase"] == "preparing":
                resume_provision(initial, revision, pinned)
        record = verify()
        if record["phase"] == "retiring":
            require(installing or args == ["uninstall"], "上次卸载未完成，请执行 gip uninstall。")
            finalize(record)
            if installing:
                raise SystemExit("已完成上次卸载，如需安装请重新执行安装命令。")
            return 0
        if installing:
            setup(record, args[1], revision, pinned)
            print(f"管理命令已就绪 {COMMAND}")
            return 0
        if args == ["uninstall"] and (record["phase"] == "removing" or not exists(SRC)):
            finalize(record)
            return 0
        require(record["phase"] != "removing", "请继续执行 gip uninstall。")
        checked_source(record)
        if record["phase"] == "cloning":
            if args == ["uninstall"] and not any(SRC.iterdir()):
                SRC.rmdir()
                finalize(record)
                return 0
            raise SystemExit(f"源码下载尚未完成。请重新执行安装命令，或先将 {SRC} 移至专属家目录外再卸载。")
        args = args or ["menu"]
        code = run_as_worker(record, ["/bin/bash", str(SRC / "vps.sh"), *args], interactive=True)
        if (args == ["uninstall"] and code == 0) or (args == ["menu"] and code == MENU_REMOVED):
            finalize(record)
            return 0
        return code


if __name__ == "__main__":
    try:
        sys.exit(manage(sys.argv[1:]))
    except BlockingIOError:
        sys.exit("有其他 gip 管理操作进行中，请关闭其他菜单后重试。")
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError, TypeError) as exc:
        sys.exit(f"管理操作失败（{type(exc).__name__}）。请核对 /var/lib/google-ip、账号和命令，再重试原操作。")
