#!/bin/sh
# np-scan.sh — NetPulse guest-side probe helper (runs inside the QEMU guest as root).
#
#   np-scan.sh sweep <iface> <ip> [ip ...]
#       Parallel ICMP sweep bound to <iface>; prints "ICMP_OK <ip> <rtt_ms>" per responder.
#
#   np-scan.sh ping <iface> <ip> [timeout_s]
#       Single ICMP probe; prints "PING_OK <ip> <rtt_ms>" on reply.
#
# All TCP/port probing is done with the guest's nmap (invoked directly by the App over SSH).
set -u

cmd_ping() {
  iface="$1"; ip="$2"; wait_s="${3:-1}"
  r=$(ping -n -c 1 -W "$wait_s" -I "$iface" "$ip" 2>/dev/null) || return 1
  t=$(printf '%s\n' "$r" | sed -n 's/.*time=\([0-9.]*\).*/\1/p' | head -n 1)
  echo "PING_OK $ip ${t:-0}"
}

cmd_sweep() {
  iface="$1"; shift
  active=0
  for ip in "$@"; do
    (
      r=$(ping -n -c 1 -W 1 -I "$iface" "$ip" 2>/dev/null)
      if [ $? -eq 0 ]; then
        t=$(printf '%s\n' "$r" | sed -n 's/.*time=\([0-9.]*\).*/\1/p' | head -n 1)
        echo "ICMP_OK $ip ${t:-0}"
      fi
    ) &
    active=$((active + 1))
    if [ "$active" -ge 32 ]; then
      wait
      active=0
    fi
  done
  wait
}

case "${1:-}" in
  ping)  shift; cmd_ping "$@" ;;
  sweep) shift; cmd_sweep "$@" ;;
  *) echo "usage: np-scan.sh ping|sweep ..." >&2; exit 2 ;;
esac
