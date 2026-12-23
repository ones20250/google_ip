"""No external requests. The optional mode has one clock, one lock and two route states."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import random
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import gip_history as history
    import identity_state
    import reanchor
    import vps
    import vps_memory as memory


class DualTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        self.halted = self.root / "halted"
        self.stop = self.root / "stop"
        stack.enter_context(patch.multiple(vps, HALTED=self.halted, STOP=self.stop, STATE=self.root))
        stack.enter_context(patch.dict(os.environ, {}, clear=True))

    def test_opt_in_and_reject_ambiguous_plans(self):
        options = ["--expect-country", "US", "--dual-stack"]
        self.assertEqual(vps.schedule(["2", *options]), (2, options, 20, 180))
        for extra in (["--ipv4"], ["--ipv6"], ["--ip-version", "4"], ["--bind", "eth0"],
                      ["--browser"], ["--allow-location"], ["--expect-ip", "192.0.2.8"]):
            with self.subTest(extra=extra), self.assertRaises(SystemExit), redirect_stderr(StringIO()):
                vps.schedule([*options, *extra])
        with self.assertRaises(SystemExit), redirect_stderr(StringIO()):
            vps.schedule(["--region", "US-Los_Angeles", "--dual-stack"], original=True)
        with self.assertRaises(SystemExit), redirect_stderr(StringIO()):
            vps.schedule(["--bind", "2001:db8::4", "--ipv4"])
        with patch.dict(os.environ, HTTPS_PROXY="http://example.invalid"):
            with self.assertRaises(SystemExit), redirect_stderr(StringIO()):
                vps.schedule(options)
            self.assertEqual(vps.schedule([]), (None, [], 20, 180))

    def simulate(self, responses, *, rooms=None, durations=None, dual=True, until=None, defaults=False,
                 observe=None):
        starts, states, signals = [], [], []
        clock = [0]
        def advance(seconds):
            clock[0] += seconds

        def run(args, deadline, active, original, env, on_start):
            if on_start:
                on_start()
            index = len(starts)
            starts.append((clock[0], env.get("GIP_DUAL_FAMILY"), args))
            if observe:
                observe(index, env["GIP_DUAL_FAMILY"])
            advance(durations[index] if durations else 2)
            return responses[index]

        kwargs = dict(side_effect=rooms) if rooms is not None else dict(return_value=600)
        args = ["--dual-stack", "--expect-country", "US"] if dual else []
        with patch.object(vps, "run_child", side_effect=run), patch.object(vps.time, "sleep", advance), \
                patch.object(vps.time, "monotonic", lambda: clock[0]), patch.object(memory, "available_mib", **kwargs), \
                redirect_stderr(StringIO()), patch.dict(os.environ, GIP_DUAL_FAMILY="6"):
            schedule = {} if defaults else dict(interval_minutes=1, jitter_seconds=0)
            vps.supervise(args, until or len(responses) * 60, 42, **schedule,
                          publish=states.append, on_start=lambda: signals.append("ready"))
        self.assertEqual(signals, ["ready"])
        return starts, states

    def test_one_slot_one_family_and_no_catchup(self):
        starts, states = self.simulate([0, 0, 0], durations=[95, 1, 1], until=240)
        self.assertEqual(starts, [(0, "4", ["--expect-country", "US", "--ipv4"]),
                                  (120, "6", ["--expect-country", "US", "--ipv6"]),
                                  (180, "4", ["--expect-country", "US", "--ipv4"])])
        self.assertIn("下次启动 IPv6", states[1])
        self.assertFalse(self.halted.exists())

    def test_redirect_cooldown_skips_one_turn_without_stealing_the_other_route(self):
        for affected in ("4", "6"):
            history.begin_job(self.root, True)
            other = "6" if affected == "4" else "4"
            def observe(i, family):
                if family == affected and i < 6:
                    history.health(self.root, "部分完成", family=family, verdict="PARTIAL",
                                   evidence=True, redirect_only=True)
                else:
                    history.health(self.root, "完成", family=family, verdict="OK", evidence=True)
            starts, _ = self.simulate([0] * 12, observe=observe)
            times = [t for t, family, _ in starts if family == affected]
            offset = 0 if affected == "4" else 60
            self.assertEqual(times, [offset + t for t in (0, 120, 240, 480, 600)])
            self.assertEqual([t for t, f, _ in starts if f == other], list(range(60-offset, 720, 120)))
            self.assertNotIn("redirects_only", history.read_health(self.root)["dual"][affected])
            self.assertFalse(self.halted.exists())

    def test_cooldown_does_not_mask_a_denial_or_pause_a_confirmed_country(self):
        for family in ("4", "6"):
            for _ in range(3):
                history.health(self.root, "部分完成", family=family, redirect_only=True,
                               verdict="PARTIAL" if family == "4" else "OK")
        starts, _ = self.simulate([3], until=180)
        self.assertEqual([(t, f) for t, f, _ in starts], [(60, "6")])
        self.assertIn("IPv6 运行退出码 3", self.halted.read_text(encoding="utf-8"))
        self.assertEqual(history.read_health(self.root)["dual"]["4"]["phase"], "跳转暂缓")

    def test_route_loss_and_recovery_without_immediate_fallback(self):
        starts, _ = self.simulate([75, 0, 0, 75, 0, 0])
        self.assertEqual([x[:2] for x in starts],
                         [(0, "4"), (60, "6"), (120, "4"), (180, "6"), (240, "4"), (300, "6")])
        self.assertFalse(self.halted.exists())

    def test_last_observation_survives_a_missed_turn_until_replaced(self):
        region = reanchor.load_regions()["US-Los_Angeles"]
        previous = {}

        def observe(index, family):
            self.assertEqual(identity_state.read(self.root, family), previous.get(family))
            if index in (2, 3):
                return  # No new identity was resolved.
            with patch.dict(os.environ, REANCHOR_MANAGED="1", GIP_DUAL_FAMILY=family):
                identity_state.publish(self.root, region, str(index) * 16, family)
            previous[family] = identity_state.read(self.root, family)

        self.simulate([0, 0, 75, 0, 0], observe=observe)
        self.assertEqual(identity_state.read(self.root, "4")["exit_id"], "4" * 16)
        self.assertEqual(identity_state.read(self.root, "6")["exit_id"], "1" * 16)
        self.assertEqual(identity_state.read(self.root), previous["4"])

    def test_missing_seven_samples_are_explained_by_completed_turns_across_restore(self):
        def observe(i, family):
            if codes[i] == 75:
                history.exit_check(self.root, family, "unreachable", "connect")
            else:
                history.health(self.root, "部分完成", family=family, verdict="PARTIAL", evidence=True)
        for n, missing in ((28, {4, 7, 10}), (36, {2, 4, 7, 10})):
            history.begin_job(self.root, True)
            codes = [75 if i % 2 and i // 2 + 1 in missing else 0 for i in range(n)]
            self.simulate(codes, observe=observe)
        with redirect_stdout(StringIO()) as output:
            vps.gip_diagnostics.diagnose(self.root, idle=False, halted=False, stopping=False)
        self.assertIn("IPv4 24 小时 共 32 轮  完成或部分完成 32  首查未通 0", output.getvalue())
        self.assertIn("IPv6 24 小时 共 32 轮  完成或部分完成 25  首查未通 7", output.getvalue())
        self.assertIn("连接 7", output.getvalue())
        self.assertNotIn("192.0.2.", output.getvalue())

    def test_full_virtual_day_with_either_family_unavailable(self):
        for pair in ((75, 0), (0, 75)):
            with self.subTest(pair=pair), patch.object(vps.random, "randint", random.Random(42).randint):
                starts, _ = self.simulate(pair * 40, until=86400, defaults=True)
                self.assertFalse(self.halted.exists())
                self.assertTrue(63 <= len(starts) <= 72)
                self.assertEqual([slot[1] for slot in starts], [("4", "6")[i % 2] for i in range(len(starts))])
                self.assertTrue(all(1200 <= b[0] - a[0] <= 1380 for a, b in zip(starts, starts[1:])))
                self.assertLess(starts[-1][0], 86400)
                self.assertGreaterEqual(starts[-1][0] + 1380, 86400)
                print("Verified virtual 24h dual-stack schedule", len(starts), "slots, unavailable IPv" +
                      ("4" if pair[0] else "6"))

    def test_both_unreachable_and_all_other_errors_stop(self):
        for responses in ([75, 75], [3], [0, 3], [1], [-9]):
            with self.subTest(responses=responses):
                self.halted.unlink(missing_ok=True)
                starts, _ = self.simulate(responses, until=600)
                self.assertEqual(len(starts), len(responses))
                self.assertTrue(self.halted.exists())
                if responses == [75, 75]:
                    self.assertIn("IPv4 和 IPv6", self.halted.read_text(encoding="utf-8"))
        self.halted.unlink()
        starts, _ = self.simulate([75], dual=False, until=600)
        self.assertEqual(starts, [(0, None, [])])
        self.assertTrue(self.halted.exists())

    def test_resource_skip_does_not_switch_family_or_count_as_failure(self):
        starts, _ = self.simulate([75, 0], rooms=[None, 191, 192, 20, 512], until=300)
        self.assertEqual([x[:2] for x in starts], [(120, "4"), (240, "6")])
        self.assertFalse(self.halted.exists())

    def test_abnormal_worker_stop_and_invalid_state_do_not_reuse_success(self):
        self.simulate([-9])
        row = history.read_health(self.root)["dual"]["4"]
        self.assertEqual((row["phase"], row["failures"]), ("失败", 1))
        path = self.root / history.HEALTH
        for value in ({"dual": []}, {"dual": {"7": row}}, {"dual": {"4": dict(row, phase="bad")}},
                      {"dual": {"4": dict(row, reason="bad\nline")}},
                      {"dual": {"4": dict(row, reason="x"*9000)}}):
            history.save_json(path, value)
            self.assertEqual(history.read_health(self.root), {})

    def test_independent_evidence_and_clean_restart(self):
        history.begin_job(self.root, True)
        with patch.dict(os.environ, REANCHOR_MANAGED="1", GIP_DUAL_FAMILY="4"):
            history.health(self.root, "开始")
            history.health(self.root, "完成", evidence=True, verdict="OK")
            identity_state.publish(self.root, reanchor.load_regions()["US-Los_Angeles"], "a"*16, "4")
        with patch.dict(os.environ, REANCHOR_MANAGED="1", GIP_DUAL_FAMILY="6"):
            history.health(self.root, "开始")
            history.health(self.root, "线路未通", reason="初次出口连接失败")
            self.assertIsNone(identity_state.read(self.root, "6"))
            identity_state.publish(self.root, reanchor.load_regions()["US-Los_Angeles"], "b"*16, "6")
        routes = history.read_json(self.root / history.HEALTH)["dual"]
        self.assertIn("evidence", routes["4"])
        self.assertNotIn("evidence", routes["6"])
        self.assertEqual(routes["6"]["failures"], 1)
        self.assertEqual(identity_state.read(self.root, "4")["exit_id"], "a"*16)
        self.assertEqual(identity_state.read(self.root)["family"], "6")
        identity_state.clear_family(self.root, "6")
        self.assertIsNone(identity_state.read(self.root, "6"))
        self.assertIsNotNone(identity_state.read(self.root, "4"))
        identity_state.clear(self.root)
        self.assertIsNone(identity_state.read(self.root, "4"))
        output = StringIO()
        with redirect_stdout(output):
            history.report(self.root)
        self.assertIn("IPv4", output.getvalue())
        self.assertIn("IPv6", output.getvalue())
        history.begin_job(self.root, True)
        self.assertEqual(history.read_json(self.root / history.HEALTH), {"dual": {}})
        history.begin_job(self.root, False)
        self.assertFalse((self.root / history.HEALTH).exists())
        history.begin_job(self.root, True)
        history.health(self.root, "完成", evidence=True, family="4")
        history.health(self.root, "开始")
        self.assertNotIn("dual", history.read_health(self.root))
        self.assertNotIn("evidence", history.read_health(self.root))

    def test_memory_host_and_parent_cgroup_headroom(self):
        proc = self.root / "proc"
        groups = self.root / "groups"
        (proc / "self").mkdir(parents=True)
        self.assertIsNone(memory.available_mib(proc, groups))
        (proc / "meminfo").write_text("MemAvailable: 512000 kB\n")
        self.assertEqual(memory.available_mib(proc, groups), 500)
        child = groups / "user.slice" / "service"
        child.mkdir(parents=True)
        (proc / "self/cgroup").write_text("0::/user.slice/service\n")
        (child / "memory.max").write_text("max\n")
        (child.parent / "memory.max").write_text(str(1024 * memory.MIB))
        self.assertIsNone(memory.available_mib(proc, groups))
        for used, expected in ((0, 500), (900, 124), (1025, 0)):
            (child.parent / "memory.current").write_text(str(used * memory.MIB))
            self.assertEqual(memory.available_mib(proc, groups), expected)

    def test_worker_limit_cannot_raise_an_existing_limit(self):
        resource = Mock(RLIM_INFINITY=-1)
        with patch.dict(sys.modules, resource=resource), patch.object(sys, "platform", "linux"):
            resource.getrlimit.return_value = (1, 2)
            memory.limit_worker()
            resource.setrlimit.assert_not_called()
            resource.getrlimit.return_value = (-1, -1)
            memory.limit_worker()
            resource.setrlimit.assert_called_once_with(resource.RLIMIT_AS, (384 * memory.MIB, -1))
