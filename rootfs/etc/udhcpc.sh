#!/bin/sh
# Busybox udhcpc hook: configure interface on lease, flush on deconfig.
case "$1" in
  deconfig)
    ip addr flush dev "$interface" 2>/dev/null
    ip link set "$interface" up 2>/dev/null
    ;;
  bound|renew)
    ip addr flush dev "$interface" 2>/dev/null
    ip addr add "$ip/$mask" dev "$interface" 2>/dev/null
    if [ -n "$router" ]; then
      ip route replace default via "$router" dev "$interface" 2>/dev/null
    fi
    if [ -n "$dns" ]; then
      : > /etc/resolv.conf
      for d in $dns; do echo "nameserver $d" >> /etc/resolv.conf; done
    fi
    ;;
esac
exit 0
