# Google IP 地区试用版 · Linux VPS

这个私有副本基于 [alexliyu7352/google_ip 的 afd275b 版本](https://github.com/alexliyu7352/google_ip/tree/afd275bea1f83f8bef09a9659aa3478c8a04be62)，用于核对 VPS 出口被 Google 错判为中国大陆的情况，保留上游请求功能并为它增加试跑时限。原版已能指定 IPv4 或 IPv6、请求带坐标的地图网址并做三路 HTTP 探测。新版补充双栈实测、同一出口的历史记录、可选的 Chromium 页脚检查和临时定位授权。

**试跑不能保证 Google 更新 IP 归属。** 发现实际归属有误，优先[向 Google 报告 IP 地区错误](https://support.google.com/websearch/workflow/9308722?hl=zh-Hans)。Google 将未经明确许可的自动搜索列为[违规机器流量](https://developers.google.com/search/docs/essentials/spam-policies?hl=zh-cn#machine-generated-traffic)，可能触发[异常流量验证](https://support.google.com/websearch/answer/86640?hl=zh-Hans)，也可能影响同出口的其他用户。带 `--browser` 的探测会提交一次自动搜索，试跑也会发送自动请求。请确认使用权限后再运行。

## 安装

使用 Linux 普通用户、Bash、CPython 3.10+ 和 venv。建议 Debian 12 或 Ubuntu 22.04/24.04，使用 glibc 的 x86_64 或 aarch64。系统缺少 `python3-venv`、浏览器共享库或 Chromium 沙箱支持时，安装会报告错误。脚本不改内核设置，不自动安装系统包。请参阅 [Playwright 的浏览器与依赖说明](https://playwright.dev/python/docs/browsers)。

如果已有旧版后台任务，先在旧目录执行 `bash vps.sh stop`。将 `google_ip-vps-v2.tar.gz` 上传至 VPS 家目录，在没有同名目录的位置解包。已配置私有仓库 SSH 读取权限也可直接克隆代码并进入仓库目录。

```bash
mkdir -m 700 google_ip-v2 && tar -xzf google_ip-vps-v2.tar.gz -C google_ip-v2 --strip-components=1
cd google_ip-v2
bash vps.sh install --browser
bash vps.sh regions
bash vps.sh exits
```

- 仅需轻量版时执行 `bash vps.sh install`，后续省略 `--browser` 和 `--allow-location`。安装命令不会启动试跑。浏览器检查要求普通用户和可用的 Chromium 沙箱。若浏览器安装失败，可继续用已通过检查的轻量版。
- 安装脚本核对 Python 预编译包的 SHA-256。浏览器版还会通过 Playwright 下载配套的 Chromium Headless Shell，使用空白浏览器检查能否启动。浏览器程序由 Playwright 分发，未包含在源码压缩包或 Python 哈希列表中。
- `exits` 并行访问 ipify 的三个端点，分别显示 IPv4、IPv6 和默认出口。仅单栈可用时，另一栈显示“未测通”。地址可能因目标域名、代理或分流而变化，ipify 只能反映访问该服务时的出口。
- `bash vps.sh run --region JP-Tokyo --dry-run --actions 1` 仅用本地数据预览一轮，写入预览日志，不发网络请求。

## 先记录基线

以下以东京为例，请换成 VPS 实际所在的地区。为避免在错误的出口试跑，建议将 `--expect-ip` 设为刚查到的完整公网地址。只填目标地区不会锁定出口。自定义位置可用成对的 `--lat`、`--lon` 代替 `--region`，可同时指定 `--gl` 和 `--hl`。勿填个人住址。

```bash
bash vps.sh probe --region JP-Tokyo --browser
bash vps.sh history
```

- `probe` 读取 Google 首页、YouTube Premium、YouTube Music 的地区信息。不会为这些探针强制指定目标国家，也不带试跑 Cookie。若要分开核实两栈，可分别用 `bash vps.sh probe --region JP-Tokyo --ipv4` 和 `bash vps.sh probe --region JP-Tokyo --ipv6`。
- `--ipv4`、`--ipv6`、`--bind` 只控制 HTTP 客户端。Chromium 使用系统路由，不能与 `--bind` 一起用。浏览器先核对完整出口，不一致时不会继续浏览器搜索。此时可分别使用轻量探针核对两条线路。
- `--browser` 启用独立、未登录的 Chromium。先滚动到搜索页脚，按[Google 对位置来源的说明](https://support.google.com/websearch/answer/179386?hl=zh-Hans)区别 IP、设备和过往活动。只有明确来自 IP 且能识别国家的页脚才会补充 Google 地区判断。页面结构或文字无法识别时保留未知。
- `--allow-location` 必须与 `--browser` 一起使用。完成页脚检查后，即使未找到页脚，也可进入 Google 地图。只有识别到唯一可用的“我的位置”按钮时，才对临时上下文中的 `https://www.google.com` 授予定位权限并点击一次。此次授权可能让 Google 获得实际设备位置。程序不注入目标坐标、不导入个人浏览器数据、不点击搜索结果或广告。原版 HTTP 地图请求仍会带目标区域坐标。
- 日志中的 `permission=granted` 只说明已授权，`location=clicked` 只说明已点击，`reading=available` 只说明浏览器能获得位置。VPS 没有可用位置服务时读数可能为 `unavailable` 或 `timeout`。这些字段都不决定 IP 归属。检查结束关闭临时浏览器。

## 限时试跑和查看结果

```bash
bash vps.sh start 7 --region JP-Tokyo --browser --allow-location
bash vps.sh status
bash vps.sh logs
bash vps.sh history
bash vps.sh stop
```

`7` 为试跑天数，正整数，到期自动停止并保留数据。后台按上游每 20 分钟一轮的节奏唤醒，首轮可能等待 0–180 秒，超时跳过错过的轮次。每个出口和目标国家每 24 小时最多完成一次自动浏览器检查，手动 `probe --browser` 立即执行。其余轮次仍有 HTTP 请求。确认同一出口、协议族、地区和目标国家有连续 3 天的 OK 记录后可自动降频。

出口未测通、与登记 IP 不符、浏览器核对失败、检测到验证码或限流等情况会触发保护停止。用 `logs` 排查原因。未解析出地区、找不到地图按钮、定位不可用等情况保留相应记录。后台运行时，先 `stop` 再单独探测或更改参数。重启 VPS 或系统清理登录进程后不会自启，重复 `start` 会重新计时。无需另配 cron 或 systemd。

`history` 显示最近 20 条记录，按 `exit_id`、`ip_version` 和 `target` 对照。兼容旧日志的 `jump` 字段现存放 Google 地区代码，移除了原版“无跳转即 US”的假设。详见 `signals` 和 `browser`。判定只描述当前观察，不能证明试跑有效或所有 Google 产品已恢复。

| 判定 | 含义 |
| --- | --- |
| OK | 三路国家代码一致且匹配目标，未发现矛盾或浏览器核验错误 |
| CONFLICT | 探针之间或探针内部的地区证据不一致 |
| PARTIAL / UNKNOWN | 证据不足、核验失败或完全没有可用地区 |
| CN_LOCKED | 目标非 CN，至少两路一致指向 CN 且没有相反读数 |
| DRIFT | 三路一致指向另一个非目标地区，未命中 CN_LOCKED |
| BLOCKED | 检测到访问受限，停止本次试跑 |

## 卸载

需要保留数据时，先 `bash vps.sh stop`，再下载 `.google-ip-vps/state/probe_history.jsonl`。若不需备份，可直接执行以下命令。

```bash
bash vps.sh uninstall
```

脚本会通知后台退出、等待运行锁释放，再清理本副本的 `.google-ip-vps/`，包括虚拟环境、浏览器程序与临时目录、试跑 Cookie、缓存、日志和历史。无法确认归属或进程仍在运行时会拒绝删除。可重复卸载。源码和上传的压缩包保留，按需自行删除。系统软件、其他副本、原版的 `~/.ip-reanchor` 以及手工创建的 cron 不受影响。

## 隐私与离线验证

- 运行目录默认仅当前用户可访问。HTTP Cookie 按出口和主机隔离。历史记录保留出口地址的截短哈希，不能视为匿名数据。日志可能含查询词、模拟地图坐标或自定义坐标。不要公开日志或导入个人 Cookie。
- `python3 -I -B -m unittest discover -s tests -v` 运行离线单测。手动 GitHub Actions 另做依赖下载、沙箱浏览器启动、模拟页脚与地图、模拟进程启停以及重复卸载。测试拦截浏览器页面请求，不执行真实 Google 搜索。
- [上游说明和数据来源](README.upstream.md)保留用于追溯。地区配置与种子词来自 IP-Sentinel，保留其 AGPL-3.0 来源说明。
