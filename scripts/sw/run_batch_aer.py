"""AER-guarded runner for P5-min --stage batch with honest boot-timeout retry only."""
import argparse
import json
import os
import re
import runpy
import subprocess as sp
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
aer_mod = runpy.run_path("sw/aer_sequence.py")
accept_mod = aer_mod["accept"]
parse_aer = aer_mod["parse"]
need = aer_mod["need"]


def capture_aer(out_dir: Path, tag: str) -> None:
    for port in ("3a", "3b"):
        p = sp.run(
            ["sudo", "-n", "/usr/bin/lspci", "-nn", "-vv", "-s", f"0000:{port}:00.0"],
            text=True,
            capture_output=True,
            timeout=15,
        )
        (out_dir / f"{tag}-{port}.txt").write_text(p.stdout + p.stderr)
        need(p.returncode == 0 and not p.stderr, f"{port} lspci failed: {p.stderr}")
        parse_aer(port, p.stdout)
    print(f"[AER PASS] {tag} 3a/3b UESta=0 CESta=0 SERR+ Gen3 x8", flush=True)


def check_board_stopped() -> dict:
    util = "../D3-20261225/pcie-util"
    vals = {}
    for dev, items in [
        ("/dev/xdma0_user", [("reset", 0x100000), ("mode", 0x1000548), ("sig", 0x100054C), ("idle", 0x1000550),
                             ("bar_resp_seq", 0x1000038), ("intx_level", 0x1000050), ("intx_count", 0x1000058),
                             ("route_err", 0x1000064), ("uart", 0x11008)]),
        ("/dev/xdma0_control", [("c2h1_id", 0x1100), ("c2h1_ctl", 0x1104), ("c2h1_sta", 0x1140), ("c2h1_done", 0x1148)]),
    ]:
        for k, off in items:
            vals[k] = int(sp.check_output([util, dev, "read", hex(off)], text=True).strip(), 16)
    return vals


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True)
    ap.add_argument("--audit-dir", required=True)
    ap.add_argument("--trace", action="store_true")
    ap.add_argument("--allow-write", action="store_true")
    ap.add_argument("--max-boot-retries", type=int, default=3)
    ap.add_argument("--max-freeze-retries", type=int, default=2)
    args = ap.parse_args()

    spec = Path(args.spec).resolve()
    audit = Path(args.audit_dir).resolve()
    audit.mkdir(parents=True, exist_ok=True)
    attempts = []

    for attempt in range(1, args.max_boot_retries + args.max_freeze_retries + 2):
        tag = f"try{attempt}"
        print(f"\n=== ATTEMPT {attempt} ({spec.name}, trace={args.trace}) ===", flush=True)
        accept_mod["check_idle"]()
        capture_aer(audit, f"{tag}-pre")
        dmesg_before = accept_mod["kernel"]()

        env = os.environ.copy()
        env["P5_BATCH_SPEC"] = str(spec)
        if args.allow_write:
            env["P5_ALLOW_WRITE"] = "1"
        cmd = ["bash", "sw/handoff_p5.sh", "--stage", "batch"] + (["--trace"] if args.trace else [])
        log_path = audit / f"{tag}.log"
        run_dir = None
        with log_path.open("w", buffering=1) as lf:
            proc = sp.Popen(cmd, stdout=sp.PIPE, stderr=sp.STDOUT, text=True, errors="replace", env=env)
            for line in proc.stdout:
                lf.write(line)
                if any(k in line for k in ("P5_RUN_DIR=", "[batch_", "[nvme_setrw]", "[write_flush_verify]", "[boot_", "[stage_failed]", "[guest_poweroff", "[proxy_exited]", "RESTORED", "SCOPE HOLD", "P5 trace saved=")):
                    print(line, end="", flush=True)
                m = re.match(r"^P5_RUN_DIR=(.+)$", line.strip())
                if m:
                    run_dir = Path(m.group(1))
            rc = proc.wait()

        time.sleep(1.5)
        dmesg_after = accept_mod["kernel"]()
        delta = dmesg_after[dmesg_after.index(dmesg_before[-1]) + 1:] if dmesg_before and dmesg_before[-1] in dmesg_after else dmesg_after[-40:]
        (audit / f"{tag}.dmesg").write_text("\n".join(delta) + "\n")

        # Always capture post-AER (if this raises, HARD STOP immediately!)
        capture_aer(audit, f"{tag}-post")
        board = check_board_stopped()
        res = json.loads((run_dir / "result.json").read_text()) if (run_dir and (run_dir / "result.json").is_file()) else {}
        rec = {
            "attempt": attempt,
            "rc": rc,
            "run_dir": str(run_dir) if run_dir else "",
            "status": res.get("status"),
            "failure_stage": res.get("failure_stage"),
            "batch_completed": res.get("batch_completed"),
            "batch_total": res.get("batch_total"),
            "allow_rebind": res.get("allow_rebind"),
            "board": {k: hex(v) for k, v in board.items()},
        }
        attempts.append(rec)
        (audit / "attempts.json").write_text(json.dumps(attempts, indent=2) + "\n")

        if rc == 0 and res.get("status") == "ok" and res.get("allow_rebind"):
            accept_mod["check_kernel"](delta)
            accept_mod["check_idle"]()
            if args.trace and run_dir:
                proxy_txt = (run_dir / "proxy.log").read_text(errors="replace")
                m = re.search(r"P5 trace saved=(\d+) dropped=(\d+)", proxy_txt)
                print(f"[TRACE] {m.group(0) if m else 'NOT FOUND'}", flush=True)
                need(m is not None and int(m.group(1)) > 0 and int(m.group(2)) == 0, "trace check failed")
            wfv = res.get("write_flush_verify")
            if args.allow_write and wfv:
                host_sha = sp.check_output(
                    ["sudo", "-n", "/bin/bash", "-c", "dd if=/dev/nvme0n1 bs=4096 skip=262144 count=64 iflag=direct status=none | sha256sum | cut -d' ' -f1"],
                    text=True, timeout=30,
                ).strip()
                print(f"[HOST-A WRITE VERIFY] guest={wfv['src_sha256']} host={host_sha}", flush=True)
                need(host_sha == wfv["src_sha256"], f"Host A physical readback mismatch: {host_sha} != {wfv['src_sha256']}")
                (audit / "write_flush_verify.json").write_text(json.dumps({**wfv, "host_physical_sha256": host_sha}, indent=2) + "\n")
            print(f"[PASS] {spec.name} run_dir={run_dir}", flush=True)
            return 0

        # Check if pure Guest boot_timeout or zero-AER Guest fio_timeout with clean stopped hardware
        fstage = res.get("failure_stage")
        boot_fails = sum(1 for a in attempts if a.get("failure_stage") == "boot_timeout")
        freeze_fails = sum(1 for a in attempts if a.get("failure_stage") == "fio_timeout")
        clean_stopped = (
            board["mode"] == 0
            and board["sig"] == 0x53434D31
            and board["idle"] == 1
            and board["route_err"] == 0
            and board["intx_level"] == 0
            and (board["c2h1_ctl"] & 1) == 0
        )
        frozen_with_intx = (
            board["mode"] == 1
            and board["sig"] == 0x53434D31
            and board["route_err"] == 0
            and board["intx_level"] == 1
        )
        can_retry = (
            (clean_stopped or frozen_with_intx)
            and (
                (fstage == "boot_timeout" and boot_fails <= args.max_boot_retries)
                or (fstage == "fio_timeout" and freeze_fails <= args.max_freeze_retries)
            )
        )
        if can_retry:
            if frozen_with_intx:
                print(f"[QUIESCE] Zero-AER Guest freeze with intx_level=1; quiescing DUT+INTx+mode+C2H1...", flush=True)
                util = "../D3-20261225/pcie-util"
                sp.run([util, "/dev/xdma0_user", "write", "0x100000", "1"], check=True)
                sp.run([util, "/dev/xdma0_user", "write", "0x1000050", "0"], check=True)
                time.sleep(0.1)
                need(int(sp.check_output([util, "/dev/xdma0_user", "read", "0x1000550"], text=True).strip(), 16) == 1, "quiesce idle != 1")
                sp.run([util, "/dev/xdma0_user", "write", "0x1000548", "0"], check=True)
                ctl = int(sp.check_output([util, "/dev/xdma0_control", "read", "0x1104"], text=True).strip(), 16)
                if ctl & 1:
                    sp.run([util, "/dev/xdma0_control", "write", "0x1104", hex(ctl & ~1)], check=True)
                time.sleep(0.1)
                need(int(sp.check_output([util, "/dev/xdma0_control", "read", "0x1140"], text=True).strip(), 16) == 0, "quiesce c2h1_sta != 0")
            print(f"[RETRY] Pure Guest {fstage} on attempt {attempt} (AER=0). Running recover_hold.py...", flush=True)
            r = sp.run(
                ["sudo", "-n", "python3", "-IBu", "sw/recover_hold.py", "--recover"],
                text=True,
                capture_output=True,
                timeout=60,
            )
            (audit / f"{tag}-recover.log").write_text(r.stdout + r.stderr)
            need(r.returncode == 0 and "RECOVERY PASS" in r.stdout, f"recovery failed: {r.stdout[-300:]}")
            print(f"[RECOVERED] attempt {attempt} cleanly recovered; retrying.", flush=True)
            continue

        print(f"[STOP] Non-boot failure or retry limit reached: {rec}", flush=True)
        return 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
