#!/usr/bin/env bash
# All account and system path changes stay inside an ephemeral container.
set -euo pipefail
test "$GITHUB_ACTIONS" = true
test "$GITHUB_SHA" = "$(git rev-parse HEAD)"
# Reuse the published procedure verbatim except for selecting the candidate commit.
recipe=$(awk '/^```bash$/ {inside=1; next} /^```$/ && inside {exit} inside {print}' UPGRADE.md |
    sed "s/^target=refs\/heads\/main$/target=$GITHUB_SHA/")
grep -Fxq "target=$GITHUB_SHA" <<< "$recipe"
docker run --rm -i -e "REV=$GITHUB_SHA" -e "DIGEST=$(sha256sum install.sh | cut -d' ' -f1)" \
    -e "UPDATE_DIGEST=$(sha256sum update.sh | cut -d' ' -f1)" \
    -e "UPGRADE_RECIPE=$recipe" \
    ubuntu:22.04 bash -se <<'CONTAINER'
set -euo pipefail
test -f /.dockerenv
test "$(id -u)" = 0
export DEBIAN_FRONTEND=noninteractive
apt-get -qq update
apt-get -qq -y --no-install-recommends install curl ca-certificates >/dev/null
if command -v sudo || command -v git; then echo 'Expected minimal Ubuntu'; exit 1; fi
curl -fsSL --retry 3 "https://raw.githubusercontent.com/ones20250/google_ip/$REV/install.sh" > /tmp/bootstrap
echo "$DIGEST  /tmp/bootstrap" | sha256sum -c -
account=gip-runner
base=/var/lib/google-ip
src="$base/home/google-ip"
launcher=/usr/local/bin/gip
install_app() { cat /tmp/bootstrap | bash -s -- --no-menu --revision "$REV"; }
check_clean() {
    hash -r
    if command -v gip || getent passwd "$account" || getent group "$account"; then
        echo 'Unexpected launcher or account'
        exit 1
    fi
    test ! -e "$launcher" && test ! -L "$launcher" || exit 1
    test ! -e /usr/local/sbin/gip && test ! -L /usr/local/sbin/gip || exit 1
    test ! -e "$base" && test ! -L "$base" || exit 1
    test ! -e /root/google-ip
    if getent shadow "$account" >/dev/null || getent gshadow "$account" >/dev/null; then
        echo 'Unexpected password or group entry'
        exit 1
    fi
    local path
    for path in /tmp/gip-install.* /tmp/gip-update.* /var/lib/.gip-* /usr/local/{bin,sbin}/.gip-* \
                /var/{mail,spool/mail}/"$account" /run/user/"${service_uid:-no-service}"; do
        if [[ -e "$path" || -L "$path" ]]; then
            echo "Unexpected leftover $path"
            exit 1
        fi
    done
}
check_clean

# A matching name alone never authorizes replacement or account adoption.
printf '#!/bin/sh\nexit 77\n' > "$launcher"
chmod 755 "$launcher"
original=$(sha256sum "$launcher")
if install_app; then echo 'Replaced existing command'; exit 1; fi
test "$original" = "$(sha256sum "$launcher")"
mv "$launcher" /tmp/unrelated-command
check_clean
useradd -r -U -M -s /usr/sbin/nologin "$account"
existing=$(getent passwd "$account")
if install_app; then echo 'Adopted existing account'; exit 1; fi
test "$existing" = "$(getent passwd "$account")"
test ! -e "$launcher"
test ! -e "$base"
userdel "$account"
if getent group "$account"; then groupdel "$account"; fi
check_clean

# Upgrade the real previous release, including a pending dual job and both history
# segments. Only the worker is substituted. No Google request is sent.
previous=3e1c217063f6ef5b947340513540a7b6a9763d67
curl -fsSL --retry 3 "https://raw.githubusercontent.com/ones20250/google_ip/$previous/install.sh" > /tmp/previous
echo "e82e804205b8aef3114c5b1406a038df2846cdfdcb8267b4fa9d5103f833c789  /tmp/previous" | sha256sum -c -
bash /tmp/previous --no-menu --revision "$previous"
worker() { setpriv --reuid="$account" --regid="$account" --clear-groups --no-new-privs "$@"; }
test "$(worker git --no-optional-locks -C "$src" rev-parse HEAD)" = "$previous"
state=$src/.google-ip-vps/state
seed_history() {
worker python3 -I -B - "$state" <<'PY'
import json, os, sys
from pathlib import Path
os.umask(0o077)
for family, suffix in (("4", ".1"), ("6", "")):
    row = dict(ts=f"2026-12-20T07:0{family}:00+00:00", region="AUTO-US", ip_version=family,
               target="US", expected_country="US", ip_country="US", route="dual",
               location_source="ip", exit_id="fixture" + family, session="partial",
               jump="", yt_premium="US", yt_music="", verdict="PARTIAL",
               signals={"google": {"source": "redirect", "country": "", "http": 302}},
               requests={"succeeded": 1, "attempted": 2, "planned": 2})
    with (Path(sys.argv[1]) / ("probe_history.jsonl" + suffix)).open("x") as file:
        print(json.dumps(row), file=file)
PY
}
seed_history
worker cat "$src/reanchor.py" > /root/old-worker
worker bash -c 'cat > "$1"' _ "$src/reanchor.py" <<'PY'
import os, time
from pathlib import Path
Path(os.environ["REANCHOR_HOME"], "offline-job").touch()
time.sleep(300)
PY
gip start 14 --dual-stack --expect-country US
for _ in {1..50}; do worker test ! -f "$state/offline-job" || break; sleep .1; done
worker test -f "$state/offline-job"
worker bash -c 'cat > "$1"' _ "$src/reanchor.py" < /root/old-worker
gip status | grep -F '后台运行中'
bash -c "$UPGRADE_RECIPE" | tee /root/upgrade-output
grep -F '升级完成，未启动任务' /root/upgrade-output
test "$(worker git --no-optional-locks -C "$src" rev-parse HEAD)" = "$REV"
backup=(/root/gip-history.*)
test "${#backup[@]}" = 1
test "$(stat -c %u:%a "$backup")" = 0:700
for name in probe_history.jsonl.1 probe_history.jsonl; do
    test "$(stat -c %u:%a "$backup/$name")" = 0:600
    test "$(worker stat -c %U:%a "$state/$name")" = "$account:600"
    worker cmp "$state/$name" - < "$backup/$name"
