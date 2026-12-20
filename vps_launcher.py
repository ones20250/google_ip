"""Register the short command without modifying shell profiles or replacing user files."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess

SYSTEM = Path("/usr/local/bin/gip")
RECORD = "launcher.json"


@contextmanager
def create_exclusive(path):
    """Roll back our incomplete file on write, sync or close failure."""
    original = None
    try:
        with path.open("xb") as stream:
            original = os.fstat(stream.fileno())
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        if original is not None:
            try:
                current = path.lstat()
                if current.st_nlink == 1 and os.path.samestat(original, current):
                    path.unlink()
            except FileNotFoundError:
                pass
        raise


def launcher(uid):
    # Even a system-wide command may only run this user's copy, never as root.
    return f"""#!/bin/bash
# ones20250/google_ip launcher v1
if (( EUID != {uid} || EUID == 0 )); then
    echo '请使用安装 gip 的普通用户运行。' >&2
    exit 1
fi
exec /bin/bash -- "$HOME/google-ip/vps.sh" "$@"
""".encode()


# The privileged operation is limited to a single fixed regular file. No paths
# or executable code are read from the user's checkout by this helper.
_SYSTEM_HELPER = r"""
import os, stat, sys
target = "/usr/local/bin/gip"
uid = int(os.environ["SUDO_UID"])
assert uid > 0
content = CONTENT
folder = os.stat("/usr/local/bin")
if folder.st_uid != 0 or folder.st_mode & 0o022:
    sys.exit("拒绝使用非管理员独占的系统目录")
if sys.argv[1] == "add":
    with open(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o755), "wb") as f:
        f.write(content)
        os.fchmod(f.fileno(), 0o755)
elif sys.argv[1] == "remove":
    info = os.lstat(target)
    if (stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
            and (info.st_dev, info.st_ino) == tuple(map(int, sys.argv[2:]))
            and info.st_size == len(content) and open(target, "rb").read() == content):
        os.unlink(target)
    else:
        sys.exit("gip 已变化，保留现有命令。")
