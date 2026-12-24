#!/usr/bin/env bash
# Cross-compile a slim arm64 Linux kernel for the NetPulse guest VM.
#
#   ./build-kernel.sh [KVER]
#
# Base config: `make tinyconfig` + kernel/netpulse.fragment.config (a few hundred objects,
# builds in a couple of minutes on a 2-vCPU runner).  Output: build/kernel/Image + kernelrelease.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/.." && pwd)
KVER=${1:-${KVER:-7.3.11}}
WORK=${WORK:-$ROOT/build/kernel}
JOBS=${JOBS:-$(nproc)}
CROSS=${CROSS:-aarch64-linux-gnu-}
MAJOR=${KVER%%.*}
TARBALL="linux-${KVER}.tar.xz"
TS() { date +%T; }

mkdir -p "$WORK/src"
cd "$WORK/src"

if [ ! -f "$TARBALL" ]; then
  echo "[kernel $(TS)] downloading $TARBALL (jobs=$JOBS, cross=$CROSS)"
  ok=0
  for base in \
    "https://cdn.kernel.org/pub/linux/kernel/v${MAJOR}.x" \
    "https://mirrors.edge.kernel.org/pub/linux/kernel/v${MAJOR}.x" \
    "https://mirrors.tuna.tsinghua.edu.cn/kernel/v${MAJOR}.x"; do
    echo "[kernel $(TS)] trying $base"
    if curl -fL --retry 3 --connect-timeout 20 --max-time 900 \
         --speed-time 30 --speed-limit 10240 -o "$TARBALL.part" "$base/$TARBALL"; then
      mv "$TARBALL.part" "$TARBALL"; ok=1; break
    fi
    rm -f "$TARBALL.part"
  done
  [ "$ok" = 1 ] || { echo "[kernel] download failed" >&2; exit 1; }
fi

if [ ! -d "linux-${KVER}" ]; then
  echo "[kernel $(TS)] extracting $TARBALL"
  tar -xJf "$TARBALL"
fi

cd "linux-${KVER}"

echo "[kernel $(TS)] tinyconfig + fragment"
make ARCH=arm64 CROSS_COMPILE="$CROSS" tinyconfig
KCONFIG_CONFIG=.config bash scripts/kconfig/merge_config.sh -m -O . \
  .config "$HERE/netpulse.fragment.config"
make ARCH=arm64 CROSS_COMPILE="$CROSS" olddefconfig

echo "[kernel $(TS)] building Image (-j$JOBS)"
make ARCH=arm64 CROSS_COMPILE="$CROSS" -j"$JOBS" Image

cp -f arch/arm64/boot/Image "$WORK/Image"
KREL=$(make -s ARCH=arm64 CROSS_COMPILE="$CROSS" kernelrelease)
echo "$KREL" > "$WORK/kernelrelease"
cp -f .config "$WORK/config-${KREL}"
echo "[kernel $(TS)] built $WORK/Image ($(du -h "$WORK/Image" | cut -f1)), release $KREL"
