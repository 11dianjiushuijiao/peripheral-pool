#!/usr/bin/env python3
"""S1 safe layered runner for P5-min (D3-1 basic-boot, D3-2 empty-topo,
D3-3 nvme-check, D3-4 fio-ro) with strict timeout classification and
zero-auto-reset / zero-auto-rebind safety guarantees.
"""
from pathlib import Path
import argparse
from datetime import datetime
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess as sp
import sys
import tempfile
import time

import pexpect

SW_DIR = Path(__file__).resolve().parent
P5_DIR = SW_DIR.parent
BASELINES = P5_DIR.parent
D1_DIR = BASELINES / "D1-20261225"
D3_DIR = BASELINES / "D3-20261225"

DEFAULT_SERIAL = "PHLJ325106GQ1P0UGN"
DEFAULT_SECTORS = "1953525168"
PROMPT_RE = r"(?:~ # |DUT# )"

FIO_COMMON = [
    "--readonly",
    "--max-jobs=1",
    "--filename=/dev/nvme0n1",
    "--ioengine=io_uring",
    "--direct=1",
    "--iodepth=1",
    "--numjobs=1",
    "--offset=1G",
    "--size=32G",
    "--time_based=1",
    "--ramp_time=15s",
    "--runtime=60s",
    "--randrepeat=1",
    "--lat_percentiles=1",
    "--percentile_list=50:95:99",
    "--output-format=json",
    "--eta=never",
    "--allow_file_create=0",
]
FIO_CASES = {
    "M01": ["--name=M01", "--rw=randread", "--bs=4k"],
    "M02": ["--name=M02", "--rw=read", "--bs=256k"],
}


class StageError(RuntimeError):
    def __init__(self, stage: str, reason: str):
        super().__init__(f"{stage}: {reason}")
        self.stage = stage
        self.reason = reason


def proc_cpu_seconds(pid: int) -> float:
    fields = Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")


def classify_boot_milestone(console_text: str) -> str:
    if re.search(PROMPT_RE, console_text):
        return "prompt"
    if "/init" in console_text or "Run /init" in console_text:
        return "init"
    if "Linux version" in console_text:
        return "linux_banner"
    if "OpenSBI" in console_text:
        return "opensbi"
    if "[load_safe] Deassert DUT reset" in console_text:
        return "reset_deasserted"
    return "uart_started"


def build_proxy_argv(qemu_bin: Path, backends_json: Path, fpga_bdf: str) -> list[str]:
    plan = sp.check_output(
        [
            "python3",
            str(D1_DIR / "artifacts/run_host_proxy.py"),
            "--fpga-bdf",
            fpga_bdf,
            "--qemu",
            str(qemu_bin),
            "--backends",
            str(backends_json),
        ],
        text=True,
    )
    return [
        "stdbuf",
        "-oL",
        *shlex.split(plan),
        "-L",
        str(BASELINES.parent / "qemu/pc-bios"),
        "-d",
        "guest_errors",
    ]


def loader_args(args, phase_a=False):
    if args.uart_cmd and not phase_a:
        return shlex.split(args.uart_cmd)
    cmd = ["/bin/bash", str(SW_DIR / "load_safe.sh"), "--pcie-util", str(args.pcie_util)]
    if phase_a:
        return cmd + ["--phase-a", "--verify-ddr", args.xdma_dev, str(args.bootrom), str(args.fw_payload)]
    return cmd + [args.xdma_dev]


def stamp():
    return datetime.now().astimezone().isoformat(timespec="microseconds")


def sync_file(fp):
    fp.flush()
    os.fsync(fp.fileno())


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def durable(path, text, mode="a"):
    with path.open(mode, buffering=1, encoding="utf-8") as fp:
        fp.write(text)
        sync_file(fp)
    sync_dir(path.parent)


class Console:
    """Persist even partial prompt/echo reads; preserve raw console text."""
    def __init__(self, path):
        self.fp = path.open("x", buffering=1, encoding="utf-8")
        sync_file(self.fp)
        sync_dir(path.parent)

    def write(self, text):
        return self.fp.write(text)

    def flush(self):
        sync_file(self.fp)

    def close(self):
        self.fp.close()


UART_LIMIT = 64

LADDER_BASE = ('--readonly --direct=1 --iodepth=1 --numjobs=1 --offset=1G --size=32G '
               '--bs=4k --rw=randread --randrepeat=1 --allow_file_create=0 '
               '--filename=/dev/nvme0n1 --eta=always --eta-newline=2').split()
LADDER_CASES = [(engine,limit) for limit in (100,3000,None) for engine in ('psync','io_uring')]
# Script lives only in Guest RAM. Foreground fio keeps its real exit code.
LADDER_SH = [
    's=/sys/block/nvme0n1/stat',
    'while :; do',
    ' read t rest </proc/uptime',
    ' read n rest <"$s"',
    ' echo P5STAT "$t" "$n"',
    ' sleep 2',
    'done &',
    'm=$!',
    'fio "$@"',
    'rc=$?',
    'kill "$m" 2>/dev/null',
    'wait "$m" 2>/dev/null',
    'exit "$rc"']
def ladder_setup():
    yield 'opt='
    line=''
    for arg in LADDER_BASE:
        if len(line+' '+arg)>52:
            yield 'opt="$opt'+line+'"'
            line=''
        line+=' '+arg
    yield 'opt="$opt'+line+'"'
    yield 't="--time_based=1 --ramp_time=5s --runtime=20s"'
    for i,row in enumerate(LADDER_SH):
        yield "echo '"+row+"' "+('>' if not i else '>>')+'/tmp/p5f'
