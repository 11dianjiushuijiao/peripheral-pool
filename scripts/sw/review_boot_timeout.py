"""Review an already completed D3-4 round, offline. Never touch hardware."""
import json,re,sys,runpy
from pathlib import Path
s=runpy.run_path(str(Path(__file__).resolve().with_name('aer_sequence.py')))
name=sys.argv[1]
assert re.fullmatch(r'(?:fio-(?:ro|trace)|ladder)-[12]',name)
tag=name[:-2]
d=Path('runs/ladder1' if tag=='ladder' else 'runs/d34-short')/name
r=Path(re.search(r'^P5_RUN_DIR=(.+)$',(d/'accept.log').read_text(),re.M)[1])
result=json.loads((r/'result.json').read_text())
assert result['status']=='failed' and result['failure_stage']=='boot_timeout' and not result['allow_rebind'] and not result['fio_summary']
assert not result['dut_reset_attempted_on_error'] and not result['xdma_reload_attempted'] and result['proxy_rc']==0
assert result['boot_milestone']!='prompt' and '45.0s' in result['failure_reason']
for port in ('3a','3b'):
    for phase in ('pre','post'):
        s['parse'](port,(d/f'{tag}-{phase}-{port}.txt').read_text())
kernel=(d/(tag+'.dmesg')).read_text().splitlines()
hold='xdma:scope_close: SCOPE HOLD: ownership lost, no automatic cleanup'
assert sum(x.endswith(hold) for x in kernel)==1
s['accept']['check_kernel']([x for x in kernel if not x.endswith(hold)])
proxy=(r/'proxy.log').read_text().replace('[SCOPE PROXY] BAR_DONE timeout recovery=enabled timeout_us=5000','')
assert 'backend 0 shutdown unconfirmed' in proxy and 'SCOPE HOLD: release unconfirmed' in proxy
console=(r/'console.log').read_text(errors='replace')
assert not re.search(r'(?i)\[ERR\]|fatal|panic|segmentation fault|timed? ?out|I/O error|assertion failed|failed to|invalid (read|write)|oops:|nvme.*(?:abort|failed)',proxy+'\n'+console+'\n'+(r/'errors.log').read_text())
print('verified boot_timeout only, pre/post AER clean; live recovery gates required',r)
(d/'pure-boot-timeout').write_text(str(r)+'\n')
