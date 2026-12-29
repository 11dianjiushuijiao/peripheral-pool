static struct pci pci;
static struct regs regs;
static struct dev dev={.pdev=&pci};
static struct file owner;
static struct xdma_cdev c={.xdev=&dev};
static struct xdma_desc *chain;
static int n;
static void clean(void){
    scope_drop(&c);
    assert(!live && !c.scope_owner && !c.scope_transfer && !c.dma32_db_cpu);
    calls=fail=invalid=0;
}
static void prepare(u32 size){
    assert(!scope_prepare(&c,&owner,size));
    struct xdma_transfer *t=c.scope_transfer;
    assert(t->cyclic && t->desc_num==(NEW?size/32:1));
    n=t->desc_num; chain=t->desc_virt;
    assert(live==(NEW?3:2));
    for(int i=0;i<n;i++){
        struct xdma_desc d=chain[i];
        assert(d.control==DESC_MAGIC && !d.next_hi && !d.dst_addr_hi && !d.src_addr_hi);
        assert(d.bytes==(NEW?64:size) && d.dst_addr_lo==mem[0].addr+32*i);
        assert(d.next_lo==t->desc_bus+sizeof(d)*((i+1)%n));
        if(NEW){
            assert(d.src_addr_lo==mem[2].addr+i*sizeof(struct xdma_result));
            assert((d.src_addr_lo&4095)+sizeof(struct xdma_result)<=4096);
            assert(!t->res_virt[i].status && !t->res_virt[i].length);
        }else assert(!d.src_addr_lo);
    }
    assert(scope_prepare(&c,&owner,size)==-EBUSY);
}
int main(void){
    _Static_assert(sizeof(struct xdma_desc)==32 && sizeof(struct xdma_result)==32 &&
                   sizeof(struct scope_dma32_packet)==32,"unexpected ABI");
    struct xdma_engine *e=&dev.engine_c2h[1];
    *e=(struct xdma_engine){.streaming=1,.dir=DMA_FROM_DEVICE,.desc_max=2048,.regs=&regs};
    puts("P5 C2H1");
    for(poll_mode=0;poll_mode<=1;poll_mode++){
        assert(!engine_start_mode_config(e));u32 start=regs.control;
        assert(!xdma_engine_stop(e));u32 stop=regs.control;
        assert((start^stop)==1 && !(start&XDMA_CTRL_STM_MODE_WB));
        printf("poll=%d start=%08x stop=%08x metadata_disable=0\n",poll_mode,start,stop);
    }
    for(int i=1;i<=(NEW?3:2);i++){
        fail=i;assert(scope_prepare(&c,&owner,4096)==-ENOMEM);clean();
        invalid=i;bad=0x100000000ULL;assert(scope_prepare(&c,&owner,4096)==-ERANGE);clean();
        if(NEW){
            u64 cases[]={0,4093,0xffffffc0ULL};
            for(int k=0;k<3;k++){
                invalid=i;bad=cases[k];assert(scope_prepare(&c,&owner,4096)==-ERANGE);clean();
            }
        }
        }
    u32 cfg[8]={0};
    dev.bar[0]=cfg;dev.c2h_channel_max=2;e->magic=MAGIC_ENGINE;
    regs.identifier=0x1fc10100;
    struct scope_session s={.version=SCOPE_ABI};
    for (int trial=0;trial<4;trial++){
        prepare(65536);
        assert(n==2048 && calls==3);
        s.generation=c.scope_generation;
        c.scope_maps=1;
        cfg[7]=1;
        assert(!scope_request(&c,&owner,SR_START,&s) && c.scope_state==SR_ACTIVE && !cfg[7]);
        s.generation--;
        assert(scope_request(&c,&owner,SR_STATUS,&s)==-ESTALE);
        s.generation++;
        if(trial==3){
            regs.identifier=~0U;
            assert(scope_request(&c,&owner,SR_STOP,&s)==-EIO && c.scope_state==SR_HOLD);
            assert(scope_request(&c,&owner,SR_START,&s)==-EIO);
            assert(scope_request(&c,&owner,SR_RELEASE,&s)==-EIO);
            break;
        }
        regs.status=1;
        assert(!scope_request(&c,&owner,SR_STOP,&s));
        assert(!scope_request(&c,&owner,SR_STATUS,&s)&&c.scope_state==SR_STOPPING);
        regs.status=0;
        assert(!scope_request(&c,&owner,SR_STATUS,&s)&&c.scope_state==SR_IDLE);
        assert(scope_request(&c,&owner,SR_RELEASE,&s)==-EBUSY);
        c.scope_maps=0;
        c.scope_transfer->res_virt[n-1]=(struct xdma_result){.status=0x52b40001,.length=64};
        assert(!scope_results_ok(c.scope_transfer));
        c.scope_transfer->res_virt[n-1].length=32;
        assert(!scope_request(&c,&owner,SR_RELEASE,&s)&&c.scope_state==SR_EMPTY);
        assert(live==3 && detached==trial+1);
    }
    clean();
    puts("PASS 2048 slots x 32B, WB, 3 reuse cycles, STOP/idle, stale, link loss");
}
