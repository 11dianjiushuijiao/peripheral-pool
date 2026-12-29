#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../build/qemu-build-release"
cc -D_GNU_SOURCE -I. -isystem ../../qemu/include -I../../qemu $(pkg-config --cflags glib-2.0) \
    -O2 -Wall -Wextra ../../tests/tcp_node2.c \
    libsystem.a.p/hw_misc_scope_fpga_vswitch_{tcp,rdma}.c.o libqemuutil.a \
    -lrdmacm -libverbs $(pkg-config --libs gio-2.0) -pthread -o ../tcp_node2
