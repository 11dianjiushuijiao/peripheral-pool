/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Extracted production file-admission/queue/reset helpers, fake transport only.
 * This does not emulate RDMA ordering, FPGA coherence or an NVMe device. */
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <endian.h>
#include <fcntl.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include "hw/misc/scope_remote_proto.h"

#define SCOPE_POOL_SESSION_MAX (16U * 1024U)
#define SCOPE_MAX_NVME_QUEUES 4U
#define SCOPE_REMOTE_MAX_INFLIGHT 4U
#define g_malloc malloc
#define g_free free
#define NVME_CC_EN(cc) ((cc) & 1U)
#define NVME_CC_SHN(cc) (((cc) >> 14) & 3U)
#define NVME_CSTS_SHST_COMPLETE (2U << 2)
#define NVME_CSTS_SHST_PROGRESS (1U << 2)
#define NVME_CMD_FLUSH 0
#define SCOPE_BACKEND_NVME 0
#define SCOPE_BACKEND_IXGBE 2
#define SCOPE_TRANSPORT_LOCAL_P2P 0
#define SCOPE_TRANSPORT_REMOTE_RDMA 1
#define SCOPE_TRANSPORT_LOCAL_POOL 2
#define SCOPE_TRANSPORT_POOL_RDMA 3
#define SCOPE_REMOTE_MEMORY_PEER_DMABUF 0
#define SCOPE_REMOTE_MEMORY_HOST_STAGING 1
#define cpu_to_le32 htole32
#define le16_to_cpu le16toh
#define le32_to_cpu le32toh
#define le64_to_cpu le64toh
#define g_get_monotonic_time() INT64_C(100)
#define qemu_log_mask(...) ((void)0)
typedef struct Error { char message[256]; } Error;

static void error_setg(Error **errp, const char *format, ...)
{
    va_list ap;
    assert(errp && !*errp);
    *errp = calloc(1, sizeof(**errp));
    va_start(ap, format);
    vsnprintf((*errp)->message, sizeof((*errp)->message), format, ap);
    va_end(ap);
}
#define error_setg_errno(errp, err, ...) error_setg(errp, __VA_ARGS__)

typedef enum ScopeSqeReadStatus {
    SCOPE_SQE_READ_ERR, SCOPE_SQE_READ_WAIT, SCOPE_SQE_READ_OK
} ScopeSqeReadStatus;
typedef struct ScopeSqState {
    bool valid, remote_target_valid;
    uint16_t depth, last_guest_tail, remote_target_tail;
} ScopeSqState;
typedef struct ScopeRemoteRequest {
    bool valid, internal_shutdown;
    uint64_t request_id;
    uint16_t qid, cid;
    uint8_t opcode;
    int64_t submitted_us;
} ScopeRemoteRequest;
typedef struct ScopeRemoteEvent {
    unsigned int type;
    int status;
    union { struct scope_remote_nvme_complete nvme; } u;
} ScopeRemoteEvent;
#define SCOPE_REMOTE_EVENT_NVME_COMPLETE 1
typedef struct NvmeCmd {
    uint8_t opcode, flags;
    uint16_t cid;
    uint32_t nsid;
    uint8_t remainder[56];
} NvmeCmd;
typedef struct ScopeRemoteState {
    uint64_t session_id, generation;
    uint16_t protocol_minor;
} ScopeRemoteState;
typedef struct ScopeBackend {
    bool is_remote, remote_failed_state;
    int type, transport, remote_memory_mode;
    bool remote_nvme_shadow_queue;
    bool pool_shutdown_pending, pool_shutdown_complete;
    unsigned int remote_failed, remote_inflight;
    unsigned int remote_max_inflight;
    uint32_t remote_namespace_id;
    uint64_t remote_next_request_id;
    uint32_t guest_cc;
    struct scope_remote_pool_open *pool_open;
    void *remote;
    void *local_pool;
    ScopeSqState sq[SCOPE_MAX_NVME_QUEUES];
    struct { bool valid; } pending_sq_db;
    ScopeRemoteRequest remote_req[SCOPE_REMOTE_MAX_INFLIGHT];
} ScopeBackend;
typedef struct ScopeProxyState { ScopeBackend *active; } ScopeProxyState;

