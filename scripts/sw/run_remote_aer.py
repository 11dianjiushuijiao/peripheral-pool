"""AER-guarded runner for P5-min Remote RDMA semantic runs (never touches local 5e:00.0; enforces master15 readonly)."""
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

HOST_B = "maxiangyu@10.30.19.15"
HOST_B_IP = "10.30.19.15"
HOST_B_SERVICE = "7471"
HOST_B_SERIAL = "BTLJ910006931P0FGN"
HOST_B_SECTORS = "1953525168"
HOST_B_1G_HASH = "e3c69ed27f7d1f6fedfddcf1e484083974001ce1ec87afca7a3c7e918086db5e"
DEFAULT_BACKEND = str(ROOT / "runs/remote-semantic-20261227/backend-remote-semantic.json")


def ssh_b(cmd: str, timeout: int = 20, check: bool = True) -> sp.CompletedProcess:
    return sp.run(
        ["ssh", "-n", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", HOST_B, cmd],
        text=True,
        capture_output=True,
        timeout=timeout,
        check=check,
    )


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


def get_host_b_stat() -> list[int]:
    out = ssh_b("cat /sys/block/nvme0n1/stat").stdout.strip()
    return [int(x) for x in out.split()]


def check_host_b_ready() -> None:
    out = ssh_b(
        "mount | grep -q nvme0 && echo MOUNTED || echo UNMOUNTED; "
        "pgrep -af '[s]cope-p5-remote/bin/semantic' || echo NO_AGENT; "
        "cat /sys/class/nvme/nvme0/serial"
    ).stdout
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    need("UNMOUNTED" in lines, f"master15 nvme0n1 mounted! {out}")
    need("NO_AGENT" in lines, f"stale semantic agent running on master15! {out}")
    need(HOST_B_SERIAL in lines[-1], f"master15 serial mismatch: {lines[-1]!r}")


def start_host_b_agent(run_id: str, trace: bool, agent_bin: str, allow_write: bool = False) -> tuple[str, str]:
    remote_log = f"/home/maxiangyu/scope-p5-remote/logs/{run_id}.log"
    remote_trace = f"/home/maxiangyu/scope-p5-remote/logs/{run_id}_trace.csv"
    env_part = f"SCOPE_RUN_ID={run_id}" + (f" SCOPE_TRACE_FILE={remote_trace}" if trace else "")
    bin_path = agent_bin if agent_bin else (
        "/home/maxiangyu/scope-p5-remote/bin/semantic-trace" if trace else "/home/maxiangyu/scope-p5-remote/bin/semantic"
    )
    ro_flag = "" if allow_write else "--readonly "
    launch = (
        f"rm -f {remote_log} {remote_trace}; "
        f"nohup sudo -n env {env_part} {bin_path} "
        f"--listen {HOST_B_IP} --service {HOST_B_SERVICE} --rdma-device iwo3 "
        f"--device-id remote-nvme0 --controller /dev/nvme0 --namespace /dev/nvme0n1 "
        f"--namespace-id 1 --staging-size 4194304 {ro_flag}"
        f">{remote_log} 2>&1 </dev/null & echo $!"
    )
    ssh_b(launch)
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        txt = ssh_b(f"cat {remote_log} 2>/dev/null || true", check=False).stdout
        exp_ro = 0 if allow_write else 1
        if f"listening on {HOST_B_IP}:{HOST_B_SERVICE} for remote-nvme0 readonly={exp_ro}" in txt:
            print(f"[HOST-B READY] {txt.strip()}", flush=True)
            return remote_log, remote_trace
        time.sleep(0.2)
    txt = ssh_b(f"cat {remote_log} 2>/dev/null || true", check=False).stdout
    raise RuntimeError(f"Host B agent did not start listening: {txt!r}")


def stop_and_collect_host_b(remote_log: str, remote_trace: str, run_dir: Path, trace: bool) -> dict:
    # Wait up to 6s for clean exit after proxy closes RDMA session
    deadline = time.monotonic() + 6.0
    exited_clean = False
    while time.monotonic() < deadline:
        r = ssh_b("pgrep -f '[s]cope-p5-remote/bin/semantic' || true", check=False)
        if not r.stdout.strip():
            exited_clean = True
            break
        time.sleep(0.25)
    if not exited_clean:
        ssh_b("sudo -n pkill -TERM -f 'scope-p5-remote/bin/semantic' || true", check=False)
        time.sleep(1.0)
        ssh_b("sudo -n pkill -KILL -f 'scope-p5-remote/bin/semantic' || true", check=False)
    sp.run(["scp", "-q", "-o", "BatchMode=yes", f"{HOST_B}:{remote_log}", str(run_dir / "agent.log")], check=False)
    agent_log = (run_dir / "agent.log").read_text(errors="replace") if (run_dir / "agent.log").is_file() else ""
    trace_info = ""
    if trace:
        cp = sp.run(["scp", "-q", "-o", "BatchMode=yes", f"{HOST_B}:{remote_trace}", str(run_dir / "agent_trace.csv")], check=False)
        m = re.search(r"P5 trace saved=(\d+) dropped=(\d+)", agent_log)
        trace_info = m.group(0) if m else f"NOT_FOUND (scp_rc={cp.returncode})"
        print(f"[HOST-B TRACE] {trace_info}", flush=True)
    return {"exited_clean": exited_clean, "agent_log": agent_log, "trace_info": trace_info}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=["nvme-check", "batch"], default="batch")
    ap.add_argument("--spec", default="")
    ap.add_argument("--audit-dir", required=True)
    ap.add_argument("--backends", default=DEFAULT_BACKEND)
    ap.add_argument("--agent-bin", default="")
    ap.add_argument("--trace", action="store_true")
    ap.add_argument("--allow-write", action="store_true")
    ap.add_argument("--max-boot-retries", type=int, default=3)
    ap.add_argument("--max-freeze-retries", type=int, default=2)
    args = ap.parse_args()

    if args.stage == "batch" and not args.spec:
        raise SystemExit("--spec is required for --stage batch")

    spec = Path(args.spec).resolve() if args.spec else None
    audit = Path(args.audit_dir).resolve()
    audit.mkdir(parents=True, exist_ok=True)
    attempts = []

    for attempt in range(1, args.max_boot_retries + args.max_freeze_retries + 2):
        tag = f"try{attempt}"
        run_id = f"remote-{args.stage}-{time.strftime('%Y%m%d-%H%M%S')}"
        run_dir = ROOT / "runs" / run_id
        run_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        print(f"\n=== REMOTE ATTEMPT {attempt} (stage={args.stage}, spec={spec.name if spec else 'none'}, trace={args.trace}) ===", flush=True)

        accept_mod["check_idle"]()
        capture_aer(audit, f"{tag}-pre")
        check_host_b_ready()
        b_stat0 = get_host_b_stat()
        dmesg_before = accept_mod["kernel"]()

        # Phase A + Ring preflight (local 5e:00.0 stays bound to nvme the entire time!)
        sp.run(
            ["/usr/bin/python3", "-Bu", "sw/p5_run.py", "--stage", "phase-a", "--verify-ddr", "--run-dir", str(run_dir), "--execute"],
            check=True,
        )
        sp.run(["/usr/bin/python3", "-I", "sw/check_ring.py"], check=True)

        pre_hash = ssh_b("sudo -n dd if=/dev/nvme0n1 bs=4096 skip=262144 count=1 iflag=direct status=none | sha256sum | cut -d' ' -f1").stdout.strip()
        need(len(pre_hash) == 64, f"bad master15 pre_hash: {pre_hash!r}")
        remote_log, remote_trace = start_host_b_agent(run_id, args.trace, args.agent_bin, allow_write=args.allow_write)
        env = os.environ.copy()
        env["D3_READ_HASH"] = pre_hash
        if args.allow_write:
            env["P5_ALLOW_WRITE"] = "1"
        env["SCOPE_RUN_ID"] = run_id
        if spec:
            env["P5_BATCH_SPEC"] = str(spec)

        cmd = [
            "/usr/bin/python3", "-Bu", "sw/p5_run.py",
            "--stage", args.stage,
            "--from-phase-a",
            "--verify-ddr",
            "--backends", args.backends,
            "--expected-serial", HOST_B_SERIAL,
            "--expected-sectors", HOST_B_SECTORS,
            "--run-dir", str(run_dir),
            "--execute",
        ] + (["--trace"] if args.trace else [])

        log_path = audit / f"{tag}.log"
        rc = 1
        try:
            with log_path.open("w", buffering=1) as lf:
                proc = sp.Popen(cmd, stdout=sp.PIPE, stderr=sp.STDOUT, text=True, errors="replace", env=env)
                for line in proc.stdout:
                    lf.write(line)
                    if any(k in line for k in ("[proxy_ready]", "[boot_", "[nvme_verified]", "[digest_verified]", "[batch_", "[nvme_setrw]", "[write_flush_verify]", "[stage_failed]", "[guest_poweroff", "[proxy_exited]", "SCOPE HOLD", "P5 trace saved=")):
                        print(line, end="", flush=True)
                rc = proc.wait()
        finally:
            b_info = stop_and_collect_host_b(remote_log, remote_trace, run_dir, args.trace)

        b_stat1 = get_host_b_stat()
        b_reads = b_stat1[0] - b_stat0[0]
        b_writes = b_stat1[4] - b_stat0[4]
        if not args.allow_write:
            need(b_writes == 0, f"CRITICAL: master15 nvme0n1 write_ios_delta={b_writes} != 0!")
        print(f"[HOST-B STAT] reads_delta={b_reads} writes_delta={b_writes} exited_clean={b_info['exited_clean']}", flush=True)

        time.sleep(1.0)
        dmesg_after = accept_mod["kernel"]()
        delta = dmesg_after[dmesg_after.index(dmesg_before[-1]) + 1:] if dmesg_before and dmesg_before[-1] in dmesg_after else dmesg_after[-40:]
        (audit / f"{tag}.dmesg").write_text("\n".join(delta) + "\n")

        capture_aer(audit, f"{tag}-post")
        board = check_board_stopped()
        res = json.loads((run_dir / "result.json").read_text()) if (run_dir / "result.json").is_file() else {}
        rec = {
            "attempt": attempt,
            "rc": rc,
            "run_dir": str(run_dir),
            "status": res.get("status"),
            "failure_stage": res.get("failure_stage"),
            "batch_completed": res.get("batch_completed"),
            "batch_total": res.get("batch_total"),
            "clean_release": res.get("clean_release"),
            "host_b_reads": b_reads,
            "host_b_writes": b_writes,
            "host_b_clean": b_info["exited_clean"],
            "board": {k: hex(v) for k, v in board.items()},
        }
        attempts.append(rec)
        (audit / "attempts.json").write_text(json.dumps(attempts, indent=2) + "\n")

        if rc == 0 and res.get("status") == "ok" and res.get("clean_release"):
            accept_mod["check_kernel"](delta)
            accept_mod["check_idle"]()
            if args.trace:
                proxy_txt = (run_dir / "proxy.log").read_text(errors="replace")
                m = re.search(r"P5 trace saved=(\d+) dropped=(\d+)", proxy_txt)
                print(f"[HOST-A TRACE] {m.group(0) if m else 'NOT FOUND'}", flush=True)
                need(m is not None and int(m.group(1)) > 0 and int(m.group(2)) == 0, "Host A trace check failed")
                mb = re.search(r"P5 trace saved=(\d+) dropped=(\d+)", b_info["agent_log"])
                need(mb is not None and int(mb.group(1)) > 0 and int(mb.group(2)) == 0, "Host B trace check failed")
            wfv = res.get("write_flush_verify")
            if args.allow_write and wfv:
                host_b_sha = ssh_b("sudo -n dd if=/dev/nvme0n1 bs=4096 skip=262144 count=64 iflag=direct status=none | sha256sum | cut -d' ' -f1", timeout=30).stdout.strip()
                print(f"[HOST-B WRITE VERIFY] guest={wfv['src_sha256']} host_b={host_b_sha}", flush=True)
                need(host_b_sha == wfv["src_sha256"], f"Host B physical readback mismatch: {host_b_sha} != {wfv['src_sha256']}")
                (audit / "write_flush_verify.json").write_text(json.dumps({**wfv, "host_b_physical_sha256": host_b_sha}, indent=2) + "\n")
            print(f"[PASS] remote {args.stage} run_dir={run_dir}", flush=True)
            return 0

        fstage = res.get("failure_stage")
        boot_fails = sum(1 for a in attempts if a.get("failure_stage") == "boot_timeout")
        freeze_fails = sum(1 for a in attempts if a.get("failure_stage") == "fio_timeout")
        clean_stopped = (
            board["mode"] == 0 and board["idle"] == 1 and board["intx_level"] == 0 and (board["c2h1_ctl"] & 1) == 0
        )
        frozen_with_intx = (
            board["mode"] == 1 and board["intx_level"] == 1 and board["route_err"] == 0
        )
        can_retry = (
            board["sig"] == 0x53434D31
            and board["route_err"] == 0
            and (clean_stopped or frozen_with_intx)
            and (
                (fstage == "boot_timeout" and boot_fails <= args.max_boot_retries)
                or (fstage == "fio_timeout" and freeze_fails <= args.max_freeze_retries)
            )
        )
        if can_retry:
            print(f"[RETRY] Pure Guest {fstage} on attempt {attempt} (AER=0, CLOSED, idle=1, C2H1=0). Running recover_remote_hold.py...", flush=True)
            r = sp.run(
                ["sudo", "-n", "python3", "-IBu", "sw/recover_remote_hold.py", "--recover"],
                text=True,
                capture_output=True,
                timeout=60,
            )
            (audit / f"{tag}-recover.log").write_text(r.stdout + r.stderr)
            need(r.returncode == 0 and "REMOTE RECOVERY PASS" in r.stdout, f"remote recovery failed: {r.stdout[-300:]}")
            print(f"[RECOVERED] attempt {attempt} cleanly recovered; retrying.", flush=True)
            continue

        print(f"[STOP] Failure or retry limit reached: {rec}", flush=True)
        return 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
