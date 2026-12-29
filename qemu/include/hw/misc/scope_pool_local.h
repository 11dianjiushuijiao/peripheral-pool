/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef HW_MISC_SCOPE_POOL_LOCAL_H
#define HW_MISC_SCOPE_POOL_LOCAL_H

#include "hw/misc/scope_fpga_vswitch_rdma.h"

typedef struct ScopePoolLocal ScopePoolLocal;

#ifdef CONFIG_SCOPE_POOL
ScopePoolLocal *scope_pool_local_connect(const char *socket_path,
    const struct scope_remote_pool_open *credentials, uint32_t timeout_ms,
    struct scope_remote_device_info *info, Error **errp);
ScopePoolLocal *scope_pool_block_sim_connect(const char *socket_path,
    const struct scope_remote_pool_open *credentials, uint32_t timeout_ms,
    struct scope_remote_device_info *info, Error **errp);
ScopePoolLocal *scope_pool_unix_connect(const char *socket_path,
    const struct scope_remote_pool_open *credentials, uint32_t timeout_ms,
    struct scope_remote_device_info *info, Error **errp);
bool scope_pool_local_submit(ScopePoolLocal *local,
    const struct scope_remote_nvme_submit *submit, uint64_t request_id,
    Error **errp);
bool scope_pool_local_poll(ScopePoolLocal *local, ScopeRemoteEvent *event,
    Error **errp);
void *scope_pool_local_data(ScopePoolLocal *local);
uint32_t scope_pool_local_timeout_ms(ScopePoolLocal *local);
/* Stops admission and joins the bounded-RPC worker before freeing staging.
 * clean is allowed only after the Proxy has drained requests and guest DMA. */
bool scope_pool_local_close(ScopePoolLocal *local, bool clean, Error **errp);
#else
static inline ScopePoolLocal *scope_pool_local_connect(const char *socket_path,
    const struct scope_remote_pool_open *credentials, uint32_t timeout_ms,
    struct scope_remote_device_info *info, Error **errp)
{
    error_setg(errp, "local-pool requires json-c development files at QEMU configure time");
    return NULL;
}
static inline ScopePoolLocal *scope_pool_block_sim_connect(const char *socket_path,
    const struct scope_remote_pool_open *credentials, uint32_t timeout_ms,
    struct scope_remote_device_info *info, Error **errp)
{
    return scope_pool_local_connect(socket_path, credentials, timeout_ms, info, errp);
}
static inline ScopePoolLocal *scope_pool_unix_connect(const char *socket_path,
    const struct scope_remote_pool_open *credentials, uint32_t timeout_ms,
    struct scope_remote_device_info *info, Error **errp)
{
    return scope_pool_local_connect(socket_path, credentials, timeout_ms, info, errp);
}
static inline bool scope_pool_local_submit(ScopePoolLocal *local,
    const struct scope_remote_nvme_submit *submit, uint64_t request_id, Error **errp)
{
    return false;
}
static inline bool scope_pool_local_poll(ScopePoolLocal *local,
    ScopeRemoteEvent *event, Error **errp)
{
    return false;
}
static inline void *scope_pool_local_data(ScopePoolLocal *local) { return NULL; }
static inline uint32_t scope_pool_local_timeout_ms(ScopePoolLocal *local) { return 0; }
static inline bool scope_pool_local_close(ScopePoolLocal *local, bool clean, Error **errp)
{
    return false;
}
#endif

#if defined(CONFIG_SCOPE_POOL) && defined(CONFIG_RDMA)
ScopePoolLocal *scope_pool_rdma_connect(const char *address, uint16_t port, const char *source,
    const struct scope_remote_pool_open *credentials, uint32_t timeout_ms,
    struct scope_remote_device_info *info, Error **errp);
#else
static inline ScopePoolLocal *scope_pool_rdma_connect(const char *address, uint16_t port,
    const char *source, const struct scope_remote_pool_open *credentials, uint32_t timeout_ms,
    struct scope_remote_device_info *info, Error **errp)
{
    error_setg(errp, "pool-rdma requires json-c and RDMA support at QEMU configure time");
    return NULL;
}
#endif
#endif
