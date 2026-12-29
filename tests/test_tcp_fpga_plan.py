"""Offline only. Never dispatch the P5 lifecycle or use any real device path."""
from pathlib import Path
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / 'scripts/sw'))
import tcp_fpga as tcp
import batch_helper as batch

with tempfile.TemporaryDirectory(dir=root / 'build') as scratch:
    path = Path(scratch)
    image = path / 'image'
    image.touch()
    count = 0
    for group in tcp.GROUPS:
        spec = tcp.spec_for(group)
        base = batch.base_assignments(spec['allow_write'])
        for job in spec['jobs']:
            lines = base + batch.job_assignments(job)
            assert all(len(s) <= 64 and s.isascii() for s in lines)
            argv = subprocess.check_output(['/bin/sh', '-c',
                                            '\n'.join(lines + ['echo $opt $j'])], text=True).split()
            assert '--offset=1G' in argv and '--size=32G' in argv and '--direct=1' in argv
            assert '--filename=/dev/nvme0n1' in argv
            argv[argv.index('--filename=/dev/nvme0n1')] = '--filename=' + str(image)
            assert not any('/dev/' in a for a in argv)
            subprocess.run(['/usr/local/bin/fio', '--parse-only', *argv], cwd=path, check=True)
            count += 1
    assert count == 21
    print('PASS 21 fio parse-only and UART length checks')

    class Mock(tcp.Runner):
        def _guest_cmd(self, u, p, cmd, **kwargs):
            assert len(cmd) <= 64
            if cmd == 'cat /sys/class/nvme/nvme0/state':
                return 'live'
            if cmd == 'blockdev --getro $d':
                return '0'
            if cmd.startswith(('blockdev ', 'd=', 'dmesg ', 'echo 3 ')):
                return ''
            assert cmd.startswith(('dd ', 'sha256sum ', 'echo SCOPE-', 'cmp '))
            cmd = cmd.replace('/tmp/', str(path) + '/').replace('$d', str(image))
            assert '/dev/nvme' not in cmd and '/proc/' not in cmd
            return subprocess.check_output(['/bin/sh', '-c', cmd], cwd=path, text=True,
                                           stderr=subprocess.PIPE)
    runner = Mock(tcp.argparse.Namespace(stage='batch', test='verify', trace=False), path)
    runner.run_batch(None, None)
    with image.open('rb') as f:
        f.seek(1 << 30)
        assert f.read() == tcp.PATTERN
    assert runner.result['sha256'] == [tcp.sha(tcp.PATTERN)] * 2
    print('PASS 256 KiB guest command simulation on a temporary sparse file')
