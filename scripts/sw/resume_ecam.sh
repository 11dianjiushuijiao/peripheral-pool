#!/bin/bash
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
cd "$(dirname "$0")/.."
[[ $(id -u) == 1014 ]]
umask 077
r=runs/nvme-check-20261227-095901
grep -Fq 'ECAM shadow readback mismatch slot=27 offset=0xffc' "$r/errors.log"
grep -Fq '[SCOPE STAGED] released generation=2' "$r/proxy.log"
grep -Fq 'Failed to read back ECAM shadow BRAM after init' "$r/proxy.log"
if grep -Eq 'ACTIVE generation=|SCOPE HOLD' "$r/proxy.log"; then exit 1; fi
[[ ! -L /sys/bus/pci/devices/0000:5e:00.0/driver ]]
sha256sum -c <<'HASH'
d0127d0a1ae7e48caba070b6019df6f25e8411defe73a861e7840b18e5bf697c  build/qemu-p5
95e213129e5558d117b98483caccfed1eb752d3d6cfdb5d0501abc556547df28  build/qemu-p5-trace
HASH
/usr/bin/python3 -IB - <<'PY'
import runpy
ns=runpy.run_path("sw/d3_accept.py")
ns['check_idle']()
print('CLOSED idle, driver verified')
PY
/usr/bin/python3 -I sw/d3_accept.py --dry-run >/dev/null
if [[ ${1:-} == --inspect ]]; then exit 0; fi
[[ $# == 0 ]]
sudo -v
mkdir "$r/recovery-once"
sudo -n /usr/bin/python3 -I sw/restore_095901.py --restore-095901
udevadm settle --timeout=15
exec /usr/bin/python3 -Iu sw/d3_accept.py --execute
