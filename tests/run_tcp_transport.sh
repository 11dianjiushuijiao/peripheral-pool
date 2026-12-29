#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
./build_all.sh agent
./build_all.sh qemu
(
    cd build/qemu-build-release
    cc -D_GNU_SOURCE -I. -I../../qemu/include -I../../qemu $(pkg-config --cflags glib-2.0) \
        -O2 -Wall ../../tests/test_tcp_transport.c \
        libsystem.a.p/hw_misc_scope_fpga_vswitch_{tcp,rdma}.c.o libqemuutil.a \
        -lrdmacm -libverbs $(pkg-config --libs gio-2.0) -pthread \
        -Wl,--wrap=sendmsg,--wrap=recvmsg -o ../test_tcp_transport
)
python3 -u tests/tcp_loopback.py
