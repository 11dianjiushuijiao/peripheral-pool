"""Offline checks only. No PCI or sudo subprocesses."""
import runpy
from pathlib import Path
from unittest.mock import patch
s=runpy.run_path(str(Path(__file__).resolve().parents[1]/'sw/aer_sequence.py'))
for port,ident in s['PORTS'].items():
    raw=f"""{port}:00.0 Device [{ident}]
    Control: I/O- Mem+ BusMaster+ SERR+
    LnkSta: Speed 8GT/s (ok), Width x8 (ok)
    UESta: DLP- SDES- TLP- FCP- CmpltTO- CmpltAbrt- UnxCmplt- RxOF- MalfTLP- ECRC- UnsupReq- ACSViol-
    CESta: RxErr- BadTLP- BadDLLP- Rollover- Timeout- AdvNonFatalErr-
"""
    s['parse'](port,raw)
    for flag in ('DLP-','SDES-','ACSViol-','RxErr-','Timeout-','SERR+','CESta:', 'UESta:', 'Width x8',ident):
        try:s['parse'](port,raw.replace(flag,flag[:-1]+('+' if flag.endswith('-') else '?')))
        except RuntimeError:pass
        else:raise AssertionError(flag)
    print(port,'PASS clean and 10 invalid cases')
def abort(): raise RuntimeError('stop')
for fail in ['x-pre','action','x-post','none']:
    events=[]
    def event(tag):
        events.append(tag)
        if tag==fail:abort()
    def kernel():return ['baseline']
    g=s['step'].__globals__
    with patch.dict(g,snapshot=event,note=event,save=lambda *a:None),patch.dict(g['accept'],kernel=kernel),patch.object(g['sp'],'run',return_value=None):
        try:s['step']('x',lambda:event('action'))
        except RuntimeError:assert fail!='none'
    assert events==(['x-pre'] if fail=='x-pre' else ['x-pre','action','x-post']+(['PASS x'] if fail=='none' else [])),events
    print('PASS',fail,events)
