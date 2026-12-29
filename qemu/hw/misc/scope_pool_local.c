/* SPDX-License-Identifier: GPL-2.0-or-later */
#include "qemu/osdep.h"
#include "qemu/thread.h"
#include "qapi/error.h"
#include "hw/misc/scope_pool_local.h"
#include "scope_pool_client.h"
#include "scope_pool_nvme.h"
#ifdef CONFIG_RDMA
#include "scope_pool_rdma.h"
#endif

/* One credit per Backend: main thread owns guest memory and staging access;
 * worker owns all RPC and NVMe command execution. A done result retains its
 * credit until poll consumes it. No socket syscall runs in the queue loop. */
struct ScopePoolLocal {
    QemuMutex lock;
    QemuCond changed;
    QemuThread worker;
    char *endpoint;
    char *rdma_source;
    uint16_t rdma_port;
    struct scope_pool_credentials credentials;
    struct scope_pool_client client;
    struct scope_pool_nvme nvme;
    uint32_t timeout_ms;
    bool initialized, attached, stop, clean, closed_cleanly, block_sim, persistent;
    bool pending, running, done, fatal, failure_reported;
    struct scope_remote_nvme_submit command;
    ScopeRemoteEvent completion;
    uint8_t staging[SCOPE_POOL_MAX_IO];
};

#ifdef CONFIG_RDMA
static int scope_pool_rdma_exchange(void *opaque, const uint8_t *request, size_t request_size,
                                    uint8_t *reply, size_t capacity, uint32_t timeout_ms)
{
    ScopePoolLocal *local = opaque;

    return iopool_rdma_exchange(local->endpoint, local->rdma_port, local->rdma_source,
                               request, request_size, reply, capacity, timeout_ms);
}
#endif

static void *scope_pool_local_worker(void *opaque)
{
    ScopePoolLocal *local = opaque;
    g_autofree char *operation = g_uuid_string_random();
    bool attached;
#ifdef CONFIG_RDMA
    if (local->rdma_source) {
        attached = !scope_pool_attach_block_exchange(&local->client, &local->credentials,
                   operation, local->timeout_ms, scope_pool_rdma_exchange, local);
    } else
#endif
    {
        attached = !(local->persistent ? scope_pool_attach_unix :
                     local->block_sim ? scope_pool_attach_block_sim : scope_pool_attach_timeout)(
                    &local->client, local->endpoint,
                    &local->credentials, operation, local->timeout_ms);
    }

    qemu_mutex_lock(&local->lock);
    local->attached = attached;
    local->initialized = true;
    local->nvme = (struct scope_pool_nvme) {
        .pool = &local->client, .namespace_id = 1,
        .staging_size = sizeof(local->staging), .staging = local->staging,
    };
    qemu_cond_broadcast(&local->changed);
    while (attached && !local->stop) {
        struct scope_remote_nvme_submit command;
        uint32_t result, transferred;
        uint16_t status;
        while (!local->pending && !local->stop) {
            qemu_cond_wait(&local->changed, &local->lock);
        }
        if (local->stop) {
            break;
        }
        command = local->command;
        local->pending = false;
        local->running = true;
        qemu_mutex_unlock(&local->lock);
        status = scope_pool_nvme_execute(&local->nvme, &command, &result,
                                         &transferred);
        qemu_mutex_lock(&local->lock);
        local->running = false;
        local->completion.type = SCOPE_REMOTE_EVENT_NVME_COMPLETE;
        local->completion.status = SCOPE_REMOTE_STATUS_OK;
        local->completion.u.nvme = (struct scope_remote_nvme_complete) {
            .sq_id = le32toh(command.qid),
            .cid = pool_command_u32(command.command, 0) >> 16,
            .status = status, .result = result, .transferred = transferred,
        };
        local->done = true;
        local->fatal = local->client.uncertain;
        qemu_cond_broadcast(&local->changed);
    }
    /* Guest payload publication happens in the main thread. Only its explicit
     * drained close can authorize detach. Disconnect/timeout alone never can. */
    bool clean = local->clean && !local->pending && !local->running &&
                 !local->done && !local->fatal && attached;
    qemu_mutex_unlock(&local->lock);
    /* Release has already closed Session admission, so do not submit another
     * Session I/O here. NVMe SHN uses the tracked Flush command; Agent Release
     * owns the final flush/clear/flush after this hold is returned. */
    if (local->client.attached) {
        if (scope_pool_detach(&local->client, clean)) {
            clean = false;
        }
    }
    qemu_mutex_lock(&local->lock);
    local->closed_cleanly = clean && !local->client.attached;
    qemu_mutex_unlock(&local->lock);
    return NULL;
}

