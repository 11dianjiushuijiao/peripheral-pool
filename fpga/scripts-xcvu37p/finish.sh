#!/bin/bash
set -eu
cd "$(dirname "$0")"
trap 'echo $? >logs/finish.rc; date -Is >logs/finish.end' EXIT
while ! test -s logs/migration.rc; do sleep 10; done
if [[ $(cat logs/migration.rc) != 0 ]]; then
 if ! grep -q 'P5 MIGRATION ROUTED' logs/migration.log || grep -qE 'P5 SIGNOFF FAILED|ERROR: .*\bIP\b|STOP NM37 target mismatch' logs/migration.log; then
  bash rebuild.sh
 else
  echo 'Verify tool or script failure before rebuilding'
  exit 1
 fi
fi
python3 release.py
sha256sum --quiet -c farm/fpga/vivado_out/target*/SHA256SUMS
echo 'P5 RELEASE VERIFIED'
