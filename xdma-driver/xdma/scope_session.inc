#include "scope_session.h"
#include <linux/mutex.h>
#include <linux/mm.h>

/* P5: only for the fixed 32-byte TLAST source. PG195 requires capacity 64.
 * Reserve the last half-beat beyond the user mapping, never use it for WB. */
#define SCOPE_STRIDE 32U
#define SCOPE_ALLOC(n) ((n) + PAGE_SIZE)
static bool scope_bus_ok(u64 bus, u32 bytes)
{
    return bus && !(bus & (SCOPE_STRIDE - 1)) && bytes &&
           bus <= (u64)U32_MAX + 1 - bytes;
}

static void scope_drop(struct xdma_cdev *c)
{
	struct device *dev = &c->xdev->pdev->dev;
	struct xdma_transfer *t = c->scope_transfer;

	if (t && t->res_virt)
		dma_free_coherent(dev, sizeof(*t->res_virt) * t->desc_num,
				  t->res_virt, t->res_bus);
	if (t && t->desc_virt)
		dma_free_coherent(dev, sizeof(*t->desc_virt) * t->desc_num, t->desc_virt, t->desc_bus);
	kfree(t);
	if (c->dma32_db_cpu)
		dma_free_coherent(dev, SCOPE_ALLOC(c->dma32_db_size), c->dma32_db_cpu, c->dma32_db_dma);
	c->scope_transfer = NULL;
	c->dma32_db_cpu = NULL;
	c->dma32_db_dma = 0;
	c->dma32_db_size = 0;
	c->scope_owner = NULL;
	c->scope_state = SR_EMPTY;
}

static int scope_prepare(struct xdma_cdev *c, struct file *owner, u32 size)
{
	struct device *dev = &c->xdev->pdev->dev;
	struct xdma_transfer *t;
	struct xdma_engine *engine = &c->xdev->engine_c2h[1];
	u32 n = size / SCOPE_STRIDE;
	u32 i, desc_bytes, result_bytes;
	int rc = -ENOMEM;

	if (c->scope_state != SR_EMPTY || atomic_read(&c->scope_maps))
		return -EBUSY;
	if (size > 65536 || size < PAGE_SIZE || !PAGE_ALIGNED(size))
		return -EINVAL;
	if (!engine->streaming || engine->dir != DMA_FROM_DEVICE ||
	    engine->non_incr_addr)
		return -EOPNOTSUPP;
	if (n > engine->desc_max || n > XDMA_ENGINE_XFER_MAX_DESC)
		return -E2BIG;
	if (c->scope_generation == U64_MAX)
		return -EOVERFLOW;
	if (c->scope_transfer) {
		if (size != c->dma32_db_size)
			return -EINVAL;
		t = c->scope_transfer;
		memset(c->dma32_db_cpu, 0, SCOPE_ALLOC(size));
		memset(t->res_virt, 0, n * sizeof(*t->res_virt));
		goto prepared;
	}
	/* Never alter a device-wide DMA mask while another channel may use it. */
	t = kzalloc(sizeof(*t), GFP_KERNEL);
	if (!t)
		return rc;
	c->scope_transfer = t;
	c->dma32_db_size = size;
	c->dma32_db_cpu = dma_alloc_coherent(dev, SCOPE_ALLOC(size), &c->dma32_db_dma, GFP_KERNEL);
	if (!c->dma32_db_cpu)
		goto fail;
	t->desc_num = n;
	desc_bytes = n * sizeof(*t->desc_virt);
	result_bytes = n * sizeof(*t->res_virt);
	t->desc_virt = dma_alloc_coherent(dev, desc_bytes, &t->desc_bus,
					  GFP_KERNEL);
	if (!t->desc_virt)
		goto fail;
	t->res_virt = dma_alloc_coherent(dev, result_bytes, &t->res_bus,
					 GFP_KERNEL);
	if (!t->res_virt)
		goto fail;
	if (!scope_bus_ok(c->dma32_db_dma, SCOPE_ALLOC(size)) ||
	    !scope_bus_ok(t->desc_bus, desc_bytes) ||
	    !scope_bus_ok(t->res_bus, result_bytes)) {
		rc = -ERANGE;
		goto fail;
	}
	memset(c->dma32_db_cpu, 0, SCOPE_ALLOC(size));
	memset(t->res_virt, 0, result_bytes);
	t->dir = engine->dir;
	t->len = size;
	rc = transfer_desc_init(t, n);
	if (rc)
		goto fail;
	for (i = 0; i < n; ++i) {
		struct xdma_desc *d = &t->desc_virt[i];
		u64 wb = t->res_bus + i * sizeof(*t->res_virt);

		if ((wb & 4095) + sizeof(*t->res_virt) > 4096) {
			rc = -ERANGE;
			goto fail;
		}
		xdma_desc_set(d, c->dma32_db_dma + i * SCOPE_STRIDE,
			      wb, 64, t->dir);
		rc = xdma_desc_control_set(d, 0);
		if (rc)
			goto fail;
	}
	xdma_desc_link(&t->desc_virt[n - 1], t->desc_virt, t->desc_bus);
	t->cyclic = 1;
#if HAS_SWAKE_UP
	init_swait_queue_head(&t->wq);
#else
	init_waitqueue_head(&t->wq);
#endif
prepared:
	c->scope_generation++;
	c->scope_owner = owner;
	c->scope_state = SR_PREPARED;
	return 0;
fail:
	scope_drop(c);
	return rc;
}