static bool credit, cq_room, drain_error;
static unsigned int submitted, disconnects, resets, irq_updates, cases;
static unsigned int clean_closes;
static bool clean_close_ok = true;
static bool submit_ok = true;
static unsigned int shutdown_flushes;
#define error_get_pretty(err) ((err)->message)
#define error_free free

static bool scope_backend_has_transport(const ScopeBackend *be)
{
    return be->is_remote;
}

static ScopeSqeReadStatus scope_process_remote_sq_entries(
    ScopeProxyState *s, ScopeSqState *sq, uint16_t tail, bool stable_seed)
{
    (void)s;
    (void)stable_seed;
    if (drain_error) {
        return SCOPE_SQE_READ_ERR;
    }
    if (sq->last_guest_tail == tail) {
        return SCOPE_SQE_READ_OK;
    }
    if (!credit || !cq_room) {
        return SCOPE_SQE_READ_WAIT;
    }
    sq->last_guest_tail = (sq->last_guest_tail + 1U) % sq->depth;
    submitted++;
    credit = false; /* max_inflight=1: one completion returns one credit */
    return sq->last_guest_tail == tail ? SCOPE_SQE_READ_OK : SCOPE_SQE_READ_WAIT;
}

static void scope_remote_disconnect(void *remote)
{
    if (remote) {
        disconnects++;
    }
}

static bool scope_remote_close_gracefully(void *remote, Error **errp)
{
    assert(remote);
    clean_closes++;
    if (!clean_close_ok) {
        error_setg(errp, "injected CLOSE failure");
    }
    return clean_close_ok;
}

static bool scope_remote_submit_nvme(void *remote,
                                     const struct scope_remote_nvme_submit *submit,
                                     uint64_t request_id, Error **errp)
{
    uint32_t nsid;
    assert(remote && request_id);
    assert(submit->command[0] == NVME_CMD_FLUSH && submit->qid == 1);
    assert(submit->data_len == 0 && submit->segment_count == 0);
    memcpy(&nsid, submit->command + 4, sizeof(nsid));
    assert(le32toh(nsid) == 1);
    shutdown_flushes++;
    if (!submit_ok) {
        error_setg(errp, "injected submit failure");
    }
    return submit_ok;
}

static void scope_nvme_transport_disconnect(ScopeBackend *be)
{
    scope_remote_disconnect(be->remote);
    be->remote = NULL;
}
#define scope_nvme_transport_submit(be, ...) scope_remote_submit_nvme((be)->remote, __VA_ARGS__)
static bool scope_pool_local_close(void *local, bool clean, Error **errp)
{
    (void)local; (void)clean; (void)errp;
    return true;
}

static void scope_reset_all_queue_state(ScopeProxyState *s)
{
    memset(s->active->sq, 0, sizeof(s->active->sq));
    resets++;
}

static void scope_update_virtual_intx(ScopeProxyState *s)
{
    (void)s;
    irq_updates++;
}

static unsigned int content_opens;
static bool pretend_block_device;

static int watched_open(const char *path, int flags)
{
    if (!(flags & O_PATH)) {
        content_opens++;
    }
    return open(path, flags);
}

static int watched_fstat(int fd, struct stat *st)
{
    int result = fstat(fd, st);
    if (!result && pretend_block_device) {
        /* Use an ordinary private file, pretending only its metadata denotes
         * a block device. No device node is ever opened by this test. */
        st->st_mode = S_IFBLK | 0600;
        st->st_size = 4096;
    }
    return result;
}

#define open watched_open
#define fstat watched_fstat
#include "scope-pool.inc"
#undef fstat
#undef open

