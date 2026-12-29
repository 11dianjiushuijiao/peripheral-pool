#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
[[ $(id -u) == 1014 && $# == 0 ]]
log=$(mktemp runs/rw1c-3b-XXXXXXXX.log)
echo "$PWD/$log"
trap 'echo "STOP. Preserve state, do not rerun. $log" >&2' ERR
sudo -v
sudo -n /usr/bin/python3 -IBu sw/clear_3b_once.py --once 2>&1 | tee -a "$log"
sync "$log"
/usr/bin/python3 -IBu sw/aer_sequence.py --empty-only 2>&1 | tee -a "$log"
sync "$log"
