#!/usr/bin/env bash
# The call is last so a truncated pipeline cannot start the update.
update_google_ip() (
    set -euo pipefail
    umask 077
    if (( EUID == 0 )); then export PATH=/usr/sbin:/usr/bin:/sbin:/bin; fi
    cd /
    python3 -I -B - "$@" <<'PY'
import fcntl
import hashlib
import os
from pathlib import Path
import re
import sys

# Only the installer-owned, pinned root manager may validate the existing
# service account and drop privileges. No downloaded Python runs as root.
worker = r'''
import hashlib, subprocess, sys
revision = sys.argv[1]
url = "https://raw.githubusercontent.com/ones20250/google_ip/" + (revision or "main") + "/vps_update.py"
data = subprocess.check_output(["curl", "-q", "-fsS", "--proto", "=https", "--retry", "2",
                                "--max-time", "60", "--max-filesize", "131072", url])
if hashlib.sha256(data).hexdigest() != "0b8472e22685c8e4c832673617e957a52c689e8dbdc00e796b0f7f5944beb75d":
    sys.exit("更新器版本校验不一致，未修改。请稍后重新运行一键更新。")
namespace = {"__name__": "bootstrap"}
exec(compile(data, "vps_update.py", "exec"), namespace)
namespace["bootstrap"](revision)
'''
args = sys.argv[1:]
if args and not (len(args) == 2 and args[0] == "--revision" and re.fullmatch("[a-f0-9]{40}", args[1])):
    sys.exit("一键更新仅支持可选的 --revision 完整提交编号。")
revision = args[1] if args else ""
command = [sys.executable, "-I", "-B", "-c", worker, revision]
if os.geteuid() != 0:
    os.execv(command[0], command)

try:
    with open("/var/lib/google-ip/owner.json", "rb") as f:
        import json
        launcher = json.load(f)["command"]
    if launcher not in ("/usr/local/bin/gip", "/usr/local/sbin/gip"):
        sys.exit("无法核实 root 管理入口。")
    code = Path(launcher).read_bytes()
    if hashlib.sha256(code).hexdigest() not in (
            "70d38a0ea28b5d6aaef6568cd051e02e5a5f012d2f824c43359e59eff4fb9525",
            "b46b28dbbdeae9482a6f415c822a055957ea414d35f16e609480159cc000c3c8",
            "69a52c3a2a404a706ebe034f47dedd6f50f2d9f030fbcbf9a327567bf27b092b"):
        sys.exit("不支持此管理入口。请核对安装版本。")
    manager = {"__name__": "installed", "__file__": launcher}
    exec(compile(code, launcher, "exec"), manager)
    lock = os.open("/var/lib", os.O_RDONLY | os.O_DIRECTORY)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    manager["COMMAND"] = manager["select_command"]()
    record = manager["verify"]()
    if record["phase"] != "installed" or record["command"] != launcher:
        sys.exit("请先完成已有安装或卸载。")
    manager["checked_source"](record)
    sys.exit(manager["run_as_worker"](record, command))
except BlockingIOError:
    sys.exit("请先退出其他 gip 菜单，再运行更新。无需停止后台任务。")
except (OSError, ValueError, KeyError, TypeError):
    sys.exit("无法核实 root 一键版，请用原安装账号运行。")
except KeyboardInterrupt:
    sys.exit(130)
PY
)
update_google_ip "$@"