done
worker test ! -e "$state/offline-job"
worker test ! -e "$src/.google-ip-vps/resume.json"
gip status | grep -F '已安装，后台未运行'
gip quality > /root/quality
gip report > /root/report
for family in 4 6; do
    grep -F "双栈轮换 IPv$family" /root/quality
    grep -F "双栈轮换 IPv$family" /root/report
done
service_uid=$(id -u "$account")
gip uninstall
check_clean
test -f "$backup/probe_history.jsonl"
echo "Verified upgrade from 3e1c217 with active offline dual job, both history segments, private ownership and cleanup."

# Exercise the new single-command path separately from the legacy migration.
# The container has no system manager. Let the old release register its actual
# timer files and generate its own private plan, stubbing only systemctl.
test ! -e /usr/bin/systemctl
test ! -e /run/systemd/system
mkdir -p /etc/systemd/system /run/systemd/system
printf '#!/bin/sh\nexit 0\n' > /usr/bin/systemctl
chmod 755 /usr/bin/systemctl
curl -fsSL --retry 3 "https://raw.githubusercontent.com/ones20250/google_ip/$REV/update.sh" > /tmp/update.sh
echo "$UPDATE_DIGEST  /tmp/update.sh" | sha256sum -c -
# Keep exit lookups local in this disposable container even if an update
# started an extra worker prematurely. The first worker only records its family.
for ip in 127.0.0.1 ::1; do
    echo "$ip api.ipify.org api6.ipify.org api64.ipify.org ipwho.is" >> /etc/hosts
done
runtime=$src/.google-ip-vps
run_offline_ipv4() {
worker cat "$src/reanchor.py" > /root/old-worker
worker bash -c 'cat > "$1"' _ "$src/reanchor.py" <<'PY'
import os
from pathlib import Path
state = Path(os.environ["REANCHOR_HOME"])
(state / "old-supervisor").write_text(str(os.getppid()))
with (state / "offline-calls").open("a") as log:
    print(os.environ["GIP_DUAL_FAMILY"], file=log)
PY
gip start 14 --dual-stack --expect-country US --interval-minutes 23 --jitter-seconds 33 --share-coordinates
for _ in {1..60}; do
    worker grep -q '下次启动 IPv6' "$runtime/schedule.txt" && break
    sleep .2
done
worker grep -F '下次启动 IPv6' "$runtime/schedule.txt"
worker bash -c 'cat > "$1"' _ "$src/reanchor.py" < /root/old-worker
}
start_waiting_job() {
service_uid=$(id -u "$account")
seed_history
gip autostart | grep -F '开机自启已开启'
run_offline_ipv4
test "$(worker cat "$state/offline-calls")" = 4
test "$(worker stat -c %a "$runtime/resume.json")" = 600
files=(resume.json until schedule.txt state/probe_history.jsonl.1 state/probe_history.jsonl)
for file in "${files[@]}"; do
    worker cat "$runtime/$file" > "/root/expected-${file##*/}"
done
old_pid=$(worker cat "$state/old-supervisor")
[[ $old_pid =~ ^[0-9]+$ ]]
test -s "/root/expected-until"
test -s "/root/expected-resume.json"
}
check_waiting_job() {
hash -r
test "$(id -u "$account")" = "$service_uid"
test "$(worker git --no-optional-locks -C "$src" rev-parse HEAD)" = "$REV"
worker test ! -e "$runtime/tmp/gip-update"
gip status | grep -F '后台运行中'
gip autostart | grep -F '开机自启已开启'
# The old supervisor must release its lock. Docker bash may not have reaped
# a detached child yet, so an exited zombie is allowed here.
if test -d "/proc/$old_pid"; then grep -q '^State:.*Z' "/proc/$old_pid/status" || test ! -d "/proc/$old_pid"; fi
test "$(worker stat -c %a "$runtime/resume.json")" = 600
for file in "${files[@]}"; do
    worker cmp "$runtime/$file" - < "/root/expected-${file##*/}"
done
test "$(worker cat "$state/offline-calls")" = 4
}
check_waiting_job_and_remove() {
check_waiting_job
gip report > /root/report-after-update
for family in 4 6; do
    grep -F "双栈轮换 IPv$family" /root/report-after-update
done
# Exercise cleanup of both failure journal segments after an in-place upgrade.
worker python3 -I -B - "$src" "$state" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import gip_history as history
state = Path(sys.argv[2])
for row, stamp in history.records(state):
    if stamp and row.get("route") == "dual":
        history.rotate(state / history.FAILURES, 1)
        history.append_failure(state, dict(row, session="failed", verdict="NO_PROBE"))
assert all((state / (history.FAILURES + suffix)).stat().st_size for suffix in ("", ".1"))
PY
gip stop
install_app
gip status | grep -F '已安装，后台未运行'
if [[ ${1:-} == compat ]]; then
    check_compat_off
    # Leave a real preference and an enabled setting for uninstall to remove.
    gip compat on
    seed_compat_preference
fi
gip uninstall
check_clean
for path in /etc/systemd/system/{"gip-resume-$service_uid".service,"gip-resume-$service_uid".timer,timers.target.wants/"gip-resume-$service_uid".timer}; do
    test ! -e "$path" && test ! -L "$path" || exit 1
done
}

bash /tmp/previous --no-menu --revision "$previous"
start_waiting_job
# Refuse a dirty working tree without disrupting the existing process.
worker touch "$src/unmanaged"
if bash /tmp/update.sh --revision "$REV"; then echo 'Updated modified checkout'; exit 1; fi
worker test -f "$src/unmanaged"
worker unlink "$src/unmanaged"
gip status | grep -F '后台运行中'
test -d "/proc/$old_pid"
test "$(worker git --no-optional-locks -C "$src" rev-parse HEAD)" = "$previous"
cat /tmp/update.sh | bash -s -- --revision "$REV"
gip check-update > /root/version-check
grep -F '当前版本' /root/version-check
grep -F '最新版本' /root/version-check
bash /tmp/update.sh --revision "$REV" | grep -F '已是指定版本'
check_waiting_job_and_remove
echo "Verified one-command root update from 3e1c217 with active dual job, identical deadline, next IPv6 slot, both history segments, repair and cleanup."

