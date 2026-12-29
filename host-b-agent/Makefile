CC      ?= gcc
CFLAGS  ?= -std=gnu11 -O2 -Wall -Wextra -Isrc
LDFLAGS ?= -pthread -libverbs -lrdmacm

HAS_JSONC := $(shell pkg-config --exists json-c && echo 1 || echo 0)
ifeq ($(HAS_JSONC),1)
  POOL_SRC   := src/scope_pool_client.c
  POOL_FLAGS := $(shell pkg-config --cflags --libs json-c)
else
  POOL_SRC   := src/scope_pool_stub.c
  POOL_FLAGS :=
endif

.PHONY: all clean
all: bin/semantic bin/semantic-trace bin/shadow bin/shadow-trace

bin:
	mkdir -p bin

bin/semantic: src/scope_remote_agent.c $(POOL_SRC) | bin
	$(CC) $(CFLAGS) src/scope_remote_agent.c $(POOL_SRC) -o $@ $(LDFLAGS) $(POOL_FLAGS)

bin/semantic-trace: src/scope_remote_agent.c $(POOL_SRC) src/p5trace.c | bin
	$(CC) $(CFLAGS) -DP5_TRACE src/scope_remote_agent.c $(POOL_SRC) src/p5trace.c -o $@ $(LDFLAGS) $(POOL_FLAGS)

bin/shadow: src/scope_remote_nvme_shadow_agent.c | bin
	$(CC) $(CFLAGS) src/scope_remote_nvme_shadow_agent.c -o $@ $(LDFLAGS)

bin/shadow-trace: src/scope_remote_nvme_shadow_agent.c src/p5trace.c | bin
	$(CC) $(CFLAGS) -DP5_TRACE src/scope_remote_nvme_shadow_agent.c src/p5trace.c -o $@ $(LDFLAGS)

clean:
	rm -rf bin