static void expect_file(const char *path, bool allowed, unsigned int expected_opens)
{
    Error *error = NULL;
    content_opens = 0;
    char *data = scope_pool_read_session_file(path, &error);
    cases++;
    assert((data != NULL) == allowed);
    assert((error == NULL) == allowed);
    assert(content_opens == expected_opens);
    free(data);
    free(error);
}

static void test_file_admission(void)
{
    char directory[] = "/tmp/scope-pool-unit-XXXXXX";
    char path[256], link[256], fifo[256];
    const char json[] = "{\"session_id\":\"test\"}";
    assert(mkdtemp(directory));
    snprintf(path, sizeof(path), "%s/session.json", directory);
    snprintf(link, sizeof(link), "%s/link", directory);
    snprintf(fifo, sizeof(fifo), "%s/fifo", directory);
    int fd = open(path, O_CREAT | O_EXCL | O_WRONLY, 0600);
    assert(fd >= 0);
    assert(write(fd, json, sizeof(json) - 1) == sizeof(json) - 1);
    expect_file(path, true, 1);
    pretend_block_device = true;
    expect_file(path, false, 0);
    pretend_block_device = false;
    assert(chmod(path, 0640) == 0);
    expect_file(path, false, 0);
    assert(chmod(path, 0400) == 0);
    expect_file(path, false, 0);
    assert(chmod(path, 0600) == 0);
    assert(symlink(path, link) == 0);
    expect_file(link, false, 0);
    expect_file(directory, false, 0);
    assert(mkfifo(fifo, 0600) == 0);
    expect_file(fifo, false, 0); /* Never reopen a non-regular inode. */
    assert(ftruncate(fd, 0) == 0);
    expect_file(path, false, 0);
    assert(ftruncate(fd, SCOPE_POOL_SESSION_MAX + 1) == 0);
    expect_file(path, false, 0);
    assert(ftruncate(fd, 4) == 0);
    assert(pwrite(fd, "a\0bc", 4, 0) == 4);
    expect_file(path, false, 1); /* Admitted file; reject embedded NUL after read. */
    assert(close(fd) == 0);
    assert(unlink(path) == 0);
    expect_file(path, false, 0);
    assert(unlink(link) == 0);
    assert(unlink(fifo) == 0);
    assert(rmdir(directory) == 0);
}

static void initialize(ScopeBackend *be)
{
    memset(be, 0, sizeof(*be));
    be->is_remote = true;
    be->remote_max_inflight = 1;
    be->remote_namespace_id = 1;
    be->sq[1].valid = true;
    be->sq[1].depth = 8;
    credit = cq_room = true;
    drain_error = false;
    submitted = disconnects = resets = irq_updates = clean_closes = 0;
    clean_close_ok = true;
    submit_ok = true;
    shutdown_flushes = 0;
}

static void test_batched_semantic_tail(void)
{
    ScopeBackend be;
    ScopeProxyState s = { .active = &be };
    initialize(&be);
    ScopeSqState *sq = &be.sq[1];
    assert(scope_remote_drain_target(&s, sq, 3, false) == SCOPE_SQE_READ_OK);
    assert(submitted == 1 && sq->last_guest_tail == 1 && sq->remote_target_valid);
    assert(!scope_remote_resume_targets(&s)); /* credit still consumed */
    credit = true;
    assert(scope_remote_resume_targets(&s));
    assert(submitted == 2 && sq->last_guest_tail == 2 && sq->remote_target_valid);
    credit = true;
    assert(scope_remote_resume_targets(&s));
    assert(submitted == 3 && sq->last_guest_tail == 3 && !sq->remote_target_valid);
    assert(!scope_remote_resume_targets(&s));
    cases++;
}