def ladder_cmd(engine,count):
    return 'sh /tmp/p5f $opt --name=p5 --ioengine='+engine+(' --number_ios='+str(count) if count else ' $t')
def check_ladder():
    for engine,count in LADDER_CASES:
        cmd=ladder_cmd(engine,count)
        lines=list(ladder_setup())
        assert max(map(len,lines+[cmd]))<=UART_LIMIT
        var=[x for x in lines if not x.startswith('echo ')]
        argv=sp.check_output(['/bin/sh','-c','\n'.join(var+['echo '+cmd])],text=True).split()[2:]
        assert argv==LADDER_BASE+['--name=p5','--ioengine='+engine]+(
            ['--number_ios='+str(count)] if count else ['--time_based=1','--ramp_time=5s','--runtime=20s'])
        sp.run(['/usr/local/bin/fio','--parse-only',*argv],check=True)
        print('PASS',cmd)
    sp.run(['/bin/sh','-n'],input='\n'.join(LADDER_SH),text=True,check=True)

def fio_assignments():
    # Keep each line short enough for the checked UART sender.
    chunk = []
    for option in FIO_COMMON:
        if len(option) + len('opt="$opt "') > UART_LIMIT:
            raise ValueError("single fio option too long")
        if len(" ".join(chunk + [option])) + len('opt="$opt "') > UART_LIMIT:
            yield 'opt="$opt ' + " ".join(chunk) + '"'
            chunk = []
        chunk.append(option)
    if chunk:
        yield 'opt="$opt ' + " ".join(chunk) + '"'


def proxy_ready(text: str) -> bool:
    # Both markers are emitted after the RUN readback. Ignore partial lines.
    return ("SCOPE HOLD" not in text
            and bool(re.search(r"(?m)\[SCOPE PROXY\] Active backends=[1-9][0-9]*\r?\n", text))
            and bool(re.search(r"(?m)\[SCOPE STAGED\] ACTIVE generation=[1-9][0-9]*\r?\n", text)))


def check_proxy_clean_release(proxy_rc: int | None, proxy_log_text: str) -> tuple[bool, str]:
    if proxy_rc != 0:
        return False, f"proxy exited non-zero: rc={proxy_rc}"
    if "SCOPE HOLD" in proxy_log_text:
        return False, "proxy reported SCOPE HOLD"
    active = re.findall(r"\[SCOPE STAGED\] ACTIVE generation=([1-9]\d*)\r?\n", proxy_log_text)
    released = re.findall(r"\[SCOPE STAGED\] released generation=([1-9]\d*)\r?\n", proxy_log_text)
    if len(active) != 1 or active != released:
        return False, "missing or mismatched STAGED release generation"
    return True, "clean_staged_release"


