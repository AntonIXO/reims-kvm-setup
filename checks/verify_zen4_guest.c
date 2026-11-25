// Execute the added guest instructions and compare with independent results.
#include <cpuid.h>
#include <immintrin.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define REQ(e) do { if (!(e)) { fprintf(stderr, "FAIL: %s\n", #e); return 1; } } while (0)
static volatile uint64_t seed = UINT64_C(0x57);

static uint32_t sigma0(uint32_t x) {
    return ((x >> 7) | (x << 25)) ^ ((x >> 18) | (x << 14)) ^ (x >> 3);
}

int main(void) {
    unsigned a,b,c,d;
    __cpuid_count(7, 0, a,b,c,d);
    printf("CPUID 7.0: EBX=%08x ECX=%08x EDX=%08x\n", b,c,d);
    const unsigned ebx = (1u<<5)|(1u<<23)|(1u<<24)|(1u<<29); // AVX2, CLFLUSHOPT, CLWB, SHA
    const unsigned ecx = (1u<<2)|(1u<<3)|(1u<<8)|(1u<<9)|(1u<<10)|(1u<<22); // UMIP, PKU, GFNI, VAES, VPCLMUL, RDPID
    REQ((b & ebx) == ebx && (c & ecx) == ecx);
    REQ((b & (1u<<16)) == 0); // AVX-512 remains hidden; RgfxGate still promotes XSAVE.
    uint64_t s = seed;
    __m128i lo = _mm_set_epi64x(0x3456, s), hi = _mm_set_epi64x(0x7890, s+1);
    __m128i key = _mm_set1_epi64x(0xbeef);
    __m256i x = _mm256_set_m128i(hi,lo), k = _mm256_broadcastsi128_si256(key);
    __m256i y = _mm256_aesenc_epi128(x,k);
    __m256i ref = _mm256_set_m128i(_mm_aesenc_si128(hi,key),_mm_aesenc_si128(lo,key));
    REQ(_mm256_movemask_epi8(_mm256_cmpeq_epi8(y,ref)) == -1);
    puts("VAES: PASS");
    y = _mm256_clmulepi64_epi128(x,k,0);
    ref = _mm256_set_m128i(_mm_clmulepi64_si128(hi,key,0),_mm_clmulepi64_si128(lo,key,0));
    REQ(_mm256_movemask_epi8(_mm256_cmpeq_epi8(y,ref)) == -1);
    puts("VPCLMULQDQ: PASS");
    REQ((_mm_cvtsi128_si32(_mm_gf2p8mul_epi8(_mm_set1_epi8((char)s),_mm_set1_epi8((char)0x83)))&255) == 0xc1);
    puts("GFNI: PASS");
    uint32_t in[] = {(uint32_t)s,0x12345,0xcafe,0x234fae,0x1177};
    __m128i u = _mm_sha256msg1_epu32(_mm_loadu_si128((const __m128i *)in),_mm_cvtsi32_si128(in[4]));
    uint32_t out[4]; _mm_storeu_si128((__m128i *)out,u);
    for (unsigned i=0;i<4;i++) REQ(out[i] == in[i]+sigma0(in[i+1]));
    puts("SHA-NI: PASS");
    unsigned long long xcr0 = _xgetbv(0);
    printf("XCR0 after SIMD: 0x%llx\n", xcr0);
    REQ((xcr0 & 0xe7) == 0xe7);
    return 0;
}
