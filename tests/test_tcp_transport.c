// SPDX-License-Identifier: GPL-2.0-or-later
/* Link the exact transport objects built for qemu-p5, including public dispatch. */
#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "hw/misc/scope_fpga_vswitch_rdma.h"
#include <sys/socket.h>
#include <signal.h>

#define SLOT SCOPE_REMOTE_TCP_MAX_IO
#define WINDOW SCOPE_REMOTE_TCP_WINDOW
static ScopeRemoteState *client;
static struct scope_remote_device_info info;
static uint8_t *staging;
static uint64_t next_id = 100;
static int disk;
static bool inject;
static unsigned tx_calls, rx_calls;

ssize_t __real_sendmsg(int, const struct msghdr *, int);
ssize_t __real_recvmsg(int, struct msghdr *, int);
static ssize_t limited(int fd, const struct msghdr *src, int flags, bool tx)
{
    struct msghdr msg = *src;
    struct iovec v[SCOPE_REMOTE_MAX_SEGMENTS + 1];
    unsigned n = tx ? ++tx_calls : ++rx_calls;
    if (n % 11 < 2) {
        errno = n % 11 ? EINTR : EAGAIN;
        return -1;
    }
    size_t budget = n == 2 ? 13 : 7993;
    for (size_t i = 0; i < src->msg_iovlen; ++i) {
        v[i] = src->msg_iov[i];
        if (v[i].iov_len >= budget) {
            v[i].iov_len = budget;
            msg.msg_iovlen = i + 1;
            break;
        }
        budget -= v[i].iov_len;
    }
    msg.msg_iov = v;
    return tx ? __real_sendmsg(fd, &msg, flags) : __real_recvmsg(fd, &msg, flags);
}
ssize_t __wrap_sendmsg(int fd, const struct msghdr *msg, int flags)
{
    return inject ? limited(fd, msg, flags, true) : __real_sendmsg(fd, msg, flags);
}
ssize_t __wrap_recvmsg(int fd, struct msghdr *msg, int flags)
{
    return inject ? limited(fd, msg, flags, false) : __real_recvmsg(fd, msg, flags);
}

static void start(const char *port)
{
    ScopeRemoteConfig cfg = {
        .use_tcp = true, .host = "127.0.0.1", .service = port,
        .device_id = "nvme0", .namespace_id = 1,
        .memory_mode = SCOPE_REMOTE_MEMORY_HOST_STAGING,
        .device_type = SCOPE_REMOTE_DEVICE_NVME,
    };
    client = scope_remote_connect(&cfg, &info, &error_abort);
    assert(client && scope_remote_session_id(client) && scope_remote_generation(client));
    assert(scope_remote_payload_size(client) == WINDOW);
    staging = scope_remote_staging_data(client);
    assert((uintptr_t)staging == scope_remote_payload_base(client));
    assert(info.max_inflight == 8 && info.max_transfer_bytes == SLOT);
    assert(info.nvme_vs == 0x00010200 && info.lba_shift == 9);
    assert(info.namespace_blocks == 32768 && info.class_code == 0x010802);
}

static void finish(void)
{
    assert(scope_remote_close_gracefully(client, &error_abort));
    scope_remote_disconnect(client);
}

static void segments(struct scope_remote_nvme_submit *r, unsigned slot,
                     unsigned n, bool split)
{
    uint8_t *base = staging + SLOT * slot;
    r->data_len = n;
    if (!n) {
        return;
    }
    r->segment_count = split ? 3 : 1;
    for (unsigned i = 0; i < r->segment_count; i++) {
        unsigned off[] = {0, 3 * n / 4, n / 4};
        unsigned len[] = {n / 4, n / 4, n / 2};
        r->segments[i].guest_pa = (uintptr_t)(base + off[i]);
        r->segments[i].length = split ? len[i] : n;
    }
}

static struct scope_remote_nvme_submit io(unsigned opcode, unsigned slot,
                                         uint64_t lba, unsigned bytes, bool split)
{
    struct scope_remote_nvme_submit r = {.qid = 1};
    r.command[0] = opcode;
    stl_le_p(r.command + 4, 1);
    if (bytes) {
        stq_le_p(r.command + 40, lba);
        stl_le_p(r.command + 48, bytes / 512 - 1);
        r.direction = opcode == 1 ? SCOPE_REMOTE_IO_TO_DEVICE : SCOPE_REMOTE_IO_FROM_DEVICE;
    }
    segments(&r, slot, bytes, split);
    return r;
}

static uint64_t issue(struct scope_remote_nvme_submit r)
{
    uint64_t id = ++next_id;
    stw_le_p(r.command + 2, id);
    assert(scope_remote_submit_nvme(client, &r, id, &error_abort));
    return id;
}

