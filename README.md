# Google IP 地区试用版 · Linux VPS

本仓库保留 [alexliyu7352/google_ip 的 afd275b 版本](https://github.com/alexliyu7352/google_ip/tree/afd275bea1f83f8bef09a9659aa3478c8a04be62) 的请求、Cookie、地区探针和降频逻辑。新增的 `vps.sh` 用于隔离安装、限时运行和卸载。**安装不会启动任务，运行到期后保留数据，卸载会删除本副本的全部试跑数据。**

试跑没有成功保证。自动搜索可能触发[异常流量验证](https://support.google.com/websearch/answer/86640?hl=zh-Hans)，也可能影响使用同一出口的其他人。Google 将未经明确许可的自动搜索列为[违规机器流量](https://developers.google.com/search/docs/essentials/spam-policies?hl=zh-cn#machine-generated-traffic)。如 IP 实际归属有误，建议先[提交更正申请](https://support.google.com/websearch/workflow/9308722?hl=zh-Hans)。

## 1. 准备

建议使用 Linux 普通用户、Bash、CPython 3.10+ 和 venv。Debian 12 或 Ubuntu 22.04 及以上版本如果缺组件，可由系统管理员安装 `python3 python3-venv`。不需要 uv、Docker、常驻系统服务或 root 权限。

任选一种取源码的方式。服务器无需保存个人 GitHub 令牌。

- **压缩包**　把 `google_ip-vps.tar.gz` 用 SFTP 上传到 VPS 家目录，在没有同名文件夹的目录执行下面的命令。

  ```bash
  mkdir -m 700 google_ip && tar -xzf google_ip-vps.tar.gz -C google_ip --strip-components=1
  cd google_ip
  ```
- **Git**　已为这个私有仓库配置 SSH 读取权限时，可直接克隆。

  ```bash
  git clone git@github.com:ones20250/google_ip.git
  cd google_ip
  ```

## 2. 安装和记录基线

```bash
bash vps.sh install
bash vps.sh regions
```

安装会从包索引获取与 `uv.lock` 相符的预编译依赖，核对 SHA-256 并检查 curl_cffi 能否加载。如果没有对应架构的安装包，安装会停止，不会自动退回其他传输方式。可在修复 Python 或网络环境后重新执行安装。

以下仅以东京、IPv4 为例。请把地区和协议族换成 VPS 的实际情况。多出口机器可同时指定 `--bind`。先单独执行一次探测，保留试跑前的记录。

```bash
bash vps.sh probe --region JP-Tokyo --ipv4
bash vps.sh history
```

## 3. 自行决定是否开始试跑

```bash
bash vps.sh start 7 --region JP-Tokyo --ipv4
bash vps.sh status
```

- `7` 为试跑天数，须填写正整数。首轮可能等待 0–180 秒，之后按上游每 20 分钟一轮的节奏调用。单轮耗时超过间隔时会跳过错过的时段，避免重叠。上游的自动降频保留。
- 任务在后台独立运行，不写 crontab 或 systemd。重启 VPS 后不会自启。若系统在退出登录时清理用户进程，任务也会停止。重新登录后用 `status` 确认。再次 `start` 从当天重新计算试跑时长。
- `start` 支持 `--ipv4`、`--ipv6`、`--ip-version` 和 `--bind`。也可用成对的 `--lat`、`--lon` 代替地区，并指定 `--gl`、`--hl`。不要填个人住址。其余原版参数可用 `bash vps.sh run --help` 查看并在前台单次运行。
- 后台运行中请用下面的命令查看记录。若需要单独探测或更换参数，先执行 `stop`。不要再按原版说明另加 cron。

```bash
bash vps.sh status
bash vps.sh logs
bash vps.sh history
bash vps.sh stop
```

`history` 显示最近 20 条结果。建议对比相同出口的 `jump`、`yt_premium`、`yt_music`，并手动核实实际服务。上游会把 Google 无跳转记为 US，任一路 CN 就判为 CN_LOCKED，没有 CN 且任一 YouTube 页面匹配目标即可显示 OK。更换出口应另建一份副本，避免沿用之前的降频记录。

## 4. 备份和卸载

如需要留证，先停止任务，再将 `.google-ip-vps/state/probe_history.jsonl` 下载到自己的电脑。该文件可能含自定义坐标，勿公开分享。**不需要备份时，可以直接卸载。**

```bash
bash vps.sh uninstall
```

脚本会通知后台停止、等待运行锁释放，再删除本副本的 `.google-ip-vps/`，包括虚拟环境、Cookie、词库缓存、日志、运行记录和降频状态。如果无法确认目录归属或进程仍在运行，会拒绝删除。重复卸载安全。源码和上传的压缩包会保留，可在确认无需保留后从文件管理器删除。不会修改系统 Python、其他项目、原版的 `~/.ip-reanchor` 或手工创建的 cron。

## 隐私与验证

- 本副本单独设置 `REANCHOR_HOME`，运行目录默认为仅当前用户可访问。日志可能包含 IP、查询词和坐标。原版会在跨站请求间复用脚本自身的 Cookie。不要导入个人登录 Cookie。
- 原版 `run --dry-run` 仍会联网查询 IP，并可能获取热搜。单独的 `fingerprint` 会访问第三方检测服务。只有 `regions` 用于本地地区列表检查。
- 运行 `python3 -I -B -m unittest discover -s tests -v` 可离线验证。Linux 专用测试采用临时目录和模拟进程。仓库的手动验收工作流另做真实依赖安装、读取地区表和卸载，不进行 Google 搜索。
- 参见[上游原文及数据来源](README.upstream.md)。上游地区配置和种子词来自 IP-Sentinel，保留其 AGPL-3.0 来源说明。
