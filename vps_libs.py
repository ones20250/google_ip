"""Resolve missing Playwright ELF libraries inside the Linux runtime, without installing system packages."""

import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile


# Candidate names on both sides of Debian's time64 transition. Never derive an
# apt argument from a library name or from the executable's diagnostic text.
_PACKAGES = {
    "libatomic.so.1": ("libatomic1",),
    "libasound.so.2": ("libasound2t64", "libasound2"),
    "libatk-1.0.so.0": ("libatk1.0-0t64", "libatk1.0-0"),
    "libatk-bridge-2.0.so.0": ("libatk-bridge2.0-0t64", "libatk-bridge2.0-0"),
    "libatspi.so.0": ("libatspi2.0-0t64", "libatspi2.0-0"),
    "libcups.so.2": ("libcups2t64", "libcups2"),
    "libdbus-1.so.3": ("libdbus-1-3",),
    "libdrm.so.2": ("libdrm2",),
    "libgbm.so.1": ("libgbm1",),
    "libxkbcommon.so.0": ("libxkbcommon0",),
    "libcairo.so.2": ("libcairo2",),
    "libpango-1.0.so.0": ("libpango-1.0-0",),
    "libpangocairo-1.0.so.0": ("libpangocairo-1.0-0",),
    "libpangoft2-1.0.so.0": ("libpangoft2-1.0-0",),
    "libfontconfig.so.1": ("libfontconfig1",),
    "libfreetype.so.6": ("libfreetype6",),
    "libharfbuzz.so.0": ("libharfbuzz0b",),
    "libgraphite2.so.3": ("libgraphite2-3",),
    "libfribidi.so.0": ("libfribidi0",),
    "libthai.so.0": ("libthai0",),
    "libdatrie.so.1": ("libdatrie1",),
    "libpixman-1.so.0": ("libpixman-1-0",),
    "libpng16.so.16": ("libpng16-16t64", "libpng16-16"),
    "libexpat.so.1": ("libexpat1",),
    "libbrotlidec.so.1": ("libbrotli1",),
    "libbrotlicommon.so.1": ("libbrotli1",),
    "libwayland-client.so.0": ("libwayland-client0",),
    "libwayland-server.so.0": ("libwayland-server0",),
    "libX11.so.6": ("libx11-6",),
    "libX11-xcb.so.1": ("libx11-xcb1",),
    "libXau.so.6": ("libxau6",),
    "libXcomposite.so.1": ("libxcomposite1",),
    "libXdamage.so.1": ("libxdamage1",),
    "libXdmcp.so.6": ("libxdmcp6",),
    "libXext.so.6": ("libxext6",),
    "libXfixes.so.3": ("libxfixes3",),
    "libXrandr.so.2": ("libxrandr2",),
    "libXrender.so.1": ("libxrender1",),
    "libXi.so.6": ("libxi6",),
    "libXtst.so.6": ("libxtst6",),
    "libxcb.so.1": ("libxcb1",),
    "libxcb-render.so.0": ("libxcb-render0",),
    "libxcb-shm.so.0": ("libxcb-shm0",),
    "libavahi-client.so.3": ("libavahi-client3",),
    "libavahi-common.so.3": ("libavahi-common3",),
    "libbsd.so.0": ("libbsd0",),
    "libmd.so.0": ("libmd0",),
    "libffi.so.8": ("libffi8",),
    "libstdc++.so.6": ("libstdc++6",),
    "libgssapi_krb5.so.2": ("libgssapi-krb5-2",),
    "libkrb5.so.3": ("libkrb5-3",),
    "libk5crypto.so.3": ("libk5crypto3",),
    "libkrb5support.so.0": ("libkrb5support0",),
    "libkeyutils.so.1": ("libkeyutils1",),
    "libcom_err.so.2": ("libcom-err2",),
}
for _soname in ("libgio-2.0.so.0", "libglib-2.0.so.0", "libgobject-2.0.so.0",
                "libgmodule-2.0.so.0", "libgthread-2.0.so.0"):
    _PACKAGES[_soname] = ("libglib2.0-0t64", "libglib2.0-0")
for _soname in ("libnspr4.so", "libplc4.so", "libplds4.so"):
    _PACKAGES[_soname] = ("libnspr4",)
for _soname in ("libnss3.so", "libnssutil3.so", "libsmime3.so", "libssl3.so",
                "libsoftokn3.so", "libfreebl3.so", "libfreeblpriv3.so", "libnssckbi.so"):
    _PACKAGES[_soname] = ("libnss3",)

_ARCHES = {"x86_64": ("amd64", "x86_64-linux-gnu", 62),
           "aarch64": ("arm64", "aarch64-linux-gnu", 183)}


def configure(home: Path):
    """Do not inherit arbitrary library directories from the invoking shell."""
    os.environ.pop("LD_LIBRARY_PATH", None)
    lib = home / "native"
    if lib.is_symlink():
        raise SystemExit("拒绝使用链接作为浏览器动态库目录。")
    if not lib.exists():
        return
    info = lib.stat()
    if (not lib.is_dir() or not lib.is_absolute() or lib.resolve() != lib
            or any(ch in str(lib) for ch in ":;$")
            or info.st_uid != os.getuid() or info.st_mode & 0o022
            or any(p.name not in _PACKAGES or p.is_symlink() or not p.is_file() for p in lib.iterdir())):
        raise SystemExit("浏览器动态库目录路径、权限或内容异常。")
    os.environ["LD_LIBRARY_PATH"] = str(lib)


