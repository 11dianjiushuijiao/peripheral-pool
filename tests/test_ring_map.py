import sys, tempfile, os
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'sw'))
import check_ring as c
for failure in ('ok','missing_mapping','map_failed','stale_mapping'):
    with tempfile.TemporaryFile() as f:
        offset=0x100000*c.mmap.PAGESIZE
        if failure!='map_failed':
            f.truncate(offset+65536)
        ops=[]
        def mock(fd,cmd,req):
            i=len(ops)
            ops.append(cmd)
            assert cmd==[c.STATUS,c.PREPARE,c.STATUS,c.STATUS,c.RELEASE,c.STATUS][i]
            maps=int(i==2 and failure!='missing_mapping' or i==3 and failure=='stale_mapping')
            return c.ABI.pack(5,5,65536,int(i in (1,2,3)),9,maps,0,0,0)
        try:
            assert c.probe(f,mock)==9 and len(ops)==6
            assert os.pread(f.fileno(),65536,offset)==bytes(65536)
            assert failure=='ok'
        except SystemExit:
            assert failure in ('missing_mapping','stale_mapping')
        except ValueError:
            assert failure=='map_failed'
        print(failure,'PASS')
