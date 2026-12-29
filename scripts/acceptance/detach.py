import argparse
import json
import os
from pathlib import Path
import stat
import sys
import time

BDF = "0000:3b:00.0"
PCI = Path("/sys/bus/pci/devices") / BDF
OUT = Path(__file__).resolve().parent / "pci-handoff.json"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--detach-old",action="store_true")
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise RuntimeError("Run with sudo to inspect all users' FD and mapping metadata")
    if not PCI.exists():
        raise RuntimeError("Target absent")
    if (PCI / "vendor").read_text().strip() != "0x10ee" or (PCI / "device").read_text().strip() != "0x903f":
        raise RuntimeError("PCI identity changed; refusing removal")
    if (PCI / "driver").resolve(strict=True).name != "xdma":
        raise RuntimeError("Expected existing xdma binding; refusing removal")
    nodes = []
    rdevs = set()
    mapped_inodes = set()
    for node in Path("/dev").glob("xdma0_*"):
        info = node.stat()
        if not stat.S_ISCHR(info.st_mode):
            raise RuntimeError("Unexpected non-character XDMA node: " + str(node))
        cls = (Path("/sys/class/xdma") / node.name).resolve(strict=True)
        if BDF not in cls.parts:
            raise RuntimeError("XDMA node maps to another BDF: " + str(node))
        nodes.append(str(node))
        rdevs.add(info.st_rdev)
        mapped_inodes.add((info.st_dev, info.st_ino))
    if not nodes or "/dev/xdma0_user" not in nodes:
        raise RuntimeError("Expected target nodes are missing")
    for node in list(PCI.glob("resource[0-9]*"))+[PCI/"config"]:
        info=node.stat()
        mapped_inodes.add((info.st_dev,info.st_ino))
    holders = []
    errors = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            for fd in (proc / "fd").iterdir():
                try:
                    info = fd.stat()
                    if (stat.S_ISCHR(info.st_mode) and info.st_rdev in rdevs) or (info.st_dev,info.st_ino) in mapped_inodes:
                        holders.append({"pid": int(proc.name), "fd": fd.name})
                except FileNotFoundError:
                    pass
            # mmap can outlive the FD. /proc/maps uses the containing
            # filesystem's dev_t plus inode, rather than the char dev's rdev.
            for line in (proc / "maps").read_text(errors="replace").splitlines():
                fields = line.split(None, 5)
                major, minor = (int(x, 16) for x in fields[3].split(":"))
                identity = (os.makedev(major, minor), int(fields[4]))
                path = fields[5] if len(fields) > 5 else ""
                if identity in mapped_inodes or path.split(" (deleted)")[0] in nodes:
                    holders.append({"pid": int(proc.name), "mapping": line})
        except (FileNotFoundError, ProcessLookupError):
            pass
        except (PermissionError, OSError) as exc:
            errors.append({"pid": int(proc.name), "error": str(exc)})
    print("holders",holders,"inspection_errors",errors,flush=True)
    if errors or holders: raise RuntimeError("occupied or inspection incomplete")
    import subprocess as sp,hashlib
    os.environ['PATH']='/usr/sbin:/usr/bin:/sbin:/bin'
    root="0000:3a:00.0"
    mod=Path('/sys/module/xdma')
    def require(ok,msg):
        if not ok: raise RuntimeError(msg)
    def verify():
        require(PCI.resolve(strict=True).parent.name==root,"wrong parent")
        require([p.name for p in Path('/sys/bus/pci/drivers/xdma').glob('????:??:??.?')]==[BDF],"driver shared")
        require((mod/'srcversion').read_text().strip()=='F885FDEF0D49C0EA2BDBF8A',"unexpected live module")
        require((mod/'refcnt').read_text().strip()=='0',"XDMA busy")
    verify()
    def regs():
        vals=[int(sp.check_output(['setpci','-s',root,k],text=True).strip(),16) for k in ['COMMAND','CAP_EXP+8.w']]
        require(all(x!=65535 for x in vals),'invalid config read')
        print("3a:00.0 COMMAND=%04x DEVCTL=%04x"%tuple(vals),flush=True)
        return vals
    script=Path('/home/maxiangyu/test.sh').read_bytes()
    require(hashlib.sha256(script).hexdigest()=='ed801f4667e43208b7e6a870731c0d44462a85a5d03cc746038373717b1a1b1e','test.sh changed')
    before=regs()
    if not args.detach_old:
        print("CHECK_ONLY_OK")
        return
    # Use the verified bytes directly. Do not reopen the world-writable script as root.
    sp.run(['/bin/bash','-es','--',BDF],input=script,check=True)
    require(regs()==[before[0]&~0x100,before[1]&~4],'root port mask readback mismatch')
    verify()
    sp.run(['rmmod','xdma'],check=True)
    require(not mod.exists() and not (PCI/'driver').is_symlink(),'still bound')
    require(PCI.resolve(strict=True).parent.name==root,'parent changed')
    (PCI/'remove').write_text('1\n')
    require(not PCI.exists() and not mod.exists(),'verify removal failed')
    print("P5_1A_REMOVED",BDF,"old XDMA unloaded; no programming or rescan")
if __name__=='__main__':
    main()
