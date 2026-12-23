#!/usr/bin/env bash
# The container has no host mounts, Docker socket, GitHub credentials or extra capabilities.
set -euo pipefail
test "$GITHUB_ACTIONS" = true
test "$GITHUB_SHA" = "$(git rev-parse HEAD)"
minimal() {
cat <<'CONTAINER'
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get -qq update
apt-get -qq -y --no-install-recommends install sudo curl ca-certificates openssl >/dev/null
# Bootstrap a disposable sudo user only inside this container.
mkdir /tmp/skel
useradd -m -k /tmp/skel -s /bin/bash tester
echo 'tester ALL=(root) NOPASSWD: /usr/bin/apt-get update, /usr/bin/apt-get -y --no-remove --no-install-recommends install *, /usr/bin/python3 -I -B -c *' > /etc/sudoers.d/gip-test
chmod 0440 /etc/sudoers.d/gip-test
visudo -cf /etc/sudoers.d/gip-test
runuser -u tester -- env HOME=/home/tester PATH=/usr/local/bin:/usr/bin:/bin bash -se <<'TEST'
set -euo pipefail
cd "$HOME"
test -z "$(ls -A)"
if command -v git; then echo 'Expected a minimal image without git'; exit 1; fi
curl -fsSL --retry 3 "https://raw.githubusercontent.com/ones20250/google_ip/$REV/install.sh" > /tmp/bootstrap
echo "$DIGEST  /tmp/bootstrap" | sha256sum -c -
previous=0ad0a1b847e5457df6875f23595bb3d904deb53d
curl -fsSL --retry 3 "https://raw.githubusercontent.com/ones20250/google_ip/$previous/install.sh" > /tmp/previous
echo "e82e804205b8aef3114c5b1406a038df2846cdfdcb8267b4fa9d5103f833c789  /tmp/previous" | sha256sum -c -
cat /tmp/previous | bash -s -- --no-menu --revision "$previous"
test "$(command -v gip)" = /usr/local/bin/gip
test "$(stat -c %u /usr/local/bin/gip)" = 0
test "$(git --no-optional-locks -C google-ip rev-parse HEAD)" = "$previous"
gip autostart off
runtime=$HOME/google-ip/.google-ip-vps
echo preserved > "$runtime/state/upgrade-marker"
curl -fsSL --retry 3 "https://raw.githubusercontent.com/ones20250/google_ip/$REV/update.sh" > /tmp/update.sh
echo "$UPDATE_DIGEST  /tmp/update.sh" | sha256sum -c -
cat /tmp/update.sh | bash -s -- --revision "$REV"
test "$(git --no-optional-locks -C google-ip rev-parse HEAD)" = "$REV"
cat /tmp/bootstrap | bash -s -- --no-menu --revision "$REV"
test "$(cat "$runtime/state/upgrade-marker")" = preserved
gip autostart | grep -F '开机自启已关闭'
gip status | grep -F '已安装，后台未运行'
test ! -e "$runtime/resume.json"
test ! -e "$runtime/until"
printf '18\n19\n0\n0\n' | gip menu > /tmp/menu-update
grep -F '当前版本' /tmp/menu-update
grep -F '最新版本' /tmp/menu-update
test "$(git --no-optional-locks -C google-ip rev-parse HEAD)" = "$REV"
echo "Verified ordinary-user update, disabled autostart, idle status, state retention and menu cancellation."
gip status
test ! -e "$HOME/google-ip/.google-ip-vps/browsers"
rc=0
offline=$(gip identity --offline) || rc=$?
[[ "$rc" == 0 || ( "$rc" == 4 && "$offline" == *'HTTP 语言与配置    无法确定'* ) ]]
[[ "$offline" == *'仅检查 HTTP，未启动浏览器'* ]]
gip keywords US | grep -F '国家 US 本地种子 100'
gip quality | grep -F '暂无地区采样记录'
"$HOME/google-ip/.google-ip-vps/venv/bin/python" -I -B "$HOME/google-ip/tests/linux_dual.py"
"$HOME/google-ip/.google-ip-vps/venv/bin/python" -I -B "$HOME/google-ip/tests/linux_redirects.py"
"$HOME/google-ip/.google-ip-vps/venv/bin/python" -I -B "$HOME/google-ip/tests/linux_identity_tls.py"
python3 -I -B "$HOME/google-ip/tests/linux_cycle.py"
test -x /usr/local/bin/gip
test -f "$HOME/google-ip/.google-ip-vps/.ready"
test ! -e "$HOME/google-ip/.google-ip-vps/state/probe_history.jsonl"
# Exercise real apt download, architecture verification and private extraction.
python3 -I -B - <<'PY'
import os
from pathlib import Path
import platform
import sys
base = Path.home() / "google-ip"
sys.path.insert(0, str(base))
import vps_libs
runtime = base / ".google-ip-vps"
arch = vps_libs._ARCHES[platform.machine()]
vps_libs._extract(runtime, vps_libs._candidate("libatomic.so.1", arch[0]), arch)
vps_libs.configure(runtime)
assert (Path(os.environ["LD_LIBRARY_PATH"]) / "libatomic.so.1").is_file()
PY
# Snapshot the tested light install before removal, for an offline cold boot.
cp -a "$HOME/google-ip" /tmp/gip-snapshot
gip uninstall
hash -r
test ! -e /usr/local/bin/gip
test -z "$(ls -A)"
git --version
python3 -I -B -c 'import venv, ensurepip'
echo "Verified apt bootstrap, private native library, system gip removal and preserved shared packages."
TEST
CONTAINER
cat tests/linux_reboot.sh
}
minimal | docker run --rm -i --cpus=1 --memory=1g --memory-swap=1g \
    -e "REV=$GITHUB_SHA" -e "DIGEST=$(sha256sum install.sh | cut -d' ' -f1)" \
    -e "UPDATE_DIGEST=$(sha256sum update.sh | cut -d' ' -f1)" \
    ubuntu:22.04 bash -se
