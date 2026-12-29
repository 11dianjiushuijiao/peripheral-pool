// SPDX-License-Identifier: GPL-2.0-or-later
/* Single-owner TCP transport. Only connect and drained CLOSE (outside the
 * fast path) wait for readiness. No network wait or allocation in submit/poll. */
#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "scope_fpga_vswitch_tcp.h"
#include "p5trace.h"
#include <arpa/inet.h>
#include <netdb.h>
#include <netinet/tcp.h>
#include <poll.h>

#define DEPTH SCOPE_REMOTE_TCP_DEPTH
#define WINDOW SCOPE_REMOTE_TCP_WINDOW
#define MAX_IO SCOPE_REMOTE_TCP_MAX_IO
#define INLINE_DATA SCOPE_REMOTE_FLAG_TCP_INLINE_DATA

typedef struct TcpRequest {
    uint64_t id;
    int64_t expires;
    uint32_t qid, length, direction;
    uint16_t cid;
    bool sent;
    struct scope_remote_message msg;
    struct iovec vec[1 + SCOPE_REMOTE_MAX_SEGMENTS];
    unsigned first, end, segments;
} TcpRequest;

struct ScopeTcp {
    int fd;
    uint64_t session, generation;
    uint8_t *base;
    int64_t timeout_us;
    bool failed, closed;
    TcpRequest table[DEPTH];
    TcpRequest *queue[DEPTH];
    unsigned head, pending;
    struct scope_remote_message rx;
    size_t used;
    TcpRequest *target;
    ScopeRemoteEvent event;
};

static struct scope_remote_hdr header(ScopeTcp *t, unsigned op, uint64_t id,
                                      size_t len, bool data)
{
    return (struct scope_remote_hdr) {
        .magic = cpu_to_le32(SCOPE_REMOTE_MAGIC),
        .major = cpu_to_le16(SCOPE_REMOTE_PROTO_MAJOR),
        .minor = cpu_to_le16(SCOPE_REMOTE_PROTO_MINOR),
        .opcode = cpu_to_le16(op), .payload_len = cpu_to_le32(len),
        .session_id = cpu_to_le64(t->session),
        .generation = cpu_to_le64(t->generation),
        .request_id = cpu_to_le64(id),
        .flags = cpu_to_le16(data ? INLINE_DATA : 0),
    };
}

static bool valid(ScopeTcp *t, const struct scope_remote_hdr *h,
                  unsigned op, size_t len)
{
    return le32_to_cpu(h->magic) == SCOPE_REMOTE_MAGIC &&
           le16_to_cpu(h->major) == SCOPE_REMOTE_PROTO_MAJOR &&
           le16_to_cpu(h->minor) == SCOPE_REMOTE_PROTO_MINOR &&
           le16_to_cpu(h->opcode) == op && le32_to_cpu(h->payload_len) == len &&
           le64_to_cpu(h->session_id) == t->session &&
           le64_to_cpu(h->generation) == t->generation &&
           !h->reserved && !h->status;
}

static bool ready(int fd, short events, int64_t until)
{
    struct pollfd p = { .fd = fd, .events = events };
    for (;;) {
        int64_t left = until - g_get_monotonic_time();
        if (left <= 0) {
            return false;
        }
        int n = poll(&p, 1, MIN(INT_MAX, (left + 999) / 1000));
        if (n >= 0 || errno != EINTR) {
            return n > 0 && (p.revents & events);
        }
    }
}

static bool sync_bytes(int fd, void *ptr, size_t len, bool tx, int64_t until)
{
    uint8_t *buf = ptr;
    while (len && ready(fd, tx ? POLLOUT : POLLIN, until)) {
        ssize_t n = tx ? send(fd, buf, len, MSG_NOSIGNAL) : recv(fd, buf, len, 0);
        if (n < 0 && (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK)) {
            continue;
        }
        if (n <= 0) {
            return false;
        }
        len -= n;
        buf += n;
    }
    return !len;
}

static bool exchange(ScopeTcp *t, uint16_t op, uint64_t id, const void *in,
                     size_t len, void *out, size_t size, int64_t until)
{
    struct scope_remote_message m = { .hdr = header(t, op, id, len, false) };
    if (len) {
        memcpy(m.payload, in, len);
    }
    return sync_bytes(t->fd, &m, sizeof(m.hdr) + len, true, until) &&
           sync_bytes(t->fd, &m.hdr, sizeof(m.hdr), false, until) &&
           valid(t, &m.hdr, op == SCOPE_REMOTE_OP_CLOSE ? op : op + 1, size) &&
           !m.hdr.flags && le64_to_cpu(m.hdr.request_id) == id &&
           sync_bytes(t->fd, out, size, false, until);
}

