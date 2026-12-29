"""Fixed 09:55 failure recovery and single P5 DMA32 replacement."""
from pathlib import Path
import fcntl, hashlib, importlib.util, os, subprocess as sp, sys
os.environ['PATH']='/usr/sbin:/usr/bin:/sbin:/bin'
root=Path(__file__).resolve().parents[1]
os.chdir(root)
spec=importlib.util.spec_from_file_location('loader',root.parent/'P5-xcvu37p-20261227/acceptance/load_1d.py')
l=importlib.util.module_from_spec(spec)
spec.loader.exec_module(l)
old='BB4E1520981F9A8810D9A75'
l.KO=root/'driver-map/xdma/xdma.ko'
l.VER='6C44FB8D2A7840D82EA0143'
l.SHA='ff64f2195cda9360fd5383114aa1ffbe9bbbfda78fe227c72311f83c3b5dc7f9'
ssd=l.DEV/'0000:5e:00.0'
def verify_old():
    l.check_target()
    l.need(l.read(l.MOD/'srcversion')==old and l.read(l.MOD/'refcnt')=='0','unexpected or busy driver')
    l.need({p.name for p in l.DRV.glob('????:??:??.?')}=={l.T.name},'shared module')
    l.need(not (l.OTHER/'driver').is_symlink() and all(l.read(p/'driver_override')=='(null)' for p in (l.OTHER,l.T)),'binding changed')
    l.need(l.match()=={l.T,l.OTHER} and l.read(l.PCI/'drivers_autoprobe')=='1','device list')
    l.need(hashlib.sha256(l.KO.read_bytes()).hexdigest()==l.SHA and l.output('modinfo','-F','srcversion',l.KO)==l.VER and l.output('modinfo','-F','vermagic',l.KO).split()[0]==os.uname().release,'candidate mismatch')
    for a,v in [('0x100054c','53434d31'),('0x1000548','00000000'),('0x1000550','00000001')]:
        cmd=['../D3-20261225/pcie-util','/dev/xdma0_user','read',a]
        if os.geteuid()==0:cmd=['runuser','-u','maxiangyu','--']+cmd
        l.need(l.output(*cmd)==v,'not idle CLOSED '+a)

def execute():
    l.need(os.geteuid()==0 and os.uname().nodename=='debian-qdma-dev','wrong host or uid')
    with open('/run/scope-p5-1d.lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        verify_old()
        l.need(not Path('/run/scope-dma32-095541-attempt').exists(),'already attempted')
        if not (ssd/'driver').is_symlink():
            log=(root/'runs/nvme-check-20261227-095541/proxy.log').read_text()
            l.need('released generation=2' in log and 'Failed to mmap DMA32 ring buffer' in log and 'ACTIVE generation=' not in log and 'SCOPE HOLD' not in log,'unexpected failure')
            sp.run(['/usr/bin/python3','-I','sw/restore_095541.py','--restore-095541'],check=True)
        sp.run(['udevadm','settle','--timeout=15'],check=True)
        ctrl=Path('/sys/class/nvme/nvme0')
        l.need((ssd/'driver').resolve(strict=True)==l.PCI/'drivers/nvme' and (ctrl/'device').resolve()==ssd.resolve() and l.read(ctrl/'serial')=='PHLJ325106GQ1P0UGN' and l.read(ctrl/'state')=='live' and l.read(Path('/sys/block/nvme0n1/size'))=='1953525168','host disk not restored')
        verify_old()
        files=[*Path('/dev').glob('xdma*'), Path('/dev/ttyUL0'), *l.T.glob('resource[0-9]*'), l.T/'config']
        busy=sp.run(['fuser','-v',*files],stderr=sp.PIPE)
        l.need(busy.returncode==1 and not busy.stderr,'device busy or inspection failed '+repr(busy.stderr))
        l.need(l.read(l.MOD/'refcnt')=='0','busy')
        with open('/run/scope-dma32-095541-attempt','x') as once: once.write(l.VER+'\n')
        print('Host NVMe verified. Removing idle old module once.',flush=True)
        sp.run(['rmmod','xdma'],check=True)
        sp.run(['udevadm','settle','--timeout=15'],check=True)
        l.preflight()
        l.insert()
        l.verify()
        l.need(l.read(l.T/'consistent_dma_mask_bits')=='32','coherent mask')
        print('DMA32 switch verified',flush=True)
if __name__=='__main__':
    if sys.argv[1:]==['--inspect']:
        verify_old()
        print('OLD_IDLE CLOSED candidate and bindings verified')
    elif sys.argv[1:]==['--execute']:execute()
    else:sys.exit('select --inspect or --execute')
