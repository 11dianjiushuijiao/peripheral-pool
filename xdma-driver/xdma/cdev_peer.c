// SPDX-License-Identifier: GPL-2.0
#include <linux/dma-buf.h>
#include <linux/fs.h>
#include <linux/fdtable.h>
#include <linux/miscdevice.h>
#include <linux/module.h>
#include <linux/pci-p2pdma.h>
#include <linux/scatterlist.h>
#include <linux/slab.h>
#include <linux/uaccess.h>

#include "xdma_mod.h"
#include "cdev_peer.h"
#include "xdma_peer_uapi.h"

static int peer_bar = 2;
module_param(peer_bar, int, 0444);
MODULE_PARM_DESC(peer_bar, "BAR containing the coherent alias window");

static unsigned long long peer_bar_offset = 0x180000000ULL;
module_param(peer_bar_offset, ullong, 0444);
MODULE_PARM_DESC(peer_bar_offset, "coherent alias offset within peer BAR");

static unsigned long long peer_size = 0x80000000ULL;
module_param(peer_size, ullong, 0444);
MODULE_PARM_DESC(peer_size, "coherent alias export size");

static unsigned long long peer_guest_iova = 0x80000000ULL;
module_param(peer_guest_iova, ullong, 0444);
MODULE_PARM_DESC(peer_guest_iova, "RDMA IOVA corresponding to alias byte zero");

struct xdma_peer_dev {
	struct xdma_pci_dev *xpdev;
	struct pci_dev *pdev;
	struct miscdevice misc;
	struct mutex lock;
	struct dma_buf *dmabuf;
	struct scatterlist *sgl;
	unsigned int nents;
	u64 generation;
	bool removed;
	char name[32];
};

struct xdma_peer_attachment {
	struct sg_table sgt;
	int mapped_nents;
};

static int xdma_peer_attach(struct dma_buf *dmabuf,
			    struct dma_buf_attachment *attach)
{
	struct xdma_peer_dev *peer = dmabuf->priv;
	int distance;

	if (peer->removed)
		return -ENODEV;
	distance = pci_p2pdma_distance(peer->pdev, attach->dev, true);
	if (distance < 0)
		return -EREMOTEIO;
	return 0;
}

static struct sg_table *xdma_peer_map(struct dma_buf_attachment *attach,
				      enum dma_data_direction dir)
{
	struct xdma_peer_dev *peer = attach->dmabuf->priv;
	struct xdma_peer_attachment *map;
	struct scatterlist *src, *dst;
	int i;

	map = kzalloc(sizeof(*map), GFP_KERNEL);
	if (!map)
		return ERR_PTR(-ENOMEM);
	if (sg_alloc_table(&map->sgt, peer->nents, GFP_KERNEL)) {
		kfree(map);
		return ERR_PTR(-ENOMEM);
	}
	dst = map->sgt.sgl;
	for_each_sg(peer->sgl, src, peer->nents, i) {
		sg_set_page(dst, sg_page(src), src->length, src->offset);
		dst = sg_next(dst);
	}
	map->mapped_nents = pci_p2pdma_map_sg(attach->dev, map->sgt.sgl,
					       peer->nents, dir);
	if (map->mapped_nents <= 0) {
		sg_free_table(&map->sgt);
		kfree(map);
		return ERR_PTR(-EREMOTEIO);
	}
	map->sgt.nents = map->mapped_nents;
	attach->priv = map;
	return &map->sgt;
}

static void xdma_peer_unmap(struct dma_buf_attachment *attach,
			    struct sg_table *sgt,
			    enum dma_data_direction dir)
{
	struct xdma_peer_attachment *map = attach->priv;

	if (!map)
		return;
	pci_p2pdma_unmap_sg(attach->dev, sgt->sgl, map->mapped_nents, dir);
	sg_free_table(sgt);
	attach->priv = NULL;
	kfree(map);
}

static void xdma_peer_release(struct dma_buf *dmabuf)
{
	struct xdma_peer_dev *peer = dmabuf->priv;

	if (peer->sgl) {
		pci_p2pmem_free_sgl(peer->pdev, peer->sgl);
		peer->sgl = NULL;
		peer->nents = 0;
	}
	if (peer->removed) {
		pci_dev_put(peer->pdev);
		kfree(peer);
	}
}

static const struct dma_buf_ops xdma_peer_dmabuf_ops = {
	.attach = xdma_peer_attach,
	.map_dma_buf = xdma_peer_map,
	.unmap_dma_buf = xdma_peer_unmap,
	.release = xdma_peer_release,
};

static int xdma_peer_export_locked(struct xdma_peer_dev *peer)
{
	DEFINE_DMA_BUF_EXPORT_INFO(exp_info);

	if (peer->dmabuf)
		return 0;
	peer->sgl = pci_p2pmem_alloc_sgl(peer->pdev, &peer->nents,
					  (u32)peer_size);
	if (!peer->sgl)
		return -ENOMEM;
	exp_info.ops = &xdma_peer_dmabuf_ops;
	exp_info.size = peer_size;
	exp_info.flags = O_RDWR;
	exp_info.priv = peer;
	exp_info.exp_name = "xdma-coherent-alias";
	peer->dmabuf = dma_buf_export(&exp_info);
	if (IS_ERR(peer->dmabuf)) {
		int ret = PTR_ERR(peer->dmabuf);

		peer->dmabuf = NULL;
		pci_p2pmem_free_sgl(peer->pdev, peer->sgl);
		peer->sgl = NULL;
		peer->nents = 0;
		return ret;
	}
	return 0;
}

