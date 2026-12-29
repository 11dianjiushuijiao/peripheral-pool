#!/bin/bash
set -eo pipefail
cd "$(dirname "$0")"
test ! -e started.txt
python3 -I ../check_image.py ../../farm/fpga/vivado_out/target_nanhu-g_proto_nm37_vu37p/system.bit 9580cc4a583f12b5520a5a62faf6169d74aacc977222709ed4cfb0c105fe8071
bin=/opt/Xilinx_2020.2/Vivado/2020.2/bin
"$bin/xsdb" verify.tcl | tee verify.log
grep -qx P5_ID_OK verify.log
"$bin/vivado" -mode batch -nojournal -notrace -log program.log -source program.tcl >console.log 2>&1
grep -E 'P5|DONE|program_hw_devices|ERROR:' console.log | tail -10
test -s completed.txt
