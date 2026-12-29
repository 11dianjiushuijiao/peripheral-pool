"""Run a single six-case session, no automatic reload, recovery or retry."""
import fcntl,json,os,runpy,sys,subprocess as sp,time
from pathlib import Path
s=runpy.run_path(str(Path(__file__).resolve().with_name('aer_sequence.py')))
need=s['l'].need
base=s['ROOT']/'runs/ladder1'
need(os.getuid()==1014 and len(sys.argv)==2 and sys.argv[1] in ('1','2','3'),'attempt')
i=int(sys.argv[1])
lock=open('runs/.aer_sequence.lock','a')
fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
need(s['l'].read(s['BOOT'])=='a48b6c1a-715b-4eb4-b18c-650c9323adb2','host reboot')
prev='initial' if i==1 else f'ladder-{i-1}'
if i>1:need((base/prev/'pure-boot-timeout').is_file(),'no boot retry')
need('RECOVERY PASS' in (base/(prev+'-recover.log')).read_text(),'recovery')
sp.run(['sha256sum','-c','runs/nvme-check-20261227-124728/rebuilt.sha256'],check=True)
out=base/f'ladder-{i}'
out.mkdir(mode=0o700)
for fn in ('note','save','snapshot','step'):s[fn].__globals__['audit']=out
def run():
    s['stopped']()
    with (out/'accept.log').open('x',buffering=1) as stream:
        with sp.Popen(['bash','sw/handoff_p5.sh','--stage','ladder'],stdout=sp.PIPE,stderr=sp.STDOUT,text=True) as proc:
            for line in proc.stdout:
                print(line,end='',flush=True)
                stream.write(line)
                stream.flush()
                os.fsync(stream.fileno())
    time.sleep(2)
    need(proc.returncode==0,'handoff stopped')
    s['stopped']()
    output=(out/'accept.log').read_text()
    r=Path(next(x.split('=',1)[1] for x in output.splitlines() if x.startswith('P5_RUN_DIR=')))
    s['accept']['verify'](r,'ladder',False,output)
    result=json.loads((r/'result.json').read_text())
    need('ladder_stopped' not in result and len(result['fio_summary'])==6 and
         all(v['status']=='ok' for v in result['fio_summary'].values()),'incomplete ladder')
    s['note']('verified '+str(r))
try:
    s['step']('ladder',run)
    (out/'PASS').touch(exist_ok=False)
except BaseException as exc:
    s['note']('STOP '+repr(exc))
    raise
