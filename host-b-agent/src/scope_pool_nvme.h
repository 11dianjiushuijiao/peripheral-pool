/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Shared allocation-scoped Semantic NVMe commands, used by Remote Agent and
 * QEMU Local transport. No controller registers, SQ/CQ or PRP emulation here:
 * those remain in SCOPE Proxy. Include scope_pool_client.h and remote_proto.h
 * before this header. Keep the mirrored copies byte-identical. */
#ifndef SCOPE_POOL_NVME_H
#define SCOPE_POOL_NVME_H
#include <endian.h>
#include <stdio.h>
#include <string.h>

#define SCOPE_POOL_NVME_CAP ((1ULL << 37) | (30ULL << 24) | (1ULL << 16) | 1023ULL)
#define SCOPE_POOL_NVME_VS 0x00010400U
#define POOL_SC_INVALID_OPCODE (0x01U << 1)
#define POOL_SC_INVALID_FIELD  (0x02U << 1)
#define POOL_SC_DATA_XFER      (0x04U << 1)
#define POOL_SC_INTERNAL       (0x06U << 1)
#define POOL_SC_LBA_RANGE      (0x80U << 1)
#define POOL_SC_ACCESS_DENIED  (0x286U << 1)
#define POOL_SC_ABORTED        (0x07U << 1)
#define POOL_SC_WRITE_FAULT    (0x20U << 1)
#define POOL_RW_FUA           (1U << 30)
#define POOL_RW_LIMITED_RETRY (1U << 31)

struct scope_pool_nvme {
    struct scope_pool_client *pool;
    uint32_t namespace_id, staging_size;
    uint32_t feat_irq_coalesce, feat_async_event;
    uint8_t *staging;
    void *opaque;
    int (*transfer)(void *, const struct scope_remote_nvme_submit *, bool);
};

static inline unsigned scope_pool_lba_shift(uint32_t size)
{
    unsigned shift = 0;
    while ((1U << shift) < size) shift++;
    return shift;
}

static bool scope_pool_nvme_feature(struct scope_pool_nvme *s, uint8_t opcode,
                                uint32_t cdw10, uint32_t cdw11,
                                uint32_t *result, uint16_t *status)
{
    uint8_t fid = cdw10 & 0xff;
    uint8_t select = (cdw10 >> 8) & 0x7;

    if (opcode != 0x09 && opcode != 0x0a) {
        return false;
    }
    switch (fid) {
    case 7:
        /* One I/O submission queue and one I/O completion queue. */
        *result = 0;
        break;
    case 8:
        if (opcode == 0x09) {
            s->feat_irq_coalesce = cdw11;
        }
        *result = opcode == 0x0a && select == 1 ? 0 : s->feat_irq_coalesce;
        break;
    case 9:
        /* The mediated endpoint exposes aggregate INTx, not MSI vectors. */
        *result = 0;
        break;
    case 11:
        if (opcode == 0x09) {
            s->feat_async_event = cdw11;
        }
        *result = opcode == 0x0a && select == 1 ? 0 : s->feat_async_event;
        break;
    default:
        return false;
    }
    if (opcode == 0x0a && select > 1) {
        *status = POOL_SC_INVALID_FIELD;
    }
    return true;
}

static uint32_t pool_command_u32(const uint8_t *raw, unsigned offset)
{
    uint32_t value;
    memcpy(&value, raw + offset, sizeof(value));
    return le32toh(value);
}

static void pool_put_u16(uint8_t *out, unsigned offset, uint16_t value)
{
    value = htole16(value);
    memcpy(out + offset, &value, sizeof(value));
}

static void pool_put_u32(uint8_t *out, unsigned offset, uint32_t value)
{
    value = htole32(value);
    memcpy(out + offset, &value, sizeof(value));
}

static void pool_put_u64(uint8_t *out, unsigned offset, uint64_t value)
{
    value = htole64(value);
    memcpy(out + offset, &value, sizeof(value));
}

