#pragma once
#include <stdint.h>
#ifdef P5_TRACE
void p5_stamp(const char *, unsigned, unsigned, unsigned, uint64_t);
#define P5(...) p5_stamp(__VA_ARGS__)
#else
#define P5(...) ((void)0)
#endif