def _run(argv, *, cwd=None, loader=False):
    env = {**os.environ, "LC_ALL": "C", "PATH": "/usr/bin:/bin"}
    for name in ("LD_PRELOAD", "LD_AUDIT", "APT_CONFIG"):
        env.pop(name, None)
    if not loader:
        env.pop("LD_LIBRARY_PATH", None)
    try:
        result = subprocess.run(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, errors="replace", timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        raise SystemExit(f"无法运行 {argv[0]}，请检查系统组件及网络。") from None
    if result.returncode:
        raise SystemExit(f"{argv[0]} 执行失败。请检查发行版、网络及 APT 软件源索引，更新索引后重试。")
    return result.stdout


def _check_elf(path, machine):
    with path.open("rb") as stream:
        header = stream.read(20)
    if (header[:6] != b"\x7fELF\x02\x01" or int.from_bytes(header[18:20], "little") != machine):
        raise SystemExit(f"{path.name} 与当前 Linux 架构不符。")


def _candidate(soname, arch):
    for package in _PACKAGES[soname]:
        policy = _run(["/usr/bin/apt-cache", "policy", f"{package}:{arch}"])
        if re.search(r"^\s*Candidate:\s+[0-9]", policy, re.M):
            return package
    raise SystemExit(f"APT 未找到 {soname} 对应的 {arch} 包。请管理员更新系统软件源索引后重试。")


def _extract(home, package, architecture):
    arch, triplet, machine = architecture
    lib = home / "native"
    lib.mkdir(mode=0o700, exist_ok=True)
    configure(home)
    # An interrupted download must stay inside a managed, removable directory.
    with tempfile.TemporaryDirectory(dir=home / "tmp", prefix=".apt-") as scratch:
        work = Path(scratch)
        _run(["/usr/bin/apt-get", "-o", "APT::Get::AllowUnauthenticated=false", "download",
              f"{package}:{arch}"], cwd=work)
        archives = list(work.glob("*.deb"))
        if len(archives) != 1 or archives[0].is_symlink():
            raise SystemExit(f"{package} 下载结果异常。")
        deb = archives[0]
        for key, expected in (("Package", package), ("Architecture", arch)):
            if _run(["/usr/bin/dpkg-deb", "-f", deb, key]).strip() != expected:
                raise SystemExit(f"{package} 的包名或架构不匹配。")
        root = work / "files"
        _run(["/usr/bin/dpkg-deb", "-x", deb, root])
        # Import only explicitly mapped SONAMEs and their known companions.
        # Resolve Debian's relative version links before deleting the scratch tree.
        for name, candidates in _PACKAGES.items():
            if package not in candidates:
                continue
            for subdir in ("usr/lib", "lib"):
                source = root / subdir / triplet / name
                if not source.is_file():
                    continue
                source = source.resolve()
                if not source.is_relative_to(root):
                    raise SystemExit(f"{package} 中的动态库链接越界。")
                _check_elf(source, machine)
                staged = work / name
                shutil.copyfile(source, staged)
                staged.chmod(0o600)
                staged.replace(lib / name)
                break


def _ensure(home, executables, label):
    configure(home)
    architecture = _ARCHES.get(platform.machine())
    if not architecture or not executables:
        raise SystemExit(f"找不到支持当前架构的 {label}，请检查安装结果。")
    for path in executables:
        if not path.is_file() or path.resolve() != path or not path.is_relative_to(home):
            raise SystemExit(f"{label} 可执行文件路径异常。")
        _check_elf(path, architecture[2])
    attempted = set()
    while True:
        missing = set()
        for path in executables:
            report = _run(["/usr/bin/ldd", path], loader=True)
            missing.update(re.findall(r"^\s*(\S+)\s+=>\s+not found\s*$", report, re.M))
        if not missing:
            return
        if missing.difference(_PACKAGES):
            raise SystemExit(f"{label} 缺少无法自动补齐的动态库，请管理员检查 ldd 输出。")
        packages = {_candidate(name, architecture[0]) for name in missing}
        if packages & attempted:
            raise SystemExit(f"{label} 下载依赖后仍缺少 {', '.join(sorted(missing))}。")
        print(f"正在为 {label} 补齐本地动态库：{', '.join(sorted(packages))}", flush=True)
        for package in sorted(packages):
            _extract(home, package, architecture)
        attempted.update(packages)


def ensure_node(home: Path):
    paths = list(home.glob("venv/lib/python*/site-packages/playwright/driver/node"))
    _ensure(home, paths, "Playwright Node")


def ensure_chromium(home: Path):
    root = home / "browsers"
    paths = [path for name in ("chrome-headless-shell", "headless_shell") for path in root.rglob(name)]
    _ensure(home, paths, "Chromium")