"""


def system_command(action, *identity):
    sudo = "/usr/bin/sudo"
    if not os.access(sudo, os.X_OK):
        raise SystemExit("无法管理 /usr/local/bin/gip。请先将 ~/.local/bin 加入 PATH 再安装。")
    helper = _SYSTEM_HELPER.replace("CONTENT", repr(launcher(os.getuid())))
    try:
        subprocess.run([sudo, "/usr/bin/python3", "-I", "-B", "-c", helper, action,
                        *map(str, identity)], check=True, cwd="/")
    except (OSError, subprocess.CalledProcessError):
        if action == "add":
            raise SystemExit('系统目录注册失败。请执行 export PATH="$HOME/.local/bin:$PATH" 后重新安装。') from None
        raise SystemExit("系统命令清理失败。已保留运行目录，请检查 sudo 权限再卸载。") from None


def choices(home):
    return {"local": home / ".local/bin/gip", "bin": home / "bin/gip", "system": SYSTEM}


def _same(path, record):
    info = path.lstat()
    uid = 0 if path == SYSTEM else os.getuid()
    return (stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1
            and [info.st_dev, info.st_ino] == record.get("identity")
            and info.st_size == len(launcher(os.getuid()))
            and path.read_bytes() == launcher(os.getuid()))


def install(base, runtime):
    home = Path.home()
    if os.getuid() == 0 or base != home.resolve() / "google-ip" or not (runtime / "checkout.json").is_file():
        raise SystemExit("短命令只支持普通用户的一键安装目录 ~/google-ip。")
    marker = runtime / RECORD
    if os.path.lexists(marker):
        record = _load(marker)
        current = choices(home)[record["entry"]]
        if current.exists() and _same(current, record) and shutil.which("gip") == str(current):
            return
        raise SystemExit("已有 gip 记录与命令不一致，未覆盖。请检查 PATH 和现有命令。")
    if shutil.which("gip"):
        raise SystemExit("已有同名 gip，未覆盖。请使用 ~/google-ip/vps.sh 直接管理本副本。")
    path_dirs = {Path(p) for p in os.get_exec_path() if os.path.isabs(p)}
    for key, target in choices(home).items():
        if target.parent not in path_dirs:
            continue
        if os.path.lexists(target):
            raise SystemExit(f"已存在 {target}，未覆盖。")
        record = {"entry": key, "created": [], "directories": {}}
        if target == SYSTEM:
            print("当前 PATH 没有用户命令目录，将用 sudo 在 /usr/local/bin 注册专属 gip，卸载时也需要 sudo。", flush=True)
            system_command("add")
            info = target.lstat()
        else:
            try:
                for directory in (home / ".local", target.parent) if key == "local" else (target.parent,):
                    if directory.is_symlink():
                        raise SystemExit(f"拒绝在符号链接目录中写入 {directory}")
                    if not directory.exists():
                        directory.mkdir(mode=0o700)
                        info = directory.lstat()
                        record["created"].append(directory.name)
                        record["directories"][directory.name] = [info.st_dev, info.st_ino]
                    if not directory.is_dir() or directory.stat().st_uid != os.getuid():
                        raise SystemExit("用户命令目录归属异常")
                with create_exclusive(target) as stream:
                    stream.write(launcher(os.getuid()))
                    os.fchmod(stream.fileno(), 0o700)
                    info = os.fstat(stream.fileno())
            except BaseException:
                _remove_dirs(home, record)
                raise
        record["identity"] = [info.st_dev, info.st_ino]
        try:
            with create_exclusive(marker) as stream:
                stream.write(json.dumps(record).encode("utf-8"))
        except BaseException:
            _remove(home, record)
            raise
        print(f"已注册命令 {target}。输入 gip 即可打开菜单。")
        return
    raise SystemExit('当前 PATH 缺少命令目录。请执行 export PATH="$HOME/.local/bin:$PATH" 后重新运行安装命令。')


def _load(marker):
    if marker.is_symlink() or not marker.is_file():
        raise SystemExit("短命令记录异常，请检查 launcher.json。")
    try:
        record = json.loads(marker.read_text(encoding="utf-8"))
        if (isinstance(record, dict) and record.get("entry") in ("local", "bin", "system")
                and isinstance(record.get("created"), list)):
            return record
    except (ValueError, OSError):
        pass
    raise SystemExit("短命令记录损坏，请检查 launcher.json。")


def _remove_dirs(home, record):
    target = choices(home)[record["entry"]]
    if target == SYSTEM or (record["entry"] == "local" and (home / ".local").is_symlink()):
        return
    for path in (target.parent, home / ".local") if record["entry"] == "local" else (target.parent,):
        if path.name not in record["created"]:
            continue
        try:
            info = path.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                continue
            # Older installations recorded only the names of created directories.
            if "directories" in record:
                ids = record["directories"]
                if not isinstance(ids, dict) or ids.get(path.name) != [info.st_dev, info.st_ino]:
                    continue
            path.rmdir()  # Never remove a nonempty command directory.
        except OSError:
            pass


def _remove(home, record):
    target = choices(home)[record["entry"]]
    if target != SYSTEM and (target.parent.is_symlink() or
                             (record["entry"] == "local" and (home / ".local").is_symlink())):
        raise SystemExit("命令目录已替换，请检查 gip 所在目录。")
    if os.path.lexists(target):
        if not _same(target, record):
            print("检测到 gip 已被替换或修改，已保留该文件。")
            return
        if target == SYSTEM:
            system_command("remove", *record["identity"])
        else:
            target.unlink()
        if os.path.lexists(target):
            raise SystemExit("无法删除短命令 gip，请检查权限。")
    _remove_dirs(home, record)
    print("短命令已清除。")


def prepare_uninstall(runtime):
    """Read our record before teardown, then recheck the command itself at the very end."""
    marker = runtime / RECORD
    record = _load(marker) if os.path.lexists(marker) else None
    home = Path.home()

    def finish():
        if record is not None:
            _remove(home, record)

    return finish


def uninstall(runtime):
    prepare_uninstall(runtime)()
