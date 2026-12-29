/* SPDX-License-Identifier: GPL-2.0-or-later */
#define _GNU_SOURCE
#include "p5trace.h"

#include "scope_remote_proto.h"
#include "scope_pool_client.h"
#include "scope_pool_nvme.h"

#include <arpa/inet.h>
#include <endian.h>
#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <infiniband/verbs.h>
#include <linux/nvme_ioctl.h>
#include <rdma/rdma_cma.h>
#include <rdma/rdma_verbs.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/random.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>
#include <pthread.h>
#include <stdatomic.h>
#define AGENT_RX_RING      16U
#define AGENT_MAX_INFLIGHT  8U
#define AGENT_TX_RING      16U
#define AGENT_SYNC_TX_SLOT  8U
#define AGENT_WORKERS       8U
#define AGENT_WR_TYPE_MASK  0xF0000ULL
#define AGENT_WR_RDMA_WRITE 0x10000ULL
#define AGENT_WR_IO_SEND    0x20000ULL
#define AGENT_WR_SYNC_SEND  0x30000ULL

#define AGENT_DEFAULT_SERVICE "7471"
#define AGENT_DEFAULT_STAGING (4U * 1024U * 1024U)
#define AGENT_DEFAULT_CAP \
    ((1ULL << 37) | (30ULL << 24) | (1ULL << 16) | 1023ULL)
#define AGENT_DEFAULT_VS 0x00010400U
#define NVME_SC_INVALID_OPCODE (0x01U << 1)
#define NVME_SC_INVALID_FIELD  (0x02U << 1)
#define NVME_SC_DATA_XFER      (0x04U << 1)
#define NVME_SC_INTERNAL       (0x06U << 1)
#define NVME_SC_WRITE_FAULT    (0x20U << 1) /* namespace write protected */
#define NVME_FEAT_NUM_QUEUES   0x07U
#define NVME_FEAT_IRQ_COALESCE 0x08U
#define NVME_FEAT_IRQ_CONFIG   0x09U
#define NVME_FEAT_ASYNC_EVENT  0x0bU

struct agent_options {
    const char *listen_addr;
    const char *service;
    const char *rdma_device;
    const char *device_id;
    const char *controller;
    const char *namespace_path;
    const char *pool_socket;
    uint32_t namespace_id;
    size_t staging_size;
    bool readonly;
};

struct agent_state {
    struct agent_options opt;
    struct rdma_cm_id *listen_id;
    struct rdma_cm_id *id;
    struct ibv_mr *rx_mr;
    struct ibv_mr *tx_mr;
    struct ibv_mr *staging_mr;
    struct scope_remote_message *rx_ring;
    struct scope_remote_message *rx;
    uint32_t rx_slot;
    struct scope_remote_message *tx_ring;
    struct scope_remote_message *tx;
    uint32_t pending_write_wcs;
    uint64_t last_active_ns;
    size_t slot_stride;
    struct {
        bool in_use;
        uint64_t request_id;
        uint32_t qid;
        uint16_t cid;
        uint32_t data_len;
        uint64_t offset;
        uint32_t segment_count;
        struct scope_remote_segment segments[SCOPE_REMOTE_MAX_SEGMENTS];
        uint16_t status;
        uint32_t transferred;
        uint32_t pending_write_wcs;
    } io_slots[AGENT_MAX_INFLIGHT];
    uint32_t active_io_slots;
    pthread_mutex_t io_mtx;
    pthread_cond_t work_cv;
    uint32_t work_q[AGENT_MAX_INFLIGHT * 2];
    uint32_t work_head;
    uint32_t work_tail;
    uint32_t done_q[AGENT_MAX_INFLIGHT * 2];
    uint32_t done_head;
    uint32_t done_tail;
    _Atomic uint32_t done_count;
    bool stop_workers;
    bool workers_started;
    pthread_t workers[AGENT_WORKERS];
    void *staging;
    int ns_fd;
    int ctrl_fd;
    uint64_t session_id;
    uint64_t generation;
    uint64_t peer_base;
    uint64_t peer_length;
    uint32_t peer_rkey;
    uint64_t namespace_blocks;
    uint32_t lba_shift;
    uint32_t nvme_vs;
    uint32_t feat_irq_coalesce;
    uint32_t feat_async_event;
    uint16_t peer_minor;
    bool opened;
    bool clean_close;
    char pool_operation_id[40];
    struct scope_pool_client pool;
    /* Offline harness injects only payload transport, never storage execution. */
    int (*payload_transfer)(struct agent_state *, bool, uint64_t, void *, uint32_t);
    int (*control_send)(struct agent_state *, size_t);
};

static void usage(const char *prog)
{
    fprintf(stderr,
            "Usage: %s --listen ADDR --rdma-device DEV --device-id ID "
            "--controller /dev/nvmeX --namespace /dev/nvmeXnY "
            "[--service 7471] [--namespace-id 1] [--staging-size BYTES] [--readonly]\n"
            "  Or replace --controller/--namespace with --pool-socket /abs/agent.sock\n",
            prog);
}

static bool parse_u32(const char *text, uint32_t *value)
{
    char *end = NULL;
    unsigned long parsed = strtoul(text, &end, 0);

    if (!text[0] || !end || *end || parsed > UINT32_MAX) {
        return false;
    }
    *value = parsed;
    return true;
}

static bool parse_size(const char *text, size_t *value)
{
    char *end = NULL;
    unsigned long long parsed = strtoull(text, &end, 0);

    if (!text[0] || !end || *end || parsed < 4096 ||
        parsed > UINT32_MAX || (parsed & 4095U)) {
        return false;
    }
    *value = parsed;
    return true;
}

static bool parse_options(int argc, char **argv, struct agent_options *opt)
{
    static const struct option long_opts[] = {
        { "listen", required_argument, NULL, 'l' },
        { "service", required_argument, NULL, 's' },
        { "rdma-device", required_argument, NULL, 'r' },
        { "device-id", required_argument, NULL, 'd' },
        { "controller", required_argument, NULL, 'c' },
        { "namespace", required_argument, NULL, 'n' },
        { "pool-socket", required_argument, NULL, 'p' },
        { "namespace-id", required_argument, NULL, 'i' },
        { "staging-size", required_argument, NULL, 'z' },
        { "readonly", no_argument, NULL, 'R' },
        { "help", no_argument, NULL, 'h' },
        { NULL, 0, NULL, 0 },
    };
    int ch;

    *opt = (struct agent_options) {
        .service = AGENT_DEFAULT_SERVICE,
        .namespace_id = 1,
        .staging_size = AGENT_DEFAULT_STAGING,
    };
    while ((ch = getopt_long(argc, argv, "l:s:r:d:c:n:p:i:z:Rh",
                             long_opts, NULL)) != -1) {
        switch (ch) {
        case 'l': opt->listen_addr = optarg; break;
        case 's': opt->service = optarg; break;
        case 'r': opt->rdma_device = optarg; break;
        case 'd': opt->device_id = optarg; break;
        case 'c': opt->controller = optarg; break;
        case 'n': opt->namespace_path = optarg; break;
        case 'p': opt->pool_socket = optarg; break;
        case 'i':
            if (!parse_u32(optarg, &opt->namespace_id) ||
                !opt->namespace_id) {
                return false;
            }
            break;
        case 'z':
            if (!parse_size(optarg, &opt->staging_size)) {
                return false;
            }
            break;
        case 'R': opt->readonly = true; break;
        default:
            return false;
        }
    }
    return opt->listen_addr && opt->rdma_device && opt->device_id &&
           ((opt->pool_socket && opt->pool_socket[0] == '/' &&
             !opt->controller && !opt->namespace_path) ||
            (!opt->pool_socket && opt->controller && opt->namespace_path)) &&
           strlen(opt->device_id) < SCOPE_REMOTE_MAX_DEVICE_ID &&
           (!opt->pool_socket || opt->staging_size >= SCOPE_POOL_MAX_IO);
}

