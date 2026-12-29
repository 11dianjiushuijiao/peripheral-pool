#!/usr/bin/env python3
"""Build an offline harness from the complete production Proxy translation unit.

Only FPGA bypass copying and physical INTx MMIO are replaced. NVMe registers,
doorbells, SQ/CQ, PRP, transport, command execution and completion stay original.
The executable has its own main; it never calls qemu_init or realizes hardware.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import tempfile


def replace_body(source, name, body):
    match = re.search(r"^static [^\n]*\b" + name + r"\([^;{]*\)\n\{", source, re.M)
    if not match:
        raise RuntimeError("production function missing: " + name)
    pos, depth = match.end(), 1
    while depth:
        depth += (source[pos] == "{") - (source[pos] == "}")
        pos += 1
    return source[:match.end()] + "\n" + body + "\n}" + source[pos:]


def build(build_directory, output, jobs=2, sanitize=False):
    root = Path(__file__).resolve().parents[2]
    directory = Path(build_directory).resolve()
    output = Path(output).resolve()
    # Build the ordinary target. This compiles QEMU,
    # including the new backend, but does not execute qemu-system-*.
    subprocess.run(["ninja", "-j", str(jobs),
                    "qemu-system-x86_64"], cwd=directory, check=True)
    # Ninja expands response files from the build graph even if they were
    # deleted after linking; do not depend on a leftover .rsp artifact.
    database = json.loads(subprocess.check_output(["ninja", "-t", "compdb", "-x"], cwd=directory))
    linking = next(item for item in database if item["output"] == "qemu-system-x86_64")
    link = shlex.split(linking["command"])
    link[link.index("-o") + 1] = str(output)

    commands = json.loads((directory / "compile_commands.json").read_text())
    compilation = next(item for item in commands if item["file"].endswith("/scope_fpga_vswitch.c"))
    source = (root / "hw/misc/scope_fpga_vswitch.c").read_text()
    source = replace_body(source, "scope_bypass_copy", """    uint64_t origin = s->bypass_coherent_alias_base + s->guest_ddr_base;
    if (bar_offset < origin) return false;
    bar_offset -= origin;
    if (bar_offset > sizeof(software_ddr) || len > sizeof(software_ddr) - bar_offset) return false;
    if (is_write) memcpy(software_ddr + bar_offset, buf, len);
    else memcpy(buf, software_ddr + bar_offset, len);
    return true;""")
    source = replace_body(source, "scope_virtual_rp_set_intx", """    s->virtual_intx_level = level;
    return true;""")
    source = source.replace("type_init(scope_proxy_register_types)", "")
    prefix = "#include \"qemu/osdep.h\"\n#define SCOPE_PROXY_LOG_ENABLE 0\nstatic uint8_t software_ddr[8 * 1024 * 1024];\n"
    with tempfile.TemporaryDirectory(prefix="scope-local-build-") as temporary:
        source_file = Path(temporary) / "proxy-test.c"
        object_file = Path(temporary) / "proxy-test.o"
        source_file.write_text(prefix + source + "\n" +
            (root / "tests/unit/test-scope-pool-local.inc").read_text())
        command = shlex.split(compilation["command"])
        command[command.index("-o") + 1] = str(object_file)
        command[command.index("-c") + 1] = str(source_file)
        for flag in ("-MF", "-MQ"):
            if flag in command:
                command[command.index(flag) + 1] = str(object_file) + ".d"
        command += ["-I" + str(root / "hw/misc"), "-Wno-unused-function"]
        subprocess.run(command, cwd=directory, check=True)
        old_main = "qemu-system-x86_64.p/system_main.c.o"
        if old_main not in link:
            raise RuntimeError("cannot locate QEMU main object in linker parameters")
        link[link.index(old_main)] = str(object_file)
        if sanitize:
            sanitizer = ["-fsanitize=address,undefined", "-fno-omit-frame-pointer"]
            # Instrument all three Local units. Other QEMU objects supply the
            # usual support library; the normal emulator binary stays untouched.
            subprocess.run(command + sanitizer, cwd=directory, check=True)
            for name in ("scope_pool_local", "scope_pool_client"):
                entry = next(item for item in commands if item["file"].endswith("/" + name + ".c"))
                unit = shlex.split(entry["command"])
                original = unit[unit.index("-o") + 1]
                replacement = str(Path(temporary) / (name + ".o"))
                unit[unit.index("-o") + 1] = replacement
                for flag in ("-MF", "-MQ"):
                    if flag in unit:
                        unit[unit.index(flag) + 1] = replacement + ".d"
                subprocess.run(unit + sanitizer, cwd=directory, check=True)
                link[link.index(original)] = replacement
            link += sanitizer
        subprocess.run(link, cwd=directory, check=True)
    sources = ["hw/misc/scope_fpga_vswitch.c", "hw/misc/scope_pool_local.c",
               "hw/misc/scope_pool_client.c", "hw/misc/scope_pool_client.h",
               "hw/misc/scope_pool_rdma.c", "hw/misc/scope_pool_rdma.h",
               "hw/misc/scope_pool_block_wire.h",
               "hw/misc/scope_pool_nvme.h", "tests/unit/test-scope-pool-local.inc",
               "tests/unit/build-scope-pool-local.py", "include/hw/misc/scope_pool_local.h",
               "include/hw/misc/scope_fpga_vswitch_rdma.h", "include/hw/misc/scope_remote_proto.h",
               "hw/misc/scope_fpga_vswitch_nvme_backend.c"]
    Path(str(output) + ".sources.json").write_text(json.dumps({
        name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in sources}))
    return str(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-dir", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--sanitize", action="store_true", help="instrument Proxy, Local worker and RPC with ASan/UBSan")
    args = parser.parse_args()
    print(build(args.build_dir, args.output, args.jobs, args.sanitize))
