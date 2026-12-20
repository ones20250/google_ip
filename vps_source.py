"""Only a fresh one-command checkout may opt into removal of its source files."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess

import vps_launcher


ORIGINS = {
    "https://github.com/ones20250/google_ip.git",
    "https://ones20250@github.com/ones20250/google_ip.git",
    "git@github.com:ones20250/google_ip.git",
}

_RUNTIME_DIRS = {"state", "upstream", "venv", "tmp", "profile", "native", "browsers"}
_RECORDS = {".owner", "checkout.json", "launcher.json", ".uninstalling"}
_RUNTIME_FILES = _RECORDS | {"active.lock", ".browser-ready", ".ready", "stop", "until",
                             "resume.json", "last-plan.json", "autostart.off",
                             "halted", "schedule.txt", "worker.log", "worker.log.1"}
_UNINSTALLING = b"google-ip-removal-v1\n"


def runtime_entries(runtime):
    """Only managed top-level names and types may be removed. Check before any deletion."""
    items = list(runtime.iterdir())
    for item in items:
        info = item.lstat()
        if info.st_uid == os.getuid():
            if item.name in _RUNTIME_DIRS and stat.S_ISDIR(info.st_mode):
                continue
            if item.name in _RUNTIME_FILES and stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                continue
        raise SystemExit(f"运行目录内有未登记或类型异常的内容，已保留。请核对并移出安装目录后重试 {item!s}")
    return items


def _resuming(runtime):
    journal = runtime / ".uninstalling"
    if not os.path.lexists(journal):
        return False
    if journal.is_symlink() or not journal.is_file() or journal.read_bytes() != _UNINSTALLING:
        raise SystemExit("清理记录不匹配，已保留目录。")
    return True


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


def _initial_history(head, entries):
    # "checkout --track -b main" on an unborn branch can record both creating
    # the branch and switching to it. Both entries must be the same pinned SHA.
    return entries == [head] or entries == [head, head]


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
            or not _initial_history(git("rev-parse", "HEAD"),
                                    git("reflog", "show", "--format=%H", "HEAD").splitlines())
            or git("status", "--porcelain", "--ignored", "--untracked-files=all")):
        raise SystemExit("请用说明中的浅克隆命令全新安装，已有仓库请使用 vps.sh install。")
    return _inventory(base, runtime)


def cleanup_plan(base, runtime):
    marker = runtime / "checkout.json"
    resuming = _resuming(runtime)
    if not marker.exists():
        if resuming:
            raise SystemExit("上次清理的源码清单缺失，已保留目录。")
        return None
    try:
        if _owned(base) and not marker.is_symlink() and marker.is_file():
            current = _inventory(base, runtime)
            saved = json.loads(marker.read_text(encoding="utf-8"))
            # Only existing, freshly scanned paths are ever passed to the deletion loop.
            if current == saved or (resuming and isinstance(saved, dict) and all(
                    saved.get(key) == value for key, value in current.items())):
                check_writable(base, current)
                return current
    except (ValueError, OSError, RecursionError):
        pass
    if resuming:
        raise SystemExit("上次卸载中断后，目录内容发生变化。请移走新增文件或恢复改动后重新卸载。")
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
    # Keep the control program itself and its imports available for a retry.
    manager = {name for name in plan if "/" not in name and name.endswith((".py", ".sh"))}
    for key in sorted(plan.keys() - {"."} - manager, key=lambda k: k.count("/"), reverse=True):
        path = base / key
        if plan[key].startswith("directory:"):
            path.rmdir()
        else:
            path.unlink()
    return [base / name for name in sorted(manager)]


def uninstall(base, runtime, clear_runtime):
    """Clear bulky resources first, keeping a retryable command until the final commit."""
    reject_mounts(runtime)
    runtime_entries(runtime)
    plan = cleanup_plan(base, runtime)
    finish = vps_launcher.prepare_uninstall(runtime)
    clear_runtime(keep_metadata=True)
    manager = []
    if plan is not None:
        if not _resuming(runtime):
            with vps_launcher.create_exclusive(runtime / ".uninstalling") as handle:
                handle.write(_UNINSTALLING)
        manager = remove_checkout(base, runtime, plan)

    # Save only small, already validated manager files and ownership records. If e.g.
    # sudo is refused or the last rmdir fails, a second uninstall can resume.
    records = [item for item in runtime_entries(runtime) if item.name in _RECORDS]
    saved = {path: (path.read_bytes(), stat.S_IMODE(path.stat().st_mode)) for path in manager + records}
    identity, home = base.stat(), runtime.stat()
    removed_base = removed_runtime = False
    try:
        for path in manager:
            path.unlink()
        clear_runtime()
        removed_runtime = True
        if plan is not None:
            base.rmdir()
            removed_base = True
            if os.path.lexists(base):
                raise SystemExit("安装目录已重新出现，未删除新目录。")
        finish()
    except (OSError, SystemExit, KeyboardInterrupt):
        # Never overwrite a replacement directory or an incoming user file.
        for path, previous, removed in ((base, identity, removed_base), (runtime, home, removed_runtime)):
            if removed:
                path.mkdir(mode=stat.S_IMODE(previous.st_mode))
            elif not os.path.samestat(previous, path.lstat()):
                raise SystemExit(f"目录已替换，未写入恢复记录 {path}") from None
        for path, (data, mode) in saved.items():
            if not os.path.lexists(path):
                with path.open("xb") as stream:
                    stream.write(data)
                    os.fchmod(stream.fileno(), mode)
        raise
    if plan is not None:
        print("卸载检查通过。后台已停止，运行数据、浏览器和一键安装的源码均已清理。")
    else:
        print("卸载检查通过。后台已停止，运行目录已清除，源码保留。")