static inline uint64_t agent_now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC_RAW, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
}

static int poll_wc_ex(struct agent_state *s, struct ibv_cq *cq,
                      enum ibv_wc_opcode expected, uint64_t *wr_id_out)
{
    struct ibv_wc wc;
    unsigned idle_iters = 0;

    for (;;) {
        int ret = ibv_poll_cq(cq, 1, &wc);

        if (ret < 0) {
            return -1;
        }
        if (!ret) {
            if ((++idle_iters & 63U) == 0U) {
                uint64_t idle_ns = agent_now_ns() - s->last_active_ns;
                if (idle_ns >= 20000000ULL) {
                    usleep(150);
                } else if (idle_ns >= 2000000ULL) {
                    usleep(20);
                }
            }
#if defined(__x86_64__) || defined(__i386__)
            __builtin_ia32_pause();
#endif
            continue;
        }
        s->last_active_ns = agent_now_ns();
        if (wc.status != IBV_WC_SUCCESS || wc.opcode != expected) {
            fprintf(stderr, "RDMA completion failed: opcode=%u status=%s\n",
                    wc.opcode, ibv_wc_status_str(wc.status));
            return -1;
        }
        if (wr_id_out) {
            *wr_id_out = wc.wr_id;
        }
        return 0;
    }
}

static int post_recv_slot(struct agent_state *s, uint32_t slot)
{
    struct scope_remote_message *msg = &s->rx_ring[slot];
    return rdma_post_recv(s->id, (void *)(uintptr_t)slot, msg,
                          sizeof(*msg), s->rx_mr);
}

static int post_recv_all(struct agent_state *s)
{
    for (uint32_t i = 0; i < AGENT_RX_RING; i++) {
        if (post_recv_slot(s, i)) {
            return -1;
        }
    }
    return 0;
}

static int __attribute__((unused)) wait_recv(struct agent_state *s)
{
    uint64_t slot = 0;
    if (poll_wc_ex(s, s->id->recv_cq, IBV_WC_RECV, &slot)) {
        return -1;
    }
    if (slot >= AGENT_RX_RING) {
        return -1;
    }
    s->rx_slot = (uint32_t)slot;
    s->rx = &s->rx_ring[slot];
    return 0;
}

static void init_response(struct agent_state *s, uint16_t opcode,
                          uint64_t request_id, uint32_t payload_len,
                          int32_t status)
{
    memset(s->tx, 0, sizeof(s->tx->hdr) + payload_len);
    s->tx->hdr.magic = htole32(SCOPE_REMOTE_MAGIC);
    s->tx->hdr.major = htole16(SCOPE_REMOTE_PROTO_MAJOR);
    s->tx->hdr.minor = htole16(s->peer_minor);
    s->tx->hdr.opcode = htole16(opcode);
    s->tx->hdr.payload_len = htole32(payload_len);
    s->tx->hdr.session_id = htole64(s->session_id);
    s->tx->hdr.request_id = htole64(request_id);
    s->tx->hdr.generation = htole64(s->generation);
    s->tx->hdr.status = htole32(status);
}

static int drain_pending_writes(struct agent_state *s)
{
    while (s->pending_write_wcs > 0) {
        if (poll_wc_ex(s, s->id->send_cq, IBV_WC_RDMA_WRITE, NULL)) {
            return -1;
        }
        s->pending_write_wcs--;
    }
    return 0;
}

static int send_response(struct agent_state *s, size_t payload_len)
{
    size_t length = sizeof(s->tx->hdr) + payload_len;

    if (s->control_send) return s->control_send(s, payload_len);

    if (rdma_post_send(s->id, (void *)(uintptr_t)AGENT_WR_SYNC_SEND, s->tx, length, s->tx_mr,
                       IBV_SEND_SIGNALED)) {
        return -1;
    }
    if (drain_pending_writes(s)) {
        return -1;
    }
    return poll_wc_ex(s, s->id->send_cq, IBV_WC_SEND, NULL);
}

static bool validate_header(struct agent_state *s,
                            const struct scope_remote_message *msg,
                            bool first)
{
    if (le32toh(msg->hdr.magic) != SCOPE_REMOTE_MAGIC ||
        le16toh(msg->hdr.major) != SCOPE_REMOTE_PROTO_MAJOR ||
        le16toh(msg->hdr.minor) > (s->opt.pool_socket ?
            SCOPE_REMOTE_POOL_PROTO_MINOR : SCOPE_REMOTE_PROTO_MINOR) ||
        le32toh(msg->hdr.payload_len) > sizeof(msg->payload) ||
        le32toh(msg->hdr.reserved)) {
        return false;
    }
    if (!first && (le64toh(msg->hdr.session_id) != s->session_id ||
                   le64toh(msg->hdr.generation) != s->generation)) {
        return false;
    }
    return true;
}

static int rdma_payload(struct agent_state *s, bool write_to_peer,
                        uint64_t remote_addr, void *local, uint32_t length)
{
    struct ibv_sge sge = {
        .addr = (uintptr_t)local,
        .length = length,
        .lkey = s->staging_mr->lkey,
    };
    struct ibv_send_wr wr = {
        .wr_id = (uintptr_t)local,
        .sg_list = &sge,
        .num_sge = 1,
        .opcode = write_to_peer ? IBV_WR_RDMA_WRITE : IBV_WR_RDMA_READ,
        .send_flags = IBV_SEND_SIGNALED,
        .wr.rdma = {
            .remote_addr = remote_addr,
            .rkey = s->peer_rkey,
        },
    };
    struct ibv_send_wr *bad = NULL;

    if (remote_addr < s->peer_base || length > s->peer_length ||
        remote_addr - s->peer_base > s->peer_length - length) {
        errno = ERANGE;
        return -1;
    }
    if (ibv_post_send(s->id->qp, &wr, &bad)) {
        return -1;
    }
    if (write_to_peer) {
        s->pending_write_wcs++;
        return 0;
    }
    return poll_wc_ex(s, s->id->send_cq, IBV_WC_RDMA_READ, NULL);
}

