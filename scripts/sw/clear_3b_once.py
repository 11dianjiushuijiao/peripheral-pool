"""One boot, one approved RW1C pair. Output is captured by the unprivileged wrapper."""
import fcntl, os, runpy, subprocess, sys, time
from pathlib import Path
from datetime import datetime
from contextlib import ExitStack

seq=runpy.run_path(str(Path(__file__).resolve().with_name('aer_sequence.py')))
l=seq['l']
need=l.need
layout={'3a':(0x90,0x148,0x20308086),'3b':(0x70,0x100,0x903f10ee)}
expected={'3a':(0,0,0),'3b':(0,0x2000,9)}
clean={p:(0,0,0) for p in layout}
marker=Path('/run/scope-p5-3b-rw1c.once')

def read(fd,offset,size=4):
    data=os.pread(fd,size,offset)
    need(len(data)==size,'short config read')
    return int.from_bytes(data,'little')

def sample(files,tag):
    states={}
    cfg={}
    for p,(cap,aer,ident) in layout.items():
        fd=files[p]
        need(read(fd,0)==ident and read(fd,cap,1)==0x10 and read(fd,aer,2)==1,p+' identity/capabilities')
        states[p]=(read(fd,aer+4),read(fd,aer+16),read(fd,cap+10,2)&15)
        cfg[p]=(read(fd,4,2),read(fd,cap+8,2),read(fd,aer+8),read(fd,aer+12),read(fd,aer+20))
        if p=='3a':
            cfg[p]+=(read(fd,0x3e,2),read(fd,cap+28,2),read(fd,aer+44))
        print(datetime.now().astimezone().isoformat(),tag,p,'UESta CESta DevSta[3:0] config',
              *(hex(x) for x in states[p]+cfg[p]),flush=True)
        need(cfg[p][0]&0x100,p+' SERR disabled')
    return states,cfg

def snapshot(files,tag,allowed,baseline=None):
    start,cfg=sample(files,tag+'-raw')
    txt={}
    for p in layout:
        out=subprocess.run(['/usr/bin/lspci','-nn','-vv','-s','0000:'+p+':00.0'],
                           capture_output=True,text=True,timeout=15)
        print(tag,p,out.stdout,out.stderr,flush=True)
        need(not out.returncode and not out.stderr,p+' lspci failed')
        txt[p]=out.stdout
    end,cfg2=sample(files,tag+'-after-lspci')
    need(start==end==allowed,tag+' unexpected status / recurrence')
    need(cfg==cfg2 and (baseline is None or cfg==baseline),tag+' config changed')
    for p,raw in txt.items():
        if allowed[p][1]:
            need('AdvNonFatalErr+' in raw.split('CESta:',1)[1].splitlines()[0],'CESta mismatch')
            # Validate the other fields on a copy. Full unaltered output is logged above.
            raw=raw.replace('AdvNonFatalErr+','AdvNonFatalErr-',1)
        seq['parse'](p,raw)
    return cfg

def clear(fd):
    for offset,value,width in [(0x110,0x2000,4),(0x7a,9,2)]:
        print('3b RW1C',hex(offset),hex(value),width,flush=True)
        need(os.pwrite(fd,value.to_bytes(width,'little'),offset)==width,'short write')

def main():
    need(sys.argv[1:]==['--once'] and os.geteuid()==0,'explicit --once as root required')
    need(l.read(seq['BOOT'])=='a48b6c1a-715b-4eb4-b18c-650c9323adb2','boot changed')
    with ExitStack() as stack:
        lock=stack.enter_context(open('/run/scope-p5-1d.lock','a'))
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        seq['host']()
        l.preflight()
        need(not marker.exists() and not seq['old']['marker'].exists(),'previous attempt')
        files={p:stack.enter_context(open(l.DEV/('0000:'+p+':00.0')/'config',
                 'rb' if p=='3a' else 'r+b',buffering=0)).fileno() for p in layout}
        before=seq['accept']['kernel']()
        cfg=snapshot(files,'pre',expected)
        l.unloaded('(null)')
        need(sample(files,'last-check')==(expected,cfg),'pre-write changed')
        with marker.open('x') as f:
            f.write(str(cfg)+'\n')
        try:
            clear(files['3b'])
        finally:
            snapshot(files,'immediate',clean,cfg)
        time.sleep(5)
        snapshot(files,'5s',clean,cfg)
        after=seq['accept']['kernel']()
        need(before and before[-1] in after,'kernel log rotated')
        delta=after[after.index(before[-1])+1:]
        print('kernel delta',*delta,sep='\n')
        seq['accept']['check_kernel'](delta)
        print('PASS RW1C once, config unchanged, clean after 5s')
if __name__=='__main__':
    main()
