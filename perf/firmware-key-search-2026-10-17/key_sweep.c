/* Offline known-plaintext key sweep for the NL82K2 firmware container.
 *
 * No device, network or file access of any kind. Pure computation.
 *
 * Filter: the verified anchor E_k(0^64) = e9b356fc9fc49889, established in
 * docs/FIRMWARE_KEY_SCOPE_AND_CHECKSUM.md. The zero plaintext block is what
 * makes a blind sweep cheap: the input words are (0,0) in every byte order, so
 * one cipher call plus eight serialisation comparisons tests all layouts.
 *
 * Spaces swept, none of which the earlier image-derived finite search covered:
 *   rep  key = (X, X, X, X)  one 32-bit constant repeated four times, which is
 *                            also every 1-4 byte ASCII pattern repeated
 *   w0..w3  exactly one non-zero 32-bit word, the rest zero
 *
 * TEA is validated against the published primary-source vector (see --self-test);
 * XTEA is validated by a hand-derived zero-block signature and round-trip.
 * XXTEA is deliberately absent - see key_search.py for why.
 *
 * Build: cc -O2 -fopenmp -o key_sweep key_sweep.c
 * Use:   OMP_NUM_THREADS=16 ./key_sweep rep 32
 *        ./key_sweep w0 32 0 1000000     # optional start, count
 *        ./key_sweep --self-test
 */

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define DELTA 0x9E3779B9u

enum { FAM_REP = 0, FAM_W0, FAM_W1, FAM_W2, FAM_W3, FAM_COUNT };

/* Not const: --self-test substitutes a synthetic anchor so the real matcher can
 * be exercised end to end, rather than testing a parallel code path. */
static uint8_t ANCHOR[8] = {0xe9, 0xb3, 0x56, 0xfc, 0x9f, 0xc4, 0x98, 0x89};

static inline void store_be(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)(v >> 24);
    p[1] = (uint8_t)(v >> 16);
    p[2] = (uint8_t)(v >> 8);
    p[3] = (uint8_t)v;
}