static int transfer_segments(struct agent_state *s,
                             const struct scope_remote_nvme_submit *req,
                             bool write_to_peer)
{
    uint32_t count = le32toh(req->segment_count);
    uint32_t total = le32toh(req->data_len);
    uint32_t offset = 0;
    uint32_t i;

    if (count > SCOPE_REMOTE_MAX_SEGMENTS || total > s->opt.staging_size) {
        errno = E2BIG;
        return -1;
    }
    for (i = 0; i < count; i++) {
        uint64_t guest_pa = le64toh(req->segments[i].guest_pa);
        uint32_t length = le32toh(req->segments[i].length);

        if (!length || length > total - offset ||
            (s->payload_transfer ? s->payload_transfer : rdma_payload)(
                s, write_to_peer, guest_pa, (uint8_t *)s->staging + offset, length)) {
            return -1;
        }
        offset += length;
    }
    return offset == total ? 0 : -1;
}

static int identify_namespace(struct agent_state *s)
{
    struct nvme_admin_cmd cmd = {
        .opcode = 0x06,
        .nsid = s->opt.namespace_id,
        .addr = (uintptr_t)s->staging,
        .data_len = 4096,
        .cdw10 = 0,
    };
    uint8_t *id = s->staging;
    uint8_t flbas;
    uint8_t lbaf;
    int ret = ioctl(s->ctrl_fd, NVME_IOCTL_ADMIN_CMD, &cmd);

    if (ret) {
        return -1;
    }
    memcpy(&s->namespace_blocks, id, sizeof(s->namespace_blocks));
    s->namespace_blocks = le64toh(s->namespace_blocks);
    flbas = id[26] & 0x0f;
    lbaf = id[128 + flbas * 4 + 2];
    if (lbaf < 9 || lbaf > 30 || !s->namespace_blocks) {
        errno = EPROTO;
        return -1;
    }
    s->lba_shift = lbaf;
    s->nvme_vs = AGENT_DEFAULT_VS;
    {
        uint8_t cdata[4096] = { 0 };
        struct nvme_admin_cmd ccmd = {
            .opcode = 0x06,
            .nsid = 0,
            .addr = (uintptr_t)cdata,
            .data_len = sizeof(cdata),
            .cdw10 = 1,
        };
        if (ioctl(s->ctrl_fd, NVME_IOCTL_ADMIN_CMD, &ccmd) == 0) {
            uint32_t ver = 0;
            memcpy(&ver, cdata + 80, sizeof(ver));
            ver = le32toh(ver);
            if (ver) {
                s->nvme_vs = ver;
            }
        }
    }
    return 0;
}

static bool run_virtual_feature(struct agent_state *s, uint8_t opcode,
                                uint32_t cdw10, uint32_t cdw11,
                                uint32_t *result, uint16_t *status)
{
    uint8_t fid = cdw10 & 0xff;
    uint8_t select = (cdw10 >> 8) & 0x7;

    if (opcode != 0x09 && opcode != 0x0a) {
        return false;
    }
    switch (fid) {
    case NVME_FEAT_NUM_QUEUES:
        /* One I/O submission queue and one I/O completion queue. */
        *result = 0;
        break;
    case NVME_FEAT_IRQ_COALESCE:
        if (opcode == 0x09) {
            s->feat_irq_coalesce = cdw11;
        }
        *result = s->feat_irq_coalesce;
        break;
    case NVME_FEAT_IRQ_CONFIG:
        /* The mediated endpoint exposes aggregate INTx, not MSI vectors. */
        *result = 0;
        break;
    case NVME_FEAT_ASYNC_EVENT:
        if (opcode == 0x09) {
            s->feat_async_event = cdw11;
        }
        *result = s->feat_async_event;
        break;
    default:
        return false;
    }
    if (opcode == 0x0a && select > 1) {
        *status = NVME_SC_INVALID_FIELD;
    }
    return true;
}

static int bind_pool(struct agent_state *s, const struct scope_remote_pool_open *open)
{
    struct scope_pool_credentials credentials;
    uint8_t random_id[16];
    unsigned i;

    if (s->pool.attached || s->opened) return -1;
    memcpy(credentials.consumer_id, open->consumer_id, sizeof(credentials.consumer_id));
    memcpy(credentials.allocation_id, open->allocation_id, sizeof(credentials.allocation_id));
    memcpy(credentials.session_id, open->session_id, sizeof(credentials.session_id));
    memcpy(credentials.epoch, open->epoch, sizeof(credentials.epoch));
    memcpy(credentials.session_token, open->session_token, sizeof(credentials.session_token));
    if (!s->pool_operation_id[0]) {
        if (getrandom(random_id, sizeof(random_id), 0) != sizeof(random_id)) return -1;
        memcpy(s->pool_operation_id, "scope-", 6);
        for (i = 0; i < sizeof(random_id); i++) {
            snprintf(s->pool_operation_id + 6 + 2 * i, 3, "%02x", random_id[i]);
        }
    }
    if (scope_pool_attach(&s->pool, s->opt.pool_socket, &credentials, s->pool_operation_id)) return -1;
    s->namespace_blocks = s->pool.block_count;
    s->lba_shift = 0;
    while ((1U << s->lba_shift) < s->pool.block_size) s->lba_shift++;
    s->opened = true;
    return 0;
}

/* Pool mode has no physical Admin fd. Only this synthetic, allocation-scoped
 * view is exposed; unknown/destructive commands are never passed through. */

static int pool_transfer(void *opaque,
                         const struct scope_remote_nvme_submit *req, bool output)
{
    return transfer_segments(opaque, req, output);
}

static uint16_t run_pool_command(struct agent_state *s,
                                const struct scope_remote_nvme_submit *req,
                                uint32_t *result, uint32_t *transferred, bool admin)
{
    struct scope_pool_nvme nvme = {
        .pool = &s->pool, .namespace_id = s->opt.namespace_id,
        .staging_size = s->opt.staging_size, .staging = s->staging,
        .feat_irq_coalesce = s->feat_irq_coalesce,
        .feat_async_event = s->feat_async_event,
        .opaque = s, .transfer = pool_transfer,
    };
    uint16_t status = admin ? scope_pool_nvme_admin(&nvme, req, result, transferred) :
                              scope_pool_nvme_io(&nvme, req, transferred);
    s->feat_irq_coalesce = nvme.feat_irq_coalesce;
    s->feat_async_event = nvme.feat_async_event;
    return status;
}

