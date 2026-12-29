"""Run the handoff shell body with all device files and privileged commands replaced."""
from pathlib import Path
import subprocess,tempfile,os
root=Path(__file__).resolve().parents[1]
body=(root/'sw/handoff_p5.sh').read_text().split("<<'ROOT'\n",1)[1].rsplit('\nROOT',1)[0]
body=body.replace('/sys/', '$SIM/sys/').replace('/dev/', '$SIM/dev/').replace('/proc/', '$SIM/proc/')
body=body.replace('export PATH=/usr/sbin:/usr/bin:/sbin:/bin',r'''
hostname(){ echo debian-qdma-dev; }
lsblk(){ echo nvme0n1; }
fuser(){ return 1; }
sleep(){ :; }
udevadm(){ :; }
chown(){ :; }
dd(){ printf 'fake'; }
runuser(){
    shift 3
    case "$1" in
        /usr/bin/dd) "$@";;
        /usr/bin/python3)
            if [[ $2 == -I ]]; then
                [[ -L "$DEV/driver" && ! -s "$DRV/unbind" ]] || exit 9
                [[ "$FAIL" != ring ]] || exit 7
                return 0
            fi
            [[ "$*" == *'--stage phase-a'* && -L "$DEV/driver" && ! -s "$DRV/unbind" ]] || exit 8
            [[ "$FAIL" != hash ]] || exit 6
            touch "$RUN_DIR/phase-a.ok";;
        env)
            [[ $* == *--from-phase-a* && -s "$DRV/unbind" ]] || exit 5
            [[ "$FAIL" != hold ]] || return 4
            echo '{"allow_rebind":true}' > "$RUN_DIR/result.json";;
        *) exit 3;;
    esac
}
''')
body=body.replace('>"$DRV/unbind"', '>"$DRV/unbind"\nunlink "$DEV/driver"').replace('>"$DRV/bind"','>"$DRV/bind"\n        ln -s "$DRV" "$DEV/driver"')
for fail in ('hash','ring','hold','success'):
    with tempfile.TemporaryDirectory() as tmp:
        d=Path(tmp)
        dev=d/'sys/bus/pci/devices/0000:5e:00.0'
        drv=d/'sys/bus/pci/drivers/nvme'
        nv=dev/'nvme/nvme0'
        for f in [nv/'nvme0n1',drv,dev/'iommu_group',d/'sys/class/nvme/nvme0',
                  d/'sys/class/xdma',d/'sys/block/nvme0n1/holders',d/'sys/module/xdma',d/'dev',d/'proc']:
            f.mkdir(parents=True,exist_ok=True)
        for f,val in [('dev/null',''),('sys/block/nvme0n1/size','1953525168'),('sys/module/xdma/srcversion','mock'),
                      ('sys/block/nvme0n1/dev','8:1'),('sys/block/nvme0n1/inflight','0 0'),('sys/block/nvme0n1/stat','0'),
                      ('sys/class/nvme/nvme0/serial','PHLJ325106GQ1P0UGN')]:
            (d/f).write_text(val)
        (dev/'driver').symlink_to(drv)
        (dev/'iommu_group/type').write_text('identity')
        (nv/'serial').write_text('PHLJ325106GQ1P0UGN');(nv/'state').write_text('live')
        (d/'sys/class/nvme/nvme0/device').symlink_to(dev)
        node=d/'0000:3b:00.0/xdma/xdma0_user'
        node.parent.mkdir(parents=True);node.touch()
        (d/'sys/class/xdma/xdma0_user').symlink_to(node)
        res=subprocess.run(['bash','-s','--','nvme-check',tmp,'mock',tmp,''],input=body,text=True,
                           capture_output=True,env=dict(os.environ,SIM=tmp,FAIL=fail))
        log=(d/'handoff.log').read_text()
        assert (res.returncode==0)==(fail=='success'),(res,log)
        assert (drv/'unbind').exists()==(fail in ('hold','success')),(fail,log,res.stderr)
        assert (drv/'bind').exists()==(fail=='success'),(fail,log)
        assert (dev/'driver').is_symlink()==(fail!='hold')
        if fail=='success':assert 'RESTORED' in log and log.index('A complete')<log.index('B unbind begin')
        print('PASS simulated handoff',fail)
