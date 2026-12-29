#!/bin/bash
# 1C only: undo Link Disable on 3a and scan downstream bus 3b once.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
cd "$(dirname "$0")"
trap 'echo "STOP line $LINENO. Do not retry or load a module."' ERR
[[ $EUID == 0 && $# == 0 && -s jtag/completed.txt ]]
grep -qx P5_1B_PROGRAMMED jtag/console.log
port=0000:3a:00.0
d=/sys/bus/pci/devices/$port
ep=/sys/bus/pci/devices/0000:3b:00.0
bus=$d/pci_bus/0000:3b
[[ $(<"$d/vendor") == 0x8086 && $(<"$d/device") == 0x2030 && $(<"$d/subordinate_bus_number") == 59 && -e $bus/rescan ]]
[[ ! -e /sys/module/xdma && ! -e "$ep" ]]
if compgen -G '/sys/bus/pci/devices/0000:3b:*' >/dev/null; then echo 'STOP: 3b populated'; exit 1; fi
if modprobe --resolve-alias pci:v000010EEd0000903Fsv000010EEsd00000007bc12sc00i00 2>/dev/null |grep -q .; then echo 'STOP: PCI alias may autoload a driver'; exit 1; fi
readreg() {
  local v
  v=$(setpci -s "$1" "$2")
  [[ $v =~ ^[0-9a-fA-F]{4}$ && $v != ffff ]] || exit 1
  echo "$((16#$v))"
}
cmd=$(readreg "$port" COMMAND)
dev=$(readreg "$port" CAP_EXP+8.w)
ctl=$(readreg "$port" CAP_EXP+10.w)
sta=$(readreg "$port" CAP_EXP+12.w)
printf 'Before LnkCtl=%04x LnkSta=%04x\n' "$ctl" "$sta"
(( !(cmd & 256) && !(dev & 4) && (ctl & 16) && !(sta & 0x2800) ))
setpci -s "$port" CAP_EXP+10.w=0000:0010
sleep 2
check_link() {
  local ctl sta
  ctl=$(readreg "$1" CAP_EXP+10.w)
  sta=$(readreg "$1" CAP_EXP+12.w)
  printf '%s LnkCtl=%04x LnkSta=%04x Gen%d x%d\n' "$1" "$ctl" "$sta" "$((sta&15))" "$(((sta>>4)&63))"
  (( !(sta & 0x800) && (sta & 0x3ff)==0x83 ))
  if [[ $1 == "$port" ]]; then (( !(ctl & 16) && (sta & 0x2000) )); fi
}
check_link "$port"
[[ ! -e /sys/module/xdma ]]
if [[ ! -e $ep ]]; then
  echo 'Scanning PCI bus 0000:3b only'
  echo 1 >"$bus/rescan"
fi
udevadm settle --timeout=15
[[ $(realpath -e "$ep") == "$(realpath -e "$d")/0000:3b:00.0" ]]
[[ $(<"$ep/vendor") == 0x10ee && $(<"$ep/device") == 0x903f ]]
check_link 0000:3b:00.0
[[ ! -e /sys/module/xdma && ! -L $ep/driver ]]
echo 'P5_1C_OK 0000:3b:00.0 Gen3 x8 unbound; XDMA absent'
