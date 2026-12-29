#include <stdint.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <stdio.h>
#include <time.h>
#include <unistd.h>
#include "p5trace.h"
#ifdef P5_TRACE
#define MAX_EVENTS (1u<<20)
struct sample { const char *event; uint64_t ns, id; unsigned backend,qid,cid; _Atomic unsigned ready; };
static struct sample samples[MAX_EVENTS];
static _Atomic uint64_t count;
void p5_stamp(const char *tag,unsigned be,unsigned q,unsigned c,uint64_t id)
{
    struct timespec t;
    uint64_t i=atomic_fetch_add_explicit(&count,1,memory_order_relaxed);
    if (i>=MAX_EVENTS || clock_gettime(CLOCK_MONOTONIC_RAW,&t)) return;
    struct sample *v=&samples[i];
    v->ns=(uint64_t)t.tv_sec*1000000000+t.tv_nsec;
    v->event=tag; v->backend=be; v->qid=q; v->cid=c; v->id=id;
    atomic_store_explicit(&v->ready,1,memory_order_release);
}
static void __attribute__((destructor)) dump_trace(void)
{
    const char *file=getenv("SCOPE_TRACE_FILE"), *run=getenv("SCOPE_RUN_ID");
    if (!file || !count) return;
    FILE *f=fopen(file,"wx");
    if(!f){perror("P5 trace");return;}
    uint64_t n=count, saved=0;
    fprintf(f,"run,pid,raw_ns,event,backend,qid,cid_or_type,request_or_seq\n");
    for(uint64_t i=0;i<n && i<MAX_EVENTS;i++){
        struct sample *v=&samples[i];
        if(!atomic_load_explicit(&v->ready,memory_order_acquire)) continue;
        fprintf(f,"%s,%d,%llu,%s,%u,%u,%u,%llu\n",run?run:"unset",getpid(),
                (unsigned long long)v->ns,v->event,v->backend,v->qid,v->cid,(unsigned long long)v->id);
        saved++;
    }
    fprintf(stderr,"P5 trace saved=%llu dropped=%llu\n",(unsigned long long)saved,(unsigned long long)(n-saved));
    if(fclose(f)) perror("P5 trace close");
}
#endif
