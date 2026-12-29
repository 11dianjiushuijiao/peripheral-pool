"""Replay the observed CC/CSTS against actual proxy cleanup logic, no device access."""
from pathlib import Path
import subprocess,tempfile
root=Path(__file__).resolve().parents[1]
src=(root/'proxy/scope_fpga_vswitch.c').read_text()
inc=(root/'proxy/scope_staged.inc').read_text()
start=src.index('    if (s->dma32_db_owned && !s->stage_hold && s->stage.state == SR_ACTIVE)')
code=r"""
#include <assert.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdio.h>
#define SCOPE_MAX_NVME_QUEUES 2
#define NVME_REG_CC 20
#define NVME_REG_CSTS 28
#define NVME_CC_EN(x) ((x)&1)
#define NVME_CC_SHN(x) (((x)>>14)&3)
#define NVME_CSTS_RDY(x) ((x)&1)
#define NVME_CSTS_CFS(x) (((x)>>1)&1)
#define NVME_CSTS_SHST(x) (((x)>>2)&3)
#define SCOPE_PRINTF(...)
#define error_report(...)
#define SR_ACTIVE 2
typedef struct {
 unsigned id,guest_cc,admin_outstanding_count,remote_inflight,remote_failed_state,remote;
 struct {int valid;} pending_sq_db;
 struct {int remote_target_valid;} sq[2];
} ScopeBackend;
typedef struct {
 bool dma32_db_owned,stage_hold;
 struct {int state;} stage;
 unsigned backend_count;
 ScopeBackend backends[1],*active;
} ScopeProxyState;
static unsigned cc,csts,disabled,stopped,disable_error,stop_error,closed;
static bool scope_backend_has_transport(ScopeBackend*b){return b->remote;}
static bool scope_real_bar_read32(ScopeProxyState*s,int r,uint32_t*v){*v=r==20?cc:csts;return true;}
static bool scope_real_nvme_disable(ScopeProxyState*s,const char*reason,void*err){assert(!stopped);disabled++;return !disable_error;}
static bool scope_stage_stop(ScopeProxyState*s){stopped++;return !stop_error;}
static bool scope_mode(ScopeProxyState*s,int from,int to){return closed;}
""" + inc[inc.index('static bool scope_shutdown_backend'):] + """
static void cleanup(ScopeProxyState*s){unsigned i;
""" + src[start:src.index('    if (s->backends && s->gds.enabled',start)] + r"""
}
int main(void){
 for(int n=0;n<15;n++){
   ScopeProxyState s={.dma32_db_owned=true,.stage.state=SR_ACTIVE,.backend_count=1};
   ScopeBackend *b=s.backends;
   cc=b->guest_cc=0x464001;csts=9;closed=1;disabled=stopped=stop_error=disable_error=0;
   switch(n){
    case 1: cc=b->guest_cc=csts=0;break;
    case 2: csts=5;break;
    case 3: csts=11;break;
    case 4: b->guest_cc=0x460001;break;
    case 5: cc=0x460001;break;
    case 6: b->admin_outstanding_count=1;break;
    case 7: b->remote=1; b->guest_cc=0x460001; break; /* remote running without SHN -> HOLD */
    case 8: disable_error=1;break;
    case 9: stop_error=1;break;
    case 10: closed=0;break;
    case 11: cc=UINT32_MAX;break;
    case 12: b->pending_sq_db.valid=1;break;
    case 13: b->remote=1; break; /* remote clean SHN=1 drained -> CLEAN */
    case 14: b->remote=1; b->remote_inflight=1; break; /* remote SHN=1 with inflight -> HOLD */
   }
   cleanup(&s);
   assert(s.stage_hold==((n>=2 && n!=13)));
   assert(disabled==(n==0||n==8||n==9));
   assert(stopped==(n!=10));
 }
 puts("PASS 15 shutdown cases: local+remote 0x464001/9, disabled, errors, HOLD and STOP ordering");
}
"""
with tempfile.TemporaryDirectory() as d:
    subprocess.run(['cc','-std=gnu11','-Wall','-Werror','-x','c','-','-o',d+'/test'],input=code,text=True,check=True)
    subprocess.run([d+'/test'],check=True)
