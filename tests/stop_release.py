"""Test production QEMU STOP/status/release code with simulated driver responses."""
import tempfile, subprocess
from pathlib import Path
root=Path(__file__).resolve().parents[1]
s=(root/'proxy/scope_staged.inc').read_text()
code=r'''
#include <stdbool.h>
#include <stdint.h>
#include <assert.h>
#include <string.h>
#include <stdio.h>
#include "scope_session.h"
typedef struct {
 struct scope_session stage;
 bool stage_hold,dma32_db_owned;
 void *dma32_db_map;
 int dma32_db;
} ScopeProxyState;
static int64_t tick;
static int scenario,stops,releases,samples;
static int64_t g_get_monotonic_time(void){return tick;}
static void g_usleep(int us){tick+=us;}
static bool scope_stage_call(ScopeProxyState*s,unsigned long cmd){
 struct scope_session *a=&s->stage;
 if(cmd==SR_STOP){
   stops++;assert(a->state==SR_ACTIVE);
   a->state=SR_STOPPING;
   return scenario!=1;
 }
 if(cmd==SR_STATUS){
   samples++;
   if(scenario==2)return false;
   if(scenario==3||samples==1)return true;
   a->state=scenario==4?SR_HOLD:SR_IDLE;
   a->status=scenario==5;
   a->control=scenario==6;
   return true;
 }
 assert(cmd==SR_RELEASE);
 releases++;
 a->state=scenario==8?SR_HOLD:SR_EMPTY;
 a->mappings=scenario==9;
 return scenario!=7;
}
''' + s[s.index('static bool scope_stage_stop'):s.index('/* Called only after admission')] + r'''
int main(void){
 for(scenario=0;scenario<13;scenario++){
   tick=stops=releases=samples=0;
   ScopeProxyState s={.stage.state=SR_ACTIVE,.dma32_db_owned=true,.dma32_db=1};
   if(scenario==12)s.stage.state=SR_PREPARED;
   if(!scope_stage_stop(&s))s.stage_hold=true;
   if(scenario==10)s.dma32_db_map=&s;
   if(scenario==11)s.stage_hold=true;
   bool clean=scope_stage_release(&s);
   assert(clean==(scenario==0||scenario==12));
   assert(s.stage_hold==!clean);
   assert(stops==(scenario!=12));
   assert(releases==(scenario==0||(scenario>=7&&scenario<=9)||scenario==12));
   assert(s.dma32_db_owned==!clean);
   if(scenario==3)assert(tick==2000000);
 }
 puts("PASS 13 simulated STOP/STATUS/RELEASE cases incl. timeout, busy, stale mapping and HOLD");
}
'''
with tempfile.TemporaryDirectory() as d:
    subprocess.run(['cc','-std=gnu11','-Wall','-Werror','-I'+str(root/'driver-map/include'),'-x','c','-','-o',d+'/test'],input=code,text=True,check=True)
    subprocess.run([d+'/test'],check=True)
