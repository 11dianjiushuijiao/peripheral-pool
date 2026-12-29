#!/bin/bash
# Stage 1B, host only. No rescan, driver loading, reset or programming.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ $EUID == 0 && $# == 1 && ( $1 == --check || $1 == --disable-if-active ) ]] || { echo 'Use sudo bash acceptance/link_guard.sh --check or --disable-if-active'; exit 2; }
port=0000:3a:00.0
d=/sys/bus/pci/devices/$port
guard() {
  [[ $(<"$d/vendor") == 0x8086 && $(<"$d/device") == 0x2030 && $(<"$d/class") == 0x060400 ]]
  [[ $(<"$d/subordinate_bus_number") == 59 && -d $d/pci_bus/0000:3b ]]
  [[ ! -e /sys/module/xdma && ! -e /sys/bus/pci/devices/0000:3b:00.0 ]]
  if compgen -G '/sys/bus/pci/devices/0000:3b:*' >/dev/null; then echo "STOP: bus 3b populated"; exit 1; fi
}
readreg() {
  local v
  v=$(setpci -s "$port" "$1")
  [[ $v =~ ^[0-9a-fA-F]{4}([0-9a-fA-F]{4})?$ && $v != ffff && $v != ffffffff ]] || exit 1
  echo "$((16#$v))"
}
sample() {
  guard
  cmd=$(readreg COMMAND)
  dev=$(readreg CAP_EXP+08.w)
  cap=$(readreg CAP_EXP+0c.l)
  ctl=$(readreg CAP_EXP+10.w)
  sta=$(readreg CAP_EXP+12.w)
  printf '%s COMMAND=%04x DEVCTL=%04x LnkCap=%08x LnkCtl=%04x LnkSta=%04x LD=%d DLLActive=%d Training=%d\n' "$port" "$cmd" "$dev" "$cap" "$ctl" "$sta" "$(((ctl>>4)&1))" "$(((sta>>13)&1))" "$(((sta>>11)&1))"
  (( !(cmd & 0x100) && !(dev & 4) && (cap & 0x100000) && !(sta & 0x800) )) || { echo 'STOP: mask, active reporting or training'; exit 1; }
}
sample
if ((sta & 0x2000)); then
  if [[ $1 == --check ]]; then echo 'LINK_ACTIVE: do not program'; exit 3; fi
  (( !(ctl & 0x10) )) || exit 1
  guard
  echo 'Setting Link Disable on 0000:3a:00.0 only'
  setpci -s "$port" CAP_EXP+10.w=0010:0010
  sleep 1
  sample
  ((ctl & 0x10)) || exit 1
fi
(( !(sta & 0x2000) )) || exit 1
sleep 1
sample
(( !(sta & 0x2000) )) || exit 1
echo 'P5_1B_LINK_INACTIVE'
