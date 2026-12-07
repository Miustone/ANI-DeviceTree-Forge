# Changelog — ANI-DeviceTree-Forge

## v1.4.0 — 2026-12-07
- **First-Class `.tar.gz` / `.tgz` / `.tar` / Git LFS Dump Support in Cloud Workflows:**
  - Enabled `lfs: true` on `actions/checkout@v4` in `generate-recovery.yml` and `generate-rom-tree.yml` so >100 MB dumps pushed via Git LFS are downloaded cleanly instead of failing on pointer files.
  - Broadened auto-detection in `dumps/` to match `.tar.gz`, `.tgz`, `.tar`, and `.zip` (including renamed archives) and updated workflow dispatch prompts so `.tar.gz` dumps are documented first-class.
  - Added magic-byte archive detection (`\x1f\x8b`, `ustar`, `PK`) plus clear Git LFS pointer and HTML-page diagnostics in `generator/common.py` for extensionless `dump_url` downloads.
- **Multi-GPU Driver Dumping & Recovery Staging (Adreno, ARM Mali, Samsung Xclipse, PowerVR & Generic EGL/GLES):**
  - Updated `ani-dumper/scripts/dump_recovery.sh` (packaged into `ANI-DT-Forge.zip`) to detect and collect GPU drivers, firmware, and hardware metadata for **all GPU families** aligned with upstream AERA PRs ([`android_bootable_recovery#43`](https://github.com/AERA-Recovery/android_bootable_recovery/pull/43), [`android_bootable_recovery#44`](https://github.com/AERA-Recovery/android_bootable_recovery/pull/44), [`AERA-Plugins/browser#1`](https://github.com/AERA-Plugins/browser/pull/1)):
    - **Qualcomm Adreno:** `libEGL_adreno.so` / `libGLESv2_adreno.so` + SQE/GMU/ZAP firmware (`a6*.fw`, `a7*.fw`, `a8*.fw`, `gen7*.fw`, `gen8*.fw`, `gmu_*.bin`) + `msm_kgsl`/`kgsl` module hints.
    - **ARM Mali (Google Tensor, MediaTek, Exynos):** monolithic `libGLES_mali.so` and split `libEGL_mali.so` / `libGLESv2_mali.so` + CSF firmware (`mali_csffw*.bin`) + `mali_pixel`/`mali_kbase`/`bifrost_kbase`/`ged` module hints.
    - **Samsung Xclipse (AMD RDNA):** `libEGL_samsung.so` / `libGLESv2_samsung.so` + `sgpu*.bin` firmware + `sgpu`/`amdgpu` module hints.
    - **Imagination PowerVR Rogue:** `libEGL_POWERVR_ROGUE.so` / `libGLESv2_POWERVR_ROGUE.so` / `libIMGegl.so` + `rgx.fw*`/`rgx.sh*` firmware + `pvrsrvkm` module hints.
    - **Generic vendor EGL/GLES + Gralloc/Mapper HALs:** `libEGL.so`, `libGLESv2.so`, `/vendor/lib64/hw/*mapper*.so`, `/vendor/lib64/hw/*gralloc*.so`, and graphics allocator HAL detection.
  - Upgraded generated AERA `aera_vendor_hal_init.sh` in `generator/build_recovery_dt.py` to stage multi-GPU firmware, kernel modules, graphics allocator HALs, and both native EGL/GLES driver names (for patched multi-vendor `AeraGpu`) and legacy `libEGL_adreno.so`/`libGLESv2_adreno.so` fallback symlinks in tmpfs RAM.
- **OnePlus 15 (`infiniti`) AERA Parity — Zero Open Super Mounts & Clean ZIP Flashing:**
  - Switched `aera_vendor_hal_init.sh` to **tmpfs RAM staging (`/tmp/vend`)**: temporarily mounts `vendor`, `vendor_dlkm`, and `persist` read-only, copies GPU/FBE HALs & libraries into RAM, and **immediately unmounts** all super-backed mounts before recovery starts — fixing `Unable to unmount /tmp/vend: Device or resource busy` during `Super unmap` when flashing ZIPs (e.g. AURA, Magisk, ROMs).
  - Added official OnePlus 15 AERA stability flags to generated `BoardConfig.mk`: `AERA_EXCLUDE_APEX`, `AERA_COPY_RUNTIME_TO_RAM`, `AERA_NO_RELOAD_AFTER_DECRYPTION`, `AERA_USE_SERIALNO_PROPERTY_FOR_DEVICE_ID`, `AERA_USE_TOOLBOX`, `AERA_ENABLE_FS_COMPRESSION`, `RECOVERY_SDCARD_ON_DATA`, and `PLATFORM_VERSION` / `PLATFORM_SECURITY_PATCH` anti-rollback guards.

## v1.3.0 — 2026-12-06
- **AERA Hardware-Accelerated UI (`AeraGpu`), True-Color `exynos-drm` & Android 17+ Compatibility Shim:**
  - Added auto-generated recovery-only `libaera_a17_compat.so` (`recovery/aera_compat/`): provides Android 17+ `std::__1::__hash_memory` and `BBinder::setTransactionCodeMap` symbols for running Android 17 vendor EGL/mapper/HAL libraries on AERA 16.0.
  - Added `exynos-drm` `DRM_IOCTL_MODE_ADDFB2` pixel-format remapping (`AB24` → `RA24`, `XR24` → `BA24`) for true colors and true AMOLED black on Tensor/Exynos panels while keeping `TARGET_RECOVERY_PIXEL_FORMAT := RGBX_8888`.
  - Added safe `FS_IOC_SET_ENCRYPTION_POLICY` `ENOTEMPTY` handling for `/data/media/*` during verified PIN/password CE unlock.
- **Opt-In FBE `/data` Decryption (`--enable-fbe`) for Trusty TEE & Titan M2 / Citadel:**
  - Emits static VINTF 2.0 fragments (`manifest_gralloc_aidl2.xml`, `mapper.pixel.xml`, KeyMint, Gatekeeper, Weaver, AuthSecret, SharedSecret), ROM-matched KeyMint patchlevel sync via `resetprop`, `/dev/vndbinder` → `/dev/binderfs/binder` redirect, and AOSP 16 `storageproxyd_recovery` CI wiring (with header-only Trusty `storage.h`).
- **AERA Networking, Plugin Store, ConfigFS USB-ADB/MTP & 64 MB `vendor_boot` Slimming:**
  - Bundled AERA prebuilt busybox (`AERA_USE_BUSYBOX_BINARY := 1`) + `ping_group_range` for Wi-Fi connection checks, HTTPS Plugin Store, Updater, and Font downloads.
  - Harmonized ConfigFS `init.recovery.usb.rc` + `aera-usb-ensure` service, `AERA_BUILD_TYPE := Beta` (keeps USB-ADB/MTP active), prioritized GKI-signed `system_dlkm` `.ko` modules, fixed Broadcom `bcmdhd` Wi-Fi + LTPO 120 Hz `min_vrefresh`/`panel_idle`, and slimmed `vendor_boot` ramdisks (`lz4_legacy`, first-stage `.ko` deduplication, skipping `.map`/EVT blobs).
  - Optimized CI `ccache` (Soong-safe `out/ccache`, sloppiness flags, Go heap cap `GOMEMLIMIT=11GiB`).

## v1.2.0 — 2026-12-02
- **Native AERA Recovery (`aera-16.0` / Android 16 `bp2a`) Support (4th Official Flavor):**
  - Added `aera` as a first-class flavor in `generator/build_recovery_dt.py` and `.github/workflows/generate-recovery.yml` (generates `aera_<codename>.mk`, `BUILD_BROKEN_PLUGIN_VALIDATION`, `AERA_UI_ADAPTIVE_RESOLUTION`, `AERA_FRAMERATE`, `AERA_VENDOR_BOOT_RECOVERY`, `AERA_LOAD_VENDOR_MODULES`, and builds via `AERA-Recovery/android_manifest`).
- **Google Pixel / Tensor Split `vendor_boot` v4 + `vendor_kernel_boot` Support:**
  - Pure-Python `VNDRBOOT` v3/v4 binary header parser extracts exact `PAGESIZE`, `cmdline`, `header_version`, `bootconfig`, and `dtb` automatically.
  - CI automatically produces a safe stock-patched `vendor_boot_<flavor>_stock_patched.img` (replacing ONLY `vendor_ramdisk/recovery.cpio` so normal Android boot stays 100% untouched!).
  - Expanded smart GKI `.ko` dumper filter for Tensor/Exynos touch, display & Cirrus `cs40l26` haptics modules while excluding unrelated camera/modem/GPU/audio modules.

- **Persistent 4 GB Zstd `ccache` & Verified Upstream Publishing:**
  - `generate-recovery.yml` now restores and saves a 4 GB Zstd `ccache` via `actions/cache@v4` (`if: always()`), cutting rebuild times dramatically and preserving progress even after interrupted builds.
  - Added opt-in **`Publish Verified Device Tree`** workflow (`publish-verified-tree.yml`): enforces real-hardware boot verification (`verified_boot`), generates `README.md` + `VERIFICATION.md` + upstream submission template, and optionally auto-creates/pushes a convention-compliant repo (e.g. `android_device_<vendor>_<codename>-AERA`) when `FORGE_PUBLISH_TOKEN` is configured.

## v1.1.0 — 2026-12-02
- **Upgraded to AROMA-Next-Installer (`ANI`) `V26.12-RC4` — Native Android Touch GUI & Stereo Speaker Audio in `BOOTMODE=1`:**
  - Flashing `ANI-DT-Forge.zip` directly inside **Magisk, KernelSU, or APatch Manager** on Android 10–17+ now opens the **full 60–120Hz AMOLED Modern Material 3 Touch GUI + Stereo Speaker UI sounds** right over Android (automatic Volume-Key fallback on Android <10 / headless).
  - Adds Full-Screen Landscape Rotation (`0°/90°/180°/270°` keeping the Appearance menu open), accurate local status-bar clock, 5 Live Sound Packs, and refined haptics.

## v1.0.0 — 2026-12-01
- **Initial Open-Source Release (`ANI-DeviceTree-Forge`):**
  - Solves the Android chicken-and-egg problem for devices without a Custom Recovery or Custom ROM Device Tree via a single read-only **AROMA-Next-Installer (`ANI`)** ZIP + automated **GitHub Actions** cloud workflows.
- **Dual-Mode On-Device Dumper (`ani-dumper/` — Zero System Modifications):**
  - Powered by **[AROMA-Next-Installer (`ANI`)](https://github.com/Miustone/AROMA-Next-Installer)** via **[`Miustone/aroma-next-action@v1`](https://github.com/Miustone/aroma-next-action)** (`template: magisk`, zero ~6 MB `ANI` binaries committed to Git).
  - Single `META-INF/com/google/android/aroma-config` drives **AMOLED Modern Material 3 Touch GUI** (60–120Hz + `ANF` Filemanager shortcut) in Custom Recovery (`BOOTMODE=0`) AND **native C Volume Key Selector** inside **Magisk, KernelSU, and APatch** (`BOOTMODE=1`).
  - Custom recovery-safe `magisk-installer` bridge runs cleanly in `/tmp` even when `/data` is encrypted or `/data/adb` is absent; auto-removes the empty one-shot stub on next reboot in `BOOTMODE=1`.
  - Startup live hardware probe (`scripts/probe_device.sh`) auto-detects codename, brand/model, Android/SDK version, architecture, kernel/GKI 2.0 status, A/B vs. Virtual A/B slot, Dynamic Partitions (`super`), recovery target (`recovery` / `vendor_boot` / `boot`), available `.ko` count, and free storage before dumping.
- **Mode 1 — Recovery Device Tree & Cloud Auto-Build (`dump_recovery.sh` + `build_recovery_dt.py` + `generate-recovery.yml`):**
  - Collects compact ~40–120 MB dump (`/sdcard/ANI-DT-Forge/recovery_dump_<codename>.zip`, with automatic `.tar.gz` fallback if `zip` is unavailable on-device): raw active-slot `recovery`/`vendor_boot`/`boot`/`dtbo`/`init_boot` images, live `getprop`, real `/vendor/etc/fstab.*`, display/backlight sysfs, `lpdump`, and **GKI 2.0 touch & display `.ko` modules** with transitive `modules.dep` resolution.
  - Cloud generator wraps `twrpdtgen` (with built-in fallback skeleton for Android 15/16+ images), injects the real live `fstab` into `recovery.fstab` & `twrp.flags` (preserving stock FBE flags as comments, adding OTG/SD), topologically orders `.ko` modules into `modules.load.recovery` + `init.recovery.forge_modules.rc`, and supports **TWRP, OrangeFox, and PBRP**.
  - Commits `device/<vendor>/<codename>` directly into the user's fork and compiles bootable/flashable recovery images on Ubuntu 22.04 with aggressive runner disk cleanup (~30 GB freed) + 12 GB swap, publishing outputs as a GitHub Release.
- **Mode 2 — Custom ROM Bringup-Tree (`dump_rom_meta.sh` + `build_rom_dt.py` + `generate-rom-tree.yml`):**
  - Collects compact ~15–50 MB metadata dump (`/sdcard/ANI-DT-Forge/rom_dump_<codename>.zip` — zero 8 GB full dump!): all partition `*.prop` files, VINTF manifests & `lshal`/`service list` AIDL/HIDL HAL inventory, `init.*.rc`, `fstab.*`, audio/media XMLs, hardware permissions, overlay inventory, `lpdump` partition sizes, vendor SELinux contexts, and categorized `vendor_inventory.tsv`.
  - Optional local-only toggle saves actual `/vendor` + `/odm` + `/vendor_dlkm` blobs to a separate `/sdcard/ANI-DT-Forge/local_blobs_<codename>.tar` for the local Linux build PC (never uploaded to GitHub).
  - Generates and commits a clone-ready **LineageOS / AOSP** bringup skeleton (`Android.bp`, `Android.mk`, `AndroidProducts.mk`, `lineage_<codename>.mk`/`aosp_<codename>.mk`, `BoardConfig.mk`, `device.mk`, categorized `proprietary-files.txt`, modern Python `extract-files.py` & `setup-makefiles.py`, and `BRINGUP_CHECKLIST.md`).
- **Automated Verification (`tests/test_generators.py` & `build-dumper-zip.yml`):**
  - POSIX `sh -n` syntax checks on all on-device scripts, end-to-end tests for Mode 1 (OrangeFox + topological `.ko` + live `fstab`), Mode 2 (LineageOS `.tar.gz` + VINTF HALs + `proprietary-files.txt`), Zip-Slip path traversal protection, ZIP integrity & LF verification, and `SHA256SUMS.txt` generation.
