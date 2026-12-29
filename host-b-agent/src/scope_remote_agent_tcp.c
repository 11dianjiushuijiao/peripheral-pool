// SPDX-License-Identifier: GPL-2.0-or-later
/* Exclusive semantic NVMe over TCP. One reader admits work; each worker owns
 * one aligned buffer until the complete reply has left the socket. */
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <linux/fs.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <pthread.h>
#include <stdlib.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <unistd.h>
#include "scope_remote_proto.h"
#include "scope_pool_client.h"
#include "scope_pool_nvme.h"
#include "p5trace.h"

#define DEPTH SCOPE_REMOTE_TCP_DEPTH
#define STRIDE SCOPE_REMOTE_TCP_MAX_IO
#define VS 0x00010200U

struct backend {
    const char *id;
    int fd;
    uint64_t blocks;
    bool ro;
};

struct slot {
    struct session *owner;
    pthread_t thread;
    pthread_cond_t wake;
    bool busy;
    uint64_t id;
    struct scope_remote_nvme_submit req;
    uint8_t *buf;
};

struct session {
    const struct backend *disk;
    int fd;
    uint64_t id, generation;
    struct scope_pool_nvme admin;
    pthread_mutex_t lock, tx;
    pthread_cond_t available;
    unsigned active;
    bool stopping;
    struct slot slots[DEPTH];
};

static bool again(int fd, short events)
{
    if (errno == EINTR) return true;
    if (errno != EAGAIN && errno != EWOULDBLOCK) return false;
    struct pollfd p = { .fd = fd, .events = events };
    int rc;
    do {
        rc = poll(&p, 1, -1);
    } while (rc < 0 && errno == EINTR);
    return rc > 0 && (p.revents & events);
}

static bool receive(int fd, void *dst, size_t len)
{
    uint8_t *p = dst;
    while (len) {
        ssize_t n = recv(fd, p, len, 0);
        if (n < 0 && again(fd, POLLIN)) continue;
        if (n <= 0) return false;
        p += n;
        len -= n;
    }
    return true;
}

/* sendmsg is writev with MSG_NOSIGNAL. Keep the lock across all short writes. */
static bool reply(struct session *s, uint16_t op, uint64_t id, int status,
                  void *payload, size_t size, void *data, size_t bytes)
{
    struct scope_remote_hdr h = {
        .magic = htole32(SCOPE_REMOTE_MAGIC),
        .major = htole16(SCOPE_REMOTE_PROTO_MAJOR),
        .minor = htole16(SCOPE_REMOTE_PROTO_MINOR),
        .opcode = htole16(op), .payload_len = htole32(size),
        .flags = htole16(bytes ? SCOPE_REMOTE_FLAG_TCP_INLINE_DATA : 0),
        .session_id = s->id, .generation = s->generation, .request_id = id,
        .status = htole32(status),
    };
    struct iovec v[] = {{&h, sizeof(h)}, {payload, size}, {data, bytes}};
    struct msghdr msg = {.msg_iov = v, .msg_iovlen = bytes ? 3 : size ? 2 : 1};
    bool ok = true;
    pthread_mutex_lock(&s->tx);
    while (msg.msg_iovlen) {
        ssize_t n = sendmsg(s->fd, &msg, MSG_NOSIGNAL);
        if (n < 0 && again(s->fd, POLLOUT)) continue;
        if (n <= 0) {
            ok = false;
            shutdown(s->fd, SHUT_RDWR);
            break;
        }
        while (n > 0) {
            struct iovec *i = msg.msg_iov;
            if ((size_t)n >= i->iov_len) {
                n -= i->iov_len;
                msg.msg_iov++;
                msg.msg_iovlen--;
            } else {
                i->iov_base = (uint8_t *)i->iov_base + n;
                i->iov_len -= n;
                break;
            }
        }
    }
    pthread_mutex_unlock(&s->tx);
    return ok;
}

