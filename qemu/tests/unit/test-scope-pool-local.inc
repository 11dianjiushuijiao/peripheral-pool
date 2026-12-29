/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Appended to the complete production Proxy source by build-scope-pool-local.py.
 * No qemu_init, FPGA realization, device nodes, RDMA or physical MMIO. */
#include <json-c/json.h>

static uint16_t software_sq_tail[2], software_cq_head[2], software_cid;
static const uint64_t software_base = UINT64_C(0x80000000);
static uint64_t software_last_payload;
static uint32_t software_last_length;

static bool software_bar(ScopeProxyState *s, uint32_t offset, uint64_t data, uint8_t size)
{
    return scope_handle_nvme_bar_write(s, offset,
        size == 4 ? scope_pack_dword32_for_offset(data, offset) : data,
        size == 4 ? scope_pack_wstrb4_for_offset(offset) : 0xff, size);
}

static uint64_t software_number(struct json_object *object, const char *key, uint64_t fallback)
{
    struct json_object *value;
    return json_object_object_get_ex(object, key, &value) ? json_object_get_uint64(value) : fallback;
}

static uint16_t software_submit(ScopeProxyState *s, struct json_object *input)
{
    ScopeBackend *be = s->active;
    const char *kind = json_object_get_string(json_object_object_get(input, "kind"));
    uint16_t cid = ++software_cid, qid = 1;
    uint32_t blocks = software_number(input, "blocks", 1);
    uint64_t lba = software_number(input, "lba", 0);
    NvmeCmd cmd = { .cid = cpu_to_le16(cid),
                   .nsid = cpu_to_le32(software_number(input, "nsid", 1)) };
    uint64_t payload = software_base + 0x10000 + (cid % 16) * 0x20000;
    uint32_t length = blocks * (1U << GPOINTER_TO_UINT(
        g_hash_table_lookup(be->ns_lba_shift_map, GUINT_TO_POINTER(1))));
    bool admin = false;
    if (!kind) return 0;
    if (!strcmp(kind, "identify") || !strcmp(kind, "controller")) {
        cmd.opcode = NVME_ADM_CMD_IDENTIFY;
        cmd.cdw10 = cpu_to_le32(software_number(input, "cdw10",
                                               !strcmp(kind, "controller") ? 1 : 0));
        cmd.cdw11 = cpu_to_le32(software_number(input, "cdw11", 0));
        cmd.cdw12 = cpu_to_le32(software_number(input, "cdw12", 0));
        cmd.cdw13 = cpu_to_le32(software_number(input, "cdw13", 0));
        cmd.cdw14 = cpu_to_le32(software_number(input, "cdw14", 0));
        cmd.cdw15 = cpu_to_le32(software_number(input, "cdw15", 0));
        if (!strcmp(kind, "controller")) cmd.nsid = 0;
        length = 4096;
        admin = true;
    } else if (!strcmp(kind, "create-cq")) {
        NvmeCreateCq *cq = (void *)&cmd;
        cmd.opcode = NVME_ADM_CMD_CREATE_CQ; cmd.nsid = 0;
        cq->cqid = cpu_to_le16(1); cq->qsize = cpu_to_le16(7);
        cq->cq_flags = cpu_to_le16(3);
        payload = software_base + 0x4000;
        length = 0; admin = true;
    } else if (!strcmp(kind, "create-sq")) {
        NvmeCreateSq *sq = (void *)&cmd;
        cmd.opcode = NVME_ADM_CMD_CREATE_SQ; cmd.nsid = 0;
        sq->sqid = cpu_to_le16(1); sq->qsize = cpu_to_le16(7);
        sq->sq_flags = cpu_to_le16(1); sq->cqid = cpu_to_le16(1);
        payload = software_base + 0x3000;
        length = 0; admin = true;
    } else if (!strcmp(kind, "flush")) {
        cmd.opcode = NVME_CMD_FLUSH; length = 0;
    } else if (!strcmp(kind, "get-feature") || !strcmp(kind, "set-feature")) {
        cmd.opcode = !strcmp(kind, "get-feature") ? NVME_ADM_CMD_GET_FEATURES :
                                                   NVME_ADM_CMD_SET_FEATURES;
        cmd.nsid = 0;
        cmd.cdw10 = cpu_to_le32(software_number(input, "fid", 0) |
                               (software_number(input, "select", 0) << 8));
        cmd.cdw11 = cpu_to_le32(software_number(input, "value", 0));
        length = 0; admin = true;
    } else if (!strcmp(kind, "read") || !strcmp(kind, "write")) {
        NvmeRwCmd *rw = (void *)&cmd;
        cmd.opcode = !strcmp(kind, "read") ? NVME_CMD_READ : NVME_CMD_WRITE;
        rw->slba = cpu_to_le64(lba);
        rw->nlb = cpu_to_le16(blocks - 1);
        rw->control = cpu_to_le16(software_number(input, "control", 0) |
            (software_number(input, "fua", 0) ? 1U << 14 : 0) |
            (software_number(input, "limited_retry", 0) ? 1U << 15 : 0));
        cmd.cdw13 = cpu_to_le32(software_number(input, "dsmgmt", 0));
    } else {
        cmd.opcode = 0x7f; length = 0;
    }
    qid = admin ? 0 : 1;
    if (length > 65536 || !blocks || cid >= 4096) return 0;
    payload += software_number(input, "prp_offset", 0) % 4096;
    software_last_payload = payload;
    software_last_length = length;
    if (length) {
        uint32_t first = MIN(length, 4096 - (payload & 4095));
        uint64_t next = (payload + 4096) & ~UINT64_C(4095);
        cmd.dptr.prp1 = cpu_to_le64(payload);
        if (length - first <= 4096) {
            cmd.dptr.prp2 = cpu_to_le64(next);
        } else {
            uint64_t list = software_base + 0x600000 + (cid % 16) * 4096;
            uint32_t count = (length - first + 4095) / 4096;
            cmd.dptr.prp2 = cpu_to_le64(list);
            for (uint32_t i = 0; i < count; i++) {
                uint64_t entry = cpu_to_le64(next + i * 4096);
                memcpy(software_ddr + list - software_base + i * 8, &entry, 8);
            }
        }
        memset(software_ddr + payload - software_base, 0, length);
        const char *text = json_object_get_string(json_object_object_get(input, "text"));
        if (text) memcpy(software_ddr + payload - software_base, text, MIN(strlen(text), length));
    } else if (admin) {
        cmd.dptr.prp1 = cpu_to_le64(payload);
    }
    uint16_t slot = software_sq_tail[qid];
    memcpy(software_ddr + be->sq[qid].guest_base - software_base + slot * sizeof(cmd),
           &cmd, sizeof(cmd));
    software_sq_tail[qid] = (slot + 1) % be->sq[qid].depth;
    if (!software_bar(s, SCOPE_NVME_DOORBELL_BASE + 2U * qid * be->doorbell_stride,
                       software_sq_tail[qid], 4)) return 0;
    return cid;
}

