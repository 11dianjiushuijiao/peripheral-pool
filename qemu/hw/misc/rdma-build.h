#include "qemu/osdep.h"
/* D3.1 config-host.h disabled migration RDMA. Enable the SCOPE transport
 * declarations only for the two objects linked with librdmacm. */
#define CONFIG_RDMA 1