static inline void store_le(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

/* Eight serialisations: both word orders, each in four byte orders. */
static int check_pair(uint32_t a, uint32_t b, int *swapped, int *order)
{
    uint32_t w[2][2] = {{a, b}, {b, a}};
    for (int s = 0; s < 2; s++) {
        uint8_t cand[4][8];
        store_be(cand[0], w[s][0]);
        store_be(cand[0] + 4, w[s][1]);
        store_le(cand[1], w[s][0]);
        store_le(cand[1] + 4, w[s][1]);
        store_be(cand[2], w[s][0]);
        store_le(cand[2] + 4, w[s][1]);
        store_le(cand[3], w[s][0]);
        store_be(cand[3] + 4, w[s][1]);
        for (int i = 0; i < 4; i++) {
            if (memcmp(cand[i], ANCHOR, 8) == 0) {
                *swapped = s;
                *order = i;
                return 1;
            }
        }
    }
    return 0;
}

static inline void tea_enc(uint32_t *v0, uint32_t *v1, const uint32_t k[4], int n)
{
    uint32_t s = 0;
    for (int i = 0; i < n; i++) {
        s += DELTA;
        *v0 += (((*v1 << 4) + k[0]) ^ (*v1 + s) ^ ((*v1 >> 5) + k[1]));
        *v1 += (((*v0 << 4) + k[2]) ^ (*v0 + s) ^ ((*v0 >> 5) + k[3]));
    }
}

static inline void tea_dec(uint32_t *v0, uint32_t *v1, const uint32_t k[4], int n)
{
    uint32_t s = DELTA * (uint32_t)n;
    for (int i = 0; i < n; i++) {
        *v1 -= (((*v0 << 4) + k[2]) ^ (*v0 + s) ^ ((*v0 >> 5) + k[3]));
        *v0 -= (((*v1 << 4) + k[0]) ^ (*v1 + s) ^ ((*v1 >> 5) + k[1]));
        s -= DELTA;
    }
}

static inline void xtea_enc(uint32_t *v0, uint32_t *v1, const uint32_t k[4], int n)
{
    uint32_t s = 0;
    for (int i = 0; i < n; i++) {
        *v0 += ((((*v1 << 4) ^ (*v1 >> 5)) + *v1) ^ (s + k[s & 3]));
        s += DELTA;
        *v1 += ((((*v0 << 4) ^ (*v0 >> 5)) + *v0) ^ (s + k[(s >> 11) & 3]));
    }
}

static inline void xtea_dec(uint32_t *v0, uint32_t *v1, const uint32_t k[4], int n)
{
    uint32_t s = DELTA * (uint32_t)n;
    for (int i = 0; i < n; i++) {
        *v1 -= ((((*v0 << 4) ^ (*v0 >> 5)) + *v0) ^ (s + k[(s >> 11) & 3]));
        s -= DELTA;
        *v0 -= ((((*v1 << 4) ^ (*v1 >> 5)) + *v1) ^ (s + k[s & 3]));
    }
}

static const char *FAM_NAME[] = {"rep", "w0", "w1", "w2", "w3"};
static const char *ORDER_NAME[] = {"BB", "LL", "BL", "LB"};

static void report(const char *cipher, int dir, int fam, uint32_t x, int swapped, int order,
                   int cycles)
{
#pragma omp critical
    {
        printf("HIT cipher=%s dir=%c family=%s cycles=%d X=0x%08x swapped=%d order=%s\n", cipher,
               dir, FAM_NAME[fam], cycles, x, swapped, ORDER_NAME[order]);
        fflush(stdout);
    }
}

/* The single code path used by both the sweep and the self-test. */
static void test_key(uint32_t x, int fam, int cycles, unsigned long long *hits)
{
    uint32_t k[4] = {0, 0, 0, 0};
    switch (fam) {
    case FAM_REP:
        k[0] = k[1] = k[2] = k[3] = x;
        break;
    case FAM_W0:
        k[0] = x;
        break;
    case FAM_W1:
        k[1] = x;
        break;
    case FAM_W2:
        k[2] = x;
        break;
    default:
        k[3] = x;
        break;
    }
    uint32_t v0, v1;
    int sw, ord;

    v0 = 0;
    v1 = 0;
    tea_enc(&v0, &v1, k, cycles);
    if (check_pair(v0, v1, &sw, &ord)) {
        report("tea", 'E', fam, x, sw, ord, cycles);
        (*hits)++;
    }
    v0 = 0;
    v1 = 0;
    tea_dec(&v0, &v1, k, cycles);
    if (check_pair(v0, v1, &sw, &ord)) {
        report("tea", 'D', fam, x, sw, ord, cycles);
        (*hits)++;
    }
    v0 = 0;
    v1 = 0;
    xtea_enc(&v0, &v1, k, cycles);
    if (check_pair(v0, v1, &sw, &ord)) {
        report("xtea", 'E', fam, x, sw, ord, cycles);
        (*hits)++;
    }
    v0 = 0;
    v1 = 0;
    xtea_dec(&v0, &v1, k, cycles);
    if (check_pair(v0, v1, &sw, &ord)) {
        report("xtea", 'D', fam, x, sw, ord, cycles);
        (*hits)++;
    }
}

static int fail(const char *what)
{
    printf("FAIL %s\n", what);
    return 1;
}

static int self_test(void)
{
    int bad = 0;

    /* C implementation must reproduce the published primary-source TEA vector. */
    uint32_t z[4] = {0, 0, 0, 0}, v0 = 0, v1 = 0;
    tea_enc(&v0, &v1, z, 32);
    if (v0 != 0x41EA3A0Au || v1 != 0x94BAA940u) {
        printf("  computed %08x%08x, expected 41ea3a0a94baa940\n", v0, v1);
        bad += fail("TEA published zero-key vector mismatch");
    }

    /* Round trips. */
    for (int n = 8; n <= 64; n *= 2) {
        uint32_t k[4] = {0x11111111u, 0x22222222u, 0x33333333u, 0x44444444u};
        uint32_t a = 0xDEADBEEFu, b = 0x12345678u;
        uint32_t c0 = a, c1 = b;
        tea_enc(&c0, &c1, k, n);
        tea_dec(&c0, &c1, k, n);
        if (c0 != a || c1 != b)
            bad += fail("TEA round-trip");
        c0 = a;
        c1 = b;
        xtea_enc(&c0, &c1, k, n);
        xtea_dec(&c0, &c1, k, n);
        if (c0 != a || c1 != b)
            bad += fail("XTEA round-trip");
    }

    /* XTEA hand-derived signature: with v0 = v1 = 0 and sum = 0 the first
       half-step reduces to key[0] exactly. */
    {
        uint32_t k[4] = {0xAAAAAAA1u, 0xBBBBBBB2u, 0xCCCCCCC3u, 0xDDDDDDD4u};
        uint32_t a = 0, b = 0;
        xtea_enc(&a, &b, k, 1);
        if (a != k[0])
            bad += fail("XTEA zero-block first half-step is not key[0]");
    }

    /* The real matcher must find a planted key, and only it, in a bounded sweep
       of the very code path the full run uses. */
    {
        uint32_t planted = 0x0041B2C3u;
        uint32_t k[4] = {planted, 0, 0, 0};
        uint32_t a = 0, b = 0;
        tea_enc(&a, &b, k, 32);
        store_be(ANCHOR, a);
        store_be(ANCHOR + 4, b);

        unsigned long long hits = 0;
        for (uint32_t x = planted - 500; x < planted + 500; x++)
            test_key(x, FAM_W0, 32, &hits);
        if (hits != 1)
            bad += fail("positive control: planted key not uniquely found");

        uint8_t planted_anchor[8];
        memcpy(planted_anchor, ANCHOR, 8);

        /* Negative control: an arbitrary anchor must find nothing. */
        for (int i = 0; i < 8; i++)
            ANCHOR[i] = (uint8_t)(0x5Au ^ (i * 17));
        hits = 0;
        for (uint32_t x = planted - 500; x < planted + 500; x++)
            test_key(x, FAM_W0, 32, &hits);
        if (hits != 0)
            bad += fail("negative control: arbitrary anchor produced a hit");

        memcpy(ANCHOR, planted_anchor, 8);
    }

    printf("self-test: %s\n", bad ? "FAILED" : "all controls passed");
    return bad ? 1 : 0;
}

int main(int argc, char **argv)
{
    if (argc >= 2 && strcmp(argv[1], "--self-test") == 0)
        return self_test();

    int fam = -1;
    if (argc >= 2)
        for (int i = 0; i < FAM_COUNT; i++)
            if (strcmp(argv[1], FAM_NAME[i]) == 0)
                fam = i;
    if (fam < 0) {
        fprintf(stderr, "usage: %s rep|w0|w1|w2|w3 [cycles] [start] [count]\n", argv[0]);
        return 2;
    }
    int cycles = argc > 2 ? atoi(argv[2]) : 32;
    unsigned long long start = argc > 3 ? strtoull(argv[3], NULL, 0) : 0ull;
    unsigned long long count =
        argc > 4 ? strtoull(argv[4], NULL, 0) : (0x100000000ull - start);
    unsigned long long end = start + count;
    if (end > 0x100000000ull)
        end = 0x100000000ull;

    printf("sweep family=%s cycles=%d range=[0x%llx,0x%llx)\n", FAM_NAME[fam], cycles, start, end);
    fflush(stdout);

    unsigned long long hits = 0;
    double t0 = (double)clock() / CLOCKS_PER_SEC;
#pragma omp parallel for schedule(static) reduction(+ : hits)
    for (unsigned long long x = start; x < end; x++) {
        unsigned long long local = 0;
        test_key((uint32_t)x, fam, cycles, &local);
        hits += local;
    }
    double dt = (double)clock() / CLOCKS_PER_SEC - t0;

    printf("family=%s cycles=%d swept=%llu hits=%llu cpu_seconds=%.1f\n", FAM_NAME[fam], cycles,
           end - start, hits, dt);
    return hits ? 1 : 0;
}
