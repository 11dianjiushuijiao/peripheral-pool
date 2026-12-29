#!/bin/bash
set -eu
cd "$(dirname "$0")"
for unit in role shell; do
 while ! test -s logs/$unit-prj_gen.rc; do sleep 3; done
 test "$(cat logs/$unit-prj_gen.rc)" = 0
done
bash stage.sh role run_syn & r=$!
bash stage.sh shell run_syn & s=$!
wait "$r"
wait "$s"
bash stage.sh role implement
