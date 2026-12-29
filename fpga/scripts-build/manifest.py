from signoff import base, evaluate
from pathlib import Path
import datetime,json,hashlib,re,subprocess
def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda:f.read(2**20),b''):h.update(b)
    return h.hexdigest()
report=evaluate()
log=Path('logs/post.log').read_text()
if not report['pass'] or 'P5 BIT COMPLETE' not in log or Path('logs/post.rc').read_text().strip()!='0':
    raise SystemExit('No signed-off bitstream')
bit=base/'system.bit'
assert bit.stat().st_size>0
paths=[bit,base/'dcp/route.dcp',base/'dcp/route_opt.dcp',base/'dcp/synth.dcp',
       base.parent/'shell_nm37_vu37p_nm37_vu37p/dcp/synth.dcp',Path('farm/target/nanhu-g/hardware/sources/generated/XSTop.v')]
for g in ['farm/shell/nm37_vu37p/fpga/sources/hdl/recorder/virtual_pcie_switch_proxy.v','farm/shell/nm37_vu37p/fpga/constraints/*.xdc','farm/shell/nm37_vu37p/fpga/scripts/xiangshan.tcl','farm/fpga/vivado_prj/**/xiangshan.bd','farm/fpga/vivado_prj/**/xiangshan_xdma_ep_0.xci','farm/fpga/vivado_prj/**/xiangshan_ddr4_mig_0.xci','farm/target/nanhu-g/fpga/scripts/flow/*.tcl','sw/*.sh','sw/p5_run.py','driver/xdma/xdma.ko','opt*.tcl','signoff.py','post.sh','logs/post.log','logs/role-implement.log','manifest.py']:
    paths.extend(sorted(Path().glob(g)))
paths.extend(sorted((base/'impl_rpt').glob('post_route_opt_*')))
paths.extend(Path('build')/(n+suffix) for n in ['qemu-p5','semantic','shadow'] for suffix in ('','-trace'))
hashes={str(p):digest(p) for p in paths}
data=dict(release='P5-min-20261226-postroute-01',time=datetime.datetime.now().astimezone().isoformat(),part='xcvu37p_CIV-fsvh2892-2L-e',tool=re.search(r'Vivado v.*',log)[0],sw_build=re.search(r'SW Build .*',log)[0],board='nm37_vu37p',role='nanhu-g proto',stages=[s for s in log.splitlines() if s.startswith(('P5 phys_opt_design','P5 incremental route'))],signoff=report,hardware_tested=False,bit_sha256=hashes[str(bit)],driver_vermagic=subprocess.check_output(['modinfo','-F','vermagic','driver/xdma/xdma.ko'],text=True).strip(),sha256_from_project_root=hashes)
(base/'manifest.json').write_text(json.dumps(data,indent=2,ensure_ascii=False)+'\n')
(base/'system.bit.sha256').write_text(hashes[str(bit)]+'  system.bit\n')
(base/'SHA256SUMS').write_text(''.join(v+'  '+p+'\n' for p,v in hashes.items()))
print(data['bit_sha256'],len(paths))