static void test_cq_backpressure_and_wrap(void)
{
    ScopeBackend be;
    ScopeProxyState s = { .active = &be };
    initialize(&be);
    ScopeSqState *sq = &be.sq[1];
    sq->last_guest_tail = 6;
    cq_room = false;
    assert(scope_remote_drain_target(&s, sq, 2, false) == SCOPE_SQE_READ_OK);
    assert(!submitted && sq->remote_target_valid);
    cq_room = true;
    for (unsigned int i = 0; i < 4; i++) {
        credit = true;
        assert(scope_remote_resume_targets(&s));
    }
    assert(submitted == 4 && sq->last_guest_tail == 2 && !sq->remote_target_valid);
    cases++;
}

static void test_drain_errors(void)
{
    ScopeBackend be;
    ScopeProxyState s = { .active = &be };
    initialize(&be);
    ScopeSqState *sq = &be.sq[1];
    assert(scope_remote_drain_target(&s, sq, 8, false) == SCOPE_SQE_READ_ERR);
    assert(!sq->remote_target_valid);
    drain_error = true;
    assert(scope_remote_drain_target(&s, sq, 1, false) == SCOPE_SQE_READ_ERR);
    assert(scope_remote_resume_targets(&s));
    assert(be.remote_failed_state && be.remote_failed == 1);
    assert(!scope_remote_resume_targets(&s));
    cases++;
}

static void test_pool_reset_revokes_inflight_connection(void)
{
    ScopeBackend be;
    ScopeProxyState s = { .active = &be };
    struct scope_remote_pool_open credentials = { 0 };
    initialize(&be);
    be.pool_open = &credentials;
    be.remote = &be;
    be.guest_cc = 1;
    be.remote_inflight = 1;
    assert(!scope_pool_prepare_cc_write(&s, 1, 0));
    assert(be.remote_failed_state && be.remote_failed == 1 && !be.remote);
    assert(be.remote_inflight == 1); /* Never manufacture cancellation. */
    assert(!be.guest_cc && disconnects == 1 && resets == 1 && irq_updates == 1);
    assert(!scope_pool_prepare_cc_write(&s, 0, 1));
    assert(disconnects == 1); /* Failed instance cannot silently reconnect. */
    cases++;
}

static void test_idle_and_legacy_reset_compatibility(void)
{
    ScopeBackend be;
    ScopeProxyState s = { .active = &be };
    struct scope_remote_pool_open credentials = { 0 };
    initialize(&be);
    be.pool_open = &credentials;
    assert(scope_pool_prepare_cc_write(&s, 1, 0));
    be.remote_inflight = 1;
    assert(scope_pool_prepare_cc_write(&s, 1, 1));
    be.pool_open = NULL;
    assert(scope_pool_prepare_cc_write(&s, 1, 0));
    assert(!disconnects && !resets);
    cases++;
}

static void test_cleanup_only_idle_healthy_pool_is_clean(void)
{
    ScopeBackend be;
    ScopeProxyState s = { .active = &be };
    struct scope_remote_pool_open credentials = { 0 };
    for (unsigned int scenario = 0; scenario < 5; scenario++) {
        initialize(&be);
        be.pool_open = &credentials;
        be.remote = &be;
        if (scenario == 1) {
            be.remote_inflight = 1;
        } else if (scenario == 2) {
            be.remote_failed_state = true;
        } else if (scenario == 3) {
            be.pool_open = NULL; /* Preserve legacy teardown. */
        } else if (scenario == 4) {
            clean_close_ok = false;
        }
        scope_nvme_backend_cleanup(&s, &be);
        assert(clean_closes == (scenario == 0 || scenario == 4));
        assert(disconnects == 1 && be.remote == NULL);
        cases++;
    }
}