static bool dial(ScopeTcp *t, const char *host, const char *service, int64_t end)
{
    struct addrinfo hints = { .ai_socktype = SOCK_STREAM, .ai_flags = AI_NUMERICSERV };
    struct addrinfo *list;
    int one = 1, window = WINDOW;
    if (getaddrinfo(host, service, &hints, &list)) {
        return false;
    }
    for (struct addrinfo *a = list; a; a = a->ai_next) {
        int fd = socket(a->ai_family, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
        int err = 0;
        socklen_t sz = sizeof(err);
        if (fd < 0) {
            continue;
        }
        if (!setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &window, sizeof(window)) &&
            !setsockopt(fd, SOL_SOCKET, SO_RCVBUF, &window, sizeof(window)) &&
            !setsockopt(fd, SOL_SOCKET, SO_KEEPALIVE, &one, sizeof(one)) &&
            !setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one)) &&
            (!connect(fd, a->ai_addr, a->ai_addrlen) ||
             (errno == EINPROGRESS && ready(fd, POLLOUT, end) &&
              !getsockopt(fd, SOL_SOCKET, SO_ERROR, &err, &sz) && !err))) {
            t->fd = fd;
            break;
        }
        close(fd);
    }
    freeaddrinfo(list);
    return t->fd >= 0;
}

ScopeTcp *scope_tcp_connect(const ScopeRemoteConfig *cfg,
                            struct scope_remote_device_info *info,
                            uint64_t session, uint64_t generation,
                            uint8_t *staging, Error **errp)
{
    struct scope_remote_hello hello = {
        .features = cpu_to_le64(SCOPE_REMOTE_TCP_FEATURES),
        .peer_length = cpu_to_le64(WINDOW), .max_inflight = cpu_to_le32(DEPTH),
        .max_segments = cpu_to_le32(SCOPE_REMOTE_MAX_SEGMENTS),
    };
    struct scope_remote_device_open open = {
        .device_type = cpu_to_le32(SCOPE_REMOTE_DEVICE_NVME),
        .namespace_id = cpu_to_le32(1),
    };
    struct scope_remote_device_info w;
    int64_t end = g_get_monotonic_time() +
                  1000LL * (cfg->connect_timeout_ms ? cfg->connect_timeout_ms : 5000);
    ScopeTcp *t = g_new0(ScopeTcp, 1);
    t->fd = -1;
    t->session = session;
    t->generation = generation;
    t->base = staging;
    t->timeout_us = 1000LL * (cfg->request_timeout_ms ? cfg->request_timeout_ms : 5000);
    if (!cfg->host || !cfg->device_id || !*cfg->device_id ||
        g_strlcpy(open.device_id, cfg->device_id, sizeof(open.device_id)) >=
            sizeof(open.device_id) ||
        !dial(t, cfg->host, cfg->service ? cfg->service : "7472", end) ||
        !exchange(t, SCOPE_REMOTE_OP_HELLO, 1, &hello, sizeof(hello),
                  &hello, sizeof(hello), end) ||
        (le64_to_cpu(hello.features) & SCOPE_REMOTE_TCP_FEATURES) !=
            SCOPE_REMOTE_TCP_FEATURES ||
        le64_to_cpu(hello.peer_length) != WINDOW ||
        le32_to_cpu(hello.max_inflight) != DEPTH ||
        le32_to_cpu(hello.max_segments) < SCOPE_REMOTE_MAX_SEGMENTS ||
        !exchange(t, SCOPE_REMOTE_OP_DEVICE_OPEN, 2, &open, sizeof(open),
                  &w, sizeof(w), end) ||
        le32_to_cpu(w.device_type) != SCOPE_REMOTE_DEVICE_NVME ||
        le32_to_cpu(w.nvme_vs) != 0x00010200 ||
        le32_to_cpu(w.controller_page_size) != 4096 ||
        le32_to_cpu(w.max_inflight) != DEPTH ||
        le32_to_cpu(w.max_transfer_bytes) != MAX_IO ||
        le32_to_cpu(w.lba_shift) != 9 || !w.namespace_blocks) {
        error_setg(errp, "remote-tcp connect or HELLO/DEVICE_OPEN failed");
        scope_tcp_free(t);
        return NULL;
    }
    *info = (struct scope_remote_device_info) {
        .vendor_id = le16_to_cpu(w.vendor_id), .device_id = le16_to_cpu(w.device_id),
        .class_code = le32_to_cpu(w.class_code), .bar0_size = le64_to_cpu(w.bar0_size),
        .nvme_cap = le64_to_cpu(w.nvme_cap), .nvme_vs = le32_to_cpu(w.nvme_vs),
        .controller_page_size = le32_to_cpu(w.controller_page_size),
        .namespace_blocks = le64_to_cpu(w.namespace_blocks),
        .lba_shift = 9, .max_transfer_bytes = MAX_IO, .max_inflight = DEPTH,
        .device_type = SCOPE_REMOTE_DEVICE_NVME,
    };
    return t;
}