# Exercise the installed CLI on released versions before publishing the candidate.
# The dedicated account has a fixed PATH. In this disposable container only,
# substitute the one main lookup. All Git fetches and revision checks stay real.
dual_health_release=5c339a46b5b4e4f8337039b33057fa19ba4dc00f
dual_recovery_release=d81be021973732b97c7d85cc764648ac43d61fd3
dual_progress_release=f91cc38953b41302d26a971591c55562b75a5280
search_page_release=aa0b3d0dcc23cfebb5c970910effd05a25fadf99
has_progress_fixture() {
    [[ $1 == "$dual_recovery_release" || $1 == "$dual_progress_release" || $1 == "$search_page_release" ]]
}
has_health_fixture() {
    [[ $1 == "$dual_health_release" ]] || has_progress_fixture "$1"
}
install_cli_release() {
    installed=$1
    local digest=c4b99b0309e9deeb4152c2c1e908dc16e4742c674ab2862874e7310565a7fead
    if has_health_fixture "$installed"; then
        digest=ec5110693cd7d460572e8db5363b685267972c77b1f0d102920bd51194a20383
    fi
    curl -fsSL --retry 3 "https://raw.githubusercontent.com/ones20250/google_ip/$installed/install.sh" > /tmp/cli-install
    echo "$digest  /tmp/cli-install" | sha256sum -c -
    bash /tmp/cli-install --no-menu --revision "$installed"
    test "$(worker git --no-optional-locks -C "$src" rev-parse HEAD)" = "$installed"
}
update_to_candidate() (
    test -f /.dockerenv
    [[ $REV =~ ^[0-9a-f]{40}$ && "$REV" != "$installed" ]]
    test ! -e /usr/bin/gip-test-real-git
    mv /usr/bin/git /usr/bin/gip-test-real-git
    trap 'mv -f /usr/bin/gip-test-real-git /usr/bin/git' EXIT
    cat > /usr/bin/git <<'GIT'
#!/bin/bash
if [[ "${*: -4}" == 'ls-remote --exit-code https://github.com/ones20250/google_ip.git refs/heads/main' ]]; then
    printf '%s\trefs/heads/main\n' 'CANDIDATE'
else
    exec -a /usr/bin/git /usr/bin/gip-test-real-git "$@"
fi
GIT
    sed -i "s/CANDIDATE/$REV/" /usr/bin/git
    chmod 755 /usr/bin/git
    gip check-update > /root/cli-versions
    grep -F "当前版本 $installed" /root/cli-versions
    grep -F "最新版本 $REV" /root/cli-versions
    if [[ ${1:-} == compat ]]; then
        gip update 2>&1 | tee /root/compat-update
        check_compat_upgrade
    else
        gip update
    fi
    gip update | grep -F '已是最新版本'
)
install_cli_release af93fb97bf69659fb2b912a1355b027bd5ef1e00
start_waiting_job
update_to_candidate
check_waiting_job_and_remove
echo "Verified gip update from af93fb9 with live dual schedule, original deadline, next IPv6 slot, history, repeat update and clean uninstall."

# Upgrade an active job from the release with chronological logs.
install_cli_release ef1398a93009090a3d58ffe82c9d001aa8d88c0b
start_waiting_job
update_to_candidate
gip diagnose > /root/gip-diagnostic
grep -F "后台 运行中" /root/gip-diagnostic
grep -F "脱敏诊断结束" /root/gip-diagnostic
printf '21\n0\n' | gip menu | grep -F '脱敏诊断结束'
worker bash -c 'umask 077; touch "$1"/dual_turns.jsonl{,.1}' _ "$state"
check_waiting_job_and_remove
echo "Verified ef1398a live upgrade, offline diagnosis, unchanged schedule, data and cleanup."

# A missing legacy setting differs from a new explicit opt-out. Never depend
# on an active network request to create the generation or populate cookies.
check_compat_default() {
    gip compat | grep -F '上游兼容模式已开启'
    gip status | grep -F '上游兼容模式已开启'
    worker test ! -e "$state/anonymous-preferences.json"
}
check_compat_off() {
    gip compat | grep -F '上游兼容模式已关闭'
    gip status | grep -F '上游兼容模式已关闭'
    worker python3 -I -B - "$state/compat.json" <<'PY'
import json, os, sys
from pathlib import Path
path = Path(sys.argv[1])
st = path.lstat()
assert not path.is_symlink() and st.st_uid == os.getuid() and st.st_mode & 0o777 == 0o600
data = json.loads(path.read_bytes())
assert data == {"version": 1, "enabled": False} and data["enabled"] is False
PY
    worker test ! -e "$state/anonymous-preferences.json"
}
seed_compat_preference() {
    gip status | grep -F '上游兼容模式已开启'
    worker python3 -I -B - "$src" "$state" <<'PY'
import os, sys, time
from http.cookiejar import Cookie, CookieJar
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import gip_compat, gip_cookies
state = Path(sys.argv[2])
assert gip_compat.generation(state)
jar = CookieJar()
jar.set_cookie(Cookie(0, "PREF", "gip-fixture-only", None, False, "www.google.com", False, False,
                      "/", True, True, int(time.time()) + 300, False, None, None, {}))
origin = ("https", "www.google.com", None)
assert gip_cookies.save(state, "a" * 64, {origin: jar})
assert origin in gip_cookies.load(state, "a" * 64)
for name in (gip_compat.SETTING, gip_cookies.FILE):
    st = (state / name).stat()
    assert st.st_uid == os.getuid() and st.st_mode & 0o777 == 0o600
PY
    gip diagnose > /root/compat-diagnostic
    if grep -qF 'gip-fixture-only' /root/compat-diagnostic; then echo 'Preference leaked'; exit 1; fi
}
check_compat_upgrade() {
    awk '/上游兼容模式将默认开启/ { if (!notice) notice = NR }
         /^已启动。/ { start = NR }
         /^更新完成 / { finish = NR }
         END { exit !(notice && notice < start && start < finish) }' /root/compat-update
    check_compat_default
    check_waiting_job
    printf '23\n1\n0\n' | gip menu > /root/compat-on
    grep -F '上游兼容模式已开启' /root/compat-on
    seed_compat_preference
    check_waiting_job
    printf '23\n2\n0\n' | gip menu > /root/compat-off
    grep -F '兼容 Cookie 已清理' /root/compat-off
    check_compat_off
    check_waiting_job
}
for release in 28df371ca727e86640a51db2632dc98267f6ce74 4526e04aaeee14ed0f70bbd37b309de0311c438b; do
    install_cli_release "$release"
    start_waiting_job
    worker test ! -e "$state/compat.json"
    update_to_candidate compat
    # The repeated update above and the repair below must retain explicit off.
    check_compat_off
    check_waiting_job_and_remove compat
    echo "Verified ${release:0:7} live upgrade, notice, defaults, menu 23, persistent opt-out, unchanged plan and clean uninstall."