static bool scope_pool_segments_valid(const struct scope_remote_nvme_submit *req)
{
    uint32_t count = le32toh(req->segment_count), total = le32toh(req->data_len);
    uint64_t sum = 0;
    if (count > SCOPE_REMOTE_MAX_SEGMENTS || total > SCOPE_POOL_MAX_IO ||
        (!total != !count)) return false;
    for (uint32_t i = 0; i < count; i++) {
        uint32_t length = le32toh(req->segments[i].length);
        uint64_t address = le64toh(req->segments[i].guest_pa);
        if (!length || le32toh(req->segments[i].reserved) ||
            address > UINT64_MAX - length) return false;
        sum += length;
        if (sum > total) return false;
    }
    return sum == total;
}

static uint16_t scope_pool_nvme_admin(struct scope_pool_nvme *s,
                               const struct scope_remote_nvme_submit *req,
                               uint32_t *result, uint32_t *transferred)
{
    const uint8_t *raw = req->command;
    uint32_t length = le32toh(req->data_len);
    uint32_t direction = le32toh(req->direction);
    uint32_t nsid = pool_command_u32(raw, 4);
    uint32_t cdw10 = pool_command_u32(raw, 40), cdw11 = pool_command_u32(raw, 44);
    uint16_t status = 0;
    uint8_t *data = s->staging;
    uint8_t opcode = raw[0];

    if (!s->pool->attached || s->pool->uncertain || raw[1] ||
        !scope_pool_segments_valid(req) ||
        (!length && (direction != SCOPE_REMOTE_IO_NONE || le32toh(req->segment_count))) ||
        (length && direction != SCOPE_REMOTE_IO_FROM_DEVICE) ||
        length > SCOPE_POOL_MAX_IO || length > s->staging_size) return POOL_SC_INVALID_FIELD;
    if (opcode == 0x00 || opcode == 0x01 || opcode == 0x04 || opcode == 0x05) {
        uint16_t qid = cdw10 & 0xffff;
        return !length && !nsid && qid == 1 ? 0 : POOL_SC_INVALID_FIELD;
    }
    if (opcode == 0x09 || opcode == 0x0a) {
        if (length || nsid || (cdw10 & 0x80000000U)) return POOL_SC_INVALID_FIELD;
        if (scope_pool_nvme_feature(s, opcode, cdw10, cdw11, result, &status)) return status;
        /* Linux may query the cache and power-management defaults. */
        if (opcode == 0x0a && ((cdw10 >> 8) & 7) <= 1) {
            switch (cdw10 & 0xff) {
            case 0x01: case 0x02: case 0x05: case 0x0a: *result = 0; return 0;
            case 0x04: *result = 350; return 0;
            case 0x06: *result = s->pool->writable; return 0;
            }
        }
        return POOL_SC_INVALID_FIELD;
    }
    if (!length) return POOL_SC_INVALID_FIELD;
    memset(data, 0, length);
    if (opcode == 0x06) {
        if (length != 4096 || (cdw10 & ~0xffU)) return POOL_SC_INVALID_FIELD;
        switch (cdw10 & 0xff) {
        case 0x01: /* Identify Controller; no optional physical admin services. */
            if (nsid) return POOL_SC_INVALID_FIELD;
            pool_put_u16(data, 0, 0x8086); pool_put_u16(data, 2, 0x8086);
            memset(data + 4, ' ', 68);
            memcpy(data + 4, s->pool->credentials.allocation_id,
                   strnlen(s->pool->credentials.allocation_id, 20));
            memcpy(data + 24, "SCOPE Pool Virtual NVMe", sizeof("SCOPE Pool Virtual NVMe") - 1);
            memcpy(data + 64, "POOL0001", 8);
            data[77] = 4; /* MDTS = 16 x 4 KiB. */
            pool_put_u16(data, 78, 1); pool_put_u32(data, 80, SCOPE_POOL_NVME_VS);
            data[111] = 1; /* I/O controller */
            data[258] = 3;
            data[260] = 3; /* One read-only firmware slot, no download support. */
            data[512] = 0x66; data[513] = 0x44;
            pool_put_u16(data, 514, 1024); pool_put_u32(data, 516, s->namespace_id);
            /* VWC.Flush Behavior = 11b: broadcast Flush is supported, but
             * covers only the namespace of this virtual controller/lease. */
            data[525] = (3U << 1) | (s->pool->writable ? 1U : 0U);
            snprintf((char *)data + 768, 256, "nqn.2026-01.org.scope:pool:%s",
                     s->pool->credentials.allocation_id);
            break;
        case 0x00: /* Namespace: never expose the pool's backing capacity/base. */
            if (nsid != s->namespace_id) return POOL_SC_INVALID_FIELD;
            pool_put_u64(data, 0, s->pool->block_count);
            pool_put_u64(data, 8, s->pool->block_count);
            pool_put_u64(data, 16, s->pool->block_count);
            data[99] = s->pool->writable ? 0 : 1;
            data[130] = scope_pool_lba_shift(s->pool->block_size);
            break;
        case 0x02: /* Active namespace list, one virtual namespace. */
            if (nsid < s->namespace_id) pool_put_u32(data, 0, s->namespace_id);
            break;
        case 0x03: /* Namespace identification descriptor: UUID, stable per lease. */
            if (nsid != s->namespace_id) return POOL_SC_INVALID_FIELD;
            data[0] = 3; data[1] = 16;
            for (unsigned i = 0; i < 16; i++) {
                data[4 + i] = s->pool->credentials.allocation_id[i % strlen(s->pool->credentials.allocation_id)];
            }
            break;
        case 0x06: /* I/O Command Set specific Identify Controller, CSI=NVM. */
            if (cdw11 || pool_command_u32(raw, 48) ||
                pool_command_u32(raw, 52) || pool_command_u32(raw, 56) ||
                pool_command_u32(raw, 60)) return POOL_SC_INVALID_FIELD;
            /* Only CSI=0 and UUID index=0 are supported. NSID is unused for
             * this controller query. The zeroed 4096-byte NVM structure has
             * VSL/WZSL/WUSL/DMRL/DMRSL/DMSL=0: no extra limits or optional
             * services are advertised. ONCS remains zero in the common
             * Identify Controller; in particular WZSL=0 with ONCS.WZ=0
             * means Write Zeroes is unsupported. MDTS still bounds normal
             * Read/Write. Never copy physical SSD capabilities into a lease.
             */
            break;
        default: return POOL_SC_INVALID_FIELD;
        }
    } else if (opcode == 0x02) {
        uint8_t lid = cdw10 & 0xff;
        uint64_t numd = ((uint64_t)(cdw11 & 0xffff) << 16) | (cdw10 >> 16);
        if ((lid != 1 && lid != 2 && lid != 3) ||
            ((numd + 1) * 4 != length) || pool_command_u32(raw, 48) || pool_command_u32(raw, 52) ||
            (nsid && nsid != UINT32_MAX && nsid != s->namespace_id)) return POOL_SC_INVALID_FIELD;
        if (lid == 2 && length >= 3) pool_put_u16(data, 1, 300); /* synthetic SMART temperature */
        if (lid == 3 && length >= 16) { data[0] = 1; memcpy(data + 8, "POOL0001", 8); }
    } else {
        return POOL_SC_INVALID_OPCODE;
    }
    if ((s->transfer && s->transfer(s->opaque, req, true))) {
        s->pool->uncertain = true;
        return POOL_SC_DATA_XFER;
    }
    *transferred = length;
    return 0;
}

