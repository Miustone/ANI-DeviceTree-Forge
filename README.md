# ANI-DeviceTree-Forge

[![Build & Release ANI-DT-Forge](https://github.com/Miustone/ANI-DeviceTree-Forge/actions/workflows/build-dumper-zip.yml/badge.svg)](https://github.com/Miustone/ANI-DeviceTree-Forge/actions/workflows/build-dumper-zip.yml)
[![Latest Release](https://img.shields.io/github/v/release/Miustone/ANI-DeviceTree-Forge?include_prereleases&label=Release)](https://github.com/Miustone/ANI-DeviceTree-Forge/releases)
[![Powered by ANI](https://img.shields.io/badge/Powered%20by-AROMA--Next--Installer%20(ANI)-0099CC)](https://github.com/Miustone/AROMA-Next-Installer)
[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)

**On-Device Recovery & Custom ROM Bringup Device Tree Generator — powered by [AROMA-Next-Installer (`ANI`)](https://github.com/Miustone/AROMA-Next-Installer), [`aroma-next-action`](https://github.com/Miustone/aroma-next-action) & GitHub Actions.**

> **[Changelog](CHANGELOG.md)** • **[XDA Thread Template](XDA_THREAD.txt)** • **[Releases](https://github.com/Miustone/ANI-DeviceTree-Forge/releases)** • **[AROMA-Next Ecosystem](https://github.com/Miustone/AROMA-Next-Installer)**

> [!IMPORTANT]
> **🚀 FULL TOUCH GUI EVERYWHERE — Bye-bye Volume-Key menus! (`ANI V26.12-RC4`)**
> Flash **ANY** ANI ZIP (Modules, AnyKernel3 Kernels, `ANI-DT-Forge.zip`, Demo, ANF Filemanager, DFE+RO2RW) directly inside **Magisk, KernelSU & APatch Manager** or **Custom Recovery** — opens the **exact same 60–120Hz Material 3 Touch GUI + Stereo Speaker Audio**, with **1-Tap Recovery Handover** (`openrecoveryscript` + preset replay) for live partition writes! *(Automatic Volume-Key fallback on Android <10 / headless)*

`ANI-DeviceTree-Forge` solves the classic Android chicken-and-egg problem for phones without an existing Custom Recovery or Custom ROM Device Tree:

1. **Flash ONE read-only `ANI-DT-Forge.zip` directly on your rooted phone** in **Magisk, KernelSU, or APatch** (`BOOTMODE=1` — **full 60–120Hz Material 3 Touch GUI + Stereo Speaker Audio** right inside Android 10–17+ via `ANI V26.12-RC4`, with automatic Volume Key fallback on Android <10) — or in any **Custom Recovery** (`BOOTMODE=0` 60–120Hz Touch GUI).
2. **Choose your target mode** right on the device:
   - **Mode 1 — Recovery Device Tree & Cloud Auto-Build (TWRP / OrangeFox / PBRP / AERA Recovery)** (~40–120 MB dump)
   - **Mode 2 — Custom ROM Bringup Skeleton (AOSP / LineageOS)** (~15–50 MB metadata dump — *no 8 GB full partition dump!*)
   - **Mode 3 — Dual Dump** (collect both in one run)
3. **Fork this repository & trigger GitHub Actions** with your compact dump ZIP (committed to `dumps/` or passed as a direct download URL). GitHub Actions generates and commits `device/<vendor>/<codename>` directly to your fork — and in Mode 1, compiles a flashable/bootable recovery image as a GitHub Release.

---

## Architecture Overview

```mermaid
flowchart LR
    A["Rooted Android Phone\nMagisk / KernelSU / APatch (BOOTMODE=1)\nor Custom Recovery (BOOTMODE=0)"] -->|"Flash ANI-DT-Forge.zip\n(Read-Only!)"| B{"Dual-Mode Wizard\n(aroma-config)"}

    B -->|"Mode 1 (~40-120 MB)\nboot/recovery/vendor_boot\n+ live fstab + GKI .ko"| C["recovery_dump_<codename>.zip"]
    B -->|"Mode 2 (~15-50 MB)\nprops, VINTF, lshal, init.rc,\nSELinux, vendor scan"| D["rom_dump_<codename>.zip"]
    B -.->|"Optional PC-only toggle\n(NEVER upload to GitHub!)"| E["local_blobs_<codename>.tar"]

    C -->|"GitHub Actions Fork\ngenerate-recovery.yml"| F["build_recovery_dt.py\ntwrpdtgen + live fstab\n+ topological .ko patcher"]
    F --> G["Commit device/<vendor>/<codename>\n+ Compile TWRP / OrangeFox / PBRP / AERA\n-> GitHub Release (.img / .zip)"]

    D -->|"GitHub Actions Fork\ngenerate-rom-tree.yml"| H["build_rom_dt.py\nVINTF HALs + BoardConfig\n+ proprietary-files.txt"]
    H --> I["Commit device/<vendor>/<codename>\n+ BRINGUP_CHECKLIST.md\n(Clone to Local Linux Build PC)"]
```

---

## The Two Modes in Detail

### Mode 1: Recovery Device Tree & Auto-Build (TWRP / OrangeFox / PBRP / AERA)

* **On-Device Collection (`ani-dumper/scripts/dump_recovery.sh`):**
  * Automatically probes A/B vs. A-only, active slot (`_a`/`_b`), Virtual A/B, Dynamic Partitions (`super`), and recovery layout (`recovery`, `vendor_boot`, or `boot`-as-recovery).
  * Raw active-slot dumps of the relevant boot/recovery partitions (`recovery`, `vendor_boot`, `boot`, `dtbo`, `init_boot`, optional `vbmeta`) with free-space and safety size guards.
  * Live metadata: `getprop`, `*.prop`, real `/vendor/etc/fstab.*`, display resolution/density/backlight sysfs, `/proc/bus/input/devices`, `lpdump`, and `lsmod`.
  * **Modern GKI 2.0 Support (Android 13–16+):** Identifies loaded touch, display, panel, input, haptics, and bus kernel modules (`.ko`) across `/vendor_dlkm/lib/modules/`, `/vendor/lib/modules/`, and `/odm_dlkm/lib/modules/`, resolving transitive dependencies from `modules.dep` and `modules.load.recovery`.
  * Output: `/sdcard/ANI-DT-Forge/recovery_dump_<codename>.zip` *(automatically falls back to `.tar.gz` if the device lacks a `zip` binary; the Python generators accept both transparently)*.
* **Cloud Processing (`.github/workflows/generate-recovery.yml` + `generator/build_recovery_dt.py`):**
  * Runs `twrpdtgen` (with a built-in fallback skeleton generator for newer Android 15/16+ `vendor_boot` v4 images).
  * **Live `fstab` Patcher:** Translates real live `/vendor/etc/fstab.*` into `recovery/root/system/etc/recovery.fstab` and `twrp.flags` (including USB-OTG & MicroSD mounts, stripping AVB flags that block mounting, and preserving stock FBE flags as comments).
  * **Topological GKI `.ko` Injector:** Copies `.ko` modules into `recovery/root/vendor/lib/modules/`, generates a dependency-ordered `modules.load.recovery` + `init.recovery.forge_modules.rc`, and wires `TW_LOAD_VENDOR_MODULES`.
  * Commits `device/<vendor>/<codename>` into your fork and compiles **TWRP**, **OrangeFox**, **PBRP**, or **AERA Recovery (`aera-16.0` / Android 16 `bp2a`)** on a cleaned Ubuntu 22.04 GitHub Runner with 12 GB swap and persistent **4 GB Zstd `ccache`** (auto-saved even on interrupted builds for ~3–4× faster rebuilds!), publishing the built `.img`/`.zip` (plus a safe stock-patched `vendor_boot_<flavor>_stock_patched.img` for `vendor_boot` v4 devices!) as a GitHub Release.
  * **Upstream-Ready Publishing (`publish-verified-tree.yml`):** Once you verify Boot, Touch, ADB & Flashing on real hardware, trigger **`Publish Verified Device Tree`** to automatically package/push a clean, convention-compliant standalone device-tree repo (e.g. `android_device_<vendor>_<codename>-AERA`) with `README.md`, `VERIFICATION.md`, and a copy-paste upstream submission template for AERA-Recovery / TeamWin / OrangeFox / PBRP!
* **Realistic First-Boot Goal:** **Boot + Touch + ADB + OTG/SD + Flashing.** Full Android 13–16+ FBE `/data` decryption depends on device-specific Keymint/Gatekeeper vendor HAL blobs and is intentionally documented as an optional manual post-bringup step.

### Mode 2: Custom ROM Bringup-Tree (AOSP / LineageOS)

* **On-Device Collection (`ani-dumper/scripts/dump_rom_meta.sh` — ~15–50 MB, ZERO 8 GB full dump):**
  * All `*.prop` files across `/system`, `/vendor`, `/odm`, `/product`, `/system_ext`, `*_dlkm` + full `getprop`.
  * All VINTF manifests & compatibility matrices (`/vendor/etc/vintf/*.xml`, `/odm/etc/vintf/*.xml`, etc.) + live `lshal` / `service list` output for exact AIDL & HIDL HAL versions.
  * `init.*.rc`, `fstab.*`, audio/media XMLs (`audio_policy_configuration.xml`, `mixer_paths*.xml`, `media_codecs*.xml`), hardware permission XMLs, overlay list, exact partition sizes (`lpdump` + `blockdev`), and vendor SELinux contexts.
  * Automated scan of `/vendor`, `/odm`, and `/vendor_dlkm` (`vendor_inventory.tsv`) to pre-categorize `proprietary-files.txt`.
  * **Optional Local-Only Toggle:** Saves actual vendor blobs into a *separate* `/sdcard/ANI-DT-Forge/local_blobs_<codename>.tar` for your local Linux build PC (**never** upload this archive to GitHub!).
  * Output: `/sdcard/ANI-DT-Forge/rom_dump_<codename>.zip`.
* **Cloud Processing (`.github/workflows/generate-rom-tree.yml` + `generator/build_rom_dt.py`):**
  * Does **not** compile a full ROM (which requires 250–350 GB disk & 32+ GB RAM, far beyond free GitHub Actions limits).
  * Generates a clean, clone-ready bringup tree in `device/<vendor>/<codename>/`:
    * `Android.bp`, `Android.mk`, `AndroidProducts.mk`, `lineage_<codename>.mk` (or `aosp_<codename>.mk`)
    * `BoardConfig.mk` with exact `super` / dynamic partition sizes from `lpdump`
    * `device.mk` with auto-matched VINTF AIDL/HIDL HAL hints & `PRODUCT_COPY_FILES`
    * Categorized `proprietary-files.txt`
    * Modern LineageOS `extract-files.py` & `setup-makefiles.py`
    * `BRINGUP_CHECKLIST.md` tailored to your detected SoC, kernel, and HAL inventory

---

## Quickstart Guide

### Step 1 — Dump Your Device
1. Download the latest **`ANI-DT-Forge.zip`** from the **Releases** tab (or fork this repo and run the `Build ANI-DT-Forge Dumper ZIP` workflow).
2. Flash `ANI-DT-Forge.zip` directly inside **Magisk, KernelSU, or APatch** (full 60–120Hz Material 3 Touch GUI + Stereo Audio on Android 10–17+, automatic Volume Key fallback on Android <10) or in any **Custom Recovery** (Touch GUI).
3. Copy the generated archive from `/sdcard/ANI-DT-Forge/` to your PC:
   - Mode 1: `recovery_dump_<codename>.zip`
   - Mode 2: `rom_dump_<codename>.zip`

### Step 2 — Run Cloud Generation in Your Fork
1. **Fork** this repository on GitHub.
2. Provide your dump archive via **either**:
   - Uploading a direct download link (`dump_url`) when triggering the workflow, **OR**
   - Committing the compact dump (<100 MB) into `dumps/` in your fork and setting `dump_source`.
3. Open **Actions** in your fork:
   - Run **`Generate Recovery Tree & Build (Mode 1)`** (pick `twrp`, `orangefox`, `pbrp`, or **`aera`**; tip: set `generate_tree_only: true` if you want to inspect the committed tree before compiling).
   - Or run **`Generate Custom ROM Bringup Tree (Mode 2)`** (pick `lineage` or `aosp` and target branch).

---

## Critical Safety Notices

> [!CAUTION]
> **1. ALWAYS test custom recoveries with `fastboot boot` before flashing!**
> ```bash
> fastboot boot recovery.img   # or: fastboot boot vendor_boot.img / boot.img
> ```
> Never permanently flash an untested image over `recovery`, `boot`, or `vendor_boot` without first verifying boot, display, touch, and ADB via `fastboot boot` (or having an unbrick / stock firmware recovery path ready).

> [!WARNING]
> **2. Android 12–16+ `vendor_boot` Devices:**
> On modern GKI 2.0 devices where recovery ramdisk shares `vendor_boot` with normal Android boot drivers, flashing a broken `vendor_boot.img` can prevent Android itself from booting. Keep your stock `vendor_boot.img` backup (already stored inside `recovery_dump_<codename>.zip`!) safe on your PC so you can always restore it via `fastboot flash vendor_boot stock_vendor_boot.img`.

> [!IMPORTANT]
> **3. FBE `/data` Decryption:**
> Mode 1 targets **Boot + Touch + ADB + OTG/SD + Flashing**. Stock `fileencryption=` flags are preserved as comments in `recovery/root/system/etc/recovery.fstab` so you can add device-specific Keymint/Gatekeeper crypto blobs later without risking an early bootloop.

> [!IMPORTANT]
> **4. Never Upload `local_blobs_<codename>.tar` to GitHub:**
> If you enable the optional local vendor blob backup in Mode 2, keep `local_blobs_<codename>.tar` strictly on your local Linux build PC and feed it to `./extract-files.py`. Only upload the compact `rom_dump_<codename>.zip` metadata archive to GitHub Actions.

---

## Repository Structure

```text
ANI-DeviceTree-Forge/
├── ani-dumper/                  # AROMA-Next-Installer Template (BOOTMODE=0 & 1)
│   ├── module.prop              # Root manager metadata (auto-cleans on reboot)
│   ├── customize.sh             # Unified Android Touch GUI (BOOTMODE=1) & Recovery dispatcher
│   ├── META-INF/com/google/android/
│   │   ├── aroma-config         # Dual-Mode Wizard (Recovery vs. Custom ROM + Options)
│   │   ├── magisk-installer     # Recovery-safe bridge (works even without /data/adb)
│   │   └── updater-script       # #MAGISK marker
│   └── scripts/
│       ├── common.sh            # Device/Slot/Partition detection, logging, archiving
│       ├── probe_device.sh      # Startup live hardware probe for Welcome screen
│       ├── dump_recovery.sh     # Partition dumps + live fstab + GKI touch .ko collector
│       └── dump_rom_meta.sh     # Props, VINTF, lshal, init.rc, SELinux, vendor scan
├── generator/                   # Cloud Python generators for GitHub Actions
│   ├── common.py                # Shared safe archive extraction & metadata parsers
│   ├── build_recovery_dt.py     # twrpdtgen wrapper + live fstab & .ko injector
│   ├── build_rom_dt.py          # Bringup skeleton generator for AOSP / LineageOS
│   └── requirements.txt
├── tests/
│   └── test_generators.py       # End-to-end tests for both Recovery & ROM generators
├── .github/workflows/
│   ├── build-dumper-zip.yml     # Packages ANI-DT-Forge.zip via Miustone/aroma-next-action
│   ├── generate-recovery.yml    # Mode 1: Recovery Tree generation + TWRP/OFRP/PBRP/AERA build + ccache
│   ├── publish-verified-tree.yml# Opt-in: Publish hardware-verified tree to standalone upstream-ready repo
│   └── generate-rom-tree.yml    # Mode 2: Custom ROM Bringup Tree generation & commit
├── CHANGELOG.md                 # Release history
├── XDA_THREAD.txt               # XDA Developers BBCode thread template
└── README.md
```

---

## Credits & Companion Repositories

- **[AROMA-Next-Installer (`ANI`)](https://github.com/Miustone/AROMA-Next-Installer)** & **[`aroma-next-action`](https://github.com/Miustone/aroma-next-action)** by **Miustone** — 64-bit DRM/KMS + Native Android `BOOTMODE=1` Touch GUI & Stereo Audio Engine (with automatic Volume Key fallback), and zero-bloat CI packager.
- **Companion ANI Projects:** [`ADSD`](https://github.com/Miustone/ADSD) • [`NLSound`](https://github.com/Miustone/NLSound) • [`SmaliPatcherANI`](https://github.com/Miustone/SmaliPatcherANI) • [`AROMA-Next-AnyKernel3`](https://github.com/Miustone/AROMA-Next-AnyKernel3)
- **[`twrpdtgen`](https://github.com/twrpdtgen/twrpdtgen)** by Sebastiano Barezzi — foundational boot/recovery image extraction & TWRP device tree generator.
- **[`Action-OFRP-Builder`](https://github.com/1ndevelopment/Action-OFRP-Builder)** — architectural inspiration for automated GitHub Actions recovery compilation workflows.

Licensed under the **Apache License 2.0** — Copyright (C) 2026 **Miustone**.