static uint16_t run_admin(struct agent_state *s,
                          const struct scope_remote_nvme_submit *req,
                          uint32_t *result, uint32_t *transferred)
{
    if (s->opt.pool_socket) return run_pool_command(s, req, result, transferred, true);
    const uint8_t *raw = req->command;
    uint8_t opcode = raw[0];
    uint32_t data_len = le32toh(req->data_len);
    uint32_t direction = le32toh(req->direction);
    uint32_t segment_count = le32toh(req->segment_count);
    uint32_t cdw10;
    uint32_t cdw11;
    struct nvme_admin_cmd cmd = { 0 };
    uint16_t virtual_status = 0;
    int ret;

    if ((!data_len && (direction != SCOPE_REMOTE_IO_NONE || segment_count)) ||
        (data_len && direction != SCOPE_REMOTE_IO_FROM_DEVICE)) {
        return NVME_SC_INVALID_FIELD;
    }
    if (opcode == 0x05 || opcode == 0x01 || opcode == 0x04 || opcode == 0x00) {
        return 0; /* Queue topology is virtual and maintained by Host A. */
    }
    if (opcode != 0x06 && opcode != 0x02 && opcode != 0x09 && opcode != 0x0a) {
        return NVME_SC_INVALID_OPCODE;
    }
    memcpy(&cdw10, raw + 40, sizeof(cdw10));
    memcpy(&cdw11, raw + 44, sizeof(cdw11));
    cdw10 = le32toh(cdw10);
    cdw11 = le32toh(cdw11);
    if (run_virtual_feature(s, opcode, cdw10, cdw11,
                            result, &virtual_status)) {
        return virtual_status;
    }
    cmd.opcode = opcode;
    memcpy(&cmd.nsid, raw + 4, sizeof(cmd.nsid));
    memcpy(&cmd.cdw10, raw + 40, sizeof(cmd.cdw10));
    memcpy(&cmd.cdw11, raw + 44, sizeof(cmd.cdw11));
    memcpy(&cmd.cdw12, raw + 48, sizeof(cmd.cdw12));
    memcpy(&cmd.cdw13, raw + 52, sizeof(cmd.cdw13));
    memcpy(&cmd.cdw14, raw + 56, sizeof(cmd.cdw14));
    memcpy(&cmd.cdw15, raw + 60, sizeof(cmd.cdw15));
    cmd.nsid = le32toh(cmd.nsid);
    cmd.cdw10 = cdw10;
    cmd.cdw11 = cdw11;
    cmd.cdw12 = le32toh(cmd.cdw12);
    cmd.cdw13 = le32toh(cmd.cdw13);
    cmd.cdw14 = le32toh(cmd.cdw14);
    cmd.cdw15 = le32toh(cmd.cdw15);
    if (data_len) {
        if (data_len > s->opt.staging_size) {
            return NVME_SC_INVALID_FIELD;
        }
        memset(s->staging, 0, data_len);
        cmd.addr = (uintptr_t)s->staging;
        cmd.data_len = data_len;
    }
    ret = ioctl(s->ctrl_fd, NVME_IOCTL_ADMIN_CMD, &cmd);
    if (ret < 0) {
        return NVME_SC_INTERNAL;
    }
    if (ret > 0) {
        return (uint16_t)ret << 1;
    }
    *result = cmd.result;
    if (data_len && transfer_segments(s, req, true)) {
        return NVME_SC_DATA_XFER;
    }
    *transferred = data_len;
    return 0;
}

static uint16_t run_io(struct agent_state *s,
                       const struct scope_remote_nvme_submit *req,
                       uint32_t *transferred)
{
    if (s->opt.pool_socket) {
        uint32_t result;
        return run_pool_command(s, req, &result, transferred, false);
    }
    const uint8_t *raw = req->command;
    uint8_t opcode = raw[0];
    uint32_t direction = le32toh(req->direction);
    uint32_t nsid;
    uint64_t slba;
    uint16_t nlb;
    uint32_t data_len = le32toh(req->data_len);
    uint64_t expected;
    off_t offset;
    ssize_t ret;

    memcpy(&nsid, raw + 4, sizeof(nsid));
    memcpy(&slba, raw + 40, sizeof(slba));
    memcpy(&nlb, raw + 48, sizeof(nlb));
    nsid = le32toh(nsid);
    slba = le64toh(slba);
    nlb = le16toh(nlb);
    if (opcode == 0x00) {
        if (s->opt.readonly) { return NVME_SC_INVALID_OPCODE; }
        if (direction != SCOPE_REMOTE_IO_NONE || data_len ||
            le32toh(req->segment_count)) {
            return NVME_SC_INVALID_FIELD;
        }
        return fsync(s->ns_fd) ? NVME_SC_INTERNAL : 0;
    }
    expected = ((uint64_t)nlb + 1U) << s->lba_shift;
    if (nsid != s->opt.namespace_id || expected != data_len ||
        data_len > s->opt.staging_size ||
        slba > (UINT64_MAX >> s->lba_shift) ||
        slba >= s->namespace_blocks ||
        (uint64_t)nlb + 1U > s->namespace_blocks - slba) {
        return NVME_SC_INVALID_FIELD;
    }
    offset = slba << s->lba_shift;
    switch (opcode) {
    case 0x01:
        if (s->opt.readonly) { return NVME_SC_INVALID_OPCODE; }
        if (direction != SCOPE_REMOTE_IO_TO_DEVICE) {
            return NVME_SC_INVALID_FIELD;
        }
        P5("write_fetch",0,0,0,le64toh(s->rx->hdr.request_id));
        if (transfer_segments(s, req, false)) {
            return NVME_SC_DATA_XFER;
        }
        P5("pwrite_enter",0,0,0,le64toh(s->rx->hdr.request_id));
        ret = pwrite(s->ns_fd, s->staging, data_len, offset);
        P5("pwrite_return",0,0,0,le64toh(s->rx->hdr.request_id));
        break;
    case 0x02:
        if (direction != SCOPE_REMOTE_IO_FROM_DEVICE) {
            return NVME_SC_INVALID_FIELD;
        }
        P5("pread_enter",0,0,0,le64toh(s->rx->hdr.request_id));
        ret = pread(s->ns_fd, s->staging, data_len, offset);
        P5("pread_return",0,0,0,le64toh(s->rx->hdr.request_id));
        if (ret == (ssize_t)data_len && transfer_segments(s, req, true)) {
            return NVME_SC_DATA_XFER;
        }
        P5("read_back_return",0,0,0,le64toh(s->rx->hdr.request_id));
        break;
    default:
        return NVME_SC_INVALID_OPCODE;
    }
    if (ret != (ssize_t)data_len) {
        return NVME_SC_DATA_XFER;
    }
    *transferred = data_len;
    return 0;
}

