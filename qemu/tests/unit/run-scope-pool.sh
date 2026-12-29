#!/usr/bin/env bash
# Production helper tests with fake NVMe/RDMA; never starts QEMU or opens hardware.
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
python3 - "$root/hw/misc/scope_fpga_vswitch.c" "$tmp/scope-pool.inc" \
    "$root/hw/misc/scope_fpga_vswitch_rdma.c" <<'PY'
from pathlib import Path
import re
import sys
source = Path(sys.argv[1]).read_text()
names = ('scope_pool_read_session_file', 'scope_pool_backend_mode_valid',
         'scope_remote_drain_target',
         'scope_remote_resume_targets', 'scope_remote_alloc_request',
         'scope_remote_find_request', 'scope_remote_release_request',
         'scope_pool_fail_backend', 'scope_pool_begin_shutdown',
         'scope_pool_semantic_csts', 'scope_pool_prepare_cc_write',
         'scope_pool_finish_shutdown',
         'scope_nvme_backend_cleanup')
output = []
sources = [(source, name) for name in names]
sources.append((Path(sys.argv[3]).read_text(), 'scope_remote_validate_message'))
for source, name in sources:
    match = re.search(r'^static [^\n]*\b' + re.escape(name) + r'\([^;{]*\)\n\{', source, re.M)
    assert match, name
    start, body = match.start(), match.end() - 1
    depth = 1
    pos = body + 1
    # Helpers contain no braces in strings/comments. Extract actual code, not a
    # second implementation of admission, target-tail or reset logic.
    while depth:
        depth += (source[pos] == '{') - (source[pos] == '}')
        pos += 1
    output.append(source[start:pos])
Path(sys.argv[2]).write_text('\n\n'.join(output) + '\n')
PY
"${CC:-cc}" -std=gnu11 -O2 -g -Wall -Wextra -Werror \
    ${SANITIZER_FLAGS:--fsanitize=address,undefined -fno-omit-frame-pointer} \
    -I"$root/include" -I"$tmp" \
    "$root/tests/unit/test-scope-pool.c" -o "$tmp/test-pool"
"$tmp/test-pool"
