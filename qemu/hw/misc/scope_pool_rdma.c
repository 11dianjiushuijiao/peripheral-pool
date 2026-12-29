#include "qemu/osdep.h"
#define IOPOOL_RDMA_CLIENT_ONLY
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <rdma/rdma_cma.h>
#include <rdma/rdma_verbs.h>
#include <stdlib.h>
#include <time.h>

#include "scope_pool_block_wire.h"
#include "scope_pool_rdma.h"

#ifndef IOPOOL_RDMA_CLIENT_ONLY
struct listener {
    struct rdma_event_channel *events;
    struct rdma_cm_id *id;
    struct in_addr peer;
};
#endif

struct connection {
    struct rdma_event_channel *events;
    struct rdma_cm_id *id;
    struct ibv_mr *rx_mr, *tx_mr;
    int64_t deadline;
    uint8_t rx[IOPB_FRAME_MAX], tx[IOPB_FRAME_MAX];
};

static int failed(int error)
{
    errno = error;
    return -1;
}

static int64_t now_ms(void)
{
    struct timespec value;

    clock_gettime(CLOCK_MONOTONIC, &value);
    return (int64_t)value.tv_sec * 1000 + value.tv_nsec / 1000000;
}

static int address(struct sockaddr_in *addr, const char *ip, unsigned port)
{
    memset(addr, 0, sizeof(*addr));
    addr->sin_family = AF_INET;
    addr->sin_port = htons(port);
    if (port > UINT16_MAX || inet_pton(AF_INET, ip, &addr->sin_addr) != 1 ||
        addr->sin_addr.s_addr == INADDR_ANY) {
        return failed(EINVAL);
    }
    return 0;
}

static struct rdma_event_channel *create_events(void)
{
    struct rdma_event_channel *events = rdma_create_event_channel();
    if (!events) {
        return NULL;
    }
    int flags = fcntl(events->fd, F_GETFL);
    if (flags < 0 || fcntl(events->fd, F_SETFL, flags | O_NONBLOCK) < 0) {
        int saved = errno;
        rdma_destroy_event_channel(events);
        errno = saved;
        return NULL;
    }
    return events;
}

static int next_event(struct rdma_event_channel *channel, int64_t deadline,
                      struct rdma_cm_event **event)
{
    struct pollfd pending = { .fd = channel->fd, .events = POLLIN };

    for (;;) {
        int64_t remaining = deadline - now_ms();
        if (remaining <= 0) {
            return failed(ETIMEDOUT);
        }
        int ready = poll(&pending, 1, (int)remaining);
        if (ready < 0 && errno == EINTR) {
            continue;
        }
        if (ready < 0) {
            return -1;
        }
        if (ready == 0) {
            return failed(ETIMEDOUT);
        }
        if (!(pending.revents & POLLIN)) {
            return failed(EIO);
        }
        int result = rdma_get_cm_event(channel, event);
        if (result == 0 || (errno != EAGAIN && errno != EINTR)) {
            return result;
        }
    }
}

static int expect_event(struct connection *conn, enum rdma_cm_event_type expected)
{
    struct rdma_cm_event *event;

    if (next_event(conn->events, conn->deadline, &event)) {
        return -1;
    }
    enum rdma_cm_event_type type = event->event;
    int status = event->status;
    rdma_ack_cm_event(event);
    if (type != expected || status) {
        return failed(status < 0 ? -status : ECONNRESET);
    }
    return 0;
}

static void close_connection(struct connection *conn)
{
    if (!conn) {
        return;
    }
    int saved = errno;
    if (conn->id && conn->id->qp) {
        rdma_destroy_qp(conn->id);
    }
    if (conn->tx_mr) {
        ibv_dereg_mr(conn->tx_mr);
    }
    if (conn->rx_mr) {
        ibv_dereg_mr(conn->rx_mr);
    }
    if (conn->id) {
        rdma_destroy_id(conn->id);
    }
    if (conn->events) {
        rdma_destroy_event_channel(conn->events);
    }
    free(conn);
    errno = saved;
}

#ifndef IOPOOL_RDMA_CLIENT_ONLY
void iopool_rdma_close(struct connection *conn)
{
    close_connection(conn);
}

