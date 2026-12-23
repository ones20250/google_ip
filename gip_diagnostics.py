"""Local, allow-listed output. Never read raw logs or print the contents of a plan."""
from collections import Counter, deque
from datetime import datetime, timezone, timedelta

import gip_history as history
import gip_compat
import gip_windows


TURNS = "dual_turns.jsonl"
PHASES = ("完成", "部分完成", "降频跳过", "资源等待", "线路未通", "跳转暂缓", "失败", "已停止", "未取得结果")
CHECKS = {"primary": "首查正常", "retry": "原站重试恢复", "backup": "备用恢复",
          "unreachable": "首查未通", "rejected": "未通过核验"}
ERRORS = {"dns": "解析失败", "connect": "连接失败", "timeout": "超时"}


def record(state, family):
    # Called only by the single supervisor after the worker exits or a scheduled skip.
    # Even when the worker never reached the region probes the turn still matters.
    try:
        item = history.read_health(state).get("dual", {}).get(family, {})
        phase = item.get("phase")
        row = {"ts": history.now(), "family": family,
               "phase": phase if phase in PHASES else "未取得结果"}
        for key, allowed in (("exit_check", CHECKS), ("exit_error", ERRORS)):
            if item.get(key) in allowed:
                row[key] = item[key]
        history._append(state / TURNS, row, 1024 * 1024)
    except OSError:
        # Never turn a diagnostic I/O failure into loss of a scheduled job.
        return


def turns(state, now, *, redacted=False):
    windows = {h: {v: Counter() for v in ("4", "6")} for h in (24, 72, 168)}
    recent = deque(maxlen=12)
    invalid = 0
    for row, stamp in history._records(state, TURNS):
        family, phase = row.get("family"), row.get("phase")
        method, error = row.get("exit_check"), row.get("exit_error")
        if (stamp is None or family not in ("4", "6") or phase not in PHASES
                or method not in (None, *CHECKS) or error not in (None, *ERRORS)):
            invalid += 1
            continue
        if stamp > now or stamp < now - timedelta(days=7):
            continue
        for hours, by_family in windows.items():
            if stamp < now - timedelta(hours=hours):
                continue
            counts = by_family[family]
            counts["total"] += 1
            counts[phase] += 1
            if method:
                counts[method] += 1
            if error:
                counts[error] += 1
        if not redacted and (phase not in ("完成", "部分完成") or error):
            recent.append((stamp, family, phase, method, error))
    print("双栈调度记录（全部双栈任务，按轮次结束时间计算，包含跳过和等待）")
    if invalid:
        print("已忽略无法解析的调度记录", invalid)
    if not any(windows[168].values()):
        print("近 7 天暂无新版调度记录。旧版未记录的跳过原因无法追溯。")
        return
    print("仅统计升级后已写入的轮次。运行中和断电前未写入的轮次不计，窗口不可相加。")
    for h, routes in windows.items():
        label = "7 天" if h == 168 else f"{h} 小时"
        for v, c in routes.items():
            normal = c["完成"] + c["部分完成"]
            other = c["失败"] + c["未取得结果"] + c["已停止"]
            print(f"IPv{v} {label} 共 {c['total']} 轮  完成或部分完成 {normal}  首查未通 {c['线路未通']}"
                  f"  跳转暂缓 {c['跳转暂缓']}  资源等待 {c['资源等待']}  降频跳过 {c['降频跳过']}  失败或中断 {other}")
            if any(c[k] for k in (*ERRORS, "retry", "backup", "rejected", "unreachable")):
                print(f"  首次异常 解析 {c['dns']}  连接 {c['connect']}  超时 {c['timeout']}"
                      f"  原站重试恢复 {c['retry']}  备用恢复 {c['backup']}  未通过核验 {c['rejected']}")
    if recent:
        print("最近跳过、异常和重试（UTC）")
        for stamp, family, phase, method, error in recent:
            print(f"  {stamp:%m-%d %H:%M:%S} IPv{family}", phase,
                  ERRORS.get(error, ""), CHECKS.get(method, ""))


def _latest(label, item, idle):
    if not isinstance(item, dict):
        return
    phase = item.get("phase")
    if phase not in ("开始", *PHASES):
        return
    if idle and phase in ("开始", "资源等待"):
        phase = "未完成"
    parts = [label, phase]
    for field, text in (("failures", "连续失败"), ("partials", "连续部分完成")):
        n = item.get(field)
        if type(n) is int and 0 <= n <= 1_000_000:
            parts.append(f"{text} {n}")
    for field, allowed in (("exit_check", CHECKS), ("exit_error", ERRORS)):
        value = item.get(field)
        if isinstance(value, str) and value in allowed:
            parts.append(allowed[value])
    print("  ".join(parts))


def diagnose(state, *, idle, halted, stopping):
    now = datetime.now(timezone.utc)
    status = ("已保护停止" if halted else "未运行") if idle else ("正在停止" if stopping else "运行中")
    print("=== gip 脱敏诊断（本地离线）===")
    print("后台", status, "｜ 下列统计可能包含历史任务，不含原始日志和位置参数。")
    gip_compat.describe(state)
    info = history.read_health(state)
    if "dual" in info:
        for v in ("4", "6"):
            _latest("IPv" + v, info["dual"].get(v), idle)
    else:
        _latest("增强版最近状态", info, idle)
    turns(state, now, redacted=True)
    print("地区与请求按各线路最近的出口和配置分组，与调度统计的范围不同。")
    gip_windows.show(state, now=now, redacted=True)
    print("若首页和搜索均跳香港，只说明两种请求的去向一致，不能确定 IP 所属地区。")
    print("=== 脱敏诊断结束 ===")
