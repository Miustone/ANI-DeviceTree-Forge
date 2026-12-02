# Changelog — ANI-DeviceTree-Forge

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
