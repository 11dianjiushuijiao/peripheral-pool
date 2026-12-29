#!/bin/bash
set -eu
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
cd "$(dirname "$0")/.."
umask 077
boot=d46c25cf090a45859312158c51e3d166
sudo -v
log=$(mktemp runs/incident-134802/host-XXXXXX.log)
{
date -Is
echo 'Previous boot kernel'
sudo -n journalctl -k -b "$boot" --since '2026-12-27 13:46:00' --no-pager -o short-precise || true
echo 'Previous boot system events'
sudo -n journalctl -b "$boot" --since '2026-12-27 13:47:40' --no-pager -o short-precise | grep -Ei 'lockup|hardware error|watchdog|NMI|panic|fatal|oops|reboot|poweroff|shutdown|AER:|GHES|MCE:|DPC:|machine check|segfault' || true
echo 'Persistent kernel files'
sudo -n grep -E '(Dec 27 |2026-12-27T)13:(4[6-9]|5[0-3]):' /var/log/kern.log |tail -300
sudo -n ls -la /sys/fs/pstore /var/lib/systemd/pstore || true
echo 'BMC SEL time and events'
sudo -n timeout 10 ipmitool -I open sel time get || true
sudo -n timeout 25 ipmitool -I open sel list last 32 || true
} >"$log" 2>&1
echo "$PWD/$log"
