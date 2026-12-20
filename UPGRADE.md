# Debian 12 上升级 root 一键安装版

适用于用 root 安装的 `3e1c217`，包括正在运行的双栈任务。重跑原安装命令只会修复当前版本。请勿在受管目录里 `git pull` 或覆盖源码，否则卸载时的文件清单核对将失败。

**这次升级会停止并卸载旧版，再安装新版轻量环境。** 先用 `gip status` 记下截止时间、间隔和自启设置，退出菜单。确认没有其他终端管理同一副本。旧任务若还能继续运行，也可以等计划到期再升级。

- 保留增强版的 `probe_history.jsonl` 和存在时的 `probe_history.jsonl.1`。它们将复制到 root 独占的备份目录，恢复后可与新读数对比。旧版没保存的跳转目标或响应代码无法追补。
- 日志、缓存、上游原版数据、浏览器、降频状态和运行配置会随旧版卸载。如需保留其他资料，请先另行备份到 `/var/lib/google-ip` 之外。请勿把旧账号、锁文件、整个运行目录或 `resume.json` 复制回新安装。
- 仅在信任本仓库并确认上述操作后继续。脚本会先获取当前公开 `main` 的提交，在停止前准备好该提交的安装脚本。下载后续依赖仍需联网。

## 复制到 root 的 Bash 终端执行

```bash
(
set -euo pipefail
umask 077
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
cd /
test "$(id -u)" = 0
test -f /var/lib/google-ip/owner.json
gip status
state=/var/lib/google-ip/home/google-ip/.google-ip-vps/state
worker() { setpriv --reuid=gip-runner --regid=gip-runner --clear-groups --no-new-privs "$@"; }
backup=$(mktemp -d /root/gip-history.XXXXXXXX)
echo "请记住备份位置 $backup"
target=refs/heads/main
git init -q --bare --template= "$backup/source.git"
GIT_TERMINAL_PROMPT=0 git -C "$backup/source.git" -c credential.helper= fetch -q --no-tags --depth=1 \
  https://github.com/ones20250/google_ip.git "$target"
rev=$(git -C "$backup/source.git" rev-parse --verify 'FETCH_HEAD^{commit}')
git -C "$backup/source.git" show "$rev:install.sh" > "$backup/install.sh"
bash -n "$backup/install.sh"
old=$(python3 -I -B -c 'import json; print(json.load(open("/var/lib/google-ip/owner.json"))["revision"])')
echo "当前版本 $old，目标版本 $rev"
if [ "$old" = "$rev" ]; then echo "已经是目标版本，未停止任务。"; exit 0; fi

gip stop
worker test -d "$state"
worker test ! -L "$state"
worker test -r "$state"
worker test -x "$state"
for file in probe_history.jsonl.1 probe_history.jsonl; do
  worker test ! -L "$state/$file"
  if worker test ! -e "$state/$file"; then continue; fi
  worker test -f "$state/$file"
  worker cat "$state/$file" > "$backup/$file"
  worker cmp "$state/$file" - < "$backup/$file"
done
sync -f "$backup"
echo "历史文件备份核对完成。"
gip uninstall
hash -r
test ! -e /var/lib/google-ip
test ! -L /var/lib/google-ip
bash "$backup/install.sh" --no-menu --revision "$rev"
hash -r
gip status
for file in probe_history.jsonl.1 probe_history.jsonl; do
  if [ ! -f "$backup/$file" ]; then continue; fi
  worker python3 -I -B -c 'import os, shutil, sys
os.umask(0o077)
with open(sys.argv[1], "xb") as out:
    shutil.copyfileobj(sys.stdin.buffer, out)' "$state/$file" < "$backup/$file"
  worker cmp "$state/$file" - < "$backup/$file"
done
gip quality
gip report
gip autostart
echo "升级完成，未启动任务。备份保留在 $backup"
)
```

输出“升级完成”后，再执行 `gip`。在菜单 `17` 核对开机自启，再按需选择 `12` 双栈或 `3` 默认出口。重新选择定位、期望国家、天数、间隔和是否允许发送坐标。**新任务的天数从这次启动重新计算。** 如需严格维持旧截止时间，请按原计划到时手动停止，或等旧任务结束再升级。若先前因访问限制而停止，请先核实原因。

## 中断时如何处理

如果没有看到“升级完成”，先查看出错步骤并保留打印出的 `/root/gip-history.随机串`。若旧版尚未卸载，先解决备份或权限问题。若旧版已卸载而新版安装未完成，在备份目录核实目标版本后可用 `bash install.sh --no-menu --revision "$(git -C source.git rev-parse FETCH_HEAD)"` 重试安装。恢复阶段遇到同名文件会停止，请先保存并核对两份历史，避免覆盖。不要反复运行卸载命令。备份目录包含历史与所选版本的源码，确认不再需要后可自行移除该备份。

普通用户一键安装的目录是 `~/google-ip`。不要用上面的 root 命令操作。用原账号停止任务，备份 `~/google-ip/.google-ip-vps/state/` 中同名的两份历史到项目外，再用原账号卸载、安装并恢复到新建的空状态目录。
