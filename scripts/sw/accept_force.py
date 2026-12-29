"""Single-stage acceptance with the existing driver only. No load/reset on failure."""
import fcntl, json, os, runpy, subprocess as sp, sys
from pathlib import Path
s=runpy.run_path(str(Path(__file__).resolve().with_name('aer_sequence.py')))
need=s['l'].need
base=s['ROOT']/'runs/hold-1523-WL30uY'
stages=['empty-topo','nvme-check','fio-ro','fio-trace']
need(os.getuid()==1014 and len(sys.argv)==2 and sys.argv[1] in stages,'select one stage')
tag=sys.argv[1]
need(s['l'].read(s['BOOT'])=='a48b6c1a-715b-4eb4-b18c-650c9323adb2' and
     'RECOVERY PASS' in (base/'recovery.log').read_text(),'recovery required')
for earlier in stages[:stages.index(tag)]:
    if earlier!='fio-ro': need((base/earlier/'PASS').exists(),earlier+' not complete')
lock=open('runs/.aer_sequence.lock','a')
fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
if tag in ('fio-ro','fio-trace'):
    base=s['ROOT']/'runs/d34-short'
    need('RECOVERY PASS' in (base/'initial-recover.log').read_text(),'new recovery missing')
    if tag=='fio-trace':
        need(any(base.glob('fio-ro-*/PASS')),'fio-ro required')
    need(not any(base.glob(tag+'-*/PASS')),'already passed')
    attempt=1+sum((base/(tag+'-'+str(i))).is_dir() for i in (1,2,3))
    need(attempt<=3,'retry limit')
    if attempt>1:
        previous=base/(tag+'-'+str(attempt-1))
        need((previous/'pure-boot-timeout').exists() and 'RECOVERY PASS' in (base/(previous.name+'-recover.log')).read_text(),'retry not authorized')
    out=base/(tag+'-'+str(attempt))
else:
    out=base/tag
out.mkdir(mode=0o700)
for fn in ('note','save','snapshot','step'):
    s[fn].__globals__['audit']=out
def run():
    s['stopped']()
    if tag=='empty-topo':
        r=out/'guest'
        sp.run(s['PYTHON']+['sw/p5_run.py','--stage',tag,'--verify-ddr','--run-dir',str(r),'--execute'],check=True)
    else:
        with (out/'accept.log').open('x',buffering=1) as stream:
            with sp.Popen(s['PYTHON']+['sw/d3_accept.py','--execute',tag],stdout=sp.PIPE,stderr=sp.STDOUT,text=True) as proc:
                for line in proc.stdout:
                    print(line,end='',flush=True)
                    stream.write(line)
                    stream.flush()
                    os.fsync(stream.fileno())
        need(proc.returncode==0,'stage failed; inspect accept.log')
        r=Path(next(x.split('=',1)[1] for x in (out/'accept.log').read_text().splitlines() if x.startswith('P5_RUN_DIR=')))
    s['stopped']()
    result=json.loads((r/'result.json').read_text())
    console=(r/'console.log').read_text(errors='replace')
    need(result['status']=='ok' and result['guest_poweroff_confirmed'] and 'poweroff -f' in console and 'Power down' in console,'guest shutdown')
    s['note']('verified '+str(r))
try:
    s['step'](tag,run)
    s['note']('PASS '+tag+' verified')
    (out/'PASS').touch(exist_ok=False)
except BaseException as exc:
    s['note']('STOP '+repr(exc))
    raise
