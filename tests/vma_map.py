from pathlib import Path
import tempfile,subprocess
root=Path(__file__).resolve().parents[1]
stub=r"""
#include <errno.h>
#include <assert.h>
#include <string.h>
struct vm_area_struct;
struct vm_operations_struct {void (*open)(struct vm_area_struct*);void (*close)(struct vm_area_struct*);};
struct vm_area_struct { const struct vm_operations_struct *vm_ops; void *vm_private_data; long vm_start,vm_end,vm_flags,vm_pgoff; };
struct file {void *private_data;};
struct xdma_cdev {struct xp *xpdev; struct file *scope_owner; int scope_state,scope_maps,dma32_db_size;};
struct xp {struct xdma_cdev ctrl_cdev;};
#define VM_SHARED 1
#define VM_DONTCOPY 2
#define VM_DONTEXPAND 4
#define VM_DONTDUMP 8
#define SR_PREPARED 1
#define atomic_read(p) (*(p))
#define atomic_inc(p) (++*(p))
#define atomic_dec(p) (--*(p))
#define mutex_lock(p) ((void)0)
#define mutex_unlock(p) ((void)0)
static int memchr_inv(const void *p,int v,int n){for(int i=0;i<n;i++)if(((const unsigned char*)p)[i]!=v)return 1;return 0;}
static const struct vm_operations_struct dummy={};
static int replace;
#define dma_mmap_coherent(a,v,b,c,d) (replace ? ((v)->vm_ops=&dummy,0):0)
"""
test=r"""
int main(void){
 struct xp x={0}; struct xdma_cdev *c=&x.ctrl_cdev;struct file f={c};
 c->xpdev=&x;c->scope_owner=&f;c->scope_state=1;c->dma32_db_size=65536;
 for(int i=0;i<2;i++){
   struct vm_area_struct v={i?&dummy:NULL,NULL,0,65536,1,0x100000};
   assert(scope_map(&f,&v)==0);
   assert(c->scope_maps==1 && v.vm_pgoff==0 && v.vm_ops==&scope_vma_ops);
   v.vm_ops->close(&v);assert(!c->scope_maps);
 }
 struct vm_area_struct v={&scope_vma_ops,NULL,0,65536,1,0};
 assert(scope_map(&f,&v)==-EOPNOTSUPP);
 v.vm_ops=NULL;v.vm_private_data=&x;
 assert(scope_map(&f,&v)==-EOPNOTSUPP);
 v.vm_private_data=NULL;replace=1;
 assert(scope_map(&f,&v)==-EOPNOTSUPP && !c->scope_maps);
}
"""
with tempfile.TemporaryDirectory() as td:
 for name in ['driver-dma32','driver-map']:
    s=(root/name/'xdma/scope_session.inc').read_text()
    src=stub+s[s.index('static void scope_vma_open'):s.index('static int scope_close')]+test
    if name=='driver-dma32':
        src=src.replace('assert(scope_map(&f,&v)==0);','if(i)return scope_map(&f,&v)==-EOPNOTSUPP?0:1;assert(scope_map(&f,&v)==0);')
    subprocess.run(['cc','-x','c','-','-o',td+'/a'],input=src,text=True,check=True)
    subprocess.run([td+'/a'],check=True)
    print(name,'old rejection reproduced' if name=='driver-dma32' else 'NULL/dummy accepted, callbacks/private/changed ops rejected')
