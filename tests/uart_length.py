"""Check 80-column UART handling and unchanged shell argument expansion offline."""
from pathlib import Path
import runpy,subprocess
root=Path(__file__).resolve().parents[1]
m=runpy.run_path(str(root/'sw/p5_run.py'))
opts=m['FIO_COMMON']
lines=list(m['fio_assignments']())
old='opt="$opt '+' '.join(opts[:5])+'"'
assert old[76]=='g' and len('~ # '+old[:76])==80
assert all(line.isascii() and len(line)<=64 for line in lines)
for key,parts in m['FIO_CASES'].items():
    cmd=f"fio $opt {' '.join(parts)} >/tmp/{key}.json"
    assert len(cmd)<=64
    script='\n'.join(['opt=',*lines,"printf '%s\\n' $opt "+' '.join(parts)])
    argv=subprocess.check_output(['/bin/sh','-c',script],text=True).splitlines()
    assert argv==opts+parts
    assert '--readonly' in argv and '--iodepth=1' in argv
    print(key,'PASS, max UART length',max(map(len,[*lines,cmd])), 'argv unchanged')
