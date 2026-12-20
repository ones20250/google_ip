# Google IP 地区核对 · Linux VPS

查看 Google 和 YouTube 如何识别公网出口。支持 IPv4、IPv6，默认按出口自动定位，也可以手填经纬度。下文以美国洛杉矶 VPS 为例。

## 一行安装

**只有 root 也可以直接安装。** root 和普通用户都复制下面同一行，在 Linux VPS 终端执行。无需手动建账号或切换用户。

```bash
curl -fsSL https://raw.githubusercontent.com/ones20250/google_ip/main/install.sh | bash
```

安装器从[公开仓库](https://github.com/ones20250/google_ip)下载程序，自动检查依赖，默认安装独立的无头 Chromium 并验证沙箱。无需 GitHub 账号或令牌。交互式终端装完会打开菜单，**选 3 并确认后才启动后台任务**。

**以后用安装时的账号管理。** 用 root 安装就继续用 root，直接输入

```bash
gip
```

| 常用操作 | 命令 |
| --- | --- |
| 打开管理菜单 | `gip` |
| 按当前出口定位，核对是否符合美国预期 | `gip probe --expect-country US` |
| 核对当前出口、任务和运行环境（联网） | `gip identity` |
| 查看运行状态和最近有效读数时间 | `gip status` |
| 看地区变化报告（离线） | `gip report` |
| 停止并保留数据 | `gip stop` |
| 停止并删除本项目及运行数据 | `gip uninstall` |

**已有旧版**　再次运行安装命令只修复现有依赖，不更新源码。升级前请先停止任务、将所需历史复制到项目外，再用原账号执行 `gip uninstall`，确认原目录已清理后重新安装。手动安装的开发仓库请按原方式更新源码。

### 只有 root 的 VPS

root 直接执行上面一行即可，无需安装 sudo。安装器创建密码锁定、禁止登录的系统账号和同名组 `gip-runner`。以后直接用 root 输入 `gip`，菜单、Git 下载、Python 项目依赖、浏览器和后台任务都会以该专属账号运行。不会关掉 Chromium 沙箱。

| 安装时的账号 | 项目目录 | 管理入口 |
| --- | --- | --- |
| root | `/var/lib/google-ip/home/google-ip` | `gip`，完整路径见安装提示 |
| 普通用户 | `~/google-ip` | `gip` |

**请只执行你信任的安装脚本。** 默认入口取自公开仓库的 main 分支。首次安装会解析一次 main，使用同一提交下载源码和 root 管理程序，并显示源码版本。root 会运行[安装脚本](install.sh)和由它校验 SHA-256 的[管理入口](gip_root.py)，用于安装系统软件、管理专属账号和清理资源。已用普通用户安装的副本请继续用原账号管理。root 用户请始终使用 `gip`。

若需要锁定安装入口本身，先把下方的 `REV` 换成已审核的完整 40 位小写提交编号。已有不同版本时固定版本安装会停止，不覆盖原副本。

```bash
REV=填入完整提交编号
curl -fsSL "https://raw.githubusercontent.com/ones20250/google_ip/$REV/install.sh" | bash -s -- --revision "$REV"
```

<details>
<summary>安装条件、旧版迁移和问题排查</summary>

- **系统**　建议使用 Ubuntu 22.04 / 24.04 或 Debian 12。执行上面命令前需有 Bash、curl 和可用的 HTTPS 证书。可先[查看安装脚本](install.sh)。安装器检查 Git、CPython 3.10+、venv 和证书。Debian / Ubuntu 缺少基础软件时会列出包名并使用 apt-get 补装。普通用户可能需要输入 sudo 密码。root 模式还需要系统自带或可由 apt 补装的 passwd、util-linux。
- **root 用户**　管理入口优先放在 `/usr/local/bin/gip`。如果该目录允许其他用户写入，会尝试受保护的 `/usr/local/sbin/gip`。若 PATH 中没有该目录，请使用安装时显示的完整路径。已有同名命令、账号或组且无法验证归属时会停止，保留已有资源。检查 `command -v gip` 和 `getent passwd gip-runner`，请勿删除其他应用的账号。安装中断可重新运行安装命令。若提示正在管理中，请先退出另一窗口的菜单。
- **普通用户的命令位置**　优先使用已在 PATH 中的 `~/.local/bin` 或 `~/bin`。若 PATH 只有系统命令目录，可能通过 sudo 注册 `/usr/local/bin/gip`，仅安装用户能运行，卸载也需要 sudo。不会改写 Shell 配置或覆盖已有同名命令。若没有 sudo，先确保基础软件齐全，再执行 `export PATH="$HOME/.local/bin:$PATH"` 并重新安装。该设置只在当前终端生效，后续登录也需要 PATH 包含该目录。
- **普通用户已有旧版**　在原目录执行 `bash vps.sh stop`，先备份需要的日志和历史，再执行 `bash vps.sh uninstall`。如保留了源码，请先自行备份并移走，确认 `~/google-ip` 空闲后再运行上面的安装命令。重复执行一键安装只修复当前副本的环境，不自动拉取更新。
- **浏览器安装失败**　检查网络、APT 软件源索引和 [Chromium 沙箱环境](https://playwright.dev/python/docs/docker)。安装器尽可能把缺少的浏览器动态库解压到项目内。遇到无法补齐的库或沙箱无法启动，会报告失败。解决后重新执行安装命令即可。若已有 `gip`，也可选菜单 `8` 修复。
- **只安装轻量环境**　将上面安装命令末尾的 `| bash` 换成 `| bash -s -- --light`。在非交互脚本中可以使用 `| bash -s -- --no-menu` 跳过菜单。
- **手动管理的源码**　一键安装会保留已有、未登记的 `~/google-ip`，即使它是同一仓库的干净浅克隆。请先备份并移走已有目录，或在开发仓库中执行 `bash vps.sh install` 和 `bash vps.sh menu`。手动安装不注册 `gip`，卸载保留开发仓库。

</details>

## 管理菜单

| 想做什么 | 菜单操作 |
| --- | --- |
| 看 IPv4、IPv6 和默认出口 | 按 `1`，单栈 VPS 另一栈显示未测通很常见 |
| 先做一次地区探测 | 按 `2`，接着选择定位来源。默认轻量模式 |
| 启动 | 按 `3`，选择定位来源。天数留空持续运行，输入正整数可设定运行天数 |
| 看状态、日志和探测记录 | 分别按 `4`、`5`、`6` |
| 停止 | 按 `7`，保留数据。再次启动会重新计时 |
| 安装或修复独立 Chromium | 按 `8`，标准安装已包含 |
| 卸载 | 按 `9`，按提示确认 |
| 核对出口和客户端信息 | 按 `10`，联网检查。只检查本机请执行 `gip identity --offline` |
| 对比首次和最近的地区读数 | 按 `11`。使用本地记录，无需停止后台任务 |
| 退出菜单 | 按 `0`，不会停止后台任务 |

**洛杉矶 VPS 如何看是否仍被识别到其他国家**　按 `2` 单次探测 → 定位选 `4` → 输入 `US` → 选择轻量模式。以后按 `11` 查看同一出口的历史。双栈可分别用 `gip probe --expect-country US --ipv4` 和 `gip probe --expect-country US --ipv6`。只核对已测通的协议族。

### 运行间隔怎么设

默认立即执行首轮。以后从上一轮开始计时，在 **20 分钟**的基础上额外随机等待 **0 到 180 秒**，每轮单独计算。正常情况下相邻两轮相隔 20 到 23 分钟。若一轮尚未完成，会跳过错过的时间点，避免同时运行多个任务。

菜单选 `3` 后可直接使用默认间隔，或选自定义。基础间隔可填 1–1440 分钟，随机延迟上限可填 0–3600 秒。填 0 即固定间隔。选 `4` 查看是否正在执行、下次启动时间和该轮抽到的延迟。修改配置请先停止再启动。

默认持续运行至手动停止、系统重启、服务受限或任务出错。若没有可用词库，会跳过普通请求，仍单独核对地区并显示“部分完成”。常规请求全部失败、全部探针请求失败、检测受限、浏览器异常或出口无法确认时保护停止，请先查 `gip status` 和 `gip logs`。单个来源不可用时保留其余读数。脚本不会写入 cron 或 systemd。部分系统会在退出登录时清理后台进程，重新登录可用 `gip status` 确认状态。

### 定位怎么选

| 选项 | 洛杉矶 VPS 示例 | 用途 |
| --- | --- | --- |
| `1` 自动定位，默认 | 直接按回车 | 先查 ipify，再用 [ipwho.is](https://ipwhois.io/documentation) 返回的出口经纬度和国家。两次看到的完整公网地址必须相同 |
| `2` 手动输入 | 纬度 `34.0522`，经度 `-118.2437`，国家 `US` | 必须填写两位国家码，西经带负号。命令行同时填写 `--lat`、`--lon`、`--gl` |
| `3` 选择城市 | 输入 `US-Los_Angeles` 或对应编号 | 使用预设城市坐标与语言，增强版固定使用该坐标 |
| `4` 自动定位并固定期望国家 | 输入 `US` | 每轮重新估算位置，始终与用户期望的美国对照 |

选 `1` 只比较网页读数，不设置期望国家。选 `2` 或 `3` 默认把指定国家作为期望。命令行 `probe`、`run`、`start` 可以用 `--expect-country US` 单独固定期望，不会改写出口、定位结果、内容语言或网页读数。

增强版按定位国家选择内容语言。手动指定的 `--hl` 优先。其余情况先查同一国家的城市预设，再查国家语言表。仍无依据时只用通用英语 `en` 并标注来源。例如罗马用 `IT` 和 `it-IT`，温哥华手动定位填 `CA`，不会从附近的美国城市猜国家。内容偏好不能证明用户所在位置，国家探针不会强制使用目标语言。

自动定位属于城市级估算，可能指向机房或运营商。每轮会重新查询，查不到、限流或出口不一致会停止并提示人工核实。手动坐标和城市预设跳过 ipwho.is，仍会用 ipify 核对出口。希望始终只用一个公网地址，可在命令后加 `--expect-ip` 和完整 IPv4 或 IPv6 地址。IP 服务只能看到访问自身的线路。

安装好 Chromium 后可选三种运行模式。默认的轻量模式只做 HTTP 请求。浏览器模式会核对出口后打开搜索页并滚动到页脚。选择**浏览器并临时授权定位**时，先完成页脚检查，再在地图页面模拟选定坐标，向 `https://www.google.com` 临时授予定位权限并点击一次“我的位置”。不会点击搜索结果或广告。模拟坐标会提供给 Google，请勿填写家庭住址。搜索页脚标明来自 IP 时才参与 IP 判定，设备或历史活动位置不会算作成功。[Google 位置来源说明](https://support.google.com/websearch/answer/179386?hl=zh-Hans)

**普通地图请求的坐标分享单独选择。** 后台启动确认选 `1` 时，普通 HTTP 地图请求不传经纬度。选 `2` 或在 `run`、`start` 加 `--share-coordinates` 才会在这类请求的 URL 中包含坐标。浏览器临时定位由 `--allow-location` 控制。上游原版保留原有行为。

### 如何看结果

| 提示 | 能说明什么 |
|---|---|
| `OK` | 已设置期望，Google 与两个 YouTube 页面均返回期望国家 |
| `ALIGNED` | 未设置期望，三路国家相同。即便三路都是 CN，也只说明一致 |
| `DRIFT` | 三路一致指向另一个国家 |
| `CN_LOCKED` | 期望非 CN，Google 和至少一个 YouTube 页面指向 CN 且没有相反读数。这是读数提示，无法确认服务方是否实施锁定 |
| `PARTIAL` / `UNKNOWN` | 证据不全或缺失。仅两个 YouTube 页面指向 CN 时 Google 仍为未知 |
| `CONFLICT` / `BLOCKED` | 证据冲突或检测受限。检测受限会停止 |

`gip report` 显示保留期内最近 10 组的最早、最近读数和连续一致时长，按出口摘要、协议族、期望、定位方式和 Google 证据来源区分。旧记录单列当时目标。遇到缺损记录、来源改变、国家变化或相隔超过 12 小时会中断连续计时。自动模式同时展示 IP 库估计，手动定位不会额外查询 IP 库。若采集后出口改变或无法核对，本轮正常结果不会写给原出口。

浏览器未到检查时间、没找到页脚或来源无法辨认时，页面字段仍可能三路一致。请单独看“页脚来源”和“页脚国家”。`ip` 代表明确注明来自 IP，`device`、`activity`、`unknown` 均不能当作 IP 证据。有歧义的国家与州缩写会保留未知。

`permission=granted`、`location=clicked` 和 `reading=available` 分别表示已授权、点击过按钮、浏览器获得了模拟位置。**上述读数无法证明 Google 已更改 IP 归属。** 自动搜索可能影响同一出口的正常使用。Google 将未经明确许可的自动查询列为[违规机器流量](https://developers.google.com/search/docs/essentials/spam-policies?hl=zh-cn#machine-generated-traffic)。确认有权限再运行。如 IP 归属有误，建议先[向 Google 报告错误](https://support.google.com/websearch/workflow/9308722?hl=zh-Hans)。

## 核对当前出口和运行环境

执行以下命令或按菜单 `10`，后台任务运行时也可以检查。

```bash
gip identity
```

| 命令 | 检查范围 |
| --- | --- |
| `gip identity` | 联网检查当前默认出口、最近一轮后台任务配置、运行环境和新开的独立 Chromium 会话 |
| `gip identity --ipv4` | 用 IPv4 做 HTTP 出口检查，浏览器仍用系统路由 |
| `gip identity --ipv6` | 用 IPv6 做 HTTP 出口检查，浏览器仍用系统路由 |
| `gip identity --offline` | 只查本机和可用的任务摘要，跳过公网出口及定位服务 |

**怎样看结果**

1. **出口与时区**　HTTP 客户端向 ipify 查询实际出口，再向 ipwho.is 查询同一协议族的国家和时区。两次地址必须一致。工具比较出口估计、当前进程时区和 Chromium 实测时区。识别常见 IANA 别名，时区缺失、无效或本机缺少时区库时显示无法确定。
2. **任务与内容语言**　运行中的增强版任务会显示最近一次解析时间、定位国家、期望国家、协议族和内容语言来源。只核对国家与运行环境，不能确认具体城市或手动坐标。若任务绑定了特定网卡或使用另一条线路，会指出本次出口是否与最近一轮相同。旧摘要无法还原期望国家。没有运行任务时，默认按当前出口推断 HTTP 内容语言。离线且没有任务时仅使用可识别的本机语言。定位失败时不会套用示例城市。
3. **客户端实测**　通过本机回环请求检查增强版 `Google-IP-Checker/1.0` 的 UA 和语言头，并对照 Chromium 的请求 UA、页面 UA、语言列表和时区。语言头按 q 权重读取，排除权重为零的项。缺失、最高权重并列或无法解析时标为无法确定。联网时浏览器还会通过 ipify 独立核对出口，地址不同则不把 HTTP 出口的时区当作浏览器所在地区。

以洛杉矶为例，出口时区可能显示 `America/Los_Angeles`，而 VPS 进程时区为 `UTC`。工具会标注差异，保留实际环境。语言是偏好，服务器时区也可以独立于机房位置。**有差异不代表 IP 归属一定有误。** 本命令不会更改系统或浏览器设置、请求定位权限或访问 Google。它检查新会话，无法读取已经结束的浏览器会话。无头 Chromium 可显示 `HeadlessChrome` 和 `navigator.webdriver`。

| 退出码 | 含义 |
| --- | --- |
| `0` | 本次检查范围内已核对的项目一致。离线模式不包含公网地区 |
| `1` / `2` | 客户端检查执行失败或参数有误 |
| `3` | 至少一项存在差异，包括 ipify 与定位服务看到的地址明确不同。冲突时不采用该定位 |
| `4` | 暂未发现明确差异，但缺少证据，如定位服务限流、没有语言头、无法核实出口或未安装浏览器 |

`gip probe` 中的 `OK` 表示国家探针符合目标，与上述检查分开判定。`fingerprint` 会访问第三方测试服务，仅测试其指定的预设。

## 隐私与数据

运行时数据存放在安装目录内的 `.google-ip-vps/` 下。联网核对时 ipify、ipwho.is 能看到各自收到的连接地址。`gip identity` 不输出完整 IP 或精确坐标，不保存检查报告。增强版后台任务会临时写入 `state/active-identity.json`，只保留最近一轮的时间、目标国家、定位模式、语言及来源、协议族和出口摘要，不含完整 IP、经纬度或 Cookie。正常停止时清理，异常中断留下的旧摘要不会用于空闲状态或新任务。脚本不会把历史、位置或 Cookie 上传到 GitHub。开源代码包含[上游作者已公开的示例截图](README.upstream.md)，这些图片不代表当前用户的运行结果。默认已忽略运行目录、日志、常见密钥文件和导出的历史。请勿在公开提交、截图或问题报告里粘贴令牌、真实地址、坐标、Cookie 或完整日志。

建议从菜单输入手动坐标。菜单用标准输入传递参数，受管后台进程及其任务使用私有管道。直接在终端输入的参数可能出现在 Shell 历史和初始调用进程中。`gip exits` 显示完整出口。出口摘要可以关联同一地址的历史，请勿公开。增强版探测记录每段约 8 MiB，运行日志每段约 2 MiB，各保留当前与上一段。监督日志在下次启动时检查轮换。原版日志可能含完整 IP 和坐标。

## 一键卸载

如果需要历史，先按 `7` 停止，将安装目录内的 `.google-ip-vps/state/probe_history.jsonl` 及可能存在的 `probe_history.jsonl.1` 复制到整个项目之外。受管的 state、upstream、venv、缓存和浏览器目录会整体删除，不要在里面存个人备份。运行目录顶层有未登记项目时会提示移出后再卸载。在菜单中选 `9` 并确认，或执行下面的命令直接卸载。命令行不会再次确认。

```bash
gip uninstall
```

- 一键安装会记录初始文件清单。卸载会等受管任务退出，清理本工具创建且未被替换的 `gip`、虚拟环境、独立 Chromium、项目内的动态库、临时目录、缓存、Cookie、日志、探测记录和原版兼容模式数据。源码和 Git 目录与安装清单一致才一起清除。清理完成后会检查目录是否仍存在。
- **root 安装**　清空专属家目录后还会删除 `gip-runner` 账号、同名组、已登记的 `gip` 和 `/var/lib/google-ip`。若发现新增文件或改动，会保留相应内容及必要的管理入口。按提示核对并将需要保留的文件移出专属目录，确认目录为空后重试 `gip uninstall`。不要用 root 直接运行项目里的清理脚本。
- 为避免影响其他应用，系统共用的 Git、Python、venv、证书等软件包会保留，包括安装时通过 apt 补装的包。不会删除系统浏览器。**普通用户**安装中断或 `gip` 无法使用时，若专用目录仍在，可运行 `bash ~/google-ip/vps.sh uninstall`。
- 若新增文件、修改源码、改变权限或 Git 元数据变化，会保留源码并给出提示。发现挂载点、异常链接或进程仍在运行时，可能拒绝清理。按提示排查后重试。手动安装、旧压缩包、其他副本、个人 SSH 密钥、原版的 `~/.ip-reanchor` 和自行添加的 cron 都不属于清理范围。
- 卸载遇到权限或文件系统错误时，先处理提示的问题，再用原账号重试 `gip uninstall`。清理中断时请勿直接重装。异常断电后若管理入口不可用，先核对残留目录和备份，不要强制删除。
- 卸载后一键版可以再检查一次。如果两项均已清除，下面的命令会显示“命令和目录已清除”。

```bash
hash -r
project="$HOME/google-ip"
if [ "$(id -u)" = 0 ]; then
  project=/var/lib/google-ip
  if getent passwd gip-runner >/dev/null || getent group gip-runner >/dev/null; then
    echo '仍有同名账号或组，请核对卸载提示'
  fi
fi
if command -v gip || [ -e "$project" ] || [ -L "$project" ]; then
  echo '仍有命令或目录，请查看卸载提示'
else
  echo '命令和目录已清除'
fi
```

## 进阶用法

<details>
<summary>跳过菜单，直接输入命令</summary>

每行都是独立操作。后台运行时先停止再更改设置或手动探测。

```bash
gip exits
gip probe
gip probe --expect-country US --ipv4
gip report
gip probe --region US-Los_Angeles --ipv4
gip probe --lat 34.0522 --lon -118.2437 --gl US
gip run --region US-Los_Angeles --dry-run --actions 1
gip probe --region US-Los_Angeles --browser --allow-location
gip start
gip start --region US-Los_Angeles --interval-minutes 30 --jitter-seconds 90
gip start 7 --auto-location
gip status
gip logs
gip history
gip stop
```

增强版 `--dry-run` 完全离线，需指定城市或坐标。浏览器使用系统路由，不能使用 `--bind`。可用轻量模式单独指定 `--ipv4`、`--ipv6` 或 `--bind`。每个出口和定位国家每 24 小时最多完成一次自动浏览器检查，跳过时会显示上次及下次最早检查时间。手动浏览器探测立即执行。连续 3 天读数稳定且符合已设置的期望时可自动降频，无固定期望时使用三路一致的读数。完整轮次完成后才更新降频时间。降频时仍核对出口。重启 VPS 或系统清理登录进程后不会自动重启任务。

</details>

<details>
<summary>保留上游功能与原版判定</summary>

[原版脚本](reanchor_upstream.py)与[上游 afd275b](https://github.com/alexliyu7352/google_ip/blob/afd275bea1f83f8bef09a9659aa3478c8a04be62/reanchor.py)逐字节相同。地区表、种子词和依赖锁保持原样。通过 `upstream` 使用原有 `regions`、`fingerprint`、`probe`、`run` 和原版命令行选项，也可用 `upstream start` 启动。上游脚本保留内部 0–180 秒的错峰等待，外层允许更改基础间隔，不再额外添加随机等待。注意原版 `--dry-run` 仍可能联网。

```bash
gip upstream regions
gip upstream probe --region US-Los_Angeles --ipv4
gip upstream history
```

默认增强版改了探针判据、出口检查、跳转和 Cookie 隔离方式。原版依赖 HTTP 跳转，没跳转可能默认记 US，Cookie 也可能跨主机复用。两版记录分别存入 `.google-ip-vps/state/` 和 `.google-ip-vps/upstream/`，不混用旧 Cookie 或连续达标记录。共用启停锁和卸载入口。见[上游对照说明与数据许可](README.upstream.md)。

</details>

<details>
<summary>如何复核安装和清理</summary>

运行 `python3 -I -B -m unittest discover -s tests -v` 进行本地离线单测。手动触发的 [Linux 验收](.github/workflows/vps-smoke.yml)还会用 curl 下载并核对同一提交的公开安装脚本，在临时家目录中安装，验证当前终端与子 Shell 能找到 `gip`，核对本机 UA，用本地模拟页面验证定位，在沙箱浏览器运行时卸载并复查命令、进程和目录。root 路径另用无 sudo 的精简 Ubuntu 容器检查账号冲突、中断恢复和卸载，再用 GitHub 托管运行器的公网出口验证联网诊断和实际沙箱浏览器。模拟定位与浏览器出口测试使用可控响应。验收针对当前 main 提交，分支更新后请重新触发。测试不向 Google 发起真实搜索。

</details>
