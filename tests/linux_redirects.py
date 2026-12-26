"""Exercise the installed HTTP worker with local IPv4 and IPv6 responses only."""
from contextlib import contextmanager, redirect_stdout
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
import json
import os
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
from urllib.parse import parse_qsl, urlencode, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gip_compat
import gip_cookies
import gip_diagnostics
import gip_history as history
import gip_http
import identity_state
import reanchor as worker
import reanchor_upstream as upstream


NEWS = "news.google.com"
HOME = "/home?hl=en&gl=US"
EDITION = HOME + "&ceid=US:en"
NORMALIZE = (NEWS, HOME, 302, EDITION)
OK = (NEWS, EDITION, 200, "secret-content")
CONSENT = "https://consent.google.com/m?continue=secret-next"
MAP = ("www.google.com", "/maps/search/", 200, "ok")
HK = "https://www.google.com.hk/search?q=secret-query"
SEARCH_HK = ("www.google.com", "/search", 302, HK)
COMPAT_HK = "https://www.google.com.hk/search?q=secret-keyword&ei=secret-id"
EXTRA_HK = COMPAT_HK + "&sei=secret-id&sourceid=chrome&ie=UTF-8&opaque=secret-extra"


def wrapped(target):
    return ("www.google.com", "/search", 302, "https://www.google.com.hk/url?" + urlencode({"q": target}))


def wrapper_counts(row, *, followed, completed):
    summary = row["requests"]
    event = summary["events"][-1]
    assert event["http"] == 302 and event["hk_wrapper"] is True
    assert ("followup" in event) == followed
    counts = summary["outcomes"]["search"]
    assert (counts["wrapper_seen"], counts["wrapper_followed"], counts["wrapper_ok"]) == (
        1, int(followed), int(completed))
    assert (counts["cross_followed"], counts["verified"]) == (int(followed), int(completed))
    return event


