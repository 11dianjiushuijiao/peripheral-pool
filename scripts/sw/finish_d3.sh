#!/bin/bash
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
cd "$(dirname "$0")/.."
[[ $(id -u) == 1014 ]]
umask 077
log=$(mktemp runs/finish-d3-XXXXXX.log)
echo "$PWD/$log"
trap 'echo "STOP. Do not retry. Log $log" >&2' ERR
/usr/bin/python3 -I sw/d3_accept.py --dry-run >>"$log"
/usr/bin/python3 -IB sw/switch_once.py --inspect | tee -a "$log"
sudo -v
sudo -n /usr/bin/python3 -IBu sw/switch_once.py --execute 2>&1 | tee -a "$log"
/usr/bin/python3 -Iu sw/d3_accept.py --execute 2>&1 | tee -a "$log"