static bool control(struct session *s, struct scope_remote_message *m)
{
    struct scope_remote_hdr *h = &m->hdr;
    if (!receive(s->fd, h, sizeof(*h)) ||
        le32toh(h->magic) != SCOPE_REMOTE_MAGIC ||
        le16toh(h->major) != SCOPE_REMOTE_PROTO_MAJOR ||
        le16toh(h->minor) != SCOPE_REMOTE_PROTO_MINOR ||
        !h->session_id || !h->generation || !h->request_id ||
        h->status || h->reserved ||
        (s->id && (s->id != h->session_id || s->generation != h->generation)))
        return false;

    size_t size;
    switch (le16toh(h->opcode)) {
    case SCOPE_REMOTE_OP_HELLO: size = sizeof(struct scope_remote_hello); break;
    case SCOPE_REMOTE_OP_DEVICE_OPEN: size = sizeof(struct scope_remote_device_open); break;
    case SCOPE_REMOTE_OP_NVME_SUBMIT: size = sizeof(struct scope_remote_nvme_submit); break;
    case SCOPE_REMOTE_OP_CLOSE: size = 0; break;
    default: return false;
    }
    return le32toh(h->payload_len) == size &&
           (!h->flags || le16toh(h->opcode) == SCOPE_REMOTE_OP_NVME_SUBMIT) &&
           receive(s->fd, m->payload, size);
}

static bool handshake(struct session *s)
{
    struct scope_remote_message m;
    struct scope_remote_hello hello;
    if (!control(s, &m) || le16toh(m.hdr.opcode) != SCOPE_REMOTE_OP_HELLO)
        return false;
    memcpy(&hello, m.payload, sizeof(hello));
    s->id = m.hdr.session_id;
    s->generation = m.hdr.generation;
    if ((le64toh(hello.features) & SCOPE_REMOTE_TCP_FEATURES) != SCOPE_REMOTE_TCP_FEATURES ||
        le32toh(hello.max_inflight) < DEPTH ||
        le32toh(hello.max_segments) < SCOPE_REMOTE_MAX_SEGMENTS ||
        le64toh(hello.peer_length) != SCOPE_REMOTE_TCP_WINDOW)
        return false;
    hello = (struct scope_remote_hello){
        .features = htole64(SCOPE_REMOTE_TCP_FEATURES),
        .peer_length = htole64(SCOPE_REMOTE_TCP_WINDOW),
        .max_inflight = htole32(DEPTH),
        .max_segments = htole32(SCOPE_REMOTE_MAX_SEGMENTS),
    };
    if (!reply(s, SCOPE_REMOTE_OP_HELLO_RSP, m.hdr.request_id, 0,
               &hello, sizeof(hello), NULL, 0) ||
        !control(s, &m) || le16toh(m.hdr.opcode) != SCOPE_REMOTE_OP_DEVICE_OPEN)
        return false;
    struct scope_remote_device_open open;
    memcpy(&open, m.payload, sizeof(open));
    if (strncmp(open.device_id, s->disk->id, sizeof(open.device_id)) ||
        le32toh(open.namespace_id) != 1 ||
        le32toh(open.device_type) != SCOPE_REMOTE_DEVICE_NVME) {
        reply(s, SCOPE_REMOTE_OP_DEVICE_OPEN_RSP, m.hdr.request_id,
              SCOPE_REMOTE_STATUS_DEVICE, NULL, 0, NULL, 0);
        return false;
    }
    struct scope_remote_device_info info = {
        .vendor_id = htole16(0x8086), .device_id = htole16(0x4802),
        .class_code = htole32(0x010802), .bar0_size = htole64(0x4000),
        .nvme_cap = htole64(SCOPE_POOL_NVME_CAP), .nvme_vs = htole32(VS),
        .controller_page_size = htole32(4096),
        .namespace_blocks = htole64(s->disk->blocks), .lba_shift = htole32(9),
        .max_transfer_bytes = htole32(STRIDE), .max_inflight = htole32(DEPTH),
        .device_type = htole32(SCOPE_REMOTE_DEVICE_NVME),
    };
    return reply(s, SCOPE_REMOTE_OP_DEVICE_OPEN_RSP, m.hdr.request_id,
                 0, &info, sizeof(info), NULL, 0);
}

