"""Local, allow-listed output. Never read raw logs or print the contents of a plan."""
from collections import Counter, deque
from datetime import datetime, timezone, timedelta

import gip_history as history
import gip_compat
import gip_windows
import gip_observations
import identity_state


TURNS = "dual_turns.jsonl"
PHASES = ("完成", "部分完成", "降频跳过", "资源等待", "线路未通", "跳转暂缓", "失败", "已停止", "未取得结果")
CHECKS = {"primary": "首查正常", "retry": "原站重试恢复", "backup": "备用恢复",
          "unreachable": "首查未通", "rejected": "未通过核验"}
ERRORS = {"dns": "解析失败", "connect": "连接失败", "timeout": "超时"}


def _attempt(item):
    try:
        stamp = datetime.fromisoformat(item.get("attempt", ""))
        if stamp.tzinfo is not None:
            return stamp.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def _count(value):
    return value if type(value) is int and 0 < value <= 1_000_000 else 0


def record(state, family, *, previous=0, recovered=False, first=False):
    # Only the supervisor or the serialized boot recovery can close a turn.
    try:
        item = history.read_health(state).get("dual", {}).get(family, {})
        phase = item.get("phase")
        row = {"ts": history.now(), "family": family,
               "phase": phase if phase in PHASES else "未取得结果"}
        if first:
            row["first"] = True
        if recovered:
            row["boot_interruption"] = True
            start = _attempt(item)
            if start:
                row["attempt"] = start.isoformat(timespec="seconds")
        if _count(previous) and phase in ("完成", "降频跳过", "线路未通", "失败", "已停止", "未取得结果"):
            row["reset_from"] = previous
        for key, allowed in (("exit_check", CHECKS), ("exit_error", ERRORS)):
            if item.get(key) in allowed:
                row[key] = item[key]
        history._append(state / TURNS, row, 1024 * 1024)
    except OSError:
        # Never turn a diagnostic I/O failure into loss of a scheduled job.
        return


def recover_turn(state, family, prior):
    """Close one interrupted turn without replaying it or creating region evidence."""
    phase = prior.get("phase")
    if phase == "开始":
        history.health(state, "未取得结果", reason="上次开机期间本轮中断", family=family)
    elif phase not in ("已停止", "未取得结果"):
        return
    # SIGTERM can leave a terminal health state before the supervisor appends
    # its row. A repeated recovery must not count a previously recorded stop.
    start = _attempt(prior)
    if start:
        try:
            for row, stamp in history._records(state, TURNS):
                if (row.get("family") == family and row.get("phase") in ("已停止", "未取得结果")
                        and stamp and (_attempt(row) == start or ("attempt" not in row and stamp >= start))):
                    return
        except OSError:
            return  # Diagnostics must never prevent the other family resuming.
    elif phase != "开始":
        return  # Legacy state without an attempt cannot identify an unrecorded stop.
    record(state, family, previous=prior.get("partials"), recovered=True)


