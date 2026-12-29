#!/bin/bash
set -eu
cd "$(dirname "$0")"
test -e logs/migration.rc && test "$(cat logs/migration.rc)" != 0
test ! -e logs/role-prj_gen.start
o=farm/fpga/vivado_out/target_nanhu-g_proto_nm37_vu37p
if [ -e "$o/system.bit" ] || [ -e "$o/impl_rpt/post_route_opt_status.rpt" ]; then
 mkdir -p migration-failed
 mv "$o" migration-failed/
fi
bash stage.sh role prj_gen & r=$!
bash stage.sh shell prj_gen & s=$!
wait "$r"
wait "$s"
bash flow.sh
