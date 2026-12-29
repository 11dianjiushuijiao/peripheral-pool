#!/bin/bash
# S1 safe device handoff wrapper for P5-min local NVMe runs (D3-3 / D3-4).
# NEVER auto-reloads XDMA, NEVER auto-resets DUT, NEVER auto-rebinds NVMe
# unless p5_run.py recorded allow_rebind=true with confirmed clean release.
set -euo pipefail

STAGE="nvme-check"
TRACE_FLAG=""
DRY=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --stage) STAGE="$2"; shift 2 ;;
        --dry-run) DRY=1; shift ;;
        --trace) TRACE_FLAG="--trace"; shift ;;
        -h|--help)
            echo "Usage: $0 [--stage nvme-check|fio-ro|ladder] [--trace] [--dry-run]"
            exit 0
            ;;
        *) echo "Unknown arg: $1" >&2; exit 1 ;;
    esac
done

[[ "$STAGE" == "nvme-check" || "$STAGE" == "fio-ro" || "$STAGE" == "ladder" || "$STAGE" == "batch" ]] || { echo "Invalid stage: $STAGE" >&2; exit 1; }
[[ $(id -u) == 1014 ]] || { echo "Run as maxiangyu (uid 1014)" >&2; exit 1; }

SW_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
P5_DIR="$(cd "$SW_DIR/.." && pwd)"
KO_PATH="$P5_DIR/driver-map/xdma/xdma.ko"
[[ -f "$KO_PATH" ]] || { echo "Missing compiled P5-min driver: $KO_PATH" >&2; exit 1; }
EXPECTED_SRCVER=$(/usr/sbin/modinfo -F srcversion "$KO_PATH")

# Dry-run preflight as maxiangyu before sudo.
/usr/bin/python3 "$SW_DIR/p5_run.py" --stage "$STAGE" $TRACE_FLAG --verify-ddr --dry-run
if (( DRY )); then exit 0; fi

[[ "$EXPECTED_SRCVER" == 6C44FB8D2A7840D82EA0143 ]] || exit 1
RUN_DIR="$P5_DIR/runs/${STAGE}-$(date +%Y%m%d-%H%M%S)"
mkdir -m 700 "$RUN_DIR"
echo "P5_RUN_DIR=$RUN_DIR"

sudo /bin/bash -s -- "$STAGE" "$RUN_DIR" "$EXPECTED_SRCVER" "$SW_DIR" "$TRACE_FLAG" "${P5_BATCH_SPEC:-}" "${P5_ALLOW_WRITE:-0}" <<'ROOT'
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
STAGE="$1"
RUN_DIR="$2"
EXPECTED_SRCVER="$3"
SW_DIR="$4"
TRACE_FLAG="${5:-}"
BATCH_SPEC="${6:-}"
ALLOW_WRITE="${7:-0}"

# Run log writes as the invoking user. Each mark completes fsync before returning.
mark() {
    local line="$EPOCHREALTIME [handoff] $*"
    printf '%s\n' "$line" | runuser -u maxiangyu -- /usr/bin/dd \
        of="$RUN_DIR/handoff.log" oflag=append conv=notrunc,fsync status=none
    printf '%s\n' "$line"
}
mark "preflight begin stage=$STAGE"
BDF="0000:5e:00.0"
DEV="/sys/bus/pci/devices/$BDF"
DRV="/sys/bus/pci/drivers/nvme"
DISK="/dev/nvme0n1"
SERIAL="PHLJ325106GQ1P0UGN"

[[ $(hostname) == debian-qdma-dev ]]
[[ $(readlink -f "$DEV/driver") == "$DRV" ]]
[[ $(readlink -f /sys/class/nvme/nvme0/device) == "$(readlink -f "$DEV")" ]]
[[ $(xargs </sys/class/nvme/nvme0/serial) == "$SERIAL" ]]
[[ $(cat /sys/block/nvme0n1/size) == 1953525168 ]]
[[ $(readlink -f /sys/class/xdma/xdma0_user) == */0000:3b:00.0/xdma/xdma0_user ]]
[[ $(cat "$DEV/iommu_group/type") == identity ]]

LOADED_SRCVER=$(cat /sys/module/xdma/srcversion)
if [[ "$LOADED_SRCVER" != "$EXPECTED_SRCVER" ]]; then
    echo "STOP: loaded xdma srcversion=$LOADED_SRCVER != P5-min $EXPECTED_SRCVER"
    echo "Refusing to auto-reload xdma. Load P5-min driver manually once before running."
    exit 1
fi

