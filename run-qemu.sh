#!/usr/bin/env bash
# Launch the NetPulse minimal guest VM (aarch64, TCG, headless, SSH forwarded to localhost).
#
# Usage: ./run-qemu.sh [options]
#   --ssh-port N     host port forwarded to guest :22 (default 2222)
#   --cpus N         vCPUs (default 2)
#   --mem MB         RAM in MB (default 512)
#   --share DIR      export DIR to the guest via 9p at /mnt/host
#   --no-usb         do not attach the qemu-xhci controller
#   --selftest       boot, run the smoke test and power off
#   --extra-append S extra kernel cmdline
#
# Environment: QEMU (binary), VM_DIST (dir with Image + rootfs.cpio.gz)
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
DIST=${VM_DIST:-$HERE}
QEMU=${QEMU:-qemu-system-aarch64}
SSH_PORT=${SSH_PORT:-2222}
CPUS=${CPUS:-2}
MEM=${MEM:-512}
SHARE=""
SELFTEST=0
USB=1
EXTRA=""

while [ $# -gt 0 ]; do
  case "$1" in
    --ssh-port) SSH_PORT=$2; shift 2 ;;
    --cpus) CPUS=$2; shift 2 ;;
    --mem) MEM=$2; shift 2 ;;
    --share) SHARE=$2; shift 2 ;;
    --no-usb) USB=0; shift ;;
    --selftest) SELFTEST=1; shift ;;
    --extra-append) EXTRA=$2; shift 2 ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

APPEND="console=ttyAMA0 loglevel=4 net.ifnames=0 rdinit=/init"
[ "$SELFTEST" = 1 ] && APPEND="$APPEND np.selftest=1"
[ -n "$EXTRA" ] && APPEND="$APPEND $EXTRA"

ARGS=(
  -M virt -cpu max,sve=off -smp "$CPUS" -m "$MEM" -no-reboot
  -kernel "$DIST/Image" -initrd "$DIST/rootfs.cpio.gz"
  -append "$APPEND"
  -netdev "user,id=net0,hostfwd=tcp:127.0.0.1:${SSH_PORT}-:22"
  -device virtio-net-pci,netdev=net0,romfile=
  -device virtio-rng-pci
  -qmp "unix:$DIST/qmp.sock,server=on,wait=off"
)
[ "$USB" = 1 ] && ARGS+=(-device qemu-xhci,id=usbhc0,p2=8,p3=8)
if [ -n "$SHARE" ]; then
  ARGS+=(-fsdev "local,id=fsdev0,security_model=none,path=$SHARE"
         -device virtio-9p-pci,fsdev=fsdev0,mount_tag=hostshare)
fi

if [ "$SELFTEST" = 1 ]; then
  exec timeout 240 "$QEMU" "${ARGS[@]}" -nographic
else
  exec "$QEMU" "${ARGS[@]}" -nographic
fi
