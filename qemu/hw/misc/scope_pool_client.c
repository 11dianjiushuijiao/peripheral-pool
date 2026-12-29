#include "qemu/osdep.h"
/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "scope_pool_client.h"
#include "scope_pool_block_wire.h"

#include <errno.h>
#include <inttypes.h>
#include <json-c/json.h>
#include <limits.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#define POOL_MAX_MESSAGE (1024U * 1024U)

static int local_error(struct scope_pool_client *c, const char *code, int error)
{
    snprintf(c->error_code, sizeof(c->error_code), "%s", code);
    errno = error;
    return -1;
}

static bool valid_id(const char *text, size_t capacity)
{
    size_t length = strnlen(text, capacity);
    return length && length < capacity;
}

static bool json_id(struct json_object *object, const char *key, char *out,
                    size_t size)
{
    struct json_object *item;
    const char *text;
    size_t length;

    if (!json_object_object_get_ex(object, key, &item) ||
        !json_object_is_type(item, json_type_string)) {
        return false;
    }
    text = json_object_get_string(item);
    length = json_object_get_string_len(item);
    if (!length || length >= size || strlen(text) != length) {
        return false;
    }
    memcpy(out, text, length + 1);
    return true;
}

static bool json_uint(struct json_object *object, const char *key, uint64_t *out)
{
    struct json_object *item;
    if (!json_object_object_get_ex(object, key, &item) ||
        !json_object_is_type(item, json_type_int) || json_object_get_int64(item) < 0) {
        return false;
    }
    *out = json_object_get_uint64(item);
    return true;
}

static struct json_object *credentials_json(struct scope_pool_client *c)
{
    struct json_object *params = json_object_new_object();
    const struct scope_pool_credentials *v = &c->credentials;

#define ADD_CREDENTIAL(name) json_object_object_add(params, #name, json_object_new_string(v->name))
    ADD_CREDENTIAL(consumer_id);
    ADD_CREDENTIAL(allocation_id);
    ADD_CREDENTIAL(session_id);
    ADD_CREDENTIAL(epoch);
    ADD_CREDENTIAL(session_token);
#undef ADD_CREDENTIAL
    if (c->attached) {
        json_object_object_add(params, "binding_id", json_object_new_string(c->binding_id));
    }
    return params;
}

