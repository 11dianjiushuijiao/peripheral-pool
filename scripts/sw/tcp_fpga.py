"""P5 single remote TCP test. No local disk handoff or module operations."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess as sp
import sys
import time

import batch_helper
import p5_run as p5
import check_ring

ROOT = Path(__file__).resolve().parents[2]
D3 = ROOT.parent / "next/scope-baselines/D3-20261225"
UTIL = str(D3 / "pcie-util")
OUT = ROOT / "build/tcp-fpga"
SSH = ["ssh", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oConnectTimeout=5",
       "-p", "2222", "maxiangyu@10.30.19.2"]
PID = int(sp.check_output(SSH + ['cat ~/scope-tcp/semantic-tcp.pid'], text=True, timeout=10).strip())
BACKEND = {"version": 1, "devices": [{"type": "nvme", "transport": "remote-tcp",
           "remote-host": "10.30.19.2", "remote-service": "7472", "remote-device-id": "nvme0"}]}
TAG = b"SCOPE-TCP-2A-20261229\n"
PATTERN = TAG + bytes(262144 - len(TAG))
GROUPS = json.loads(Path(__file__).with_name("tcp_fio.json").read_text())


def sha(data):
    return hashlib.sha256(data).hexdigest()


ERR = r"I/O error|nvme.*(?:timeout|abort|failed|resetting)|Kernel panic|Oops:|hung task"


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def node():
    data = sp.check_output(SSH + [f"""set -e