class SafeRunner:
    def __init__(self, args: argparse.Namespace, dest: Path):
        self.args = args
        self.dest = dest
        self.t0 = time.monotonic()
        self.timeline_path = dest / "timeline.jsonl"
        self.progress_path = dest / "progress.log"
        self.result: dict = {
            "stage": args.stage,
            "run_dir": str(dest),
            "trace": bool(args.trace),
            "status": "running",
            "failure_stage": None,
            "failure_reason": None,
            "boot_milestone": "init",
            "guest_poweroff_confirmed": False,
            "proxy_rc": None,
            "clean_release": False,
            "allow_rebind": False,
            "dut_reset_attempted_on_error": False,
            "xdma_reload_attempted": False,
            "fio_summary": {},
        }

    def note(self, event: str, detail: str = "", **extra) -> None:
        wall = stamp()
        mono = round(time.monotonic() - self.t0, 6)
        rec = {"wall": wall, "mono_s": mono, "event": event, "detail": detail, **extra}
        durable(self.timeline_path, json.dumps(rec, ensure_ascii=False) + "\n")
        line = f"{wall} [{event}] {detail}".rstrip()
        durable(self.progress_path, line + "\n")
        print(line, flush=True)

    def save_result(self) -> None:
        durable(self.dest / ("phase-a.json" if self.args.stage == "phase-a" else "result.json"), json.dumps(self.result, indent=2, ensure_ascii=False) + "\n", "w")

    def reg(self, addr, value=None):
        cmd = [self.args.pcie_util, f"/dev/{self.args.xdma_dev}_user"]
        if value is not None:
            sp.run(cmd + ["write", addr, str(value)], check=True)
        return sp.check_output(cmd + ["read", addr], text=True).strip()

    def held(self, mode):
        for addr, want in [("0x100054c", "53434d31"), ("0x1000548", f"{mode:08x}"),
                           ("0x1000550", "00000001"), ("0x100000", "00000001")]:
            got = self.reg(addr)
            if got != want:
                raise StageError("held_check", f"{addr}={got}, expected {want}")

    def phase_a(self):
        marker = self.dest / "phase-a.ok"
        if marker.exists() or (self.dest / "phase-a.used").exists():
            raise StageError("phase_a", "use a fresh directory")
        self.note("phase_a_begin", "CLOSED, SSD still on host, no proxy")
        log = self.dest / "loader.log"
        fd = os.open(log, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_SYNC, 0o600)
        with os.fdopen(fd, "wb", buffering=0) as fp:
            sync_dir(self.dest)
            cmd = loader_args(self.args, True)
            rc = sp.run(cmd, stdout=fp, stderr=sp.STDOUT,
                        env=dict(os.environ, GUEST_DDR_SIZE=self.args.guest_ddr_size)).returncode
            sync_file(fp)
        if rc or "DDR full readback PASS" not in log.read_text(errors="replace"):
            raise StageError("phase_a", f"loader rc={rc}, see {log}")
        self.held(0)
        durable(marker, self.ticket(), "x")
        self.note("phase_a_end", "verified, CLOSED and reset=1")

    def ticket(self):
        return json.dumps([Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                           self.args.xdma_dev, str(self.dest.resolve()),
                           str(Path(self.args.bootrom).resolve()), str(Path(self.args.fw_payload).resolve())])

    def consume_phase_a(self):
        marker = self.dest / "phase-a.ok"
        used = self.dest / "phase-a.used"
        if used.exists() or not marker.is_file() or marker.read_text() != self.ticket():
            raise StageError("phase_a_required", "missing, stale or used phase A")
        self.held(0)
        marker.rename(used)
        sync_dir(self.dest)
        self.note("phase_a_consumed", "CLOSED reset=1")

    def switch_empty(self, old, new):
        self.note("mode_before", f"{old} -> {new}")
        if (self.reg("0x1000548") != f"{old:08x}" or self.reg("0x1000550") != "00000001"
                or self.reg("0x1000548", new) != f"{new:08x}"):
            raise StageError("empty_mode", "mode/idle readback failed")
        self.note("mode_after", f"mode={new}")

    def _send_checked(self, u: pexpect.spawn, p: sp.Popen | None, cmd: str, char_timeout: float) -> None:
        if p is not None and p.poll() is not None:
            raise StageError("proxy_exited_early", f"proxy exited rc={p.returncode} before cmd={cmd!r}")
        if not (len(cmd) <= UART_LIMIT and cmd.isascii() and "\n" not in cmd and "\r" not in cmd):
            raise StageError("cmd_invalid", f"unsafe UART command: {cmd!r}")
        for idx, ch in enumerate(cmd):
            u.send(ch)
            try:
                u.expect_exact(ch, timeout=char_timeout)
            except (pexpect.TIMEOUT, pexpect.EOF) as exc:
                raise StageError(
                    "cmd_echo_timeout",
                    f"no echo for byte {idx} ({ch!r}) of {cmd!r}; stopping without DUT reset",
                ) from exc
            # Only the initial probe may see one redundant BusyBox prompt.
            if (idx == 0 and re.fullmatch(r"echo P5_OK_[0-9]+", cmd)
                    and re.fullmatch(r"\r*\n~ # ", u.before)):
                self.note("extra_boot_prompt", "one duplicate prompt before first echo")
                continue
            if u.before:
                raise StageError(
                    "cmd_echo_mismatch",
                    f"unexpected text before byte {idx} ({ch!r}): {u.before[-120:]!r}",
                )
        u.send("\n")

    def _guest_cmd(
        self,
        u: pexpect.spawn,
        p: sp.Popen | None,
        cmd: str,
        timeout: float = 20.0,
        timeout_stage: str = "cmd_timeout",
    ) -> str:
        self.note("guest_cmd", cmd)
        self._send_checked(u, p, cmd, self.args.char_timeout)
        try:
            u.expect(PROMPT_RE, timeout=timeout)
        except pexpect.TIMEOUT as exc:
            raise StageError(timeout_stage, f"timed out ({timeout}s) waiting prompt after {cmd!r}") from exc
        except pexpect.EOF as exc:
            raise StageError("uart_eof", f"UART closed during {cmd!r}") from exc
        out = u.before.replace("\r", "").strip()
        self._send_checked(u, p, "echo P5_RC_$?", self.args.char_timeout)
        try:
            u.expect(PROMPT_RE, timeout=10.0)
        except (pexpect.TIMEOUT, pexpect.EOF) as exc:
            raise StageError("cmd_rc_timeout", f"failed to read exit status after {cmd!r}") from exc
        if "P5_RC_0" not in u.before:
            raise StageError("cmd_rc_nonzero", f"cmd={cmd!r} failed: {out[-300:]!r}")
        return out

    def ladder(self,u,p):
        def cmd(text):
            return self._guest_cmd(u,p,text,timeout=90)
        def stat():
            raw=cmd('cat /sys/block/nvme0n1/stat')
            self.note('block_stat',raw)
            return list(map(int,raw.splitlines()[-1].split()))
        self.note('settle','20s')
        time.sleep(20)
        self.note('uptime',cmd('cat /proc/uptime'))
        self.note('entropy',cmd('cat /proc/sys/kernel/random/entropy_avail'))
        for text in ladder_setup():
            cmd(text)
        for idx,(engine,count) in enumerate(LADDER_CASES,1):
            if idx>1:time.sleep(3)
            before=stat()
            label=f'{idx} {engine} {count or "5+20s"}'
            text=ladder_cmd(engine,count)
            self.note('case_start',label+' '+text)
            self._send_checked(u,p,text,self.args.char_timeout)
            start=time.monotonic()
            record=dict(engine=engine,count=count,before=before,progress=[])
            self.result['fio_summary'][str(idx)]=record
            timeout=False
            while True:
                k=u.expect([PROMPT_RE,r'P5STAT ([0-9.]+) ([0-9]+)',pexpect.TIMEOUT],
                           timeout=max(0,90-(time.monotonic()-start)))
                elapsed=round(time.monotonic()-start,3)
                if k==1:
                    n=int(u.match.group(2))-before[0]
                    record['progress'].append([elapsed,u.match.group(1),n])
                    self.note('progress',f'{idx} {elapsed}s reads={n}')
                    continue
                record['wall_s']=elapsed
                if k==2:
                    timeout=True
                    self.note('case_timeout',label+f' after {elapsed}s; one Ctrl-C')
                    record['status']='timeout'
                    u.sendcontrol('c')
                    if u.expect([PROMPT_RE,pexpect.TIMEOUT],timeout=7)!=0:
                        raise StageError('fio_timeout',label+' no prompt after Ctrl-C')
                break
            rc=None
            if not timeout:
                rc=cmd('echo $?').splitlines()[-1].strip()
                record['rc']=rc
            after=stat()
            record.update(after=after,reads=after[0]-before[0],sectors=after[2]-before[2])
            ok=(not timeout and rc=='0' and record['reads']>0 and after[4]==before[4]
                and (count is None or record['reads']==count))
            record['status']='ok' if ok else ('timeout' if timeout else 'check_failed')
            self.note('case_end',label+f' {elapsed}s rc={rc} reads={record["reads"]} status={record["status"]}')
            if not ok:
                self.result['ladder_stopped']=label
                break

    def run_batch(self, u, p):
        import batch_helper
        batch_helper.run_batch(self, u, p, proc_cpu_seconds, StageError)

    def run(self) -> int:
        needs_proxy = self.args.stage in ("nvme-check", "fio-ro", "ladder", "batch")
        p: sp.Popen | None = None
        u: pexpect.spawn | None = None
        console_fp = None
        guest_at_prompt = False
        console_path = self.dest / "console.log"
        proxy_log_path = self.dest / "proxy.log"

        try:
            staged = not self.args.uart_cmd
            if staged:
                if self.args.stage == "phase-a":
                    self.phase_a()
                    self.result["status"] = "ok"
                    return 0
                if not needs_proxy and not self.args.from_phase_a:
                    self.phase_a()
                self.consume_phase_a()
                if self.args.stage == "empty-topo":
                    self.switch_empty(0, 2)
            if needs_proxy:
                qemu_bin = Path(self.args.qemu)
                if not qemu_bin.exists():
                    raise StageError("preflight", f"missing qemu binary: {qemu_bin}")
                if self.args.proxy_cmd:
                    cmd = shlex.split(self.args.proxy_cmd)
                else:
                    cmd = build_proxy_argv(qemu_bin, Path(self.args.backends), self.args.fpga_bdf)
                    cmd += ["-D", str(self.dest / "errors.log")]
                (self.dest / "proxy_argv.json").write_text(json.dumps(cmd, indent=2) + "\n")
                env = dict(os.environ)
                if self.args.trace:
                    env["SCOPE_TRACE_FILE"] = str(self.dest / "proxy_trace.csv")
                    env["SCOPE_RUN_ID"] = self.dest.name
                if staged:
                    self.note("mode_before", "CLOSED -> RUN via QEMU, reset=1")
                self.note("proxy_start", " ".join(cmd[:6]))
                proxy_fp = proxy_log_path.open("wb")
                p = sp.Popen(cmd, stdout=proxy_fp, stderr=sp.STDOUT, start_new_session=True, env=env)
                proxy_fp.close()

                deadline = time.monotonic() + self.args.proxy_ready_timeout
                ready_ok = False
                while time.monotonic() < deadline:
                    txt = proxy_log_path.read_text(errors="replace")
                    if proxy_ready(txt) and p.poll() is None:
                        ready_ok = True
                        break
                    if p.poll() is not None:
                        raise StageError("proxy_start_failed", f"proxy exited rc={p.returncode}")
                    time.sleep(0.1)
                if not ready_ok:
                    raise StageError("proxy_ready_timeout", "proxy did not reach Active backends / STAGED ACTIVE generation")
                if staged:
                    self.held(1)
                    self.note("mode_after", "RUN readback=1 reset=1 ACTIVE")
                self.note("proxy_ready", "Active backends and STAGED ACTIVE generation confirmed")

            # Launch UART loader (never asserts reset on error after release).
            uart_argv = loader_args(self.args)
            (self.dest / "uart_argv.json").write_text(json.dumps(uart_argv, indent=2) + "\n")
            self.note("boot_start", f"stage={self.args.stage}")
            console_fp = Console(console_path)
            self.note("uart_open_begin", "console log open")
            u = pexpect.spawn(
                uart_argv[0],
                uart_argv[1:],
                encoding="utf-8",
                codec_errors="replace",
                echo=False,
                env=dict(os.environ, GUEST_DDR_SIZE=self.args.guest_ddr_size),
            )
            u.logfile_read = console_fp
            u.delaybeforesend = self.args.char_delay
            if staged:
                try:
                    u.expect_exact(r"Escape key is ctrl+\ (SIGQUIT)", timeout=5)
                except (pexpect.TIMEOUT, pexpect.EOF) as exc:
                    raise StageError("uart_not_ready", "reset remains asserted") from exc
                self.note("uart_open_ready", "UART banner received")
                mode = 1 if needs_proxy else (2 if self.args.stage == "empty-topo" else 0)
                self.held(mode)
                if not u.isalive() or (p and (p.poll() is not None or
                        not proxy_ready(proxy_log_path.read_text(errors="replace")))):
                    raise StageError("not_ready", "UART/proxy lost before reset release")
                self.note("reset_release_before", "0x100000=0 once")
                if self.reg("0x100000", 0) != "00000000":
                    raise StageError("reset_release", "readback failed, no retry")
                self.note("reset_release_after", "readback=0")

            try:
                u.expect(PROMPT_RE, timeout=self.args.boot_timeout)
            except pexpect.TIMEOUT as exc:
                text = console_path.read_text(errors="replace")
                ms = classify_boot_milestone(text)
                self.result["boot_milestone"] = ms
                raise StageError(
                    "boot_timeout",
                    f"boot timed out after {self.args.boot_timeout}s at milestone={ms}; DUT NOT reset",
                ) from exc
            except pexpect.EOF as exc:
                text = console_path.read_text(errors="replace")
                ms = classify_boot_milestone(text)
                self.result["boot_milestone"] = ms
                raise StageError("boot_eof", f"UART closed during boot at milestone={ms}") from exc

            guest_at_prompt = True
            self.result["boot_milestone"] = "prompt"
            self.note("boot_prompt", "Guest Linux shell reached")

            # Echoed token check (validates live bidirectional UART & working shell).
            token = f"P5_OK_{int(time.time()) % 100000}"
            out = self._guest_cmd(u, p, f"echo {token}", timeout=15.0)
            if token not in out:
                raise StageError("shell_token_mismatch", f"expected {token} in {out!r}")
            self.note("shell_verified", token)

            if self.args.stage == "empty-topo":
                nvme_chk = self._guest_cmd(u, p, "ls /sys/bus/pci/devices/ 2>/dev/null | wc -l", timeout=15.0)
                count = nvme_chk.splitlines()[-1].strip()
                self.note("empty_topo_pci_count", count)
                if count != "0":
                    raise StageError("unexpected_pci", f"empty topology count={count}")
            elif self.args.stage in ("nvme-check", "fio-ro", "ladder", "batch"):
                self._guest_cmd(u, p, "mdev -s", timeout=20.0)
                if not self.args.skip_device_identity:
                    ser = self._guest_cmd(u, p, "cat /sys/class/nvme/nvme0/serial", timeout=15.0).splitlines()[-1].strip()
                    if ser != self.args.expected_serial:
                        raise StageError("nvme_serial_mismatch", f"got={ser!r} expected={self.args.expected_serial!r}")
                    sz = self._guest_cmd(u, p, "cat /sys/block/nvme0n1/size", timeout=15.0).splitlines()[-1].strip()
                    if sz != self.args.expected_sectors:
                        raise StageError("nvme_size_mismatch", f"got={sz!r} expected={self.args.expected_sectors!r}")
                    self._guest_cmd(u, p, "! grep nvme /proc/mounts", timeout=15.0)
                    self._guest_cmd(u, p, "blockdev --setro /dev/nvme0n1", timeout=15.0)
                    if self._guest_cmd(u, p, "blockdev --getro /dev/nvme0n1").strip() != "1":
                        raise StageError("not_readonly", "blockdev read-only verification failed")
                    expected_hash = os.environ.get("D3_READ_HASH", "")
                    if expected_hash:
                        self._guest_cmd(u, p, "dd if=/dev/nvme0n1 of=/tmp/chk bs=4096 skip=262144 count=1", timeout=30)
                        got_hash = self._guest_cmd(u, p, "sha256sum /tmp/chk").split()[0]
                        if got_hash != expected_hash:
                            raise StageError("nvme_hash_mismatch", f"expected {expected_hash}, got {got_hash}")
                        self.note("digest_verified", f"4KiB offset=1GiB sha256={got_hash}")
                self.note("nvme_verified", "native NVMe enumeration + read-only verified")

            if self.args.stage == "ladder":
                self.ladder(u,p)
            if self.args.stage == "batch":
                self.run_batch(u, p)
            if self.args.stage == "fio-ro":
                for assignment in ["opt=", *fio_assignments()]:
                    self._guest_cmd(u, p, assignment, timeout=20.0)
                for key, opts in FIO_CASES.items():
                    self.note("fio_start", key)
                    t_start = time.monotonic()
                    cpu_start = proc_cpu_seconds(p.pid) if p is not None else 0.0
                    self._guest_cmd(
                        u,
                        p,
                        f"fio $opt {' '.join(opts)} >/tmp/{key}.json",
                        timeout=self.args.fio_timeout,
                        timeout_stage="fio_timeout",
                    )
                    wall_s = time.monotonic() - t_start
                    cpu_s = (proc_cpu_seconds(p.pid) - cpu_start) if p is not None else 0.0
                    raw = self._guest_cmd(u, p, f"cat /tmp/{key}.json", timeout=90.0)
                    # Extract JSON object in case of echoed command line prefix.
                    json_text = raw[raw.index("{") : raw.rindex("}") + 1]
                    record = json.loads(json_text)
                    job = record["jobs"][0]
                    if not (
                        job["error"] == 0
                        and job["read"]["io_bytes"] > 0
                        and job["write"]["io_bytes"] == 0
                        and job["trim"]["io_bytes"] == 0
                    ):
                        raise StageError("fio_bad_result", f"{key} invalid job metrics")
                    (self.dest / f"{key}.json").write_text(json.dumps(record, indent=2) + "\n")
                    summary = {
                        "iops": round(job["read"]["iops"], 2),
                        "bw_mib_s": round(job["read"]["bw_bytes"] / 1048576.0, 2),
                        "lat_ns_p50": job["read"]["lat_ns"]["percentile"].get("50.000000"),
                        "lat_ns_p99": job["read"]["lat_ns"]["percentile"].get("99.000000"),
                        "proxy_cpu_s": round(cpu_s, 3),
                        "host_elapsed_s": round(wall_s, 3),
                    }
                    self.result["fio_summary"][key] = summary
                    self.note("fio_done", f"{key} {summary}")

            # Ordered shutdown: only poweroff if Guest is at prompt and Proxy (if any) is alive.
            if guest_at_prompt and u.isalive() and (p is None or p.poll() is None):
                self.note("guest_poweroff_start", "sending poweroff -f")
                self._send_checked(u, p, "poweroff -f", self.args.char_timeout)
                try:
                    u.expect("Power down", timeout=self.args.poweroff_timeout)
                    self.result["guest_poweroff_confirmed"] = True
                    self.note("guest_poweroff_done", "Power down confirmed")
                except (pexpect.TIMEOUT, pexpect.EOF) as exc:
                    raise StageError(
                        "poweroff_timeout",
                        "did not observe 'Power down'; skipping DUT reset and blocking auto-rebind",
                    ) from exc
                time.sleep(self.args.post_poweroff_drain)
                if staged and self.args.stage == "empty-topo":
                    self.switch_empty(2, 0)

            self.result["status"] = "ok"

        except StageError as exc:
            self.result["status"] = "failed"
            self.result["failure_stage"] = exc.stage
            self.result["failure_reason"] = exc.reason
            self.note("stage_failed", f"{exc.stage}: {exc.reason}")
        except Exception as exc:
            self.result["status"] = "failed"
            self.result["failure_stage"] = "unexpected_error"
            self.result["failure_reason"] = repr(exc)
            self.note("stage_failed", repr(exc))
        finally:
            # Close UART cleanly WITHOUT ever resetting DUT.
            if u is not None and u.isalive():
                self.note("uart_close", "closing UART client without DUT reset")
                try:
                    u.close(force=False)
                except Exception:
                    pass

            if console_fp is not None:
                console_fp.close()
            if p is not None:
                if p.poll() is None:
                    self.note("mode_before", "RUN -> CLOSED via shutdown")
                    self.note("proxy_sigint", "sending SIGINT to QEMU proxy")
                    p.send_signal(signal.SIGINT)
                    try:
                        p.wait(timeout=self.args.proxy_exit_timeout)
                    except sp.TimeoutExpired:
                        self.note("proxy_exit_timeout", "proxy did not exit after SIGINT; NOT auto-rebinding")
                self.result["proxy_rc"] = p.poll()
                proxy_text = proxy_log_path.read_text(errors="replace") if proxy_log_path.exists() else ""
                ok_rel, rel_reason = check_proxy_clean_release(self.result["proxy_rc"], proxy_text)
                if ok_rel and staged:
                    if self.reg("0x1000548") != "00000000" or self.reg("0x1000550") != "00000001":
                        ok_rel, rel_reason = False, "CLOSED/idle not confirmed"
                    else:
                        self.note("mode_after", "CLOSED idle after release")
                self.result["clean_release"] = ok_rel
                self.note("proxy_exited", f"rc={self.result['proxy_rc']} clean_release={ok_rel} ({rel_reason})")
                if not ok_rel and self.result["status"] == "ok":
                    self.result["status"] = "failed"
                    self.result["failure_stage"] = "proxy_unclean_release"
                    self.result["failure_reason"] = rel_reason
                self.result["allow_rebind"] = bool(
                    self.result["status"] == "ok"
                    and self.result["guest_poweroff_confirmed"]
                    and self.result["clean_release"]
                )
            else:
                self.result["clean_release"] = self.result["status"] == "ok"
                self.result["allow_rebind"] = False

            self.save_result()
            self.note(
                "run_complete",
                f"status={self.result['status']} clean_release={self.result['clean_release']} allow_rebind={self.result['allow_rebind']}",
            )

        return 0 if self.result["status"] == "ok" else 1