static uint16_t scope_pool_nvme_error(const struct scope_pool_client *pool)
{
    if (!strcmp(pool->error_code, "RANGE")) return POOL_SC_LBA_RANGE;
    if (!strcmp(pool->error_code, "DENIED")) return POOL_SC_ACCESS_DENIED;
    if (!strcmp(pool->error_code, "READ_ONLY")) return POOL_SC_WRITE_FAULT;
    if (!strcmp(pool->error_code, "CLOSED")) return POOL_SC_ABORTED;
    if (!strcmp(pool->error_code, "INVALID") || !strcmp(pool->error_code, "TOO_LARGE")) return POOL_SC_INVALID_FIELD;
    return POOL_SC_INTERNAL;
}

static uint16_t scope_pool_nvme_io(struct scope_pool_nvme *s,
                            const struct scope_remote_nvme_submit *req,
                            uint32_t *transferred)
{
    const uint8_t *raw = req->command;
    uint32_t nsid = pool_command_u32(raw, 4), direction = le32toh(req->direction);
    uint32_t length = le32toh(req->data_len), cdw12 = pool_command_u32(raw, 48);
    uint32_t blocks = (cdw12 & 0xffff) + 1;
    uint64_t slba;
    int ret;

    if (!s->pool->attached || s->pool->uncertain || raw[1] ||
        !scope_pool_segments_valid(req) || pool_command_u32(raw, 16) || pool_command_u32(raw, 20) ||
        (nsid != s->namespace_id &&
         !(raw[0] == 0x00 && nsid == UINT32_MAX))) return POOL_SC_INVALID_FIELD;
    if (raw[0] == 0x00) {
        if (direction != SCOPE_REMOTE_IO_NONE || length || le32toh(req->segment_count)) return POOL_SC_INVALID_FIELD;
        if (!s->pool->writable) return 0; /* This virtual namespace cannot have dirty writes. */
        ret = scope_pool_flush(s->pool);
        return ret ? scope_pool_nvme_error(s->pool) : 0;
    }
    if (raw[0] != 0x01 && raw[0] != 0x02) return POOL_SC_INVALID_OPCODE;
    memcpy(&slba, raw + 40, sizeof(slba)); slba = le64toh(slba);
    /* LR is a recovery-policy hint, not an invalid request. These backends
     * do not retry media errors, and the RPC layer never replays an I/O with
     * an unknown result. Keep rejecting unsupported PI/directive fields. */
    if ((cdw12 & ~(0xffffU | POOL_RW_FUA | POOL_RW_LIMITED_RETRY)) ||
        (uint64_t)blocks * s->pool->block_size != length || !length ||
        length > SCOPE_POOL_MAX_IO || length > s->staging_size ||
        le32toh(req->segment_count) > SCOPE_REMOTE_MAX_SEGMENTS) return POOL_SC_INVALID_FIELD;
    if (blocks > s->pool->block_count || slba > s->pool->block_count - blocks) return POOL_SC_LBA_RANGE;
    if (raw[0] == 0x01) {
        if (!s->pool->writable) return POOL_SC_WRITE_FAULT;
        if (direction != SCOPE_REMOTE_IO_TO_DEVICE) return POOL_SC_INVALID_FIELD;
        if ((s->transfer && s->transfer(s->opaque, req, false))) {
            s->pool->uncertain = true;
            return POOL_SC_DATA_XFER;
        }
        ret = scope_pool_write(s->pool, slba, blocks, s->staging, length, cdw12 & POOL_RW_FUA);
    } else {
        if (direction != SCOPE_REMOTE_IO_FROM_DEVICE) return POOL_SC_INVALID_FIELD;
        /* File-backed READ FUA conservatively commits prior writes before
         * reading. Read-only leases cannot have dirty writes of their own.
         * A failed barrier must not publish data or report success. */
        if ((cdw12 & POOL_RW_FUA) && s->pool->writable &&
            scope_pool_flush(s->pool)) return scope_pool_nvme_error(s->pool);
        ret = scope_pool_read(s->pool, slba, blocks, s->staging, length);
        if (!ret && (s->transfer && s->transfer(s->opaque, req, true))) {
            s->pool->uncertain = true;
            return POOL_SC_DATA_XFER;
        }
    }
    if (ret) return scope_pool_nvme_error(s->pool);
    *transferred = length;
    return 0;
}

static inline uint16_t scope_pool_nvme_execute(struct scope_pool_nvme *s,
    const struct scope_remote_nvme_submit *req, uint32_t *result,
    uint32_t *transferred)
{
    *result = 0;
    *transferred = 0;
    return le32toh(req->qid) == 0 ?
        scope_pool_nvme_admin(s, req, result, transferred) :
        scope_pool_nvme_io(s, req, transferred);
}
#endif