static ScopeRemoteEvent wait_event(bool fail)
{
    int64_t end = g_get_monotonic_time() + 7000000;
    ScopeRemoteEvent ev;
    Error *err = NULL;
    while (!scope_remote_poll(client, &ev, &err)) {
        assert(!err && g_get_monotonic_time() < end);
        g_usleep(25);
    }
    if (fail) {
        assert(err && ev.type == SCOPE_REMOTE_EVENT_FAILED);
        error_free(err);
    } else {
        assert(!err && ev.type == SCOPE_REMOTE_EVENT_NVME_COMPLETE &&
               ev.request_id == ev.u.nvme.cid && !ev.status);
    }
    return ev;
}

static uint32_t sync_cmd(struct scope_remote_nvme_submit r, unsigned status)
{
    uint64_t id = issue(r);
    ScopeRemoteEvent ev = wait_event(false);
    assert(ev.request_id == id && ev.u.nvme.sq_id == r.qid);
    assert(ev.u.nvme.status == status);
    assert(ev.u.nvme.transferred == (status ? 0 : r.data_len));
    return ev.u.nvme.result;
}

static void admin(void)
{
    struct scope_remote_nvme_submit r = {.direction = SCOPE_REMOTE_IO_FROM_DEVICE};
    r.command[0] = 6;
    segments(&r, 0, 4096, false);
    r.command[40] = 1;
    sync_cmd(r, 0);
    assert(ldl_le_p(staging + 80) == info.nvme_vs && staging[77] == 7 &&
           ldl_le_p(staging + 516) == 1 && !memcmp(staging + 4, "nvme0", 5));
    r.command[40] = 0;
    r.command[4] = 1;
    sync_cmd(r, 0);
    assert(ldq_le_p(staging) == info.namespace_blocks && staging[130] == 9);
    r.command[4] = 0;
    r.command[40] = 2;
    sync_cmd(r, 0);
    assert(ldl_le_p(staging) == 1 && !ldl_le_p(staging + 4));
    memset(&r, 0, sizeof(r));
    r.command[0] = 9;
    r.command[40] = 7;
    assert(sync_cmd(r, 0) == 0);
    r.command[40] = 8;
    r.command[44] = 17;
    sync_cmd(r, 0);
    r.command[0] = 10;
    assert(sync_cmd(r, 0) == 17);
    puts("PASS HELLO OPEN Identify 1/0/2 VS=0x00010200 32768x512 features");
}

static void pattern(uint8_t *p, unsigned n, unsigned seed)
{
    for (unsigned i = 0; i < n; ++i) {
        seed = 1664525U * seed + 1013904223U;
        p[i] = seed >> 24;
    }
}

static void verify(uint8_t *got, unsigned n, uint64_t lba, unsigned seed)
{
    g_autofree uint8_t *expected = g_malloc(n);
    g_autofree uint8_t *actual = NULL;
    assert(posix_memalign((void **)&actual, 4096, n) == 0);
    pattern(expected, n, seed);
    assert(pread(disk, actual, n, lba * 512) == n);
    assert(!memcmp(expected, got, n) && !memcmp(expected, actual, n));
    g_autofree char *a = g_compute_checksum_for_data(G_CHECKSUM_SHA256, expected, n);
    g_autofree char *b = g_compute_checksum_for_data(G_CHECKSUM_SHA256, got, n);
    g_autofree char *c = g_compute_checksum_for_data(G_CHECKSUM_SHA256, actual, n);
    assert(!strcmp(a, b) && !strcmp(a, c));
    printf("PASS %u bytes LBA=%" PRIu64 " memory=read=disk sha256=%s\n", n, lba, a);
}

static void roundtrip(unsigned n, uint64_t lba)
{
    pattern(staging, n, n);
    sync_cmd(io(1, 0, lba, n, false), 0);
    sync_cmd(io(0, 0, 0, 0, false), 0);
    memset(staging, 0, n);
    sync_cmd(io(2, 0, lba, n, false), 0);
    verify(staging, n, lba, n);
}

