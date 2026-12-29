"""Offline release gate for this NM37 and standard Vivado .bit format."""
from pathlib import Path
from hashlib import sha256
import sys
def check(path,expected):
    data=Path(path).read_bytes()
    digest=sha256(data).hexdigest()
    if expected != digest:
        raise SystemExit("STOP SHA256 mismatch")
    pos=2+int.from_bytes(data[:2],"big")
    if data[pos:pos+2]!=b'\x00\x01': raise SystemExit("STOP header")
    pos+=2
    fields={}
    for tag in b'abcd':
        if data[pos]!=tag: raise SystemExit("STOP header tag")
        size=int.from_bytes(data[pos+1:pos+3],"big")
        pos+=3
        fields[tag]=data[pos:pos+size].rstrip(b'\0').decode('ascii')
        pos+=size
    if data[pos]!=101 or int.from_bytes(data[pos+1:pos+5],"big")!=len(data)-pos-5: raise SystemExit("STOP payload size")
    part=fields[98]
    sync=data.index(bytes.fromhex("aa995566"),pos+5,pos+1024)
    i=sync+4
    while i<sync+4096:
        packet=int.from_bytes(data[i:i+4],'big')
        if packet==0x30018001: break
        if packet>>29!=1: raise SystemExit("STOP unexpected packet before ID")
        i+=4*(1+(packet & 0x7ff))
    else: raise SystemExit("STOP missing ID")
    ident=int.from_bytes(data[i+4:i+8],'big')
    print(f"{path} PART={part} IDCODE={ident:08x} sha256={digest}",flush=True)
    if part!='xcvu37p-fsvh2892-2L-e' or ident!=0x04b79093:
        raise SystemExit("STOP NM37 target mismatch")
if __name__=='__main__': check(*sys.argv[1:])
