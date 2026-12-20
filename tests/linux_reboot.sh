#!/usr/bin/env bash
# Appended to linux_minimal.sh inside its disposable Ubuntu container only.
# No host mounts, KVM, guest network or reboot commands. Power off only our own QEMU.
set -euo pipefail
test -f /.dockerenv
test -f /tmp/gip-snapshot/.google-ip-vps/checkout.json
test ! -e /usr/local/bin/gip
disk=$(mktemp -d /tmp/gip-vm.XXXXXXXX)
cd "$disk"
mkdir -p guest/{dev,proc,sys,tmp,run,home/tester,root,var/tmp}
chmod 1777 guest/{tmp,var/tmp}
cp -a /bin /sbin /lib /lib64 /usr /etc guest/
chown tester:tester guest/home/tester
cp -a /tmp/gip-snapshot guest/home/tester/google-ip
# The launcher's inode must be registered on the guest filesystem, not overlayfs.
unlink guest/home/tester/google-ip/.google-ip-vps/launcher.json
cat >guest/gip-init <<'INIT'
#!/bin/bash
set -euo pipefail
test "$$" = 1
mountpoint -q /proc || mount -t proc proc /proc
mountpoint -q /sys || mount -t sysfs sysfs /sys
mountpoint -q /dev || mount -t devtmpfs devtmpfs /dev
export HOME=/home/tester PATH=/home/tester/.local/bin:/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8
cd "$HOME"
setpriv --reuid=tester --regid=tester --init-groups /bin/bash -se <<'CHECK'
set -euo pipefail
app=$HOME/google-ip
runtime=$app/.google-ip-vps
if [[ ! -f /tmp/boot-one ]]; then
    python3 -I -B - "$app" <<'PY'
from pathlib import Path
import sys
app = Path(sys.argv[1])
sys.path.insert(0, str(app))
import vps_launcher
vps_launcher.install(app, app / ".google-ip-vps")
PY
    gip status | grep -F '后台未运行'
    cp -p "$app/reanchor.py" /tmp/original
    cat > "$app/reanchor.py" <<'PY'
from pathlib import Path
import os, time
state = Path(os.environ["REANCHOR_HOME"])
assert os.environ["GIP_DUAL_FAMILY"] == "4"
(state / "active-identity-4.json").write_text("{}")
with (state / "worker-count").open("a") as out:
    print("started", file=out)
time.sleep(300)
PY
    gip start --dual-stack
    for _ in {1..80}; do test ! -s "$runtime/state/worker-count" || break; sleep .25; done
    test -s "$runtime/state/worker-count"
    gip status | grep -F '后台运行中'
    test -s "$runtime/schedule.txt"
    cat /proc/sys/kernel/random/boot_id > /tmp/boot-one
else
    test "$(cat /tmp/boot-one)" != "$(cat /proc/sys/kernel/random/boot_id)"
    test -s "$runtime/schedule.txt"
    test -f "$runtime/state/active-identity-4.json"
    gip status | grep -F '上次任务异常中断'
    gip quality | grep -F '已停止，未完成本轮'
    for name in schedule.txt until stop state/active-identity-4.json; do test ! -e "$runtime/$name"; done
    test "$(wc -l < "$runtime/state/worker-count")" = 1
    gip start --dual-stack
    for _ in {1..80}; do [[ $(wc -l < "$runtime/state/worker-count") == 2 ]] && break; sleep .25; done
    test "$(wc -l < "$runtime/state/worker-count")" = 2
    gip stop
    gip status | grep -F '已安装，后台未运行'
    cat /tmp/original > "$app/reanchor.py"
    gip uninstall
    hash -r
    test -z "$(ls -A)"
    if command -v gip; then exit 1; fi
    touch /tmp/boot-two
fi
CHECK
sync
if [[ -f /tmp/boot-two ]]; then echo GIP_BOOT_TWO; else echo GIP_BOOT_ONE; fi
exec sleep infinity
INIT
chmod 755 guest/gip-init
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
cmd = ["qemu-system-x86_64", "-accel", "tcg", "-cpu", "max", "-smp", "1", "-m", "640M",
       "-display", "none", "-nic", "none", "-monitor", "none", "-no-reboot",
       "-kernel", sys.argv[1], "-initrd", "guest.initrd",
       "-drive", "file=root.ext4,if=virtio,format=raw",
       "-append", "root=/dev/vda rw console=ttyS0 init=/gip-init panic=1 quiet"]
for stage in ("ONE", "TWO"):
    output = Path("serial-" + stage)
    with subprocess.Popen(cmd + ["-serial", "file:" + str(output)], stdin=subprocess.DEVNULL) as vm:
        try:
            limit = time.monotonic() + 180
            while time.monotonic() < limit and vm.poll() is None:
                if output.exists() and ("GIP_BOOT_" + stage).encode() in output.read_bytes():
                    print("Verified Linux guest boot", stage, flush=True)
                    break
                time.sleep(0.25)
            else:
                if output.exists():
                    print(output.read_bytes()[-1600:].decode(errors="replace"))
                sys.exit("Cold boot check failed")
        finally:
            vm.kill()
            vm.wait(timeout=15)
print("Verified two distinct Linux boots, interrupted dual job, no replay, manual resume and empty HOME.")
PY
