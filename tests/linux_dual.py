"""Offline worker acceptance in the 1 CPU / 1 GiB Linux test container."""
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
import json
import os
from pathlib import Path
import resource
import socket
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import gip_history as history
import reanchor as worker
import vps_memory


class Echo(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(self.server.body)
    def log_message(self, *_):
        pass


def loopback(family, ip):
    class LocalServer(HTTPServer):
        address_family = socket.AF_INET if family == "4" else socket.AF_INET6

    host = "127.0.0.1" if family == "4" else "::1"
    try:
        server = LocalServer((host, 0), Echo)
    except OSError:
        if family != "6":
            raise
        print("IPv6 loopback unavailable in container. Simulated checks still required.")
        return
    with server:
        server.timeout = 8
        server.body = b"local"
        thread = Thread(target=server.handle_request, daemon=True)
        thread.start()
        literal = host if family == "4" else "[::1]"
        url = f"http://{literal}:{server.server_port}/"
        try:
            worker.Transport(ip_version=family, trust_env=False, body_limit=3).get(url)
        except worker.ResponseTooLarge:
            pass
        else:
            raise AssertionError("truncated body accepted as evidence")
        thread.join(timeout=10)
        assert not thread.is_alive()
        print("Verified local curl IPv" + family + " and bounded response callback")

        # Bind but do not listen, so both primary requests hit a real TCP
        # refusal. Only the universal hostname may reach the loopback server.
        server.body = (ip + "\n").encode("ascii")
        primary = "https://api.ipify.org/" if family == "4" else "https://api6.ipify.org/"
        backup = "https://api64.ipify.org/"
        expected = worker.CurlIpResolve.V4 if family == "4" else worker.CurlIpResolve.V6
        original = worker.cffi_requests.get
        seen = []
        with socket.socket(server.address_family, socket.SOCK_STREAM) as refused:
            refused.bind((host, 0))

            def local_get(endpoint, **kwargs):
                seen.append(endpoint)
                assert endpoint in (primary, backup) and not kwargs["allow_redirects"]
                opts = kwargs["curl_options"]
                assert opts[worker.CurlOpt.IPRESOLVE] == expected
                opts[worker.CurlOpt.PROXY] = b""
                port = server.server_port if endpoint == backup else refused.getsockname()[1]
                return original(f"http://{literal}:{port}/", **kwargs)

            thread = Thread(target=server.handle_request, daemon=True)
            thread.start()
            with patch.object(worker.cffi_requests, "get", local_get):
                result = worker._initial_dual_exit(None, family)
            thread.join(timeout=10)
            assert not thread.is_alive()
            assert result == (ip, "backup", "connect")
            assert seen == [primary, primary, backup]
        print("Verified two real TCP refusals and same-family local fallback on IPv" + family)


def main():
    assert Path("/.dockerenv").exists() and os.geteuid() != 0
    assert worker.HAVE_CFFI
    assert worker._connection_failure(worker.CurlError("simulated connection", code=7))
    assert not worker._connection_failure(worker.CurlError("simulated TLS", code=60))
    available = vps_memory.available_mib()
    assert available is not None and available >= vps_memory.RESERVE_MIB
    print("Available before worker (MiB)", available)
    with TemporaryDirectory() as root:
        state = Path(root)
        for family, ip in (("4", "8.8.8.8"), ("6", "2001:4860:4860::8888")):
            loopback(family, ip)
            responses = [ip, "ok", ip, '{"userLocationCountryCode":"US"}',
                         '{"INNERTUBE_CONTEXT_GL":"US"}', '{"INNERTUBE_CONTEXT_GL":"US"}', ip]
            argv = ["worker", "run", "--ipv" + family, "--region", "US-Los_Angeles", "--actions", "1"]
            with (patch.dict(os.environ, REANCHOR_MANAGED="1", GIP_DUAL_FAMILY=family),
                  patch.object(sys, "argv", argv), patch.object(worker, "STATE_DIR", state),
                  patch.object(worker, "load_keywords", return_value=(["example"], "seed")),
                  patch.object(worker.Transport, "_request", side_effect=[(200, {}, s) for s in responses]),
                  redirect_stdout(StringIO())):
                worker.main()
            assert 0 < resource.getrlimit(resource.RLIMIT_AS)[0] <= vps_memory.MAX_WORKER_BYTES
        results = history.read_json(state / history.HEALTH)["dual"]
        assert [results[f]["verdict"] for f in ("4", "6")] == ["OK", "OK"]
        records = [r for r, _ in history.records(state)]
        assert [r["ip_version"] for r in records] == ["4", "6"]
        assert all(r["requests"]["succeeded"] == 1 for r in records)
        with redirect_stdout(StringIO()) as out:
            history.quality(state)
        assert out.getvalue().count("常规请求成功 1/1") == 2
        assert "IPv4" in out.getvalue() and "IPv6" in out.getvalue()
        assert ip not in out.getvalue() and "example" not in out.getvalue()
        assert "playwright" not in sys.modules
        assert ip not in json.dumps(results)
    print("Verified HTTP only and independent families. Process peak RSS KiB",
          resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


if __name__ == "__main__":
    main()
