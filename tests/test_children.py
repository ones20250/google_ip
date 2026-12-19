"""Run each guard in an isolated interpreter. No network or browser is involved."""

import ctypes
import errno
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import unittest
from unittest.mock import Mock, call


def _mock_lifecycle(guard):
    # Simulate a stale enumeration entry, then another generation of adopted
    # children after the first process is killed. No real signals are sent.
    guard.sys = Mock(platform="linux")
    guard.os = Mock(P_ALL=0, P_PIDFD=3, WEXITED=4, WNOHANG=1, WNOWAIT=8)
    guard.signal = Mock(SIGTERM=15, SIGKILL=9)
    guard._prctl = Mock()
    guard.time = Mock()
    guard.time.monotonic.side_effect = [0, 0.25, 1.25, 1.30, 1.55]
    guard._children = Mock(side_effect=[[10, 11], [10], [12], [12]])
    guard.os.waitpid.side_effect = [(0, 0)] * 3 + [(10, 0), (0, 0), (0, 0),
                                                 (12, 0), ChildProcessError()]
    guard.os.pidfd_open.side_effect = lambda pid: pid + 100

    def waitid(kind, descriptor, flags):
        if kind == guard.os.P_ALL or descriptor == 111:
            raise ChildProcessError
        assert kind == guard.os.P_PIDFD

    guard.os.waitid.side_effect = waitid
    with guard.child_guard():
        pass
    assert guard.signal.pidfd_send_signal.call_args_list == [
        call(110, 15), call(110, 9), call(112, 15), call(112, 9)]
    assert guard.os.close.call_args_list == [call(110), call(111), call(110), call(112), call(112)]


def _subreaper(guard):
    value = ctypes.c_int()
    guard._prctl(guard._PR_GET_CHILD_SUBREAPER, ctypes.byref(value))
    return value.value


def _assert_reaped():
    try:
        os.waitpid(-1, os.WNOHANG)
    except ChildProcessError:
        return
    raise AssertionError("a child process was left running or unreaped")


def _detached_tree(guard):
    before = _subreaper(guard)
    read, write = os.pipe()
    try:
        with guard.child_guard():
            assert _subreaper(guard) == 1
            worker = os.fork()
            if worker == 0:
                try:
                    os.close(read)
                    if os.fork() == 0:
                        os.setsid()
                        signal.signal(signal.SIGTERM, signal.SIG_IGN)
                        if os.fork() == 0:
                            os.setsid()

                            def exit_on_term(*_):
                                os.write(write, b"T")
                                os._exit(0)

                            signal.signal(signal.SIGTERM, exit_on_term)
                            os.write(write, b"R")
                        time.sleep(8)
                finally:
                    os._exit(0)
            os.close(write)
            assert os.read(read, 1) == b"R"
            os.waitpid(worker, 0)
            started = time.monotonic()
            raise SystemExit(143)
    except SystemExit as exc:
        assert exc.code == 143
    assert time.monotonic() - started < 3
    os.set_blocking(read, False)
    assert os.read(read, 1) == b"T"
    assert os.read(read, 1) == b""
    os.close(read)
    _assert_reaped()
    assert _subreaper(guard) == before


def _natural_exit(guard):
    read, write = os.pipe()
    with guard.child_guard():
        if os.fork() == 0:
            time.sleep(0.02)
            os.write(write, b"done")
            os._exit(0)
        os.close(write)
    os.set_blocking(read, False)
    assert os.read(read, 4) == b"done"
    os.close(read)
    _assert_reaped()


def _preexisting_child(guard):
    read, write = os.pipe()
    child = os.fork()
    if child == 0:
        os.close(write)
        os._exit(0 if os.read(read, 1) == b"X" else 1)
    os.close(read)
    try:
        with guard.child_guard():
            raise AssertionError("guard accepted an unrelated child")
    except OSError as exc:
        assert exc.errno == errno.EBUSY
    finally:
        os.write(write, b"X")
        os.close(write)
        assert os.waitpid(child, 0) == (child, 0)


class ChildGuardTest(unittest.TestCase):
    def run_case(self, case):
        proc = subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).resolve()),
                               "--child-case", case], capture_output=True, text=True, timeout=12)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_escalation_and_pidfd_parent_check(self):
        self.run_case("mock")

    @unittest.skipUnless(sys.platform == "linux", "requires Linux subreaper support")
    def test_reaps_multilevel_detached_children_on_exception(self):
        self.run_case("tree")

    @unittest.skipUnless(sys.platform == "linux", "requires Linux subreaper support")
    def test_graceful_exit(self):
        self.run_case("natural")

    @unittest.skipUnless(sys.platform == "linux", "requires Linux subreaper support")
    def test_does_not_claim_preexisting_children(self):
        self.run_case("unrelated")


if __name__ == "__main__" and sys.argv[1:2] == ["--child-case"]:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import vps_children

    cases = {"mock": _mock_lifecycle, "tree": _detached_tree,
             "natural": _natural_exit, "unrelated": _preexisting_child}
    cases[sys.argv[2]](vps_children)
