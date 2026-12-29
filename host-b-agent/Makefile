CC      ?= gcc
CFLAGS  ?= -std=gnu11 -O2 -Wall -Wextra -Isrc
LDFLAGS ?= -pthread -libverbs -lrdmacm

ifneq ($(filter-out semantic-tcp semantic-tcp-trace bin/semantic-tcp bin/semantic-tcp-trace,$(or $(MAKECMDGOALS),all)),)
HAS_JSONC := $(shell pkg-config --exists json-c && echo 1 || echo 0)
ifeq ($(HAS_JSONC),1)
  POOL_SRC   := src/scope_pool_client.c
  POOL_FLAGS := $(shell pkg-config --cflags --libs json-c)
else
  POOL_SRC   := src/scope_pool_stub.c
  POOL_FLAGS :=
endif
endif

.PHONY: all clean
all: semantic-tcp semantic-tcp-trace bin/semantic bin/semantic-trace bin/shadow bin/shadow-trace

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

.PHONY: semantic-tcp semantic-tcp-trace
semantic-tcp: bin/semantic-tcp
semantic-tcp-trace: bin/semantic-tcp-trace
TCP_HEADERS := src/scope_remote_proto.h src/p5trace.h src/scope_pool_nvme.h src/scope_pool_client.h
TCP_FLAGS := -std=c11 -D_GNU_SOURCE -O2 -Wall -Wextra -pthread
bin/semantic-tcp: src/scope_remote_agent_tcp.c $(TCP_HEADERS) | bin
	$(CC) $(TCP_FLAGS) $< -o $@
bin/semantic-tcp-trace: src/scope_remote_agent_tcp.c src/p5trace.c $(TCP_HEADERS) | bin
	$(CC) $(TCP_FLAGS) -DP5_TRACE $< src/p5trace.c -o $@