static struct json_object *software_complete(ScopeProxyState *s, unsigned qid, bool wait)
{
    ScopeBackend *be = s->active;
    int64_t deadline = g_get_monotonic_time() + 6000000;
    struct json_object *reply = json_object_new_object();
    while (be->cq[qid].shadow_tail == software_cq_head[qid]) {
        scope_remote_backend_poll(s);
        scope_update_virtual_intx(s);
        if (!wait || be->remote_failed_state || g_get_monotonic_time() >= deadline) break;
        g_usleep(1000);
    }
    bool ready = be->cq[qid].shadow_tail != software_cq_head[qid];
    json_object_object_add(reply, "ready", json_object_new_boolean(ready));
    json_object_object_add(reply, "failed", json_object_new_boolean(be->remote_failed_state));
    json_object_object_add(reply, "inflight", json_object_new_int(be->remote_inflight));
    if (ready) {
        NvmeCqe cqe;
        memcpy(&cqe, software_ddr + be->cq[qid].guest_base - software_base +
                     software_cq_head[qid] * sizeof(cqe), sizeof(cqe));
        json_object_object_add(reply, "status", json_object_new_int(le16_to_cpu(cqe.status) >> 1));
        json_object_object_add(reply, "result", json_object_new_uint64(le32_to_cpu(cqe.result)));
        json_object_object_add(reply, "cid", json_object_new_int(le16_to_cpu(cqe.cid)));
        json_object_object_add(reply, "phase", json_object_new_int(le16_to_cpu(cqe.status) & 1));
        json_object_object_add(reply, "interrupt", json_object_new_boolean(s->virtual_intx_level));
        uint8_t *data = software_ddr + software_last_payload - software_base;
        uint64_t blocks;
        memcpy(&blocks, data, sizeof(blocks));
        json_object_object_add(reply, "blocks", json_object_new_uint64(le64_to_cpu(blocks)));
        char *hex = g_malloc(software_last_length * 2 + 1);
        for (uint32_t i = 0; i < software_last_length; i++) snprintf(hex + 2 * i, 3, "%02x", data[i]);
        hex[software_last_length * 2] = 0;
        json_object_object_add(reply, "data_hex", json_object_new_string(hex));
        g_free(hex);
        software_cq_head[qid] = (software_cq_head[qid] + 1) % be->cq[qid].depth;
        software_bar(s, SCOPE_NVME_DOORBELL_BASE + (2U * qid + 1) * be->doorbell_stride,
                     software_cq_head[qid], 4);
    }
    return reply;
}

