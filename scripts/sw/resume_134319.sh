#!/bin/bash
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
cd "$(dirname "$0")/.."
[[ $(id -u) == 1014 ]]
umask 077
log=$(mktemp runs/reboot-134319/run-XXXXXX.log)
echo "$PWD/$log"
exec > >(tee -a "$log") 2>&1
trap 'echo "STOP. Preserve state and do not rerun." >&2' ERR
sha256sum -c runs/nvme-check-20261227-124728/rebuilt.sha256
/usr/bin/python3 -IB sw/reboot_134319.py --inspect
/usr/bin/python3 -I sw/d3_accept.py --dry-run > "$log.dry"
echo 'PASS host, module and D3 dry-run'
if [[ ${1:-} == --inspect ]]; then exit 0; fi
[[ $# == 0 ]]
sudo -v
sudo -n /usr/bin/python3 -IBu sw/reboot_134319.py --load-once
/usr/bin/python3 -Iu sw/d3_accept.py --execute
