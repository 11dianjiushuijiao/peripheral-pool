#!/bin/bash
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
cd "$(dirname "$0")/.."
umask 077
sudo -v
out=$(mktemp runs/incident-134802/detail-XXXXXX.log)
echo "$PWD/$out"
{
date -Is
echo 'Kernel text with NUL separators removed'
sudo -n cat /var/log/kern.log | tr '\000' '\n' | grep -aE '(Dec 27 |2026-12-27T)13:(4[6-9]|5[0-3]):' |tail -500 || true
echo 'Syslog kernel and critical events'
sudo -n cat /var/log/syslog |tr '\000' '\n' |grep -aE '(Dec 27 |2026-12-27T)13:(4[7-9]|5[0-3]):' |grep -aiE 'kernel:|watchdog|fatal hardware|panic|pcie bus error|hardware error|lockup|NMI:|AER:|GHES:' |tail -500 || true
echo 'Pstore metadata'
sudo -n find /sys/fs/pstore /var/lib/systemd/pstore -type f -printf '%TY-%Tm-%Td %TH:%TM:%TS %s %p\n' || true
date -Is
sudo -n timeout 10 ipmitool -I open sel time get || true
echo 'Full SEL'
sudo -n timeout 90 ipmitool -I open sel list || true
} >"$out" 2>&1
mapfile -t ids < <(awk -F'|' '$2 ~ /12\/(25|27)\/2026/ && $4 ~ /(Slot|Connector|Critical|Interrupt|PCI|System Event|Processor|Power Unit|Watchdog|OEM|Unknown|Button|Power Supply)/ && $1 ~ /^ *[0-9a-fA-F]+ *$/ {gsub(/ /,"",$1);print "0x"$1}' "$out")
{
echo 'Event details'
for rid in "${ids[@]}"; do sudo -n timeout 12 ipmitool -I open sel get "$rid" || true; done
echo 'Sensor 61'
sudo -n timeout 45 ipmitool -I open sdr elist all |grep -iE '\| *61h|PCIE Status' || true
date -Is
echo COMPLETE
} >>"$out" 2>&1
echo "Done $PWD/$out"