static bool software_setup(ScopeProxyState *s)
{
    if (!software_bar(s, NVME_REG_AQA, 7U | (7U << 16), 4) ||
        !software_bar(s, NVME_REG_ASQ, software_base + 0x1000, 8) ||
        !software_bar(s, NVME_REG_ACQ, software_base + 0x2000, 8) ||
        !software_bar(s, NVME_REG_CC, 1U | (6U << 16) | (4U << 20), 4)) return false;
    const char *commands[] = { "create-cq", "create-sq" };
    for (unsigned i = 0; i < 2; i++) {
        struct json_object *input = json_object_new_object();
        json_object_object_add(input, "kind", json_object_new_string(commands[i]));
        uint16_t cid = software_submit(s, input);
        json_object_put(input);
        struct json_object *reply = software_complete(s, 0, true);
        bool ok = cid && json_object_get_boolean(json_object_object_get(reply, "ready")) &&
                  json_object_get_int(json_object_object_get(reply, "status")) == 0;
        json_object_put(reply);
        if (!ok) return false;
    }
    return true;
}

int (*qemu_main)(void);
int main(int argc, char **argv)
{
    ScopeProxyState *s = g_new0(ScopeProxyState, 1);
    Error *error = NULL;
    if (argc != 2) return 2;
    s->backend_config = argv[1];
    s->guest_ddr_base = software_base;
    s->guest_ddr_size = sizeof(software_ddr);
    s->bypass_coherent_alias_base = UINT64_C(0x100000000);
    s->fpga_bypass_bar_base = UINT64_C(0x1000000000);
    s->fpga_bypass_bar_size = s->bypass_coherent_alias_base + software_base + sizeof(software_ddr);
    if (!scope_parse_backend_config(s, &error) || s->backend_count != 1) goto failed;
    s->active = s->backends;
    ScopeBackend *be = s->active;
    if (be->transport != SCOPE_TRANSPORT_LOCAL_POOL &&
        be->transport != SCOPE_TRANSPORT_POOL_RDMA) goto failed;
    be->ctrl_page_size = 4096;
    be->ns_lba_shift_map = g_hash_table_new(g_direct_hash, g_direct_equal);
    be->pending_admin_ops = g_new0(ScopePendingAdminOp, SCOPE_ADMIN_CID_SPACE);
    if (!scope_nvme_backend_realize(s, &error) || !software_setup(s)) goto failed;
    printf("{\"event\":\"ready\",\"production_proxy_path\":true,\"rdma\":%s}\n",
           be->transport == SCOPE_TRANSPORT_POOL_RDMA ? "true" : "false");
    fflush(stdout);
    char *line = NULL;
    size_t capacity = 0;
    bool closed = false;
    while (getline(&line, &capacity, stdin) > 0) {
        struct json_object *input = json_tokener_parse(line);
        struct json_object *reply = json_object_new_object();
        const char *op = input ? json_object_get_string(json_object_object_get(input, "op")) : NULL;
        int64_t before = g_get_monotonic_time();
        if (op && (!strcmp(op, "close") || !strcmp(op, "abort"))) {
            be->remote_failed_state |= !strcmp(op, "abort");
            scope_nvme_backend_cleanup(s, be);
            json_object_object_add(reply, "clean", json_object_new_boolean(!be->remote_failed_state));
            closed = true;
        } else if (op && (!strcmp(op, "poll") || !strcmp(op, "complete"))) {
            json_object_put(reply);
            reply = software_complete(s, software_number(input, "qid", 1) ? 1 : 0,
                                      !strcmp(op, "complete"));
        } else if (op && !strcmp(op, "csts")) {
            uint64_t csts = 0;
            scope_handle_nvme_bar_read(s, NVME_REG_CSTS, 4, &csts);
            json_object_object_add(reply, "csts", json_object_new_uint64(scope_extract_dword32(csts, NVME_REG_CSTS)));
        } else if (op && !strcmp(op, "pump")) {
            scope_remote_backend_poll(s);
            scope_update_virtual_intx(s);
            json_object_object_add(reply, "completed", json_object_new_uint64(be->remote_completed));
            json_object_object_add(reply, "inflight", json_object_new_int(be->remote_inflight));
            json_object_object_add(reply, "target_pending", json_object_new_boolean(be->sq[1].remote_target_valid));
            json_object_object_add(reply, "cq_tail", json_object_new_int(be->cq[1].shadow_tail));
        } else if (op && !strcmp(op, "shutdown")) {
            bool ok = software_bar(s, NVME_REG_CC, be->guest_cc | (1U << 14), 4);
            json_object_object_add(reply, "accepted", json_object_new_boolean(ok));
        } else if (op) {
            bool async = !strcmp(op, "submit");
            if (!async) json_object_object_add(input, "kind", json_object_new_string(op));
            uint16_t cid = software_submit(s, input);
            if (!async && cid) {
                const char *kind = json_object_get_string(json_object_object_get(input, "kind"));
                unsigned qid = !strcmp(kind, "identify") || !strcmp(kind, "controller") ||
                               !strcmp(kind, "get-feature") || !strcmp(kind, "set-feature") ? 0 : 1;
                json_object_put(reply);
                reply = software_complete(s, qid, true);
            } else {
                json_object_object_add(reply, "accepted", json_object_new_boolean(cid != 0));
                json_object_object_add(reply, "inflight", json_object_new_int(be->remote_inflight));
            }
        }
        json_object_object_add(reply, "elapsed_us", json_object_new_int64(g_get_monotonic_time() - before));
        puts(json_object_to_json_string_ext(reply, JSON_C_TO_STRING_PLAIN));
        fflush(stdout);
        json_object_put(reply);
        if (input) json_object_put(input);
        if (closed) break;
    }
    free(line);
    if (!closed) {
        be->remote_failed_state = true;
        scope_nvme_backend_cleanup(s, be);
    }
    g_hash_table_destroy(be->ns_lba_shift_map);
    g_free(be->pending_admin_ops);
    g_free(be->pool_open); g_free(be->pool_session_file); g_free(be->pool_agent_socket);
    g_free(s->backends); g_free(s);
    return 0;
failed:
    if (error) { fprintf(stderr, "%s\n", error_get_pretty(error)); error_free(error); }
    if (s->active && s->active->local_pool) scope_nvme_backend_cleanup(s, s->active);
    puts("{\"event\":\"error\"}");
    fflush(stdout);
    return 1;
}
