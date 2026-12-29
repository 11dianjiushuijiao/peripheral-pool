"""Manual P5 recovery. Invoke once with sudo python3 -IBu sw/recover_hold.py --recover.
No recovery on failure. Never probe other endpoints or auto-run acceptance."""
from pathlib import Path
import os,sys,fcntl,hashlib,mmap,struct,subprocess as sp,time,runpy,signal
s=runpy.run_path(str(Path(__file__).resolve().with_name('aer_sequence.py')))
l=s['l']
need=l.need
ssd=l.DEV/'0000:5e:00.0'
nv=l.PCI/'drivers/nvme'
auto=l.PCI/'drivers_autoprobe'
def hold_marker():
    lines=s['accept']['kernel']()
    last=next((row for row in reversed(lines) if 'xdma:scope_close: SCOPE HOLD: ownership lost' in row or 'xdma:probe_one: 0000:3b:00.0' in row), '')
    need('ownership lost' in last,'no current lost-owner HOLD')
    token=hashlib.sha256(last.encode()).hexdigest()[:24]
    return Path('/run/scope-p5-recover-'+token+'.once')
def aer(tag):
    print('AER',tag,time.time(),flush=True)
    for p in ('3a','3b'):
        out=sp.run(['lspci','-nn','-vv','-s','0000:'+p+':00.0'],capture_output=True,text=True,timeout=15)
        print(out.stdout,out.stderr,flush=True)
        need(not out.returncode and not out.stderr,'lspci')
        s['parse'](p,out.stdout)
def check_xdma():
    need(l.read(l.MOD/'srcversion')==l.VER and l.read(l.MOD/'refcnt')=='0','XDMA busy/version')
    need({x.name for x in l.DRV.glob('????:??:??.?')}=={l.T.name},'binding')
    l.check_target()
    for n in l.NODES:
        need(l.T.resolve() in (l.CLASS/n).resolve(strict=True).parents,'wrong node')
def board(reset=None):
    check_xdma()
    v=[]
    for name,offsets in [('user',[0x100000,0x1000548,0x100054c,0x1000550,0x11008]),('control',[0x1100,0x1104,0x1140])]:
        for a in offsets:
            v.append(int(l.output('../D3-20261225/pcie-util','/dev/xdma0_'+name,'read',hex(a)),16))
    r,mode,sig,idle,uart,ident,ctl,status=v
    print('board reset mode sig idle uart id ctrl status',*[hex(x) for x in v],flush=True)
    need(r in (0,1) and (reset is None or r==reset) and (mode,sig,idle)==(0,0x53434d31,1),'DUT state')
    need(ident&0xffff0f00==0x1fc10100 and not ctl&((1<<27)|1) and not status&~0x46,'C2H1 not stopped')
def unbound():
    need(not (ssd/'driver').is_symlink() and not Path('/sys/class/nvme/nvme0').exists(),'SSD binding')
    with (ssd/'config').open('rb',buffering=0) as f:
        vendor,dev,cmd=struct.unpack('<HHH',f.read(6))
    need((vendor,dev)==(0x8086,0xa54) and cmd==0x146,'5e PCI identity/command')
    owners=sp.run(['fuser','-v',ssd/'config',ssd/'resource0','/dev/ttyUL0','/dev/xdma0_control','/dev/xdma0_user','/dev/xdma0_bypass'],capture_output=True)
    need(owners.returncode==1 and not owners.stderr,'holders/inspection '+repr(owners.stderr))
def controller(disable):
    unbound()
    with open(ssd/'resource0','r+b' if disable else 'rb',buffering=0) as f,mmap.mmap(f.fileno(),4096,prot=mmap.PROT_READ|(mmap.PROT_WRITE if disable else 0)) as m:
        def get(a):return struct.unpack_from('<I',m,a)[0]
        cc,cs=get(20),get(28)
        print('5e CC/CSTS',hex(cc),hex(cs),flush=True)
        need(cc==0x460001 and cs==1,'unexpected controller state')
        if not disable:return
        struct.pack_into('<I',m,20,cc&~1)
        end=time.monotonic()+max(5,((get(4)&255)+1)*.5)
        while True:
            cc,cs=get(20),get(28)
            need(cc!=0xffffffff and not cc&1 and not cs&~1,'disable failed')
            if cs==0:break
            need(time.monotonic()<end,'RDY timeout')
            time.sleep(.02)
        print('5e disabled',hex(cc),hex(cs),flush=True)
def restore():
    for name in ('config','resource0'):os.chown(ssd/name,0,0)
    need(not (ssd/'driver').is_symlink(),'unexpected bind')
    (nv/'bind').write_text(ssd.name+'\n')
    sp.run(['udevadm','settle','--timeout=15'],check=True)
    for _ in range(50):
        if Path('/sys/block/nvme0n1/size').exists():break
        time.sleep(.1)
    s['host']()
    need(Path('/dev/nvme0n1').is_block_device(),'missing namespace')
    print('RESTORED 5e nvme0 live nvme0n1 serial and capacity verified',flush=True)
def reload_once():
    check_xdma()
    need(l.read(auto)=='1','autoprobe changed')
    old=signal.pthread_sigmask(signal.SIG_BLOCK,{signal.SIGINT,signal.SIGHUP,signal.SIGTERM})
    try:
        try:
            auto.write_text('0\n')
            need(l.read(auto)=='0','autoprobe pause failed')
            sp.run(['rmmod','xdma'],check=True)
            need(not l.MOD.exists() and not (l.T/'driver').is_symlink() and l.read(auto)=='0','unload')
            sp.run(['insmod',l.KO],check=True)
            need(not (l.T/'driver').is_symlink() and l.read(auto)=='0','unexpected automatic bind')
            (l.DRV/'bind').write_text(l.T.name+'\n')
        finally:
            auto.write_text('1\n')
            need(l.read(auto)=='1','autoprobe restore failed')
    finally:signal.pthread_sigmask(signal.SIG_SETMASK,old)
    sp.run(['udevadm','settle','--timeout=15'],check=True)
    check_xdma()
    with open('/dev/xdma0_control','rb',buffering=0) as f:
        abi=struct.Struct('=IIIIQIIII')
        status=abi.unpack(fcntl.ioctl(f,0xc0287832,abi.pack(5,*([0]*8))))
        print('SR_STATUS',status)
        need(status[0]==5 and status[3]==status[5]==0,'not SR_EMPTY')
def main():
    need(os.geteuid()==0 and sys.argv[1:] in (['--inspect'],['--recover']) and os.uname().nodename=='debian-qdma-dev','explicit action on 132 required')
    need(hashlib.sha256(l.KO.read_bytes()).hexdigest()==l.SHA and l.output('modinfo','-F','vermagic',l.KO).split()[0]==os.uname().release,'driver file')
    with open('/run/scope-p5-1d.lock','a') as lock,open('runs/.aer_sequence.lock','r') as gate:
        for f in (lock,gate):fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        marker=hold_marker()
        print('incident',marker,flush=True)
        need(not marker.exists() and l.read(auto)=='1','previous attempt or PCI state')
        aer('pre')
        board()
        controller(False)
        if sys.argv[1]=='--inspect':return
        with marker.open('x') as f:f.write(l.read(s['BOOT'])+'\n')
        print('assert reset',flush=True)
        sp.run(['../D3-20261225/pcie-util','/dev/xdma0_user','write','0x100000','1'],check=True)
        board(1)
        controller(True)
        restore()
        board(1)
        aer('before-reload')
        reload_once()
        board(1)
        aer('post')
        s['host']()
        print('RECOVERY PASS')
if __name__=='__main__':main()
