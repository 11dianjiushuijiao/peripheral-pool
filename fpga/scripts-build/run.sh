#!/bin/bash
set -e
cd "$(dirname "$0")"
root=$PWD
source /opt/Xilinx_2020.2/Vivado/2020.2/settings64.sh
cd farm/fpga/vivado_prj
case "$1" in
role) prj="target nanhu-g proto";;
shell) prj="shell nm37_vu37p";;
esac
out="$root/farm/hw_plat/$1"
mkdir -p "$out"
exec vivado -mode batch -nojournal -notrace -log "$root/logs/$1-$2.vivado" -source "$root/farm/fpga/scripts/mk.tcl" -tclargs "$2" "" "$out" nm37_vu37p "$prj"
