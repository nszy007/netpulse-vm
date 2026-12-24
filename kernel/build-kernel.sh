#!/usr/bin/env bash
# Cross-compile a slim arm64 Linux kernel for the NetPulse guest VM.
#
#   ./build-kernel.sh [KVER]
#
# Output: build/kernel/Image  +  build/kernel/kernelrelease
# Requires: gcc-aarch64-linux-gnu, make, bc, bison, flex, libssl-dev, libelf-dev, xz-utils, curl
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/.." && pwd)
KVER=${1:-${KVER:-7.3.11}}
WORK=${WORK:-$ROOT/build/kernel}
JOBS=${JOBS:-$(nproc)}
CROSS=${CROSS:-aarch64-linux-gnu-}
MAJOR=${KVER%%.*}
TARBALL="linux-${KVER}.tar.xz"

mkdir -p "$WORK/src"
cd "$WORK/src"

if [ ! -f "$TARBALL" ]; then
  echo "[kernel] downloading $TARBALL"
  curl -fL --retry 3 --connect-timeout 20 -o "$TARBALL" \
    "https://cdn.kernel.org/pub/linux/kernel/v${MAJOR}.x/${TARBALL}"
fi

if [ ! -d "linux-${KVER}" ]; then
  echo "[kernel] extracting $TARBALL"
  tar -xJf "$TARBALL"
fi

cd "linux-${KVER}"

echo "[kernel] defconfig + fragment"
make ARCH=arm64 CROSS_COMPILE="$CROSS" defconfig
KCONFIG_CONFIG=.config bash scripts/kconfig/merge_config.sh -m -O . \
  .config "$HERE/netpulse.fragment.config"
make ARCH=arm64 CROSS_COMPILE="$CROSS" olddefconfig

echo "[kernel] building Image (-j$JOBS)"
make ARCH=arm64 CROSS_COMPILE="$CROSS" -j"$JOBS" Image

cp -f arch/arm64/boot/Image "$WORK/Image"
KREL=$(make -s ARCH=arm64 CROSS_COMPILE="$CROSS" kernelrelease)
echo "$KREL" > "$WORK/kernelrelease"
cp -f .config "$WORK/config-${KREL}"
echo "[kernel] built $WORK/Image ($(du -h "$WORK/Image" | cut -f1)), release $KREL"