def run_dry_check(args: argparse.Namespace) -> int:
    if args.from_phase_a:
        print("[dry-run] consume prior verified Phase A, no DDR reload")
    else:
        print("[dry-run] A CLOSED before handoff:", shlex.join(loader_args(args, True)))
    if args.stage == "phase-a":
        print("[dry-run] hold reset=1 and exit")
    for item in [SW_DIR / "load_safe.sh", args.bootrom, args.fw_payload, args.pcie_util,
                 *([args.qemu, args.backends] if args.stage in ("nvme-check", "fio-ro", "ladder", "batch") else [])]:
        if not Path(item).is_file():
            raise FileNotFoundError(item)
    print(f"[dry-run] stage={args.stage} trace={args.trace}")
    print(f"[dry-run] qemu={args.qemu} exists={Path(args.qemu).exists()}")
    print(f"[dry-run] backends={args.backends} exists={Path(args.backends).exists()}")
    print(f"[dry-run] load_safe={SW_DIR / 'load_safe.sh'} exists={(SW_DIR / 'load_safe.sh').exists()}")
    if args.stage in ("nvme-check", "fio-ro", "ladder", "batch"):
        cmd = build_proxy_argv(Path(args.qemu), Path(args.backends), args.fpga_bdf)
        print("[dry-run] proxy_argv:", shlex.join(cmd))
    if args.stage == "ladder":
        check_ladder()
    if args.stage == "batch":
        import batch_helper
        batch_helper.check_batch()
    if args.stage == "fio-ro":
        lines = ["opt=", *fio_assignments()]
        commands = [f"fio $opt {' '.join(opts)} >/tmp/{key}.json" for key, opts in FIO_CASES.items()]
        if max(map(len, lines + commands)) > UART_LIMIT:
            raise ValueError("oversize UART line")
        actual = sp.check_output(["/bin/sh", "-c", "\n".join(lines + ['echo $opt'])], text=True)
        if actual.split() != FIO_COMMON:
            raise ValueError("fio option mismatch")
        print("[dry-run] fio UART options OK, longest assignment:", max(map(len, lines)))
        fio_bin = "/usr/local/bin/fio" if Path("/usr/local/bin/fio").exists() else "fio"
        for name, opts in FIO_CASES.items():
            sp.run([fio_bin, "--parse-only", *FIO_COMMON, *opts], check=True)
            print(f"[dry-run] fio --parse-only {name}: OK")
    if args.stage != "phase-a":
        print("[dry-run] C UART:", shlex.join(loader_args(args)), "then release reset once")
    return 0


