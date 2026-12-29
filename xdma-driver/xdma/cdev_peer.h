/* SPDX-License-Identifier: GPL-2.0 */
#ifndef XDMA_CDEV_PEER_H
#define XDMA_CDEV_PEER_H

struct xdma_pci_dev;

int xpdev_create_peer(struct xdma_pci_dev *xpdev);
void xpdev_destroy_peer(struct xdma_pci_dev *xpdev);

#endif