static uint16_t execute(struct slot *w, uint32_t *result)
{
    struct session *s = w->owner;
    const struct backend *b = s->disk;
    struct scope_remote_nvme_submit *r = &w->req;
    uint8_t *cmd = r->command;
    uint32_t dir = le32toh(r->direction), len = le32toh(r->data_len);
    uint32_t ns = pool_command_u32(cmd, 4);
    if (!r->qid) {
        /* Reuse the pure synthetic Admin implementation, never the pool I/O path. */
        uint32_t transferred = 0;
        s->admin.staging = w->buf;
        uint16_t sc = scope_pool_nvme_admin(&s->admin, r, result, &transferred);
        if (!sc && cmd[0] == 6 && cmd[40] == 1) {
            w->buf[77] = 5; /* MDTS = 32 pages (128 KiB), <= SCOPE_REMOTE_MAX_SEGMENTS=64 */
            pool_put_u32(w->buf, 80, VS);
            w->buf[525] = !b->ro;
        }
        return sc;
    }
    if (le32toh(r->qid) != 1 || cmd[1]) return POOL_SC_INVALID_FIELD;
    if (cmd[0] == 0) {
        if ((ns != 1 && ns != UINT32_MAX) || len || dir) return POOL_SC_INVALID_FIELD;
        return !b->ro && fdatasync(b->fd) ? POOL_SC_INTERNAL : 0;
    }
    if (cmd[0] != 1 && cmd[0] != 2) return POOL_SC_INVALID_OPCODE;
    bool write = cmd[0] == 1;
    uint32_t cdw12 = pool_command_u32(cmd, 48);
    uint32_t blocks = (cdw12 & 0xffff) + 1;
    uint64_t lba = pool_command_u32(cmd, 40) |
                   ((uint64_t)pool_command_u32(cmd, 44) << 32);
    if (ns != 1 || len != blocks * 512 ||
        dir != (write ? SCOPE_REMOTE_IO_TO_DEVICE : SCOPE_REMOTE_IO_FROM_DEVICE) ||
        (cdw12 & ~(POOL_RW_FUA | POOL_RW_LIMITED_RETRY | 0xffffU)))
        return POOL_SC_INVALID_FIELD;
    if (blocks > b->blocks || lba > b->blocks - blocks) return POOL_SC_LBA_RANGE;
    if (write && b->ro) return POOL_SC_WRITE_FAULT;
    P5(write ? "pwrite_enter" : "pread_enter", 0, 1,
       pool_command_u32(cmd, 0) >> 16, le64toh(w->id));
    ssize_t n;
    do {
        n = write ? pwrite(b->fd, w->buf, len, lba * 512)
                  : pread(b->fd, w->buf, len, lba * 512);
    } while (n < 0 && errno == EINTR);
    P5(write ? "pwrite_return" : "pread_return", 0, 1,
       pool_command_u32(cmd, 0) >> 16, le64toh(w->id));
    if (n != len) return POOL_SC_DATA_XFER;
    if (write && (cdw12 & POOL_RW_FUA) && fdatasync(b->fd)) return POOL_SC_INTERNAL;
    return 0;
}

static void complete(struct slot *w)
{
    struct scope_remote_nvme_submit *r = &w->req;
    struct scope_remote_nvme_complete c = { .sq_id = htole16(le32toh(r->qid)) };
    uint32_t result = 0;
    memcpy(&c.cid, r->command + 2, 2);
    P5("semantic_start", 0, le16toh(c.sq_id), le16toh(c.cid), le64toh(w->id));
    c.status = htole16(execute(w, &result));
    c.result = htole32(result);
    c.transferred = c.status ? 0 : r->data_len;
    P5("semantic_send", 0, le16toh(c.sq_id), le16toh(c.cid), le64toh(w->id));
    reply(w->owner, SCOPE_REMOTE_OP_NVME_COMPLETE, w->id, 0, &c, sizeof(c),
          w->buf, le32toh(r->direction) == SCOPE_REMOTE_IO_FROM_DEVICE ?
          le32toh(c.transferred) : 0);
}

static void *worker(void *arg)
{
    struct slot *w = arg;
    struct session *s = w->owner;
    pthread_mutex_lock(&s->lock);
    for (;;) {
        while (!w->busy && !s->stopping) pthread_cond_wait(&w->wake, &s->lock);
        if (!w->busy) break;
        pthread_mutex_unlock(&s->lock);
        complete(w);
        pthread_mutex_lock(&s->lock);
        w->busy = false;
        s->active--;
        pthread_cond_signal(&s->available);
    }
    pthread_mutex_unlock(&s->lock);
    return NULL;
}