static int handle_hello(struct agent_state *s)
{
    const struct scope_remote_hello *hello = (const void *)s->rx->payload;
    struct scope_remote_hello *rsp;
    uint64_t features = le64toh(hello->features);
    bool direct = (features & SCOPE_REMOTE_DIRECT_FEATURES) ==
                  SCOPE_REMOTE_DIRECT_FEATURES;
    bool host_staging = (features & SCOPE_REMOTE_STAGING_FEATURES) ==
                        SCOPE_REMOTE_STAGING_FEATURES;
    bool pool = s->opt.pool_socket != NULL;

    if (le32toh(s->rx->hdr.payload_len) != sizeof(*hello) ||
        direct == host_staging ||
        pool != !!(features & SCOPE_REMOTE_FEATURE_POOL_BIND) ||
        (pool && (!host_staging || le16toh(s->rx->hdr.minor) < SCOPE_REMOTE_POOL_PROTO_MINOR))) {
        return -1;
    }
    s->peer_minor = le16toh(s->rx->hdr.minor);
    s->session_id = le64toh(s->rx->hdr.session_id);
    s->generation = le64toh(s->rx->hdr.generation);
    s->peer_base = le64toh(hello->peer_base);
    s->peer_length = le64toh(hello->peer_length);
    s->peer_rkey = le32toh(hello->peer_rkey);
    if (!s->session_id || !s->generation || !s->peer_length ||
        !s->peer_rkey) {
        return -1;
    }
    init_response(s, SCOPE_REMOTE_OP_HELLO_RSP,
                  le64toh(s->rx->hdr.request_id), sizeof(*rsp), 0);
    rsp = (void *)s->tx->payload;
    rsp->features = htole64((direct ? SCOPE_REMOTE_DIRECT_FEATURES :
                            SCOPE_REMOTE_STAGING_FEATURES) |
                           (pool ? SCOPE_REMOTE_FEATURE_POOL_BIND : 0));
    rsp->max_inflight = htole32(pool ? 1U : AGENT_MAX_INFLIGHT);
    rsp->max_segments = htole32(SCOPE_REMOTE_MAX_SEGMENTS);
    return send_response(s, sizeof(*rsp));
}

static int handle_open(struct agent_state *s)
{
    const struct scope_remote_device_open *open_req =
        (const void *)s->rx->payload;
    struct scope_remote_device_info *info;

    init_response(s, SCOPE_REMOTE_OP_DEVICE_OPEN_RSP,
                  le64toh(s->rx->hdr.request_id), sizeof(*info), 0);
    info = (void *)s->tx->payload;
    size_t expected = s->opt.pool_socket ? sizeof(struct scope_remote_pool_open) : sizeof(*open_req);
    if (le32toh(s->rx->hdr.payload_len) != expected || s->opened ||
        strnlen(open_req->device_id, sizeof(open_req->device_id)) ==
            sizeof(open_req->device_id) ||
        strcmp(open_req->device_id, s->opt.device_id) ||
        le32toh(open_req->device_type) != SCOPE_REMOTE_DEVICE_NVME ||
        le32toh(open_req->namespace_id) != s->opt.namespace_id) {
        s->tx->hdr.status = htole32(SCOPE_REMOTE_STATUS_DEVICE);
    } else if (s->opt.pool_socket && bind_pool(s, (const void *)open_req)) {
        s->tx->hdr.status = htole32(SCOPE_REMOTE_STATUS_SESSION);
    } else {
        s->opened = true;
        info->vendor_id = htole16(0x8086);
        info->device_id = htole16(0x4802);
        info->class_code = htole32(0x010802);
        info->bar0_size = htole64(0x4000);
        info->nvme_cap = htole64(AGENT_DEFAULT_CAP);
        info->nvme_vs = htole32(s->nvme_vs ? s->nvme_vs : AGENT_DEFAULT_VS);
        info->controller_page_size = htole32(4096);
        info->namespace_blocks = htole64(s->namespace_blocks);
        info->lba_shift = htole32(s->lba_shift);
        info->max_transfer_bytes = htole32(s->opt.pool_socket ? SCOPE_POOL_MAX_IO : (uint32_t)s->slot_stride);
        info->max_inflight = htole32(s->opt.pool_socket ? 1U : AGENT_MAX_INFLIGHT);
        info->device_type = htole32(SCOPE_REMOTE_DEVICE_NVME);
    }
    int ret = send_response(s, sizeof(*info));
    /* A failed bind cannot be replaced by another lease on this transport. */
    return s->opt.pool_socket && s->tx->hdr.status ? -1 : ret;
}

static int handle_nvme(struct agent_state *s)
{
    const struct scope_remote_nvme_submit *req = (const void *)s->rx->payload;
    struct scope_remote_nvme_complete *cpl;
    uint16_t qid;
    uint16_t cid;
    uint16_t status;
    uint32_t result = 0;
    uint32_t transferred = 0;

    if (le32toh(s->rx->hdr.payload_len) != sizeof(*req) ||
        le32toh(req->segment_count) > SCOPE_REMOTE_MAX_SEGMENTS) {
        return -1;
    }
    qid = le32toh(req->qid);
    memcpy(&cid, req->command + 2, sizeof(cid));
    cid = le16toh(cid);
    P5("semantic_rx",0,qid,cid,le64toh(s->rx->hdr.request_id));
    status = qid == 0 ? run_admin(s, req, &result, &transferred) :
                        run_io(s, req, &transferred);
    init_response(s, SCOPE_REMOTE_OP_NVME_COMPLETE,
                  le64toh(s->rx->hdr.request_id), sizeof(*cpl), 0);
    cpl = (void *)s->tx->payload;
    cpl->result = htole32(result);
    cpl->sq_id = htole16(qid);
    cpl->cid = htole16(cid);
    cpl->status = htole16(status);
    cpl->transferred = htole32(transferred);
    P5("semantic_send",0,qid,cid,le64toh(s->rx->hdr.request_id));
    return send_response(s, sizeof(*cpl));
}

static int handle_close(struct agent_state *s)
{
    if (le32toh(s->rx->hdr.payload_len)) return -1;
    if (s->opt.pool_socket) {
        init_response(s, SCOPE_REMOTE_OP_CLOSE, le64toh(s->rx->hdr.request_id), 0,
                      s->pool.uncertain ? SCOPE_REMOTE_STATUS_FAILED : 0);
        if (send_response(s, 0)) return -1;
    }
    /* An ACK is not release: cleanup must destroy QP and remove MRs first. */
    s->clean_close = !s->pool.uncertain;
    return 0;
}

