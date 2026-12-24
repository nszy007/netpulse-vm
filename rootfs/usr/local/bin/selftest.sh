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
# a sysfs driver directory (built-in ones too).
drv_ok() {
  [ -e "/sys/bus/pci/drivers/$1" ] && return 0
  [ -e "/sys/bus/virtio/drivers/$1" ] && return 0
  [ -d "/sys/bus/usb/drivers/$1" ] && return 0
  grep -q "^$1 " /proc/modules 2>/dev/null && return 0
  return 1
}
for pair in "virtio_pci:virtio-pci" "virtio_net:virtio_net" "virtio_blk:virtio_blk" \
            "xhci_hcd:xhci_hcd" "usbcore:usb" "r8152:r8152" "ax88179_178a:ax88179_178a" \
            "asix:asix" "cdc_ether:cdc_ether" "cdc_ncm:cdc_ncm" "lan78xx:lan78xx" \
            "smsc95xx:smsc95xx" "9pnet_virtio:9pnet_virtio"; do
  name=${pair%%:*}; drv=${pair##*:}
  if drv_ok "$drv"; then
    echo "SELFTEST OK   driver $name"
  else
    echo "SELFTEST FAIL driver $name"
    fail=1
  fi
done

echo "SELFTEST -- interfaces --"
ip -o link show 2>/dev/null | sed 's/^/SELFTEST iface /'

echo "SELFTEST -- versions --"
echo "SELFTEST ip: $(ip -V 2>&1)"
echo "SELFTEST tcpdump: $(tcpdump --version 2>&1 | head -1)"
echo "SELFTEST ethtool: $(ethtool --version 2>&1 | head -1)"
echo "SELFTEST nmap: $(nmap --version 2>&1 | head -1)"

[ "$fail" -eq 0 ] && echo "SELFTEST RESULT PASS" || echo "SELFTEST RESULT FAIL"
exit "$fail"