def run_self_test() -> int:
    """Offline end-to-end verification of S1 state machine without touching hardware."""
    active = "[SCOPE STAGED] ACTIVE generation=7\n"
    count = "[SCOPE PROXY] Active backends=2\n"
    assert proxy_ready(count + active)
    assert not any(proxy_ready(x) for x in (
        active, count, count + "DMA32 CFG/BAR RX thread started.\n",
        count + active.rstrip(), count + active.replace("=7", "=0"),
        count.replace("=2", "=0") + active, count + active + "SCOPE HOLD: failed"))
    print("P5 readiness tests PASS")
    with tempfile.TemporaryDirectory(prefix="p5-s1-selftest-") as td:
        tmp = Path(td)
        fake_proxy = tmp / "fake_proxy.py"
        fake_proxy.write_text(
            """#!/usr/bin/env python3
import signal, sys, time
mode = sys.argv[1]
print("[SCOPE PROXY] Active backends=1", flush=True)
print("[SCOPE STAGED] ACTIVE generation=1", flush=True)
stop = False
def on_int(s, f):
    global stop
    stop = True
signal.signal(signal.SIGINT, on_int)
while not stop:
    time.sleep(0.05)
if mode == "clean":
    print("[SCOPE STAGED] released generation=1", flush=True)
    sys.exit(0)
elif mode == "hold":
    print("SCOPE HOLD: release unconfirmed; do not rebind automatically", flush=True)
    sys.exit(0)
sys.exit(2)
""",
            encoding="utf-8",
        )
        fake_uart = tmp / "fake_uart.py"
        fake_uart.write_text(
            """#!/usr/bin/env python3
import os, sys, tty, time
mode = sys.argv[1]
if sys.stdin.isatty():
    tty.setcbreak(sys.stdin.fileno())
if mode == "boot_timeout":
    print("OpenSBI v0.9", flush=True)
    print("Linux version 5.16.0", flush=True)
    time.sleep(10)
    sys.exit(0)
print("OpenSBI v0.9\\nLinux version 5.16.0\\nRun /init\\n~ # ", end="", flush=True)
if mode == "ok":
    print("\\n~ # ", end="", flush=True)
buf = ""
while True:
    raw = os.read(0, 1)
    if not raw:
        break
    ch = raw.decode("utf-8", "replace")
    if mode == "echo_timeout" and len(buf) >= 3:
        time.sleep(10)
        break
    sys.stdout.write(ch)
    sys.stdout.flush()
    if ch in ("\\n", "\\r"):
        cmd = buf.strip()
        buf = ""
        if cmd == "poweroff -f":
            print("Power down", flush=True)
            break
        elif cmd.startswith("echo P5_RC_"):
            print("P5_RC_0", flush=True)
        elif cmd.startswith("echo "):
            print(cmd[5:], flush=True)
        elif "wc -l" in cmd:
            print("0", flush=True)
        elif "mdev" in cmd:
            pass
        print("~ # ", end="", flush=True)
    else:
        buf += ch
""",
            encoding="utf-8",
        )

        def make_args(stage, uart_mode, proxy_mode=None, boot_timeout=1.5, char_timeout=0.6):
            return argparse.Namespace(
                stage=stage,
                trace=False,
                qemu=str(fake_proxy),
                backends=str(D3_DIR / "backend.json"),
                fpga_bdf="0000:3b:00.0",
                xdma_dev="xdma0",
                pcie_util=str(D3_DIR / "pcie-util"),
                bootrom=str(D3_DIR / "bootrom.bin"),
                fw_payload=str(D3_DIR / "RV_BOOT_fio.bin"),
                guest_ddr_size="0x80000000",
                expected_serial=DEFAULT_SERIAL,
                expected_sectors=DEFAULT_SECTORS,
                skip_device_identity=True,
                proxy_ready_timeout=3.0,
                proxy_exit_timeout=3.0,
                boot_timeout=boot_timeout,
                char_timeout=char_timeout,
                char_delay=0.002,
                fio_timeout=10.0,
                poweroff_timeout=3.0,
                post_poweroff_drain=0.05,
                proxy_cmd=f"python3 {fake_proxy} {proxy_mode}" if proxy_mode else "",
                uart_cmd=f"python3 {fake_uart} {uart_mode}",
            )

        cases = [
            ("clean_empty", make_args("empty-topo", "ok"), 0, "ok", None, True, False),
            ("clean_nvme", make_args("nvme-check", "ok", "clean"), 0, "ok", None, True, True),
            ("boot_timeout", make_args("nvme-check", "boot_timeout", "clean", boot_timeout=0.5), 1, "failed", "boot_timeout", True, False),
            ("echo_timeout", make_args("nvme-check", "echo_timeout", "clean", char_timeout=0.3), 1, "failed", "cmd_echo_timeout", True, False),
            ("proxy_hold", make_args("nvme-check", "ok", "hold"), 1, "failed", "proxy_unclean_release", False, False),
        ]
        for name, a, exp_rc, exp_status, exp_fstage, exp_rel, exp_rebind in cases:
            d = tmp / name
            d.mkdir()
            rc = SafeRunner(a, d).run()
            res = json.loads((d / "result.json").read_text())
            assert rc == exp_rc, (name, rc, res)
            assert res["status"] == exp_status, (name, res)
            assert res["failure_stage"] == exp_fstage, (name, res)
            assert res["clean_release"] == exp_rel, (name, res)
            assert res["allow_rebind"] == exp_rebind, (name, res)
            assert res["dut_reset_attempted_on_error"] is False, (name, res)
            assert res["xdma_reload_attempted"] is False, (name, res)
            if name == "boot_timeout":
                assert res["boot_milestone"] == "linux_banner", res
        print("P5 S1 SELF-TEST PASS: 5/5 scenarios verified (clean empty, clean nvme, boot_timeout, echo_timeout, proxy_hold)")
    return 0


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="S1 safe runner for P5-min")
    ap.add_argument("--stage", choices=["phase-a", "basic-boot", "empty-topo", "nvme-check", "fio-ro", "ladder", "batch"], default="nvme-check")
    ap.add_argument("--from-phase-a", action="store_true", help="Consume verified phase A in --run-dir")
    ap.add_argument("--execute", action="store_true", help="Actually run against hardware")
    ap.add_argument("--dry-run", action="store_true", help="Check paths/args/fio without hardware")
    ap.add_argument("--self-test", action="store_true", help="Run offline mock self-tests")
    ap.add_argument("--trace", action="store_true", help="Use qemu-p5-trace and save proxy_trace.csv")
    ap.add_argument("--run-dir", default="", help="Explicit output directory")
    ap.add_argument("--qemu", default="")
    ap.add_argument("--backends", default=str(D3_DIR / "backend.json"))
    ap.add_argument("--fpga-bdf", default="0000:3b:00.0")
    ap.add_argument("--xdma-dev", default="xdma0")
    ap.add_argument("--pcie-util", default=str(D3_DIR / "pcie-util"))
    ap.add_argument("--bootrom", default=str(D3_DIR / "bootrom.bin"))
    ap.add_argument("--verify-ddr", action=argparse.BooleanOptionalAction, default=True, help="Verify the full loaded image before releasing reset")
    ap.add_argument("--fw-payload", default=str(D3_DIR / "RV_BOOT_fio.bin"))
    ap.add_argument("--guest-ddr-size", default="0x80000000")
    ap.add_argument("--expected-serial", default=DEFAULT_SERIAL)
    ap.add_argument("--expected-sectors", default=DEFAULT_SECTORS)
    ap.add_argument("--skip-device-identity", action="store_true")
    ap.add_argument("--proxy-ready-timeout", type=float, default=15.0)
    ap.add_argument("--proxy-exit-timeout", type=float, default=30.0)
    ap.add_argument("--boot-timeout", type=float, default=45.0)
    ap.add_argument("--char-timeout", type=float, default=4.0)
    ap.add_argument("--char-delay", type=float, default=0.013)
    ap.add_argument("--fio-timeout", type=float, default=360.0)
    ap.add_argument("--poweroff-timeout", type=float, default=75.0)
    ap.add_argument("--post-poweroff-drain", type=float, default=1.0)
    ap.add_argument("--proxy-cmd", default="")
    ap.add_argument("--uart-cmd", default="")
    args = ap.parse_args()
    if not args.qemu:
        args.qemu = str(P5_DIR / ("build/qemu-p5-trace" if args.trace else "build/qemu-p5"))
    return args