static void *agent_worker_fn(void *arg)
{
    struct agent_state *s = (struct agent_state *)arg;
    for (;;) {
        uint32_t idx;
        pthread_mutex_lock(&s->io_mtx);
        while (s->work_head == s->work_tail && !s->stop_workers) {
            pthread_cond_wait(&s->work_cv, &s->io_mtx);
        }
        if (s->stop_workers && s->work_head == s->work_tail) {
            pthread_mutex_unlock(&s->io_mtx);
            break;
        }
        idx = s->work_q[s->work_head % (AGENT_MAX_INFLIGHT * 2U)];
        s->work_head++;
        pthread_mutex_unlock(&s->io_mtx);

        void *buf = (uint8_t *)s->staging + (size_t)idx * s->slot_stride;
        uint32_t data_len = s->io_slots[idx].data_len;
        uint64_t offset = s->io_slots[idx].offset;
        uint64_t req_id = s->io_slots[idx].request_id; (void)req_id;
        P5("pread_enter", 0, 0, 0, req_id);
        ssize_t ret = pread(s->ns_fd, buf, data_len, (off_t)offset);
        P5("pread_return", 0, 0, 0, req_id);
        if (ret == (ssize_t)data_len) {
            s->io_slots[idx].status = 0;
            s->io_slots[idx].transferred = data_len;
        } else {
            s->io_slots[idx].status = NVME_SC_DATA_XFER;
            s->io_slots[idx].transferred = 0;
        }

        pthread_mutex_lock(&s->io_mtx);
        s->done_q[s->done_tail % (AGENT_MAX_INFLIGHT * 2U)] = idx;
        s->done_tail++;
        atomic_fetch_add_explicit(&s->done_count, 1, memory_order_release);
        pthread_mutex_unlock(&s->io_mtx);
    }
    return NULL;
}

static int drain_async_send_cq(struct agent_state *s, bool *progressed)
{
    struct ibv_wc wc;
    for (;;) {
        int ret = ibv_poll_cq(s->id->send_cq, 1, &wc);
        if (ret < 0) return -1;
        if (ret == 0) return 0;
        if (wc.status != IBV_WC_SUCCESS) {
            fprintf(stderr, "RDMA async send WC failed: wr_id=0x%llx opcode=%u status=%s\n",
                    (unsigned long long)wc.wr_id, wc.opcode, ibv_wc_status_str(wc.status));
            return -1;
        }
        s->last_active_ns = agent_now_ns();
        *progressed = true;
        uint64_t kind = wc.wr_id & AGENT_WR_TYPE_MASK;
        uint32_t idx = (uint32_t)(wc.wr_id & 0xFFFFU);
        if (kind == AGENT_WR_RDMA_WRITE && idx < AGENT_MAX_INFLIGHT) {
            if (s->io_slots[idx].pending_write_wcs) {
                s->io_slots[idx].pending_write_wcs--;
            }
        } else if (kind == AGENT_WR_IO_SEND && idx < AGENT_MAX_INFLIGHT) {
            if (s->io_slots[idx].in_use) {
                s->io_slots[idx].in_use = false;
                if (s->active_io_slots) {
                    s->active_io_slots--;
                }
            }
        }
    }
}

static int post_async_slot_completion(struct agent_state *s, uint32_t idx)
{
    uint8_t *local_base = (uint8_t *)s->staging + (size_t)idx * s->slot_stride;
    uint16_t status = s->io_slots[idx].status;
    uint32_t transferred = s->io_slots[idx].transferred;

    if (status == 0 && transferred > 0) {
        uint32_t seg_off = 0;
        for (uint32_t i = 0; i < s->io_slots[idx].segment_count; i++) {
            uint64_t remote_addr = s->io_slots[idx].segments[i].guest_pa;
            uint32_t length = s->io_slots[idx].segments[i].length;
            if (remote_addr < s->peer_base || length > s->peer_length ||
                remote_addr - s->peer_base > s->peer_length - length) {
                status = NVME_SC_DATA_XFER;
                transferred = 0;
                break;
            }
            struct ibv_sge sge = {
                .addr = (uintptr_t)(local_base + seg_off),
                .length = length,
                .lkey = s->staging_mr->lkey,
            };
            struct ibv_send_wr wr = {
                .wr_id = AGENT_WR_RDMA_WRITE | idx,
                .sg_list = &sge,
                .num_sge = 1,
                .opcode = IBV_WR_RDMA_WRITE,
                .send_flags = IBV_SEND_SIGNALED,
                .wr.rdma = { .remote_addr = remote_addr, .rkey = s->peer_rkey },
            };
            struct ibv_send_wr *bad = NULL;
            if (ibv_post_send(s->id->qp, &wr, &bad)) {
                return -1;
            }
            s->io_slots[idx].pending_write_wcs++;
            seg_off += length;
        }
        P5("read_back_return", 0, 0, 0, s->io_slots[idx].request_id);
    }

    struct scope_remote_message *msg = &s->tx_ring[idx];
    struct scope_remote_nvme_complete *cpl = (void *)msg->payload;
    memset(msg, 0, sizeof(msg->hdr) + sizeof(*cpl));
    msg->hdr.magic = htole32(SCOPE_REMOTE_MAGIC);
    msg->hdr.major = htole16(SCOPE_REMOTE_PROTO_MAJOR);
    msg->hdr.minor = htole16(s->peer_minor);
    msg->hdr.opcode = htole16(SCOPE_REMOTE_OP_NVME_COMPLETE);
    msg->hdr.payload_len = htole32(sizeof(*cpl));
    msg->hdr.session_id = htole64(s->session_id);
    msg->hdr.request_id = htole64(s->io_slots[idx].request_id);
    msg->hdr.generation = htole64(s->generation);
    msg->hdr.status = htole32(0);
    cpl->result = 0;
    cpl->sq_head = 0;
    cpl->sq_id = htole16((uint16_t)s->io_slots[idx].qid);
    cpl->cid = htole16(s->io_slots[idx].cid);
    cpl->status = htole16(status);
    cpl->transferred = htole32(transferred);

    P5("semantic_send", 0, s->io_slots[idx].qid, s->io_slots[idx].cid, s->io_slots[idx].request_id);
    if (rdma_post_send(s->id, (void *)(uintptr_t)(AGENT_WR_IO_SEND | idx),
                       msg, sizeof(msg->hdr) + sizeof(*cpl), s->tx_mr,
                       IBV_SEND_SIGNALED)) {
        return -1;
    }
    return 0;
}

static int drain_done_queue(struct agent_state *s, bool *progressed)
{
    while (atomic_load_explicit(&s->done_count, memory_order_acquire) > 0) {
        uint32_t idx;
        pthread_mutex_lock(&s->io_mtx);
        if (s->done_head == s->done_tail) {
            pthread_mutex_unlock(&s->io_mtx);
            break;
        }
        idx = s->done_q[s->done_head % (AGENT_MAX_INFLIGHT * 2U)];
        s->done_head++;
        atomic_fetch_sub_explicit(&s->done_count, 1, memory_order_relaxed);
        pthread_mutex_unlock(&s->io_mtx);

        if (post_async_slot_completion(s, idx)) {
            return -1;
        }
        s->last_active_ns = agent_now_ns();
        *progressed = true;
    }
    return 0;
}

static int drain_all_async_slots(struct agent_state *s)
{
    unsigned idle = 0;
    while (s->active_io_slots > 0) {
        bool prog = false;
        if (drain_async_send_cq(s, &prog) || drain_done_queue(s, &prog)) {
            return -1;
        }
        if (!prog) {
            if ((++idle & 63U) == 0U) {
                usleep(20);
            }
#if defined(__x86_64__) || defined(__i386__)
            __builtin_ia32_pause();
#endif
        } else {
            idle = 0;
        }
    }
    return 0;
}