static void test_pool_shutdown_flush_success(void)
{
    ScopeBackend be;
    ScopeProxyState s = { .active = &be };
    struct scope_remote_pool_open credentials = { 0 };
    ScopeRemoteEvent event = { .type = SCOPE_REMOTE_EVENT_NVME_COMPLETE };
    initialize(&be);
    be.pool_open = &credentials;
    be.remote = &be;
    be.guest_cc = 1;
    assert(scope_pool_prepare_cc_write(&s, 1, 1 | (1U << 14)));
    be.guest_cc = 1 | (1U << 14);
    assert(be.remote_inflight == 1 && be.pool_shutdown_pending && shutdown_flushes == 1);
    ScopeRemoteRequest *req = scope_remote_find_request(&be, be.remote_next_request_id);
    assert(req && req->internal_shutdown && req->qid == 1 && req->cid == 0);
    assert(scope_pool_semantic_csts(&be) == (1 | NVME_CSTS_SHST_PROGRESS));
    assert(scope_remote_drain_target(&s, &be.sq[1], 1, false) == SCOPE_SQE_READ_ERR);
    be.sq[1].remote_target_valid = true;
    assert(!scope_remote_resume_targets(&s));
    event.u.nvme.sq_id = 1;
    assert(scope_pool_finish_shutdown(&s, req, &event));
    assert(!be.remote_inflight && !be.pool_shutdown_pending && be.pool_shutdown_complete);
    assert(scope_pool_semantic_csts(&be) == (1 | NVME_CSTS_SHST_COMPLETE));
    assert(!disconnects && !resets && !irq_updates);
    assert(scope_pool_prepare_cc_write(&s, be.guest_cc, 1));
    be.guest_cc = 1;
    assert(!be.pool_shutdown_complete && scope_pool_semantic_csts(&be) == 1);
    cases++;
}

static void test_pool_shutdown_failure_or_busy_is_not_complete(void)
{
    for (unsigned int scenario = 0; scenario < 3; scenario++) {
        ScopeBackend be;
        ScopeProxyState s = { .active = &be };
        struct scope_remote_pool_open credentials = { 0 };
        initialize(&be);
        be.pool_open = &credentials;
        be.remote = &be;
        be.guest_cc = 1;
        if (scenario == 0) {
            assert(scope_pool_prepare_cc_write(&s, 1, 1 | (1U << 14)));
            be.guest_cc = 1 | (1U << 14);
            ScopeRemoteRequest *req = scope_remote_find_request(&be, be.remote_next_request_id);
            ScopeRemoteEvent event = { .type = SCOPE_REMOTE_EVENT_NVME_COMPLETE };
            event.u.nvme.sq_id = 1;
            event.u.nvme.status = 2;
            assert(!scope_pool_finish_shutdown(&s, req, &event));
            assert(!be.remote_inflight);
        } else if (scenario == 1) {
            submit_ok = false;
            assert(!scope_pool_prepare_cc_write(&s, 1, 1 | (1U << 14)));
            assert(!be.remote_inflight);
        } else {
            be.remote_inflight = 1;
            assert(!scope_pool_prepare_cc_write(&s, 1, 1 | (1U << 14)));
            assert(be.remote_inflight == 1 && !shutdown_flushes);
        }
        assert(be.remote_failed_state && !be.remote && disconnects == 1);
        assert(!be.pool_shutdown_complete && scope_pool_semantic_csts(&be) == 2);
        cases++;
    }
}

static void test_legacy_shutdown_does_not_gain_pool_behavior(void)
{
    ScopeBackend be;
    ScopeProxyState s = { .active = &be };
    initialize(&be);
    assert(scope_pool_prepare_cc_write(&s, 1, 1 | (1U << 14)));
    be.guest_cc = 1 | (1U << 14);
    assert(scope_pool_semantic_csts(&be) == 1 && !shutdown_flushes);
    cases++;
}