static TcpRequest *lookup(ScopeTcp *t, uint64_t id)
{
    for (unsigned i = 0; i < DEPTH; ++i) {
        if (t->table[i].id == id) {
            return &t->table[i];
        }
    }
    return NULL;
}

/* Resume a scatter/gather operation at the first unsent/unreceived byte.
 * One syscall per step; EAGAIN yields immediately to the vSwitch. */
static int advance(ScopeTcp *t, TcpRequest *r, bool tx)
{
    struct msghdr msg = {
        .msg_iov = &r->vec[r->first], .msg_iovlen = r->end - r->first,
    };
    ssize_t n = tx ? sendmsg(t->fd, &msg, MSG_NOSIGNAL | MSG_DONTWAIT) :
                     recvmsg(t->fd, &msg, MSG_DONTWAIT);
    if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) {
        return 0;
    }
    if (n <= 0) {
        return -1;
    }
    while (n) {
        struct iovec *v = &r->vec[r->first];
        if ((size_t)n < v->iov_len) {
            v->iov_base = (uint8_t *)v->iov_base + n;
            v->iov_len -= n;
            return 0;
        }
        n -= v->iov_len;
        r->first++;
    }
    return r->first == r->end;
}

static int progress_tx(ScopeTcp *t)
{
    while (t->pending) {
        TcpRequest *r = t->queue[t->head];
        int rc = advance(t, r, true);
        if (rc <= 0) {
            return rc;
        }
        r->sent = true;
        P5("post", 0, r->qid, r->cid, r->id);
        t->head = (t->head + 1) % DEPTH;
        t->pending--;
    }
    return 1;
}

bool scope_tcp_submit(ScopeTcp *t, const struct scope_remote_nvme_submit *submit,
                      uint64_t id, Error **errp)
{
    TcpRequest *r = lookup(t, 0);
    struct scope_remote_nvme_submit wire = { 0 };
    uint32_t total = 0;
    bool write = submit->direction == SCOPE_REMOTE_IO_TO_DEVICE;
    if (!r || !id || lookup(t, id) || t->closed || t->failed ||
        submit->qid > UINT16_MAX || submit->data_len > MAX_IO ||
        submit->segment_count > SCOPE_REMOTE_MAX_SEGMENTS ||
        submit->direction > SCOPE_REMOTE_IO_FROM_DEVICE ||
        (!submit->data_len != !submit->direction)) {
        error_setg(errp, "remote-tcp invalid or duplicate request, closed or full");
        return false;
    }
    wire.qid = cpu_to_le32(submit->qid);
    wire.data_len = cpu_to_le32(submit->data_len);
    wire.direction = cpu_to_le32(submit->direction);
    wire.segment_count = cpu_to_le32(submit->segment_count);
    memcpy(wire.command, submit->command, sizeof(wire.command));
    for (unsigned i = 0; i < submit->segment_count; i++) {
        const struct scope_remote_segment *seg = &submit->segments[i];
        uint64_t offset = seg->guest_pa - (uintptr_t)t->base;
        if (!seg->length || seg->length > submit->data_len - total ||
            offset > WINDOW - seg->length) {
            error_setg(errp, "remote-tcp staging segment outside window");
            return false;
        }
        wire.segments[i].guest_pa = cpu_to_le64(offset);
        wire.segments[i].length = cpu_to_le32(seg->length);
        r->vec[i + 1] = (struct iovec){t->base + offset, seg->length};
        total += seg->length;
    }
    if (total != submit->data_len) {
        error_setg(errp, "remote-tcp invalid segment total");
        return false;
    }
    r->id = id;
    r->sent = false;
    r->qid = submit->qid;
    r->cid = lduw_le_p(wire.command + 2);
    r->direction = submit->direction;
    r->length = total;
    r->segments = submit->segment_count;
    r->expires = g_get_monotonic_time() + t->timeout_us;
    r->msg.hdr = header(t, SCOPE_REMOTE_OP_NVME_SUBMIT, id, sizeof(wire), write);
    memcpy(r->msg.payload, &wire, sizeof(wire));
    r->vec[0] = (struct iovec){&r->msg, sizeof(r->msg.hdr) + sizeof(wire)};
    r->first = 0;
    r->end = 1 + (write ? submit->segment_count : 0);
    P5("enqueue", 0, r->qid, r->cid, id);
    t->queue[(t->head + t->pending++) % DEPTH] = r;
    /* A fatal send is reported by poll so accepted requests have one
     * terminal transport failure, even if the first send failed. */
    t->failed = progress_tx(t) < 0;
    return true;
}

