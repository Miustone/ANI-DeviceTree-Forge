#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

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

/* Linux UAPI struct drm_mode_fb_cmd2 prefix */
struct aera_drm_fb_cmd2_prefix {
    uint32_t fb_id;
    uint32_t width;
    uint32_t height;
    uint32_t pixel_format;
};

static int is_exynos_drm_device(void) {
    static int cached = -1;
    if (cached < 0) {
        cached = (access("/sys/bus/platform/drivers/exynos-drm", F_OK) == 0) ? 1 : 0;
    }
    return cached;
}

/* Recovery runtime ioctl compatibility hook:
 * 1) On Pixel Tensor / Exynos (exynos-drm), maps AeraGpu's AB24 -> RA24 (DRM_FORMAT_RGBA8888)
 *    and software direct-scanout XR24 -> BA24 (DRM_FORMAT_BGRA8888) for true colors & true black.
 * 2) Allows fscrypt_prepare_user_storage() to succeed when /data/media/<uid> is already populated
 *    unencrypted on a metadata-encrypted userdata volume (ENOTEMPTY) after Weaver/Gatekeeper +
 *    Keystore2 + system_ce/vendor_ce have already verified the user's CE key. */
__attribute__((visibility("default")))
int ioctl(int fd, int request, ...) {
    typedef int (*real_ioctl_fn)(int, int, void*);
    static real_ioctl_fn real_ioctl = NULL;
    if (!real_ioctl) {
        real_ioctl = (real_ioctl_fn)dlsym(RTLD_NEXT, "ioctl");
    }

    va_list ap;
    va_start(ap, request);
    void* arg = va_arg(ap, void*);
    va_end(ap);

    unsigned int req_nr = ((unsigned int)request) & 0xffffU;

    /* DRM_IOCTL_MODE_ADDFB2: type 'd' (0x64), nr 0xB8 */
    if (req_nr == 0x64b8U && arg != NULL && is_exynos_drm_device()) {
        struct aera_drm_fb_cmd2_prefix* cmd = (struct aera_drm_fb_cmd2_prefix*)arg;
        uint32_t orig_fmt = cmd->pixel_format;
        if (orig_fmt == 0x34324241U) {        /* AB24 -> RA24 (DRM_FORMAT_RGBA8888) */
            cmd->pixel_format = 0x34324152U;
        } else if (orig_fmt == 0x34325258U) { /* XR24 -> BA24 (DRM_FORMAT_BGRA8888) */
            cmd->pixel_format = 0x34324142U;
        }
        int ret = real_ioctl(fd, request, arg);
        cmd->pixel_format = orig_fmt;
        return ret;
    }

    int ret = real_ioctl(fd, request, arg);

    /* FS_IOC_SET_ENCRYPTION_POLICY: type 'f' (0x66), nr 0x13 */
    if (ret != 0 && req_nr == 0x6613U && errno == ENOTEMPTY) {
        char fd_path[64];
        char target[256];
        snprintf(fd_path, sizeof(fd_path), "/proc/self/fd/%d", fd);
        ssize_t n = readlink(fd_path, target, sizeof(target) - 1);
        if (n > 0) {
            target[n] = '\0';
            if (strncmp(target, "/data/media/", 12) == 0) {
                errno = 0;
                return 0;
            }
        }
    }

    return ret;
}
