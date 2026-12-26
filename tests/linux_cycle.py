"""Offline, real-time dual-stack lifecycle in a disposable copy of the Linux install."""
import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch
from urllib.parse import urlencode, urlsplit


def fixture_worker():
    """The copied entry point uses the installed worker with a single action per round."""
    started = time.monotonic()
    project = Path(__file__).resolve().parent
    sys.path.insert(0, str(project))
    import cycle_engine as worker
    sys.modules["reanchor"] = worker  # identity_state imports this name when publishing.

    if sys.argv[1:] in (["check-search", "US"], ["check-search", "US", "--compat"]):
        compat = "--compat" in sys.argv
        def search_reply(transport, url, headers, jar):
            import resource
            assert 0 < resource.getrlimit(resource.RLIMIT_AS)[0] <= 384 * 1024 * 1024
            if url in ("https://api.ipify.org/", "https://api6.ipify.org/"):
                assert compat and not transport.session
                return 200, {}, "8.8.8.8" if transport.ip_version == "4" else "2001:4860:4860::8888"
            assert not transport.trust_env and jar is None
            assert bool(transport.session) == compat
            path = "/search?q=weather&hl=en&gl=US"
            if url == "https://www.google.com" + path:
                inner = "https://www.google.com.hk/search?q=weather&hl=en-US&gl=HK"
                wrapper = "https://www.google.com.hk/url?" + urlencode(dict(q=inner, hl="zh-CN"))
                return 302, {"location": wrapper}, ""
            assert url == "https://www.google.com.hk" + path
            return 200, {}, '<main><h3><a href="https://example.org/">fixture</a></h3></main>'
        with (patch.object(worker.Transport, "_request", search_reply),
              patch.object(worker.cffi_requests, "get", side_effect=AssertionError("unexpected curl request")),
              patch("socket.socket", side_effect=AssertionError("unexpected socket"))):
            return worker.main()

    family = os.environ["GIP_DUAL_FAMILY"]
    assert family in ("4", "6") and sys.argv[1:] == ["run", "--expect-country", "US", "--ipv" + family]
    assert os.environ["REANCHOR_MANAGED"] == "1" and worker.HAVE_CFFI
    # These are return values only. No address is ever used as a connection target.
    address = "8.8.8.8" if family == "4" else "2001:4860:4860::8888"
    search_calls = []

    def reply(transport, url, headers, jar):
        assert transport.ip_version == family
        host = urlsplit(url).hostname
        if host in ("api.ipify.org", "api6.ipify.org"):
            assert host == ("api.ipify.org" if family == "4" else "api6.ipify.org")
            body = address
        elif host == "ipwho.is":
            body = json.dumps(dict(success=True, ip=address, country_code="US", latitude=34, longitude=-118))
        elif host == "trends.google.com":
            assert family == "4"  # The second worker must use the same country's cache.
            body = "<rss><channel><item><title>cycle fixture</title></item></channel></rss>"
        elif host == "www.google.com" and urlsplit(url).path == "/search":
            search_calls.append(family)
            # The IPv6 search footer deliberately differs from the three independent probes.
            place = "United States" if family == "4" else "Hong Kong"
            body = ('<div id="search"><div id="rso"><a href="https://example.org/">'
                    '<h3>private-cycle-title</h3></a></div></div>'
                    f'<footer>{place} - From your IP address</footer>')
        elif url == "https://www.google.com/":
            body = '{"userLocationCountryCode":"US"}'
        elif host in ("www.youtube.com", "music.youtube.com"):
            body = '{"INNERTUBE_CONTEXT_GL":"US"}'
        else:
            body = "ok"
        return 200, {}, body

    sys.argv.extend(["--actions", "1"])
    with (patch.object(worker.Transport, "_request", reply),
          patch.object(worker.gip_compat.Session, "kind", return_value="search"),
          patch.object(worker.cffi_requests, "get", side_effect=AssertionError("unexpected curl request")),
          patch("urllib.request.build_opener", side_effect=AssertionError("unexpected urllib request")),
          patch("socket.socket", side_effect=AssertionError("unexpected socket"))):
        worker.main()
    assert search_calls == [family], "diagnostics must not repeat a search"
    assert "playwright" not in sys.modules
    marker = project / ("cycle-" + family)
    marker.write_text(json.dumps([os.getpid(), os.getppid(), started]), encoding="ascii")