static void mixed(bool reverse)
{
    const unsigned n = SLOT / 2;
    uint64_t first = next_id + 1;
    for (unsigned i = 0; i < 8; ++i) {
        bool write = i & 1;
        uint8_t *v = staging + i * SLOT;
        if (write) {
            pattern(v, n, 800 + i);
        } else {
            memset(v, 0xcc, n);
        }
        issue(io(write ? 1 : 2, i, 8192 + i * 512, n, true));
    }
    Error *err = NULL;
    struct scope_remote_nvme_submit extra = io(2, 0, 0, 4096, false);
    assert(!scope_remote_submit_nvme(client, &extra, 999, &err) && err);
    error_free(err);
    unsigned mask = 0;
    printf("completion order:");
    for (unsigned j = 0; j < 8; ++j) {
        ScopeRemoteEvent ev = wait_event(false);
        unsigned i = ev.request_id - first;
        assert(i < 8 && !(mask & (1U << i)) && !ev.u.nvme.status &&
               ev.u.nvme.transferred == n);
        assert(!reverse || i == 7 - j);
        mask |= 1U << i;
        printf(" %u", i);
    }
    assert(mask == 255);
    puts("");
    for (unsigned i = 0; i < 8; i++) {
        uint8_t *v = staging + i * SLOT;
        g_autofree uint8_t *wire = g_malloc(n);
        if (!(i & 1)) {
            memcpy(wire, v, n / 4);
            memcpy(wire + n / 4, v + 3 * n / 4, n / 4);
            memcpy(wire + n / 2, v + n / 4, n / 2);
            g_autofree uint8_t *expected = g_malloc(n);
            pattern(expected, n, 700 + i);
            assert(!memcmp(wire, expected, n));
        } else {
            g_autofree uint8_t *direct = NULL;
            assert(!posix_memalign((void **)&direct, 4096, n));
            assert(pread(disk, direct, n, (8192 + i * 512) * 512) == n);
            pattern(wire, n, 800 + i);
            assert(!memcmp(direct, wire, n / 4));
            assert(!memcmp(direct + n / 4, wire + 3 * n / 4, n / 4));
            assert(!memcmp(direct + n / 2, wire + n / 4, n / 2));
        }
    }
    puts("PASS depth=8 mixed non-contiguous segments and backpressure");
}

int main(int argc, char **argv)
{
    assert(argc == 4);
    alarm(40);
    setbuf(stdout, NULL);
    struct stat st;
    disk = open(argv[2], O_DIRECT | O_RDONLY);
    assert(disk >= 0 && !fstat(disk, &st) && S_ISREG(st.st_mode));
    start(argv[1]);
    if (!strcmp(argv[3], "normal")) {
        admin();
        struct scope_remote_nvme_submit bad = io(2, 0, 0, 4096, false);
        bad.segments[0].guest_pa = (uintptr_t)staging + WINDOW - 1;
        Error *err = NULL;
        assert(!scope_remote_submit_nvme(client, &bad, 500, &err) && err);
        error_free(err);
        puts("PASS staging overrun rejected");
        roundtrip(512, 1);
        for (unsigned n = 4096; n <= 262144; n *= 4) {
            roundtrip(n, n / 128);
        }
        roundtrip(SLOT, 4096);
        sync_cmd(io(2, 0, info.namespace_blocks - 1, 4096, false), 0x100);
        sync_cmd(io(1, 0, UINT64_MAX, 4096, false), 0x100);
        puts("PASS crossing end and overflowing SLBA rejected");
        for (unsigned i = 0; i < 8; i += 2) {
            pattern(staging, SLOT / 2, 700 + i);
            sync_cmd(io(1, 0, 8192 + i * 512, SLOT / 2, false), 0);
        }
        mixed(false);
        pattern(staging, 4096, 42);
        sync_cmd(io(1, 0, 16384, 4096, false), 0);
        finish();
        puts("PASS client 1 CLOSE acknowledged");
        start(argv[1]);
        sync_cmd(io(2, 0, 16384, 4096, false), 0);
        verify(staging, 4096, 16384, 42);
        for (unsigned i = 0; i < 8; i++) {
            issue(io(2, i, 0, SLOT, false));
        }
        scope_remote_disconnect(client);
        puts("PASS client 2 reconnect then abort with reads in flight");
        start(argv[1]);
        roundtrip(4096, 20480);
        puts("PASS client 3 reconnect");
    } else if (!strcmp(argv[3], "check-data")) {
        sync_cmd(io(2, 0, 16384, 4096, false), 0);
        verify(staging, 4096, 16384, 42);
        puts("PASS incomplete write discarded after EOF");
    } else if (!strcmp(argv[3], "ro")) {
        memset(staging, 0xab, 4096);
        sync_cmd(io(1, 0, 16384, 4096, false), 0x40);
        sync_cmd(io(2, 0, 16384, 4096, false), 0);
        verify(staging, 4096, 16384, 42);
        puts("PASS read-only denied write, old data intact");
    } else if (!strcmp(argv[3], "reverse")) {
        inject = true;
        mixed(true);
        assert(tx_calls > 11 && rx_calls > 11);
        printf("PASS short send/recv EINTR EAGAIN calls=%u/%u\n", tx_calls, rx_calls);
    } else {
        if (!strcmp(argv[3], "partial-write")) {
            memset(staging, 0xbc, 4096);
            issue(io(1, 0, 16384, 4096, false));
        } else {
            issue(io(2, 0, 0, 4096, false));
        }
        wait_event(true);
        scope_remote_disconnect(client);
        printf("PASS %s completion -> FAILED\n", argv[3]);
        close(disk);
        return 0;
    }
    finish();
    close(disk);
    return 0;
}
