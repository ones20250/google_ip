#!/usr/bin/env bash
# Appended to linux_minimal.sh inside its disposable Ubuntu container only.
# No host mounts, KVM, guest network or reboot commands. Power off only our own QEMU.
set -euo pipefail
test -f /.dockerenv
test -f /tmp/gip-snapshot/.google-ip-vps/checkout.json
test ! -e /usr/local/bin/gip
disk=$(mktemp -d /tmp/gip-vm.XXXXXXXX)
cd "$disk"
apt-get -qq -y --no-install-recommends install systemd systemd-sysv dbus >/dev/null
visudo -cf /etc/sudoers.d/gip-test
mkdir -p guest/{dev,proc,sys,tmp,run,home/tester,root,var/tmp,var/lib/dbus,var/log}
chmod 1777 guest/{tmp,var/tmp}
cp -a /bin /sbin /lib /lib64 /usr /etc guest/
for tool in lib/systemd/systemd usr/bin/{systemctl,sudo,python3,setpriv,cmp}; do
    test -x "guest/$tool"
done
systemd-machine-id-setup --root="$disk/guest"
test -s guest/etc/machine-id
ln -s /etc/machine-id guest/var/lib/dbus/machine-id
chown tester:tester guest/home/tester
cp -a /tmp/gip-snapshot guest/home/tester/google-ip
# The launcher's inode must be registered on the guest filesystem, not overlayfs.
unlink guest/home/tester/google-ip/.google-ip-vps/launcher.json
# Launch the test harness under a real system manager on both boots. Only the
# harness is preinstalled. The application itself must register its own timer.
units=guest/etc/systemd/system
mkdir -p "$units/multi-user.target.wants"
cat >"$units/gip-check.service" <<'UNIT'
[Unit]
Description=Offline gip cold boot test
After=basic.target timers.target
[Service]
Type=simple
ExecStart=/bin/bash /gip-check
StandardOutput=tty
TTYPath=/dev/ttyS0
StandardError=inherit
UNIT
ln -s ../gip-check.service "$units/multi-user.target.wants/gip-check.service"
ln -s /dev/null "$units/serial-getty@ttyS0.service"
cat >guest/gip-check <<'INIT'
#!/bin/bash
set -euo pipefail
trap 'echo "GIP_BOOT_FAILED line $LINENO"' ERR
test "$(cat /proc/1/comm)" = systemd
unit=gip-resume-$(id -u tester)
cd /home/tester
setpriv --reuid=tester --regid=tester --init-groups /usr/bin/env -i \
    HOME=/home/tester USER=tester LOGNAME=tester LANG=C.UTF-8 \
    PATH=/home/tester/.local/bin:/usr/local/bin:/usr/bin:/bin /bin/bash -se <<'CHECK'
set -euo pipefail
trap 'echo "Guest check failed at line $LINENO"' ERR
app=$HOME/google-ip
runtime=$app/.google-ip-vps
calls=$runtime/state/worker-count
if [[ ! -f /var/tmp/boot-one ]]; then
    python3 -I -B - "$app" <<'PY'
from pathlib import Path
import sys
app = Path(sys.argv[1])
sys.path.insert(0, str(app))
import vps_launcher
vps_launcher.install(app, app / ".google-ip-vps")
PY
    gip autostart on
    gip status | grep -F '后台未运行'
    cp -p "$app/reanchor.py" /var/tmp/original
    cat > "$app/reanchor.py" <<'PY'
from pathlib import Path
import os, pwd, sys, time
state = Path(os.environ["REANCHOR_HOME"])
assert os.getuid() == pwd.getpwnam("tester").pw_uid != 0
calls = state / "worker-count"
turn = len(calls.read_text().splitlines()) if calls.is_file() else 0
family = ("4", "6", "4")[turn]
assert os.environ["GIP_DUAL_FAMILY"] == family
assert sys.argv[1:] == ["run", "--expect-country", "US", "--ipv" + family]
(state / f"active-identity-{family}.json").write_text("{}")
with calls.open("a") as out:
    print(time.clock_gettime(time.CLOCK_BOOTTIME), file=out)
if turn == 0:
    raise SystemExit(75)
if turn == 1:
    while not (state / "release-second").exists():
        time.sleep(.25)
    raise SystemExit(75)
time.sleep(300)
PY
    echo 'Checking first manual start'
    grep MemAvailable /proc/meminfo
    gip start 1 --dual-stack --interval-minutes 1 --jitter-seconds 0 --expect-country US
    test -s "$runtime/resume.json"
    for _ in {1..80}; do grep -qF '下次启动 IPv6' "$runtime/schedule.txt" && break; sleep .25; done
    grep -F '下次启动 IPv6' "$runtime/schedule.txt"
    test "$(wc -l < "$calls")" = 1
    gip status | grep -F '线路未通'
    test -s "$runtime/schedule.txt"
    cp "$runtime/until" /var/tmp/deadline
    cat /proc/sys/kernel/random/boot_id > /var/tmp/boot-one
