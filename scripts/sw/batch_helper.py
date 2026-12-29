"""Guarded batch fio helper for P5-min (read-only by default; explicit double-gated write+flush support)."""
import json
import os
import subprocess as sp
import time
from pathlib import Path

UART_LIMIT = 64
BATCH_BASE_COMMON = [
    "--max-jobs=1",
    "--filename=/dev/nvme0n1",
    "--direct=1",
    "--iodepth=1",
    "--numjobs=1",
    "--offset=1G",
    "--size=32G",
    "--randrepeat=1",
    "--lat_percentiles=1",
    "--percentile_list=50:95:99",
    "--output-format=json",
    "--eta=never",
    "--allow_file_create=0",
]


def is_write_allowed(spec: dict) -> bool:
    return bool(spec.get("allow_write") is True and os.environ.get("P5_ALLOW_WRITE") == "1")


def load_spec() -> dict:
    spec_path = os.environ.get("P5_BATCH_SPEC", "")
    if not spec_path:
        raise RuntimeError("P5_BATCH_SPEC env var is required for --stage batch")
    spec = json.loads(Path(spec_path).read_text())
    jobs = spec.get("jobs", [])
    if not jobs:
        raise RuntimeError("batch spec has no jobs")
    allow_w = is_write_allowed(spec)
    allowed_rw = ("randread", "read", "write", "randwrite") if allow_w else ("randread", "read")
    for j in jobs:
        if j.get("rw") not in allowed_rw:
            raise RuntimeError(f"rw={j.get('rw')!r} not permitted (allow_write={allow_w})")
        if j.get("ioengine") not in ("psync", "io_uring", "sync"):
            raise RuntimeError(f"unexpected ioengine {j.get('ioengine')!r}")
        if int(j.get("number_ios", 0)) <= 0:
            raise RuntimeError(f"number_ios must be >0: {j!r}")
    return spec


def base_assignments(allow_write: bool = False) -> list[str]:
    args = list(BATCH_BASE_COMMON) if allow_write else ["--readonly", *BATCH_BASE_COMMON]
    lines = ["opt="]
    cur = ""
    for arg in args:
        cand = f"{cur} {arg}".strip()
        if cur and len(f'opt="$opt {cand}"') > UART_LIMIT:
            lines.append(f'opt="$opt {cur}"')
            cur = arg
        else:
            cur = cand
    if cur:
        lines.append(f'opt="$opt {cur}"')
    return lines


def job_assignments(j: dict) -> list[str]:
    name = j["name"]
    eng = j["ioengine"]
    rw = j["rw"]
    bs = j["bs"]
    nios = int(j["number_ios"])
    parts = [
        f"--name={name}",
        f"--ioengine={eng}",
        f"--rw={rw}",
        f"--bs={bs}",
        f"--number_ios={nios}",
    ]
    if j.get("offset"):
        parts.append(f"--offset={j['offset']}")
    if j.get("size"):
        parts.append(f"--size={j['size']}")
    if j.get("iodepth") and int(j["iodepth"]) != 1:
        parts.append(f"--iodepth={int(j['iodepth'])}")
    if j.get("batch_submit") and int(j["batch_submit"]) != 1:
        parts.append(f"--iodepth_batch_submit={int(j['batch_submit'])}")
    if j.get("batch_complete") and int(j["batch_complete"]) != 1:
        parts.append(f"--iodepth_batch_complete_min={int(j['batch_complete'])}")
    if j.get("end_fsync"):
        parts.append(f"--end_fsync={int(j['end_fsync'])}")
    if j.get("fsync"):
        parts.append(f"--fsync={int(j['fsync'])}")
    lines = ["j="]
    cur = ""
    for arg in parts:
        cand = f"{cur} {arg}".strip()
        if cur and len(f'j="$j {cand}"') > UART_LIMIT:
            lines.append(f'j="$j {cur}"')
            cur = arg
        else:
            cur = cand
    if cur:
        lines.append(f'j="$j {cur}"')
    return lines


def check_batch() -> None:
    spec = load_spec()
    allow_w = is_write_allowed(spec)
    base = base_assignments(allow_w)
    for line in base:
        assert len(line) <= UART_LIMIT and line.isascii(), f"line too long: {line!r}"
    checked = set()
    for j in spec["jobs"]:
        jlines = job_assignments(j)
        cmd = "fio $opt $j >/tmp/b.json"
        for line in jlines + [cmd]:
            assert len(line) <= UART_LIMIT and line.isascii(), f"line too long: {line!r}"
        sig = (
            j["ioengine"], j["rw"], j["bs"], int(j["number_ios"]),
            j.get("offset", ""), j.get("size", ""),
            int(j.get("iodepth", 1)), int(j.get("batch_submit", 1)),
            int(j.get("batch_complete", 1)), int(j.get("end_fsync", 0)), int(j.get("fsync", 0)),
        )
        if sig not in checked:
            argv = sp.check_output(
                ["/bin/sh", "-c", "\n".join(base + jlines + ["echo $opt $j"])],
                text=True,
            ).split()
            sp.run(["/usr/local/bin/fio", "--parse-only", *argv], check=True)
            checked.add(sig)


