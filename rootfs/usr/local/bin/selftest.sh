#!/bin/sh
# NetPulse guest self-test — verifies kernel, modules and network ops toolchain.
fail=0

echo "SELFTEST kernel $(uname -r) $(uname -m)"
echo "SELFTEST cmdline: $(cat /proc/cmdline)"

check() {
  if command -v "$1" >/dev/null 2>&1; then
    echo "SELFTEST OK   cmd $1"
  else
    echo "SELFTEST FAIL cmd $1"
    fail=1
  fi
}

for c in sh busybox ip ss tc bridge nstat tcpdump ethtool arp-scan lldpcli \
         ping arping tracepath traceroute mtr nmap dig host nslookup \
         curl openssl iperf3 nc socat udhcpc dhcpcd dnsmasq \
         dropbear modprobe insmod lsmod rmmod; do
  check "$c"
done

echo "SELFTEST -- loaded modules --"
cat /proc/modules 2>/dev/null | awk '{print "SELFTEST mod " $1 " (" $3 " bytes, used " $4 ")"}'

# Drivers may be loadable modules or built into the Image; either way they register
# an exact sysfs driver directory (built-in ones too).  Check exact paths — a glob
# like virtio* would falsely match /sys/bus/virtio/drivers/virtio_net.
drv_ok() {
  [ -e "$1" ] && return 0
  grep -q "^${2:-x} " /proc/modules 2>/dev/null && return 0
  return 1
}
check_drv() {
  if drv_ok "$2" "$1"; then
    echo "SELFTEST OK   driver $1"
  else
    echo "SELFTEST FAIL driver $1 ($2 missing)"
    fail=1
  fi
}
check_drv virtio-pci      /sys/bus/pci/drivers/virtio-pci
check_drv virtio_net      /sys/bus/virtio/drivers/virtio_net
check_drv virtio_blk      /sys/bus/virtio/drivers/virtio_blk
check_drv virtio_rng      /sys/bus/virtio/drivers/virtio_rng
check_drv 9pnet_virtio    /sys/bus/virtio/drivers/9pnet_virtio
check_drv xhci_hcd        /sys/bus/pci/drivers/xhci_hcd
# note: usbnet itself registers no usb_driver in this kernel; concrete NIC drivers do.
check_drv r8152           /sys/bus/usb/drivers/r8152
# ax88179 (mainline 7.5+ driver for AX88179/88179A/88179B/88279) registers as
# "ax88179"; older kernels used "ax88179_178a".  Accept either.
if [ -e /sys/bus/usb/drivers/ax88179 ] || [ -e /sys/bus/usb/drivers/ax88179_178a ]; then
  echo "SELFTEST OK   driver ax88179"
else
  echo "SELFTEST FAIL driver ax88179 (missing /sys/bus/usb/drivers/ax88179)"
  fail=1
fi
check_drv asix            /sys/bus/usb/drivers/asix
check_drv cdc_ether       /sys/bus/usb/drivers/cdc_ether
check_drv cdc_ncm         /sys/bus/usb/drivers/cdc_ncm
check_drv lan78xx         /sys/bus/usb/drivers/lan78xx
check_drv smsc95xx        /sys/bus/usb/drivers/smsc95xx

echo "SELFTEST -- guest helper tools --"
if [ -x /usr/local/bin/np-phy ]; then
  echo "SELFTEST OK   tool np-phy"
else
  echo "SELFTEST FAIL tool np-phy missing"
  fail=1
fi
if [ -x /usr/local/bin/np-scan.sh ]; then
  echo "SELFTEST OK   tool np-scan.sh"
else
  echo "SELFTEST FAIL tool np-scan.sh missing"
  fail=1
fi

echo "SELFTEST -- interfaces --"
ip -o link show 2>/dev/null | sed 's/^/SELFTEST iface /'
if ip -o link show eth0 2>/dev/null | grep -q eth0; then
  echo "SELFTEST OK   iface eth0"
else
  echo "SELFTEST FAIL iface eth0 missing (virtio-net not bound?)"
  fail=1
fi

echo "SELFTEST -- versions --"
echo "SELFTEST ip: $(ip -V 2>&1)"
echo "SELFTEST tcpdump: $(tcpdump --version 2>&1 | head -1)"
echo "SELFTEST ethtool: $(ethtool --version 2>&1 | head -1)"
echo "SELFTEST nmap: $(nmap --version 2>&1 | head -1)"

[ "$fail" -eq 0 ] && echo "SELFTEST RESULT PASS" || echo "SELFTEST RESULT FAIL"
exit "$fail"
