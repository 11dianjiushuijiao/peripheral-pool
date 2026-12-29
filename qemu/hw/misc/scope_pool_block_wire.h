/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Block protocol v1. Not NVMe-oF or the legacy SCOPE NVMe/RDMA protocol.
 * Header and byte payload are transport independent. Stage 2 uses Unix
 * streams as a test substitute for RDMA; no RNIC is accessed. */
#ifndef IOPOOL_BLOCK_WIRE_H
#define IOPOOL_BLOCK_WIRE_H
#include <stdint.h>
#include <stddef.h>
#include <string.h>

#define IOPB_HEADER 32U
#define IOPB_META_MAX 8192U
#define IOPB_DATA_MAX 65536U
#define IOPB_FRAME_MAX (IOPB_HEADER + IOPB_META_MAX + IOPB_DATA_MAX)
#define IOPB_MAGIC UINT32_C(0x42504f49)
#define IOPB_VERSION 1U
#define IOPB_RESPONSE 1U
enum iopb_operation { IOPB_BIND = 1, IOPB_READ, IOPB_WRITE, IOPB_FLUSH, IOPB_CLOSE };

static inline uint64_t iopb_load(const uint8_t *p, unsigned size)
{
    uint64_t value = 0;
    for (unsigned i = 0; i < size; i++) value |= (uint64_t)p[i] << (8 * i);
    return value;
}
static inline void iopb_store(uint8_t *p, uint64_t value, unsigned size)
{
    for (unsigned i = 0; i < size; i++) p[i] = value >> (8 * i);
}
static inline void iopb_header(uint8_t *p, uint16_t op, uint32_t status,
                               uint32_t flags, uint64_t request,
                               uint32_t metadata, uint32_t data)
{
    iopb_store(p, IOPB_MAGIC, 4); iopb_store(p + 4, IOPB_VERSION, 2);
    iopb_store(p + 6, op, 2); iopb_store(p + 8, status, 4);
    iopb_store(p + 12, flags, 4); iopb_store(p + 16, request, 8);
    iopb_store(p + 24, metadata, 4); iopb_store(p + 28, data, 4);
}
static inline int iopb_validate(const uint8_t *p, size_t length, int response)
{
    if (length < IOPB_HEADER || iopb_load(p, 4) != IOPB_MAGIC ||
        iopb_load(p + 4, 2) != IOPB_VERSION ||
        iopb_load(p + 6, 2) < IOPB_BIND || iopb_load(p + 6, 2) > IOPB_CLOSE ||
        iopb_load(p + 12, 4) != (response ? IOPB_RESPONSE : 0) ||
        !iopb_load(p + 16, 8) || iopb_load(p + 24, 4) > IOPB_META_MAX ||
        !iopb_load(p + 24, 4) || iopb_load(p + 28, 4) > IOPB_DATA_MAX ||
        iopb_load(p + 8, 4) > (response ? 1U : 0U)) return -1;
    return 0;
}
#endif
