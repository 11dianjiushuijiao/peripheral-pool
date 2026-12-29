"""Read-only comparison of Vivado-generated artifacts in sync-word coordinates."""
import mmap,struct,hashlib,json
from pathlib import Path
import numpy as np
work=Path('farm/fpga/vivado_out/target_nanhu-g_proto_nm37_vu37p')
old=Path('../P5-min-20261226')/work
def load(p):
    with (p/'system.bit').open('rb') as f:
        buf=mmap.mmap(f.fileno(),0,access=mmap.ACCESS_READ)
    return np.frombuffer(buf,dtype='>u4',offset=buf.find(bytes.fromhex('aa995566')))
a,b=load(old),load(work)
print('aligned word counts',a.size,b.size)
if len(a)!=len(b): raise SystemExit('different lengths')
idx=np.flatnonzero(a!=b)
print('different words',len(idx))
for i in idx[:18]:
    print(int(i),f'{a[i-1]:08x}',f'{a[i]:08x}',f'{b[i]:08x}')
print('id write indexes',np.flatnonzero(a==0x30018001)[:8])