done

# Publish both summaries using the installed release's schema. The synthetic
# turns fall inside the active session, with IPv4 last and IPv6 scheduled next.
install_cli_release 8c712730611917b72d88327b5cbb6c0aece04db6
start_waiting_job
worker python3 -I -B - "$src" "$state" <<'PY'
from datetime import datetime, timezone
import json, os, sys, time
from pathlib import Path
state = Path(sys.argv[2])
os.environ.update(REANCHOR_HOME=str(state), REANCHOR_MANAGED="1")
sys.path.insert(0, sys.argv[1])
import gip_history, identity_state, reanchor
start = json.loads((state / "log-session.json").read_bytes())["start"]
previous = datetime.strptime(start, "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc)
point = dict(lat=34.0522, lon=-118.2437, gl="US")
region = reanchor.region_from_point(point, reanchor.load_regions())
region["expected_country"] = "US"
for family, profile in (("6", "iphone-safari"), ("4", "win-chrome")):
    time.sleep(1)  # The old release stores whole seconds.
    os.environ["GIP_DUAL_FAMILY"] = family
    gip_history.health(state, "开始", family=family)
    identity_state.publish(state, region, family * 16, family, profile=profile)
    gip_history.health(state, "部分完成", family=family, verdict="PARTIAL", evidence=True)
    row = identity_state.read(state, family)
    assert row["profile"] == profile and "ua" not in row and "tls" not in row
    observed = datetime.fromisoformat(row["observed"])
    assert previous < observed <= datetime.now(timezone.utc)
    previous = observed
PY
identity_files=(active-identity.json active-identity-4.json active-identity-6.json)
for file in "${identity_files[@]}"; do
    worker cat "$state/$file" > "/root/legacy-$file"
done
update_to_candidate
check_waiting_job
for file in "${identity_files[@]}"; do
    test "$(worker stat -c %a "$state/$file")" = 600
    worker cmp "$state/$file" - < "/root/legacy-$file"
done
offline_identity() {
    local rc=0
    gip identity --offline "$@" > /root/identity-check || rc=$?
    [[ "$rc" == 4 ]]
    if grep -Eq 'Mozilla/5\.0|chrome142|safari184_ios|4444444444444444|6666666666666666' /root/identity-check; then
        echo 'Legacy summary inferred a UA or TLS preset, or exposed an exit identifier'
        exit 1
    fi
}
offline_identity
for label in 'IPv4 后台' 'IPv6 后台' win-chrome iphone-safari; do grep -F "$label" /root/identity-check; done
offline_identity --ipv4
grep -F 'IPv4 后台' /root/identity-check
grep -F 'win-chrome' /root/identity-check
if grep -Eq 'IPv6 后台|iphone-safari' /root/identity-check; then exit 1; fi
offline_identity --ipv6
grep -F 'IPv6 后台' /root/identity-check
grep -F 'iphone-safari' /root/identity-check
if grep -Eq 'IPv4 后台|win-chrome' /root/identity-check; then exit 1; fi
check_waiting_job
check_identity_clear() {
    local file
    for file in "${identity_files[@]}"; do
        worker test ! -e "$state/$file"
        worker test ! -L "$state/$file"
    done
}
gip stop
check_identity_clear
restore_legacy_identity() {
    local file
    for file in "${identity_files[@]}"; do
        worker bash -c 'umask 077; cat > "$1"' _ "$state/$file" < "/root/legacy-$file"
    done
}
# Simulate stale files at a new start. The offline worker publishes no identity.
restore_legacy_identity
run_offline_ipv4
test "$(worker cat "$state/offline-calls")" = $'4\n4'
check_identity_clear
restore_legacy_identity
gip uninstall
check_clean
echo "Verified 8c71273 live dual identity handoff, offline family selection, stop, fresh start and uninstall."

# Replay the same synthetic responses before and after the installed CLI update.
# The in-memory transport never contacts either search host.
redirect_fixture() {
    worker python3 -I -B - "$src" "$state" "$1" "$installed" <<'PY'
import hashlib, os, sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode
sys.path.insert(0, sys.argv[1])
import gip_compat, identity_state, reanchor, reanchor_upstream
state = Path(sys.argv[2])
src = "https://www.google.com/search?q=fixture&hl=en&gl=US"
hk = "https://www.google.com.hk/search?q=fixture"
headers = {"Location": hk + "&sei=fixture-id&sourceid=chrome&ie=UTF-8"}
def wrap(search, **metadata):
    return {"Location": "https://www.google.com.hk/url?" + urlencode(dict(q=search, **metadata))}

wrapped = wrap(hk)
localized = hk + "&hl=en-US&gl=HK"
original = hk + "&hl=en&gl=US"
locale_cases = (
    (wrap(hk, hl="zh-CN", gl="HK"), hk),
    (wrap(localized), original),
    (wrap(localized, hl="zh-CN", gl="HK"), original),
)

def check_boundaries(fixed):
    def replay(first, second=None):
        calls = []
        def get(url, **kwargs):
            calls.append(url)
            transport.final_url = url
            return 302, first if len(calls) == 1 else second, "", {}
        transport = SimpleNamespace(get=get)
        event, received = reanchor._action_response(transport, "search", src, {})
        reanchor._follow_action(transport, "search", src, {}, event, received)
        assert calls == ([src, original] if second else [src])
        return event

    direct = {"Location": original + "&sourceid=chrome"}
    dialect = {"Location": hk + "&hl=en-US&gl=US"}
    event = replay(direct, dialect)
    assert event["followup"]["stop_reason"] == "locale"
    summary = dict(attempted=0, succeeded=0, final_succeeded=0, kinds={}, outcomes={}, events=[])
    reanchor.gip_http.count_action(summary, event)
    assert summary["final_succeeded"] == 0 and summary.get("ordinary_302", 0) == int(fixed)
    for blocked in ("https://consent.google.com/m", "https://www.google.com.hk/sorry/index"):
        event = replay(wrap(blocked, **{"continue": "fixture"}))
        assert event["result"] == ("blocked" if fixed else "redirect")
    assert gip_compat.search_redirect(src, src, wrap(original, hl="zh-CN"))[0] == (original, False)

step = gip_compat.follow_target("search", src, src, headers)
if sys.argv[3] == "before":
    progress = sys.argv[4].startswith(("d81be02", "f91cc38", "aa0b3d0"))
    if progress or sys.argv[4].startswith("5c339a4"):
        import gip_diagnostics, gip_history
        check_boundaries(True)
        # Keep the pre-update schema and both segments from the installed
        # release. Seed distinct partial streaks while waiting for IPv6.
        for family in ("6", "4"):
            gip_history.health(state, "开始", family=family)
            verdict = "PARTIAL"
            if progress:
                # Partial action completion can still produce a valid region sample.
                from datetime import datetime, timezone, timedelta
                now = datetime.now(timezone.utc)
                if family == "4":
                    verdict = "OK"
                for age in ((36, 24, 12, 0) if family == "4" else (0,)):
                    country = "US" if family == "4" else ""
                    source = "footer_ip" if country else "redirect"
                    gip_history.append_record(state, dict(
                        ts=(now - timedelta(hours=age)).isoformat(), region="AUTO-US", ip_version=family,
                        target="US", expected_country="US", route="dual", location_source="ip",
                        exit_id=family * 16, session="partial", verdict=verdict,
                        jump=country, yt_premium="US", yt_music=country,
                        signals={"google": {"source": source}}))
            gip_history.health(state, "部分完成", family=family, verdict=verdict, evidence=True)
            gip_diagnostics.record(state, family)
            if family == "6":
                gip_history.rotate(state / gip_diagnostics.TURNS, 1)
        snapshot = gip_history.read_health(state)
        snapshot["dual"]["4"]["partials"] = 18
        snapshot["dual"]["6"]["partials"] = 176
        gip_history.save_json(state / gip_history.HEALTH, snapshot)
    elif sys.argv[4].startswith("4aa2798"):
        check_boundaries(False)
    elif sys.argv[4].startswith("22b3082"):
        assert step == (hk, False)
        assert gip_compat.search_redirect(src, src, wrapped)[0] == (hk, False)
        for response, _ in locale_cases:
            assert gip_compat.search_redirect(src, src, response) == (None, "locale")
    elif sys.argv[4].startswith("4d2eb9e"):
        assert step == (hk, False)
        assert gip_compat.search_redirect(src, src, wrapped) == (None, "path")
    else:
        assert step is None
    region = reanchor.load_regions()["US-Los_Angeles"]
    if progress:
        region.update(code="AUTO-US", location_source="ip", expected_country="US")
    for family, profile in (("6", 3), ("4", 0)):
        os.environ.update(REANCHOR_MANAGED="1", GIP_DUAL_FAMILY=family)
        _, name, preset, ua, _ = reanchor_upstream.PERSONAS[profile]
        store = identity_state.publish(state, region, family * 16, family, profile=name)
        store(dict(ua=hashlib.sha256(ua.encode()).hexdigest(), ja3=family * 32, preset=preset))
else:
    check_boundaries(True)
    assert step == (hk, False)
    assert gip_compat.search_redirect(src, src, headers) == (step, "extra")
    assert gip_compat.search_redirect(src, src, wrapped)[0] == (hk, False)
    for response, expected in locale_cases:
        assert gip_compat.search_redirect(src, src, response)[0] == (expected, False)
PY
}
for release in bb2f986c00b926b43e4bad86736c531729d90e78 \
               4d2eb9e9c7de50dac154ab08984cb4e39d54e352 \
               22b30825e70368e36ca484274faa5ba3fdf089db \
               4aa2798067c6fc9861bc447300ba7121055e8a67 \
               "$dual_health_release" "$dual_recovery_release" "$dual_progress_release" "$search_page_release"; do
    install_cli_release "$release"
    start_waiting_job
    gip compat on
    seed_compat_preference
    redirect_fixture before
    if has_progress_fixture "$release"; then
        worker cat "$state/probe_history.jsonl" > /root/expected-probe_history.jsonl
    fi
    if [[ $release == "$dual_progress_release" || $release == "$search_page_release" ]]; then
        gip status > /root/previous-progress
        grep -E '^IPv[46]  连续达标 ' /root/previous-progress > /root/expected-progress
        test "$(wc -l < /root/expected-progress)" -eq 2
    fi
    preserved=("${identity_files[@]}" compat.json anonymous-preferences.json)
    if has_health_fixture "$release"; then
        preserved+=(health.json dual_turns.jsonl.1 dual_turns.jsonl)
    fi
    for file in "${preserved[@]}"; do worker cat "$state/$file" > "/root/before-$file"; done
    update_to_candidate
    check_waiting_job
    redirect_fixture after
    for file in "${preserved[@]}"; do worker cmp "$state/$file" - < "/root/before-$file"; done
    gip identity --offline > /root/identity-check
    grep -qF win-chrome /root/identity-check
    grep -qF iphone-safari /root/identity-check
    gip diagnose > /root/gip-diagnostic
    grep -F '脱敏诊断结束' /root/gip-diagnostic
    if has_health_fixture "$release"; then
        grep -E '^IPv4 .*连续部分完成 18( |$)' /root/gip-diagnostic
        grep -E '^IPv6 .*连续部分完成 176( |$)' /root/gip-diagnostic
        echo "Verified ${release:0:7} retained both partial streaks and both dual turn history segments."
    fi
    if has_progress_fixture "$release"; then
        gip status > /root/gip-progress-status
        grep -F '下次启动 IPv6' /root/gip-progress-status
        grep -F '连续部分完成 18' /root/gip-progress-status
        grep -F '连续部分完成 176' /root/gip-progress-status
        for view in /root/gip-progress-status /root/gip-diagnostic; do
            grep -F '双栈保养模式进度' "$view"
            grep -F 'IPv4  连续达标 36 小时 00 分  剩余 36 小时 00 分  进度 50%' "$view"
            grep -F 'IPv6  连续达标 0 小时 00 分  剩余 72 小时 00 分  进度 0%' "$view"
            grep -F 'Google 跳转未取得国家' "$view"
        done
        if [[ $release == "$dual_progress_release" || $release == "$search_page_release" ]]; then
            grep -E '^IPv[46]  连续达标 ' /root/gip-progress-status > /root/current-progress
            cmp /root/expected-progress /root/current-progress
            grep -F '上游判据回放' /root/gip-diagnostic
            grep -F '按版本' /root/gip-diagnostic
            grep -F '版本未知' /root/gip-diagnostic
            grep -F '本机版本尚无本线路记录' /root/gip-diagnostic
            worker python3 -I -B - "$src" "$REV" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import gip_observations
row = {}
gip_observations.tag_revision(row, Path(sys.argv[1]))
assert row == {"revision": sys.argv[2]}
PY
            if grep -Eq "AUTO-US|4444444444444444|6666666666666666|gip-fixture-only|${REV:0:12}|${release:0:12}" /root/gip-diagnostic; then
                echo "Private fields leaked from old history into diagnostics"
                exit 1
            fi
        fi
        # Reading new diagnostics must not modify the restored state.
        for file in "${preserved[@]}"; do worker cmp "$state/$file" - < "/root/before-$file"; done
        echo "Verified ${release:0:7} live upgrade, maintenance progress in status and diagnose, unchanged state."
    fi
    check_waiting_job
    gip uninstall
    check_clean
    echo "Verified ${release:0:7} live upgrade, HK search metadata and wrapper locales, ordinary second hop and protected stop, unchanged dual identities, preferences, deadline, next slot, history and clean uninstall."
done

# The old logs command printed worker.log last, so a previous stop appeared
# after the actions of a running job. Upgrade between IPv4 and IPv6 slots.
install_cli_release 42e22a9bfb789ae48eb10fbae3a863117bc336bc
start_waiting_job
worker bash -c 'umask 077; cat >> "$1"' _ "$runtime/worker.log" <<'LOG'
2026-12-20T11:44:33.209510+00:00 IPv6 运行退出码 3，已停止
LOG
worker bash -c 'umask 077; cat >> "$1"' _ "$state/reanchor.log" <<'LOG'
[2026-12-20 11:44:32 UTC] [ERROR] [AUTO-US] 常规请求全部失败 0/8，重定向 8 次，未探测地区，已停止。
[2026-12-20 12:42:46 UTC] [EXEC ] [AUTO-US] 动作[6/7] maps     HTTP 200
LOG
update_to_candidate
log_snapshot() (
    cd "$runtime"
    local paths=(worker.log state/reanchor.log active.lock resume.json until schedule.txt state/offline-calls)
    stat -c '%n %i %y' "${paths[@]}"
    sha256sum "${paths[@]}"
)
log_snapshot > /root/before-logs
gip logs > /root/merged-logs
gip logs --current > /root/current-logs
log_snapshot > /root/after-logs
cmp /root/before-logs /root/after-logs
python3 -I -B - <<'PY'
from pathlib import Path
merged = Path("/root/merged-logs").read_text(encoding="utf-8")
current = Path("/root/current-logs").read_text(encoding="utf-8")
assert "后台运行中" in merged
stop = "IPv6 运行退出码 3"
assert merged.index("常规请求全部失败 0/8") < merged.index(stop) < merged.index("动作[6/7]")
assert merged.count(stop) == 1 and any("历史" in line and stop in line for line in merged.splitlines())
assert stop not in current and "常规请求全部失败 0/8" not in current
PY
check_waiting_job_and_remove
echo "Verified gip logs update from 42e22a9, chronological history, current-only filtering, unchanged live schedule, logs and cleanup."

# Reproduce a legacy protection stop. Capture the end as an operator could
# from the original start output. The old supervisor deletes its own copy.
install_cli_release 8b4bf63364f8a363eff1c77ffd107ee61dcd682f
service_uid=$(id -u "$account")
seed_history
dual_args=(--dual-stack --expect-country US --share-coordinates)
cat > /root/offline-resume-worker <<'PY'
import os, sys
from pathlib import Path
state = Path(os.environ["REANCHOR_HOME"])
family = os.environ["GIP_DUAL_FAMILY"]
assert "--ipv" + family in sys.argv and "--share-coordinates" in sys.argv
assert sys.argv[sys.argv.index("--expect-country") + 1] == "US"
with (state / "resume-calls").open("a") as stream:
    print(family, file=stream)
raise SystemExit(0 if (state / "allow-success").exists() else 3)
PY
substitute_resume_worker() {
    worker cat "$src/reanchor.py" > /root/release-worker
    worker bash -c 'cat > "$1"' _ "$src/reanchor.py" < /root/offline-resume-worker
}
restore_resume_worker() {
    worker bash -c 'cat > "$1"' _ "$src/reanchor.py" < /root/release-worker
}
await_protected_stop() {
    for _ in {1..100}; do
        if test -s "$runtime/halted" && test ! -e "$runtime/resume.json" && test ! -e "$runtime/until"; then
            break
        fi
        sleep .1
    done
    gip status | grep -F '已保护停止'
    test ! -e "$runtime/resume.json"
    test ! -e "$runtime/until"
}
check_manual_only() {
    test "$(worker stat -c %U:%a "$runtime/last-plan.json")" = "$account:600"
    test ! -e "$runtime/resume.json"
    gip _resume
    gip status > /root/idle-after-timer
    if grep -F '后台运行中' /root/idle-after-timer; then echo 'Auto-started a stopped job'; exit 1; fi
    test ! -e "$runtime/resume.json"
}
substitute_resume_worker
gip start 14 "${dual_args[@]}" | tee /root/legacy-start
deadline=$(grep -oE '[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}\+00:00' /root/legacy-start)
test -n "$deadline"
await_protected_stop
test ! -e "$runtime/last-plan.json"
restore_resume_worker
update_to_candidate
test "$(worker git --no-optional-locks -C "$src" rev-parse HEAD)" = "$REV"
gip status | grep -F '已保护停止'
substitute_resume_worker
if gip resume; then echo 'Invented a lost legacy plan'; exit 1; fi
if gip resume --until 2000-01-01T00:00:00+00:00 "${dual_args[@]}"; then echo 'Resumed an expired plan'; exit 1; fi
test "$(worker cat "$state/resume-calls")" = 4
gip resume --until "$deadline" "${dual_args[@]}"
await_protected_stop
check_manual_only
worker touch "$state/allow-success"
gip resume
for _ in {1..100}; do
    worker grep -q '下次启动 IPv' "$runtime/schedule.txt" && break
    sleep .1
done
worker grep -F '下次启动 IPv' "$runtime/schedule.txt"
test "$(worker cat "$runtime/until")" = "$deadline"
test "$(worker wc -l < "$state/resume-calls")" = 3
worker cat "$runtime/schedule.txt" > /root/saved-slot
gip stop
check_manual_only
gip resume
gip status | grep -F '后台运行中'
worker cmp "$runtime/schedule.txt" - < /root/saved-slot
test "$(worker cat "$runtime/until")" = "$deadline"
test "$(worker wc -l < "$state/resume-calls")" = 3
gip stop
restore_resume_worker
gip uninstall
check_clean
echo "Verified gip update from 8b4bf63 after protection stop, explicit UTC recovery, manual resume, retained slot, no automatic restart and clean uninstall."
unlink /usr/bin/systemctl
rmdir /run/systemd/system

install_app
check_compat_default
test ! -e "$src/.google-ip-vps/.browser-ready"
test ! -e "$src/.google-ip-vps/browsers"
rc=0
offline=$(gip identity --offline) || rc=$?
[[ "$rc" == 0 || ( "$rc" == 4 && "$offline" == *'HTTP 语言与配置    无法确定'* ) ]]
[[ "$offline" == *'仅检查 HTTP，未启动浏览器'* ]]
gip keywords us | grep -F '国家 US 本地种子 100'
gip quality | grep -F '暂无地区采样记录'
test "$(command -v gip)" = "$launcher"
test "$(stat -c %u "$launcher" "$base")" = "$(printf '0\n0')"
test "$(stat -c %U "$src")" = "$account"
test "$(passwd -S "$account" | cut -d' ' -f2)" = L
test "$(getent passwd "$account" | cut -d: -f7)" = /usr/sbin/nologin
test "$(runuser -u "$account" -- git --no-optional-locks -C "$src" rev-parse HEAD)" = "$REV"
if command -v sudo; then echo 'Unexpected sudo dependency'; exit 1; fi
identity=$(getent passwd "$account")
service_uid=$(id -u "$account")
owner_inode=$(stat -c '%d:%i' "$base/owner.json")
install_app
test "$owner_inode" = "$(stat -c '%d:%i' "$base/owner.json")"
test "$identity" = "$(getent passwd "$account")"
# Never consume an unregistered checkpoint even when it has the expected name and mode.
mv "$base/.owner.removing" "$base/original"
printf 'preserve\n' > "$base/.owner.removing"
chmod 600 "$base/.owner.removing"
if gip status; then echo 'Accepted a replaced checkpoint'; exit 1; fi
test "$(cat "$base/.owner.removing")" = preserve
mv "$base/.owner.removing" /tmp/retained-checkpoint
mv "$base/original" "$base/.owner.removing"
# Simulate loss of the post-checkout checkpoint. The same registered inode must resume.
source_identity=$(stat -c '%d:%i' "$src")
python3 -I -B - <<'PY'
import json
from pathlib import Path
marker = Path("/var/lib/google-ip/owner.json")
data = json.loads(marker.read_text())
data["phase"] = "cloning"
# Simulate the old format, before checkpoint slots and the per-install tag.
data.pop("tag", None)
for phase, identity in data.pop("checkpoints").items():
    path = marker.parent / (".owner." + phase)
    info = path.lstat()
    assert [info.st_dev, info.st_ino] == identity
    path.unlink()
marker.write_text(json.dumps(data))
PY
printf '0\n' | script -qec 'cat /tmp/bootstrap | bash -s -- --light --revision "$REV"' /dev/null > /tmp/gip-tty
test "$(stat -c '%d:%i' "$src")" = "$source_identity"
grep -F 'Google IP 地区检查' /tmp/gip-tty
test "$identity" = "$(getent passwd "$account")"
gip status
bash --noprofile --norc -c 'gip status'
printf '9\n0\n0\n' | gip menu
gip menu </dev/null
test -x "$launcher"
test -d "$src"
mv "$src" "$src.saved"
mkdir "$src"
chown "$account" "$src"
if gip status; then echo 'Accepted a replaced checkout'; exit 1; fi
rmdir "$src"
mv "$src.saved" "$src"

# Exercise the real CLI and replace only the worker, restoring its original bytes.
cp "$src/reanchor.py" /tmp/worker-original
cat > "$src/reanchor.py" <<'PY'
import grp
import os
from pathlib import Path
import pwd

account = pwd.getpwnam("gip-runner")
uid, gid = account.pw_uid, account.pw_gid
assert uid > 0 and gid > 0 and grp.getgrnam("gip-runner").gr_gid == gid
assert os.getresuid() == (uid,) * 3 and os.getresgid() == (gid,) * 3
assert set(os.getgroups()) <= {gid}
assert Path.home().is_relative_to(Path(account.pw_dir))
assert not {"ROOT_ENV_MARKER", "SSH_AUTH_SOCK", "GIT_ASKPASS"}.intersection(os.environ)
status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
assert int(status["CapEff"], 16) == int(status["CapPrm"], 16) == 0
assert int(status["NoNewPrivs"]) == 1
print("Verified service UID, groups, privileges and environment.")
PY
ROOT_ENV_MARKER=fixture SSH_AUTH_SOCK=/root/example GIT_ASKPASS=/root/example gip regions |
    grep -F 'Verified service UID, groups, privileges and environment.'
cat /tmp/worker-original > "$src/reanchor.py"
cp "$launcher" /tmp/verified-manager
python3 -I -B - <<'PY'
import runpy
import subprocess
from unittest.mock import patch

manager = runpy.run_path("/tmp/verified-manager")
original = subprocess.run
def interrupt_after_userdel(cmd, **options):
    result = original(cmd, **options)
    if cmd[0] == "/usr/sbin/userdel":
        raise InterruptedError("simulated partial teardown")
    return result

with patch.object(subprocess, "run", interrupt_after_userdel):
    try:
        manager["manage"](["uninstall"])
    except InterruptedError as exc:
        assert str(exc) == "simulated partial teardown"
    else:
        raise AssertionError("missing teardown checkpoint")
PY
if getent passwd "$account"; then exit 1; fi
test -x "$launcher"
gip uninstall
check_clean
python3 -I -B - <<'PY'
import runpy
from unittest.mock import patch
manager = runpy.run_path("/tmp/verified-manager")
with patch("subprocess.check_output", return_value=b"gip-runner P"):
    try:
        manager["manage"](["--provision", "--light"])
    except SystemExit as exc:
        assert "未锁定" in str(exc)
    else:
        raise AssertionError("missing account lock check")
PY
check_clean
python3 -I -B - <<'PY'
# Force immediate process exits at successive first-install checkpoints.
# No network or git command may run before the last checkpoint is published.
import grp
import json
import os
from pathlib import Path
import pwd
import runpy
import subprocess
from unittest.mock import patch

assert os.getuid() == 0 and Path("/.dockerenv").is_file()
manager = runpy.run_path("/tmp/verified-manager")
args = ["--provision", "--light", os.environ["REV"], "yes"]
base, home, source = (manager[k] for k in ("BASE", "HOME", "SRC"))
command, marker = manager["COMMAND"], manager["RECORD"]
run, chown, replace = subprocess.run, os.chown, Path.replace

def interrupt(step):
    def cut(name):
        if step == name:
            os._exit(86)

    def after_command(cmd, **kwargs):
        result = run(cmd, **kwargs)
        if cmd[0] == "/usr/bin/mv":
            cut("base" if cmd[-1] == base else "command")
        if cmd[0] == "/usr/sbin/useradd":
            cut("account")
        return result

    def after_chown(path, *ids):
        chown(path, *ids)
        if path == source:
            cut("source")

    def at_checkpoint(path, target):
        assert target == marker
        if step in ("removing", "retiring") and path == manager["CHECKPOINTS"][step]:
            path.write_bytes(b'{"phase":')
            cut(step)
        cut("draft")
        result = replace(path, target)
        cut("cloning")
        return result

    pid = os.fork()
    if pid == 0:
        with (patch.object(subprocess, "run", after_command), patch.object(os, "chown", after_chown),
              patch.object(Path, "replace", at_checkpoint)):
            manager["manage"](["uninstall"] if step in ("removing", "retiring") else args)
        os._exit(1)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 86, step

def refused(reason):
    try:
        manager["manage"](args)
    except SystemExit as exc:
        assert reason in str(exc), str(exc)
    else:
        raise AssertionError("unexpected adoption")

interrupt("base")
record = json.loads(marker.read_text())
assert record["phase"] == "preparing" and not command.exists()
assert manager["lookup"](pwd.getpwnam) is None
run(["/usr/sbin/useradd", "-r", "-U", "-M", "-s", manager["SHELL"], "-d", home, manager["ACCOUNT"]], check=True)
unrelated = pwd.getpwnam(manager["ACCOUNT"])
refused("账号或组信息已变化")
assert pwd.getpwnam(manager["ACCOUNT"]) == unrelated
run(["/usr/sbin/userdel", manager["ACCOUNT"]], check=True)
if manager["lookup"](grp.getgrnam):
    run(["/usr/sbin/groupdel", manager["ACCOUNT"]], check=True)
interrupt("account")
user = pwd.getpwnam(manager["ACCOUNT"])
assert user.pw_gecos == record["tag"]
interrupt("source")
assert source.stat().st_uid == user.pw_uid and home.stat().st_uid == 0
source.rename(home / "kept")
source.mkdir()
refused("目录已变化")
source.rmdir()
(home / "kept").rename(source)
interrupt("command")
assert command.is_file()
interrupt("draft")
assert json.loads(marker.read_text()) == record
interrupt("cloning")
done = json.loads(marker.read_text())
assert done["phase"] == "cloning" and done["ids"] == [user.pw_uid, user.pw_gid]
assert done["source"] == record["source"] and done["launcher"] == record["launcher"]
assert not any(source.iterdir()) and not manager["DRAFT"].exists()
print("Verified recovery across six root install checkpoints without adopting unrelated accounts or directories.")
interrupt("removing")
assert json.loads(marker.read_text()) == done and not source.exists()
interrupt("retiring")
assert json.loads(marker.read_text())["phase"] == "removing" and not home.exists()
assert command.is_file() and pwd.getpwnam(manager["ACCOUNT"]) == user
print("Verified partial writes before both root uninstall checkpoints.")
PY
gip uninstall
check_clean
install_app
printf '9\n9\n' | gip menu
check_clean
install_app
printf 'preserve\n' > "$src/personal-file"
if gip uninstall; then echo 'Unexpected finalization with extra file'; exit 1; fi
test "$(cat "$src/personal-file")" = preserve
test -x "$launcher"
getent passwd "$account" >/dev/null
# Simulate the administrator moving retained files to a backup before retrying.
mv "$src" /tmp/retained-source
gip uninstall
check_clean
# Only this disposable container changes its test directory permissions.
chmod g+w /usr/local/bin
install_app
test ! -e "$launcher"
test "$(command -v gip)" = /usr/local/sbin/gip
gip status
gip uninstall
check_clean
git --version
python3 -I -B -c 'import venv, ensurepip'
echo "Verified root install without sudo, conflict protection, repair and both uninstall paths."
CONTAINER
