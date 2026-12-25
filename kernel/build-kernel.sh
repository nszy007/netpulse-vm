#!/usr/bin/env bash
# Cross-compile a slim arm64 Linux kernel for the NetPulse guest VM.
#
#   ./build-kernel.sh [KVER]
#
# KVER is either an upstream release (e.g. 7.3.11, fetched from kernel.org), or a
# mainline snapshot when KERNEL_SHA is set (fetched from GitHub, e.g. master at a
# pinned commit).  A snapshot is required for drivers that are merged after the
# last release, such as the AX88179A/B (PHYLINK + AX88796B PHY) support that the
# 7.3/7.4 ax88179_178a driver lacks.
#
# Base config: `make tinyconfig` + kernel/netpulse.fragment.config (a few hundred objects,
# builds in a couple of minutes on a 2-vCPU runner).  Output: build/kernel/Image + kernelrelease.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/.." && pwd)
KVER=${1:-${KVER:-7.3.11}}
KERNEL_SHA=${KERNEL_SHA:-}
WORK=${WORK:-$ROOT/build/kernel}
JOBS=${JOBS:-$(nproc)}
CROSS=${CROSS:-aarch64-linux-gnu-}
TS() { date +%T; }

mkdir -p "$WORK/src"
cd "$WORK/src"

if [ -n "$KERNEL_SHA" ]; then
  SRC="linux-${KERNEL_SHA}"
  TARBALL="${SRC}.tar.gz"
  # kernel.org cgit snapshot (GitHub codeload rate-limits shared CI runner IPs with HTTP 429).
  URLS=("https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/snapshot/${TARBALL}")
  # Distinguish snapshot builds from release builds in uname/release tags.
  export LOCALVERSION=${LOCALVERSION:--netpulse}
else
  MAJOR=${KVER%%.*}
  SRC="linux-${KVER}"
  TARBALL="${SRC}.tar.xz"
  URLS=(
    "https://cdn.kernel.org/pub/linux/kernel/v${MAJOR}.x/${TARBALL}"
    "https://mirrors.edge.kernel.org/pub/linux/kernel/v${MAJOR}.x/${TARBALL}"
    "https://mirrors.tuna.tsinghua.edu.cn/kernel/v${MAJOR}.x/${TARBALL}"
  )
fi

if [ ! -f "$TARBALL" ]; then
  echo "[kernel $(TS)] downloading $TARBALL (jobs=$JOBS, cross=$CROSS)"
  ok=0
  for url in "${URLS[@]}"; do
    echo "[kernel $(TS)] trying $url"
    if curl -fL --retry 3 --connect-timeout 20 --max-time 1500 \
         --speed-time 30 --speed-limit 10240 -o "$TARBALL.part" "$url"; then
      mv "$TARBALL.part" "$TARBALL"; ok=1; break
    fi
    rm -f "$TARBALL.part"
  done
  [ "$ok" = 1 ] || { echo "[kernel] download failed" >&2; exit 1; }
fi

if [ ! -d "$SRC" ]; then
  echo "[kernel $(TS)] extracting $TARBALL -> $SRC"
  tar -xf "$TARBALL"
  if [ ! -d "$SRC" ]; then
    for d in */; do SRC=${d%/}; break; done
    echo "[kernel $(TS)] archive top-level dir is $SRC"
  fi
fi
[ -d "$SRC" ] || { echo "[kernel] source dir not found after extract" >&2; exit 1; }
cd "$SRC"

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
