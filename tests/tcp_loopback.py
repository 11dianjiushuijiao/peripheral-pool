"""Loopback-only regression. Run from the repository root."""
import json
import os
from pathlib import Path
import socket
import struct
import subprocess as sp
import tempfile
import time
from contextlib import contextmanager

HOST = "127.0.0.1"


def listener():
    sock = socket.socket()
    sock.bind((HOST, 0))
    sock.listen()
    sock.settimeout(10)
    return sock


@contextmanager
def server(image, ro=False):
    with listener() as s:
        port = s.getsockname()[1]
    trace = image.with_suffix(".csv")
    args = ["build/semantic-tcp-trace" if ro else "build/semantic-tcp",
            "--bind", HOST, "--port", str(port), "--file", image]
    if ro:
        args += ["--once", "--read-only"]
    proc = sp.Popen(args, stderr=sp.PIPE, text=True,
                    env=dict(os.environ, SCOPE_TRACE_FILE=str(trace)))
    try:
        ready = proc.stderr.readline()
        print(ready.strip())
        assert "semantic-tcp ready" in ready
        yield port
        if ro:
            assert proc.wait(timeout=5) == 0
            log = proc.stderr.read()
            print(log.strip())
            events = [row.split(",")[3] for row in trace.read_text().splitlines()[1:]]
            assert "dropped=0" in log and events.count("semantic_rx") == 2
            assert "pread_return" in events and "pwrite_enter" not in events
        else:
            assert proc.poll() is None
            def ticks():
                fields = Path(f"/proc/{proc.pid}/stat").read_text().split()
                return int(fields[13]) + int(fields[14])
            start = ticks()
            time.sleep(.25)
            print("idle CPU ticks over 250ms =", ticks() - start)
    finally:
        if proc.poll() is None:
            proc.terminate()
        print(proc.communicate(timeout=5)[1].strip())


def client(port, image, mode):
    return ["build/test_tcp_transport", str(port), image, mode]


def frame(sock):
    def exact(n):
        data = sock.recv(n, socket.MSG_WAITALL) if n else b""
        while len(data) < n:
            chunk = sock.recv(n - len(data))
            if not chunk:
                raise EOFError()
            data += chunk
        return data
    header = exact(48)
    op, flags, size = struct.unpack_from("<HHI", header, 8)
    assert size <= 4096
    body = exact(size)
    if flags & 1:
        assert op in (11, 12)
        count, = struct.unpack_from("<I", body, 72 if op == 11 else 12)
        assert count <= 524288
        body += exact(count)
    return header + body


def relay(port, image, mode):
    with listener() as listen:
        child = sp.Popen(client(listen.getsockname()[1], image, mode))
        try:
            with listen.accept()[0] as front, socket.create_connection((HOST, port), 10) as back:
                front.settimeout(10)
                for _ in range(2):
                    back.sendall(frame(front))
                    front.sendall(frame(back))
                if mode == "reverse":
                    requests = [frame(front) for _ in range(8)]
                    back.sendall(b"".join(requests))
                    replies = [frame(back) for _ in requests]
                    replies.sort(key=lambda b: struct.unpack_from("<Q", b, 24)[0], reverse=True)
                    data = b"".join(replies)
                    front.sendall(data[:13])
                    time.sleep(.01)
                    front.sendall(data[13:])
                    back.sendall(frame(front))
                    front.sendall(frame(back))
                elif mode == "partial-write":
                    data = frame(front)
                    assert len(data) > 4096
                    back.sendall(data[:-1])
                    back.shutdown(socket.SHUT_WR)
                    assert back.recv(1) == b""
                else:
                    back.sendall(frame(front))
                    reply = bytearray(frame(back))
                    if mode == "bad-id":
                        struct.pack_into("<Q", reply, 24, 0xffff)
                        front.sendall(reply)
                    else:
                        front.sendall(reply[:77])
            assert child.wait(timeout=10) == 0
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()


def parser(folder, fields, expected):
    config = folder / "config.json"
    config.write_text(json.dumps({"version": 1, "devices": [{
        "type": "nvme", "transport": "remote-tcp", "remote-host": HOST,
        "remote-device-id": "nvme0", **fields}]}))
    fake = ",".join(f"xdma-{x}-dev={folder}/missing-{x}" for x in ("ctrl", "user", "bypass"))
    result = sp.run(["build/qemu-p5", "-L", "qemu/pc-bios", "-machine", "q35,accel=tcg",
                     "-display", "none", "-nodefaults", "-S", "-device",
                     f"scope-fpga-vswitch,backend-config={config},guest-ddr-size=2147483648,{fake}"],
                    capture_output=True, text=True, timeout=8)
    marker = expected or f"Failed to open {folder}/missing-ctrl"
    assert result.returncode and marker in result.stderr, result.stderr
    print("PASS qemu-p5", fields or "remote-tcp defaults", "rejected" if expected else "parsed")


with tempfile.TemporaryDirectory(prefix="scope-tcp-", dir="/tmp") as tmp:
    image = Path(tmp) / "test.img"
    with image.open("xb") as f:
        os.posix_fallocate(f.fileno(), 0, 16 << 20)
    parser(image.parent, {}, None)
    parser(image.parent, {"remote-device-mode": "semantic", "remote-service": "7472"}, None)
    for fields in [{"remote-device-mode": "shadow-queue"}, {"remote-service": "65536"}]:
        parser(image.parent, fields, "remote-tcp requires semantic")
    parser(image.parent, {"transport": "remote-rdma", "rdma-device": "fake"}, None)
    with server(image) as port:
        sp.run(client(port, image, "normal"), check=True, timeout=20)
        relay(port, image, "reverse")
        relay(port, image, "partial-write")
        # Reconnect to the same process and check the last complete write.
        sp.run(client(port, image, "check-data"), check=True, timeout=10)
        relay(port, image, "abort")
        relay(port, image, "bad-id")
    with server(image, ro=True) as port:
        sp.run(client(port, image, "ro"), check=True, timeout=10)
print("PASS temporary image and logs cleaned")
