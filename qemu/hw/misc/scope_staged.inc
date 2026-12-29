/* P5 staged receive ring, exclusive DUT. */
static bool scope_stage_capable(const struct scope_session *a)
{
    const uint32_t required = SCOPE_CAP_STAGED | SCOPE_CAP_RESIDENT;
    return a->version == SCOPE_ABI && (a->caps & required) == required;
}

static bool scope_stage_preflight(int fd, Error **errp)
{
    struct scope_session caps = { .version = SCOPE_ABI };

    if (ioctl(fd, SR_STATUS, &caps) < 0) {
        error_setg_errno(errp, errno, "SCOPE: staged XDMA unavailable or occupied");
        return false;
    }
    if (!scope_stage_capable(&caps) || caps.state != SR_EMPTY || caps.mappings) {
        error_setg(errp, "SCOPE: no resident ring support or nonempty channel");
        return false;
    }
    return true;
}

static bool scope_stage_call(ScopeProxyState *s, unsigned long cmd)
{
    struct scope_session a = s->stage;

    if (ioctl(s->xdma_ctrl_fd, cmd, &a) < 0) {
        return false;
    }
    if (!scope_stage_capable(&a) || !a.generation ||
        (cmd != SR_PREPARE && a.generation != s->stage.generation)) {
        errno = EPROTO;
        return false;
    }
    s->stage = a;
    return true;
}

static bool scope_stage_start(ScopeProxyState *s, Error **errp)
{
    int64_t end = g_get_monotonic_time() + 2000000;
    while (!qatomic_read(&s->stage_rx_ready)) {
        if (g_get_monotonic_time() >= end) {
            error_setg(errp, "SCOPE: RX setup timeout");
            return false;
        }
        g_usleep(100);
    }
    if (!s->dma32_db_map || s->stage.state != SR_PREPARED ||
        !scope_stage_call(s, SR_START) || s->stage.state != SR_ACTIVE ||
        !scope_stage_call(s, SR_STATUS) || s->stage.state != SR_ACTIVE ||
        !s->stage.mappings || !(s->stage.control & 1)) {
        s->stage_hold = true;
        error_setg(errp, "SCOPE: unconfirmed DMA start, automatic recovery blocked");
        return false;
    }
    qatomic_set(&s->stage_run, 1);
    return true;
}

static bool scope_stage_stop(ScopeProxyState *s)
{
    int64_t end = g_get_monotonic_time() + 2000000;

    if (s->stage.state == SR_PREPARED) {
        return true;
    }
    if (s->stage.state != SR_ACTIVE || !scope_stage_call(s, SR_STOP) ||
        s->stage.state != SR_STOPPING) {
        return false;
    }
    while (g_get_monotonic_time() < end) {
        if (!scope_stage_call(s, SR_STATUS)) {
            return false;
        }
        if (s->stage.state == SR_IDLE) {
            return !((s->stage.control | s->stage.status) & 1);
        }
        if (s->stage.state != SR_STOPPING) {
            return false;
        }
        g_usleep(1000);
    }
    return false;
}

static bool scope_stage_release(ScopeProxyState *s)
{
    if (s->stage_hold || !s->dma32_db_owned || s->dma32_db_map ||
        (s->stage.state != SR_IDLE && s->stage.state != SR_PREPARED) ||
        !scope_stage_call(s, SR_RELEASE) || s->stage.state != SR_EMPTY ||
        s->stage.mappings) {
        s->stage_hold = true;
        return false;
    }
    s->dma32_db_owned = false;
    memset(&s->dma32_db, 0, sizeof(s->dma32_db));
    return true;
}

/* Called only after admission closed and the RX worker joined. */
static bool scope_shutdown_backend(ScopeProxyState *s, ScopeBackend *be)
{
    uint32_t cc, csts;
    unsigned q;

    if (be->pending_sq_db.valid || be->admin_outstanding_count ||
        be->remote_inflight || be->remote_failed_state) {
        error_report("SCOPE: backend %u outstanding work at shutdown", be->id);
        return false;
    }
    for (q = 0; q < SCOPE_MAX_NVME_QUEUES; ++q) {
        if (be->sq[q].remote_target_valid) {
            error_report("SCOPE: backend %u pending remote SQ %u", be->id, q);
            return false;
        }
    }
    if (scope_backend_has_transport(be)) {
        /* Normal Linux nvme_shutdown sets CC.SHN=1 while leaving CC.EN=1. */
        return !NVME_CC_EN(be->guest_cc) || NVME_CC_SHN(be->guest_cc) == 1;
    }
    if (!scope_real_bar_read32(s, NVME_REG_CC, &cc) ||
        !scope_real_bar_read32(s, NVME_REG_CSTS, &csts) ||
        cc == UINT32_MAX || csts == UINT32_MAX || NVME_CSTS_CFS(csts)) {
        error_report("SCOPE: invalid NVMe state at shutdown");
        return false;
    }
    SCOPE_PRINTF("[SCOPE STAGED] shutdown backend=%u guest_cc=%#x cc=%#x csts=%#x\n",
                 be->id, be->guest_cc, cc, csts);
    if (!NVME_CC_EN(be->guest_cc)) {
        return !NVME_CC_EN(cc) && !NVME_CSTS_RDY(csts);
    }
    /* Normal Linux shutdown can leave EN and RDY set after SHST=2. */
    if (NVME_CC_SHN(be->guest_cc) != 1 || !NVME_CC_EN(cc) ||
        NVME_CC_SHN(cc) != 1 || NVME_CSTS_SHST(csts) != 2) {
        return false;
    }
    /* This helper writes CC=0 and verifies RDY, CFS and EN. */
    return scope_real_nvme_disable(s, "normal shutdown complete", NULL);
}
