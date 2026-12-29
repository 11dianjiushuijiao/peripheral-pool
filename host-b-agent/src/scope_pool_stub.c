#include <errno.h>
#include "scope_pool_client.h"

int scope_pool_attach(struct scope_pool_client *c, const char *e,
                      const struct scope_pool_credentials *cr, const char *op)
{ (void)c; (void)e; (void)cr; (void)op; errno = ENOTSUP; return -1; }
int scope_pool_read(struct scope_pool_client *c, uint64_t lba, uint32_t blks,
                    void *data, uint32_t len)
{ (void)c; (void)lba; (void)blks; (void)data; (void)len; errno = ENOTSUP; return -1; }
int scope_pool_write(struct scope_pool_client *c, uint64_t lba, uint32_t blks,
                     const void *data, uint32_t len, bool fua)
{ (void)c; (void)lba; (void)blks; (void)data; (void)len; (void)fua; errno = ENOTSUP; return -1; }
int scope_pool_flush(struct scope_pool_client *c)
{ (void)c; errno = ENOTSUP; return -1; }
int scope_pool_detach(struct scope_pool_client *c, bool clean)
{ (void)c; (void)clean; errno = ENOTSUP; return -1; }