static int scope_sample(struct xdma_cdev *c, struct scope_session *s)
{
	struct xdma_engine *e = &c->xdev->engine_c2h[1];

	if (pci_channel_offline(c->xdev->pdev) ||
	    xdma_device_flag_check(c->xdev, XDEV_FLAG_OFFLINE))
		return -ENODEV;
	s->ident = ioread32(&e->regs->identifier);
	if ((s->ident & 0xffff0f00u) != 0x1fc10100u)
		return -EIO;
	s->control = ioread32(&e->regs->control);
	if (s->control == U32_MAX)
		return -EIO;
	s->status = ioread32(&e->regs->status);
	return (s->status & ~0x47u) ? -EIO : 0;
}

static void scope_unown(struct xdma_cdev *c)
{
	c->scope_state = SR_EMPTY;
	c->scope_owner = NULL;
}

/* Exclusive DUT. Do this before RUN, while all producers are closed. */
static int scope_order(struct xdma_cdev *c)
{
	struct pci_dev *p = c->xdev->pdev;
	void __iomem *cfg = c->xdev->bar[c->xdev->config_bar_idx] + XDMA_OFS_CONFIG;
	u16 ctl;
	u32 v;

	if (pci_channel_offline(p) || pcie_capability_clear_word(p, PCI_EXP_DEVCTL,
			PCI_EXP_DEVCTL_RELAX_EN | PCI_EXP_DEVCTL_NOSNOOP_EN) ||
	    pcie_capability_read_word(p, PCI_EXP_DEVCTL, &ctl) ||
	    (ctl & (PCI_EXP_DEVCTL_RELAX_EN | PCI_EXP_DEVCTL_NOSNOOP_EN)))
		return -EIO;
	/* PG195 Table 104 controls read requests only. */
	v = ioread32(cfg + 0x1c);
	if (v == U32_MAX)
		return -EIO;
	iowrite32(v & ~1U, cfg + 0x1c);
	return ioread32(cfg + 0x1c) == (v & ~1U) ? 0 : -EIO;
}

static bool scope_results_ok(struct xdma_transfer *t)
{
	unsigned int i;
	dma_rmb();
	for (i = 0; i < t->desc_num; ++i) {
		u32 st = le32_to_cpu(t->res_virt[i].status);
		u32 len = le32_to_cpu(t->res_virt[i].length);
		if ((st || len) && (st != ((C2H_WB << 16) | 1) || len != SCOPE_STRIDE))
			return false;
	}
	return true;
}

static int scope_request(struct xdma_cdev *c, struct file *file,
			 unsigned int cmd, struct scope_session *s)
{
	struct xdma_engine *e = &c->xdev->engine_c2h[1];
	int rc;

	if (s->version != SCOPE_ABI)
		return -EPROTO;
	if (c->xdev->c2h_channel_max <= 1 || e->magic != MAGIC_ENGINE)
		return -ENODEV;
	if (cmd == SR_PREPARE)
		return scope_prepare(c, file, s->size);
	if (cmd == SR_STATUS && !s->generation && c->scope_state == SR_EMPTY)
		return 0;
	if (c->scope_state == SR_EMPTY || c->scope_owner != file ||
	    c->scope_generation != s->generation)
		return -ESTALE;
	if (c->scope_state == SR_HOLD)
		return cmd == SR_STATUS ? 0 : -EIO;
	switch (cmd) {
	case SR_START:
		if (c->scope_state != SR_PREPARED || !atomic_read(&c->scope_maps))
			return -EBUSY;
		if (scope_order(c))
			goto hold;
		if (scope_sample(c, s) || ((s->control | s->status) & 1))
			return -EBUSY;
		rc = scope_engine_start(e, c->scope_transfer);
		if (rc == -EBUSY)
			return rc;
		if (rc || scope_sample(c, s) || (!(s->control & 1) || (s->control & BIT(27))))
			goto hold;
		c->scope_state = SR_ACTIVE;
		return 0;
	case SR_STATUS:
		if (scope_sample(c, s))
			goto hold;
		if (c->scope_state == SR_STOPPING && !((s->control | s->status) & 1))
			c->scope_state = SR_IDLE;
		if ((c->scope_state == SR_ACTIVE && (!(s->control & 1) || (s->control & BIT(27)))) ||
		    (c->scope_state == SR_IDLE && ((s->control | s->status) & 1)))
			goto hold;
		return 0;
	case SR_STOP:
		if (c->scope_state != SR_ACTIVE)
			return -EBUSY;
		if (scope_sample(c, s) || scope_engine_stop(e, c->scope_transfer))
			goto hold;
		/* Non-relaxed same-function MMIO read flushes STOP. */
		if (scope_sample(c, s) || (s->control & 1))
			goto hold;
		c->scope_state = SR_STOPPING;
		return 0;
	case SR_RELEASE:
		if (atomic_read(&c->scope_maps))
			return -EBUSY;
		if (c->scope_state == SR_PREPARED) {
			scope_unown(c);
			return 0;
		}
		if (c->scope_state != SR_IDLE)
			return -EBUSY;
		/* Never infer completion of posted writes from Busy alone. */
		if (!scope_results_ok(c->scope_transfer) ||
		    scope_sample(c, s) || ((s->control | s->status) & 1) ||
		    scope_engine_detach(e, c->scope_transfer))
			goto hold;
		scope_unown(c);
		return 0;
	default:
		return -ENOTTY;
	}
hold:
	c->scope_state = SR_HOLD;
	return -EIO;
}

