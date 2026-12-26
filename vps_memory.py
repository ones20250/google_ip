"""Unprivileged Linux memory guard for the optional HTTP-only two-family job."""
from pathlib import Path
import sys

MIB = 1024 * 1024
RESERVE_MIB = 192
# A manual render must leave room for the scheduler and other services.
BROWSER_START_MIB = 512
MAX_WORKER_BYTES = 384 * MIB


def _value(path):
    try:
        raw = path.read_text(encoding="ascii").strip()
        if raw.isdecimal():
            return int(raw)
    except (OSError, ValueError):
        pass
    return None


def available_mib(proc=Path("/proc"), groups=Path("/sys/fs/cgroup")):
    """Use the lowest visible estimate, including finite v2 ancestor limits."""
    estimates = []
    try:
        for line in (proc / "meminfo").read_text(encoding="ascii").splitlines():
            fields = line.split()
            if len(fields) == 3 and fields[0] == "MemAvailable:" and fields[2] == "kB":
                if fields[1].isdecimal():
                    estimates.append(int(fields[1]) * 1024)
                break
    except (OSError, ValueError):
        pass
    group = groups
    try:
        for line in (proc / "self/cgroup").read_text(encoding="utf-8").splitlines():
            if line.startswith("0::/"):
                parts = Path(line[3:]).parts[1:]
                if ".." not in parts and len(parts) < 128:
                    group = groups.joinpath(*parts)
                break
    except (OSError, ValueError):
        pass
    while True:
        ceiling = _value(group / "memory.max")
        if ceiling is not None:
            used = _value(group / "memory.current")
            if used is None:
                return None
            estimates.append(max(0, ceiling - used))
        if group == groups:
            break
        group = group.parent
    return min(estimates) // MIB if estimates else None


def limit_worker():
    """Lower the soft address-space limit for this child only. Keep tighter limits."""
    if sys.platform != "linux":
        return
    import resource
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    if soft == resource.RLIM_INFINITY or soft > MAX_WORKER_BYTES:
        target = MAX_WORKER_BYTES if hard == resource.RLIM_INFINITY else min(hard, MAX_WORKER_BYTES)
        resource.setrlimit(resource.RLIMIT_AS, (target, hard))


def search_room(*, browser=False):
    """Check headroom without writing a background health record."""
    minimum = BROWSER_START_MIB if browser else RESERVE_MIB
    room = available_mib()
    if room is None or room < minimum:
        detail = "无法确认可用内存" if room is None else f"可用内存低于 {minimum} MiB"
        print(f"{detail}，已取消剩余的独立检查，后台计划不变。", flush=True)
        return False
    return True
