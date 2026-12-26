#!/usr/bin/env bash
# Use a fresh runner's isolated HOME. The bootstrap must match the tested revision.
set -euo pipefail
# Compare the host's exported settings, symlink targets and file contents without logging them.
host_region_digest() {
  python3 -I -B - <<'PY'
import hashlib, os
from pathlib import Path

settings = sorted((k, v) for k, v in os.environ.items()
                  if k in {"LANG", "LANGUAGE", "TZ", "TZDIR"} or k.startswith("LC_"))
files = []
for name in ("/etc/localtime", "/etc/timezone", "/etc/default/locale", "/etc/locale.conf"):
    path = Path(name)
    files.append((name, os.readlink(path) if path.is_symlink() else None,
                  path.read_bytes() if path.is_file() else None))
print(hashlib.sha256(repr((settings, files)).encode()).hexdigest())
PY
}
if (( $# )); then
  [[ $# == 1 && $1 == --host-region-digest ]] || exit 2
  host_region_digest
  exit 0
fi
before_region=$(host_region_digest)
src="$PWD"
work="$(mktemp -d "$RUNNER_TEMP/google-ip-check.XXXXXXXX")"
export HOME="$work/home"
mkdir -m 700 "$HOME"
export PATH="$HOME/.local/bin:$PATH"
unset XDG_CACHE_HOME XDG_CONFIG_HOME XDG_DATA_HOME XDG_STATE_HOME
export RECORD_PIDS="$work/processes"
curl -fsSL --retry 3 "https://raw.githubusercontent.com/ones20250/google_ip/$GITHUB_SHA/install.sh" > "$work/bootstrap"
cmp "$src/install.sh" "$work/bootstrap"
# Even an otherwise pristine single-commit checkout can contain private Git state.
git clone --quiet --depth 1 --no-tags "file://$src" "$HOME/google-ip"
git -C "$HOME/google-ip" remote set-url origin https://github.com/ones20250/google_ip.git
printf 'private fixture\n' > "$HOME/google-ip/.git/hooks/local-only"
if bash "$work/bootstrap" --no-menu --revision "$GITHUB_SHA"; then
  echo 'Bootstrap adopted an unregistered checkout'
  exit 1
fi
test ! -e "$HOME/google-ip/.google-ip-vps"
grep -q 'private fixture' "$HOME/google-ip/.git/hooks/local-only"
mv "$HOME/google-ip" "$work/manual"
if bash "$work/bootstrap" --light --browser --no-menu --revision "$GITHUB_SHA"; then
  echo 'Accepted conflicting installation options'
  exit 1
fi
test ! -e "$HOME/google-ip"
cat "$work/bootstrap" | bash -s -- --no-menu --revision "$GITHUB_SHA"
test "$(command -v gip)" = "$HOME/.local/bin/gip"
test "$(git --no-optional-locks -C "$HOME/google-ip" rev-parse HEAD)" = "$GITHUB_SHA"
gip status
bash --noprofile --norc -c 'gip status'
printf '4\n0\n' | script -qec gip /dev/null | tee "$work/menu"
grep -F 'Google IP 地区检查' "$work/menu"
grep -F '已安装，后台未运行' "$work/menu"
runtime="$HOME/google-ip/.google-ip-vps"
test ! -e "$runtime/.browser-ready"
test ! -e "$runtime/browsers"
test ! -e "$runtime/native"
"$runtime/venv/bin/python" -I -B -c 'from importlib.util import find_spec; assert not find_spec("playwright") and not find_spec("greenlet")'
rc=0
gip identity --offline --browser > "$work/no-browser" 2>&1 || rc=$?
test "$rc" = 4
grep -F '菜单 8' "$work/no-browser"
rc=0
gip identity --offline > "$work/offline" || rc=$?
cat "$work/offline"
[[ "$rc" == 0 || "$rc" == 4 ]]
if [[ "$rc" == 4 ]]; then grep -F 'HTTP 语言与配置    无法确定' "$work/offline"; fi
grep -F '离线自检' "$work/offline"
grep -F '仅检查 HTTP，未启动浏览器' "$work/offline"
grep -F 'HTTP UA 与配置    一致' "$work/offline"
gip keywords US | grep -F '国家 US 本地种子 100'
gip keywords IT | grep -F '国家 IT 本地种子 16'
if gip keywords 'US/../../'; then echo 'Unvalidated country argument'; exit 1; fi
if gip quality --browser; then echo 'Unexpected browser argument'; exit 1; fi
printf '15\n16\n0\n' | gip menu > "$work/diagnostics"
grep -F '词库状态（本机离线' "$work/diagnostics"
grep -F '全部适配国家及地区种子覆盖 71/71' "$work/diagnostics"
grep -F '缺少地图设施词的全部适配语言 0 种' "$work/diagnostics"
grep -F '暂无地区采样记录' "$work/diagnostics"
test ! -e "$runtime/state/kw_US.json"
test ! -e "$runtime/browsers"
gip upstream regions > "$work/regions"
cd "$HOME/google-ip"
grep -F 'US-Los_Angeles' "$work/regions"
./vps.sh run --lat 34.0522 --lon -118.2437 --gl US --dry-run --actions 1
printf '8\n0\n' | gip menu
test -f "$runtime/.browser-ready"
test -d "$runtime/browsers"
test -x "$runtime/venv/bin/playwright"
# Repairing the HTTP environment must preserve an existing optional installation.
gip install --light
test -f "$runtime/.browser-ready"
rc=0
gip identity --offline > "$work/http-only" || rc=$?
[[ "$rc" == 0 || "$rc" == 4 ]]
if [[ "$rc" == 4 ]]; then grep -F 'HTTP 语言与配置    无法确定' "$work/http-only"; fi
grep -F '仅检查 HTTP，未启动浏览器' "$work/http-only"
if grep -F '浏览器请求与页面 UA' "$work/http-only"; then exit 1; fi
rc=0
gip identity --browser --offline > "$work/combined" || rc=$?
[[ "$rc" == 0 || "$rc" == 3 || "$rc" == 4 ]]
grep -F '浏览器请求与页面 UA    一致' "$work/combined"
grep -F 'HTTP UA 与配置    一致' "$work/combined"
echo "Verified light default, manual add-on, HTTP-only identity and explicit browser checks."
# The same real Chromium executable as production, with every page fulfilled by a fixture.
(
  export REANCHOR_BROWSER_TEST=1 PLAYWRIGHT_BROWSERS_PATH="$runtime/browsers" TMPDIR="$runtime/tmp"
  export HOME="$runtime/profile"
  if test -d "$runtime/native"; then export LD_LIBRARY_PATH="$runtime/native"; fi
  "$runtime/venv/bin/python" -I -B -m unittest discover -s tests -p 'test_identity.py' -v
  "$runtime/venv/bin/python" -I -B -m unittest discover -s tests -p 'test_browser_check.py' -v
  "$runtime/venv/bin/python" -I -B -m unittest discover -s tests -p 'test_rendered_search.py' -v
)
test ! -e "$runtime/state/probe_history.jsonl"

# In this disposable clone only, substitute a worker that holds an offline browser open.
# Write process IDs for post-uninstall assertions only. Never signal a PID from this file.
cat > reanchor.py <<'PY'
import os
from pathlib import Path
import time
from playwright.sync_api import sync_playwright

def descendants(pid):
    yield pid
    for children in Path(f"/proc/{pid}/task").glob("*/children"):
        try:
            pids = children.read_text().split()
        except FileNotFoundError:
            continue
        for child in pids:
            yield from descendants(int(child))

with sync_playwright() as pw:
    browser = pw.chromium.launch(chromium_sandbox=True)
    page = browser.new_page()
    page.set_content("<h1>Offline cleanup check</h1>")
    assert page.title() == ""
    processes = list(descendants(os.getpid()))
    assert len(processes) >= 3
    Path(os.environ["RECORD_PIDS"]).write_text(" ".join(map(str, processes)))
    time.sleep(60)
PY
./vps.sh start --region US-Los_Angeles --browser --interval-minutes 25 --jitter-seconds 90
./vps.sh status | grep -F "持续运行"
gip quality | grep -F '运行质量（本机离线'
if gip browser-uninstall; then echo 'Removed a busy browser'; exit 1; fi
test -f "$runtime/.browser-ready"
for n in {1..150}; do
  if test -s "$RECORD_PIDS"; then break; fi
  sleep 0.1
done
if ! test -s "$RECORD_PIDS"; then
  ./vps.sh logs
  ./vps.sh stop
  exit 1
fi
# Restore the exact original contents before checking clean-checkout removal.
cat "$src/reanchor.py" > reanchor.py
gip keywords US | grep -F '国家 US 本地种子 100'
gip status | grep -F '后台运行中'
cd "$HOME"
gip uninstall
hash -r
if command -v gip; then echo "Launcher still present"; exit 1; fi
test ! -e "$HOME/google-ip"
for pid in $(cat "$RECORD_PIDS"); do
  test ! -d "/proc/$pid" || { echo "Test child still present: $pid"; exit 1; }
done
test -z "$(ls -A "$HOME")" || { ls -A "$HOME"; exit 1; }
echo "Verified empty test HOME and no recorded worker or browser processes after uninstall."
after_region=$(host_region_digest)
test "$before_region" = "$after_region"
echo "Verified unchanged host timezone and locale after user install, browser checks and uninstall."
