KDIR ?= /lib/modules/$(shell uname -r)/build
JOBS ?= $(shell nproc)

.PHONY: all clean
all:
	$(MAKE) -C $(KDIR) M=$(CURDIR)/xdma -j$(JOBS) modules
	@modinfo -F vermagic $(CURDIR)/xdma/xdma.ko
	@modinfo -F srcversion $(CURDIR)/xdma/xdma.ko

clean:
	$(MAKE) -C $(KDIR) M=$(CURDIR)/xdma clean