class Reply(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.received = self.headers
        self.server.received_target = self.path
        status, value = self.server.reply
        self.send_response(status)
        if status == 302:
            self.send_header("Location", value)
            marker = getattr(self.server, "reply_id", 0)
            self.send_header("Set-Cookie", f"fixture=secret-cookie-{marker}; Secure; Path=/")
            if value == COMPAT_HK:
                self.send_header("Set-Cookie", "NID=secret-pref; Domain=.google.com; Path=/; Max-Age=600; Secure; HttpOnly")
        self.end_headers()
        if status != 302:
            self.wfile.write(value.encode("ascii"))

    def log_message(self, *_):
        pass


def exercise(server, state, family):
    real_get = worker.cffi_requests.get
    ip = "8.8.8.8" if family == "4" else "2001:4860:4860::8888"
    literal = "127.0.0.1" if family == "4" else "[::1]"
    exit_reply = ("api.ipify.org" if family == "4" else "api6.ipify.org", "/", 200, ip)
    location = ("ipwho.is", "/", 200, json.dumps(dict(success=True, ip=ip, country_code="US",
                                                       latitude=34.0522354, longitude=-118.2437)))
    probes = [exit_reply, ("www.google.com", "/", 302, HK),
              ("www.youtube.com", "/premium", 200, '<script>{"INNERTUBE_CONTEXT_GL":"US"}</script>'),
              ("music.youtube.com", "/", 200, "Not available in your country"), exit_reply]

    def run(kinds, actions, *, blocked=False, probe_block=False, profile=None, reuse=False):
        replies = [exit_reply, location, *actions]
        if probe_block:
            replies.extend([exit_reply, ("www.google.com", "/", 429, "secret-refusal")])
        elif not blocked:
            replies.extend(probes)
        must_stop = blocked or probe_block
        seen = []
        fixture_cookies = {}

        def local_get(url, **kwargs):
            # Keep the original origin for classification, only replace the socket
            # destination. An unexpected follow-up never reaches the public network.
            index = len(seen)
            seen.append(False)
            host, path, status, value = replies[index]
            parts, expected = urlsplit(url), urlsplit(path)
            assert parts.scheme == "https" and parts.netloc == host
            assert parts.path != "/url"
            assert parts.path == expected.path or (path == MAP[1] and parts.path.startswith(path))
            if host == NEWS:
                assert sorted(parse_qsl(parts.query, keep_blank_values=True)) == sorted(parse_qsl(expected.query))
            assert kwargs.get("allow_redirects") is False
            opts = kwargs["curl_options"]
            expected_family = worker.CurlIpResolve.V4 if family == "4" else worker.CurlIpResolve.V6
            assert opts[worker.CurlOpt.IPRESOLVE] == expected_family
            opts[worker.CurlOpt.PROXY] = b""
            server.reply = status, value
            server.reply_id = index
            server.received = server.received_target = None
            # Send the synthetic search path through curl so the assertions
            # below cover the request received on the other side of the socket.
            target = f"/{index}"
            if parts.path == "/search":
                target = parts.path + ("?" + parts.query if parts.query else "")
            result = real_get(f"http://{literal}:{server.server_port}{target}", **kwargs)
            if profile:
                # Inspect what curl actually sent, including any automatic headers.
                wire = server.received
                same_origin = (host == "www.google.com" and parts.path == "/search" and index > 2
                               and replies[index - 1][:3] == (host, "/search", 200))
                assert wire.get_all("Referer", []) == (["https://www.google.com/"] if same_origin else [])
                if parts.path == "/search":
                    assert kwargs["impersonate"] == profile[2] and wire.get_all("User-Agent") == [profile[3]]
                    if host in ("www.google.com.hk", "google.com.hk"):
                        received = urlsplit(server.received_target)
                        assert received.path == "/search"
                        clean = [("q", "secret-keyword"), *parse_qsl(expected.query)]
                        assert sorted(parse_qsl(received.query, keep_blank_values=True)) == sorted(clean)
                else:
                    assert "impersonate" not in kwargs and wire["User-Agent"] == worker.HTTP_USER_AGENT
                # Repeated 302s may set a temporary cookie on each origin.
                # Distinct markers detect a replay of the other site's cookie.
                expected_cookies = []
                if reuse and host == "www.google.com" and parts.path == "/search":
                    expected_cookies.append("NID=secret-pref")
                if parts.path == "/search" and host in fixture_cookies:
                    expected_cookies.append(fixture_cookies[host])
                actual = wire.get_all("Cookie", [])
                assert len(actual) == int(bool(expected_cookies))
                if actual:
                    assert sorted(actual[0].split("; ")) == sorted(expected_cookies)
                if status == 302 and parts.path == "/search":
                    fixture_cookies[host] = f"fixture=secret-cookie-{index}"
            seen[index] = True
            return result

        argv = ["worker", "run", "--ipv" + family, "--expect-country", "US", "--actions", str(len(kinds))]
        before = len(list(history.records(state)))
        with (patch.object(sys, "argv", argv), patch.object(worker, "pick_kind", side_effect=kinds),
              patch.object(upstream, "pick_kind", side_effect=kinds),
              patch.object(upstream, "pick_persona", return_value=profile),
              patch.object(worker.cffi_requests, "get", local_get)):
            try:
                worker.main()
            except SystemExit as error:
                assert must_stop and error.code == 3
            else:
                assert not must_stop
        # The worker can catch request exceptions. Assert every expected socket
        # transaction separately so a swallowed assertion cannot mask a failure.
        assert seen == [True] * len(replies), (family, len(seen), len(replies))
        sample = identity_state.read(state, family)
        expected_ua = profile[3] if profile else worker.HTTP_USER_AGENT
        assert sample["profile"] == (profile[1] if profile else "standard")
        # The socket fixture replaced HTTPS with HTTP. Never infer a TLS hash
        # from a selected preset, or overwrite this UA with a later probe.
        assert sample["wire"] == dict(preset=profile[2] if profile else "standard",
                                      ua=hashlib.sha256(expected_ua.encode()).hexdigest(), ja3=None)
        rows = [record for record, _ in history.records(state)]
        assert len(rows) == before + 1
        row = rows[-1]
        assert (row["route"], row["ip_version"]) == ("dual", family)
        assert row["verdict"] == ("BLOCKED" if must_stop else "PARTIAL")
        if blocked:
            assert (row["requests"]["attempted"], row["requests"]["succeeded"]) == (1, 0)
        return row

    def stopped(row, reason, *, followed=False):
        summary = row["requests"]
        event, = summary["events"]
        counts = summary["outcomes"]["search"]
        assert gip_http.last_event(event)["stop_reason"] == reason
        assert counts["stop_reasons"] == gip_http.stop_counts(counts) == {reason: 1}
        assert (counts["checked"], counts["cross_followed"]) == (int(followed), int(followed))
        assert counts.get("followed_then_stopped", 0) == int(followed)
        assert (summary["attempted"], summary["final_succeeded"], counts["unresolved"]) == (1, 0, 1)
        assert gip_http.STOP_LABELS[reason] in output.getvalue()

    with (patch.dict(os.environ, REANCHOR_MANAGED="1", GIP_DUAL_FAMILY=family),
          patch.object(worker, "STATE_DIR", state),
          patch.object(worker, "load_keywords", return_value=(["secret-keyword"], "seed")),
          patch.object(worker.time, "sleep"), redirect_stdout(StringIO()) as output):
        row = run(["search", "news", "news", "news", "news", "maps", "netprobe"], [
            SEARCH_HK,
            (NEWS, HOME, 302, EDITION + "&token=secret-token"),
            (NEWS, HOME, 302, "https://secret-host.invalid/private"),
            NORMALIZE, OK, OK, MAP, ("connectivitycheck.gstatic.com", "/generate_204", 204, ""),
        ])
        assert row["ip_country"] == row["expected_country"] == "US"
        assert (row["jump"], row["yt_premium"], row["yt_music"]) == ("", "US", "")
        homepage = row["signals"]["google"]
        assert homepage["source"] == "redirect" and homepage["redirect"]["host"] == "www.google.com.hk"
        summary = row["requests"]
        assert (summary["attempted"], summary["succeeded"], summary["final_succeeded"]) == (7, 3, 4)
        events = summary["events"]
        assert [(e["kind"], e["http"], e["result"]) for e in events] == [
            ("search", 302, "redirect"), ("news", 302, "redirect"), ("news", 302, "redirect"),
            ("news", 302, "redirect"), ("news", 200, "ok"), ("maps", 200, "ok"), ("netprobe", 204, "ok")]
        assert events[0]["redirect"]["host"] == "www.google.com.hk"
        assert [e["redirect"]["reason"] for e in events[:3]] == ["regional", "same_path", "external"]
        assert all("redirect" not in e for e in events[4:])
        assert [e["followup"]["http"] for e in events if "followup" in e] == [200]
        assert events[4]["edition_reused"] is True
        assert summary["outcomes"]["search"]["hk"] == 1
        news = summary["outcomes"]["news"]
        assert (news["checked"], news["verified"], news["unresolved"], news["final_succeeded"]) == (1, 1, 2, 2)
        with redirect_stdout(StringIO()) as quality:
            history.quality(state)
        for host in ("www.google.com.hk", NEWS):
            assert host in quality.getvalue() and host in output.getvalue()
        history.report(state)
        assert "双栈效果" in output.getvalue() and "校验成功 1/1" in output.getvalue()
        for hours in (24, 72):
            assert f"IPv{family} 最近 {hours} 小时 1 轮" in output.getvalue()
        assert "搜索 首跳 2xx 0/1" in output.getvalue()
        assert "新闻 首跳 2xx 1/4" in output.getvalue() and "最终确认 2xx 2/4" in output.getvalue()

        # A verified news result alone suffices to continue with the independent
        # region probes. The raw HTTP 302 stays observable in the first-hop count.
        row = run(["news"], [NORMALIZE, OK])
        assert row["requests"]["succeeded"] == 0 and row["requests"]["final_succeeded"] == 1

        # Another redirect consumes the only check. The next news action cannot
        # inherit an unverified edition or trigger a third request in this chain.
        row = run(["news", "news", "maps"], [NORMALIZE, (NEWS, EDITION, 302, EDITION), NORMALIZE, MAP])
        news = row["requests"]["outcomes"]["news"]
        assert (news["checked"], news["verified"], news["unresolved"]) == (1, 0, 2)

        # Reproduce the eight observed actions. A single additional same-origin
        # news check also returns 302, leaving no confirmed 2xx before probing.
        kinds = ["search", "search", "news", "search", "search", "news", "search", "search"]
        actions = [SEARCH_HK, SEARCH_HK, NORMALIZE, (NEWS, EDITION, 302, EDITION),
                   SEARCH_HK, SEARCH_HK, NORMALIZE, SEARCH_HK, SEARCH_HK]
        row = run(kinds, actions)
        assert row["session"] == "redirect_only"
        assert (row["jump"], row["yt_premium"], row["yt_music"]) == ("", "US", "")
        summary = row["requests"]
        assert (summary["attempted"], summary["succeeded"], summary["final_succeeded"]) == (8, 0, 0)
        assert summary["ordinary_302"] == 8
        assert [event["kind"] for event in summary["events"]] == kinds
        assert all(event["http"] == 302 for event in summary["events"])
        assert summary["outcomes"]["search"]["hk"] == 6
        news = summary["outcomes"]["news"]
        assert (news["ceid"], news["checked"], news["verified"], news["unresolved"]) == (2, 1, 0, 2)
        # The previous logs did not save query values. Also cover a matching
        # ceid without hl/gl, which can be observed but must not be followed.
        no_check = (NEWS, HOME, 302, "/home?ceid=US%3Aen")
        row = run(kinds, [no_check if kind == "news" else SEARCH_HK for kind in kinds])
        assert row["session"] == "redirect_only"
        assert row["requests"]["ordinary_302"] == 8
        assert row["requests"]["outcomes"]["news"]["checked"] == 0
        # The exception for ordinary redirects must not mask a refusal on the
        # independent Google probe or send either subsequent YouTube request.
        row = run(["search"], [SEARCH_HK], probe_block=True)
        assert row["signals"]["google"]["source"] == "blocked"
        assert all(row["signals"][name]["source"] == "skipped" for name in ("yt_premium", "yt_music"))
        row = run(["search", "maps"], [("www.google.com", "/search", 302, CONSENT)], blocked=True)
        event, = row["requests"]["events"]
        assert event["result"] == "blocked" and event["redirect"]["reason"] == "consent"
        for code, value in ((429, "secret-refusal"), (302, CONSENT), (200, f'<form action="{CONSENT}"></form>')):
            row = run(["news", "maps"], [NORMALIZE, (NEWS, EDITION, code, value)], blocked=True)
            event, = row["requests"]["events"]
            assert event["result"] == "redirect" and event["followup"]["result"] == "blocked"
            assert event["followup"]["http"] == code
            assert row["requests"]["final_succeeded"] == 0
        # Every preset must work over the real local socket. Reuse only the
        # first profile, then verify a refusal during a redirect ends the run.
        # A first regular managed action must pick the default on its own.
        assert not (state / gip_compat.SETTING).exists()
        os.environ["GIP_COMPAT_DEFAULT"] = "1"
        search = ("www.google.com", "/search", 302, COMPAT_HK)
        hk = ("www.google.com.hk", "/search")
        first = upstream.PERSONAS[0]
        for i, profile in enumerate([*upstream.PERSONAS, first]):
            row = run(["search"], [search, (*hk, 200, "ok")], profile=profile, reuse=i == len(upstream.PERSONAS))
            assert (row["jump"], row["yt_premium"], row["yt_music"]) == ("", "US", "")
            summary = row["requests"]
            assert summary["compat"] is True
            assert (summary["attempted"], summary["succeeded"], summary["final_succeeded"]) == (1, 0, 1)
            event, = summary["events"]
            assert event["http"] == 302 and event["followup"]["http"] == 200
        same_site = ("www.google.com", "/search", 200, "ok")
        row = run(["search"] * 2, [same_site, same_site], profile=first, reuse=True)
        assert row["requests"]["final_succeeded"] == 2
        # The source has a saved NID. The HK socket must receive only the
        # original query and no cookies, tracking parameters or Referer.
        extra = ("www.google.com", "/search", 302, EXTRA_HK)
        row = run(["search"], [extra, (*hk, 200, "ok")], profile=first, reuse=True)
        summary = row["requests"]
        counts = summary["outcomes"]["search"]
        assert (summary["attempted"], summary["succeeded"], summary["final_succeeded"]) == (1, 0, 1)
        assert (counts["checked"], counts["cross_followed"], counts["verified"]) == (1, 1, 1)
        assert not gip_http.stop_counts(counts)
        assert summary["events"][0]["adjustment"] == "extra"
        assert gip_http.adjusted_counts(counts) == {"extra": 1}
        assert (row["jump"], row["yt_premium"], row["yt_music"]) == ("", "US", "")
        # Mirror the observed HK /url structure with a synthetic term. Curl
        # must go straight to /search, with no source cookie or Referer.
        inner = "https://www.google.com.hk/search?q=secret-keyword"
        wrapper = wrapped(inner)
        log_start = output.tell()
        html = ('<div id="rso"><a href="https://example.org/"><h3>secret-result</h3></a></div>'
                '<footer>United States - From your IP address</footer>')
        row = run(["search"], [wrapper, (*hk, 200, html)], profile=first, reuse=True)
        event = wrapper_counts(row, followed=True, completed=True)
        assert event["followup"]["http"] == 200
        assert "page" not in event and event["followup"]["page"] == dict(kind="results", source="ip", country="US")
        assert row["signals"]["yt_music"].get("scope") == "ambiguous"
        assert row["verdict"] == "PARTIAL" and not history.consistent(row, "US")
        summary = row["requests"]
        assert (summary["attempted"], summary["succeeded"], summary["final_succeeded"]) == (1, 0, 1)
        assert (row["jump"], row["yt_premium"], row["yt_music"]) == ("", "US", "")
        assert "香港站 /url" in output.getvalue()[log_start:]
        # Neither the outer nor inner opaque fields may appear on the wire.
        decorated = wrapped(inner + "&ei=secret-inner&opaque=secret-value")
        tagged = (*decorated[:3], decorated[3] + "&sa=U&usg=secret-outer")
        row = run(["search"], [tagged, (*hk, 200, "ok")], profile=first, reuse=True)
        wrapper_counts(row, followed=True, completed=True)
        # Read a real response over the same loopback socket without extra
        # requests. Item restrictions do not veto an independent country field.
        old_music = probes[3]
        try:
            config = '<script>{"INNERTUBE_CONTEXT_GL":"US"}</script>'
            for subject, scope, expected in (("This song", "content", "US"), ("YouTube Music", "service", "")):
                probes[3] = (*old_music[:3], config + f"<main>{subject} is not available in your country.</main>")
                row = run(["search"], [same_site], profile=first, reuse=True)
                assert row["signals"]["yt_music"]["scope"] == scope
                assert row["yt_music"] == expected and row["verdict"] == "PARTIAL"
        finally:
            probes[3] = old_music
        # The wrapper cannot supply a missing language/country. If the inner
        # search supplies them, the destination must receive our original values.
        for echoed, outer, expected, reason in (
                ("&hl=en&gl=US", "&hl=zh-CN", "?hl=en&gl=US", "outer_hl"),
                ("", "&hl=zh-CN&gl=HK", "", "outer_both"),
                ("&hl=en-US&gl=HK", "&hl=zh-CN&gl=HK", "?hl=en&gl=US", "both_layers")):
            item = wrapped(inner + echoed + "&ei=secret-inner")
            tagged = (*item[:3], item[3] + outer + "&usg=secret-outer")
            dest = (hk[0], hk[1] + expected, 200, "ok")
            row = run(["search"], [tagged, dest], profile=first, reuse=True)
            event = wrapper_counts(row, followed=True, completed=True)
            assert event["adjustment"] == reason
            assert (row["jump"], row["yt_premium"], row["yt_music"]) == ("", "US", "")
        # A second same-site 302 changes only the language tag. No third
        # request is allowed, but all five actions must still reach the probes.
        local = inner + "&hl=en&gl=US"
        direct = ("www.google.com", "/search", 302, local + "&sourceid=chrome")
        dialect = (hk[0], "/search?hl=en&gl=US", 302, local.replace("hl=en", "hl=en-US"))
        row = run(["search"] * 5, [direct, dialect] * 3 + [wrapped(local), dialect] * 2,
                  profile=first, reuse=True)
        assert row["session"] == "redirect_only"
        assert (row["jump"], row["yt_premium"], row["yt_music"]) == ("", "US", "")
        summary = row["requests"]
        assert (summary["attempted"], summary["ordinary_302"], summary["final_succeeded"]) == (5, 5, 0)
        counts = summary["outcomes"]["search"]
        assert (counts["checked"], counts["verified"], counts["unresolved"]) == (5, 0, 5)
        assert gip_http.stop_counts(counts) == {"locale": 5}
        assert (counts["wrapper_seen"], counts["wrapper_followed"], counts["wrapper_ok"]) == (2, 2, 0)
        for item in summary["events"]:
            follow = item["followup"]
            assert follow["ordinary_302"] is True and follow["stop_reason"] == "locale"
            assert "followup" not in follow
        # Outer navigation metadata cannot mask a refusal in the nested
        # destination. The blocked fixture allows no second action or probe.
        for refusal in (CONSENT, "https://www.google.com.hk/sorry/index?continue=secret-path"):
            item = wrapped(refusal)
            masked = (*item[:3], item[3] + "&continue=secret-next")
            row = run(["search", "maps"], [masked], profile=first, reuse=True, blocked=True)
            event = wrapper_counts(row, followed=False, completed=False)
            assert event["result"] == "blocked"
            assert row["requests"]["outcomes"]["search"]["blocked"] == 1
        # A completed direct action keeps this mixed round observable while
        # the other action rejects a different host or a replacement term.
        for destination, reason in ((inner.replace("www.google.com.hk", "secret-host.invalid"), "wrapper_host"),
                                    (HK, "query_changed")):
            row = run(["search", "search"], [same_site, wrapped(destination)], profile=first, reuse=True)
            event = wrapper_counts(row, followed=False, completed=False)
            assert event["stop_reason"] == reason
            summary = row["requests"]
            assert (summary["attempted"], summary["final_succeeded"]) == (2, 1)
            assert gip_http.stop_counts(summary["outcomes"]["search"]) == {reason: 1}
        # Even when a wrapper is valid, a refusal on the destination must
        # stop before the next action or any separate country probe.
        for code, value in ((429, "secret-refusal"), (302, CONSENT)):
            row = run(["search", "maps"], [wrapper, (*hk, code, value)], profile=first, reuse=True, blocked=True)
            event = wrapper_counts(row, followed=True, completed=False)
            assert event["followup"]["result"] == "blocked"
            assert row["requests"]["final_succeeded"] == 0
        # A rejected URL must never consume another socket request. The next
        # expected transaction in each fixture belongs to the independent probe.
        unsafe = EXTRA_HK + "&next=https%3A%2F%2Fsecret-host.invalid%2Fsecret-path"
        for target, reason in ((unsafe, "navigation"), (HK, "query_changed"),
                               (EXTRA_HK + "&q=secret-keyword", "duplicate")):
            row = run(["search"], [("www.google.com", "/search", 302, target)], profile=first, reuse=True)
            stopped(row, reason)
        # A later refusal after following a valid first hop counts once per
        # search action. No other request may be sent to the rejected target.
        other_hk = "https://google.com.hk/search?q=secret-keyword"
        row = run(["search"], [extra, (*hk, 302, other_hk + "&authuser=secret-account")],
                  profile=first, reuse=True)
        stopped(row, "navigation", followed=True)
        end = ("google.com.hk", "/search", 302, "https://www.google.com/search?q=secret-keyword&hl=en")
        row = run(["search"], [extra, (*hk, 302, other_hk), end], profile=first, reuse=True)
        stopped(row, "limit", followed=True)
        back = "https://www.google.com/search?q=secret-keyword&hl=en&gl=US"
        row = run(["search"], [search, (*hk, 302, back)], profile=first, reuse=True)
        assert row["session"] == "redirect_only" and row["requests"]["ordinary_302"] == 1
        stopped(row, "loop", followed=True)
        row = run(["search", "maps"], [search, (*hk, 429, "secret-refusal")], profile=first, reuse=True, blocked=True)
        assert row["requests"]["events"][0]["followup"]["result"] == "blocked"
        assert row["requests"]["final_succeeded"] == 0
        gip_compat.configure(state, "off")
        assert not (state / gip_cookies.FILE).exists()
        assert (state / gip_compat.SETTING).is_file()
        row = run(["search"], [search])
        assert row["session"] == "redirect_only" and not row["requests"].get("compat")
        stopped(row, "standard")
        row = run(["search"], [wrapper])
        assert row["session"] == "redirect_only"
        stopped(row, "standard")
        wrapper_counts(row, followed=False, completed=False)
        assert not (state / gip_cookies.FILE).exists()
        history.quality(state)
        history.report(state)
        with redirect_stdout(StringIO()) as diagnostic:
            gip_diagnostics.diagnose(state, idle=False, halted=False, stopping=False)
        for reason in ("extra", "outer_hl", "outer_both", "both_layers"):
            assert gip_http.ADJUST_LABELS[reason] in diagnostic.getvalue()
        assert "香港站 /url" in diagnostic.getvalue()
        for label in ("搜索终页", "上游判据回放", "单项内容受限", "整站提示不可用", "提示范围不明"):
            assert label in diagnostic.getvalue()
        assert "命中 14 次  实际跟随 9 次" in diagnostic.getvalue()
        assert "最终 2xx 占命中 5/14" in diagnostic.getvalue()
        for reason in ("navigation", "wrapper_host", "query_changed", "duplicate", "limit", "loop", "locale", "standard"):
            assert gip_http.STOP_LABELS[reason] in diagnostic.getvalue(), reason
    stored = b"\n".join(p.read_bytes() for p in state.iterdir() if p.is_file())
    for private in ("secret-", "opaque", "/url?q=", "https%3A%2F%2F", ip,
                    "34.0522354", "-118.2437", "US:en", "US%3Aen"):
        assert private not in output.getvalue() and private not in quality.getvalue()
        assert private not in diagnostic.getvalue()
        assert private.encode() not in stored

    # The optional check must issue a new plain homepage GET, never a search
    # replay. Keep the actual curl headers and address family on loopback.
    calls = []
    def home_get(url, **kwargs):
        step = len(calls)
        calls.append(url)
        assert not kwargs["allow_redirects"] and "Cookie" not in kwargs["headers"]
        assert set(kwargs["headers"]) == {"User-Agent"}
        opts = kwargs["curl_options"]
        expected_family = worker.CurlIpResolve.V4 if family == "4" else worker.CurlIpResolve.V6
        assert opts[worker.CurlOpt.IPRESOLVE] == expected_family
        opts[worker.CurlOpt.PROXY] = b""
        server.reply = [(200, ip), (302, "https://www.google.com.hk/?token=secret"),
                        (200, "<footer>United States - From your IP address</footer>"), (200, ip)][step]
        return real_get(f"http://{literal}:{server.server_port}/{step}", **kwargs)

    with (patch.dict(os.environ, {}, clear=True), patch.object(worker.cffi_requests, "get", home_get),
          redirect_stdout(StringIO()) as out):
        assert worker.check_google(family) == 0, out.getvalue()
    addr = "https://" + exit_reply[0] + "/"
    assert calls == [addr, "https://www.google.com/", "https://www.google.com.hk/", addr]
    assert "页脚国家 US" in out.getvalue() and "secret" not in out.getvalue() and ip not in out.getvalue()
    print(f"Verified IPv{family} isolated home page check, no cookie, query or redirect replay.")


@contextmanager
def listening(family):
    class LocalServer(HTTPServer):
        address_family = socket.AF_INET if family == "4" else socket.AF_INET6

    host = "127.0.0.1" if family == "4" else "::1"
    with LocalServer((host, 0), Reply) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def quick_search(state):
    """Check both families in one invocation without using the managed job's state."""
    real_get = worker.cffi_requests.get
    query = "/search?q=weather&hl=en&gl=US"
    original = "https://www.google.com" + query
    target = "https://www.google.com.hk" + query
    inner = "https://www.google.com.hk/search?q=weather&hl=en-US&gl=HK&ei=secret-inner"
    redirect = wrapped(inner)[3] + "&hl=zh-CN&gl=HK&usg=secret-outer"
    with (listening("4") as v4, listening("6") as v6, patch.object(worker, "STATE_DIR", state),
          patch.dict(os.environ, {"GIP_COMPAT_DEFAULT": "1"}, clear=True)):
        routes = [(v4, "127.0.0.1", worker.CurlIpResolve.V4), (v6, "[::1]", worker.CurlIpResolve.V6)]
        refusal = (429, "secret-refusal")
        masked = (302, wrapped(CONSENT)[3] + "&continue=secret-extra")
        for fail_at, failure in ((None, None), (0, refusal), (1, refusal), (0, masked), (2, masked)):
            seen = []

            def local_get(url, **kwargs):
                index = len(seen)
                seen.append(False)
                server, host, family = routes[index // 2]
                opts = kwargs["curl_options"]
                assert opts[worker.CurlOpt.IPRESOLVE] == family
                assert not kwargs["allow_redirects"] and "impersonate" not in kwargs
                assert url == (target if index % 2 else original)
                opts[worker.CurlOpt.PROXY] = b""
                server.reply = (200, "ok") if index % 2 else (302, redirect)
                if index == fail_at:
                    server.reply = failure
                server.received = server.received_target = None
                parts = urlsplit(url)
                result = real_get(f"http://{host}:{server.server_port}{parts.path}?{parts.query}", **kwargs)
                assert server.received_target == query
                assert server.received.get_all("User-Agent") == [worker.HTTP_USER_AGENT]
                assert server.received.get_all("Accept-Language") == ["en-US,en;q=0.9"]
                assert "Cookie" not in server.received and "Referer" not in server.received
                seen[index] = True
                return result

            with patch.object(worker.cffi_requests, "get", local_get), redirect_stdout(StringIO()) as out:
                result = worker.check_search("US")
            assert seen == [True] * (4 if fail_at is None else fail_at + 1), seen
            assert result == (0 if fail_at is None else 3), out.getvalue()
            assert "secret-" not in out.getvalue() and "https://" not in out.getvalue()
            assert not list(state.iterdir())
        # Exercise both address families with real loopback sockets and the
        # installed compatibility client. No call may load the running job's jar.
        seen = []
        def compatibility_get(url, **kwargs):
            index = len(seen)
            seen.append(url)
            server, host, family = routes[index // 3]
            step = index % 3
            assert kwargs["curl_options"][worker.CurlOpt.IPRESOLVE] == family
            assert not kwargs["allow_redirects"]
            if not step:
                assert "impersonate" not in kwargs
                assert url == ("https://api.ipify.org/" if index == 0 else "https://api6.ipify.org/")
                server.reply = (200, "8.8.8.8" if index == 0 else "2001:4860:4860::8888")
            else:
                assert kwargs.get("impersonate")
                assert url == (original if step == 1 else target)
                server.reply = (302, redirect) if step == 1 else (
                    200, '<noscript><meta http-equiv="refresh" content="0;URL=/httpservice/retry/enablejs?secret-js"></noscript>')
            kwargs["curl_options"][worker.CurlOpt.PROXY] = b""
            reply = real_get(f"http://{host}:{server.server_port}{query if step else '/'}", **kwargs)
            assert "Cookie" not in server.received and "Referer" not in server.received
            return reply

        with (patch.object(worker.cffi_requests, "get", compatibility_get),
              patch.object(gip_cookies, "load", side_effect=AssertionError),
              patch.object(gip_cookies, "save", side_effect=AssertionError), redirect_stdout(StringIO()) as out):
            result = worker.check_search("US", compat=True)
        text = out.getvalue()
        assert result == 4 and len(seen) == 6 and text.count("enablejs") == 2, text
        assert text.count("香港站 /url 已跟随") == 2 and "取得搜索结果结构 0 条" in text, text
        assert not list(state.iterdir()) and all(x not in text for x in ("secret-", "8.8.8.8", "2001:4860", "https://"))
        print("Verified IPv4/IPv6 fresh compatibility profiles, no cookies, HTTP 200 enablejs without results.")
    print("Verified dual-stack check-search, local language and country, no persisted data, early 429 and consent stop.")


def loopback(family, state):
    with listening(family) as server:
        exercise(server, state, family)
    print(f"Verified local IPv{family} regional redirect, one ceid check, reuse, 429 and consent stop.")
    print(f"Verified IPv{family} six HK redirects plus two news redirects, 0/8 followed by probes and 429 stop.")
    print(f"Verified IPv{family} six profiles, isolated cookies, HK search follow-up, PARTIAL probes and 429 stop.")
    print(f"Verified IPv{family} sanitized HK search requests, redirect stop reasons and offline redaction.")
    print(f"Verified IPv{family} HK /url search, wrapper counters, isolation, rejection and 429/consent stop.")
    print(f"Verified IPv{family} final search page, independent probes, Music scope and redaction over loopback.")
    print(f"Verified IPv{family} five second-hop locale redirects with probes and immediate masked refusal stop.")


if __name__ == "__main__":
    assert Path("/.dockerenv").exists() and os.geteuid() != 0 and worker.HAVE_CFFI
    with TemporaryDirectory() as temp:
        check_state = Path(temp) / "check"
        check_state.mkdir(mode=0o700)
        quick_search(check_state)
        for version in ("4", "6"):
            state = Path(temp) / version
            state.mkdir(mode=0o700)
            loopback(version, state)
    print("Verified local curl 302 diagnostics, 200/204 counts, partial evidence, consent stop and redaction.")
