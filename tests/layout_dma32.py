"""Extract exact C functions. Only synthetic bus addresses, memory and registers."""
from pathlib import Path
import re,subprocess as sp, tempfile,os
os.chdir(Path(__file__).parent.parent)
base=Path('../D3.1-software')
drv=Path('driver-dma32/xdma')
h=(drv/'libxdma.h').read_text()
lib=(drv/'libxdma.c').read_text()
q=(base/'qemu/hw/misc/scope_fpga_vswitch.c').read_text()
abi=(base/'qemu/hw/misc/scope_fpga_proxy_abi.h').read_text()
def block(src,marker):
    start=src.index(marker)
    end=src.index('\n}',start)
    return src[start:src.index('\n',end+1)]+'\n'
def defs(src,names):
    return ''.join(l+'\n' for l in src.splitlines() if l.startswith('#define ') and l.split()[1].split('(')[0] in names)
pre=defs(h,'LS_BYTE_MASK DESC_MAGIC PCI_DMA_H PCI_DMA_L XDMA_ENGINE_XFER_MAX_DESC'.split())
pre+=h[h.index('#define XDMA_CTRL_RUN_STOP'):h.index('#define XDMA_CTRL_STM_MODE_WB')]+defs(h,['XDMA_CTRL_STM_MODE_WB'])
pre+=block(h,'struct xdma_desc {')+block(h,'struct xdma_result {')
pre+=block(abi,'struct scope_dma32_packet {')+defs(abi,'XDMA_DMA32_PKT_MAGIC SCOPE_PKT_TYPE_CFG_WRITE SCOPE_PKT_TYPE_BAR_WRITE SCOPE_PKT_TYPE_BAR_READ SCOPE_PKT_TYPE_BAR_WRITE_DONE'.split())+defs(q,['SCOPE_DMA32_TYPE_MAX'])
pre+=Path('../P4.1-20261226/stub.h').read_text()
pre+=''.join(block(lib,m) for m in ('int transfer_desc_init(', 'void xdma_desc_link(', 'int xdma_desc_control_set(', 'void xdma_desc_set(', 'static int xdma_engine_stop(', 'static int engine_start_mode_config('))
pre=pre.replace('u32 status,control','u32 identifier,status,control').replace('int streaming,','int magic,streaming,').replace('struct dev {','struct dev {void *bar[1];int config_bar_idx,c2h_channel_max;').replace('struct xdma_cdev {','struct xdma_cdev {int (*scope_barrier)(struct xdma_cdev *,int);')
pre+=Path('tests/mock.h').read_text()
with tempfile.TemporaryDirectory() as tmp:
    for new in (1,):
        path=(drv if new else base/drv)/'scope_session.inc'
        impl=path.read_text()
        code=pre+impl[impl.index('#define SCOPE_STRIDE'):impl.index('static long scope_ioctl')]+Path('tests/layout.c').read_text()
        src=Path(tmp)/'test.c'
        exe=Path(tmp)/'test'
        src.write_text('#include "types.h"\n'+code)
        sp.run(['cc','-Idriver/include','-I../P4.1-20261226','-Wno-unused-function', '-std=gnu11','-O1','-g','-Wall','-Werror','-Wno-unused-variable','-fsanitize=address,undefined','-fno-sanitize-recover=all','-no-pie','-DNEW='+str(new),str(src),'-o',str(exe)],check=True)
        sp.run([str(exe)],check=True,timeout=15,env=dict(os.environ,ASAN_OPTIONS='detect_leaks=0'))