static ScopePoolLocal *scope_pool_connect(const char *endpoint, uint16_t rdma_port,
    const char *rdma_source,
    const struct scope_remote_pool_open *open, uint32_t timeout_ms,
    struct scope_remote_device_info *info, bool block_sim, bool persistent, Error **errp)
{
    struct stat status;
    ScopePoolLocal *local;
    if (!open || !endpoint || timeout_ms < 10 || timeout_ms > 5000) {
        error_setg(errp, "pool transport requires a Session and timeout 10..5000 ms");
        return NULL;
    }
    if (!rdma_source && (endpoint[0] != '/' || strlen(endpoint) >= 108 ||
        lstat(endpoint, &status) || !S_ISSOCK(status.st_mode) || status.st_uid != getuid())) {
        error_setg(errp, "local-pool requires an owned Unix socket on this Host and timeout 10..5000 ms");
        return NULL;
    }
    local = g_new0(ScopePoolLocal, 1);
    local->endpoint = g_strdup(endpoint);
    local->rdma_source = g_strdup(rdma_source);
    local->rdma_port = rdma_port;
    local->timeout_ms = timeout_ms;
    local->block_sim = block_sim;
    local->persistent = persistent;
#define COPY(name) memcpy(local->credentials.name, open->name, sizeof(open->name))
    COPY(consumer_id); COPY(allocation_id); COPY(session_id); COPY(epoch); COPY(session_token);
#undef COPY
    qemu_mutex_init(&local->lock);
    qemu_cond_init(&local->changed);
    qemu_thread_create(&local->worker, "scope-pool", scope_pool_local_worker,
                       local, QEMU_THREAD_JOINABLE);
    qemu_mutex_lock(&local->lock);
    while (!local->initialized) {
        qemu_cond_wait(&local->changed, &local->lock);
    }
    bool attached = local->attached;
    qemu_mutex_unlock(&local->lock);
    if (!attached) {
        error_setg(errp, "%s Session attachment rejected or unconfirmed (%s)",
                   rdma_source ? "pool-rdma" : "local-pool", local->client.error_code);
        scope_pool_local_close(local, false, NULL);
        return NULL;
    }
    memset(info, 0, sizeof(*info));
    info->vendor_id = 0x8086;
    info->device_id = 0x5845;
    info->class_code = 0x010802;
    info->bar0_size = 0x4000;
    info->nvme_cap = SCOPE_POOL_NVME_CAP;
    info->nvme_vs = SCOPE_POOL_NVME_VS;
    info->controller_page_size = 4096;
    info->lba_shift = scope_pool_lba_shift(local->client.block_size);
    info->namespace_blocks = local->client.block_count;
    info->max_transfer_bytes = SCOPE_POOL_MAX_IO;
    info->max_inflight = 1;
    return local;
}

ScopePoolLocal *scope_pool_local_connect(const char *socket_path,
    const struct scope_remote_pool_open *open, uint32_t timeout_ms,
    struct scope_remote_device_info *info, Error **errp)
{
    return scope_pool_connect(socket_path, 0, NULL, open, timeout_ms, info, false, false, errp);
}