static int64_t pool_now_ms(void)
{
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (int64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

/* One absolute deadline covers connect, every short send and every receive.
 * A peer sending one byte per timeout interval cannot extend this deadline. */
static int pool_wait(int fd, short events, int64_t deadline)
{
    struct pollfd item = { .fd = fd, .events = events };
    for (;;) {
        int64_t remaining = deadline - pool_now_ms();
        int ret;
        if (remaining <= 0) { errno = ETIMEDOUT; return -1; }
        ret = poll(&item, 1, (int)remaining);
        if (ret < 0 && errno == EINTR) continue;
        if (!ret) errno = ETIMEDOUT;
        if (ret <= 0) return -1;
        return 0; /* recv/send reports EOF or the actual socket error. */
    }
}

static int pool_send(int fd, const char *data, size_t length, int64_t deadline)
{
    size_t sent = 0;
    while (sent < length) {
        ssize_t count;
        if (pool_wait(fd, POLLOUT, deadline)) return -1;
        count = send(fd, data + sent, length - sent, MSG_NOSIGNAL);
        if (count < 0 && (errno == EINTR || errno == EAGAIN)) continue;
        if (count <= 0) return -1;
        sent += count;
    }
    return 0;
}

static int pool_receive(int fd, void *buffer, size_t length, int64_t deadline)
{
    size_t received = 0;
    while (received < length) {
        ssize_t count;
        if (pool_wait(fd, POLLIN, deadline)) return -1;
        count = recv(fd, (uint8_t *)buffer + received, length - received, 0);
        if (count < 0 && (errno == EAGAIN || errno == EINTR)) continue;
        if (count <= 0) return -1;
        received += count;
    }
    return 0;
}

void scope_pool_transport_close(struct scope_pool_client *c)
{
    if (c->persistent_fd >= 0) close(c->persistent_fd);
    c->persistent_fd = -1;
    c->persistent_active = c->persistent_requested = false;
}

/* Block-v1 codec over a test stream or message transport. Metadata is bounded JSON; block data is
 * binary. No NVMe opcode or physical offset crosses this interface. Consumes
 * params, just like the legacy JSON RPC below; never replays unknown I/O. */
static int pool_block_rpc(struct scope_pool_client *c, const char *method,
    struct json_object *params, struct json_object **result,
    const void *payload, uint32_t payload_size, void *read_data, uint32_t read_size)
{
    struct sockaddr_un address = { .sun_family = AF_UNIX };
    struct json_tokener *parser = NULL;
    struct json_object *reply = NULL;
    uint8_t header[IOPB_HEADER];
    uint8_t *body = NULL, *wire = NULL, *rdma_reply = NULL;
    uint16_t operation = !strcmp(method, "scope_attach") ? IOPB_BIND :
        !strcmp(method, "read") ? IOPB_READ : !strcmp(method, "write") ? IOPB_WRITE :
        !strcmp(method, "flush") ? IOPB_FLUSH : !strcmp(method, "scope_detach") ? IOPB_CLOSE : 0;
    const char *metadata = json_object_to_json_string_ext(params, JSON_C_TO_STRING_PLAIN);
    size_t meta_length = strlen(metadata);
    uint32_t meta_size, data_size;
    uint64_t sequence = ++c->wire_sequence;
    int64_t deadline = pool_now_ms() + c->timeout_ms;
    int fd = -1, ret = -1;
    bool keep = c->persistent_active || (c->persistent_requested && operation == IOPB_BIND);
    size_t reply_length = 0;
    *result = NULL;
    if (!operation || !sequence || meta_length > IOPB_META_MAX || payload_size > IOPB_DATA_MAX) {
        local_error(c, "INVALID", EINVAL);
        goto out;
    }
    iopb_header(header, operation, 0, 0, sequence, meta_length, payload_size);
    if (c->exchange) {
        size_t request_length = sizeof(header) + meta_length + payload_size;
        wire = malloc(request_length);
        rdma_reply = malloc(IOPB_FRAME_MAX);
        if (!wire || !rdma_reply) goto unknown;
        memcpy(wire, header, sizeof(header));
        memcpy(wire + sizeof(header), metadata, meta_length);
        if (payload_size) memcpy(wire + sizeof(header) + meta_length, payload, payload_size);
        int received = c->exchange(c->exchange_opaque, wire, request_length, rdma_reply,
                                   IOPB_FRAME_MAX, c->timeout_ms);
        if (received < 0) goto unknown;
        if ((size_t)received < sizeof(header) || (size_t)received > IOPB_FRAME_MAX) goto protocol;
        memcpy(header, rdma_reply, sizeof(header));
        reply_length = received - sizeof(header);
    } else {
        fd = keep ? c->persistent_fd : -1;
        if (fd < 0) {
            fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
            if (fd < 0) goto unknown;
            if (keep) c->persistent_fd = fd;
            memcpy(address.sun_path, c->endpoint, strlen(c->endpoint) + 1);
            if (connect(fd, (struct sockaddr *)&address, sizeof(address))) {
                int error = 0;
                socklen_t length = sizeof(error);
                if (errno != EINPROGRESS || pool_wait(fd, POLLOUT, deadline) ||
                    getsockopt(fd, SOL_SOCKET, SO_ERROR, &error, &length) || error) goto unknown;
            }
        }
        if (pool_send(fd, (char *)header, sizeof(header), deadline) ||
            pool_send(fd, metadata, meta_length, deadline) ||
            pool_send(fd, payload, payload_size, deadline) ||
            pool_receive(fd, header, sizeof(header), deadline)) goto unknown;
    }
    if (iopb_validate(header, sizeof(header), 1) ||
        iopb_load(header + 6, 2) != operation || iopb_load(header + 16, 8) != sequence) goto protocol;
    meta_size = iopb_load(header + 24, 4);
    data_size = iopb_load(header + 28, 4);
    if ((iopb_load(header + 8, 4) && data_size) ||
        (!iopb_load(header + 8, 4) && data_size != read_size)) goto protocol;
    if (rdma_reply) {
        if (reply_length != (size_t)meta_size + data_size) goto protocol;
        body = rdma_reply + sizeof(header);
    } else {
        body = malloc((size_t)meta_size + data_size);
        if (!body) goto unknown;
        if (pool_receive(fd, body, (size_t)meta_size + data_size, deadline)) goto unknown;
    }
    parser = json_tokener_new();
    if (!parser) goto unknown;
    reply = json_tokener_parse_ex(parser, (char *)body, meta_size);
    if (!reply || !json_object_is_type(reply, json_type_object) ||
        json_tokener_get_error(parser) != json_tokener_success ||
        json_tokener_get_parse_end(parser) != meta_size) goto protocol;
    if (iopb_load(header + 8, 4)) {
        if (!json_id(reply, "code", c->error_code, sizeof(c->error_code))) goto protocol;
        if (!strcmp(c->error_code, "IO_ERROR") || !strcmp(c->error_code, "INTERNAL") ||
            !strcmp(c->error_code, "UNAVAILABLE") || !strcmp(c->error_code, "PROTOCOL")) c->uncertain = true;
        errno = EIO;
        goto out;
    }
    if (read_size) memcpy(read_data, body + meta_size, read_size);
    *result = json_object_get(reply);
    c->error_code[0] = 0;
    ret = 0;
    goto out;
protocol:
    c->uncertain = true;
    local_error(c, "PROTOCOL", EPROTO);
    goto out;
unknown:
    c->uncertain = true;
    local_error(c, "UNAVAILABLE", EIO);
out:
    if (keep && c->uncertain) scope_pool_transport_close(c);
    else if (!keep && fd >= 0) close(fd);
    if (parser) json_tokener_free(parser);
    if (reply) json_object_put(reply);
    json_object_put(params);
    if (!rdma_reply) free(body);
    free(rdma_reply);
    free(wire);
    return ret;
}

/* Consumes params. Returns an owned reference to result on success. */
static int pool_rpc(struct scope_pool_client *c, const char *method,
                    struct json_object *params, struct json_object **result)
{
    if (c->block_wire) return pool_block_rpc(c, method, params, result, NULL, 0, NULL, 0);
    struct sockaddr_un address = { .sun_family = AF_UNIX };
    struct json_object *request = json_object_new_object();
    struct json_object *response = NULL, *ok, *error, *value;
    struct json_tokener *tokener = NULL;
    const char *wire;
    char *buffer = NULL;
    size_t length, received = 0;
    int64_t deadline = pool_now_ms() + c->timeout_ms;
    int fd = -1, ret = -1;

    *result = NULL;
    json_object_object_add(request, "method", json_object_new_string(method));
    json_object_object_add(request, "params", params);
    wire = json_object_to_json_string_ext(request, JSON_C_TO_STRING_PLAIN);
    length = strlen(wire);
    buffer = malloc(POOL_MAX_MESSAGE + 1);
    if (!buffer || length >= POOL_MAX_MESSAGE) {
        local_error(c, "LOCAL", ENOMEM);
        goto out;
    }
    fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (fd < 0) {
        goto unknown;
    }
    memcpy(address.sun_path, c->endpoint, strlen(c->endpoint) + 1);
    if (connect(fd, (struct sockaddr *)&address, sizeof(address))) {
        int socket_error = 0;
        socklen_t error_length = sizeof(socket_error);
        if (errno != EINPROGRESS || pool_wait(fd, POLLOUT, deadline) ||
            getsockopt(fd, SOL_SOCKET, SO_ERROR, &socket_error, &error_length) || socket_error) goto unknown;
    }
    if (pool_send(fd, wire, length, deadline) || pool_send(fd, "\n", 1, deadline)) goto unknown;
    while (received < POOL_MAX_MESSAGE) {
        if (pool_wait(fd, POLLIN, deadline)) goto unknown;
        ssize_t n = recv(fd, buffer + received, POOL_MAX_MESSAGE - received, 0);
        if (n < 0 && (errno == EINTR || errno == EAGAIN)) continue;
        if (n <= 0) goto unknown;
        received += n;
        if (memchr(buffer, '\n', received)) break;
    }
    if (!received || buffer[received - 1] != '\n' ||
        memchr(buffer, '\n', received - 1)) goto protocol_error;
    buffer[received] = 0;
    tokener = json_tokener_new();
    if (!tokener) goto unknown;
    response = json_tokener_parse_ex(tokener, buffer, received);
    if (json_tokener_get_error(tokener) != json_tokener_success ||
        !response || !json_object_is_type(response, json_type_object) ||
        json_tokener_get_parse_end(tokener) != received ||
        !json_object_object_get_ex(response, "ok", &ok) ||
        !json_object_is_type(ok, json_type_boolean)) goto protocol_error;
    if (!json_object_get_boolean(ok)) {
        if (!json_object_object_get_ex(response, "error", &error) ||
            !json_id(error, "code", c->error_code, sizeof(c->error_code))) goto protocol_error;
        if (!strcmp(c->error_code, "IO_ERROR") || !strcmp(c->error_code, "INTERNAL") ||
            !strcmp(c->error_code, "UNAVAILABLE") || !strcmp(c->error_code, "PROTOCOL")) {
            c->uncertain = true;
        }
        errno = EIO;
        goto out;
    }
    if (!json_object_object_get_ex(response, "result", &value) ||
        !json_object_is_type(value, json_type_object)) goto protocol_error;
    *result = json_object_get(value);
    c->error_code[0] = 0;
    ret = 0;
    goto out;
protocol_error:
    c->uncertain = true;
    local_error(c, "PROTOCOL", EPROTO);
    goto out;
unknown:
    c->uncertain = true;
    local_error(c, "UNAVAILABLE", EIO);
out:
    if (fd >= 0) close(fd);
    if (response) json_object_put(response);
    if (tokener) json_tokener_free(tokener);
    json_object_put(request);
    free(buffer);
    return ret;
}

static int pool_attach_transport(struct scope_pool_client *c, const char *endpoint,
                      const struct scope_pool_credentials *credentials,
                      const char *operation_id, uint32_t timeout_ms, bool block_wire,
                      scope_pool_exchange_fn exchange, void *opaque, bool persistent)
{
    struct json_object *params, *result = NULL, *view, *features, *flush;
    char allocation[SCOPE_POOL_ID_SIZE], access[32];
    uint64_t blocks, size;

    memset(c, 0, sizeof(*c));
    c->persistent_fd = -1;
    c->persistent_requested = persistent;
    c->block_wire = block_wire;
    c->exchange = exchange;
    c->exchange_opaque = opaque;
    if (!timeout_ms || timeout_ms > 30000 ||
        (!exchange && (!endpoint || endpoint[0] != '/' || strlen(endpoint) >= sizeof(c->endpoint))) ||
        !credentials || !operation_id || !valid_id(operation_id, SCOPE_POOL_ID_SIZE) ||
        !valid_id(credentials->consumer_id, SCOPE_POOL_ID_SIZE) ||
        !valid_id(credentials->allocation_id, SCOPE_POOL_ID_SIZE) ||
        !valid_id(credentials->session_id, SCOPE_POOL_ID_SIZE) ||
        !valid_id(credentials->epoch, SCOPE_POOL_ID_SIZE) ||
        !valid_id(credentials->session_token, SCOPE_POOL_ID_SIZE)) {
        return local_error(c, "INVALID", EINVAL);
    }
    if (!exchange) strcpy(c->endpoint, endpoint);
    c->timeout_ms = timeout_ms;
    c->credentials = *credentials;
    for (unsigned attempt = 0; attempt < 2; attempt++) {
        /* No ordinary I/O has started. Clear only the initial BIND's
         * unknown reply before its idempotent retry; otherwise the transport
         * would close even the successful retry while retiring that RPC. */
        if (attempt) c->uncertain = false;
        params = credentials_json(c);
        json_object_object_add(params, "op_id", json_object_new_string(operation_id));
        if (persistent) {
            c->persistent_requested = true; /* only the initial idempotent BIND may retry */
            json_object_object_add(params, "persistent_qd1", json_object_new_boolean(true));
        }
        if (!pool_rpc(c, "scope_attach", params, &result)) break;
        /* Only attachment is idempotent. Never replay block I/O. */
        if (strcmp(c->error_code, "UNAVAILABLE") || attempt) return -1;
    }
    if (!json_id(result, "binding_id", c->binding_id, sizeof(c->binding_id))) goto invalid;
    c->attached = true; /* A hold exists even if the reply view proves invalid. */
    if (!json_id(result, "resource_id", c->resource_id, sizeof(c->resource_id)) ||
        !json_id(result, "allocation_id", allocation, sizeof(allocation)) ||
        strcmp(allocation, credentials->allocation_id) ||
        !json_object_object_get_ex(result, "view", &view) ||
        !json_uint(view, "block_count", &blocks) || !blocks ||
        !json_uint(view, "block_size", &size) || size < 512 || size > 4096 ||
        (size & (size - 1)) || blocks > INT64_MAX / size ||
        !json_id(view, "access", access, sizeof(access)) ||
        (strcmp(access, "read-only") && strcmp(access, "read-write"))) goto invalid;
    c->block_count = blocks;
    c->block_size = size;
    c->writable = !strcmp(access, "read-write");
    if (c->writable &&
        (!json_object_object_get_ex(view, "features", &features) ||
         !json_object_object_get_ex(features, "flush", &flush) ||
         !json_object_is_type(flush, json_type_boolean) || !json_object_get_boolean(flush))) goto invalid;
    c->uncertain = false; /* Idempotent attach recovered a previously lost reply. */
    if (persistent) {
        struct json_object *caps, *enabled;
        c->persistent_active = json_object_object_get_ex(result, "transport_capabilities", &caps) &&
            json_object_is_type(caps, json_type_object) &&
            json_object_object_get_ex(caps, "persistent_qd1", &enabled) &&
            json_object_is_type(enabled, json_type_boolean) && json_object_get_boolean(enabled);
        if (!c->persistent_active) scope_pool_transport_close(c); /* unary fallback, no I/O yet */
    }
    json_object_put(result);
    return 0;
invalid:
    c->uncertain = true;
    scope_pool_transport_close(c);
    json_object_put(result);
    return local_error(c, "PROTOCOL", EPROTO);
}

int scope_pool_attach_timeout(struct scope_pool_client *c, const char *endpoint,
                      const struct scope_pool_credentials *credentials,
                      const char *operation_id, uint32_t timeout_ms)
{
    return pool_attach_transport(c, endpoint, credentials, operation_id, timeout_ms, false, NULL, NULL, false);
}

int scope_pool_attach_block_sim(struct scope_pool_client *c, const char *endpoint,
                      const struct scope_pool_credentials *credentials,
                      const char *operation_id, uint32_t timeout_ms)
{
    return pool_attach_transport(c, endpoint, credentials, operation_id, timeout_ms, true, NULL, NULL, false);
}

int scope_pool_attach_unix(struct scope_pool_client *c, const char *endpoint,
                      const struct scope_pool_credentials *credentials,
                      const char *operation_id, uint32_t timeout_ms)
{
    if (c->attached || c->uncertain) return local_error(c, "CLOSED", EIO);
    int ret = pool_attach_transport(c, endpoint, credentials, operation_id, timeout_ms, true, NULL, NULL, true);
    if (ret) scope_pool_transport_close(c);
    return ret;
}

int scope_pool_attach_block_exchange(struct scope_pool_client *c,
                      const struct scope_pool_credentials *credentials,
                      const char *operation_id, uint32_t timeout_ms,
                      scope_pool_exchange_fn exchange, void *opaque)
{
    return pool_attach_transport(c, NULL, credentials, operation_id, timeout_ms, true, exchange, opaque, false);
}

int scope_pool_attach(struct scope_pool_client *c, const char *endpoint,
                      const struct scope_pool_credentials *credentials,
                      const char *operation_id)
{
    return scope_pool_attach_timeout(c, endpoint, credentials, operation_id, 5000);
}

static struct json_object *io_params(struct scope_pool_client *c, char request_id[64])
{
    struct json_object *params = credentials_json(c);
    snprintf(request_id, 64, "scope-%" PRIu64, ++c->request_sequence);
    json_object_object_add(params, "request_id", json_object_new_string(request_id));
    return params;
}

static bool valid_completion(struct scope_pool_client *c, struct json_object *result,
                             const char *request_id, uint32_t length)
{
    char request[129], session[129], epoch[129];
    uint64_t bytes;
    return json_uint(result, "bytes", &bytes) && bytes == length &&
           json_id(result, "request_id", request, sizeof(request)) && !strcmp(request, request_id) &&
           json_id(result, "session_id", session, sizeof(session)) && !strcmp(session, c->credentials.session_id) &&
           json_id(result, "epoch", epoch, sizeof(epoch)) && !strcmp(epoch, c->credentials.epoch);
}

static int pool_io(struct scope_pool_client *c, bool write, uint64_t lba,
                   uint32_t blocks, void *data, uint32_t length, bool fua)
{
    static const char hex[] = "0123456789abcdef";
    struct json_object *params, *result = NULL, *raw;
    char request_id[64];
    char *encoded = NULL;
    uint32_t i;
    int ret;

    if (!c->attached || c->uncertain || !blocks || !data ||
        length > SCOPE_POOL_MAX_IO || (uint64_t)blocks * c->block_size != length ||
        blocks > c->block_count || lba > c->block_count - blocks) {
        return local_error(c, "RANGE", ERANGE);
    }
    if (write && !c->writable) return local_error(c, "READ_ONLY", EACCES);
    c->io_started = true;
    params = io_params(c, request_id);
    json_object_object_add(params, "lba", json_object_new_uint64(lba));
    json_object_object_add(params, "block_count", json_object_new_int64(blocks));
    if (c->block_wire) {
        if (write) json_object_object_add(params, "fua", json_object_new_boolean(fua));
        ret = pool_block_rpc(c, write ? "write" : "read", params, &result,
                             write ? data : NULL, write ? length : 0,
                             write ? NULL : data, write ? 0 : length);
        if (ret) return ret;
        if (!valid_completion(c, result, request_id, length)) {
            c->uncertain = true;
            ret = local_error(c, "PROTOCOL", EPROTO);
        }
        json_object_put(result);
        return ret;
    }
    if (write) {
        encoded = malloc((size_t)length * 2 + 1);
        if (!encoded) { json_object_put(params); return local_error(c, "LOCAL", ENOMEM); }
        for (i = 0; i < length; i++) {
            encoded[2 * i] = hex[((uint8_t *)data)[i] >> 4];
            encoded[2 * i + 1] = hex[((uint8_t *)data)[i] & 15];
        }
        encoded[2 * length] = 0;
        json_object_object_add(params, "data_hex", json_object_new_string(encoded));
        json_object_object_add(params, "fua", json_object_new_boolean(fua));
        free(encoded);
    }
    ret = pool_rpc(c, write ? "write" : "read", params, &result);
    if (ret) return ret;
    if (!valid_completion(c, result, request_id, length)) goto invalid;
    if (!write) {
        const char *text;
        if (!json_object_object_get_ex(result, "data_hex", &raw) ||
            !json_object_is_type(raw, json_type_string) ||
            (uint32_t)json_object_get_string_len(raw) != length * 2) goto invalid;
        text = json_object_get_string(raw);
        for (i = 0; i < length; i++) {
            const char *a = strchr(hex, text[2 * i]);
            const char *b = strchr(hex, text[2 * i + 1]);
            if (!text[2 * i] || !text[2 * i + 1] || !a || !b) goto invalid;
            ((uint8_t *)data)[i] = ((a - hex) << 4) | (b - hex);
        }
    }
    json_object_put(result);
    return 0;
invalid:
    c->uncertain = true;
    json_object_put(result);
    return local_error(c, "PROTOCOL", EPROTO);
}

int scope_pool_read(struct scope_pool_client *c, uint64_t lba,
                    uint32_t blocks, void *data, uint32_t length)
{
    return pool_io(c, false, lba, blocks, data, length, false);
}

int scope_pool_write(struct scope_pool_client *c, uint64_t lba,
                     uint32_t blocks, const void *data, uint32_t length, bool fua)
{
    return pool_io(c, true, lba, blocks, (void *)data, length, fua);
}

int scope_pool_flush(struct scope_pool_client *c)
{
    struct json_object *params, *result = NULL;
    char request_id[64];
    int ret;
    if (!c->attached || c->uncertain) return local_error(c, "CLOSED", EBADF);
    if (!c->writable) return local_error(c, "READ_ONLY", EACCES);
    c->io_started = true;
    params = io_params(c, request_id);
    ret = pool_rpc(c, "flush", params, &result);
    if (ret) return ret;
    if (!valid_completion(c, result, request_id, 0)) {
        c->uncertain = true;
        ret = local_error(c, "PROTOCOL", EPROTO);
    }
    json_object_put(result);
    return ret;
}

int scope_pool_detach(struct scope_pool_client *c, bool clean)
{
    struct json_object *params, *result = NULL;
    char state[32];
    int ret;
    bool safe = clean && !c->uncertain;
    if (!c->attached) return 0;
    scope_pool_transport_close(c); /* data transport stops before unary authenticated detach */
    params = credentials_json(c);
    json_object_object_add(params, "clean", json_object_new_boolean(safe));
    ret = pool_rpc(c, "scope_detach", params, &result);
    if (!ret) {
        if (!json_id(result, "state", state, sizeof(state)) ||
            strcmp(state, safe ? "DETACHED" : "FAILED")) {
            c->uncertain = true;
            ret = local_error(c, "PROTOCOL", EPROTO);
        } else if (safe) {
            c->attached = false;
        }
    }
    if (result) json_object_put(result);
    return !ret && clean && !safe ? local_error(c, "UNSAFE", EIO) : ret;
}
