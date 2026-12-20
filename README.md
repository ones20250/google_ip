# Google IP 地区核对 · Linux VPS

查看 Google 和 YouTube 如何识别公网出口。支持 IPv4、IPv6、按出口自动定位、手填坐标和可选的 Chromium 页脚检查。以下以美国洛杉矶为例。

## 一键安装

用普通用户登录 Linux VPS，复制整行执行。公开仓库无需 GitHub 账号、密码、令牌或 SSH 密钥。安装完成自动打开中文菜单，**只有选择启动才会在后台运行**。

```bash
(umask 077 && git clone --depth 1 --no-tags https://github.com/ones20250/google_ip.git ~/google-ip && ~/google-ip/vps.sh setup)
```

需要 Git、Bash、CPython 3.10+ 和 venv。建议使用 Ubuntu 22.04 / 24.04 或 Debian 12。可选浏览器需要可用的 Chromium 沙箱。

<details>
<summary>安装遇到问题或已经用过旧版</summary>

- **缺少 Git 或 venv**　Ubuntu / Debian 管理员可执行 `sudo apt update && sudo apt install -y git python3 python3-venv`。这些是系统软件，不会随本工具卸载。
- **已有旧副本**　在原目录执行 `bash vps.sh stop`，需要日志先备份，再按需执行 `bash vps.sh uninstall`。如果旧版保留了源码或你改过文件，请另行备份，确保安装前 `~/google-ip` 路径空闲。请勿将同一套任务同时挂到多个目录或 cron。
- **提示目标目录已存在**　先确认 `~/google-ip` 的内容。已成功安装的版本直接打开菜单。下载成功但 Python 依赖安装中断时，在修好网络或依赖后执行 `~/google-ip/vps.sh install` 继续。不要直接删除已有目录。
- **浏览器安装失败**　用普通用户操作，检查 [Playwright 的 Linux 系统依赖](https://playwright.dev/python/docs/browsers)。脚本不修改内核设置，不关闭沙箱。轻量安装通过后即可单独使用。
- **在已有开发仓库使用**　进入源码目录，执行 `bash vps.sh install`，再执行 `bash vps.sh menu`。这种方式卸载只清理运行环境。

</details>

## 以后打开菜单

```bash
~/google-ip/vps.sh
```

| 想做什么 | 菜单操作 |
| --- | --- |
| 看 IPv4、IPv6 和默认出口 | 按 `1`，单栈 VPS 另一栈显示未测通很常见 |
| 先做一次地区探测 | 按 `2`，接着选择定位来源。默认轻量模式 |
| 启动 | 按 `3`，选择定位来源。天数留空持续运行，输入正整数可设定运行天数 |
| 看状态、日志和探测记录 | 分别按 `4`、`5`、`6` |
| 停止 | 按 `7`，保留数据。再次启动会重新计时 |
| 加装独立 Chromium | 按 `8`。以后探测或运行时可选浏览器模式 |
| 卸载 | 按 `9`，按提示确认 |
| 退出菜单 | 按 `0`，不会停止后台任务 |

### 运行间隔怎么设

默认立即执行首轮。以后从上一轮开始计时，在 **20 分钟**的基础上额外随机等待 **0 到 180 秒**，每轮单独计算。正常情况下相邻两轮相隔 20 到 23 分钟。若一轮尚未完成，会跳过错过的时间点，避免同时运行多个任务。

菜单选 `3` 后可直接使用默认间隔，或选自定义。基础间隔可填 1–1440 分钟，随机延迟上限可填 0–3600 秒。填 0 即固定间隔。选 `4` 查看是否正在执行、下次启动时间和该轮抽到的延迟。修改配置请先停止再启动。

默认持续运行至手动停止、系统重启、服务受限或任务出错。脚本不会写入 cron 或 systemd。部分系统会在退出登录时清理后台进程，重新登录可用 `status` 确认状态。

### 定位怎么选

| 选项 | 洛杉矶 VPS 示例 | 用途 |
| --- | --- | --- |
| `1` 自动定位，默认 | 直接按回车 | 先查 ipify，再用 [ipwho.is](https://ipwhois.io/documentation) 返回的出口经纬度和国家。两次看到的完整公网地址必须相同 |
| `2` 手动输入 | 纬度 `34.0522`，经度 `-118.2437`，国家 `US` | 当 IP 数据库中的位置有误时，改用已确认的城市坐标。西经带负号 |
| `3` 选择城市 | 输入 `US-Los_Angeles` 或对应编号 | 使用内置城市配置与语言，保留原版城市模式的地图坐标偏移 |

自动定位属于城市级估算，可能指向机房或运营商。每轮会重新查询，查不到、限流或出口不一致会停止并提示人工核实。手动坐标和城市预设跳过 ipwho.is，仍会用 ipify 核对出口。希望始终只用一个公网地址，可在命令后加 `--expect-ip` 和完整 IPv4 或 IPv6 地址。IP 服务只能看到访问自身的线路。

加装浏览器后另有三种运行模式。轻量模式只做 HTTP 请求。浏览器模式会核对出口后打开搜索页并滚动到页脚。选择**浏览器并临时授权定位**时，先完成页脚检查，再在地图页面模拟选定坐标，向 `https://www.google.com` 临时授予定位权限并点击一次“我的位置”。不会点击搜索结果或广告。模拟坐标会提供给 Google，日志也可能包含坐标，请勿填写家庭住址。搜索页脚标明来自 IP 时才参与 IP 判定，设备或历史活动位置不会算作成功。[Google 位置来源说明](https://support.google.com/websearch/answer/179386?hl=zh-Hans)

### 如何看结果

`OK` 表示 Google、YouTube Premium 和 YouTube Music 三路国家代码一致且符合目标。冲突显示 `CONFLICT`，证据不足显示 `PARTIAL` 或 `UNKNOWN`，一致指向其他地区显示 `DRIFT`。目标非 CN 时，至少两路一致指向 CN 且没有相反读数才显示 `CN_LOCKED`。检测到请求受限会停止，探针受限记录为 `BLOCKED`。可按 `exit_id`、协议族和目标对比历史。

`permission=granted`、`location=clicked` 和 `reading=available` 分别表示已授权、点击过按钮、浏览器获得了模拟位置。**上述读数无法证明 Google 已更改 IP 归属。** 自动搜索可能影响同一出口的正常使用。Google 将未经明确许可的自动查询列为[违规机器流量](https://developers.google.com/search/docs/essentials/spam-policies?hl=zh-cn#machine-generated-traffic)。确认有权限再运行。如 IP 归属有误，建议先[向 Google 报告错误](https://support.google.com/websearch/workflow/9308722?hl=zh-Hans)。

## 隐私与数据

运行时数据存放在本机 `~/google-ip/.google-ip-vps/` 下。脚本不会把历史、位置或 Cookie 上传到 GitHub。开源代码包含[上游作者已公开的示例截图](README.upstream.md)，这些图片不代表当前用户的运行结果。默认已忽略运行目录、日志、常见密钥文件和导出的历史。请勿在公开提交、截图或问题报告里粘贴令牌、真实地址、坐标、Cookie 或完整日志。

## 一键卸载

如果需要历史，先按 `7` 停止，将 `~/google-ip/.google-ip-vps/state/probe_history.jsonl` 复制到项目以外。以下命令会直接停止任务并删除本副本的运行数据。

```bash
~/google-ip/vps.sh uninstall
```

- 一键安装会记录初始文件清单。卸载等待受管进程退出，删除虚拟环境、浏览器、临时目录、缓存、Cookie、日志、探测记录和原版兼容模式数据。源码和 Git 目录与安装清单一致才一起清除。清理完成后会检查目录是否仍存在。
- 若新增文件、修改源码、改变权限或 Git 元数据变化，会保留源码并给出提示。发现挂载点、异常链接或进程仍在运行时，可能拒绝清理。按提示排查后重试。手动安装、旧压缩包、系统软件、其他副本、个人 SSH 密钥、原版的 `~/.ip-reanchor` 和自行添加的 cron 都不属于清理范围。
- 卸载后一键版可以再检查一次。输出“专用目录已清除”即表示该路径已不存在。

```bash
if [ -e ~/google-ip ] || [ -L ~/google-ip ]; then echo '目录仍在，请查看卸载提示'; else echo '专用目录已清除'; fi
```

## 进阶用法

<details>
<summary>跳过菜单，直接输入命令</summary>

每行都是独立操作。后台运行时先停止再更改设置或手动探测。

```bash
~/google-ip/vps.sh exits
~/google-ip/vps.sh probe
~/google-ip/vps.sh probe --region US-Los_Angeles --ipv4
~/google-ip/vps.sh probe --lat 34.0522 --lon -118.2437 --gl US
~/google-ip/vps.sh run --region US-Los_Angeles --dry-run --actions 1
~/google-ip/vps.sh install --browser
~/google-ip/vps.sh probe --region US-Los_Angeles --browser --allow-location
~/google-ip/vps.sh start
~/google-ip/vps.sh start --region US-Los_Angeles --interval-minutes 30 --jitter-seconds 90
~/google-ip/vps.sh start 7 --auto-location
~/google-ip/vps.sh status
~/google-ip/vps.sh logs
~/google-ip/vps.sh history
~/google-ip/vps.sh stop
```

增强版 `--dry-run` 完全离线，需指定城市或坐标。浏览器使用系统路由，不能使用 `--bind`。可用轻量模式单独指定 `--ipv4`、`--ipv6` 或 `--bind`。每个出口和目标国家每 24 小时最多完成一次自动浏览器检查，手动浏览器探测立即执行。连续 3 天符合目标后可自动降频，降频时仍会核对出口。重启 VPS 或系统清理登录进程后不会自动重启任务。

</details>

<details>
<summary>保留上游功能与原版判定</summary>

[原版脚本](reanchor_upstream.py)与[上游 afd275b](https://github.com/alexliyu7352/google_ip/blob/afd275bea1f83f8bef09a9659aa3478c8a04be62/reanchor.py)逐字节相同。地区表、种子词和依赖锁保持原样。通过 `upstream` 使用原有 `regions`、`fingerprint`、`probe`、`run` 和原版命令行选项，也可用 `upstream start` 启动。上游脚本保留内部 0–180 秒的错峰等待，外层允许更改基础间隔，不再额外添加随机等待。注意原版 `--dry-run` 仍可能联网。

```bash
~/google-ip/vps.sh upstream regions
~/google-ip/vps.sh upstream probe --region US-Los_Angeles --ipv4
~/google-ip/vps.sh upstream history
```

默认增强版改了探针判据、出口检查、跳转和 Cookie 隔离方式。原版依赖 HTTP 跳转，没跳转可能默认记 US，Cookie 也可能跨主机复用。两版记录分别存入 `.google-ip-vps/state/` 和 `.google-ip-vps/upstream/`，不混用旧 Cookie 或连续达标记录。共用启停锁和卸载入口。见[上游对照说明与数据许可](README.upstream.md)。

</details>

<details>
<summary>如何复核安装和清理</summary>

运行 `python3 -I -B -m unittest discover -s tests -v` 进行本地离线单测。手动触发的 [Linux 验收](.github/workflows/vps-smoke.yml)还会从检出的仓库建立隔离浅克隆，在临时家目录真实安装依赖并启动沙箱浏览器，使用拦截的本地页面验证定位，保持浏览器运行时卸载并复查进程和目录。验收不向 Google 发起真实搜索。

</details>
