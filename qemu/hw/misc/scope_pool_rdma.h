#ifndef SCOPE_POOL_RDMA_H
#define SCOPE_POOL_RDMA_H

int iopool_rdma_exchange(const char *ip, unsigned port, const char *source,
                        const uint8_t *request, size_t request_size, uint8_t *reply,
                        size_t capacity, unsigned timeout_ms);

#endif
