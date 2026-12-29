#ifndef SCOPE_XDMA_SESSION_H
#define SCOPE_XDMA_SESSION_H
#include <linux/types.h>
#include <linux/ioctl.h>
#define SCOPE_ABI 5U
#define SCOPE_CAP_STAGED 1U
#define SCOPE_CAP_RESIDENT 4U
enum scope_ring_state { SR_EMPTY, SR_PREPARED, SR_ACTIVE, SR_STOPPING, SR_IDLE, SR_HOLD };
struct scope_session {
    __u32 version, caps, size, state;
    __u64 generation;
    __u32 mappings, ident, control, status;
};
#define SR_CMD(n) _IOWR('x',(n),struct scope_session)
#define SR_PREPARE SR_CMD(0x30)
#define SR_START   SR_CMD(0x31)
#define SR_STATUS  SR_CMD(0x32)
#define SR_STOP    SR_CMD(0x33)
#define SR_RELEASE SR_CMD(0x34)
#endif