static void test_protocol_minor_is_connection_scoped(void)
{
    ScopeRemoteState r = { .session_id = 5, .generation = 6 };
    struct scope_remote_message msg = { 0 };
    msg.hdr.magic = htole32(SCOPE_REMOTE_MAGIC);
    msg.hdr.major = htole16(SCOPE_REMOTE_PROTO_MAJOR);
    msg.hdr.opcode = htole16(SCOPE_REMOTE_OP_HELLO_RSP);
    msg.hdr.session_id = htole64(5);
    msg.hdr.generation = htole64(6);
    msg.hdr.request_id = htole64(9);
    const struct { uint16_t connection, response; bool allowed; } checks[] = {
        { 2, 2, true }, { 2, 3, false }, { 3, 3, true }, { 3, 4, false },
    };
    for (unsigned int i = 0; i < sizeof(checks) / sizeof(checks[0]); i++) {
        Error *error = NULL;
        r.protocol_minor = checks[i].connection;
        msg.hdr.minor = htole16(checks[i].response);
        assert(scope_remote_validate_message(&r, &msg, SCOPE_REMOTE_OP_HELLO_RSP,
                                             9, &error) == checks[i].allowed);
        assert((error == NULL) == checks[i].allowed);
        free(error);
        cases++;
    }
}

static void test_pool_backend_mode_is_explicit_host_staging(void)
{
    for (unsigned int scenario = 0; scenario < 5; scenario++) {
        ScopeBackend be;
        Error *error = NULL;
        initialize(&be);
        be.type = SCOPE_BACKEND_NVME;
        be.transport = SCOPE_TRANSPORT_REMOTE_RDMA;
        be.remote_memory_mode = SCOPE_REMOTE_MEMORY_HOST_STAGING;
        if (scenario == 1) {
            be.remote_memory_mode = SCOPE_REMOTE_MEMORY_PEER_DMABUF;
        } else if (scenario == 2) {
            be.remote_nvme_shadow_queue = true;
        } else if (scenario == 3) {
            be.type = SCOPE_BACKEND_IXGBE;
        } else if (scenario == 4) {
            be.transport = SCOPE_TRANSPORT_LOCAL_P2P;
        }
        assert(scope_pool_backend_mode_valid(&be, &error) == (scenario == 0));
        assert((error == NULL) == (scenario == 0));
        free(error);
        cases++;
    }
}

static void test_shutdown_does_not_drop_unsubmitted_doorbells(void)
{
    for (unsigned int deferred = 0; deferred < 2; deferred++) {
        ScopeBackend be;
        ScopeProxyState s = { .active = &be };
        struct scope_remote_pool_open credentials = { 0 };
        initialize(&be);
        be.pool_open = &credentials;
        be.remote = &be;
        be.guest_cc = 1;
        if (deferred) {
            be.pending_sq_db.valid = true;
        } else {
            be.sq[1].remote_target_valid = true;
        }
        assert(!scope_pool_prepare_cc_write(&s, 1, 1 | (1U << 14)));
        assert(be.remote_failed_state && disconnects == 1 && !shutdown_flushes);
        assert(!be.pool_shutdown_complete && !be.remote_inflight);
        cases++;
    }
}

int main(void)
{
    _Static_assert(sizeof(struct scope_remote_pool_open) == 717, "pool ABI size changed");
    _Static_assert(SCOPE_REMOTE_PROTO_MINOR == 2, "legacy agents must remain minor 2");
    _Static_assert(SCOPE_REMOTE_POOL_PROTO_MINOR == 3, "pool binding requires minor 3");
    test_file_admission();
    test_batched_semantic_tail();
    test_cq_backpressure_and_wrap();
    test_drain_errors();
    test_pool_reset_revokes_inflight_connection();
    test_idle_and_legacy_reset_compatibility();
    test_cleanup_only_idle_healthy_pool_is_clean();
    test_pool_shutdown_flush_success();
    test_pool_shutdown_failure_or_busy_is_not_complete();
    test_legacy_shutdown_does_not_gain_pool_behavior();
    test_protocol_minor_is_connection_scoped();
    test_pool_backend_mode_is_explicit_host_staging();
    test_shutdown_does_not_drop_unsubmitted_doorbells();
    printf("scope-pool software: %u scenarios passed\n", cases);
    return 0;
}