static void drain(struct session *s)
{
    pthread_mutex_lock(&s->lock);
    while (s->active) pthread_cond_wait(&s->available, &s->lock);
    pthread_mutex_unlock(&s->lock);
}

static bool submit(struct session *s, struct scope_remote_message *m)
{
    struct scope_remote_nvme_submit r;
    memcpy(&r, m->payload, sizeof(r));
    uint32_t len = le32toh(r.data_len), count = le32toh(r.segment_count);
    bool data = len && le32toh(r.direction) == SCOPE_REMOTE_IO_TO_DEVICE;
    if (len > STRIDE || count > SCOPE_REMOTE_MAX_SEGMENTS ||
        le16toh(m->hdr.flags) != (data ? SCOPE_REMOTE_FLAG_TCP_INLINE_DATA : 0))
        return false;
    uint32_t total = 0;
    for (unsigned i = 0; i < count; i++) {
        uint32_t n = le32toh(r.segments[i].length);
        if (!n || n > len - total || r.segments[i].reserved ||
            le64toh(r.segments[i].guest_pa) > SCOPE_REMOTE_TCP_WINDOW - n)
            return false;
        total += n;
    }
    if (total != len) return false;
    /* Admin and Flush are barriers: no later write may pass a Flush. */
    bool barrier = !r.qid || r.command[0] == 0;
    if (barrier) drain(s);
    pthread_mutex_lock(&s->lock);
    while (s->active == DEPTH) pthread_cond_wait(&s->available, &s->lock);
    struct slot *w = NULL;
    for (unsigned i = 0; i < DEPTH; i++) {
        if (!s->slots[i].busy) w = &s->slots[i];
        else if (s->slots[i].id == m->hdr.request_id) {
            pthread_mutex_unlock(&s->lock);
            return false;
        }
    }
    pthread_mutex_unlock(&s->lock);
    /* Only the reader can claim a free slot. Never publish a partial write. */
    if (data && !receive(s->fd, w->buf, len)) return false;
    P5("semantic_rx", 0, le32toh(r.qid), pool_command_u32(r.command, 0) >> 16,
       le64toh(m->hdr.request_id));
    w->req = r;
    w->id = m->hdr.request_id;
    if (barrier) {
        complete(w);
    } else {
        pthread_mutex_lock(&s->lock);
        w->busy = true;
        s->active++;
        pthread_cond_signal(&w->wake);
        pthread_mutex_unlock(&s->lock);
    }
    return true;
}

static void serve(int fd, const struct backend *disk, uint8_t *buffers)
{
    struct scope_pool_client ns = {
        .attached = true, .writable = !disk->ro,
        .block_count = disk->blocks, .block_size = 512,
    };
    strcpy(ns.credentials.allocation_id, disk->id);
    struct session s = {
        .fd = fd, .disk = disk,
        .admin = {.pool = &ns, .namespace_id = 1, .staging_size = STRIDE},
        .lock = PTHREAD_MUTEX_INITIALIZER, .tx = PTHREAD_MUTEX_INITIALIZER,
        .available = PTHREAD_COND_INITIALIZER,
    };
    unsigned workers = 0;
    if (!handshake(&s)) goto out;
    for (; workers < DEPTH; workers++) {
        struct slot *w = &s.slots[workers];
        w->owner = &s;
        w->buf = buffers + STRIDE * workers;
        if (pthread_cond_init(&w->wake, NULL)) goto out;
        if (pthread_create(&w->thread, NULL, worker, w)) {
            pthread_cond_destroy(&w->wake);
            goto out;
        }
    }
    struct scope_remote_message m;
    while (control(&s, &m)) {
        if (le16toh(m.hdr.opcode) == SCOPE_REMOTE_OP_CLOSE) {
            drain(&s);
            reply(&s, SCOPE_REMOTE_OP_CLOSE, m.hdr.request_id, 0, NULL, 0, NULL, 0);
            break;
        }
        if (le16toh(m.hdr.opcode) != SCOPE_REMOTE_OP_NVME_SUBMIT || !submit(&s, &m))
            break;
    }
out:
    shutdown(fd, SHUT_RDWR);
    pthread_mutex_lock(&s.lock);
    s.stopping = true;
    for (unsigned i = 0; i < workers; i++) pthread_cond_signal(&s.slots[i].wake);
    pthread_mutex_unlock(&s.lock);
    for (unsigned i = 0; i < workers; i++) {
        pthread_join(s.slots[i].thread, NULL);
        pthread_cond_destroy(&s.slots[i].wake);
    }
    pthread_cond_destroy(&s.available);
    pthread_mutex_destroy(&s.tx);
    pthread_mutex_destroy(&s.lock);
}

