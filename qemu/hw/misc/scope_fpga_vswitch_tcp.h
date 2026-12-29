/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef SCOPE_FPGA_VSWITCH_TCP_H
#define SCOPE_FPGA_VSWITCH_TCP_H
#include "hw/misc/scope_fpga_vswitch_rdma.h"

typedef struct ScopeTcp ScopeTcp;
ScopeTcp *scope_tcp_connect(const ScopeRemoteConfig *cfg,
                            struct scope_remote_device_info *info,
                            uint64_t session, uint64_t generation,
                            uint8_t *staging, Error **errp);
bool scope_tcp_submit(ScopeTcp *t, const struct scope_remote_nvme_submit *req,
                      uint64_t id, Error **errp);
bool scope_tcp_poll(ScopeTcp *t, ScopeRemoteEvent *ev, Error **errp);
bool scope_tcp_close(ScopeTcp *t, Error **errp);
void scope_tcp_free(ScopeTcp *t);
#endif
