"""User-owned evidence and orchestration. Only lspci, the one-shot driver gate
and the existing SSD handoff use sudo. Never retry an operation."""
from pathlib import Path
import datetime, fcntl, json, os, re, runpy, subprocess as sp, sys, tempfile

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
os.environ.update(PATH='/usr/sbin:/usr/bin:/sbin:/bin', LC_ALL='C')
os.umask(0o077)
old = runpy.run_path('sw/reboot_134319.py')
l = old['l']
need = l.need
accept = runpy.run_path('sw/d3_accept.py')
PYTHON = ['/usr/bin/python3', '-IBu']
SUDO = ['/usr/bin/sudo', '-n']
BOOT = Path('/proc/sys/kernel/random/boot_id')
PORTS = {'3a':'8086:2030','3b':'10ee:903f'}

def host():
    need(os.uname().nodename=='debian-qdma-dev','wrong host')
    disk = l.DEV/'0000:5e:00.0'
    nv = Path('/sys/class/nvme/nvme0')
    need((disk/'driver').resolve(strict=True)==l.PCI/'drivers/nvme' and
         (nv/'device').resolve(strict=True)==disk.resolve(strict=True) and
         l.read(nv/'serial')=='PHLJ325106GQ1P0UGN' and l.read(nv/'state')=='live' and
         l.read(Path('/sys/block/nvme0n1/size'))=='1953525168','SSD state')
    l.check_target()

def driver(boot, expected):
    need(os.geteuid()==0 and l.read(BOOT)==boot,'privilege/boot changed')
    with open('/run/scope-p5-1d.lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        host()
        need(expected in ('present','absent') and l.MOD.exists()==(expected=='present'),'module state changed')
        if expected=='absent':
            need(not old['marker'].exists(),'prior load attempt')
            l.preflight()
            old['check_board']()
            l.unloaded('(null)')
            with old['marker'].open('x') as marker:
                marker.write(l.VER+'\n')
            l.insert()
        else:
            print('Already loaded, verification only')
        l.verify()
        need(l.read(l.T/'consistent_dma_mask_bits')=='32','DMA mask')

def parse(port,raw):
    bdf=port+':00.0'
    need(re.search(r'^(?:0000:)?'+re.escape(bdf)+r'\s',raw) and
         '['+PORTS[port]+']' in raw and 'access denied' not in raw.lower(),bdf+' identity/access')
    need(re.search(r'(?m)^\s*Control:.*\bSERR\+',raw),bdf+' SERR not enabled')
    need(re.search(r'(?m)^\s*LnkSta:\s+Speed 8GT/s.*Width x8\b',raw),bdf+' link')
    for key,fields in [('UESta',('DLP-','SDES-','CmpltTO-','UnxCmplt-','UnsupReq-')),
                       ('CESta',('RxErr-','BadTLP-','BadDLLP-','Timeout-'))]:
        rows=re.findall(r'(?m)^[ \t]*'+key+r':[ \t]*([^\n]*)',raw)
        need(len(rows)==1,bdf+' missing/duplicate '+key)
        values=rows[0].split()
        need(set(fields)<=set(values) and all(re.fullmatch(r'[^+\s]+-',v) for v in values),
             bdf+' '+key+' nonzero or incomplete: '+rows[0])

def save(name,data):
    with (audit/name).open('x') as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())

def note(msg):
    line=datetime.datetime.now().astimezone().isoformat()+' '+msg
    print(line,flush=True)
    with (audit/'sequence.log').open('a') as f:
        f.write(line+'\n')
        f.flush()
        os.fsync(f.fileno())

def snapshot(tag):
    note('AER '+tag)
    results={}
    for port in PORTS:
        p=sp.run(SUDO+['/usr/bin/lspci','-nn','-vv','-s','0000:'+port+':00.0'],
                 text=True,capture_output=True,timeout=15)
        save(tag+'-'+port+'.txt',p.stdout+p.stderr)
        results[port]=p
    for port,p in results.items():
        need(not p.returncode and not p.stderr,port+' lspci '+p.stderr)
        parse(port,p.stdout)
    note(tag+' 3a/3b UESta=0 CESta=0 SERR+ Gen3 x8')

def check_delta(tag,delta):
    # Only classify these exact messages during verified XDMA insertion.
    if tag=='01-02-driver' and any('xdma:probe_one: 0000:3b:00.0 xdma0,' in row for row in delta):
        notices={
            '<5>xdma: module verification failed: signature and/or required key missing - tainting kernel',
            '<6>xdma:xdma_mod_init: desc_blen_max: 0xfffffff/268435455, timeout: h2c 10 c2h 10 sec.',
        }
        remaining=[]
        for row in delta:
            if re.sub(r'^(<\d+>)\[\s*\d+\.\d+\] ',r'\1',row) in notices:
                note('XDMA load notice: '+row)
            else:
                remaining.append(row)
        delta=remaining
    accept['check_kernel'](delta)

def step(tag,action):
    sp.run(SUDO+['/usr/bin/true'],check=True)
    before=accept['kernel']()
    need(before,'dmesg unavailable')
    snapshot(tag+'-pre')
    try:
        action()
    finally:
        snapshot(tag+'-post')
        after=accept['kernel']()
        need(before[-1] in after,'dmesg rotated')
        delta=after[after.index(before[-1])+1:]
        save(tag+'.dmesg','\n'.join(delta)+'\n')
        check_delta(tag,delta)
    note('PASS '+tag)

