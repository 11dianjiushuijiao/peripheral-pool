// SPDX-License-Identifier: GPL-2.0-or-later
/* Destructive only in the dedicated test image, within [1024,1296) MiB. */
#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "hw/misc/scope_fpga_vswitch_rdma.h"

#define MIB (1U << 20)
#define BASE (1024ULL * MIB)
#define SLOT SCOPE_REMOTE_TCP_MAX_IO
#define BEGIN (BASE + 16 * MIB)
#define SPAN (256 * MIB)
static ScopeRemoteState *c;
static uint8_t *buf;
static uint64_t serial = 100, ids[8];
static unsigned lengths[8];

static uint64_t now(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC_RAW, &t);
    return t.tv_sec * 1000000000ULL + t.tv_nsec;
}

static void submit(unsigned slot, unsigned op, uint64_t offset, unsigned n)
{
    bool admin = op == 6;
    struct scope_remote_nvme_submit r = { .qid = !admin, .data_len = n };
    assert(slot < 8 && !ids[slot] && n <= SLOT);
    r.command[0] = op;
    stw_le_p(r.command + 2, slot);
    if (admin) {
        r.command[40] = offset;
        r.command[4] = offset == 0;
    } else {
        assert(op <= 2);
        r.command[4] = 1;
        if (op) {
            assert(n && !(n % 512) && !(offset % 512) &&
                   offset >= BASE && offset <= BEGIN + SPAN - n);
            stq_le_p(r.command + 40, offset / 512);
            stl_le_p(r.command + 48, n / 512 - 1);
        }
    }
    if (n) {
        r.direction = op == 1 ? SCOPE_REMOTE_IO_TO_DEVICE : SCOPE_REMOTE_IO_FROM_DEVICE;
        r.segment_count = 1;
        r.segments[0].guest_pa = (uintptr_t)(buf + slot * SLOT);
        r.segments[0].length = n;
    }
    lengths[slot] = n;
    ids[slot] = ++serial;
    assert(scope_remote_submit_nvme(c, &r, serial, &error_abort));
}

static unsigned complete(void)
{
    ScopeRemoteEvent e;
    while (!scope_remote_poll(c, &e, &error_abort)) {
        /* Match the busy polling path without a sleep between completions. */
    }
    unsigned i = e.u.nvme.cid;
    if (e.type != SCOPE_REMOTE_EVENT_NVME_COMPLETE || e.status || e.u.nvme.status) {
        fprintf(stderr, "request=%" PRIu64 " event=%d transport=%d nvme=%x\n",
                e.request_id, e.type, e.status, e.u.nvme.status);
        exit(1);
    }
    assert(i < 8 && ids[i] == e.request_id && lengths[i] == e.u.nvme.transferred);
    ids[i] = 0;
    return i;
}

static void sync_io(unsigned op, uint64_t off, unsigned len)
{
    submit(0, op, off, len);
    assert(complete() == 0);
}

static void start(void)
{
    ScopeRemoteConfig cfg = {
        .use_tcp = true, .host = "10.30.19.2", .service = "7472",
        .device_id = "nvme0", .namespace_id = 1,
        .memory_mode = SCOPE_REMOTE_MEMORY_HOST_STAGING,
        .device_type = SCOPE_REMOTE_DEVICE_NVME,
    };
    struct scope_remote_device_info info;
    c = scope_remote_connect(&cfg, &info, &error_abort);
    memset(ids, 0, sizeof(ids));
    buf = scope_remote_staging_data(c);
    assert(buf && scope_remote_payload_size(c) == 8 * SLOT);
    assert(info.namespace_blocks == 209715200 && info.nvme_vs == 0x10200 &&
           info.lba_shift == 9 && info.max_transfer_bytes == SLOT && info.max_inflight == 8);
    sync_io(6, 1, 4096);
    assert((uint32_t)ldl_le_p(buf + 80) == info.nvme_vs && !memcmp(buf + 4, "nvme0", 5));
    sync_io(6, 0, 4096);
    assert(ldq_le_p(buf) == info.namespace_blocks && buf[130] == 9);
    sync_io(6, 2, 4096);
    assert(ldl_le_p(buf) == 1 && !ldl_le_p(buf + 4));
    fprintf(stderr, "HELLO OPEN Identify 1/0/2 blocks=209715200 VS=00010200 session=%" PRIu64 "\n",
            scope_remote_session_id(c));
}

static void finish(void)
{
    assert(scope_remote_close_gracefully(c, &error_abort));
    scope_remote_disconnect(c);
}

static void pattern(uint8_t *dst, size_t n, uint32_t seed)
{
    for (size_t j = 0; j < n; j++) {
        seed ^= seed << 13;
        seed ^= seed >> 17;
        seed ^= seed << 5;
        dst[j] = seed;
    }
}