static long scope_ioctl(struct file *file, unsigned int cmd, void __user *arg)
{
	struct xdma_cdev *c = file->private_data;
	struct scope_session s;
	int rc;

	if (c != &c->xpdev->ctrl_cdev)
		return -ENOTTY;
	if (copy_from_user(&s, arg, sizeof(s)))
		return -EFAULT;
	s.ident = s.control = s.status = 0;
	mutex_lock(&c->scope_lock);
	rc = scope_request(c, file, cmd, &s);
	if (!rc) {
		s.generation = c->scope_generation;
		s.size = c->dma32_db_size;
		s.caps = SCOPE_CAP_STAGED | SCOPE_CAP_RESIDENT;
		s.state = c->scope_state;
		s.mappings = atomic_read(&c->scope_maps);
		if (copy_to_user(arg, &s, sizeof(s))) {
			if (cmd == SR_PREPARE)
				scope_unown(c);
			rc = -EFAULT;
		}
	}
	mutex_unlock(&c->scope_lock);
	return rc;
}

static void scope_vma_open(struct vm_area_struct *vma)
{
	struct xdma_cdev *c = vma->vm_private_data;
	atomic_inc(&c->scope_maps);
}
static void scope_vma_close(struct vm_area_struct *vma)
{
	struct xdma_cdev *c = vma->vm_private_data;
	atomic_dec(&c->scope_maps);
}
static const struct vm_operations_struct scope_vma_ops = {
	.open = scope_vma_open, .close = scope_vma_close,
};
static int scope_map(struct file *file, struct vm_area_struct *vma)
{
	const struct vm_operations_struct *initial_ops = vma->vm_ops;
	void *initial_data = vma->vm_private_data;
	struct xdma_cdev *c = file->private_data;
	int rc = -EINVAL;

	if (c != &c->xpdev->ctrl_cdev)
		return -ENOTTY;
	/* Linux 5.15 vma_init() installs an empty dummy_vm_ops. Never
	 * replace actual callbacks or private state belonging to a mapper. */
	if (initial_data || (initial_ops &&
	    memchr_inv(initial_ops, 0, sizeof(*initial_ops))))
		return -EOPNOTSUPP;
	mutex_lock(&c->scope_lock);
	if (c->scope_owner == file && c->scope_state == SR_PREPARED &&
	    !atomic_read(&c->scope_maps) && (vma->vm_flags & VM_SHARED) &&
	    vma->vm_end - vma->vm_start == c->dma32_db_size) {
		vma->vm_pgoff = 0;
		rc = dma_mmap_coherent(&c->xdev->pdev->dev, vma, c->dma32_db_cpu,
				       c->dma32_db_dma, SCOPE_ALLOC(c->dma32_db_size));
		if (!rc && (vma->vm_ops != initial_ops ||
			    vma->vm_private_data != initial_data))
			rc = -EOPNOTSUPP;
		if (!rc) {
			vma->vm_flags |= VM_DONTCOPY | VM_DONTEXPAND | VM_DONTDUMP;
			vma->vm_private_data = c;
			vma->vm_ops = &scope_vma_ops;
			scope_vma_open(vma);
		}
	}
	mutex_unlock(&c->scope_lock);
	return rc;
}

static int scope_close(struct inode *inode, struct file *file)
{
	struct xdma_cdev *c = file->private_data;

	mutex_lock(&c->scope_lock);
	if (c->scope_owner == file) {
		if (c->scope_state == SR_PREPARED && !atomic_read(&c->scope_maps))
			scope_unown(c);
		else {
			c->scope_state = SR_HOLD;
			c->scope_owner = NULL;
			pr_err("SCOPE HOLD: ownership lost, no automatic cleanup\n");
		}
	}
	mutex_unlock(&c->scope_lock);
	return char_close(inode, file);
}


void scope_destroy_idle(struct xdma_cdev *c)
{
	mutex_lock(&c->scope_lock);
	if (c->scope_transfer && c->scope_state == SR_EMPTY && !atomic_read(&c->scope_maps))
		scope_drop(c);
	else if (c->scope_transfer)
		pr_err("SCOPE: device removed while non-idle, DMA storage quarantined\n");
	mutex_unlock(&c->scope_lock);
}
