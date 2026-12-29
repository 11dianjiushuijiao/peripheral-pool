#!/bin/bash
set -e
cd "$(dirname "$0")"
source /opt/Xilinx_2020.2/Vivado/2020.2/settings64.sh
date -Is >logs/migration.start
trap 'echo $? >logs/migration.rc; date -Is >logs/migration.end' EXIT
vivado -mode batch -nojournal -notrace -log logs/migration.vivado -source migrate.tcl >logs/migration.log 2>&1