def stopped():
    host()
    accept['check_idle']()
    need({p.name for p in l.DRV.glob('????:??:??.?')}=={l.T.name},'unexpected XDMA binding')
    def reg(offset):
        return int(l.output('../D3-20261225/pcie-util','/dev/xdma0_control','read',offset),16)
    ident,ctl,status=map(reg,['0x1100','0x1104','0x1140'])
    note(f'sig=53434d31 CLOSED idle=1 C2H1 id={ident:08x} ctrl={ctl:08x} status={status:08x}')
    need(ident&0xffff0f00==0x1fc10100 and not ctl&1 and not status&~0x46,'C2H1 active/error')

def main(mode):
    global audit
    need(os.getuid()==1014 and mode in ('--all','--empty-only','--resume-empty','--nvme-only'),'run as maxiangyu with --all, --empty-only, --resume-empty or --nvme-only')
    host()
    boot=l.read(BOOT)
    expected='present' if l.MOD.exists() else 'absent'
    if mode=='--nvme-only':
        previous=ROOT/'runs/aer-seq-7urbz6qc'
        log=l.read(previous/'sequence.log')
        need(expected=='present' and 'boot='+boot+' mode=--resume-empty' in log
             and log.endswith('COMPLETE --resume-empty'),'missing same-boot empty-topo pass')
        result=json.loads(l.read(previous/'isolated/result.json'))
        need(result['stage']=='empty-topo' and result['status']=='ok' and result['guest_poweroff_confirmed'],'empty shutdown')
        need(not (previous/'nvme.attempt').exists(),'D3-3 already attempted')
    if mode=='--resume-empty':
        need(boot=='a48b6c1a-715b-4eb4-b18c-650c9323adb2' and expected=='present','wrong boot or no loaded XDMA')
        need(not any((ROOT/'runs').glob('aer-seq-*/isolated/loader.log')),'Phase A already attempted')
    if expected=='absent':
        need(not old['marker'].exists(),'previous load attempt')
        l.preflight()
    else:
        need(l.read(l.MOD/'srcversion')==l.VER,'wrong loaded XDMA')
    sp.run(['sha256sum','-c','runs/nvme-check-20261227-124728/rebuilt.sha256'],check=True)
    lock=open('runs/.aer_sequence.lock','a')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    audit=Path(tempfile.mkdtemp(prefix='aer-seq-',dir=ROOT/'runs'))
    note(f'{audit} boot={boot} mode={mode}')
    run=audit/'isolated'
    def install():
        sp.run(SUDO+PYTHON+[str(Path(__file__).resolve()),'--driver',boot,expected],check=True)
        stopped()
    def empty(stage):
        args=PYTHON+['sw/p5_run.py','--execute','--verify-ddr','--run-dir',str(run),'--stage',stage]
        first=stage=='phase-a'
        if not first: args.append('--from-phase-a')
        sp.run(args,check=True)
        r=json.loads((run/('phase-a.json' if first else 'result.json')).read_text())
        need(r['status']=='ok' and r['stage']==stage and (first or r['guest_poweroff_confirmed']),stage+' result')
        if first:
            need((run/'phase-a.ok').is_file() and 'DDR full readback PASS reset=1 CLOSED' in l.read(run/'loader.log'),'DDR validation')
        else:
            need((run/'phase-a.used').is_file(),'missing A consumption')
        stopped()
    def disk(stage):
        stopped()
        sp.run(PYTHON+['sw/d3_accept.py','--execute',stage],check=True)
        stopped()
    sp.run(['sudo','-v'],check=True)
    if mode=='--nvme-only':
        def single_nvme():
            stopped()
            with (previous/'nvme.attempt').open('x') as f:
                f.write(str(audit)+'\n')
                f.flush()
                os.fsync(f.fileno())
            sp.run(PYTHON+['sw/d3_accept.py','--execute','nvme-check'],check=True)
            stopped()
        step('05-nvme-check',single_nvme)
        note('COMPLETE --nvme-only')
        return
    if mode=='--resume-empty':
        # No driver invocation of any kind on this path.
        history=ROOT/'runs/aer-seq-a_h8muus/01-02-driver.dmesg'
        prior=history.read_text().splitlines()
        check_delta('01-02-driver',prior)
        current=accept['kernel']()
        need(prior[-1] in current,'kernel log rotated')
        check_delta('since-load',current[current.index(prior[-1])+1:])
        step('02-loaded-only',stopped)
    else:
        step('01-02-driver',install)
    step('03-phase-a',lambda:empty('phase-a'))
    step('04-empty-topo',lambda:empty('empty-topo'))
    if mode=='--all':
        for stage in ['nvme-check','fio-ro','fio-trace']:
            step(stage,lambda:disk(stage))
    note('COMPLETE '+mode)

if __name__=='__main__':
    try:
        if len(sys.argv)==4 and sys.argv[1]=='--driver':
            driver(*sys.argv[2:])
        else:
            main(sys.argv[1] if len(sys.argv)==2 else '')
    except (Exception,KeyboardInterrupt) as exc:
        msg=f'STOP {exc!r}. Preserve state; do not rerun.'
        if 'audit' in globals(): note(msg)
        else: print(msg,file=sys.stderr)
        sys.exit(1)