static int try_dispatch_async_read(struct agent_state *s)
{
    const struct scope_remote_nvme_submit *req = (const void *)s->rx->payload;
    if (s->opt.pool_socket || le32toh(s->rx->hdr.payload_len) != sizeof(*req)) {
        return 0; /* fall back to sync */
    }
    uint32_t qid = le32toh(req->qid);
    if (qid == 0) return 0;
    const uint8_t *raw = req->command;
    if (raw[0] != 0x02) return 0; /* only IO READ async */
    if (le32toh(req->direction) != SCOPE_REMOTE_IO_FROM_DEVICE) return 0;

    uint32_t nsid, data_len = le32toh(req->data_len), seg_cnt = le32toh(req->segment_count);
    uint64_t slba;
    uint16_t nlb, cid;
    memcpy(&cid, raw + 2, sizeof(cid)); cid = le16toh(cid);
    memcpy(&nsid, raw + 4, sizeof(nsid)); nsid = le32toh(nsid);
    memcpy(&slba, raw + 40, sizeof(slba)); slba = le64toh(slba);
    memcpy(&nlb, raw + 48, sizeof(nlb)); nlb = le16toh(nlb);
    uint64_t expected = ((uint64_t)nlb + 1U) << s->lba_shift;
    if (nsid != s->opt.namespace_id || expected != data_len ||
        data_len == 0 || data_len > s->slot_stride ||
        seg_cnt == 0 || seg_cnt > SCOPE_REMOTE_MAX_SEGMENTS ||
        slba > (UINT64_MAX >> s->lba_shift) || slba >= s->namespace_blocks ||
        (uint64_t)nlb + 1U > s->namespace_blocks - slba) {
        return 0; /* let sync path return exact NVMe error status */
    }

    int free_idx = -1;
    for (uint32_t i = 0; i < AGENT_MAX_INFLIGHT; i++) {
        if (!s->io_slots[i].in_use) {
            free_idx = (int)i;
            break;
        }
    }
    if (free_idx < 0) {
        return 0; /* should not happen under negotiated max_inflight=8; sync fallback drains safely */
    }

    uint32_t idx = (uint32_t)free_idx;
    uint32_t total = 0;
    for (uint32_t i = 0; i < seg_cnt; i++) {
        s->io_slots[idx].segments[i].guest_pa = le64toh(req->segments[i].guest_pa);
        s->io_slots[idx].segments[i].length = le32toh(req->segments[i].length);
        total += s->io_slots[idx].segments[i].length;
    }
    if (total != data_len) {
        return 0;
    }

    uint64_t req_id = le64toh(s->rx->hdr.request_id);
    P5("semantic_rx", 0, qid, cid, req_id);
    s->io_slots[idx].in_use = true;
    s->io_slots[idx].request_id = req_id;
    s->io_slots[idx].qid = qid;
    s->io_slots[idx].cid = cid;
    s->io_slots[idx].data_len = data_len;
    s->io_slots[idx].offset = slba << s->lba_shift;
    s->io_slots[idx].segment_count = seg_cnt;
    s->io_slots[idx].status = 0;
    s->io_slots[idx].transferred = 0;
    s->io_slots[idx].pending_write_wcs = 0;
    s->active_io_slots++;

    pthread_mutex_lock(&s->io_mtx);
    s->work_q[s->work_tail % (AGENT_MAX_INFLIGHT * 2U)] = idx;
    s->work_tail++;
    pthread_cond_signal(&s->work_cv);
    pthread_mutex_unlock(&s->io_mtx);
    return 1;
}

static int serve(struct agent_state *s)
{
    bool first = true;
    unsigned idle_iters = 0;

    s->last_active_ns = agent_now_ns();
    if (!s->opt.pool_socket) {
        pthread_mutex_init(&s->io_mtx, NULL);
        pthread_cond_init(&s->work_cv, NULL);
        for (uint32_t i = 0; i < AGENT_WORKERS; i++) {
            if (pthread_create(&s->workers[i], NULL, agent_worker_fn, s)) {
                return -1;
            }
        }
        s->workers_started = true;
    }
    if (post_recv_all(s) || rdma_accept(s->id, NULL)) {
        return -1;
    }

    for (;;) {
        bool progressed = false;

        if (drain_async_send_cq(s, &progressed) ||
            drain_done_queue(s, &progressed)) {
            return -1;
        }

        /* Drain up to 8 incoming RX messages per pass so batches dispatch immediately! */
        for (uint32_t burst = 0; burst < AGENT_MAX_INFLIGHT; burst++) {
            struct ibv_wc wc;
            int r = ibv_poll_cq(s->id->recv_cq, 1, &wc);
            if (r < 0) return -1;
            if (r == 0) break;
            if (wc.status != IBV_WC_SUCCESS || wc.opcode != IBV_WC_RECV ||
                wc.wr_id >= AGENT_RX_RING) {
                fprintf(stderr, "RDMA completion failed: opcode=%u status=%s\n",
                        wc.opcode, ibv_wc_status_str(wc.status));
                return -1;
            }
            s->last_active_ns = agent_now_ns();
            progressed = true;
            s->rx_slot = (uint32_t)wc.wr_id;
            s->rx = &s->rx_ring[s->rx_slot];
            if (!validate_header(s, s->rx, first)) {
                return -1;
            }
            uint16_t opcode = le16toh(s->rx->hdr.opcode);
            if (!first && opcode == SCOPE_REMOTE_OP_NVME_SUBMIT &&
                try_dispatch_async_read(s)) {
                if (post_recv_slot(s, s->rx_slot)) return -1;
                continue;
            }
            /* Synchronous path (HELLO, OPEN, Admin, Flush, Write, Keepalive, Close): drain async slots first. */
            if (drain_all_async_slots(s)) return -1;
            if (first) {
                if (opcode != SCOPE_REMOTE_OP_HELLO || handle_hello(s)) return -1;
                first = false;
            } else if (opcode == SCOPE_REMOTE_OP_DEVICE_OPEN) {
                if (handle_open(s)) return -1;
            } else if (opcode == SCOPE_REMOTE_OP_NVME_SUBMIT) {
                if (handle_nvme(s)) return -1;
            } else if (opcode == SCOPE_REMOTE_OP_KEEPALIVE) {
                init_response(s, SCOPE_REMOTE_OP_KEEPALIVE,
                              le64toh(s->rx->hdr.request_id), 0, 0);
                if (send_response(s, 0)) return -1;
            } else if (opcode == SCOPE_REMOTE_OP_CLOSE) {
                return handle_close(s);
            } else {
                init_response(s, SCOPE_REMOTE_OP_ERROR,
                              le64toh(s->rx->hdr.request_id), 0,
                              SCOPE_REMOTE_STATUS_UNSUPPORTED);
                if (send_response(s, 0)) return -1;
            }
            if (post_recv_slot(s, s->rx_slot)) return -1;
        }

        if (progressed) {
            idle_iters = 0;
        } else {
            if ((++idle_iters & 63U) == 0U) {
                uint64_t idle_ns = agent_now_ns() - s->last_active_ns;
                if (idle_ns >= 20000000ULL) {
                    usleep(150);
                } else if (idle_ns >= 2000000ULL) {
                    usleep(20);
                }
            }
#if defined(__x86_64__) || defined(__i386__)
            __builtin_ia32_pause();
#endif
        }
    }
}

