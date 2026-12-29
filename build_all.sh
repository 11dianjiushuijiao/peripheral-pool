#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
JOBS="${JOBS:-$(nproc)}"
TARGET="${1:-all}"

mkdir -p "$ROOT/build"

build_driver() {
    echo "=== [1/3] Building XDMA kernel driver (driver-map) ==="
    make -C "$ROOT/xdma-driver" JOBS="$JOBS"
    cp -f "$ROOT/xdma-driver/xdma/xdma.ko" "$ROOT/build/xdma.ko"
    echo "OK: $ROOT/build/xdma.ko"
}

build_agent() {
    echo "=== [2/3] Building Host B remote RDMA and TCP agents ==="
    make -C "$ROOT/host-b-agent"
    cp -f "$ROOT/host-b-agent/bin/"* "$ROOT/build/"
    echo "OK: $ROOT/build/{semantic,semantic-trace,semantic-tcp,semantic-tcp-trace,shadow,shadow-trace}"
}

build_qemu() {
    local mode="${1:-release}"
    local bdir="$ROOT/build/qemu-build-$mode"
    local outbin="$ROOT/build/qemu-p5"
    local extra_cflags=""
    if [ "$mode" = "trace" ]; then
        outbin="$ROOT/build/qemu-p5-trace"
        extra_cflags="-DP5_TRACE"
    fi
    echo "=== [3/3] Building Host A QEMU SCOPE proxy ($mode) ==="
    cmp -s "$ROOT/xdma-driver/include/scope_session.h" "$ROOT/qemu/hw/misc/scope_session.h" \
        || { echo "ERROR: scope_session.h mismatch between xdma-driver and qemu!"; exit 1; }
    mkdir -p "$bdir"
    if [ ! -f "$bdir/build.ninja" ]; then
        (
            cd "$bdir"
            "$ROOT/qemu/configure" \
                --target-list=x86_64-softmmu \
                --enable-tcg \
                --disable-kvm \
                --enable-rdma \
                --disable-docs \
                --disable-werror \
                --disable-rust \
                --disable-download \
                --disable-tools \
                --disable-guest-agent \
                ${extra_cflags:+--extra-cflags="$extra_cflags"}
        )
    fi
    ninja -C "$bdir" -j"$JOBS" qemu-system-x86_64
    cp -f "$bdir/qemu-system-x86_64" "$outbin"
    "$outbin" --version
    echo "OK: $outbin"
}

case "$TARGET" in
    driver)     build_driver ;;
    semantic-tcp|semantic-tcp-trace)
        make -C "$ROOT/host-b-agent" "$TARGET"
        cp -f "$ROOT/host-b-agent/bin/$TARGET" "$ROOT/build/"
        ;;
    agent)      build_agent ;;
    qemu)       build_qemu release ;;
    qemu-trace) build_qemu trace ;;
    all)
        build_driver
        build_agent
        build_qemu release
        ;;
    *)
        echo "Usage: $0 [all|driver|agent|semantic-tcp|semantic-tcp-trace|qemu|qemu-trace]"
        exit 2
        ;;
esac