def turns(state, now, *, redacted=False):
    windows = {h: {v: Counter() for v in ("4", "6")} for h in (24, 72, 168)}
    recent = deque(maxlen=12)
    resets, gaps = {}, {}
    previous = None
    invalid = 0
    for row, stamp in history._records(state, TURNS):
        family, phase = row.get("family"), row.get("phase")
        method, error = row.get("exit_check"), row.get("exit_error")
        if (stamp is None or family not in ("4", "6") or phase not in PHASES
                or method not in (None, *CHECKS) or error not in (None, *ERRORS)):
            invalid += 1
            previous = None
            continue
        if stamp > now or stamp < now - timedelta(days=7):
            previous = None
            continue
        interrupted = phase in ("已停止", "未取得结果") and row.get("boot_interruption") is True
        reset = _count(row.get("reset_from"))
        if interrupted or (reset and phase not in ("部分完成", "资源等待", "跳转暂缓")):
            resets[family] = (stamp, phase, reset, interrupted, _attempt(row))
        # Older versions could lose the in-flight turn at reboot. An adjacent
        # pair is a clue only. Never add a synthetic turn or assume a failure.
        if phase in ("完成", "部分完成"):
            if previous and previous[0] == family and previous[1] < stamp and row.get("first") is not True:
                gaps[family] = (previous[1], stamp)
            previous = (family, stamp)
        else:
            previous = None
        for hours, by_family in windows.items():
            if stamp < now - timedelta(hours=hours):
                continue
            counts = by_family[family]
            counts["total"] += 1
            counts[phase] += 1
            if interrupted:
                counts["boot_interruption"] += 1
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
    print("只统计已写入的轮次。开机发现的中断按恢复时间计，未写入的旧记录不补算，窗口不可相加。")
    for h, routes in windows.items():
        label = "7 天" if h == 168 else f"{h} 小时"
        for v, c in routes.items():
            normal = c["完成"] + c["部分完成"]
            other = c["失败"] + c["未取得结果"] + c["已停止"]
            print(f"IPv{v} {label} 共 {c['total']} 轮  完成或部分完成 {normal}  首查未通 {c['线路未通']}"
                  f"  跳转暂缓 {c['跳转暂缓']}  资源等待 {c['资源等待']}  降频跳过 {c['降频跳过']}  失败或中断 {other}"
                  + (f"（其中开机发现中断 {c['boot_interruption']}）" if c["boot_interruption"] else ""))
            if any(c[k] for k in (*ERRORS, "retry", "backup", "rejected", "unreachable")):
                print(f"  首次异常 解析 {c['dns']}  连接 {c['connect']}  超时 {c['timeout']}"
                      f"  原站重试恢复 {c['retry']}  备用恢复 {c['backup']}  未通过核验 {c['rejected']}")
    for family, (stamp, phase, reset, interrupted, attempt) in sorted(resets.items()):
        when = "" if redacted else f" {stamp:%m-%d %H:%M:%S} UTC"
        label = "开机恢复发现上轮中断" if interrupted else phase
        detail = f"连续部分完成计数重置{when}，{label}，此前连续部分完成 {reset} 轮" if reset else label + when
        if interrupted and attempt and not redacted:
            detail += f"，原轮开始 {attempt:%m-%d %H:%M:%S} UTC"
        print(f"IPv{family} 近 7 天最近一次{detail}。")
    for family, (start, end) in sorted(gaps.items()):
        other = "6" if family == "4" else "4"
        when = "" if redacted else f"（{start:%m-%d %H:%M:%S} 至 {end:%m-%d %H:%M:%S} UTC）"
        print(f"近 7 天有相邻两条 IPv{family} 完成或部分完成记录{when}，中间没有 IPv{other} 调度记录。"
              "可能跨任务或有旧版记录缺口，未计作失败。")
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


def _series_for(state, family, health, row, stamp):
    """Select only the most recent observed dual route, never a previous plan's first sample."""
    mode, target = row.get("location_source"), row.get("expected_country")
    region, exit_id = row.get("region"), row.get("exit_id")
    if (mode not in ("ip", "city", "manual") or "expected_country" not in row
            or target != row.get("target") or (target is not None and history._country(target) == "-")
            or not all(isinstance(field, str) and field for field in (region, exit_id))):
        return None
    # Health times have second precision. An unfinished turn can still show
    # the last completed observation, unless the active exit has changed.
    start = _attempt(health)
    if health.get("phase") in ("完成", "部分完成") and start and stamp < start:
        return None
    identity = identity_state.read(state, family)
    if identity and (identity["exit_id"] != exit_id or identity.get("expected_country") != target
                     or identity["mode"] != ("preset" if mode == "city" else mode)):
        return None
    return history.MaintenanceStreak(region, target, family, exit_id, "dual", automatic=mode == "ip")


def _unmet(row):
    """Describe only fixed labels. Never interpolate a saved country, source or error."""
    verdict = row.get("verdict")
    if verdict == "BLOCKED":
        return "访问受限"
    if verdict == "CONFLICT":
        return "地区证据冲突"
    signals = row.get("signals")
    target = row.get("expected_country")
    problems = []
    for key, field, label in (("google", "jump", "Google"), ("yt_premium", "yt_premium", "YouTube Premium"),
                              ("yt_music", "yt_music", "YouTube Music")):
        signal = signals.get(key) if isinstance(signals, dict) else None
        source = signal.get("source") if isinstance(signal, dict) else None
        if source == "blocked":
            problems.append(label + " 访问受限")
        elif key == "yt_music" and gip_observations.music_scope(row) == "ambiguous":
            problems.append(label + " 不可用提示范围不明")
        elif source == "unsupported":
            old = key == "yt_music" and not gip_observations.music_scope(row)
            problems.append(label + " 地区不可用" + ("（旧版提示，范围未核实）" if old else ""))
        elif source == "redirect":
            problems.append(label + " 跳转未取得国家")
        elif history._country(row.get(field)) == "-":
            problems.append(label + " 地区未知")
        elif target and row[field] != target:
            problems.append(label + " 与期望不符")
    return "、".join(problems) or "三路读数不一致或证据无效"


