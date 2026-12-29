import runpy, re
from pathlib import Path
from unittest.mock import patch
s=runpy.run_path(str(Path(__file__).resolve().parents[1]/'sw/p5_run.py'))
class Mock:
    n=0
    def __init__(self,mode):
        self.mode=mode
        self.result={'fio_summary':{}}
        self.args=type('Args',(),{'char_timeout':1})
    def note(self,*a):pass
    def _guest_cmd(self,u,p,text,timeout=0):
        assert len(text)<=64
        if 'stat' in text:return f'{self.n} 0 {8*self.n} 0 0 0 0'
        return '0'
    def _send_checked(self,u,p,text,*a):
        assert len(text)<=64
        count=re.search(r'number_ios=(\d+)',text)
        self.n+=int(count[1]) if count else 10
    def expect(self,patterns,timeout):
        if len(patterns)==2:return int(self.mode=='frozen')
        return 0 if self.mode=='ok' else 2
    def sendcontrol(self,ch):assert ch=='c'
for mode in ['ok','timeout','frozen']:
    m=Mock(mode)
    with patch('time.sleep'):
        try:s['SafeRunner'].ladder(m,m,None)
        except s['StageError'] as e:assert mode=='frozen' and e.stage=='fio_timeout'
        else:assert mode!='frozen' and (mode=='ok')==('ladder_stopped' not in m.result)
    assert len(m.result['fio_summary'])==(6 if mode=='ok' else 1)
    print('PASS',mode)
