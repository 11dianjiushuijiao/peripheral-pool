"""Run one D3-3 or D3-4 stage per invocation. No retry or recovery."""
from pathlib import Path
import json, os, re, subprocess as sp, sys, time

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
STAGES = [('nvme-check', False), ('fio-ro', False), ('fio-ro', True)]

def require(ok, reason):
    if not ok:
        raise SystemExit('STOP: ' + reason)

def kernel():
    return sp.check_output(['dmesg', '--raw'], text=True, errors='replace').splitlines()

def check_kernel(lines):
    for line in lines:
        if (re.match(r'^<[0-3]>', line) or
            re.search(r'(?i)AER:|DPC:|IOMMU.*fault|BUG:|WARNING:|Call Trace:|hung task|soft lockup|(?:xdma|nvme|pcie|3b:00|5e:00).*(?:timed? ?out|fatal|error|reset|failed|link down|abort|stall)', line)):
            raise SystemExit('STOP: inspect dmesg: ' + line)

def check_idle():
    dev = Path('/sys/bus/pci/devices/0000:3b:00.0')
    require(dev.resolve(strict=True) in Path('/sys/class/xdma/xdma0_user').resolve(strict=True).parents, 'BDF')
    require((dev/'current_link_width').read_text().strip() == '8' and
            (dev/'current_link_speed').read_text().startswith('8.0 GT/s'), 'link')
    require(Path('/sys/module/xdma/srcversion').read_text().strip() == '6C44FB8D2A7840D82EA0143'
            and Path('/sys/module/xdma/refcnt').read_text().strip() == '0', 'XDMA version or busy')
    for offset, expected in [('0x100054c','53434d31'), ('0x1000548','00000000'), ('0x1000550','00000001')]:
        value = sp.check_output(['../D3-20261225/pcie-util','/dev/xdma0_user','read',offset],text=True).strip()
        require(value == expected, f'{offset}={value} expected {expected}')

def verify(r, stage, trace, output):
    result = json.loads((r/'result.json').read_text())
    require(result['stage']==stage and result['trace']==trace and result['status']=='ok'
            and result['guest_poweroff_confirmed'] and result['clean_release']
            and result['allow_rebind'] and result['proxy_rc']==0, 'result.json')
    require('RESTORED 0000:5e:00.0 PHLJ325106GQ1P0UGN nvme0 live' in output, 'host NVMe restore')
    digest = re.search(r'Host 4KiB offset=1GiB sha256=([a-f0-9]{64})',output)
    require(digest and '[digest_verified] 4KiB offset=1GiB sha256='+digest[1] in output, '4 KiB digest')
    console = (r/'console.log').read_text(errors='replace')
    loader = (r/'loader.log').read_text(errors='replace')
    require('RV_BOOT_fio.bin' in loader and 'DDR full readback PASS reset=1 CLOSED' in loader, 'DDR validation')
    require('Power down' in console and 'PHLJ325106GQ1P0UGN' in console, 'guest validation')
    proxy = (r/'proxy.log').read_text(errors='replace')
    errors = (r/'errors.log').read_text(errors='replace') if (r/'errors.log').exists() else ''
    require('[SCOPE STAGED] released generation=' in proxy and 'SCOPE HOLD' not in proxy+output, 'proxy release')
    # Exact startup setting printed by scope_fpga_vswitch.c, not a timeout event.
    settings = '[SCOPE PROXY] BAR_DONE timeout recovery=enabled timeout_us=5000'
    events = '\n'.join(line for line in proxy.splitlines() if line != settings)
    require(not re.search(r'(?i)fatal|panic|segmentation fault|timed? ?out|I/O error|assertion failed|failed to|invalid (read|write)',events+'\n'+errors), 'inspect proxy logs')
    require(not re.search(r'(?i)kernel panic|oops:|I/O error|nvme.*(?:timed? ?out|abort|failed)',console), 'guest errors')
    if stage=='fio-ro':
        require(set(result['fio_summary'])=={'M01','M02'}, 'missing fio job')
    if trace:
        require((r/'proxy_trace.csv').stat().st_size>80, 'trace empty')
        stats = re.search(r'P5 trace saved=(\d+) dropped=(\d+)',proxy)
        require(stats and int(stats[1])>0, 'trace status')
        print(stats[0], flush=True)
        require(int(stats[2])==0, 'trace incomplete')

def main():
    dry = sys.argv[1:]==['--dry-run']
    choices = {'nvme-check':STAGES[0], 'fio-ro':STAGES[1], 'fio-trace':STAGES[2]}
    require(dry or (len(sys.argv)==3 and sys.argv[1]=='--execute' and sys.argv[2] in choices),
            'select --dry-run or --execute nvme-check|fio-ro|fio-trace')
    stages = STAGES if dry else [choices[sys.argv[2]]]
    if not dry:
        sp.run(['sudo','-n','/usr/bin/true'],check=True)
        logs = ROOT/'runs'/time.strftime('accept-%Y%m%d-%H%M%S')
        logs.mkdir(mode=0o700)
        print(logs,flush=True)
    for stage, trace in stages:
        cmd = ['bash','sw/handoff_p5.sh','--stage',stage] + (['--trace'] if trace else [])
        if dry:
            sp.run(cmd+['--dry-run'],check=True)
            continue
        check_idle()
        before = kernel()
        require(before, 'dmesg unavailable')
        name = stage + ('-trace' if trace else '')
        with (logs/(name+'.log')).open('x', buffering=1) as log:
            with sp.Popen(cmd,stdout=sp.PIPE,stderr=sp.STDOUT,text=True,errors='replace') as proc:
                for line in proc.stdout:
                    print(line,end='',flush=True)
                    log.write(line)
                    log.flush()
                    os.fsync(log.fileno())
        time.sleep(2)
        after = kernel()
        require(before[-1] in after, 'dmesg rotated')
        delta = after[after.index(before[-1])+1:]
        (logs/(name+'.dmesg')).write_text('\n'.join(delta)+'\n')
        require(proc.returncode==0, name+' handoff failed')
        check_kernel(delta)
        output = (logs/(name+'.log')).read_text()
        r = Path(re.search(r'(?m)^P5_RUN_DIR=(.+)$',output)[1])
        verify(r,stage,trace,output)
        check_idle()
        print('PASS',name,r,flush=True)

if __name__=='__main__':
    main()