static void die(const char *what)
{
    perror(what);
    exit(1);
}

static void option(int fd, int level, int key, int value)
{
    if (setsockopt(fd, level, key, &value, sizeof(value))) die("setsockopt");
}

int main(int argc, char **argv)
{
    struct backend b = {.id = "nvme0"};
    const char *ip = "0.0.0.0", *file = NULL;
    long port = 7472;
    bool once = false;
    static const struct option opts[] = {
        {"bind",1,0,'b'}, {"port",1,0,'p'}, {"file",1,0,'f'},
        {"device-id",1,0,'d'}, {"read-only",0,0,'r'}, {"once",0,0,'1'},
        {"help",0,0,'h'}, {0}
    };
    int c;
    while ((c = getopt_long(argc, argv, "", opts, NULL)) != -1) {
        char *end;
        switch (c) {
        case 'b': ip = optarg; break;
        case 'p':
            port = strtol(optarg, &end, 10);
            if (*end || port < 1 || port > 65535) return 2;
            break;
        case 'f': file = optarg; break;
        case 'd': b.id = optarg; break;
        case 'r': b.ro = true; break;
        case '1': once = true; break;
        case 'h':
            puts("--file PATH [--bind IPv4] [--port 7472] [--device-id nvme0] [--read-only] [--once]");
            return 0;
        default: return 2;
        }
    }
    struct sockaddr_in addr = {.sin_family = AF_INET, .sin_port = htons(port)};
    if (!file || optind != argc || !*b.id || strlen(b.id) >= SCOPE_REMOTE_MAX_DEVICE_ID ||
        inet_pton(AF_INET, ip, &addr.sin_addr) != 1) return 2;
    b.fd = open(file, O_DIRECT | O_CLOEXEC | (b.ro ? O_RDONLY : O_RDWR));
    if (b.fd < 0) die("open O_DIRECT");
    struct stat st;
    uint64_t size;
    if (fstat(b.fd, &st)) die("fstat");
    if (S_ISREG(st.st_mode)) size = st.st_size;
    else if (S_ISBLK(st.st_mode)) {
        if (ioctl(b.fd, BLKGETSIZE64, &size)) die("BLKGETSIZE64");
    } else return 2;
    if (size < 512 || size % 512 || size > INT64_MAX) return 2;
    b.blocks = size / 512;
    void *buffers;
    if (posix_memalign(&buffers, 4096, SCOPE_REMOTE_TCP_WINDOW)) return 1;
    int listener = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (listener < 0) die("socket");
    option(listener, SOL_SOCKET, SO_REUSEADDR, 1);
    option(listener, SOL_SOCKET, SO_SNDBUF, SCOPE_REMOTE_TCP_WINDOW);
    option(listener, SOL_SOCKET, SO_RCVBUF, SCOPE_REMOTE_TCP_WINDOW);
    if (bind(listener, (void *)&addr, sizeof(addr)) || listen(listener, 16))
        die("listen");
    fprintf(stderr, "semantic-tcp ready %s:%ld id=%s blocks=%llu ro=%d\n",
            ip, port, b.id, (unsigned long long)b.blocks, b.ro);
    do {
        int fd;
        do {
            fd = accept4(listener, NULL, NULL, SOCK_CLOEXEC);
        } while (fd < 0 && (errno == EINTR || errno == ECONNABORTED));
        if (fd < 0) die("accept");
        option(fd, IPPROTO_TCP, TCP_NODELAY, 1);
        option(fd, SOL_SOCKET, SO_KEEPALIVE, 1);
        serve(fd, &b, buffers);
        close(fd);
    } while (!once);
    close(listener);
    free(buffers);
    close(b.fd);
    return 0;
}
