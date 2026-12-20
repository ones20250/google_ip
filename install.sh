#!/usr/bin/env bash
# Only call the entry point after the full function has arrived through the pipe.
install_google_ip() (
    set -euo pipefail
    umask 077
    local repo=https://github.com/ones20250/google_ip.git dest="${HOME:-}/google-ip"
    local mode=--light selected= menu=yes action=setup revision= explicit=no
    local -a missing=() elevate=(/usr/bin/sudo)
    while (( $# )); do
        case "$1" in
            --light|--browser)
                [[ -z "$selected" || "$selected" == "$1" ]] || { echo '请只选 --light 或 --browser。' >&2; exit 2; }
                selected=$1
                mode=$1 ;;
            --no-menu) menu=no ;;
            --revision)
                [[ ${2:-} =~ ^[0-9a-f]{40}$ ]] || { echo '请指定完整的 40 位小写提交编号。' >&2; exit 2; }
                revision=$2
                explicit=yes
                shift ;;
            *) echo '可选参数为 --light（默认）或 --browser、--no-menu 和 --revision 提交编号。' >&2; exit 2 ;;
        esac
        shift
    done
    if [[ "$OSTYPE" != linux* || ! -d /proc/self ]]; then
        echo '请在 Linux VPS 终端执行安装。' >&2
        exit 1
    fi
    if (( EUID == 0 )); then
        local existing original_path="$PATH"
        existing=$(type -P gip || true)
        if [[ -n "$existing" && "$existing" != /usr/local/bin/gip && "$existing" != /usr/local/sbin/gip ]]; then
            echo '已存在其他 gip 命令，请先核对 command -v gip。' >&2
            exit 1
        fi
        export PATH=/usr/sbin:/usr/bin:/sbin:/bin
        cd /
        elevate=()
        echo '检测到 root。将用专属无登录账号 gip-runner 运行程序。选装 Chromium 时保留沙箱。'
        [[ -x /usr/bin/setpriv ]] || missing+=(util-linux)
        [[ -x /usr/sbin/useradd && -x /usr/sbin/userdel && -x /usr/sbin/groupdel ]] || missing+=(passwd)
        [[ -x /usr/bin/curl ]] || missing+=(curl)
    elif [[ ! -d "$HOME" || "$HOME" != /* || -L "$dest" ]]; then
        echo '家目录或目标路径异常，未修改。' >&2
        exit 1
    elif [[ -e "$dest" && ( ! -f "$dest/vps_launcher.py" || -L "$dest/.google-ip-vps" ||
            ! -f "$dest/.google-ip-vps/checkout.json" || -L "$dest/.google-ip-vps/checkout.json" ) ]]; then
        echo '已有未登记的 ~/google-ip，已保留。手动副本请在该目录执行 bash vps.sh install，或先备份并移走目录。' >&2
        exit 1
    elif command -v gip >/dev/null && [[ ! -f "$dest/.google-ip-vps/launcher.json" ]]; then
        echo '已存在同名 gip，未覆盖。请先检查 command -v gip。' >&2
        exit 1
    fi
    echo '开机自启默认开启，仅恢复未停止的后台任务。登记 systemd 需要管理员权限，可在菜单 17 切换。'
    echo '1/3 检查 Git、Python、venv 和系统环境'
    if ! command -v git >/dev/null; then missing+=(git); fi
    if ! command -v python3 >/dev/null; then
        missing+=(python3 python3-venv)
    elif ! python3 -I -B -c 'import venv, ensurepip' 2>/dev/null; then
        missing+=(python3-venv)
    fi
    if command -v apt-get >/dev/null && [[ ! -s /etc/ssl/certs/ca-certificates.crt ]]; then
        missing+=(ca-certificates)
    fi
    if (( ${#missing[@]} )); then
        echo "缺少系统共用软件：${missing[*]}。安装后会保留这些系统包。"
        if [[ ! -x /usr/bin/apt-get || ( $EUID != 0 && ! -x /usr/bin/sudo ) ]]; then
            echo '请管理员补齐上面列出的软件，再执行安装命令。' >&2
            exit 1
        fi
        "${elevate[@]}" /usr/bin/apt-get update </dev/null
        "${elevate[@]}" /usr/bin/apt-get -y --no-remove --no-install-recommends install "${missing[@]}" </dev/null
    fi
    if ! python3 -I -B -c 'import sys, venv, ensurepip; sys.exit(sys.version_info < (3,10) or sys.implementation.name != "cpython")'; then
        echo '需要 CPython 3.10 或更新版本、venv 和 ensurepip。' >&2
        exit 1
    fi
    if [[ -z "$revision" && ( $EUID == 0 || ! -e "$dest" ) ]]; then
        local remote
        remote=$(GIT_TERMINAL_PROMPT=0 git -c credential.helper= ls-remote --exit-code "$repo" refs/heads/main </dev/null)
        revision=${remote%%[[:space:]]*}
        [[ "$revision" =~ ^[0-9a-f]{40}$ ]] || { echo '无法核实当前发布版本，已停止。' >&2; exit 1; }
    fi
    if (( EUID == 0 )); then
        echo '2/3 下载并校验 root 管理入口'
        local digest=b46b28dbbdeae9482a6f415c822a055957ea414d35f16e609480159cc000c3c8 work
        work=$(mktemp -d /tmp/gip-install.XXXXXXXX)
        trap 'rm -f -- "$work/gip_root.py"; rmdir -- "$work"' EXIT
        /usr/bin/curl -q -fsSL --proto '=https' --proto-redir '=https' --max-time 60 \
            "https://raw.githubusercontent.com/ones20250/google_ip/$revision/gip_root.py" \
            -o "$work/gip_root.py"
        if ! printf '%s  %s\n' "$digest" "$work/gip_root.py" | sha256sum --check --status; then
            echo '管理入口校验失败，未执行。请稍后再运行安装命令。' >&2
            exit 1
        fi
        echo '3/3 准备专用账号、运行环境与 gip'
        /usr/bin/python3 -I -B "$work/gip_root.py" --provision "$mode" "$revision" "$explicit" </dev/null
        echo '安装完成。用 root 输入 gip 管理，输入 gip uninstall 卸载。'
        if ! (PATH="$original_path"; hash -r; type -P gip >/dev/null); then
            echo '当前 PATH 缺少命令目录。请直接输入上面显示的管理命令完整路径。'
        fi
        if [[ "$menu" == yes ]] && ( : < /dev/tty ) 2>/dev/null; then
            /usr/bin/python3 -I -B "$work/gip_root.py" menu </dev/tty
        fi
        exit 0
    fi
    echo '2/3 准备公开仓库副本'
    if [[ ! -e "$dest" ]]; then
        # A failed fetch must not strand an unregistered ~/google-ip or claim an existing copy.
        GIT_TERMINAL_PROMPT=0 python3 -I -B - "$repo" "$revision" "$dest" <<'PY'
from pathlib import Path
import subprocess, sys, tempfile
repo, revision, dest = sys.argv[1:]
with tempfile.TemporaryDirectory(dir=Path(dest).parent, prefix=".gip-download-") as scratch:
    target = Path(scratch) / "checkout"
    target.mkdir(mode=0o700)
    def git(*args):
        subprocess.run(["git", "-C", target, "-c", "credential.helper=", *args],
                       stdin=subprocess.DEVNULL, check=True)
    git("init", "--quiet", "-b", "main")
    git("remote", "add", "origin", repo)
    git("fetch", "--quiet", "--depth", "1", "--no-tags", "origin", revision + ":refs/remotes/origin/main")
    git("checkout", "--quiet", "--track", "-b", "main", "origin/main")
    subprocess.run(["mv", "-Tn", "--", target, dest], check=True)
    if target.exists():
        sys.exit("已有安装目录，未覆盖。")
PY
    elif [[ ! -O "$dest" || ! -d "$dest/.git" || -L "$dest/.git" ]] ||
         [[ "$(git -C "$dest" config --get remote.origin.url)" != "$repo" ]]; then
        echo '目录不属于本安装器，已保留。' >&2
        exit 1
    else
        [[ -f "$dest/.google-ip-vps/checkout.json" ]] || { echo '未登记的副本，已保留。' >&2; exit 1; }
        action=install
    fi
    local actual
    actual=$(git --no-optional-locks -C "$dest" rev-parse HEAD)
    if [[ ( $action == setup || $explicit == yes ) && $actual != "$revision" ]]; then
        echo '当前源码与请求版本不同，未执行。已安装的副本请先备份并卸载。' >&2
        exit 1
    fi
    echo "源码版本 $actual"
    echo '3/3 安装独立运行环境并注册 gip'
    if ! bash "$dest/vps.sh" "$action" "$mode" --gip </dev/null; then
        echo '安装未完成，请检查上方提示。可再次运行安装命令，或用 ~/google-ip/vps.sh uninstall 清理。' >&2
        exit 1
    fi
    hash -r
    command -v gip >/dev/null || { echo '请检查 PATH 是否包含 gip 所在目录。' >&2; exit 1; }
    echo '安装完成。输入 gip 打开管理菜单，输入 gip uninstall 卸载。'
    if [[ "$menu" == yes ]] && ( : < /dev/tty ) 2>/dev/null; then
        gip menu </dev/tty
    fi
)

install_google_ip "$@"
