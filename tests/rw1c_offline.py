from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
import io,runpy,subprocess,tempfile,os
m=runpy.run_path('sw/clear_3b_once.py')
with tempfile.TemporaryFile() as f:
    data=bytearray(b'\xff'*4096)
    f.write(data);f.flush()
    m['clear'](f.fileno())
    data[0x110:0x114]=b'\x00\x20\x00\x00'
    data[0x7a:0x7c]=b'\x09\x00'
    assert os.pread(f.fileno(),4096,0)==data
print('PASS exact offsets and widths')
raw={p:Path(f'runs/aer-seq-iw7w6g82/01-02-driver-pre-{p}.txt').read_text() for p in m['layout']}
for case in ('baseline','clear','recur','config','during-lspci','other-error'):
    def fake(argv,**kw):
        text=raw[argv[-1].split(':')[1]]
        if case!='baseline':text=text.replace('AdvNonFatalErr+', 'AdvNonFatalErr-',1)
        return subprocess.CompletedProcess(argv,0,text,'')
    allowed=m['expected'] if case=='baseline' else m['clean']
    start=m['expected'] if case=='recur' else allowed
    end=m['expected'] if case=='during-lspci' else start
    if case=='other-error':end={'3a':(1,0,0),'3b':(0,0,0)}
    cfg=1 if case=='config' else 0
    with patch.object(subprocess,'run',fake),patch.dict(m['snapshot'].__globals__,sample=lambda f,t:(end if 'after' in t else start,cfg)),redirect_stdout(io.StringIO()):
        try:
            m['snapshot']({},'test',allowed,0)
            passed=True
        except RuntimeError:
            passed=False
    assert passed==(case in ('baseline','clear')),case
    print('PASS',case)
