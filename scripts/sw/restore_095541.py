"""Manual recovery only for the 09:55:41 mmap failure. Never reload XDMA."""
import os,sys,struct,fcntl,subprocess,time
from pathlib import Path
def check(ok, what):
    if not ok: raise SystemExit('STOP '+what)
check(sys.argv[1:]==['--restore-095541'] and os.geteuid()==0,'explicit root invocation required')
bdf='0000:5e:00.0'
b=Path('/sys/bus/pci/devices')/bdf
drv=Path('/sys/bus/pci/drivers/nvme')
check(os.uname().nodename=='debian-qdma-dev' and not (b/'driver').is_symlink(),'host or binding')
check(Path('/sys/module/xdma/srcversion').read_text().strip()=='BB4E1520981F9A8810D9A75','driver changed')
check(Path('/sys/module/xdma/refcnt').read_text().strip()=='0','XDMA busy')
check(Path('/sys/bus/pci/devices/0000:3b:00.0').resolve(strict=True) in Path('/sys/class/xdma/xdma0_control').resolve(strict=True).parents,'BDF')
with open('/dev/xdma0_control','rb',buffering=0) as f:
    status=fcntl.ioctl(f,0xc0287832,struct.pack('=IIIIQIIII',5,*([0]*8)))
    check(struct.unpack('=IIIIQIIII',status)==(5,5,65536,0,2,0,0,0,0),'session changed')
check((b/'class').read_text().strip()=='0x010802','not NVMe')
paths=[b/'config',b/'resource0']
for p in paths:
    check(p.stat().st_uid==1014,'ownership changed')
with open(paths[0],'rb',buffering=0) as f:
    check(int.from_bytes(f.read(6)[4:],'little')==0x142,'PCI command changed')
for p in paths:os.chown(p,0,0)
busy=subprocess.run(['/usr/bin/fuser','-v',*paths],stderr=subprocess.PIPE)
check(busy.returncode==1 and not busy.stderr,'holders or inspection error '+busy.stderr.decode(errors='replace'))
(drv/'bind').write_text(bdf+'\n')
for _ in range(30):
    for n in (b/'nvme').glob('nvme*'):
        if (n/'serial').exists() and (n/'serial').read_text().strip()=='PHLJ325106GQ1P0UGN' and (n/'state').read_text().strip()=='live' and (n/(n.name+'n1')/'size').exists() and (n/(n.name+'n1')/'size').read_text().strip()=='1953525168' and (b/'driver').resolve()==drv:
            print('RESTORED',bdf,n.name,'serial and size verified')
            sys.exit(0)
    time.sleep(1)
raise SystemExit('STOP restore not verified; do not retry')
