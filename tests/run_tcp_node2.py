"""Explicitly destructive test of the dedicated node2 image. Run from repo root."""
import argparse
import hashlib
import subprocess as sp
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--write-node2-test-image", required=True, action="store_true")
parser.add_argument("--bench", action="store_true")
args = parser.parse_args()
ssh = ["ssh", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
       "-oConnectTimeout=6", "-p", "2222", "maxiangyu@10.30.19.2"]
guard = r'''set -eu
cd ~/scope-tcp
test -f ~/tcp_pool.img && test ! -L ~/tcp_pool.img || exit 1
test "$(stat -c %s ~/tcp_pool.img)" = 107374182400
pid=$(cat semantic-tcp.pid)
ss -ltnp "sport = :7472" | grep -F "10.30.19.2:7472" | grep -F "pid=$pid," >&2
echo "$pid"
'''


def identity():
    return sp.check_output(ssh + [guard], timeout=12).strip()


def check(offset, original, returned):
    size = len(original)
    cmd = (f"dd if=$HOME/tcp_pool.img iflag=direct bs=512 skip={offset//512} "
           f"count={size//512} status=none")
    disk = sp.check_output(ssh + [cmd], timeout=30)
    hashes = [hashlib.sha256(data).hexdigest() for data in (original, returned, disk)]
    print(offset, size, *hashes, flush=True)
    if len(disk) != size or original != returned or original != disk:
        raise RuntimeError("data mismatch")


pid = identity()
data = sp.check_output(["build/tcp_node2", "verify"], timeout=60)
base = 1 << 30
pos = 0
print("offset bytes original tcp direct")
for i, n in enumerate((512, 4096, 16384, 65536, 262144)):
    check(base + (i << 20 if i else 512), data[pos:pos+n], data[pos+n:pos+2*n])
    pos += 2*n
# Client independently checks each lane against its seed after the forced disconnect.
if len(data) != pos + (4 << 20):
    raise RuntimeError("unexpected verification stream length")
lane = 256 << 10
original = b"".join(data[j:j+lane] for j in range(pos, len(data), 2*lane))
returned = b"".join(data[j:j+lane] for j in range(pos+lane, len(data), 2*lane))
check(base + (8 << 20), original, returned)
if identity() != pid:
    raise RuntimeError("agent changed during verification")
if args.bench:
    with Path("build/node2-perf.csv").open("wb") as f:
        sp.run(["build/tcp_node2", "bench"], stdout=f, check=True, timeout=240)
    if identity() != pid:
        raise RuntimeError("agent changed during benchmark")
