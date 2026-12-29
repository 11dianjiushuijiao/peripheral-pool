"""Exercise the actual ECAM fence and init arguments against a 64KiB mapping."""
from pathlib import Path
import re,subprocess,tempfile,os
root=Path(__file__).resolve().parents[1]
s=(root/'proxy/scope_fpga_vswitch.c').read_text()
fn=s[s.index('static bool scope_sync_ecam_shadow_fence('):s.index('static bool scope_set_proxy_ctrl_bits(')]
init=re.search(r'if \(!scope_sync_ecam_shadow_fence\(s, ([^)]*)\)\) \{\s*error_setg',s)[1]
defs='\n'.join(x for x in s.splitlines() if x.startswith(('#define HOST_ECAM_SHADOW_', '#define SCOPE_VSWITCH_ECAM_FUNC_', '#define P5_ECAM_SLOTS')))
code=r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#define qemu_mutex_lock(x)
#define qemu_mutex_unlock(x)
#define smp_mb()
#define qemu_log_mask(...)
typedef struct {struct {uint8_t config[4096];} vcfg[28];void *ecam_shadow_map;} ScopeProxyState;
static uint32_t ldl_le_p(void *p){uint32_t x;memcpy(&x,p,4);return x;}
static uint32_t last;
static bool scope_xdma_read32_locked(ScopeProxyState*s,uint32_t off,uint32_t*v){last=off;*v=0xffffffff;return true;}
""" + defs+'\n'+fn+r"""
int main(void) {
 static uint32_t words[16384];
 static ScopeProxyState obj;
 ScopeProxyState *s=&obj;
 memset(s->vcfg,0xff,sizeof(s->vcfg));
 memset(words,0xff,sizeof(words));
 s->ecam_shadow_map=words;
 assert(scope_sync_ecam_shadow_fence(s,INIT_ARGS));
 for(int i=0;i<16;i++)assert(scope_sync_ecam_shadow_fence(s,i,4092));
 words[16383]=0;
 assert(!scope_sync_ecam_shadow_fence(s,INIT_ARGS));
 assert(!scope_sync_ecam_shadow_fence(s,-1,0));
 assert(!scope_sync_ecam_shadow_fence(s,16,0));
 assert(!scope_sync_ecam_shadow_fence(s,27,4092));
 assert(!scope_sync_ecam_shadow_fence(s,0,4096));
 s->ecam_shadow_map=NULL;
 assert(scope_sync_ecam_shadow_fence(s,INIT_ARGS));
 assert(last==0x0101fffc);
}
""".replace('INIT_ARGS',init)
with tempfile.TemporaryDirectory() as t:
    subprocess.run(['cc','-x','c','-','-o',t+'/check','-no-pie','-fsanitize=address,undefined','-fno-sanitize-recover=all'],input=code,text=True,check=True)
    subprocess.run([t+'/check'],check=True,env=dict(os.environ,ASAN_OPTIONS='detect_leaks=0'))
print('PASS ECAM slots 0..15, init fence 0x0101fffc, reject mismatch/overflow')