static bool decode(ScopeTcp *t)
{
    struct scope_remote_hdr *h = &t->rx.hdr;
    struct scope_remote_nvme_complete c;
    uint64_t id = le64_to_cpu(h->request_id);
    TcpRequest *r = id ? lookup(t, id) : NULL;
    if (!r || !r->sent || !valid(t, h, SCOPE_REMOTE_OP_NVME_COMPLETE, sizeof(c))) {
        return false;
    }
    memcpy(&c, t->rx.payload, sizeof(c));
    bool data = !c.status && r->direction == SCOPE_REMOTE_IO_FROM_DEVICE;
    if (le16_to_cpu(c.cid) != r->cid || le16_to_cpu(c.sq_id) != r->qid ||
        le32_to_cpu(c.transferred) != (c.status ? 0 : r->length) ||
        le16_to_cpu(h->flags) != (data ? INLINE_DATA : 0) || c.reserved) {
        return false;
    }
    t->event = (ScopeRemoteEvent){
        .type = SCOPE_REMOTE_EVENT_NVME_COMPLETE, .request_id = id,
        .wire_opcode = SCOPE_REMOTE_OP_NVME_COMPLETE,
        .u.nvme = {
            .cid = r->cid, .sq_id = r->qid, .result = le32_to_cpu(c.result),
            .sq_head = le16_to_cpu(c.sq_head), .status = le16_to_cpu(c.status),
            .transferred = le32_to_cpu(c.transferred),
        },
    };
    t->target = r;
    /* Read submits sent only vec[0]. The rest still names the original
     * caller's slices, even if completions arrived in reverse order. */
    if (data) {
        r->end = 1 + r->segments;
    }
    return true;
}

bool scope_tcp_poll(ScopeTcp *t, ScopeRemoteEvent *ev, Error **errp)
{
    const size_t control = sizeof(t->rx.hdr) + sizeof(struct scope_remote_nvme_complete);
    *ev = (ScopeRemoteEvent){0};
    if (t->closed) {
        return false;
    }
    int64_t now = g_get_monotonic_time();
    for (unsigned i = 0; i < DEPTH; i++) {
        if (t->table[i].id && now >= t->table[i].expires) {
            goto fail;
        }
    }
    if (t->failed || progress_tx(t) < 0) {
        goto fail;
    }
    if (!t->target) {
        ssize_t n = recv(t->fd, (uint8_t *)&t->rx + t->used, control - t->used,
                         MSG_DONTWAIT);
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) {
            return false;
        }
        if (n <= 0) {
            goto fail;
        }
        t->used += n;
        if (t->used < control) {
            return false;
        }
        if (!decode(t)) {
            goto fail;
        }
    }
    TcpRequest *r = t->target;
    if (r->first != r->end) {
        int rc = advance(t, r, false);
        if (!rc) {
            return false;
        }
        if (rc < 0) {
            goto fail;
        }
    }
    *ev = t->event;
    r->id = 0;
    t->target = NULL;
    t->used = 0;
    return true;
fail:
    t->closed = true;
    ev->type = SCOPE_REMOTE_EVENT_FAILED;
    error_setg(errp, "remote-tcp disconnected, timed out or invalid completion");
    return true;
}

bool scope_tcp_close(ScopeTcp *t, Error **errp)
{
    if (t->closed || t->failed || t->used || t->pending) {
        error_setg(errp, "remote-tcp close on failed or undrained stream");
        return false;
    }
    for (unsigned i = 0; i < DEPTH; ++i) {
        if (t->table[i].id) {
            error_setg(errp, "remote-tcp outstanding request at close");
            return false;
        }
    }
    t->closed = true;
    if (!exchange(t, SCOPE_REMOTE_OP_CLOSE, UINT64_MAX, NULL, 0, NULL, 0,
                  g_get_monotonic_time() + t->timeout_us)) {
        error_setg(errp, "remote-tcp CLOSE not confirmed");
        return false;
    }
    return true;
}

void scope_tcp_free(ScopeTcp *t)
{
    if (t->fd >= 0) {
        close(t->fd);
    }
    g_free(t);
}