static void verify(void)
{
    unsigned sizes[] = {512, 4096, 16384, 65536, 262144};
    for (unsigned i = 0; i < G_N_ELEMENTS(sizes); i++) {
        unsigned n = sizes[i];
        uint64_t off = BASE + (i ? i * MIB : 512);
        fprintf(stderr, "write flush read offset=%" PRIu64 " size=%u\n", off, n);
        pattern(buf, n, 100 + i);
        assert(fwrite(buf, 1, n, stdout) == n);
        sync_io(1, off, n);
        sync_io(0, 0, 0);
        memset(buf, 0, n);
        sync_io(2, off, n);
        assert(fwrite(buf, 1, n, stdout) == n);
    }
    finish();
    start();
    sync_io(2, BASE + 512, 512);
    pattern(buf + SLOT, 512, 100);
    assert(!memcmp(buf, buf + SLOT, 512));
    fprintf(stderr, "CLOSE reconnect OK\n");
    const unsigned n = 256 * 1024;
    const uint64_t off = BASE + 8 * MIB;
    for (unsigned i = 0; i < 8; i += 2) {
        pattern(buf, n, i + 1);
        sync_io(1, off + i * n, n);
    }
    for (unsigned i = 0; i < 8; i++) {
        pattern(buf + i * SLOT, n, i & 1 ? i + 1 : 99);
        submit(i, i & 1 ? 1 : 2, off + i * n, n);
    }
    fprintf(stderr, "mixed completion order");
    for (unsigned i = 0; i < 8; i++) {
        fprintf(stderr, " %u", complete());
    }
    fprintf(stderr, "\n");
    for (unsigned i = 0; i < 8; i++) {
        pattern(buf + i * SLOT + n, n, i + 1);
        assert(fwrite(buf + i * SLOT + n, 1, n, stdout) == n);
        assert(fwrite(buf + i * SLOT, 1, n, stdout) == n);
    }
    sync_io(0, 0, 0);
    for (unsigned i = 0; i < 8; i++) {
        submit(i, 2, off + i * n, n);
    }
    scope_remote_disconnect(c);
    start();
    for (unsigned i = 0; i < 8; i++) {
        sync_io(2, off + i * n, n);
        pattern(buf + SLOT, n, i + 1);
        assert(!memcmp(buf, buf + SLOT, n));
    }
    fprintf(stderr, "abort with 8 outstanding, reconnect and verify all OK\n");
}

static int compare(const void *a, const void *b)
{
    uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
    return (x > y) - (x < y);
}

static void run(unsigned n, unsigned q, bool random_io, bool write, unsigned ms)
{
    unsigned count = 0, sent = 0, active = 0, slot = 0;
    uint64_t times[8], sum = 0;
    uint32_t state = 1234567;
    const unsigned blocks = SPAN / n;
    g_autofree uint64_t *lat = g_new(uint64_t, 2000000);
    uint64_t begin = now(), stop = begin + ms * 1000000ULL, end = begin;
    do {
        while (active < q && now() < stop) {
            if (ids[slot]) {
                slot = (slot + 1) % q;
                continue;
            }
            state = state * 1664525u + 1013904223u;
            unsigned index = random_io ? (uint64_t)state * blocks >> 32 : sent % blocks;
            times[slot] = now();
            submit(slot, write ? 1 : 2, BEGIN + index * n, n);
            sent++;
            active++;
        }
        if (!active) {
            break;
        }
        slot = complete();
        end = now();
        assert(count < 2000000);
        sum += lat[count++] = end - times[slot];
        active--;
    } while (active || end < stop);
    assert(count && count == sent);
    double sec = (end - begin) / 1e9;
    if (write) {
        sync_io(0, 0, 0);
    }
    if (ms >= 1000) {
        qsort(lat, count, sizeof(*lat), compare);
        printf("%u,%s%s,%u,%u,%.6f,%.3f,%.2f,%.2f,%.2f,%.2f\n",
               n / 1024, random_io ? "rand" : "seq", write ? "write" : "read",
               q, count, sec, count * (double)n / MIB / sec, count / sec,
               sum / (1000.0 * count), lat[(count - 1) / 2] / 1e3,
               lat[(99ULL * count - 1) / 100] / 1e3);
        fflush(stdout);
    }
}

int main(int argc, char **argv)
{
    if (argc != 2 || (strcmp(argv[1], "verify") && strcmp(argv[1], "bench"))) {
        return 2;
    }
    start();
    if (!strcmp(argv[1], "verify")) {
        verify();
    } else {
        pattern(buf, SLOT * 8, 234567);
        for (unsigned off = 0; off < SPAN; off += SLOT) {
            sync_io(1, BEGIN + off, SLOT);
        }
        sync_io(0, 0, 0);
        puts("KiB,op,Q,count,seconds,MiB_s,IOPS,mean_us,p50_us,p99_us");
        for (unsigned n = 4096; n <= 262144; n *= 4) {
            for (unsigned mode = 0; mode < 4; mode++) {
                for (unsigned q = 1; q <= 8; q *= 8) {
                    run(n, q, mode & 2, mode & 1, 300);
                    run(n, q, mode & 2, mode & 1, 2000);
                }
            }
        }
    }
    finish();
    return 0;
}
