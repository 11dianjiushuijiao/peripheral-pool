/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef SCOPE_POOL_CLIENT_H
#define SCOPE_POOL_CLIENT_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define SCOPE_POOL_ID_SIZE 129U
#define SCOPE_POOL_MAX_IO (64U * 1024U)

struct scope_pool_credentials {
    char consumer_id[SCOPE_POOL_ID_SIZE];
    char allocation_id[SCOPE_POOL_ID_SIZE];
    char session_id[SCOPE_POOL_ID_SIZE];
    char epoch[SCOPE_POOL_ID_SIZE];
    char session_token[SCOPE_POOL_ID_SIZE];
};

typedef int (*scope_pool_exchange_fn)(void *opaque, const uint8_t *request, size_t request_size,
                                      uint8_t *reply, size_t capacity, uint32_t timeout_ms);

struct scope_pool_client {
    char endpoint[108];
    struct scope_pool_credentials credentials;
    char binding_id[SCOPE_POOL_ID_SIZE];
    char resource_id[SCOPE_POOL_ID_SIZE];
    uint64_t block_count;
    uint32_t block_size;
    bool writable;
    bool attached;
    bool uncertain;
    uint64_t request_sequence;
    uint64_t wire_sequence;
    bool block_wire;
    bool persistent_requested, persistent_active, io_started;
    int persistent_fd;
    scope_pool_exchange_fn exchange;
    void *exchange_opaque;
    uint32_t timeout_ms;
    char error_code[32];
};

/* One RPC per connection. Never retries an I/O whose outcome may be unknown. */
int scope_pool_attach(struct scope_pool_client *client, const char *endpoint,
                      const struct scope_pool_credentials *credentials,
                      const char *operation_id);
int scope_pool_attach_timeout(struct scope_pool_client *client, const char *endpoint,
                      const struct scope_pool_credentials *credentials,
                      const char *operation_id, uint32_t timeout_ms);
/* Explicit software transport, not RDMA; NVMe semantics stay in the Proxy. */
int scope_pool_attach_block_sim(struct scope_pool_client *client, const char *endpoint,
                      const struct scope_pool_credentials *credentials,
                      const char *operation_id, uint32_t timeout_ms);
/* New contexts must be zero-initialized. A poisoned/attached context cannot
 * be reattached. Capability fallback occurs only before ordinary I/O. */
int scope_pool_attach_unix(struct scope_pool_client *client, const char *endpoint,
                      const struct scope_pool_credentials *credentials,
                      const char *operation_id, uint32_t timeout_ms);
void scope_pool_transport_close(struct scope_pool_client *client);
int scope_pool_attach_block_exchange(struct scope_pool_client *client,
                      const struct scope_pool_credentials *credentials,
                      const char *operation_id, uint32_t timeout_ms,
                      scope_pool_exchange_fn exchange, void *opaque);
int scope_pool_read(struct scope_pool_client *client, uint64_t lba,
                    uint32_t blocks, void *data, uint32_t length);
int scope_pool_write(struct scope_pool_client *client, uint64_t lba,
                     uint32_t blocks, const void *data, uint32_t length, bool fua);
int scope_pool_flush(struct scope_pool_client *client);
/* clean is forced false following a transport/protocol/unknown-result failure. */
int scope_pool_detach(struct scope_pool_client *client, bool clean);

#endif
