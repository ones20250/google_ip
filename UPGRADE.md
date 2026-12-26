# Linux VPS 一键更新与恢复

已有 `gip update` 或菜单 19 的版本直接执行下面一行，运行中无需先停，也无需重选坐标、截止时间或自启。

```sh
gip update
```

从 `aa0b3d0` 更新后，原有 `gip check-search US` 仍按标准 HTTP 工作。两轮之间可用 `gip check-search US --compat`（菜单 25）独立检查 IPv4、IPv6 的兼容搜索终页。已安装浏览器时可用 `gip check-search US --browser`（菜单 26）核验系统默认出口。两者分开执行，后台不自动启动 Chromium，也不为 enablejs 重试。原有偏好、历史、开机自启、轮换顺序和截止时间按原计划保留。

用 `gip diagnose | grep -E '^IPv[46] 最近 7 天|本机版本'` 只看当前版本的后台结果。HTTP 200 可能只有 JavaScript 提示。请对照「搜索结果结构获取率」和「明确 enablejs」。旧记录无法还原提示细类，独立检查也不会补写历史。详见 [搜索终页与地区变化](README.md#更新后怎么看搜索终页和地区变化)。

从 `f91cc38` 更新后，直接用 `gip status` 核对续跑和两种判据，用 `gip diagnose` 查看双栈分版本统计。新出现搜索最终 2xx 时，`gip quality` 才会显示相应的终页分类；每轮不一定包含搜索。旧记录没有保存页面、提示范围或版本号，不能补算。上游回放和搜索页脚不改变原有保养判据，后台不会为了统计额外搜索。详见 [搜索终页和地区变化](README.md#更新后怎么看搜索终页和地区变化)。

从 `d81be02` 更新后，在双栈后台运行时执行 `gip status` 或 `gip diagnose`，可分别查看 IPv4、IPv6 的 72 小时保养进度和未达标原因。沿用已有地区样本和原降频规则，无需重开计划。剩余时长按实际连续达标的观测跨度计算。只看这部分可执行 `gip diagnose | grep -A4 '双栈保养模式进度'`。

从 `5c339a4` 更新后，可用 `gip status` 核对截止时间与下一轮线路，再用 `gip diagnose` 查看双栈调度记录。升级保留已有连续计数和历史。以后开机恢复时若发现执行中的任务未完成，会单独记录该线路中断，不重放请求。旧版缺少中断事件时，`gip report` 仅提示相邻同线路记录，不改写旧记录或补造地区样本。

从 `4aa2798` 更新后，无需重启或重新开启兼容模式。此前已经走通的香港站 `/url` 同词跟随保留。后续同站的语言简写变化不再引起整轮误停，也不会算作成功。中转里出现已知限制页时优先保护停止。

可选的独立检查用 `gip check-search US` 或菜单 `24`。以美国为例，IPv4、IPv6 各直连搜索一次 `weather`，可能跟随至香港站。遇到限制立即结束核验。请在后台两轮之间执行，详情见 [双栈检查说明](README.md#上游兼容模式)。

root 安装的专属账号不继承登录终端代理。`gip update` 会更新请求逻辑、内存保护和普通账号管理代码，保留已有 root 系统入口。旧入口在另一终端运行检查或打开菜单时仍可能提示忙，结束检查并退出菜单后再执行管理命令即可。无需重装。

此版本分别处理香港站 `/url` 的外层及内层语言和国家参数。旧版「语言或国家不一致」没有区分两层，无法回填原因。历史和滚动统计继续保留。快速检查只显示本次结果，不写入后台统计。

从 `4d2eb9e` 更新后，兼容模式会识别香港站 `/url` 中的单层同词搜索链接，核验通过后向获准的香港搜索站点发送同一搜索词，仍使用原有跟随次数上限。已关闭的兼容模式继续保持关闭。无需停止任务或重设坐标。运行 `gip diagnose`，分别查看 IPv4、IPv6 下的「香港站 /url 中转」。旧版的「非搜索或首页路径」无法还原目标，不会计入这项统计。

更新后用 `gip status` 确认下一条线路和原截止时间，再执行 `gip identity --offline`。同一运行任务的有效身份摘要会随更新交接。旧版本（包括 `8c71273`）没有实发 UA 和 TLS 指纹，已有预设会先显示。等 IPv4 和 IPv6 各完成一次常规 HTTPS 请求，再分别查看两条线路的采样结果。手动停止、重启恢复及新任务会重新采样。

从 `bb2f986` 升级时，已有的兼容模式选择继续有效。新版会清除搜索跳转中的简单附加字段，核对原词和目标后再跟随，因而部分先前被拒绝的 302 现在可能产生后续请求。无需重新开启兼容模式。等两条线路各有新搜索后，运行 `gip diagnose` 查看「调整后已跟随」或「末跳未跟随原因」。旧记录没有具体原因，升级后不会重放搜索或补造结论。

**无设置时上游兼容模式默认开启。** 更新前会提示隐私变化，交互式终端留出 5 秒，可按 Ctrl+C 取消。继续更新无需再输入命令，下一轮生效。更新完成后可用 `gip status` 核对任务和开关，用 `gip diagnose` 查看脱敏诊断。

兼容模式可能把同一搜索词发往 Google 香港站，并在本机保存最长使用 24 小时的偏好 Cookie。已经授权的普通地图请求会在原位置附近按上游规则偏移，不新增坐标授权。原任务截止时间和线路顺序保留。

旧版 `4526e04` 手动关闭会删除配置，所以此次升级将同样按默认开启处理。若希望完全避免兼容请求，先用 `gip stop` 停下运行中的任务，更新后执行 `gip compat off`，再按需使用 `gip resume` 恢复。已开启的旧版保留现有设置。新版手动关闭会清理兼容 Cookie，后续更新、修复安装和重启都保留关闭。可通过菜单 `23` 切换。详见[上游兼容模式](README.md#上游兼容模式)。

保持终端连接，等待当前轮次完成。诊断只读取本机数据。新版调度计数从更新后的首个结束轮次开始，旧记录继续用于地区报告，旧版没有保存的跳过原因不会补算。下次系统重启时双栈按可验证的轮换进度继续，已停止或已过期任务不自动启动。

## 旧版菜单还没有更新功能

使用原安装账号，先按 `0` 退出其他菜单，**不要先按 7 停止**。旧菜单首次升级请在终端执行以下一行。

```sh
curl -fsSL https://raw.githubusercontent.com/ones20250/google_ip/main/update.sh | bash
```

此后直接用 `gip check-update` 查看版本，用 `gip update` 更新，或选择菜单 `18`、`19`。升级后输入 `gip status` 确认结果。在原任务等候 IPv6 时更新，仍会按原时间检查 IPv6。保留原截止时间、配置、历史、已安装的浏览器和开机自启开关。手动停止、保护停止和到期任务不重启。

如果升级前已经保护停止，请先查看 `gip status` 和 `gip logs`。已有手动记录时可用 `gip resume` 继续。旧版停止时已清除授权和时间，只能按原配置[补填双栈计划和截止时间](README.md#如何恢复上次停止的任务)。请勿直接重新启动相同天数，否则会重算截止时间。

更新器仅支持本仓库的一键安装。通过 Git 检查 main 并锁定提交，下载的应用代码以安装用户或专属账号运行。root 安装沿用已有管理命令、账号和安装目录，初装记录里的 revision 保持原值。当前版本以 `gip check-update` 为准。需要锁定目标时，在上面一行的 `bash` 后追加 `-s -- --revision 完整的40位小写提交编号`，只允许向后续兼容版本升级。

## 更新未完成时

- **网络、校验、权限或依赖错误**　先看 `gip status`。下载和前置检查发生在暂停前，已有任务不受影响。请检查到 GitHub 的连接、可用空间以及是否改动受管源码。请勿删除陌生文件或强制覆盖安装目录。
- **没有可核实的任务参数**　部分旧版在没有运行 systemd 或使用临时代理时未保存私有计划。更新器无法推断原授权或参数，会保留原任务。可等到期后再更新，或记下配置，手动停止后升级并重新启动。
- **切换中断**　正常错误会尝试回退。若突然断电或强制终止，请重新执行本文开头的一行命令，核对恢复提示和 `gip status`。恢复只处理受管源码和清单，避免重放可能已被停止的任务。确认状态后再检查版本，确有需要时手动启动。
- **卸载**　使用 `gip uninstall` 或菜单 `9`。本流程不创建项目外备份。暂存文件保存在受管运行目录的 `tmp` 内，正常完成后清除，更新清单随新版重新校验。若上次切换被强制中断，请先核对恢复再卸载。系统共享包和此前用户自行保留的备份不属于本次清理范围。

## 备用方案 · Debian 12 root 手动迁移

**以下步骤会卸载旧版，仅在无法使用一键更新且决定重新安装时使用。正常升级到此结束。**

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