def _progress_line(family, streak, row, now, missing):
    if streak is None:
        print(f"IPv{family}  连续达标 —  剩余 —  进度 —")
        print("  说明  " + missing)
        return
    span = history.MAINTAIN_SPAN
    elapsed = timedelta(0)
    ready = False
    count, first, last = streak.result(now)
    if streak.broken:
        reason = "历史记录不完整，等待新样本"
    elif streak.last is None:
        reason = "暂无可核对的样本"
    elif streak.last > now:
        reason = "样本时间晚于当前时间，请核对系统时钟"
    elif now - streak.last > history.MAX_GAP:
        reason = "最新样本已超过 12 小时"
    elif not count:
        reason = _unmet(row)
    else:
        elapsed = last - first
        ready = history.maintenance_ready(count, first, last)
        if ready:
            reason = "已满足保养条件，下次调度按最新记录判断"
        elif count < history.MAINTAIN_MIN_OK_RECORDS:
            reason = f"有效样本 {count}/{history.MAINTAIN_MIN_OK_RECORDS} 条，需继续观测"
        else:
            reason = "连续达标时长不足 72 小时"
    # The clock between observations never earns credit. Round remaining time
    # up so a streak one second short cannot appear complete.
    minutes = elapsed // timedelta(minutes=1)
    remaining = max(0, span // timedelta(minutes=1) - minutes)
    percent = min(100 if ready else 99, elapsed * 100 // span)
    print(f"IPv{family}  连续达标 {minutes // 60} 小时 {minutes % 60:02d} 分"
          f"  剩余 {remaining // 60} 小时 {remaining % 60:02d} 分  进度 {percent}%")
    print("  " + ("" if ready else "未达标原因  ") + reason + "  ｜ " + gip_observations.comparison(row))


def _observations(state, selected):
    latest = {}
    for row, stamp in history.records(state):
        for streak in selected.values():
            streak.observe(row, stamp)
        family = row.get("ip_version")
        if stamp and row.get("route") == "dual" and family in ("4", "6") and row.get("session") != "probe":
            latest[family] = row, stamp
    return latest


def show_progress(state, routes, now):
    """Two streaming passes keep just two selectors, even across log rotation."""
    print("双栈保养模式进度（72 小时，按最近样本计算，剩余为所需达标时长）")
    observed = {f for f, item in routes.items() if item.get("evidence") or item.get("verdict")}
    selected = {}
    latest = _observations(state, selected) if observed else {}
    for family, (row, stamp) in latest.items():
        if family in observed:
            streak = _series_for(state, family, routes[family], row, stamp)
            if streak:
                selected[family] = streak
    checked = _observations(state, selected) if selected else {}
    for family in ("4", "6"):
        health = routes.get(family, {})
        missing = "本次计划尚无地区样本"
        if family in selected and checked.get(family, (None, None))[1] != latest[family][1]:
            # The worker appended a sample or rotated history between passes.
            del selected[family]
            missing = "地区记录正在更新，请稍后查看"
        elif health.get("phase") == "线路未通":
            missing = "线路未通，等待有效样本"
        elif health.get("phase") == "降频跳过":
            missing = "本轮已降频，暂无可核对的样本"
        elif family in observed:
            missing = "暂无与当前出口和定位匹配的样本"
        _progress_line(family, selected.get(family), latest.get(family, ({}, None))[0], now, missing)


def diagnose(state, *, idle, halted, stopping, dual=False):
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
    if dual and not (idle or halted or stopping):
        show_progress(state, info.get("dual", {}), now)
    turns(state, now, redacted=True)
    print("地区与请求按各线路最近的出口和配置分组，与调度统计的范围不同。")
    gip_windows.show(state, now=now, redacted=True)
    print("若首页和搜索均跳香港，只说明两种请求的去向一致，不能确定 IP 所属地区。")
    print("=== 脱敏诊断结束 ===")
