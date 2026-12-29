#!/bin/bash
set -e
cd "$(dirname "$0")"
source /opt/Xilinx_2020.2/Vivado/2020.2/settings64.sh
date -Is >logs/post.start
trap 'echo $? >logs/post.rc; date -Is >logs/post.end' EXIT
vivado -mode batch -nojournal -notrace -log logs/post.vivado -source opt.tcl >logs/post.log 2>&1
