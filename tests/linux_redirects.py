"""Exercise the installed HTTP worker against real 302 responses on loopback only."""
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gip_history as history
import reanchor as worker


# The IP database and the YouTube page both say US. The homepage only gives
# a regional redirect. News redirects need their own independent diagnosis.
EXIT = ("api.ipify.org", "/", 200, "8.8.8.8")
LOCATION = ("ipwho.is", "/", 200, '{"success":true,"ip":"8.8.8.8","country_code":"US",'
            '"latitude":34.0522354,"longitude":-118.2437}')
REPLIES = [
    EXIT, LOCATION,
    ("www.google.com", "/search", 302, "https://www.google.com.hk/search?q=secret-query"),
    ("news.google.com", "/home", 302, "/home?ceid=US:en&token=secret-token"),
    ("news.google.com", "/home", 302, "https://secret-host.invalid/private"),
    ("www.google.com", "/maps/search/", 200, "ok"),
    ("connectivitycheck.gstatic.com", "/generate_204", 204, ""),
    EXIT,
    ("www.google.com", "/", 302, "https://www.google.com.hk/?id=secret-id"),
    ("www.youtube.com", "/premium", 200, '<script>{"INNERTUBE_CONTEXT_GL":"US"}</script>'),
    ("music.youtube.com", "/", 200, "Not available in your country"),
    EXIT,
]
BLOCKED = [
    EXIT, LOCATION,
    ("www.google.com", "/search", 302, "https://consent.google.com/m?continue=secret-next"),
]
SCENARIO = REPLIES + BLOCKED


class Reply(BaseHTTPRequestHandler):
    def do_GET(self):
        _, _, status, value = SCENARIO[int(self.path[1:])]
        self.send_response(status)
        if status == 302:
            self.send_header("Location", value)
            self.send_header("Set-Cookie", "fixture=secret-cookie; Secure; Path=/")
        self.end_headers()
        if status == 200:
            self.wfile.write(value.encode("ascii"))

    def log_message(self, *_):
        pass


def exercise(server, state):
    real_get = worker.cffi_requests.get
    seen = 0

    def local_get(url, **kwargs):
        # Keep the original origin in Transport for redirect classification. Only
        # the underlying socket destination changes. Never allow libcurl to follow.
        nonlocal seen
        index = seen
        seen += 1
        host, path, _, _ = SCENARIO[index]
        parts = urlsplit(url)
        assert parts.hostname == host
        assert parts.path == path or (path == "/maps/search/" and parts.path.startswith(path))
        if kwargs.get("allow_redirects") is not False:
            raise AssertionError("refusing to follow a synthetic redirect")
        kwargs.setdefault("curl_options", {})[worker.CurlOpt.PROXY] = b""
        return real_get(f"http://127.0.0.1:{server.server_port}/{index}", **kwargs)

    def run(kinds):
        argv = ["worker", "run", "--ipv4", "--expect-country", "US", "--actions", str(len(kinds))]
        with patch.object(sys, "argv", argv), patch.object(worker, "pick_kind", side_effect=kinds):
            worker.main()

    with (patch.object(worker, "STATE_DIR", state),
          patch.object(worker, "load_keywords", return_value=(["secret-keyword"], "seed")),
          patch.object(worker.time, "sleep"),
          patch.object(worker.cffi_requests, "get", local_get),
          redirect_stdout(StringIO()) as output):
        run(["search", "news", "news", "maps", "netprobe"])
        row, = [record for record, _ in history.records(state)]
        assert row["ip_country"] == row["expected_country"] == "US"
        assert (row["jump"], row["yt_premium"], row["yt_music"], row["verdict"]) == ("", "US", "", "PARTIAL")
        homepage = row["signals"]["google"]
        assert homepage["source"] == "redirect" and homepage["redirect"]["host"] == "www.google.com.hk"
        summary = row["requests"]
        assert (summary["attempted"], summary["succeeded"]) == (5, 2)
        events = summary["events"]
        assert [(e["kind"], e["http"], e["result"]) for e in events] == [
            ("search", 302, "redirect"), ("news", 302, "redirect"), ("news", 302, "redirect"),
            ("maps", 200, "ok"), ("netprobe", 204, "ok")]
        assert events[0]["redirect"]["host"] == "www.google.com.hk"
        assert events[0]["redirect"]["reason"] == "regional"
        assert events[1]["redirect"]["reason"] == "same_path"
        assert events[2]["redirect"]["reason"] == "external"
        assert all("redirect" not in e for e in events[3:])
        assert seen == len(REPLIES)
        with redirect_stdout(StringIO()) as quality:
            history.quality(state)
        for host in ("www.google.com.hk", "news.google.com"):
            assert host in quality.getvalue() and host in output.getvalue()
        history.report(state)
        try:
            run(["search", "maps"])
        except SystemExit as error:
            assert error.code == 3
        else:
            raise AssertionError("Consent redirect did not stop the session")
        assert seen == len(SCENARIO)
        _, blocked = [record for record, _ in history.records(state)]
        assert blocked["verdict"] == "BLOCKED"
        assert (blocked["requests"]["attempted"], blocked["requests"]["succeeded"]) == (1, 0)
        event, = blocked["requests"]["events"]
        assert event["result"] == "blocked" and event["redirect"]["reason"] == "consent"
        history.quality(state)
    stored = b"\n".join(p.read_bytes() for p in state.iterdir() if p.is_file())
    for private in ("secret-", "8.8.8.8", "34.0522354", "-118.2437"):
        assert private not in output.getvalue() and private not in quality.getvalue()
        assert private.encode() not in stored


if __name__ == "__main__":
    assert Path("/.dockerenv").exists() and os.geteuid() != 0 and worker.HAVE_CFFI
    with HTTPServer(("127.0.0.1", 0), Reply) as server, TemporaryDirectory() as temp:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            exercise(server, Path(temp))
        finally:
            server.shutdown()
            thread.join()
    print("Verified local curl 302 diagnostics, 200/204 counts, partial evidence, consent stop and redaction.")
