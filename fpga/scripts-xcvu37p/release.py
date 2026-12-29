from pathlib import Path
from signoff import base,evaluate
import hashlib,json,datetime,sys,zipfile
from check_image import check
def sha(f):
    h=hashlib.sha256()
    with f.open('rb') as fd:
        for b in iter(lambda:fd.read(1<<20),b''):h.update(b)
    return h.hexdigest()
old=Path('../P5-min-20261226')
relative=base.relative_to(Path.cwd())
src=old/relative/'dcp/route_opt.dcp'
if sha(src)!='4b7746f61e8073fcecf6e36ba574de4a46efa4cef574ee89aac267c246b43c0b':sys.exit('input changed')
mode='migration' if Path('logs/migration.rc').read_text().strip()=='0' else 'role-implement'
log=Path('logs',mode+'.log')
if Path('logs',mode+'.rc').read_text().strip()!='0' or 'P5 IMAGE VERIFIED' not in log.read_text(): sys.exit('not complete')
bit=relative/'system.bit'
check(bit,(base/'system.bit.sha256').read_text().split()[0])
report=evaluate()
if not report['pass']:sys.exit('failed timing')
checkpoint=relative/'dcp/route_opt.dcp'
with zipfile.ZipFile(checkpoint) as arch:
    xml=arch.read('dcp.xml').decode()
    if 'xcvu37p-fsvh2892-2L-e' not in xml:sys.exit('wrong checkpoint part')
inputs=[src,bit,checkpoint,log,Path('final.tcl'),Path('check_image.py'),Path('signoff.py'),Path('release.py'),Path('migrate.tcl'),Path('migrate.sh'),*sorted((relative/'impl_rpt').glob('post_route_opt_*'))]
if mode!='migration':
    inputs.extend([Path('farm/fpga/scripts/board/nm37_vu37p.tcl'),Path('farm/target/nanhu-g/fpga/scripts/flow/route.tcl'),Path('rebuild.sh'),Path('flow.sh')])
hashes={str(p):sha(p) for p in inputs}
data={'release':'P5-xcvu37p-20261227','time':datetime.datetime.now().astimezone().isoformat(),'flow':mode,'part':'xcvu37p-fsvh2892-2L-e','tool':'Vivado 2020.2_AR75986','idcode':'04b79093','hardware_tested':False,'signoff':report,'sha256':hashes}
(base/'manifest.json').write_text(json.dumps(data,indent=2)+'\n')
(base/'SHA256SUMS').write_text(''.join(f'{v}  {k}\n' for k,v in hashes.items()))
