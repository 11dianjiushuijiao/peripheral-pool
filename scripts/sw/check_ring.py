"""Unprivileged preflight on P5 DMA32 only. Never issue SR_START."""
import fcntl
from pathlib import Path
import struct, mmap

SRC = '6C44FB8D2A7840D82EA0143'
ABI = struct.Struct('=IIIIQIIII')
STATUS, PREPARE, RELEASE = 0xc0287832, 0xc0287830, 0xc0287834

def require(ok, why):
    if not ok:
        raise SystemExit('STOP before SSD handoff: ' + why)

def probe(fd, call=fcntl.ioctl):
    empty = ABI.pack(5,0,0,0,0,0,0,0,0)
    def exchange(cmd, request, state, count=0):
        raw = call(fd,cmd,request)
        v,caps,size,current,gen,maps,*_ = ABI.unpack(raw)
        require(v==5 and caps & 5 == 5 and current==state and maps==count, 'session state')
        return raw, size, gen
    exchange(STATUS,empty,0)
    raw,size,gen = exchange(PREPARE,ABI.pack(5,0,65536,0,0,0,0,0,0),1)
    require(size==65536 and gen>0,'PREPARE response')
    with mmap.mmap(fd.fileno(),size,flags=mmap.MAP_SHARED,
                   prot=mmap.PROT_READ|mmap.PROT_WRITE,offset=0x100000*mmap.PAGESIZE) as ring:
        require(exchange(STATUS,raw,1,1)[2]==gen,'mapped generation')
        require(ring[:]==bytes(size),'PREPARE did not clear ring')
        pattern=bytes(range(256))*(size//256)
        try:
            ring[:]=pattern
            require(ring[:]==pattern,'mapped readback')
        finally:
            ring[:]=bytes(size)
        require(ring[:]==bytes(size),'clear ring')
    require(exchange(STATUS,raw,1)[2]==gen,'unmapped generation')
    _,_,released = exchange(RELEASE,raw,0)
    _,size,last = exchange(STATUS,empty,0)
    require(last==released==gen and size==65536,'resident generation')
    return gen

if __name__=='__main__':
    b = Path('/sys/bus/pci/devices/0000:3b:00.0')
    require(b.resolve(strict=True) in Path('/sys/class/xdma/xdma0_control').resolve(strict=True).parents,'BDF')
    require(Path('/sys/module/xdma/srcversion').read_text().strip()==SRC,'driver')
    require((b/'consistent_dma_mask_bits').read_text().strip()=='32','coherent mask')
    require(Path('/sys/module/xdma/refcnt').read_text().strip()=='0','XDMA busy')
    with open('/dev/xdma0_control','r+b',buffering=0) as dev:
        print('PREPARE/mmap/64KiB readback/munmap/RELEASE OK, no DMA start, generation', probe(dev))