cd ~/scope-tcp
test "$(cat semantic-tcp.pid)" = {PID}
test ! -L ~/tcp_pool.img
test "$(stat -c %s ~/tcp_pool.img)" = 107374182400
ss -antp "sport = :7472"
"""], text=True, timeout=12)
    data = "\n".join(row for row in data.splitlines() if not row.startswith("TIME-WAIT"))
    need(len(data.splitlines()) == 2 and 'LISTEN' in data and '10.30.19.2:7472' in data
         and f'"semantic-tcp",pid={PID},' in data, data)
    return data


def direct(n):
    data = sp.check_output(SSH + [f'dd if="$HOME/tcp_pool.img" bs=4096 skip=262144 '
                                  f'count={n} iflag=direct status=none'], timeout=20)
    need(len(data) == n * 4096, "short node2 read")
    return data


def aer(dest, tag):
    for port, ident in (("3a", "8086:2030"), ("3b", "10ee:903f")):
        raw = sp.check_output(["sudo", "-n", "/usr/bin/lspci", "-nn", "-vv", "-s",
                               f"0000:{port}:00.0"], text=True, timeout=12)
        (dest / f"{tag}-{port}.txt").write_text(raw)
        need(ident in raw and re.search(r"Control:.*\bSERR\+", raw) and
             re.search(r"LnkSta:\s+Speed 8GT/s.*Width x8\b", raw), port + " link/SERR")
        for key in ("UESta", "CESta", "DevSta"):
            rows = re.findall(r"(?m)^\s*" + key + r":[ \t]*([^\n]+)", raw)
            need(len(rows) == 1 and len(rows[0].split()) >= 5 and
                 all(x.endswith("-") for x in rows[0].split()), f"{port} {key}: {rows}")
    print(tag, "AER all zero")


def board(dest, tag, *, inspect_hold=False):
    mod = Path("/sys/module/xdma")
    dev = Path("/sys/bus/pci/devices/0000:3b:00.0").resolve(strict=True)
    need((mod / "srcversion").read_text().strip() == check_ring.SRC and
         (mod / "refcnt").read_text().strip() == "0", "driver busy/version")
    for kind in ("user", "control", "bypass"):
        need(dev in Path("/sys/class/xdma/xdma0_" + kind).resolve(strict=True).parents,
             "wrong BDF")
    need(Path("/sys/bus/pci/devices/0000:5e:00.0/nvme/nvme0/state").read_text().strip()
         == "live", "host SSD not live")
    vals = {}
    for name, regs in (("user", dict(sig=0x100054c, mode=0x1000548, idle=0x1000550,
                                      reset=0x100000, intx=0x1000050, route_err=0x1000064)),
                       ("control", dict(ident=0x1100, ctl=0x1104, status=0x1140))):
        for k, addr in regs.items():
            vals[k] = int(sp.check_output([UTIL, "/dev/xdma0_" + name, "read", hex(addr)]), 16)
    with open("/dev/xdma0_control", "rb", buffering=0) as fd:
        a = check_ring.ABI
        try:
            vals["session"] = a.unpack(fcntl.ioctl(fd, check_ring.STATUS, a.pack(5, *([0]*8))))
        except OSError as exc:
            vals["session_errno"] = exc.errno
    (dest / f"{tag}-board.json").write_text(json.dumps(vals))
    print(tag, vals)
    need(vals["sig"] == 0x53434d31 and vals["mode"] == vals["intx"] == vals["route_err"] == 0
         and vals["idle"] == 1 and vals["ident"] & 0xffff0f00 == 0x1fc10100 and
         not vals["ctl"] & 0x8000001 and not vals["status"] & ~0x46, "board not stopped")
    if inspect_hold:
        import errno
        need(vals.get("session_errno") == errno.ESTALE, "expected lost owner")
    else:
        need("session" in vals and vals["session"][3] == vals["session"][5] == 0,
             "session unavailable or SR_HOLD")
    need((mod / "refcnt").read_text().strip() == "0", "busy after checks")
    return vals


class Runner(p5.SafeRunner):
    def run_batch(self, u, p):
        cmd = lambda line: self._guest_cmd(u, p, line, timeout=40)
        try:
            log = cmd("dmesg >/tmp/dm && tail -n 25 /tmp/dm")
            need(not re.search(ERR, log, re.I), "guest kernel error")
            need(cmd("cat /sys/class/nvme/nvme0/state") == "live", "not live")
            if self.args.test != "verify":
                self.performance(u, p)
                return
            cmd("d=/dev/nvme0n1")
            cmd("blockdev --setrw $d")
            need(cmd("blockdev --getro $d") == "0", "not writable")
            cmd("dd if=/dev/zero of=/tmp/wp bs=4096 count=64")
            cmd("echo SCOPE-TCP-2A-20261229 >/tmp/tag")
            cmd("dd if=/tmp/tag of=/tmp/wp conv=notrunc")
            src = cmd("sha256sum /tmp/wp").split()[0]
            need(src == sha(PATTERN), "guest source mismatch")
            cmd("dd if=/tmp/wp of=$d bs=4096 seek=262144 count=64 conv=fsync")
            cmd("echo 3 >/proc/sys/vm/drop_caches")
            cmd("dd if=$d of=/tmp/rb bs=4096 skip=262144 count=64")
            rb = cmd("sha256sum /tmp/rb").split()[0]
            need(src == rb, "guest readback mismatch")
            cmd("cmp /tmp/wp /tmp/rb")
            self.result["sha256"] = [src, rb]
            self.note("guest_verified", src)
        except (RuntimeError, p5.StageError) as e:
            if isinstance(e, p5.StageError) and e.stage != "cmd_rc_nonzero":
                raise
            # A verified shell prompt permits orderly shutdown on a check failure.
            self.result["validation_error"] = str(e)
            self.note("validation_error", str(e))

    def performance(self, u, p):
        self.cpu = []
        super().run_batch(u, p)
        results = self.result["batch_results"]
        need(len(results) == len(self.cpu), "CPU sample count")
        for job, sample in zip(results, self.cpu):
            job.update(sample)
            need(job["total_ios"] == job["number_ios"], "I/O count mismatch")
            if job["fsync"]:
                fio = json.loads((self.dest / (job["name"] + ".json")).read_text())
                need(fio["jobs"][0]["sync"]["total_ios"] >= job["number_ios"] - 1,
                     "missing fsync operations")

    def _guest_cmd(self, u, p, cmd, *args, **kwargs):
        if cmd != "fio $opt $j >/tmp/b.json":
            return super()._guest_cmd(u, p, cmd, *args, **kwargs)
        # Sample the same process across the guest command, including UART echo.
        before = remote_cpu()
        start = time.monotonic()
        a = p5.proc_cpu_seconds(p.pid)
        result = super()._guest_cmd(u, p, cmd, *args, **kwargs)
        delta = p5.proc_cpu_seconds(p.pid) - a
        wall = time.monotonic() - start
        after = remote_cpu()
        need(before[0] == after[0], "agent restarted")
        interval = after[1] - before[1]
        sample = dict(a_s=wall, b_s=interval, a_cpu_pct=100 * delta / wall,
                      b_cpu_pct=100 * (after[2] - before[2]) / interval)
        self.cpu.append(sample)
        self.note("cpu_window", **sample)
        return result


def remote_cpu():
    code = ("import os,time; "
            f"s=open('/proc/{PID}/stat').read().split(); "
            "assert s[1]=='(semantic-tcp)'; "
            "print(s[21],time.monotonic(),(int(s[13])+int(s[14]))/os.sysconf('SC_CLK_TCK'))")
    return list(map(float, sp.check_output(SSH + ["python3 -c " + shlex.quote(code)],
                                           timeout=10).split()))


def spec_for(test):
    jobs = GROUPS[test]
    for job in jobs:
        need(re.fullmatch(r"[a-z0-9_]+", job["name"]) and
             job["bs"] in ("4k", "16k", "64k", "256k") and
             job["rw"] in ("read", "randread", "write", "randwrite") and
             job["ioengine"] in ("io_uring", "psync") and
             not ({"offset", "size"} & job.keys()), "invalid job")
    return dict(jobs=jobs, pause_s=2, per_job_timeout_s=60,
                allow_write=test in ("writes", "writes_seq", "writes_rnd", "writes_rnd_a", "writes_rnd_b", "qwrite", "qwrite_flush", "qwrite_conc"))


def run(test):
    root = OUT / (test + time.strftime("-%Y%m%d-%H%M%S"))
    root.mkdir(mode=0o700)
    print(root)
    (root / "node-pre").write_text(node())
    aer(root, "pre")
    board(root, "pre")
    if test == "check":
        return
    if test in GROUPS:
        need(any(OUT.glob("verify-*/PASS")), "2A has not passed")
        spec = spec_for(test)
        specpath = root / "spec.json"
        specpath.write_text(json.dumps(spec, indent=2))
        os.environ["P5_BATCH_SPEC"] = str(specpath)
        os.environ["P5_ALLOW_WRITE"] = "1" if spec["allow_write"] else "0"
        batch_helper.load_spec()
    config = root / "backend.json"
    config.write_text(json.dumps(BACKEND))
    proxy = ["stdbuf", "-oL", str(ROOT / "build/qemu-p5"), "-machine", "q35", "-S",
             "-m", "128M", "-display", "none", "-monitor", "none", "-serial", "none",
             "-device", "pcie-root-port,id=scope-rp", "-device",
             f"scope-fpga-vswitch,id=scope,bus=scope-rp,backend-config={config},"
             "fpga-host-bdf=0000:3b:00.0,xdma-user-dev=/dev/xdma0_user,"
             "xdma-ctrl-dev=/dev/xdma0_control,xdma-bypass-dev=/dev/xdma0_bypass,"
             "guest-ddr-base=0x80000000,guest-ddr-size=0x80000000,"
             "bypass-coherent-alias-base=0x100000000,guest-mem-raw-fallback=off,"
             "dma32-ring-size=0x10000", "-L", str(ROOT / "qemu/pc-bios"),
             "-d", "guest_errors", "-D", str(root / "errors.log")]
    sys.argv = [sys.argv[0], "--stage", "batch", "--execute", "--from-phase-a",
                "--run-dir", str(root), "--pcie-util", UTIL, "--qemu", proxy[2],
                "--fw-payload", str(D3 / "RV_BOOT_fio.bin"), "--bootrom", str(D3 / "bootrom.bin"),
                "--proxy-cmd", shlex.join(proxy), "--backends", str(config),
                "--expected-serial", "nvme0", "--expected-sectors", "209715200"]
    args = p5.parse_args()
    args.test = test
    need(sha(Path(args.fw_payload).read_bytes()) ==
         "5ccd5a8fbe3f86baa5d1e1a977162831eb1273ae939af593ab0c557eaba54f3d", "image mismatch")
    os.environ["D3_READ_HASH"] = sha(direct(1))
    runner = Runner(args, root)
    try:
        runner.phase_a()
        sp.run([sys.executable, "-IB", str(ROOT / "scripts/sw/check_ring.py")], check=True)
        aer(root, "held")
        board(root, "held")
        rc = runner.run()
    finally:
        aer(root, "post")
        try:
            board(root, "post")
        finally:
            (root / "node-post").write_text(node())

    r = runner.result
    log = (root / "proxy.log").read_text(errors="replace")
    console = (root / "console.log").read_text(errors="replace")
    need(not rc and r["clean_release"] and r["guest_poweroff_confirmed"] and
         "validation_error" not in r, str(r.get("validation_error") or r.get("failure_reason")))
    need("VS=0x10200" in log and "shutdown Flush completed=1 CC.SHN=1" in log and
         "transport=remote-tcp" in log and not re.search(ERR, console, re.I), "shutdown/kernel check")
    if test == "verify":
        disk = direct(64)
        need(disk == PATTERN and r["sha256"] == [sha(disk)]*2, "node2 mismatch")
        print("3-way SHA256", sha(disk))
        (root / "node2.sha256").write_text(sha(disk) + "\n")
    (root / "PASS").write_text("ok\n")
    print("PASS", root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("test", choices=["check", "verify", *GROUPS])
    parser.add_argument("--execute", action="store_true")
    opt = parser.parse_args()
    need(opt.execute and os.getuid() == 1014 and os.uname().nodename == "debian-qdma-dev"
         and sp.check_output(["git", "branch", "--show-current"], cwd=ROOT).strip()
         == b"feat/tcp-transport", "explicit --execute on 132 feature branch only")
    OUT.mkdir(exist_ok=True)
    with (OUT / "guard.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(opt.test)