static long xdma_peer_ioctl(struct file *file, unsigned int cmd,
			    unsigned long arg)
{
	struct miscdevice *misc = file->private_data;
	struct xdma_peer_dev *peer = container_of(misc, struct xdma_peer_dev,
						   misc);
	struct xdma_peer_export req;
	int fd;
	int ret;

	if (cmd != XDMA_PEER_IOC_EXPORT)
		return -ENOTTY;
	if (copy_from_user(&req, (void __user *)arg, sizeof(req)))
		return -EFAULT;
	if (req.abi_version != XDMA_PEER_ABI_VERSION || req.reserved ||
	    req.flags & ~(XDMA_PEER_F_READ | XDMA_PEER_F_WRITE) ||
	    req.bar_offset != peer_bar_offset || req.length != peer_size ||
	    req.guest_iova != peer_guest_iova)
		return -EINVAL;

	mutex_lock(&peer->lock);
	ret = xdma_peer_export_locked(peer);
	if (ret)
		goto out_unlock;
	get_dma_buf(peer->dmabuf);
	fd = dma_buf_fd(peer->dmabuf, O_CLOEXEC | O_RDWR);
	if (fd < 0) {
		dma_buf_put(peer->dmabuf);
		ret = fd;
		goto out_unlock;
	}
	req.dmabuf_fd = fd;
	req.generation = peer->generation;
	if (copy_to_user((void __user *)arg, &req, sizeof(req))) {
		close_fd(fd);
		ret = -EFAULT;
		goto out_unlock;
	}
	ret = 0;

out_unlock:
	mutex_unlock(&peer->lock);
	return ret;
}

static const struct file_operations xdma_peer_fops = {
	.owner = THIS_MODULE,
	.unlocked_ioctl = xdma_peer_ioctl,
#ifdef CONFIG_COMPAT
	.compat_ioctl = xdma_peer_ioctl,
#endif
	.llseek = no_llseek,
};

int xpdev_create_peer(struct xdma_pci_dev *xpdev)
{
	struct xdma_peer_dev *peer;
	resource_size_t bar_len;
	int ret;

	if (!IS_ENABLED(CONFIG_PCI_P2PDMA)) {
		pr_warn("xdma: peer export disabled: CONFIG_PCI_P2PDMA=n\n");
		return 0;
	}
	if (peer_bar < 0 || peer_bar >= PCI_STD_NUM_BARS ||
	    peer_size > U32_MAX || !peer_size ||
	    peer_bar_offset > U64_MAX - peer_size)
		return -EINVAL;
	bar_len = pci_resource_len(xpdev->pdev, peer_bar);
	if (!(pci_resource_flags(xpdev->pdev, peer_bar) & IORESOURCE_MEM) ||
	    peer_bar_offset + peer_size > bar_len)
		return -ERANGE;

	ret = pci_p2pdma_add_resource(xpdev->pdev, peer_bar, peer_size,
				       peer_bar_offset);
	if (ret)
		return ret;
	peer = kzalloc(sizeof(*peer), GFP_KERNEL);
	if (!peer)
		return -ENOMEM;
	peer->xpdev = xpdev;
	peer->pdev = pci_dev_get(xpdev->pdev);
	peer->generation = ktime_get_ns();
	if (!peer->generation)
		peer->generation = 1;
	mutex_init(&peer->lock);
	snprintf(peer->name, sizeof(peer->name), "xdma%d_peer",
		 xpdev->xdev->idx);
	peer->misc.minor = MISC_DYNAMIC_MINOR;
	peer->misc.name = peer->name;
	peer->misc.fops = &xdma_peer_fops;
	peer->misc.parent = &xpdev->pdev->dev;
	ret = misc_register(&peer->misc);
	if (ret) {
		pci_dev_put(peer->pdev);
		kfree(peer);
		return ret;
	}
	pci_p2pmem_publish(xpdev->pdev, false);
	xpdev->peer_dev = peer;
	pr_info("xdma: %s BAR%d offset=0x%llx size=0x%llx guest_iova=0x%llx\n",
		 peer->name, peer_bar, peer_bar_offset, peer_size,
		 peer_guest_iova);
	return 0;
}

void xpdev_destroy_peer(struct xdma_pci_dev *xpdev)
{
	struct xdma_peer_dev *peer = xpdev->peer_dev;
	struct dma_buf *dmabuf;

	if (!peer)
		return;
	xpdev->peer_dev = NULL;
	misc_deregister(&peer->misc);
	mutex_lock(&peer->lock);
	peer->removed = true;
	peer->xpdev = NULL;
	dmabuf = peer->dmabuf;
	peer->dmabuf = NULL;
	mutex_unlock(&peer->lock);
	if (dmabuf) {
		/* dma-buf release owns peer and pdev lifetime from here. */
		dma_buf_put(dmabuf);
		return;
	}
	pci_dev_put(peer->pdev);
	kfree(peer);
}
