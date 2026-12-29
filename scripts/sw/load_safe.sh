#!/bin/bash
# Phase A only. UART attachment is separate and never releases reset.
set -euo pipefail
verify=0
phase=0
util="$(dirname "$0")/../../D3-20261225/pcie-util"
while (( $# )); do
    case "$1" in
        --phase-a) phase=1; shift ;;
        --verify-ddr) verify=1; shift ;;
        --pcie-util) util=$2; shift 2 ;;
        -h|--help) echo "usage: $0 [--pcie-util PATH] [--phase-a --verify-ddr] xdmaN [bootrom image]"; exit ;;
        -*) echo "Unsupported loader option $1" >&2; exit 2 ;;
        *) break ;;
    esac
done
[[ $# -ge 1 && $1 =~ ^xdma[0-9]+$ && -x "$util" ]]
user="/dev/${1}_user"
bypass="/dev/${1}_bypass"
ctrl="/dev/${1}_control"
[[ -c $user ]]
if (( $# == 1 && !phase )); then exec "$util" "$user" uart 0x11000; fi
[[ $# == 3 && $phase == 1 && $verify == 1 && -c $bypass && -c $ctrl ]]
boot=$2
image=$3
# The parent opens loader.log O_SYNC before spawn. Bash printf writes directly.
mark() { printf '%s [A] %s\n' "$EPOCHREALTIME" "$*"; }
trap 'mark "ERROR line=$LINENO rc=$?"' ERR
read_user() { "$util" "$user" read "$1"; }
closed() {
    [[ $(read_user 0x100054c) == 53434d31 && $(read_user 0x1000548) == 00000000 &&
       $(read_user 0x1000550) == 00000001 ]]
    local id ctl stat
    id=$("$util" "$ctrl" read 0x1100)
    ctl=$("$util" "$ctrl" read 0x1104)
    stat=$("$util" "$ctrl" read 0x1140)
    [[ $id$ctl$stat =~ ^[[:xdigit:]]{24}$ && $id =~ ^[[:xdigit:]]{8}$ && $ctl =~ ^[[:xdigit:]]{8}$ ]]
    (( (16#$id & 0xffff0f00) == 0x1fc10100 && !(16#$ctl & 1) && !(16#$stat & ~0x46) ))
    mark "CLOSED idle C2H1 stopped ctrl=$ctl status=$stat"
}
mark 'precheck begin'
closed
size=$(stat -Lc%s "$image")
(( size > 0x200003 && size <= 0x10000000 && size <= ${GUEST_DDR_SIZE:-0x80000000} ))
[[ -s $boot && $(stat -Lc%s "$boot") -le 65536 ]]
source_sha=$(sha256sum "$image" |cut -d' ' -f1)
mark "DDR source image=$image bytes=$size sha256=$source_sha"
mark 'reset assert begin 0x100000=1'
"$util" "$user" write 0x100000 1
[[ $(read_user 0x100000) == 00000001 ]]
mark 'reset asserted readback=1'
mark "bootrom load begin $boot"
"$util" "$user" load 0x0 0x10000 "$boot"
[[ $(read_user 0x0) == "$(od -An -N4 -tx4 "$boot" | tr -d ' ')" ]]
mark 'bootrom load and first word OK'
mark "DDR write begin addr=0x80000000 bytes=$size"
"$util" "$bypass" load 0x80000000 0x10000000 "$image"
mark 'DDR write returned'
for addr in 0x80000000 0x80200000; do
    [[ $("$util" "$bypass" read "$addr") == "$(od -An -j "$((addr-0x80000000))" -N4 -tx4 "$image" | tr -d ' ')" ]]
done
mark 'DDR fence OK'
tmp=$(mktemp)
trap 'rm -f -- "$tmp"' EXIT
mark "DDR full readback begin bytes=$size"
"$util" "$bypass" dump 0x80000000 "$size" "$tmp"
actual=$(stat -c%s "$tmp")
mark "DDR readback returned bytes=$actual hash begin"
digest=$(sha256sum "$tmp" | cut -d' ' -f1)
mark "DDR readback sha256=$digest"
[[ $actual == "$size" && $digest == "$source_sha" ]]
closed
[[ $(read_user 0x100000) == 00000001 ]]
mark 'DDR full readback PASS reset=1 CLOSED'
