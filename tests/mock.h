#undef SR_EMPTY
#undef SR_PREPARED
#include "scope_session.h"
#define MAGIC_ENGINE 42
#define pci_channel_offline(x) false
#define xdma_device_flag_check(x,f) false
#define ioread32(x) (*(u32 *)(x))
static int deny,detached;
static int scope_engine_stop(struct xdma_engine *e,struct xdma_transfer *t){
    return xdma_engine_stop(e);
}
static int scope_engine_detach(struct xdma_engine *e,struct xdma_transfer *t){
    detached++;return 0;
}
#define iowrite32(x,p) (*(u32 *)(p)=(x))
#define BIT(i) (1U<<(i))
#define pci_dev pci
#define XDMA_OFS_CONFIG 0
#define C2H_WB 0x52b4U
#define dma_rmb smp_rmb
typedef uint16_t u16;
#define PCI_EXP_DEVCTL_RELAX_EN 16
#define PCI_EXP_DEVCTL_NOSNOOP_EN 2048
#define pcie_capability_read_word(p,off,out) (*(out)=0,0)
#define pcie_capability_clear_word(p,off,val) deny
static int scope_engine_start(struct xdma_engine *e,struct xdma_transfer *t){
 return engine_start_mode_config(e);
}
#define __iomem
