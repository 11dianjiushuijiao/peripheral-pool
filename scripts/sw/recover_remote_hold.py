"""Remote-mode zero-AER Guest recovery: safe DUT reset -> INTx clear -> CLOSED -> C2H1 stop -> XDMA reload (never touches 5e:00.0)."""
import fcntl
import hashlib
import os
import runpy
import signal
import struct
import subprocess as sp
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
s = runpy.run_path(str(Path(__file__).resolve().with_name("aer_sequence.py")))
l = s["l"]
need = l.need
auto = l.PCI / "drivers_autoprobe"
UTIL = "../D3-20261225/pcie-util"


def check_local_ssd_untouched():
    ssd = l.DEV / "0000:5e:00.0"
    need((ssd / "driver").resolve(strict=True).name == "nvme", "local 5e:00.0 must stay bound to nvme")
    need(Path("/sys/block/nvme0n1/size").read_text().strip() == "1953525168", "local nvme0n1 missing")


def aer(tag: str):
    for port in ("3a", "3b"):
        p = sp.run(["/usr/bin/lspci", "-nn", "-vv", "-s", f"0000:{port}:00.0"], text=True, capture_output=True, timeout=15)
        need(p.returncode == 0 and not p.stderr, f"{port} lspci failed")
        s["parse"](port, p.stdout)
    print(f"[AER PASS] recover-remote-{tag} 3a/3b UESta=0 CESta=0", flush=True)


def check_xdma():
    need(l.read(l.MOD / "srcversion") == l.VER and l.read(l.MOD / "refcnt") == "0", "XDMA busy/version")
    need((l.T / "driver").resolve(strict=True) == l.DRV.resolve(strict=True), "3b not bound to xdma")
    need(not (l.DEV / "0000:86:00.0/driver").is_symlink(), "86 unexpectedly bound")


def read_board():
    v = {}
    for name, items in [
        ("user", [("reset", 0x100000), ("mode", 0x1000548), ("sig", 0x100054C), ("idle", 0x1000550),
                  ("intx", 0x1000050), ("route_err", 0x1000064)]),
        ("control", [("ident", 0x1100), ("ctl", 0x1104), ("status", 0x1140)]),
    ]:
        for k, a in items:
            v[k] = int(l.output(UTIL, f"/dev/xdma0_{name}", "read", hex(a)), 16)
    print("board", " ".join(f"{k}={hex(val)}" for k, val in v.items()), flush=True)
    need(v["sig"] == 0x53434D31 and v["route_err"] == 0, "unexpected signature or route_err")
    need((v["ident"] & 0xFFFF0F00) == 0x1FC10100 and not (v["status"] & ~0x47), "unexpected C2H1 ident/status")
    return v


def board_stopped(reset=None):
    check_xdma()
    v = read_board()
    need(v["reset"] in (0, 1) and (reset is None or v["reset"] == reset), "reset state")
    need((v["mode"], v["idle"], v["intx"]) == (0, 1, 0), "vSwitch not CLOSED/idle")
    need(not (v["ctl"] & ((1 << 27) | 1)) and not (v["status"] & 1), "C2H1 not stopped")


def reload_once():
    check_xdma()
    need(l.read(auto) == "1", "autoprobe changed")
    old = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGHUP, signal.SIGTERM})
    try:
        try:
            auto.write_text("0\n")
            need(l.read(auto) == "0", "autoprobe pause failed")
            sp.run(["rmmod", "xdma"], check=True)
            need(not l.MOD.exists() and not (l.T / "driver").is_symlink() and l.read(auto) == "0", "unload failed")
            sp.run(["insmod", str(l.KO)], check=True)
            need(not (l.T / "driver").is_symlink() and l.read(auto) == "0", "unexpected autobind")
            (l.DRV / "bind").write_text(l.T.name + "\n")
        finally:
            auto.write_text("1\n")
            need(l.read(auto) == "1", "autoprobe restore failed")
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, old)
    sp.run(["udevadm", "settle", "--timeout=15"], check=True)
    check_xdma()
    with open("/dev/xdma0_control", "rb", buffering=0) as f:
        abi = struct.Struct("=IIIIQIIII")
        status = abi.unpack(fcntl.ioctl(f, 0xC0287832, abi.pack(5, *([0] * 8))))
        print("SR_STATUS", status, flush=True)
        need(status[0] == 5 and status[3] == status[5] == 0, "not SR_EMPTY")


def main():
    need(os.geteuid() == 0 and sys.argv[1:] == ["--recover"] and os.uname().nodename == "debian-qdma-dev", "explicit --recover as root on 132")
    need(hashlib.sha256(l.KO.read_bytes()).hexdigest() == l.SHA, "driver hash mismatch")
    with open("/run/scope-p5-1d.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check_local_ssd_untouched()
        aer("pre")
        check_xdma()
        v = read_board()
        print("1) assert DUT reset=1", flush=True)
        sp.run([UTIL, "/dev/xdma0_user", "write", "0x100000", "1"], check=True)
        if v["intx"]:
            print("2) clear pending intx_level=0", flush=True)
            sp.run([UTIL, "/dev/xdma0_user", "write", "0x1000050", "0"], check=True)
        time.sleep(0.05)
        v = read_board()
        if v["mode"] != 0:
            need(v["idle"] == 1, f"cannot close mode while idle={v['idle']}")
            print("3) close vSwitch mode=0", flush=True)
            sp.run([UTIL, "/dev/xdma0_user", "write", "0x1000548", "0"], check=True)
            time.sleep(0.05)
            v = read_board()
            need(v["mode"] == 0 and v["idle"] == 1, "failed to confirm CLOSED/idle")
        if (v["ctl"] & 1) or (v["status"] & 1):
            stop_val = v["ctl"] & ~1
            print(f"4) stop C2H1 engine (0x1104 <- {hex(stop_val)})", flush=True)
            sp.run([UTIL, "/dev/xdma0_control", "write", "0x1104", hex(stop_val)], check=True)
            end = time.monotonic() + 2.0
            while time.monotonic() < end:
                v = read_board()
                if not ((v["ctl"] | v["status"]) & 1):
                    break
                time.sleep(0.05)
        board_stopped(1)
        aer("before-reload")
        reload_once()
        board_stopped(1)
        aer("post")
        check_local_ssd_untouched()
        print("REMOTE RECOVERY PASS", flush=True)


if __name__ == "__main__":
    main()
