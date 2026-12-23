"""Outbound evidence stays local, per managed session and per address family."""
from contextlib import redirect_stdout, redirect_stderr
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import identity_check
    import identity_state
    import identity_wire
    import reanchor
    import reanchor_upstream


def frame(value, n=2):
    return len(value).to_bytes(n, "big") + value


def client_hello():
    # Includes GREASE in ciphers, extensions and groups, and a private extension payload.
    ext = (b"\x1a\x1a\x00\x00\x00\x00" + frame(b"private-host") +
           b"\x00\x0a" + frame(frame(b"\x2a\x2a\x00\x1d\x00\x17")) +
           b"\x00\x0b" + frame(frame(b"\x00\x01", 1)))
    body = (b"\x03\x03" + b"R"*32 + b"\0" + frame(b"\x0a\x0a\x13\x01\x13\x02") +
            b"\x01\x00" + frame(ext))
    return b"\x01" + frame(body, 3)


JA3 = hashlib.md5(b"771,4865-4866,0-10-11,29-23,0-1", usedforsecurity=False).hexdigest()
GET = b"GET /private-location HTTP/2\r\nCookie: private-cookie\r\nuser-agent: private-header\r\n\r\n"


class WireTests(unittest.TestCase):
    def test_client_hello_vectors_and_incomplete_records(self):
        hello = client_hello()
        self.assertEqual(identity_wire.ja3(hello), JA3)
        self.assertEqual(identity_wire.ja3(b"\x16\x03\x01" + frame(hello)), JA3)
        for malformed in [hello[:i] for i in range(len(hello))] + [
                hello + b"x", b"\x01" + frame(hello[4:-1], 3), b"\x01" * 70000]:
            self.assertIsNone(identity_wire.ja3(malformed))

    def test_curl_only_exposes_bounded_evidence(self):
        output = StringIO()
        s = identity_wire.Sample()
        with redirect_stdout(output), redirect_stderr(output):
            for event in (0, 1, 3, 4, 5):
                s(event, GET)
                s(event, client_hello())
            self.assertIsNone(s.summary("standard"))
            s(6, b"\x16\x03\x01\x01\x00")
            s(6, client_hello())
            s(2, GET)
            s(6, b"\x17\x03\x03\x00\x03private")
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(s.summary("standard"), dict(ja3=JA3, preset="standard",
                         ua=hashlib.sha256(b"private-header").hexdigest()))
        self.assertNotIn("private", repr(vars(s)))

    def test_multiple_handshakes_proxy_and_duplicate_ua_are_not_confirmed(self):
        for previous in [(2, b"CONNECT private-host:443 HTTP/1.1\r\n"), (6, client_hello())]:
            s = identity_wire.Sample()
            s(*previous)
            s(6, client_hello())
            s(2, GET[:-2] + b"User-Agent: private-header\r\n\r\n")
            self.assertEqual(s.summary("standard"), dict(ua=None, ja3=None, preset="standard"))

    def test_callback_never_changes_http_handling_or_leaks_to_other_requests(self):
        opt = SimpleNamespace(PROXY=1, VERBOSE=2, DEBUGFUNCTION=3)
        calls = []

        def get(url, **kw):
            options = kw["curl_options"]
            calls.append(options)
            if 3 in options:
                options[3](6, client_hello())
                options[3](2, GET)
            return SimpleNamespace(headers={}, text="", status_code=429)

        def unavailable(wire):
            self.assertEqual(wire["ja3"], JA3)
            raise OSError("private")

        with (patch.object(reanchor, "CurlOpt", opt, create=True),
              patch.object(reanchor, "HAVE_CFFI", True),
              patch.object(reanchor, "cffi_requests", SimpleNamespace(get=get), create=True)):
            t = reanchor.Transport(trust_env=False)
            t.identity = unavailable
            for client in (t, t, reanchor.Transport(trust_env=False)):
                self.assertEqual(client.get("https://example.invalid")[0], 429)
        self.assertEqual(len(calls), 3)
        self.assertEqual(list(calls[0]), [1, 3, 2])
        self.assertEqual(calls[1:], [{1: b""}, {1: b""}])


class LiveIdentityTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name)
        self.region = reanchor.load_regions()["US-Los_Angeles"]
        for override in [patch.object(reanchor, "STATE_DIR", self.state),
                         patch.dict(os.environ, GIP_ACTIVE="1", GIP_DUAL_ACTIVE="1", REANCHOR_MANAGED="1")]:
            override.start()
            self.addCleanup(override.stop)

    def publish(self, family, index, **change):
        os.environ["GIP_DUAL_FAMILY"] = family
        _, name, preset, ua, _ = reanchor_upstream.PERSONAS[index]
        store = identity_state.publish(self.state, self.region, family * 16, family, profile=name)
        store(dict(dict(preset=preset, ja3=JA3, ua=hashlib.sha256(ua.encode()).hexdigest()), **change))
        return name, preset, ua

    def report(self, *args):
        with (patch.object(identity_check, "_exit_region", side_effect=AssertionError),
              patch.object(identity_check, "_http_identity",
                           side_effect=lambda lang: dict(ua=reanchor.HTTP_USER_AGENT, language=lang)),
              redirect_stdout(StringIO()) as text):
            result = identity_check.main(["--offline", *args])
        return result, text.getvalue()

    def test_live_handoff_per_family_matches_headers_and_tls_and_clears(self):
        v4 = self.publish("4", 0)
        self.assertEqual(self.report()[0], 4)
        v6 = self.publish("6", 3)
        handoff = identity_state.snapshot(self.state, dual=True)
        self.assertEqual(len(handoff), 3)
        identity_state.clear(self.state)
        self.assertFalse(list(self.state.iterdir()))
        identity_state.restore(self.state, handoff)
        self.assertEqual(identity_state.snapshot(self.state, dual=True), handoff)
        self.assertEqual(list(identity_state.snapshot(self.state, dual=False)), [identity_state.NAME])
        for args, yes, no in [((), v4 + v6, ()), (("--ipv4",), v4, v6), (("--ipv6",), v6, v4)]:
            status, output = self.report(*args)
            self.assertEqual(status, 0, output)
            self.assertIn(JA3, output)
            for value in yes:
                self.assertIn(value, output)
            for value in no:
                self.assertNotIn(value, output)
            self.assertNotIn("4"*16, output)
            self.assertNotIn("6"*16, output)
        for file in self.state.iterdir():
            self.assertNotIn("Mozilla", file.read_text())
            if os.name == "posix":
                self.assertEqual(file.stat().st_mode & 0o777, 0o600)

    def test_mismatch_unknown_and_cross_family_contamination(self):
        _, _, original = self.publish("4", 0, ua="a"*64, preset="safari184_ios")
        status, output = self.report("--ipv4")
        self.assertEqual(status, 3)
        self.assertIn("IPv4 实发 UA 与设备预设    有差异", output)
        self.assertIn("IPv4 传输参数与设备预设    有差异", output)
        self.assertNotIn(original, output)
        self.assertNotIn("a"*64, output)
        self.publish("6", 3, ja3=None)
        status, output = self.report("--ipv6")
        self.assertEqual(status, 4)
        self.assertNotIn(JA3, output)
        self.assertNotIn("IPv4 后台", output)

    def test_invalid_wire_is_never_restored_or_printed(self):
        self.publish("4", 0)
        good = identity_state.read(self.state)
        for change in [dict(ja3="bad\nvalue"), dict(preset="private"), dict(raw="secret"),
                       dict(ua="private"), dict(ua=[])]:
            bad = dict(good, wire=dict(good["wire"], **change))
            identity_state.clear(self.state)
            identity_state.restore(self.state, {identity_state.NAME: bad})
            self.assertFalse(list(self.state.iterdir()))
            path = self.state / identity_state.NAME
            path.write_text(json.dumps(bad))
            path.chmod(0o600)
            self.assertIsNone(identity_state.read(self.state))
        identity_state.clear(self.state)
        publish = identity_state.publish(self.state, self.region, "4"*16, "4")
        identity_state.clear(self.state)
        publish(good["wire"])
        self.assertFalse(list(self.state.iterdir()))