def main() -> int:
    args = parse_args()
    if args.self_test:
        return run_self_test()
    if not args.verify_ddr or args.uart_cmd or args.proxy_cmd or args.skip_device_identity:
        raise SystemExit("Staged hardware runs require verified DDR and managed UART/proxy")
    if args.dry_run or not args.execute:
        return run_dry_check(args)
    if os.geteuid() != 1014:
        raise SystemExit("ERROR: --execute must run as maxiangyu (uid 1014)")
    if args.stage in ("nvme-check", "fio-ro", "ladder", "batch") and not (
            args.from_phase_a and args.run_dir and re.fullmatch("[a-f0-9]{64}", os.getenv("D3_READ_HASH", ""))):
        raise SystemExit("Use handoff_p5.sh for SSD stages")
    if args.from_phase_a and not args.run_dir:
        raise SystemExit("Missing Phase A run directory")
    dest = Path(args.run_dir) if args.run_dir else (P5_DIR / "runs" / f"{args.stage}-{time.strftime('%Y%m%d-%H%M%S')}")
    dest.mkdir(parents=True, mode=0o700, exist_ok=True)
    sync_dir(dest.parent)
    if args.stage in ("phase-a", "empty-topo", "basic-boot"):
        b = Path("/sys/bus/pci/devices/0000:3b:00.0")
        if (b.resolve(strict=True) not in Path("/sys/class/xdma/xdma0_user").resolve(strict=True).parents
                or args.xdma_dev != "xdma0"
                or Path("/sys/module/xdma/srcversion").read_text().strip() != "6C44FB8D2A7840D82EA0143"
                or (b / "current_link_width").read_text().strip() != "8"
                or not (b / "current_link_speed").read_text().startswith("8.0 GT/s")
                or Path("/sys/module/xdma/refcnt").read_text().strip() != "0"
                or Path("/sys/bus/pci/devices/0000:5e:00.0/driver").resolve(strict=True).name != "nvme"):
            raise SystemExit("Phase A requires idle xdma0 and host-bound SSD")
    return SafeRunner(args, dest).run()


if __name__ == "__main__":
    raise SystemExit(main())