void iopool_rdma_stop(struct listener *listener)
{
    if (!listener) {
        return;
    }
    int saved = errno;
    if (listener->id) {
        rdma_destroy_id(listener->id);
    }
    if (listener->events) {
        rdma_destroy_event_channel(listener->events);
    }
    free(listener);
    errno = saved;
}

unsigned iopool_rdma_abi(void)
{
    return IOPB_VERSION;
}

struct listener *iopool_rdma_listen(const char *ip, unsigned port, const char *peer,
                                  unsigned backlog)
{
    struct sockaddr_in local, remote;
    if (!port || !backlog || backlog > 256) {
        failed(EINVAL);
        return NULL;
    }
    if (address(&local, ip, port) || address(&remote, peer, 0)) {
        return NULL;
    }
    struct listener *listener = calloc(1, sizeof(*listener));
    if (!listener) {
        return NULL;
    }
    listener->peer = remote.sin_addr;
    listener->events = create_events();
    if (!listener->events ||
        rdma_create_id(listener->events, &listener->id, NULL, RDMA_PS_TCP) ||
        rdma_bind_addr(listener->id, (struct sockaddr *)&local) ||
        rdma_listen(listener->id, (int)backlog)) {
        iopool_rdma_stop(listener);
        return NULL;
    }
    return listener;
}

struct connection *iopool_rdma_accept(struct listener *listener, unsigned poll_ms,
                                     unsigned timeout_ms)
{
    struct rdma_cm_event *event;
    if (!poll_ms || poll_ms > 60000 || !timeout_ms || timeout_ms > 60000) {
        failed(EINVAL);
        return NULL;
    }
    if (next_event(listener->events, now_ms() + poll_ms, &event)) {
        return NULL;
    }
    if (event->event != RDMA_CM_EVENT_CONNECT_REQUEST) {
        rdma_ack_cm_event(event);
        failed(EAGAIN);
        return NULL;
    }
    struct rdma_cm_id *id = event->id;
    rdma_ack_cm_event(event);
    const struct sockaddr_in *remote = (const struct sockaddr_in *)rdma_get_peer_addr(id);
    if (remote->sin_family != AF_INET || remote->sin_addr.s_addr != listener->peer.s_addr) {
        rdma_reject(id, NULL, 0);
        rdma_destroy_id(id);
        failed(EACCES);
        return NULL;
    }
    struct connection *conn = calloc(1, sizeof(*conn));
    if (!conn) {
        int saved = errno;
        rdma_destroy_id(id);
        errno = saved;
        return NULL;
    }
    conn->id = id;
    conn->deadline = now_ms() + timeout_ms;
    conn->events = create_events();
    if (!conn->events || rdma_migrate_id(id, conn->events)) {
        iopool_rdma_close(conn);
        return NULL;
    }
    return conn;
}
#endif

static int setup_qp(struct connection *conn)
{
    struct ibv_qp_init_attr attr = {
        .qp_type = IBV_QPT_RC,
        .cap = { .max_send_wr = 1, .max_recv_wr = 1,
                 .max_send_sge = 1, .max_recv_sge = 1 },
    };
    if (rdma_create_qp(conn->id, NULL, &attr)) {
        return -1;
    }
    conn->rx_mr = ibv_reg_mr(conn->id->pd, conn->rx, sizeof(conn->rx), IBV_ACCESS_LOCAL_WRITE);
    if (!conn->rx_mr) {
        return -1;
    }
    conn->tx_mr = ibv_reg_mr(conn->id->pd, conn->tx, sizeof(conn->tx), 0);
    if (!conn->tx_mr) {
        return -1;
    }
    return rdma_post_recv(conn->id, conn, conn->rx, sizeof(conn->rx), conn->rx_mr);
}

