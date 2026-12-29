"""One explicit load from a clean host boot. No unload, rescan or recovery."""
import fcntl, importlib.util, mmap, os, struct, sys, time
from pathlib import Path
os.environ['PATH']='/usr/sbin:/usr/bin:/sbin:/bin'
root=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('loader',root.parent/'P5-xcvu37p-20261227/acceptance/load_1d.py')
l=importlib.util.module_from_spec(spec)
spec.loader.exec_module(l)
l.KO=root/'driver-map/xdma/xdma.ko'
l.VER='6C44FB8D2A7840D82EA0143'
l.SHA='ff64f2195cda9360fd5383114aa1ffbe9bbbfda78fe227c72311f83c3b5dc7f9'
marker=Path('/run/scope-p5-1d-attempted')

def inspect():
    l.need(os.uname().nodename=='debian-qdma-dev' and
           l.read(Path('/proc/sys/kernel/random/boot_id'))=='d46c25cf-090a-4585-9312-158c51e3d166','boot changed')
    l.need(not marker.exists(),'load already attempted')
    l.preflight()
    nv=Path('/sys/class/nvme/nvme0')
    ssd=l.DEV/'0000:5e:00.0'
    l.need((ssd/'driver').resolve(strict=True)==l.PCI/'drivers/nvme' and
           (nv/'device').resolve(strict=True)==ssd.resolve(strict=True) and
           l.read(nv/'serial')=='PHLJ325106GQ1P0UGN' and l.read(nv/'state')=='live' and
           l.read(Path('/sys/block/nvme0n1/size'))=='1953525168','SSD state changed')

def read32s(resource,offset,regs):
    with open(resource,'rb',buffering=0) as f, mmap.mmap(f.fileno(),4096,flags=mmap.MAP_SHARED,
             prot=mmap.PROT_READ,offset=offset) as m:
        return tuple(struct.unpack_from('<I',m,r)[0] for r in regs)

def check_board():
    with open(l.T/'config','rb',buffering=0) as f:
        command=int.from_bytes(f.read(6)[4:],'little')
    l.need(command!=0xffff and command&2,'PCI memory decode disabled')
    for _ in range(2):
        sig,mode,idle=read32s(l.T/'resource0',0x1000000,[0x54c,0x548,0x550])
        print(f'P5 sig={sig:08x} mode={mode} idle={idle}',flush=True)
        l.need((sig,mode,idle)==(0x53434d31,0,1),'P5 signature / CLOSED / idle mismatch')
        ident,ctrl,status=read32s(l.T/'resource1',0x1000,[0x100,0x104,0x140])
        print(f'C2H1 id={ident:08x} control={ctrl:08x} status={status:08x}',flush=True)
        l.need(ident&0xffff0f00==0x1fc10100 and not ctrl&1 and not status&~0x46,'C2H1 not safely stopped')
        time.sleep(.2)

def main():
    if sys.argv[1:]==['--inspect']:
        inspect()
        return
    l.need(sys.argv[1:]==['--load-once'] and os.geteuid()==0,'explicit load required')
    with open('/run/scope-p5-1d.lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        inspect()
        check_board()
        l.unloaded('(null)')
        with marker.open('x') as f:f.write(l.VER+'\n')
        l.insert()
        l.verify()
        l.need(l.read(l.T/'consistent_dma_mask_bits')=='32','wrong coherent DMA mask')
if __name__=='__main__':
    try:main()
    except Exception as e:sys.exit(f'STOP {e}. Do not retry.')