def run_batch(runner, u, p, proc_cpu_seconds, StageError) -> None:
    spec = load_spec()
    allow_w = is_write_allowed(spec)
    pause_s = float(spec.get("pause_s", 3.0))
    per_job_timeout = float(spec.get("per_job_timeout_s", 45.0))
    jobs = spec["jobs"]

    runner.result["batch_spec"] = os.environ.get("P5_BATCH_SPEC", "")
    runner.result["allow_write"] = allow_w
    runner.result["batch_results"] = []
    runner.result["batch_completed"] = 0
    runner.result["batch_total"] = len(jobs)

    if spec.get("check_first_4k_sha256"):
        out = runner._guest_cmd(u, p, "dd if=/dev/nvme0n1 bs=4096 count=1 2>/dev/null|sha256sum", timeout=30.0)
        sha = out.splitlines()[-1].split()[0]
        runner.result["first_4k_sha256"] = sha
        exp = spec.get("expected_first_4k_sha256", "")
        runner.note("sha256_4k", f"got={sha} expected={exp or 'none'}")
        if exp and sha != exp:
            raise StageError("sha256_mismatch", f"got={sha} expected={exp}")

    if spec.get("expected_256k_1g_sha256"):
        c1 = "dd if=/dev/nvme0n1 of=/tmp/c2 bs=262144 skip=4096 count=1"
        c2 = "sha256sum /tmp/c2"
        assert len(c1) <= UART_LIMIT and len(c2) <= UART_LIMIT
        runner._guest_cmd(u, p, c1, timeout=30.0)
        out = runner._guest_cmd(u, p, c2, timeout=30.0)
        sha = out.splitlines()[-1].split()[0]
        exp = spec["expected_256k_1g_sha256"]
        runner.result["sha256_256k_1g"] = sha
        runner.note("digest_256k_verified", f"256KiB offset=1GiB sha256={sha}")
        if sha != exp:
            raise StageError("sha256_256k_mismatch", f"got={sha} expected={exp}")

    if allow_w:
        runner._guest_cmd(u, p, "blockdev --setrw /dev/nvme0n1", timeout=15.0)
        ro = runner._guest_cmd(u, p, "blockdev --getro /dev/nvme0n1", timeout=15.0).splitlines()[-1].strip()
        if ro != "0":
            raise StageError("setrw_failed", f"expected getro=0, got {ro!r}")
        runner.note("nvme_setrw", "explicit write mode enabled for offset=1G scratch zone")

    for line in base_assignments(allow_w):
        runner._guest_cmd(u, p, line, timeout=20.0)

    def read_stat():
        out = runner._guest_cmd(u, p, "cat /sys/block/nvme0n1/stat", timeout=15.0)
        return [int(x) for x in out.splitlines()[-1].split()]

    for idx, j in enumerate(jobs, 1):
        name = j["name"]
        rw = j["rw"]
        is_w = rw in ("write", "randwrite")
        nios = int(j["number_ios"])
        for line in job_assignments(j):
            runner._guest_cmd(u, p, line, timeout=20.0)
        st0 = read_stat()
        runner.note("batch_start", f"{idx}/{len(jobs)} {name} {j['ioengine']} {rw} {j['bs']} n={nios}")
        t0 = time.monotonic()
        cpu0 = proc_cpu_seconds(p.pid) if p is not None else 0.0
        runner._guest_cmd(
            u,
            p,
            "fio $opt $j >/tmp/b.json",
            timeout=per_job_timeout,
            timeout_stage="fio_timeout",
        )
        wall_s = time.monotonic() - t0
        cpu_s = (proc_cpu_seconds(p.pid) - cpu0) if p is not None else 0.0
        st1 = read_stat()
        reads_delta = st1[0] - st0[0]
        writes_delta = st1[4] - st0[4]
        sectors_delta = (st1[6] - st0[6]) if is_w else (st1[2] - st0[2])
        if not is_w and writes_delta != 0:
            raise StageError("fio_write_detected", f"{name} writes_delta={writes_delta}")
        if is_w and writes_delta <= 0:
            raise StageError("fio_no_writes", f"{name} writes_delta={writes_delta}")

        raw = runner._guest_cmd(u, p, "cat /tmp/b.json", timeout=45.0)
        json_text = raw[raw.index("{") : raw.rindex("}") + 1]
        record = json.loads(json_text)
        job = record["jobs"][0]
        sec = job["write"] if is_w else job["read"]
        other = job["read"] if is_w else job["write"]
        if not (
            job["error"] == 0
            and sec["io_bytes"] > 0
            and other["io_bytes"] == 0
            and job["trim"]["io_bytes"] == 0
        ):
            raise StageError("fio_bad_result", f"{name} invalid job metrics")

        (runner.dest / f"{name}.json").write_text(json.dumps(record, indent=2) + "\n")
        clat = sec.get("clat_ns", {})
        slat = sec.get("slat_ns", {})
        lat = sec.get("lat_ns", {})
        summary = {
            "idx": idx,
            "name": name,
            "ioengine": j["ioengine"],
            "rw": rw,
            "bs": j["bs"],
            "iodepth": int(j.get("iodepth", 1)),
            "batch_submit": int(j.get("batch_submit", 1)),
            "batch_complete": int(j.get("batch_complete", 1)),
            "end_fsync": int(j.get("end_fsync", 0)),
            "fsync": int(j.get("fsync", 0)),
            "number_ios": nios,
            "stat_reads": reads_delta,
            "stat_writes": writes_delta,
            "stat_sectors": sectors_delta,
            "total_ios": sec.get("total_ios"),
            "runtime_ms": sec.get("runtime"),
            "iops": round(sec["iops"], 2),
            "bw_mib_s": round(sec["bw_bytes"] / 1048576.0, 4),
            "slat_ns_mean": round(slat.get("mean", 0.0), 1),
            "clat_ns_mean": round(clat.get("mean", 0.0), 1),
            "clat_ns_p50": clat.get("percentile", {}).get("50.000000"),
            "clat_ns_p95": clat.get("percentile", {}).get("95.000000"),
            "clat_ns_p99": clat.get("percentile", {}).get("99.000000"),
            "lat_ns_mean": round(lat.get("mean", 0.0), 1),
            "lat_ns_p50": lat.get("percentile", {}).get("50.000000"),
            "lat_ns_p95": lat.get("percentile", {}).get("95.000000"),
            "lat_ns_p99": lat.get("percentile", {}).get("99.000000"),
            "usr_cpu": round(job.get("usr_cpu", 0.0), 2),
            "sys_cpu": round(job.get("sys_cpu", 0.0), 2),
            "wall_s": round(wall_s, 3),
            "proxy_cpu_s": round(cpu_s, 3),
        }
        runner.result["batch_results"].append(summary)
        runner.result["batch_completed"] = idx
        runner.note(
            "batch_done",
            f"{idx}/{len(jobs)} {name} iops={summary['iops']} bw={summary['bw_mib_s']}MiB/s "
            f"lat_p50={summary['lat_ns_p50']}ns clat_p50={summary['clat_ns_p50']}ns "
            f"{'writes' if is_w else 'reads'}={writes_delta if is_w else reads_delta} "
            f"wall={summary['wall_s']}s cpu={summary['proxy_cpu_s']}s",
        )
        if idx < len(jobs) and pause_s > 0:
            time.sleep(pause_s)

    if allow_w and spec.get("verify_write_flush_1g"):
        cmds = [
            "dd if=/dev/urandom of=/tmp/wp bs=4096 count=64 2>/dev/null",
            "sha256sum /tmp/wp",
            "dd if=/tmp/wp of=/dev/nvme0n1 bs=4096 seek=262144 count=64",
            "sync",
            "echo 3 >/proc/sys/vm/drop_caches",
            "dd if=/dev/nvme0n1 of=/tmp/rb bs=4096 skip=262144 count=64",
            "sha256sum /tmp/rb",
        ]
        for c in cmds:
            assert len(c) <= UART_LIMIT, f"cmd too long: {c}"
        runner._guest_cmd(u, p, cmds[0], timeout=30.0)
        src_sha = runner._guest_cmd(u, p, cmds[1], timeout=30.0).splitlines()[-1].split()[0]
        runner._guest_cmd(u, p, cmds[2], timeout=30.0)
        runner._guest_cmd(u, p, cmds[3], timeout=30.0)
        runner._guest_cmd(u, p, cmds[4], timeout=15.0)
        runner._guest_cmd(u, p, cmds[5], timeout=30.0)
        rb_sha = runner._guest_cmd(u, p, cmds[6], timeout=30.0).splitlines()[-1].split()[0]
        runner.result["write_flush_verify"] = {
            "offset_bytes": 1073741824,
            "length_bytes": 262144,
            "src_sha256": src_sha,
            "guest_readback_sha256": rb_sha,
        }
        runner.note("write_flush_verify", f"src={src_sha} guest_rb={rb_sha}")
        if src_sha != rb_sha:
            raise StageError("write_readback_mismatch", f"src={src_sha} guest_rb={rb_sha}")
