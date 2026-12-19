"""Contain a single Linux worker tree, including descendants that call setsid()."""

from contextlib import contextmanager
import ctypes
import errno
import os
from pathlib import Path
import signal
import sys
import time


_PR_SET_CHILD_SUBREAPER = 36
_PR_GET_CHILD_SUBREAPER = 37


def _prctl(option, arg):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(option, arg, 0, 0, 0) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _children():
    # procfs can omit children while others are exiting. Only waitpid can prove
    # that there are none left. Never take a PID from the trial's state files.
    try:
        return [int(pid) for pid in Path("/proc/thread-self/children").read_text().split()]
    except (OSError, ValueError):
        return []


def _signal_child(pid, sig):
    # Pin the process and verify parentage on that same handle before signalling.
    # Unsupported kernels or restricted procfs leave us waiting with the lock held.
    try:
        fd = os.pidfd_open(pid)
        try:
            if os.waitid(os.P_PIDFD, fd, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None:
                return False
            signal.pidfd_send_signal(fd, sig)
            return True
        finally:
            os.close(fd)
    except (OSError, AttributeError):
        return False


def _drain():
    started = None
    kill_at = {}
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid:
            kill_at.pop(pid, None)
            continue

        now = time.monotonic()
        if started is None:
            started = now
        if now - started >= 0.25:
            for child in _children():
                if child not in kill_at:
                    if _signal_child(child, signal.SIGTERM):
                        # Give newly adopted grandchildren their own TERM window.
                        kill_at[child] = max(started + 1.25, now + 0.25)
                elif now >= kill_at[child] and _signal_child(child, signal.SIGKILL):
                    kill_at[child] = float("inf")
        time.sleep(0.05)


@contextmanager
def child_guard():
    """Use only in a dedicated, single-threaded CLI or supervisor, inside its lock."""
    if sys.platform != "linux":
        yield
        return
    try:
        os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except ChildProcessError:
        pass
    else:
        raise OSError(errno.EBUSY, "当前进程已有子进程，拒绝接管")

    previous = ctypes.c_int()
    _prctl(_PR_GET_CHILD_SUBREAPER, ctypes.byref(previous))
    _prctl(_PR_SET_CHILD_SUBREAPER, 1)
    try:
        yield
    finally:
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM, signal.SIGHUP})
        try:
            _drain()
            _prctl(_PR_SET_CHILD_SUBREAPER, previous.value)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