else
    test "$(cat /var/tmp/boot-one)" != "$(cat /proc/sys/kernel/random/boot_id)"
    # Status during the timer delay must not discard the prior boot's schedule.
    gip status
    # No manual start here. The only new worker must come from the real timer.
    for _ in {1..215}; do [[ $(wc -l < "$calls") == 1 ]] || break; sleep 1; done
    if [[ $(wc -l < "$calls") != 2 ]]; then
        gip status
        systemctl status "gip-resume-$(id -u)."{timer,service} --no-pager || true
        exit 1
    fi
    python3 -I -B - "$calls" <<'PY'
from pathlib import Path
import sys
_, elapsed = map(float, Path(sys.argv[1]).read_text().splitlines())
# Allow for systemd dispatch and Python startup in single-core software emulation.
assert 60 <= elapsed <= 210, elapsed
print(f"Guest worker resumed at {elapsed:.1f}s")
PY
    cmp /var/tmp/deadline "$runtime/until"
    gip status | grep -F '后台运行中'
    grep -F '基础间隔 1 分钟' "$runtime/schedule.txt"
    grep -F '额外随机等待 0–0 秒' "$runtime/schedule.txt"
    grep -F 'IPv6 本轮执行中' "$runtime/schedule.txt"
    touch "$runtime/state/release-second"
    for _ in {1..80}; do
        if [[ -s "$runtime/halted" && ! -e "$runtime/resume.json" ]]; then break; fi
        sleep .25
    done
    grep -F 'IPv4 和 IPv6' "$runtime/halted"
    test ! -e "$runtime/resume.json"
    gip status | grep -F '已保护停止'
    # An explicit new job begins with a clean rotation and can still be stopped.
    gip start 1 --dual-stack --interval-minutes 30 --jitter-seconds 0 --expect-country US
    for _ in {1..80}; do [[ $(wc -l < "$calls") != 3 ]] || break; sleep .25; done
    test "$(wc -l < "$calls")" = 3
    gip stop
    gip status | grep -F '已安装，后台未运行'
    cat /var/tmp/original > "$app/reanchor.py"
    gip uninstall
    hash -r
    test -z "$(ls -A)"
    if command -v gip; then exit 1; fi
    touch /var/tmp/boot-two
fi
CHECK
if [[ -f /var/tmp/boot-two ]]; then
    for path in /etc/systemd/system/{"$unit".timer,"$unit".service,timers.target.wants/"$unit".timer}; do
        test ! -e "$path"
        test ! -L "$path"
    done
    if systemctl is-active --quiet "$unit.timer" "$unit.service"; then exit 1; fi
    sync
    echo GIP_BOOT_TWO
else
    systemctl is-enabled "$unit.timer"
    sync
    echo GIP_BOOT_ONE
fi
exec sleep infinity
INIT
apt-get -qq -y --no-install-recommends install e2fsprogs qemu-system-x86 busybox-initramfs \
    initramfs-tools zstd linux-image-virtual >/dev/null
kernel=(/boot/vmlinuz-*)
test "${#kernel[@]}" = 1
version=${kernel[0]#/boot/vmlinuz-}
printf '%s\n' virtio_pci virtio_blk ext4 >> /etc/initramfs-tools/modules
mkinitramfs -o guest.initrd "$version"
truncate -s 2G root.ext4
mkfs.ext4 -q -F -d guest root.ext4
python3 -I -B - "${kernel[0]}" <<'PY'
from pathlib import Path
import subprocess, sys, time
# Bound QEMU's translated-code cache as well as guest RAM inside the 1 GiB cgroup.
cmd = ["qemu-system-x86_64", "-accel", "tcg,tb-size=48", "-cpu", "max", "-smp", "1", "-m", "512M",
       "-display", "none", "-nic", "none", "-monitor", "none", "-no-reboot",
       "-kernel", sys.argv[1], "-initrd", "guest.initrd",
       "-drive", "file=root.ext4,if=virtio,format=raw",
       "-append", "root=/dev/vda rw console=ttyS0 init=/lib/systemd/systemd systemd.unit=multi-user.target panic=1 quiet"]
events = Path("/sys/fs/cgroup/memory.events")
for stage in ("ONE", "TWO"):
    output = Path("serial-" + stage)
    with subprocess.Popen(cmd + ["-serial", "file:" + str(output)], stdin=subprocess.DEVNULL) as vm:
        try:
            limit = time.monotonic() + (180 if stage == "ONE" else 330)
            while time.monotonic() < limit and vm.poll() is None:
                log = output.read_bytes() if output.exists() else b""
                if b"GIP_BOOT_FAILED" in log:
                    sys.exit(log[-1900:].decode(errors="replace"))
                if ("GIP_BOOT_" + stage).encode() in log:
                    for line in log.decode(errors="replace").splitlines():
                        if "Guest worker resumed at" in line:
                            print(line)
                    print("Verified Linux guest boot", stage, flush=True)
                    break
                time.sleep(0.25)
            else:
                print("Guest", stage, "exited with code", vm.poll(), flush=True)
                if output.exists():
                    print(output.read_bytes()[-2400:].decode(errors="replace"))
                sys.exit("Cold boot check failed")
        finally:
            vm.kill()
            vm.wait(timeout=15)
            if events.is_file():
                print("VM container memory events", events.read_text().splitlines(), flush=True)
print("Verified two Linux boots, delayed IPv6 resume, prior IPv4 failure, protective stop, deadline, fresh start, stop, unit removal and empty HOME.")
PY