static void cleanup(struct agent_state *s)
{
    bool transport_safe = true;
    if (s->workers_started) {
        pthread_mutex_lock(&s->io_mtx);
        s->stop_workers = true;
        pthread_cond_broadcast(&s->work_cv);
        pthread_mutex_unlock(&s->io_mtx);
        for (uint32_t i = 0; i < AGENT_WORKERS; i++) {
            pthread_join(s->workers[i], NULL);
        }
        pthread_cond_destroy(&s->work_cv);
        pthread_mutex_destroy(&s->io_mtx);
        s->workers_started = false;
    }
    bool staging_safe = true, tx_safe = true, rx_safe = true;
    if (s->id) rdma_disconnect(s->id);
    /* Stop local DMA before removing registrations or acknowledging a pool hold. */
    if (s->id && s->id->qp) rdma_destroy_qp(s->id);
    if (s->staging_mr && ibv_dereg_mr(s->staging_mr)) staging_safe = false;
    if (s->tx_mr && rdma_dereg_mr(s->tx_mr)) tx_safe = false;
    if (s->rx_mr && rdma_dereg_mr(s->rx_mr)) rx_safe = false;
    transport_safe = staging_safe && tx_safe && rx_safe;
    if (s->id) rdma_destroy_ep(s->id);
    if (s->listen_id) rdma_destroy_ep(s->listen_id);
    if (s->opt.pool_socket && s->pool.attached &&
        scope_pool_detach(&s->pool, s->clean_close && transport_safe)) {
        fprintf(stderr, "pool detach unconfirmed; allocation remains held\n");
    }
    if (s->ns_fd >= 0) close(s->ns_fd);
    if (s->ctrl_fd >= 0) close(s->ctrl_fd);
    /* A failed deregistration is not permission to reuse registered memory.
     * This process is exiting; retain that allocation for kernel teardown. */
    if (staging_safe) { free(s->staging); s->staging = NULL; }
    if (tx_safe) { free(s->tx_ring); s->tx_ring = NULL; s->tx = NULL; }
    if (rx_safe) { free(s->rx_ring); s->rx_ring = NULL; s->rx = NULL; }
    s->id = NULL;
    s->listen_id = NULL;
}

int main(int argc, char **argv)
{
    struct agent_state s = { .ns_fd = -1, .ctrl_fd = -1 };
    struct rdma_addrinfo hints = {
        .ai_flags = RAI_PASSIVE,
        .ai_port_space = RDMA_PS_TCP,
        .ai_qp_type = IBV_QPT_RC,
    };
    struct rdma_addrinfo *res = NULL;
    struct ibv_qp_init_attr qp_attr = {
        .cap = {
            .max_send_wr = 128,
            .max_recv_wr = 128,
            .max_send_sge = 1,
            .max_recv_sge = 1,
        },
        .qp_type = IBV_QPT_RC,
    };
    int ret = EXIT_FAILURE;

    if (!parse_options(argc, argv, &s.opt)) {
        usage(argv[0]);
        return EXIT_FAILURE;
    }
    if (posix_memalign(&s.staging, 4096, s.opt.staging_size)) {
        perror("allocate staging memory");
        goto out;
    }
    if (!s.opt.pool_socket) {
        s.ns_fd = open(s.opt.namespace_path, (s.opt.readonly ? O_RDONLY : O_RDWR) | O_DIRECT | O_CLOEXEC);
        s.ctrl_fd = open(s.opt.controller, O_RDWR | O_CLOEXEC);
        if (s.ns_fd < 0 || s.ctrl_fd < 0 || identify_namespace(&s)) {
            perror("open/identify remote NVMe");
            goto out;
        }
    }
    s.slot_stride = (s.opt.staging_size / AGENT_MAX_INFLIGHT) & ~4095ULL;
    if (s.slot_stride < 4096) {
        fprintf(stderr, "staging_size too small for %u inflight slots\n", AGENT_MAX_INFLIGHT);
        goto out;
    }
    s.rx_ring = aligned_alloc(64, AGENT_RX_RING * sizeof(*s.rx_ring));
    s.tx_ring = aligned_alloc(64, AGENT_TX_RING * sizeof(*s.tx_ring));
    s.tx = s.tx_ring ? &s.tx_ring[AGENT_SYNC_TX_SLOT] : NULL;
    if (!s.rx_ring || !s.tx_ring) {
        perror("allocate control buffers");
        goto out;
    }
    if (rdma_getaddrinfo((char *)s.opt.listen_addr, (char *)s.opt.service,
                         &hints, &res) ||
        rdma_create_ep(&s.listen_id, res, NULL, &qp_attr) ||
        rdma_listen(s.listen_id, 1)) {
        perror("create RDMA listener");
        goto out;
    }
    rdma_freeaddrinfo(res);
    res = NULL;
    fprintf(stderr, "scope-remote-agent listening on %s:%s for %s readonly=%d nvme_vs=0x%08x\n",
            s.opt.listen_addr, s.opt.service, s.opt.device_id, s.opt.readonly ? 1 : 0, s.nvme_vs);
    fflush(stderr);
    if (rdma_get_request(s.listen_id, &s.id)) {
        perror("rdma_get_request");
        goto out;
    }
    if (strcmp(ibv_get_device_name(s.id->verbs->device), s.opt.rdma_device)) {
        fprintf(stderr, "RDMA route selected %s, expected %s\n",
                ibv_get_device_name(s.id->verbs->device), s.opt.rdma_device);
        goto out;
    }
    s.rx_mr = rdma_reg_msgs(s.id, s.rx_ring, AGENT_RX_RING * sizeof(*s.rx_ring));
    s.tx_mr = rdma_reg_msgs(s.id, s.tx_ring, AGENT_TX_RING * sizeof(*s.tx_ring));
    int staging_access = IBV_ACCESS_LOCAL_WRITE;
    if (s.id->verbs->device->transport_type == IBV_TRANSPORT_IWARP) {
        staging_access |= IBV_ACCESS_REMOTE_WRITE;
    }
    s.staging_mr = ibv_reg_mr(s.id->pd, s.staging, s.opt.staging_size,
                              staging_access);
    if (!s.rx_mr || !s.tx_mr || !s.staging_mr) {
        perror("register RDMA memory");
        goto out;
    }
    ret = serve(&s) ? EXIT_FAILURE : EXIT_SUCCESS;

out:
    if (res) rdma_freeaddrinfo(res);
    cleanup(&s);
    return ret;
}
