"""Compare the installed client's observations against real TLS on loopback."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from hashlib import sha256
from http.client import parse_headers
from io import StringIO
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import identity_check
import identity_state
import identity_wire
import reanchor
import reanchor_upstream


def server_context(folder):
    cert, key = folder / "cert.pem", folder / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1,IP:::1",
                    "-out", cert, "-keyout", key], env=dict(os.environ, HOME=str(folder)),
                   check=True, stderr=subprocess.DEVNULL, timeout=20)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    context.set_alpn_protocols(["http/1.1"])
    return context, cert


def receive(listener, context):
    # CPython provides the complete handshake message after TLS record
    # reassembly. Keep only the digest, never the raw ClientHello or headers.
    hellos = []

    def inspect(_socket, direction, _version, content_type, message_type, data):
        if direction == "read" and content_type == 22 and message_type == 1:
            hellos.append(identity_wire.ja3(data))

    context._msg_callback = inspect
    conn, _ = listener.accept()
    with conn:
        conn.settimeout(6)
        with context.wrap_socket(conn, server_side=True) as tls:
            with tls.makefile("rb") as stream:
                assert stream.readline(4096).startswith(b"GET ")
                agents = parse_headers(stream).get_all("User-Agent", [])
            tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
    assert len(agents) == len(hellos) == 1
    assert re.fullmatch("[a-f0-9]{32}", hellos[0])
    return sha256(agents[0].encode("ascii")).hexdigest(), hellos[0]


def exercise(state, family, context, cert, pool):
    profiles = [("standard", "standard", reanchor.HTTP_USER_AGENT)]
    profiles.extend(persona[1:4] for persona in reanchor_upstream.PERSONAS)
    assert len(profiles) == 7
    # Leave distinct profiles in each summary for the offline CLI check.
    last = "win-chrome" if family == "4" else "iphone-safari"
    region = reanchor.load_regions()["US-Los_Angeles"]
    host = "127.0.0.1" if family == "4" else "::1"
    real_get = reanchor.cffi_requests.get
    with socket.socket(socket.AF_INET if family == "4" else socket.AF_INET6) as listener:
        listener.settimeout(6)
        listener.bind((host, 0))
        listener.listen(1)
        literal = host if family == "4" else "[::1]"
        url = f"https://{literal}:{listener.getsockname()[1]}/"

        def local_get(target, **options):
            assert target == url and options["allow_redirects"] is False
            assert options["curl_options"][reanchor.CurlOpt.PROXY] == b""
            version = reanchor.CurlIpResolve.V4 if family == "4" else reanchor.CurlIpResolve.V6
            assert options["curl_options"][reanchor.CurlOpt.IPRESOLVE] == version
            assert options.get("impersonate", "standard") == preset
            # Trust just this test certificate without modifying the system store.
            return real_get(target, verify=str(cert), **options)

        for name, preset, agent in sorted(profiles, key=lambda p: p[0] == last):
            transport = reanchor.Transport(ip_version=family, trust_env=False, timeout=6,
                                           body_limit=reanchor.PAGE_BYTES)
            if name != "standard":
                transport.session = SimpleNamespace(name=name, preset=preset, ua=agent)
            transport.identity = identity_state.publish(state, region, "a" * 16, family, profile=name)
            response = pool.submit(receive, listener, context)
            with patch.object(reanchor.cffi_requests, "get", local_get):
                status, *_ = transport.get(url, cookies=True, allow_redirects=False)
            assert status == 200
            ua, ja3 = response.result(timeout=8)
            assert ua == sha256(agent.encode("ascii")).hexdigest()
            row = identity_state.read(state, family)
            assert row["profile"] == name
            wire = row["wire"]
            assert (wire["ua"], wire["ja3"], wire["preset"]) == (ua, ja3, preset), (family, name)
    return name, preset, agent, ja3


def main():
    with TemporaryDirectory() as folder, ThreadPoolExecutor(max_workers=1) as pool:
        context, cert = server_context(Path(folder))
        state = Path(folder) / "state"
        expected = {}
        with (patch.dict(os.environ, REANCHOR_MANAGED="1", GIP_DUAL_ACTIVE="1", GIP_ACTIVE="1"),
              patch.object(reanchor, "STATE_DIR", state)):
            for family in ("4", "6"):
                os.environ["GIP_DUAL_FAMILY"] = family
                expected[family] = exercise(state, family, context, cert, pool)
            os.environ.pop("GIP_DUAL_FAMILY")
            with (patch.object(identity_check, "_exit_region", side_effect=AssertionError),
                  redirect_stdout(StringIO()) as output):
                assert identity_check.main(["--offline"]) in (0, 4)
            text = output.getvalue()
            for family, details in expected.items():
                assert f"IPv{family} 后台" in text
                assert all(field in text for field in details)
    print("Verified standard HTTP and six compatibility profiles over IPv4/IPv6 loopback TLS, "
          "matching request UA and ClientHello digests, and offline dual identity.")


if __name__ == "__main__":
    main()
