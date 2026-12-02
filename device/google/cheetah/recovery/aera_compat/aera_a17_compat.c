#include <stddef.h>
#include <stdint.h>

/* Android 17 libc++ (LLVM 20+) std::__1::__hash_memory(const void*, size_t).
 * MurmurHash2-64A compatible hash so A17 vendor EGL / mapper libs resolve on A16 recovery. */
__attribute__((visibility("default")))
size_t _ZNSt3__113__hash_memoryEPKvm(const void* ptr, size_t len) {
    const uint64_t m = 0xc6a4a7935bd1e995ULL;
    const int r = 47;
    uint64_t h = len ^ (len * m);
    const uint8_t* data = (const uint8_t*)ptr;
    const uint8_t* end = data + (len & ~(size_t)7);
    while (data != end) {
        uint64_t k = 0;
        for (int i = 0; i < 8; ++i) {
            k |= ((uint64_t)data[i]) << (i * 8);
        }
        k *= m;
        k ^= k >> r;
        k *= m;
        h ^= k;
        h *= m;
        data += 8;
    }
    switch (len & 7) {
        case 7: h ^= ((uint64_t)data[6]) << 48; /* fallthrough */
        case 6: h ^= ((uint64_t)data[5]) << 40; /* fallthrough */
        case 5: h ^= ((uint64_t)data[4]) << 32; /* fallthrough */
        case 4: h ^= ((uint64_t)data[3]) << 24; /* fallthrough */
        case 3: h ^= ((uint64_t)data[2]) << 16; /* fallthrough */
        case 2: h ^= ((uint64_t)data[1]) << 8;  /* fallthrough */
        case 1: h ^= ((uint64_t)data[0]);
                h *= m;
    }
    h ^= h >> r;
    h *= m;
    h ^= h >> r;
    return (size_t)h;
}

/* Android 17 libbinder android::BBinder::setTransactionCodeMap(const TransactionCodeData*).
 * Tracing-only metadata hook; safe no-op when running A17 vendor HALs on A16 libbinder. */
__attribute__((visibility("default")))
void _ZN7android7BBinder21setTransactionCodeMapEPKNS_19TransactionCodeDataE(
        void* self, const void* map) {
    (void)self;
    (void)map;
}
