"""Linux one-command updates. Git and candidate code always run as the application owner."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile

REPO = "https://github.com/ones20250/google_ip.git"
RUNTIME = ".google-ip-vps"
STAMP = b"gip-update-v1\n"
SHA = re.compile("[a-f0-9]{40}")


def require(ok, reason):
    if not ok:
        raise SystemExit(reason)


def layout(base, control):
    import pwd
    uid = os.getuid()
    require(uid != 0 and uid == os.geteuid()
            and base == Path(pwd.getpwuid(uid).pw_dir) / "google-ip"
            and base == Path.home().resolve() / "google-ip"
            and os.path.samestat(os.fstat(control), base.lstat()),
            "仅支持用原安装账号更新一键安装版。手动源码请自行管理。")
    home = base / RUNTIME
    for directory in (base, home, home / "tmp"):
        if directory == home / "tmp" and not os.path.lexists(directory):
            continue  # browser-uninstall also drops its disposable scratch directory
        info = directory.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == uid and not info.st_mode & 0o077,
                "安装目录不属于当前用户或权限异常，未更新。")
    for name in (".owner", "checkout.json", ".ready"):
        info = (home / name).lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1,
                "一键安装记录异常，未更新。")
    require((home / ".owner").read_bytes() == b"google-ip-vps-v1\n"
            and not os.path.lexists(home / ".uninstalling"), "安装未完成或正在卸载，未更新。")
    return home


def git(base, *args):
    # Never inherit a worktree, aliases, hooks, credentials or a URL rewrite.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    return subprocess.check_output(
        ["git", "-C", base, "-c", "credential.helper=", "-c", "core.hooksPath=/dev/null",
         "-c", "http.followRedirects=false", *args], env=env, stdin=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, timeout=90, text=True).strip()


def head(base):
    revision = git(base, "rev-parse", "--verify", "HEAD")
    require(SHA.fullmatch(revision) and git(base, "config", "--get", "remote.origin.url") == REPO,
            "当前副本来源或提交异常，未更新。")
    return revision


def remote(base):
    parts = git(base, "ls-remote", "--exit-code", REPO, "refs/heads/main").split()
    require(len(parts) == 2 and SHA.fullmatch(parts[0]) and parts[1] == "refs/heads/main",
            "未能核实 main 版本。")
    return parts[0]


def fetch(path, current, target):
    path.mkdir(mode=0o700)
    git(path, "init", "--quiet", "--template=", "-b", "main")
    git(path, "remote", "add", "origin", REPO)
    git(path, "fetch", "--quiet", "--no-tags", "--depth=64", "origin", target + ":refs/remotes/origin/main")
    if git(path, "rev-parse", "--is-shallow-repository") == "true":
        try:
            git(path, "merge-base", "--is-ancestor", current, target)
        except subprocess.CalledProcessError:
            git(path, "fetch", "--quiet", "--no-tags", "--unshallow", "origin", target)
    try:
        git(path, "merge-base", "--is-ancestor", current, target)
    except subprocess.CalledProcessError:
        raise SystemExit("目标不是当前版本的后续提交，拒绝自动回退或切换分支。") from None
    git(path, "checkout", "--quiet", "--track", "-b", "main", "origin/main")
    require(head(path) == target and (path / "vps_update.py").is_file(),
            "更新包校验失败，保留原任务。")


def _workdir(home):
    # Keep downloads and rollback data *inside* the existing uninstaller's boundary.
    work = home / "tmp" / "gip-update"
    if os.path.lexists(work):
        info = work.lstat()
        tag = work / ".managed"
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077
                and not tag.is_symlink() and tag.is_file() and tag.read_bytes() == STAMP,
                "更新临时目录异常，已保留，请检查。")
    return work


def _reject_mounts(base):
    # The older install may not yet have a usable Python module after a power cut.
    prefix = os.fsencode(base)
    with open("/proc/self/mountinfo", "rb") as mounts:
        for row in mounts:
            point = re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), row.split()[4])
            require(point != prefix and not point.startswith(prefix + b"/"), "安装目录存在挂载点，拒绝更新。")


def command(base, control, *, check_only=False, revision=""):
    try:
        home = layout(base, control)
        _reject_mounts(base)
        work = _workdir(home)
        journal = work / "transaction.json"
        recovering = os.path.lexists(journal)
        if recovering:
            require(not check_only, "上次更新中断，请先使用一键更新命令核对恢复。")
        else:
            current = head(base)
            print(f"当前版本 {current}", flush=True)
            target = revision or remote(base)
            require(SHA.fullmatch(target), "提交编号无效。")
            print("指定版本" if revision else "最新版本", target, flush=True)
            if not check_only and work.exists():
                shutil.rmtree(work)
            if target == current:
                print("已是指定版本，未中断任务。" if revision else "已是最新版本，未中断任务。")
                return
            if check_only:
                print("版本不同。可执行 gip update 更新，更新器会先核对提交历史。")
                return
            print("正在下载并核对新版，原任务继续运行。", flush=True)
            work.parent.mkdir(mode=0o700, exist_ok=True)
            work.mkdir(mode=0o700)
            (work / ".managed").write_bytes(STAMP)
        try:
            stage = work / "release"
            if not recovering:
                fetch(stage, current, target)
            # Keep the stable directory lock across exec. No parent wait() can
            # kill us mid-commit when the interactive terminal receives Ctrl+C.
            require(not stage.is_symlink() and not (stage / "vps_update.py").is_symlink(),
                    "更新副本路径异常，请核对。")
            os.set_inheritable(control, True)
            os.execv(sys.executable, [sys.executable, "-I", "-B", str(stage / "vps_update.py"),
                                      "--apply", str(control)])
        finally:
            if not os.path.lexists(journal):
                _reject_mounts(base)
                shutil.rmtree(work)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"更新未完成（{type(exc).__name__}）。请检查网络、磁盘、权限和 gip status。") from None


def bootstrap(revision):
    import fcntl
    os.umask(0o077)
    base = Path.home() / "google-ip"
    try:
        control = os.open(base, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        try:
            fcntl.flock(control, fcntl.LOCK_EX | fcntl.LOCK_NB)
            command(base, control, revision=revision)
        finally:
            os.close(control)
    except BlockingIOError:
        raise SystemExit("已有管理操作，请稍后重新更新。") from None
    except OSError:
        raise SystemExit("未找到可更新的一键安装，请用原安装账号执行。") from None


def _sync(directory):
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _save(work, path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=work, delete=False) as out:
        json.dump(data, out, ensure_ascii=True)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)
    _sync(path.parent)


def _roots(entries):
    return {key for key in entries if key != "." and "/" not in key}


def _move(source, dest):
    require(not os.path.lexists(dest), "目标位置出现其他文件，已保留。")
    source.rename(dest)


def _manifest(base):
    import vps_source
    home = base / RUNTIME
    vps_source.runtime_entries(home)
    plan = vps_source.cleanup_plan(base, home)
    require(plan, "源码或 Git 信息已改动，未覆盖。请先移出额外文件或恢复原文件。")
    return plan


def _restore(base, work, old, new):
    """Undo a prefix of the swap, including a power cut between the two renames."""
    import vps_source
    home, before, after = base / RUNTIME, work / "previous", work / "next"
    require(not before.is_symlink() and not after.is_symlink() and before.is_dir() and after.is_dir(),
            "回退目录异常，已保留。")
    for key in _roots(old) | _roots(new):
        require(key not in ("", "..", RUNTIME), "恢复清单异常。")
        if key in new and not os.path.lexists(after / key) and os.path.lexists(base / key):
            if key not in old or os.path.lexists(before / key):
                _move(base / key, after / key)
        if key in old and os.path.lexists(before / key):
            _move(before / key, base / key)
    require(vps_source._inventory(base, home) == old and vps_source._inventory(after, home) == new,
            "回退校验不一致。为保护文件，保留暂存目录，请核对。")
    _sync(base)
    _save(work, home / "checkout.json", old)


def _preflight(base, stage):
    home = base / RUNTIME
    for name in ("requirements-vps.txt", "requirements-browser.txt"):
        require((stage / name).read_bytes() == (base / name).read_bytes(),
                "此版本需要更换依赖。本次未切换，请按发布说明迁移。")
    # Check both interpreters. Never start the browser or contact a probe endpoint.
    subprocess.run([sys.executable, "-I", "-B", stage / "vps.py", "help"],
                   check=True, stdout=subprocess.DEVNULL, timeout=25)
    test = ("import sys; sys.path.insert(0, sys.argv[1]); import reanchor; "
            "assert reanchor.HAVE_CFFI; reanchor.load_regions()")
    if (home / ".browser-ready").exists():
        test += "; import playwright.sync_api, greenlet"
    subprocess.run([home / "venv/bin/python", "-I", "-B", "-c", test, stage], check=True,
                   stdout=subprocess.DEVNULL, timeout=30)


@contextmanager
def _critical():
    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    saved = {sig: signal.getsignal(sig) for sig in signals}
    try:
        def protect(_):
            # Only defer termination for the short commit/rollback window.
            for sig in signals:
                signal.signal(sig, signal.SIG_IGN)
        yield protect
    finally:
        for sig, handler in saved.items():
            signal.signal(sig, handler)


def apply(base, control, work):
    import vps
    import vps_source
    home, stage = base / RUNTIME, work / "release"
    before, after = work / "previous", work / "next"
    journal = work / "transaction.json"
    if os.path.lexists(journal):
        require(journal.is_file() and not journal.is_symlink(), "恢复记录异常。")
        data = json.loads(journal.read_bytes())
        if data["phase"] == "swap":
            _restore(base, work, data["old"], data["new"])
        else:
            require(data["phase"] == "installed" and _manifest(base) == data["new"], "更新记录不一致。")
        # No stale launch authorization is replayed after a crash or a manual stop.
        journal.unlink()
        print("已核对上次中断的更新。请用 gip status 检查任务，必要时手动启动并重新检查版本。")
        return
    old = _manifest(base)
    new = vps_source._inventory(stage, home)
    require(RUNTIME not in new and old["."] == new["."], "新版目录布局不兼容。")
    target = head(stage)
    _preflight(base, stage)
    before.mkdir(mode=0o700)
    shutil.copytree(stage, after)
    require(vps_source._inventory(after, home) == new, "新版文件校验失败，保留原任务。")
    # Keep only the previous and candidate inventories on disk. Runtime data,
    # including private coordinates, is never copied into a backup or a log.
    data = {"phase": "swap", "old": old, "new": new}
    with _critical() as protect:
        plan = vps.update_pause(base, save=protect)
        try:
            require(_manifest(base) == old, "准备更新时文件已变化。")
            _save(work, journal, data)
            for key in sorted(_roots(old) | _roots(new)):
                if key in old:
                    _move(base / key, before / key)
                if key in new:
                    _move(after / key, base / key)
            for folder in (before, after, base):
                _sync(folder)
            require(vps_source._inventory(base, home) == new and head(base) == target,
                    "新版清单核对失败。")
            _save(work, home / "checkout.json", new)
            require(_manifest(base) == new, "新版本卸载清单不一致。")
            _preflight(base, base)
            data["phase"] = "installed"
            _save(work, journal, data)
            resumed = vps.update_resume(base, control, plan)
        except BaseException:
            if journal.exists():
                data["phase"] = "swap"
                _save(work, journal, data)
                _restore(base, work, old, new)
                journal.unlink()
            print("更新未完成，已保留原版本。", flush=True)
            if plan:
                vps.update_resume(base, control, plan)
            raise
        journal.unlink()
        print(f"更新完成 {target[:12]}。已保留配置、历史和自启设置。")
        print("后台已按原计划继续运行。" if resumed else "未启动额外任务。")


def _main(args):
    import fcntl
    os.umask(0o077)
    base = Path.home() / "google-ip"
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    if len(args) == 2 and args[0] == "--verify-installed":
        fd = os.open(base, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        layout(base, fd)
        require(head(base) == args[1], "安装版本不一致。")
        _manifest(base)
        return
    require(len(args) == 2 and args[0] == "--apply", "请运行 gip update。")
    control = int(args[1])
    os.set_inheritable(control, False)
    fcntl.flock(control, fcntl.LOCK_EX | fcntl.LOCK_NB)
    work = _workdir(layout(base, control))
    require(Path(__file__).resolve() == work / "release/vps_update.py", "更新位置不符。")
    try:
        apply(base, control, work)
    finally:
        if not os.path.lexists(work / "transaction.json"):
            _reject_mounts(base)
            shutil.rmtree(work)


if __name__ == "__main__":
    try:
        _main(sys.argv[1:])
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        sys.exit(f"更新校验或切换失败（{type(exc).__name__}），请检查 gip status 并重试一键更新。")
    except KeyboardInterrupt:
        sys.exit(130)