static int wait_completion(struct connection *conn, struct ibv_cq *queue,
                           enum ibv_wc_opcode opcode)
{
    struct pollfd pending = { .fd = conn->events->fd, .events = POLLIN };
    struct ibv_wc completion;
    int ready = 0;
    for (;;) {
        int count = ibv_poll_cq(queue, 1, &completion);
        if (count < 0) {
            return failed(EIO);
        }
        if (count) {
            if (completion.status != IBV_WC_SUCCESS || completion.opcode != opcode ||
                completion.wr_id != (uintptr_t)conn) {
                return failed(EIO);
            }
            return opcode == IBV_WC_RECV ? (int)completion.byte_len : 0;
        }
        if (ready > 0) {
            return failed(ECONNRESET);
        }
        if (now_ms() >= conn->deadline) {
            return failed(ETIMEDOUT);
        }
        ready = poll(&pending, 1, 1);
        if (ready < 0 && errno != EINTR) {
            return -1;
        }
    }
}

static int receive(struct connection *conn, uint8_t *data, size_t capacity)
{
    int size = wait_completion(conn, conn->id->recv_cq, IBV_WC_RECV);
    if (size < 0) {
        return -1;
    }
    if ((size_t)size > capacity || (size_t)size > sizeof(conn->rx) || (size_t)size < IOPB_HEADER) {
        return failed(EMSGSIZE);
    }
    memcpy(data, conn->rx, size);
    return size;
}

static int transmit(struct connection *conn, const uint8_t *data, size_t size)
{
    if (size < IOPB_HEADER || size > sizeof(conn->tx)) {
        return failed(EMSGSIZE);
    }
    if (now_ms() >= conn->deadline) {
        return failed(ETIMEDOUT);
    }
    memcpy(conn->tx, data, size);
    if (rdma_post_send(conn->id, conn, conn->tx, size, conn->tx_mr, IBV_SEND_SIGNALED)) {
        return -1;
    }
    return wait_completion(conn, conn->id->send_cq, IBV_WC_SEND);
}

#ifndef IOPOOL_RDMA_CLIENT_ONLY
int iopool_rdma_receive(struct connection *conn, uint8_t *data, size_t capacity)
{
    if (setup_qp(conn) || rdma_accept(conn->id, NULL) ||
        expect_event(conn, RDMA_CM_EVENT_ESTABLISHED)) {
        return -1;
    }
    return receive(conn, data, capacity);
}

int iopool_rdma_reply(struct connection *conn, const uint8_t *data, size_t size)
{
    if (transmit(conn, data, size) || expect_event(conn, RDMA_CM_EVENT_DISCONNECTED)) {
        return -1;
    }
    return rdma_disconnect(conn->id);
}
#endif

int iopool_rdma_exchange(const char *ip, unsigned port, const char *source,
                        const uint8_t *request, size_t request_size,
                        uint8_t *reply, size_t capacity, unsigned timeout_ms)
{
    struct sockaddr_in local, remote;
    if (!port || !timeout_ms || timeout_ms > 60000) {
        return failed(EINVAL);
    }
    if (address(&local, source, 0) || address(&remote, ip, port)) {
        return -1;
    }
    struct connection *conn = calloc(1, sizeof(*conn));
    if (!conn) {
        return -1;
    }
    conn->deadline = now_ms() + timeout_ms;
    conn->events = create_events();
    int result = -1;
    if (conn->events &&
        !rdma_create_id(conn->events, &conn->id, NULL, RDMA_PS_TCP) &&
        !rdma_resolve_addr(conn->id, (struct sockaddr *)&local, (struct sockaddr *)&remote,
                           (int)timeout_ms) &&
        !expect_event(conn, RDMA_CM_EVENT_ADDR_RESOLVED) &&
        !rdma_resolve_route(conn->id, (int)timeout_ms) &&
        !expect_event(conn, RDMA_CM_EVENT_ROUTE_RESOLVED) &&
        !setup_qp(conn) && !rdma_connect(conn->id, NULL) &&
        !expect_event(conn, RDMA_CM_EVENT_ESTABLISHED) &&
        !transmit(conn, request, request_size)) {
        result = receive(conn, reply, capacity);
        int saved = errno;
        if (!rdma_disconnect(conn->id)) {
            expect_event(conn, RDMA_CM_EVENT_DISCONNECTED);
        }
        errno = saved;
    }
    close_connection(conn);
    return result;
}