def exercise(home, original):
    from vps_launcher import launcher
    command = Path("/usr/local/bin/gip")
    assert command.read_bytes() == launcher(os.getuid())
    project = home / "google-ip"
    runtime = project / ".google-ip-vps"
    runtime.mkdir(parents=True, mode=0o700)
    (runtime / "state").mkdir(mode=0o700)
    # Copy the venv, never the installed launcher's or checkout's ownership records.
    source = original / runtime.name
    for name in (".owner", ".ready"):
        shutil.copy2(source / name, runtime / name)
    shutil.copytree(source / "venv", runtime / "venv", symlinks=True)
    for path in [*original.glob("*.py"), original / "regions.json", original / "vps.sh"]:
        name = "cycle_engine.py" if path.name == "reanchor.py" else path.name
        shutil.copy2(path, project / name)
    shutil.copytree(original / "seed_keywords", project / "seed_keywords")
    shutil.copy2(__file__, project / "reanchor.py")
    env = dict(HOME=str(home), PATH="/usr/local/bin:/usr/bin:/bin", LANG="C.UTF-8")

    def gip(*args, reject=False):
        result = subprocess.run([command, *args], cwd=home, env=env, timeout=18, text=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert (result.returncode != 0) == reject, f"unexpected {args[0]} exit {result.returncode}"
        return result.stdout

    def await_slot(current, following, timeout):
        deadline = time.monotonic() + timeout
        marker = project / ("cycle-" + current)
        label = "下次启动 IPv" + following
        while time.monotonic() < deadline:
            assert not (runtime / "halted").exists(), "offline cycle halted"
            if marker.exists() and label in (runtime / "schedule.txt").read_text(encoding="utf-8"):
                status = gip("status")
                assert "后台运行中" in status and label in status
                return json.loads(marker.read_text())
            time.sleep(0.25)
        raise AssertionError("missing completed IPv" + current + " cycle")

    def snapshot():
        paths = [runtime / name for name in ("schedule.txt", "until", "resume.json", "last-plan.json",
                                             "active.lock", "stop", "halted")]
        return {p: p.read_bytes() for p in [*paths, *(runtime / "state").iterdir()] if p.is_file()}

    def check_progress(rows):
        before = snapshot()
        status, diagnostics = gip("status"), gip("diagnose")
        assert snapshot() == before, "reading progress changed the plan or state"
        assert "后台运行中" in status and "浏览器未安装" in status and "后台 运行中" in diagnostics
        assert "上游判据回放" in diagnostics and "搜索终页" in diagnostics
        # The disposable copy has no .git directory and cannot claim a release.
        assert "按版本" in diagnostics and "版本未知" in diagnostics
        assert not (runtime / "browsers").exists()
        for output in (status, diagnostics):
            _, heading, progress = output.partition("双栈保养模式进度")
            assert heading and "IPv4" in progress and "IPv6" in progress
            # The first check precedes the first IPv6 observation. After the
            # second, both routes have just one sample and no elapsed span.
            assert progress.count("有效样本 1/6 条") == len(rows), progress
            for row in rows:
                expected = f"IPv{row['ip_version']}  连续达标 0 小时 00 分  剩余 72 小时 00 分  进度 0%"
                assert expected in progress, progress
            if len(rows) == 1:
                assert "IPv6  连续达标 —" in progress and "本次计划尚无地区样本" in progress
            for value in ("8.8.8.8", "2001:4860:4860::8888", "cycle fixture", "private-cycle-title",
                          "example.org", "From your IP address", "United States", "Hong Kong"):
                assert value not in output
            for row in rows:
                assert row["exit_id"] not in output and row["region"] not in output
                assert row["ts"] not in diagnostics
        return diagnostics

    # Adopt the detached supervisor so the test can reap it even under a shell as PID 1.
    assert ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) == 0
    started = time.monotonic()
    try:
        assert "上游兼容模式已开启" in gip("compat")
        assert not (runtime / "state/compat.json").exists()
        gip("start", "--dual-stack", "--interval-minutes", "1", "--jitter-seconds", "0", "--expect-country", "US")
        first, supervisor, t4 = await_slot("4", "6", 20)
        before = snapshot()
        checked = gip("check-search", "US")
        assert checked.count("香港站 /url 已跟随") == 2 and snapshot() == before
        compat = gip("check-search", "US", "--compat")
        assert compat.count("本次兼容预设") == 2 and compat.count("搜索终页 有结果结构") == 2
        assert snapshot() == before
        print("Verified installed check-search between dual slots, unchanged schedule, history and runtime state.")
        history = runtime / "state/probe_history.jsonl"
        first_rows = [json.loads(line) for line in history.read_text().splitlines()]
        assert [r["ip_version"] for r in first_rows] == ["4"]
        check_progress(first_rows)
        assert "已有后台任务" in gip("check-google", "--ipv6", reject=True)
        assert "已有后台任务" in gip("start", "--dual-stack", reject=True)
        second, parent, t6 = await_slot("6", "4", 85)
        elapsed = time.monotonic() - started
        assert first != second and parent == supervisor and elapsed >= 60 and t6 - t4 >= 55
        rows = [json.loads(line) for line in history.read_text().splitlines()]
        assert [(r["route"], r["ip_version"]) for r in rows] == [("dual", "4"), ("dual", "6")]
        assert all(r["verdict"] == "OK" and r["session"] == "done" for r in rows)
        assert all(r["requests"].get("compat") is True for r in rows)
        for row, expected in zip(rows, ("US", "HK")):
            assert not row.get("revision")
            event, = row["requests"]["events"]
            assert event["kind"] == "search" and event["http"] == 200
            assert event["page"] == dict(kind="results", source="ip", country=expected)
            assert row["jump"] == "US", "search evidence replaced an independent reading"
        for value in ("private-cycle-title", "example.org", "From your IP address", "United States", "Hong Kong"):
            assert value not in history.read_text()
        print("Verified sanitized search evidence for both families with independent region verdicts.")
        assert (runtime / "state/compat.json").stat().st_mode & 0o777 == 0o600
        print("Verified default compatibility active on both scheduled workers without a separate enable command.")
        assert [r["requests"]["source"] for r in rows] == ["trends+seed", "cache"]
        quality = gip("quality")
        diagnostics = check_progress(rows)
        print("Verified read-only dual 72h progress in installed status and diagnose before and after IPv6.")
        assert all(f"IPv{v} 24 小时 共 1 轮" in diagnostics for v in ("4", "6")), diagnostics
        assert "脱敏诊断结束" in diagnostics
        assert quality.count("常规请求成功 1/1") == 2 and quality.count("US 达标") == 2
        assert "IPv4" in quality and "IPv6" in quality and "cycle fixture" not in quality
        assert not (runtime / "browsers").exists()
    finally:
        gip("stop")
    assert "后台未运行" in gip("status")
    assert os.waitpid(supervisor, 0) == (supervisor, 0)
    assert all(not Path(f"/proc/{pid}").exists() for pid in (first, second, supervisor))
    assert not list((runtime / "state").glob("active-identity*.json"))
    gip("uninstall")
    assert not runtime.exists() and (project / "vps.sh").is_file()
    print(f"Verified real dual-stack supervisor and two workers in {elapsed:.1f}s: IPv4 then IPv6, "
          "offline responses, cache reuse, active lock, quality, stop and runtime removal.")


if __name__ == "__main__":
    assert Path("/.dockerenv").exists() and os.getuid() != 0
    if Path(__file__).name == "reanchor.py":
        fixture_worker()
    else:
        root = Path(__file__).resolve().parents[1]
        sys.path.insert(0, str(root))
        with TemporaryDirectory(prefix="gip-cycle-") as directory:
            exercise(Path(directory), root)
