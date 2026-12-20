"""Only a fresh one-command checkout may opt into removal of its source files."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess


ORIGINS = {
    "https://github.com/ones20250/google_ip.git",
    "https://ones20250@github.com/ones20250/google_ip.git",
    "git@github.com:ones20250/google_ip.git",
}


def reject_mounts(root):
    # Bind mounts on the same filesystem cannot be identified by st_dev.
    prefix = os.fsencode(root)
    with open("/proc/self/mountinfo", "rb") as mounts:
        for line in mounts:
            target = re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), line.split()[4])
            if target == prefix or target.startswith(prefix + b"/"):
                raise SystemExit("目录内发现挂载点，拒绝清理或接管。请先核对挂载。")


def _owned(base):
    return (base == Path.home().resolve() / "google-ip"
            and not base.is_symlink() and base.is_dir() and not base.is_mount()
            and base.stat().st_uid == os.getuid())


def _inventory(base, runtime):
    """Hash the checkout including Git metadata. Never follow links or trust path lists on disk."""
    reject_mounts(base)
    entries = {".": f"directory:{stat.S_IMODE(base.stat().st_mode)}"}
    def visit(directory):
        for path in directory.iterdir():
            if path == runtime:
                continue
            info = path.lstat()
            if info.st_uid != os.getuid() or info.st_dev != base.stat().st_dev:
                raise ValueError("foreign file")
            key = path.relative_to(base).as_posix()
            if stat.S_ISDIR(info.st_mode) and not path.is_mount():
                entries[key] = f"directory:{stat.S_IMODE(info.st_mode)}"
                visit(path)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                digest = hashlib.sha256()
                with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
                    for block in iter(lambda: stream.read(65536), b""):
                        digest.update(block)
                entries[key] = f"{digest.hexdigest()}:{stat.S_IMODE(info.st_mode)}"
            else:
                raise ValueError("not an ordinary checkout")
    visit(base)
    return entries


def record_install(base, runtime):
    """Called once before installing anything, only for the explicit setup command."""
    def git(*args):
        return subprocess.check_output(
            ["git", "--no-optional-locks", "-C", base, *args], text=True,
            stderr=subprocess.DEVNULL, timeout=15).strip()

    if runtime.exists() or runtime.is_symlink() or not _owned(base):
        raise SystemExit("setup 仅用于首次安装到 ~/google-ip。已有副本请用 vps.sh install 或打开菜单。")
    if (not (base / ".git").is_dir()
            or (base / ".git/worktrees").exists()
            or git("config", "--get", "remote.origin.url") not in ORIGINS
            or git("rev-parse", "--is-shallow-repository") != "true"
            or git("rev-parse", "--abbrev-ref", "HEAD") != "main"
            or git("rev-parse", "HEAD") != git("rev-parse", "refs/remotes/origin/main")
            or set(git("for-each-ref", "--format=%(refname)").splitlines()) - {
                "refs/heads/main", "refs/remotes/origin/main", "refs/remotes/origin/HEAD"}
            or len(git("reflog", "show", "--format=%H", "HEAD").splitlines()) != 1
            or git("status", "--porcelain", "--ignored", "--untracked-files=all")):
        raise SystemExit("请用说明中的浅克隆命令全新安装，已有仓库请使用 vps.sh install。")
    return _inventory(base, runtime)


def cleanup_plan(base, runtime):
    marker = runtime / "checkout.json"
    if not marker.exists():
        return None
    try:
        if _owned(base) and not marker.is_symlink() and marker.is_file():
            current = _inventory(base, runtime)
            if current == json.loads(marker.read_text(encoding="utf-8")):
                check_writable(base, current)
                return current
    except (ValueError, OSError, RecursionError):
        pass
    print("检测到源码、Git 元数据或目录内容有变化。为保护用户文件，保留整个源码目录。")
    return None


def check_writable(base, plan):
    folders = [base.parent, *(base / k for k, v in plan.items() if v.startswith("directory:"))]
    if not all(os.access(path, os.W_OK | os.X_OK) for path in folders):
        raise SystemExit("无法写入安装目录或其父目录。未删除源码，请检查权限后重试。")


def remove_checkout(base, runtime, plan):
    if not _owned(base) or _inventory(base, runtime) != plan:
        raise SystemExit("目录发生变化，已保留源码。")
    check_writable(base, plan)
    # Only unlink files observed on disk twice. A new user file keeps its directory alive.
    for key in sorted(plan.keys() - {"."}, key=lambda k: k.count("/"), reverse=True):
        path = base / key
        if plan[key].startswith("directory:"):
            path.rmdir()
        else:
            path.unlink()
    base.rmdir()
    if os.path.lexists(base):
        raise SystemExit("卸载检查失败，目录仍存在。")
    print("卸载检查通过。后台已停止，运行数据、浏览器和一键安装的源码均已清理。")