ScopePoolLocal *scope_pool_block_sim_connect(const char *socket_path,
    const struct scope_remote_pool_open *open, uint32_t timeout_ms,
    struct scope_remote_device_info *info, Error **errp)
{
    return scope_pool_connect(socket_path, 0, NULL, open, timeout_ms, info, true, false, errp);
}

ScopePoolLocal *scope_pool_unix_connect(const char *socket_path,
    const struct scope_remote_pool_open *open, uint32_t timeout_ms,
    struct scope_remote_device_info *info, Error **errp)
{
    return scope_pool_connect(socket_path, 0, NULL, open, timeout_ms, info, false, true, errp);
}

#ifdef CONFIG_RDMA
ScopePoolLocal *scope_pool_rdma_connect(const char *address, uint16_t port, const char *source,
    const struct scope_remote_pool_open *open, uint32_t timeout_ms,
    struct scope_remote_device_info *info, Error **errp)
{
    if (!port || !source) {
        error_setg(errp, "pool-rdma requires a port and source IPv4");
        return NULL;
    }
    return scope_pool_connect(address, port, source, open, timeout_ms, info, false, false, errp);
}
#endif

bool scope_pool_local_submit(ScopePoolLocal *local,
    const struct scope_remote_nvme_submit *submit, uint64_t request_id, Error **errp)
{
    bool accepted;
    qemu_mutex_lock(&local->lock);
    accepted = !local->stop && !local->fatal && !local->pending &&
               !local->running && !local->done;
    if (accepted) {
        local->command = *submit;
        local->command.qid = htole32(submit->qid);
        local->command.direction = htole32(submit->direction);
        local->command.data_len = htole32(submit->data_len);
        local->command.segment_count = htole32(submit->segment_count);
        for (unsigned int i = 0; i < submit->segment_count && i < SCOPE_REMOTE_MAX_SEGMENTS; i++) {
            local->command.segments[i].guest_pa = htole64(submit->segments[i].guest_pa);
            local->command.segments[i].length = htole32(submit->segments[i].length);
            local->command.segments[i].reserved = 0;
        }
        local->completion = (ScopeRemoteEvent) { .request_id = request_id };
        local->pending = true;
        qemu_cond_signal(&local->changed);
    }
    qemu_mutex_unlock(&local->lock);
    if (!accepted) {
        error_setg(errp, "local-pool request credit unavailable or backend failed");
    }
    return accepted;
}

bool scope_pool_local_poll(ScopePoolLocal *local, ScopeRemoteEvent *event, Error **errp)
{
    bool ready = false;
    qemu_mutex_lock(&local->lock);
    if (local->done) {
        *event = local->completion;
        local->done = false;
        ready = true;
    } else if (local->fatal && !local->failure_reported) {
        *event = (ScopeRemoteEvent) { .type = SCOPE_REMOTE_EVENT_FAILED };
        local->failure_reported = true;
        ready = true;
    }
    qemu_mutex_unlock(&local->lock);
    return ready;
}

void *scope_pool_local_data(ScopePoolLocal *local)
{
    return local->staging;
}

uint32_t scope_pool_local_timeout_ms(ScopePoolLocal *local)
{
    return local->timeout_ms * 3;
}

bool scope_pool_local_close(ScopePoolLocal *local, bool clean, Error **errp)
{
    bool success;
    if (!local) {
        return true;
    }
    qemu_mutex_lock(&local->lock);
    local->stop = true;
    local->clean = clean;
    qemu_cond_broadcast(&local->changed);
    qemu_mutex_unlock(&local->lock);
    qemu_thread_join(&local->worker);
    success = local->closed_cleanly;
    qemu_cond_destroy(&local->changed);
    qemu_mutex_destroy(&local->lock);
    g_free(local->endpoint);
    g_free(local->rdma_source);
    g_free(local);
    if (clean && !success) {
        error_setg(errp, "local-pool clean detach unconfirmed; resource remains held");
    }
    return success;
}
