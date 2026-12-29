"""No hardware or sudo. Use real image files, a fake PCIe utility and PTY peers."""
from pathlib import Path
import sys, os, json, tempfile, subprocess, time
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'sw'))
import p5_run as app
stub=r'''#!/usr/bin/python3
import sys,os,shutil,tty,time,signal,json
from pathlib import Path
d=Path(os.environ['MOCK_RUN'])
def put(k,v): (d/k).write_text(str(v))
def get(k): return (d/k).read_text()
def event(msg):
 with (d/'bus').open('a') as f: print(msg,file=f)
fault=os.getenv('FAULT')
if sys.argv[1]=='proxy':
 assert get('reset')=='1' and get('mode')=='0' and (d/'phase-a.used').exists()
 event('QEMU')
 def stop(*args):
    put('mode',0)
    print('[SCOPE STAGED] released generation=2',flush=True)
    sys.exit(0)
 signal.signal(signal.SIGINT,stop)
 if fault=='proxy':sys.exit(1)
 put('mode',1)
 print('[SCOPE PROXY] Active backends=1',flush=True)
 print('[SCOPE STAGED] ACTIVE generation=2',flush=True)
 while True:time.sleep(.1)
dev,op,addr,*a=sys.argv[1:]
event(' '.join([op,addr,*a]))
if op=='read':
 if addr in ('0x0','0x80000000','0x80200000'):
    with (d/('rom' if addr=='0x0' else 'ddr')).open('rb') as f:
        f.seek(0x200000 if addr=='0x80200000' else 0)
        print('%08x'%int.from_bytes(f.read(4),'little'))
 else:
    print('%08x'%{'0x100054c':0x53434d31,'0x1000548':int(get('mode')),'0x1000550':1,
        '0x100000':int(get('reset')),'0x1100':0x1fc18106,'0x1104':int(fault=='busy'),'0x1140':0}[addr])
elif op=='write':
 if addr=='0x100000' and a[0]=='0':assert (d/'ready').exists()
 put('reset' if addr=='0x100000' else 'mode',a[0])
elif op in ('load','dump'):
 assert get('reset')=='1' and get('mode')=='0'
 if op=='load':shutil.copyfile(a[-1],d/('rom' if addr=='0x0' else 'ddr'))
 else:
    shutil.copyfile(d/'ddr',a[-1])
    if fault=='hash':
        with open(a[-1],'r+b') as f:f.seek(-1,2);v=f.read(1)[0];f.seek(-1,2);f.write(bytes([v^1]))
elif op=='uart':
 tty.setcbreak(0)
 if fault=='uart': sys.exit(2)
 assert get('reset')=='1'
 put('ready',1)
 print(r'Escape key is ctrl+\ (SIGQUIT)',flush=True)
 while get('reset')!='0':time.sleep(.005)
 if fault=='timeout':time.sleep(20)
 print('OpenSBI v0.9\nLinux version 5.16.0\nRun /init\n~ # ',end='',flush=True)
 buf=''
 while True:
    ch=os.read(0,1).decode()
    if len(buf)==76: print('\r\r\r',flush=True)
    print(ch,end='',flush=True)
    if ch!='\n':buf+=ch;continue
    if buf=='poweroff -f':print('Power down',flush=True);break
    if buf=='echo P5_RC_$?':print('P5_RC_0')
    elif buf.startswith('echo '):print(buf[5:])
    elif 'wc -l' in buf:print(0)
    elif '/serial' in buf:print('PHLJ325106GQ1P0UGN')
    elif '/size' in buf:print('1953525168')
    elif 'getro' in buf:print('1')
    elif 'sha256sum' in buf:print('a'*64+'  /tmp/chk')
    elif buf.startswith('cat /tmp/M'):
        print(json.dumps({'jobs':[dict(error=0,read=dict(io_bytes=4096,iops=10,bw_bytes=40960,lat_ns=dict(percentile={})),write=dict(io_bytes=0),trim=dict(io_bytes=0))]}))
    print('~ # ',end='',flush=True)
    buf=''
else:raise ValueError(op)
'''
def run(stage,fault=''):
    with tempfile.TemporaryDirectory() as td,patch.dict(os.environ,MOCK_RUN=td,FAULT=fault,D3_READ_HASH='a'*64):
        d=Path(td)
        util=d/'mock'
        util.write_text(stub);util.chmod(0o700)
        (d/'reset').write_text('0');(d/'mode').write_text('0')
        # Substitute only the device-node type check. Every transaction goes to stub.
        loader=(ROOT/'sw/load_safe.sh').read_text()
        (d/'load_safe.sh').write_text(loader.replace('-c $user','-n $user').replace('-c $ctrl','-n $ctrl').replace('-c $bypass','-n $bypass'))
        with patch.object(app,'SW_DIR',d),patch.object(sys,'argv',['mock','--stage','phase-a','--pcie-util',str(util)]):
            a=app.parse_args()
            a.char_delay=.001;a.post_poweroff_drain=.01;a.boot_timeout=.35
            rc=app.SafeRunner(a,d).run()
            events=(d/'bus').read_text()
            assert 'QEMU' not in events and 'write 0x100000 0' not in events
            if fault in ('hash','busy'):
                assert rc and not (d/'phase-a.ok').exists()
                if fault=='busy':assert 'write ' not in events
                return
            assert rc==0 and (d/'reset').read_text()=='1' and 'DDR full readback PASS' in (d/'loader.log').read_text()
            if fault=='stale':(d/'reset').write_text('0')
            a.stage=stage;a.from_phase_a=True
            if stage!='empty-topo':a.proxy_cmd=f'{util} proxy'
            rc=app.SafeRunner(a,d).run()
            events=(d/'bus').read_text().splitlines()
            result=json.loads((d/'result.json').read_text())
            assert bool(rc)==bool(fault),result
            assert result['allow_rebind']==(not fault and stage!='empty-topo')
            assert events.count('write 0x100000 1')==1
            assert events.count('write 0x100000 0')==int(fault in ('','timeout'))
            if fault=='stale':assert 'QEMU' not in events
            if fault=='proxy':assert not (d/'ready').exists()
            if 'QEMU' in events:
                assert not any(row.startswith(('load ','dump ')) for row in events[events.index('QEMU'):])
            if not fault:
                assert events.index('uart 0x11000')<events.index('write 0x100000 0')
                assert (d/'mode').read_text()=='0'
                assert (d/'phase-a.used').exists()
                if stage=='fio-ro':assert set(result['fio_summary'])=={'M01','M02'}
                if stage=='empty-topo':assert 'QEMU' not in events
                try:app.SafeRunner(a,d).consume_phase_a()
                except app.StageError:pass
                else:raise AssertionError('reused ticket')
for stage,fault in [('nvme-check',f) for f in ('busy','hash','stale','proxy','uart','timeout','')]+[('empty-topo',''),('fio-ro','')]:
    run(stage,fault);print('PASS',stage,fault or 'success',flush=True)