[[ $(lsblk -nr -o NAME "$DISK") == nvme0n1 && -z $(ls -A /sys/block/nvme0n1/holders) ]]
if grep -qs " $(cat /sys/block/nvme0n1/dev) " /proc/[0-9]*/mountinfo || grep -q nvme0 /proc/swaps; then
    echo "STOP: NVMe device mounted or in swap"
    exit 1
fi
if fuser -v /dev/ttyUL0 "$DISK" /dev/nvme0 /dev/xdma0_{control,user,bypass}; then
    echo "STOP: device busy"
    exit 1
fi
mark "A begin SSD host-bound"
runuser -u maxiangyu -- /usr/bin/python3 -u "$SW_DIR/p5_run.py" \
    --stage phase-a --verify-ddr --run-dir "$RUN_DIR" --execute </dev/null
[[ -f "$RUN_DIR/phase-a.ok" && ! -e "$RUN_DIR/phase-a.used" ]]
mark "A complete verified reset=1"
mark "B ring preflight begin"
runuser -u maxiangyu -- /usr/bin/python3 -I "$SW_DIR/check_ring.py" </dev/null
mark "B ring preflight complete"
[[ $(readlink -f "$DEV/driver") == "$DRV" && -z $(ls -A /sys/block/nvme0n1/holders) ]]
[[ $(lsblk -nr -o NAME,MOUNTPOINT "$DISK" | xargs) == nvme0n1 ]]
if fuser -v /dev/ttyUL0 "$DISK" /dev/nvme0 /dev/xdma0_{control,user,bypass}; then exit 1; fi
[[ $(xargs </sys/block/nvme0n1/inflight) == "0 0" ]]
S0=$(cat /sys/block/nvme0n1/stat); sleep 2; [[ $(cat /sys/block/nvme0n1/stat) == "$S0" ]]

mark "B digest begin"
DIGEST=$(dd if="$DISK" bs=4096 skip=262144 count=1 iflag=direct status=none | sha256sum | cut -d' ' -f1)
[[ "$DIGEST" != e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855 ]]

restore() {
    local run_rc=$?
    trap - EXIT
    local allow="false"
    if [[ -f "$RUN_DIR/result.json" ]]; then
        allow=$(python3 -c "import json; d=json.load(open('$RUN_DIR/result.json')); print('true' if d.get('allow_rebind') else 'false')" 2>/dev/null || echo "false")
    fi
    if [[ "$run_rc" != 0 || "$allow" != "true" ]]; then
        mark "SCOPE HOLD: allow_rebind=$allow; REFUSING automatic NVMe rebind of $BDF."
        echo "Inspect $RUN_DIR/result.json, $RUN_DIR/proxy.log, and dmesg before manual recovery."
        return 1
    fi
    if [[ ! -L "$DEV/driver" ]]; then
        chown 0:0 "$DEV/config" "$DEV/resource0"
        if fuser -v "$DEV/resource0"; then
            mark "SCOPE HOLD: proxy still holds $DEV/resource0; refusing rebind."
            return 1
        fi
        mark "bind begin $BDF"
        echo "$BDF" >"$DRV/bind"
        mark "bind returned $BDF"
    fi
    udevadm settle --timeout=15 || true
    [[ $(readlink -f "$DEV/driver") == "$DRV" ]]
    for _ in {1..30}; do
        for n in "$DEV"/nvme/nvme*; do
            if [[ -e "$n/serial" && $(xargs <"$n/serial") == "$SERIAL" && $(cat "$n/state") == live ]] && compgen -G "$n/nvme*n1" >/dev/null; then
                mark "RESTORED $BDF $SERIAL $(basename "$n") live"
                return 0
            fi
        done
        sleep 1
    done
    mark "RESTORE NOT VERIFIED"
    return 1
}

trap restore EXIT
trap 'exit 130' INT TERM HUP

mark "Host 4KiB offset=1GiB sha256=$DIGEST"
mark "Handing off $BDF to maxiangyu for P5-min stage=$STAGE (run_dir=$RUN_DIR)"
mark "B unbind begin $BDF"
echo "$BDF" >"$DRV/unbind"
[[ ! -L "$DEV/driver" ]]
mark "B unbind confirmed $BDF"
chown 1014:1014 "$DEV/config" "$DEV/resource0"

mark "B proxy launch requested"
runuser -u maxiangyu -- env D3_READ_HASH="$DIGEST" P5_BATCH_SPEC="$BATCH_SPEC" P5_ALLOW_WRITE="$ALLOW_WRITE" \
    /usr/bin/python3 -u "$SW_DIR/p5_run.py" --stage "$STAGE" $TRACE_FLAG --from-phase-a --verify-ddr --run-dir "$RUN_DIR" --execute </dev/null
ROOT
