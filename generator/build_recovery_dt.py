#!/usr/bin/env python3
"""
ANI-DeviceTree-Forge — Mode 1: Recovery Device Tree Generator & Live Patcher.

Wraps `twrpdtgen` (with a built-in metadata fallback for Android 15/16+ images),
then applies ANI-DeviceTree-Forge's post-processing patches:
  1. Injects the REAL live /vendor/etc/fstab.* into recovery.fstab & twrp.flags
     (with safe AVB/FBE handling so boot + touch + ADB + OTG + flashing work cleanly).
  2. Topologically orders and bundles dumped GKI vendor_dlkm touch/display `.ko`
     modules + `modules.load.recovery` + `init.recovery.forge_modules.rc`.
  3. Configures exact display geometry, backlight path, A/B & Virtual A/B, and
     recovery flavor flags (TWRP / OrangeFox / PBRP).
  4. Emits `build_meta.json` and `$GITHUB_OUTPUT` variables for zero-config CI builds.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict, deque
from pathlib import Path
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402
    DeviceIdentity,
    DisplayInfo,
    FstabEntry,
    PartitionLayout,
    extract_dump_archive,
    load_manifest,
    parse_display_info,
    parse_fstab_files,
    parse_partitions,
    parse_props,
    resolve_device_identity,
    write_github_output,
)


def detect_primary_image(dump_dir: Path, manifest: Dict, dev: DeviceIdentity) -> Tuple[Optional[Path], str]:
    """
    Choose the primary bootable recovery image and its Android build target:
      - recovery.img    -> build_target = "recovery"
      - vendor_boot.img -> build_target = "vendorboot"
      - boot.img        -> build_target = "boot"
    """
    img_dir = dump_dir / "images"
    rec = img_dir / "recovery.img"
    vboot = img_dir / "vendor_boot.img"
    boot = img_dir / "boot.img"

    if rec.is_file() and rec.stat().st_size > 0:
        return rec, "recovery"
    if vboot.is_file() and vboot.stat().st_size > 0:
        return vboot, "vendorboot"
    if boot.is_file() and boot.stat().st_size > 0:
        return boot, "boot"

    # Infer target even if no raw image was present (e.g. unit test / dry metadata)
    if "vendor_boot" in dev.recovery_type and "recovery" not in dev.recovery_type:
        return None, "vendorboot"
    if "boot" in dev.recovery_type and "recovery" not in dev.recovery_type:
        return None, "boot"
    return None, "recovery"


def run_twrpdtgen(primary_img: Path, out_tmp: Path) -> Optional[Path]:
    """Invoke `python3 -m twrpdtgen <image> -o <out_tmp>` and locate the generated tree."""
    cmd = [sys.executable, "-m", "twrpdtgen", str(primary_img), "-o", str(out_tmp)]
    print(f"[forge] Running: {' '.join(cmd)}")
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        print(f"[forge] twrpdtgen invocation error: {exc}")
        return None

    if res.stdout:
        print(res.stdout.strip())
    if res.returncode != 0:
        print(f"[forge] twrpdtgen exited with code {res.returncode}; falling back to built-in generator.")
        if res.stderr:
            print(res.stderr.strip())
        return None

    # Locate generated device/<vendor>/<codename> directory inside out_tmp
    for bc in out_tmp.rglob("BoardConfig.mk"):
        return bc.parent
    return None


def _norm_mod(name: str) -> str:
    base = Path(name).name
    base = re.sub(r"\.ko(\.[a-z0-9]+)*$", "", base)
    return base.replace("-", "_")


def topological_sort_modules(ko_files: List[Path], combined_dep: Optional[Path]) -> List[Path]:
    """
    Sort .ko files in dependency-first order (parents before children) using modules.dep.
    """
    by_norm: Dict[str, Path] = {_norm_mod(p.name): p for p in ko_files}
    deps: Dict[str, List[str]] = defaultdict(list)

    if combined_dep and combined_dep.is_file():
        for line in combined_dep.read_text(encoding="utf-8", errors="replace").splitlines():
            if ":" not in line:
                continue
            lhs, rhs = line.split(":", 1)
            mod = _norm_mod(lhs.strip())
            if mod not in by_norm:
                continue
            for d in rhs.strip().split():
                dn = _norm_mod(d)
                if dn in by_norm and dn != mod:
                    deps[mod].append(dn)

    indeg: Dict[str, int] = {m: 0 for m in by_norm}
    rev: Dict[str, List[str]] = defaultdict(list)
    for mod, reqs in deps.items():
        for r in reqs:
            rev[r].append(mod)
            indeg[mod] += 1

    queue = deque(sorted(m for m, deg in indeg.items() if deg == 0))
    ordered_norms: List[str] = []
    while queue:
        cur = queue.popleft()
        ordered_norms.append(cur)
        for nxt in sorted(rev.get(cur, [])):
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                queue.append(nxt)

    # Append any cyclic or remaining modules deterministically
    for m in sorted(by_norm.keys()):
        if m not in ordered_norms:
            ordered_norms.append(m)

    return [by_norm[m] for m in ordered_norms]


def sanitize_recovery_fstab(
    entries: List[FstabEntry],
    dev: DeviceIdentity,
    layout: PartitionLayout,
) -> Tuple[str, str]:
    """
    Convert real live /vendor/etc/fstab.* entries into:
      1) recovery.fstab (Android recovery format)
      2) twrp.flags     (TWRP / OrangeFox / PBRP extended flags with OTG/SD/flashing targets)
    """
    rec_lines: List[str] = [
        "# Generated & live-patched by ANI-DeviceTree-Forge",
        f"# Device: {dev.brand} {dev.model} ({dev.codename}) | Layout: {'A/B' if dev.is_ab else 'A-only'}",
        "# Goal: Boot + Touch + ADB + OTG/SD + Flashing.",
        "# NOTE: FBE /data decryption flags are preserved as comments below for manual bringup.",
        "#",
        "# <src>                                         <mnt_point>            <type>  <mnt_flags>                                 <fs_mgr_flags>",
    ]

    flag_lines: List[str] = [
        "# TWRP / OrangeFox / PBRP Partition Flags — Generated by ANI-DeviceTree-Forge",
        f"# Device: {dev.vendor}/{dev.codename}",
        "# <mount_point>   <fstype>   <device>                                         [flags]",
    ]

    seen_mounts = set()
    by_name = layout.by_name_dir or "/dev/block/by-name"
    slot_flag = ";slotselect" if dev.is_ab else ""

    for e in entries:
        mnt = e.mnt_point
        if mnt in ("none", "swap") or e.fs_type in ("swap", "zram"):
            continue
        if mnt.startswith("/devices/"):
            continue
        if mnt in seen_mounts:
            continue

        fs_flags = e.fs_mgr_flags
        # Strip AVB & checkpoint flags that prevent recovery mounting
        flag_parts = [f.strip() for f in fs_flags.split(",") if f.strip()]
        clean_flags: List[str] = []
        fbe_notes: List[str] = []
        for fp in flag_parts:
            low = fp.lower()
            if low.startswith(("avb", "checkpoint=", "quota", "reservedsize=", "sysfs_path=")):
                continue
            if low.startswith(("fileencryption=", "metadata_encryption=", "keydirectory=", "wrappedkey", "encryptable=")):
                fbe_notes.append(fp)
                continue
            clean_flags.append(fp)

        if not clean_flags:
            clean_flags.append("defaults")

        if fbe_notes:
            rec_lines.append(f"# [FBE stock flags for {mnt}]: {','.join(fbe_notes)}")

        # Keep logical partitions and core mounts in recovery.fstab
        if mnt in (
            "/",
            "/system",
            "/system_root",
            "/system_ext",
            "/product",
            "/vendor",
            "/odm",
            "/vendor_dlkm",
            "/system_dlkm",
            "/odm_dlkm",
            "/data",
            "/metadata",
            "/cache",
            "/misc",
            "/persist",
            "/mnt/vendor/persist",
        ):
            seen_mounts.add(mnt)
            rec_lines.append(
                f"{e.src:<48} {mnt:<22} {e.fs_type:<7} {e.mnt_flags:<43} {','.join(clean_flags)}"
            )

    # Guarantee essential recovery.fstab entries exist even if stock fstab was minimal
    if layout.dynamic_partitions:
        for lp in layout.logical_partitions or ["system", "system_ext", "product", "vendor", "odm"]:
            mnt = f"/{lp}"
            if mnt not in seen_mounts:
                seen_mounts.add(mnt)
                rec_lines.append(
                    f"{lp:<48} {mnt:<22} ext4    {'ro,barrier=1':<43} wait,logical,first_stage_mount"
                )
    if "/data" not in seen_mounts:
        rec_lines.append(
            f"{by_name + '/userdata':<48} {'/data':<22} f2fs    {'noatime,nosuid,nodev,discard':<43} wait,check,formattable"
        )
    if "/metadata" not in seen_mounts and any(k.startswith("metadata") for k in layout.partitions):
        rec_lines.append(
            f"{by_name + '/metadata':<48} {'/metadata':<22} ext4    {'noatime,nosuid,nodev,discard':<43} wait,formattable,first_stage_mount"
        )
    if "/misc" not in seen_mounts:
        rec_lines.append(
            f"{by_name + '/misc':<48} {'/misc':<22} emmc    {'defaults':<43} defaults"
        )

    # Populate twrp.flags for flashing, backup, external SD & USB OTG
    def _has_part(base: str) -> bool:
        return (
            base in layout.partitions
            or f"{base}_a" in layout.partitions
            or f"{base}_b" in layout.partitions
        )

    if _has_part("boot") or not layout.partitions:
        flag_lines.append(
            f"/boot             emmc       {by_name}/boot{' ' * max(1, 38 - len(by_name))} flags=display=\"Boot\";backup=1;flashimg=1{slot_flag}"
        )
    if _has_part("init_boot"):
        flag_lines.append(
            f"/init_boot        emmc       {by_name}/init_boot{' ' * max(1, 33 - len(by_name))} flags=display=\"Init Boot\";backup=1;flashimg=1{slot_flag}"
        )
    if _has_part("vendor_boot"):
        flag_lines.append(
            f"/vendor_boot      emmc       {by_name}/vendor_boot{' ' * max(1, 31 - len(by_name))} flags=display=\"Vendor Boot\";backup=1;flashimg=1{slot_flag}"
        )
    if _has_part("recovery"):
        flag_lines.append(
            f"/recovery         emmc       {by_name}/recovery{' ' * max(1, 34 - len(by_name))} flags=display=\"Recovery\";backup=1;flashimg=1{slot_flag}"
        )
    if _has_part("dtbo"):
        flag_lines.append(
            f"/dtbo             emmc       {by_name}/dtbo{' ' * max(1, 38 - len(by_name))} flags=display=\"DTBO\";backup=1;flashimg=1{slot_flag}"
        )
    if _has_part("vbmeta"):
        flag_lines.append(
            f"/vbmeta           emmc       {by_name}/vbmeta{' ' * max(1, 36 - len(by_name))} flags=display=\"VBMeta\";backup=1;flashimg=1{slot_flag}"
        )
    if _has_part("persist"):
        flag_lines.append(
            f"/persist          ext4       {by_name}/persist{' ' * max(1, 35 - len(by_name))} flags=display=\"Persist\";backup=1"
        )
    if _has_part("cache") and not dev.is_ab:
        flag_lines.append(
            f"/cache            ext4       {by_name}/cache{' ' * max(1, 37 - len(by_name))} flags=display=\"Cache\";wipeingui"
        )

    flag_lines.extend(
        [
            "",
            "# Removable Storage (SD Card & USB OTG)",
            "/external_sd      vfat       /dev/block/mmcblk1p1    /dev/block/mmcblk1       flags=display=\"MicroSD Card\";storage;wipeingui;removable",
            "/usb_otg          auto       /dev/block/sdg1         /dev/block/sdg           flags=display=\"USB-OTG\";storage;wipeingui;removable",
        ]
    )

    return "\n".join(rec_lines) + "\n", "\n".join(flag_lines) + "\n"


def generate_fallback_skeleton(
    dt_dir: Path,
    dev: DeviceIdentity,
    disp: DisplayInfo,
    layout: PartitionLayout,
    build_target: str,
    dump_dir: Path,
) -> None:
    """Create a complete TWRP-compatible device tree skeleton when twrpdtgen is skipped or fails."""
    dt_dir.mkdir(parents=True, exist_ok=True)
    is_64 = "64" in dev.arch
    arch = "arm64" if is_64 else "arm"

    # Copy any dumped prebuilt images into prebuilt/
    prebuilt_dir = dt_dir / "prebuilt"
    prebuilt_dir.mkdir(parents=True, exist_ok=True)
    for img_name in ("dtbo.img", "dtb.img"):
        src_img = dump_dir / "images" / img_name
        if src_img.is_file():
            shutil.copy2(src_img, prebuilt_dir / img_name)

    (dt_dir / "Android.mk").write_text(
        f"""LOCAL_PATH := $(call my-dir)

ifeq ($(TARGET_DEVICE),{dev.codename})
include $(call all-subdir-makefiles,$(LOCAL_PATH))
endif
""",
        encoding="utf-8",
    )

    (dt_dir / "AndroidProducts.mk").write_text(
        f"""PRODUCT_MAKEFILES := \\
    $(LOCAL_DIR)/twrp_{dev.codename}.mk

COMMON_LUNCH_CHOICES := \\
    twrp_{dev.codename}-user \\
    twrp_{dev.codename}-userdebug \\
    twrp_{dev.codename}-eng
""",
        encoding="utf-8",
    )

    (dt_dir / "device.mk").write_text(
        f"""LOCAL_PATH := device/{dev.vendor}/{dev.codename}

# Dynamic Partitions & Shipping API Level
PRODUCT_SHIPPING_API_LEVEL := {dev.first_api_level}
{'PRODUCT_USE_DYNAMIC_PARTITIONS := true' if layout.dynamic_partitions else '# Non-dynamic partitions'}

# A/B & Virtual A/B Support
{'''AB_OTA_UPDATER := true
AB_OTA_PARTITIONS += \\
    boot \\
    dtbo \\
    product \\
    system \\
    system_ext \\
    vendor \\
    vendor_boot

PRODUCT_PACKAGES += \\
    update_engine_sideload \\
    otapreopt_script
''' if dev.is_ab else '# A-only device'}

# Fastbootd
PRODUCT_PACKAGES += \\
    android.hardware.fastboot@1.1-impl-mock \\
    fastbootd
""",
        encoding="utf-8",
    )

    (dt_dir / f"twrp_{dev.codename}.mk").write_text(
        f"""# Inherit from common AOSP/TWRP configuration
$(call inherit-product, $(SRC_TARGET_DIR)/product/{'core_64_bit.mk' if is_64 else 'full_base_telephony.mk'})
$(call inherit-product, $(SRC_TARGET_DIR)/product/base.mk)
$(call inherit-product, vendor/twrp/config/common.mk)
$(call inherit-product, device/{dev.vendor}/{dev.codename}/device.mk)

PRODUCT_DEVICE := {dev.codename}
PRODUCT_NAME := twrp_{dev.codename}
PRODUCT_BRAND := {dev.brand}
PRODUCT_MODEL := {dev.model}
PRODUCT_MANUFACTURER := {dev.vendor}
""",
        encoding="utf-8",
    )

    boot_sz = layout.partitions.get(f"boot{dev.slot_suffix}", layout.partitions.get("boot", 67108864))
    rec_sz = layout.partitions.get(f"recovery{dev.slot_suffix}", layout.partitions.get("recovery", 100663296))
    vboot_sz = layout.partitions.get(f"vendor_boot{dev.slot_suffix}", layout.partitions.get("vendor_boot", 100663296))

    rec_target_flags = ""
    if build_target == "boot":
        rec_target_flags = "BOARD_USES_RECOVERY_AS_BOOT := true"
    elif build_target == "vendorboot":
        rec_target_flags = (
            "BOARD_USES_RECOVERY_AS_BOOT := true\n"
            "BOARD_MOVE_RECOVERY_RESOURCES_TO_VENDOR_BOOT := true\n"
            f"BOARD_VENDOR_BOOTIMAGE_PARTITION_SIZE := {vboot_sz}"
        )
    else:
        rec_target_flags = f"BOARD_RECOVERYIMAGE_PARTITION_SIZE := {rec_sz}"

    super_block = ""
    if layout.dynamic_partitions and layout.super_size > 0:
        lp_list = " ".join(layout.logical_partitions or ["system", "system_ext", "product", "vendor", "odm"])
        gname = layout.super_group_name.upper()
        super_block = f"""# Dynamic Partitions
BOARD_SUPER_PARTITION_SIZE := {layout.super_size}
BOARD_SUPER_PARTITION_GROUPS := {layout.super_group_name}
BOARD_{gname}_SIZE := {layout.super_group_size}
BOARD_{gname}_PARTITION_LIST := {lp_list}
"""

    (dt_dir / "BoardConfig.mk").write_text(
        f"""DEVICE_PATH := device/{dev.vendor}/{dev.codename}

# Architecture
TARGET_ARCH := {arch}
TARGET_ARCH_VARIANT := {'armv8-a' if is_64 else 'armv7-a-neon'}
TARGET_CPU_ABI := {'arm64-v8a' if is_64 else 'armeabi-v7a'}
TARGET_CPU_VARIANT := generic
{'''TARGET_2ND_ARCH := arm
TARGET_2ND_ARCH_VARIANT := armv8-a
TARGET_2ND_CPU_ABI := armeabi-v7a
TARGET_2ND_CPU_ABI2 := armeabi
TARGET_2ND_CPU_VARIANT := generic''' if is_64 else ''}

# Platform & Bootloader
TARGET_BOARD_PLATFORM := {dev.platform}
TARGET_BOOTLOADER_BOARD_NAME := {dev.bootloader_board}

# Kernel (prebuilt placeholder — replace with extracted Image/dtb from stock boot.img)
BOARD_KERNEL_PAGESIZE := 4096
BOARD_BOOT_HEADER_VERSION := {'4' if dev.is_gki else '3'}
BOARD_MKBOOTIMG_ARGS += --header_version $(BOARD_BOOT_HEADER_VERSION)
TARGET_NO_KERNEL := true

# Partitions
BOARD_FLASH_BLOCK_SIZE := 262144
BOARD_BOOTIMAGE_PARTITION_SIZE := {boot_sz}
{rec_target_flags}
{'AB_OTA_UPDATER := true' if dev.is_ab else ''}
{'BOARD_USES_METADATA_PARTITION := true' if any(k.startswith('metadata') for k in layout.partitions) else ''}
TARGET_USERIMAGES_USE_EXT4 := true
TARGET_USERIMAGES_USE_F2FS := true
{super_block}
# Verified Boot
BOARD_AVB_ENABLE := true

# Recovery fstab
TARGET_RECOVERY_FSTAB := $(DEVICE_PATH)/recovery/root/system/etc/recovery.fstab
""",
        encoding="utf-8",
    )


def patch_recovery_tree(
    dt_dir: Path,
    dump_dir: Path,
    dev: DeviceIdentity,
    disp: DisplayInfo,
    layout: PartitionLayout,
    fstab_entries: List[FstabEntry],
    flavor: str,
    maintainer: str,
    build_target: str,
) -> Tuple[int, List[str]]:
    """
    Apply ANI-DeviceTree-Forge patches to the generated recovery device tree:
      - Inject real live recovery.fstab + twrp.flags
      - Inject topologically ordered GKI touch/display .ko kernel modules + init rc
      - Append display geometry, backlight, flavor (TWRP/OrangeFox/PBRP) flags
    Returns (ko_count, ordered_ko_names).
    """
    etc_dir = dt_dir / "recovery" / "root" / "system" / "etc"
    init_dir = etc_dir / "init"
    mod_dst = dt_dir / "recovery" / "root" / "vendor" / "lib" / "modules"
    etc_dir.mkdir(parents=True, exist_ok=True)
    init_dir.mkdir(parents=True, exist_ok=True)

    # 1. Inject live fstab & twrp.flags
    rec_fstab_text, twrp_flags_text = sanitize_recovery_fstab(fstab_entries, dev, layout)
    (etc_dir / "recovery.fstab").write_text(rec_fstab_text, encoding="utf-8")
    (etc_dir / "twrp.flags").write_text(twrp_flags_text, encoding="utf-8")
    # Also keep legacy root copy if twrpdtgen references $(DEVICE_PATH)/recovery.fstab
    (dt_dir / "recovery.fstab").write_text(rec_fstab_text, encoding="utf-8")

    # 2. Inject GKI Touch & Display .ko modules
    ko_src_dir = dump_dir / "vendor_dlkm" / "modules"
    combined_dep = dump_dir / "vendor_dlkm" / "meta" / "combined_modules.dep"
    ordered_names: List[str] = []

    if ko_src_dir.is_dir():
        ko_files = sorted(
            p for p in ko_src_dir.iterdir()
            if p.is_file() and re.search(r"\.ko(\.[a-z0-9]+)*$", p.name)
        )
        if ko_files:
            mod_dst.mkdir(parents=True, exist_ok=True)
            ordered = topological_sort_modules(ko_files, combined_dep)
            for kp in ordered:
                shutil.copy2(kp, mod_dst / kp.name)
                ordered_names.append(kp.name)

            # Copy modules.dep / modules.alias if present
            if combined_dep.is_file() and combined_dep.stat().st_size > 0:
                shutil.copy2(combined_dep, mod_dst / "modules.dep")
            for alias_f in (dump_dir / "vendor_dlkm" / "meta").glob("*modules.alias"):
                shutil.copy2(alias_f, mod_dst / "modules.alias")
                break

            # Write modules.load.recovery in exact dependency order
            (mod_dst / "modules.load.recovery").write_text(
                "\n".join(ordered_names) + "\n",
                encoding="utf-8",
            )

            # Write init.recovery.forge_modules.rc so recovery loads touch/display .ko on boot
            rc_lines = [
                "# Auto-generated by ANI-DeviceTree-Forge — GKI Touch & Display Module Loader",
                "on boot",
            ]
            for name in ordered_names:
                rc_lines.append(f"    insmod /vendor/lib/modules/{name}")
            rc_lines.append("    setprop twrp.modules.loaded true")
            (init_dir / "init.recovery.forge_modules.rc").write_text(
                "\n".join(rc_lines) + "\n",
                encoding="utf-8",
            )

    # 3. Append ANI-DeviceTree-Forge tuning block to BoardConfig.mk
    bc_path = dt_dir / "BoardConfig.mk"
    existing_bc = bc_path.read_text(encoding="utf-8", errors="replace") if bc_path.is_file() else ""

    marker = "# === ANI-DeviceTree-Forge Live Patches ==="
    if marker in existing_bc:
        existing_bc = existing_bc.split(marker, 1)[0].rstrip() + "\n"

    patch_lines = [
        "",
        marker,
        f"TW_THEME := {disp.twrp_theme}",
        f"TARGET_SCREEN_WIDTH := {disp.width}",
        f"TARGET_SCREEN_HEIGHT := {disp.height}",
        "TW_EXTRA_LANGUAGES := true",
        "TW_INPUT_BLACKLIST := \"hbtp_vm\"",
        "TW_USE_TOOLBOX := true",
        "TW_INCLUDE_REPACKTOOLS := true",
        "TW_INCLUDE_RESETPROP := true",
        "TW_INCLUDE_FASTBOOTD := true",
        "TW_NO_SCREEN_BLANK := true",
        "TWRP_INCLUDE_LOGCAT := true",
        "TARGET_USES_LOGD := true",
        f"PLATFORM_SECURITY_PATCH := {dev.security_patch}",
        f"VENDOR_SECURITY_PATCH := {dev.security_patch}",
    ]

    if disp.backlight_path:
        patch_lines.append(f'TW_BRIGHTNESS_PATH := "{disp.backlight_path}"')
        patch_lines.append(f"TW_MAX_BRIGHTNESS := {disp.max_brightness}")
        patch_lines.append(f"TW_DEFAULT_BRIGHTNESS := {max(1, disp.max_brightness // 2)}")

    if ordered_names:
        mod_list_str = " ".join(ordered_names)
        patch_lines.append(f'TW_LOAD_VENDOR_MODULES := "{mod_list_str}"')

    if dev.is_ab:
        patch_lines.append("AB_OTA_UPDATER := true")
    if dev.virtual_ab:
        patch_lines.append("ENABLE_VIRTUAL_AB := true")

    # Flavor-specific configuration
    if flavor == "orangefox":
        patch_lines.extend(
            [
                "",
                "# OrangeFox Recovery Project Flags",
                f"OF_MAINTAINER := {maintainer}",
                f"OF_SCREEN_H := {disp.height}",
                f"OF_AB_DEVICE := {1 if dev.is_ab else 0}",
                f"OF_VIRTUAL_AB_DEVICE := {1 if dev.virtual_ab else 0}",
                "OF_USE_MAGISKBOOT := 1",
                "OF_USE_MAGISKBOOT_FOR_ALL_PATCHES := 1",
                "OF_DONT_PATCH_ENCRYPTED_DEVICE := 1",
                "OF_NO_TREBLE_COMPATIBILITY_CHECK := 1",
                "FOX_USE_TWRP_RECOVERY_IMAGE_BUILDER := 1",
                "FOX_ENABLE_APP_MANAGER := 1",
                "FOX_USE_BASH_SHELL := 1",
                "FOX_ASH_IS_BASH := 1",
                "FOX_USE_TAR_BINARY := 1",
                "FOX_USE_SED_BINARY := 1",
                "FOX_USE_XZ_UTILS := 1",
                "FOX_USE_ZSTD_BINARY := 1",
            ]
        )
        # Also write OrangeFox vendorsetup.sh (standard OFRP convention)
        (dt_dir / "vendorsetup.sh").write_text(
            f"""# Auto-generated OrangeFox environment variables by ANI-DeviceTree-Forge
export FOX_BUILD_DEVICE="{dev.codename}"
export OF_MAINTAINER="{maintainer}"
export OF_AB_DEVICE="{1 if dev.is_ab else 0}"
export OF_VIRTUAL_AB_DEVICE="{1 if dev.virtual_ab else 0}"
export OF_SCREEN_H="{disp.height}"
export OF_USE_MAGISKBOOT=1
export OF_USE_MAGISKBOOT_FOR_ALL_PATCHES=1
export OF_DONT_PATCH_ENCRYPTED_DEVICE=1
export OF_NO_TREBLE_COMPATIBILITY_CHECK=1
export ALLOW_MISSING_DEPENDENCIES=true
export LC_ALL="C"
""",
            encoding="utf-8",
        )
    elif flavor == "pbrp":
        patch_lines.extend(
            [
                "",
                "# PitchBlack Recovery Project Flags",
                f"PB_MAINTAINER := {maintainer}",
                "PB_TORCH_PATH := /sys/class/leds/flashlight",
            ]
        )
        # Provide pb_<codename>.mk wrapper inheriting twrp_<codename>.mk
        twrp_mk = dt_dir / f"twrp_{dev.codename}.mk"
        if twrp_mk.is_file():
            (dt_dir / f"pb_{dev.codename}.mk").write_text(
                f"""$(call inherit-product, device/{dev.vendor}/{dev.codename}/twrp_{dev.codename}.mk)
PRODUCT_NAME := pb_{dev.codename}
""",
                encoding="utf-8",
            )

    bc_path.write_text(existing_bc + "\n".join(patch_lines) + "\n", encoding="utf-8")

    # Normalize AndroidProducts.mk to ensure twrp_<codename>.mk is registered cleanly
    ap_path = dt_dir / "AndroidProducts.mk"
    if ap_path.is_file():
        ap_txt = ap_path.read_text(encoding="utf-8", errors="replace")
        if flavor == "pbrp" and f"pb_{dev.codename}.mk" not in ap_txt and (dt_dir / f"pb_{dev.codename}.mk").is_file():
            ap_txt += f"\nPRODUCT_MAKEFILES += $(LOCAL_DIR)/pb_{dev.codename}.mk\n"
            ap_path.write_text(ap_txt, encoding="utf-8")

    return len(ordered_names), ordered_names


def detect_makefile_name(dt_dir: Path, dev: DeviceIdentity, flavor: str) -> str:
    if flavor == "pbrp" and (dt_dir / f"pb_{dev.codename}.mk").is_file():
        return f"pb_{dev.codename}"
    for prefix in ("twrp", "omni", "fox", "pb"):
        if (dt_dir / f"{prefix}_{dev.codename}.mk").is_file():
            return f"{prefix}_{dev.codename}"
    # Fallback: parse AndroidProducts.mk
    ap = dt_dir / "AndroidProducts.mk"
    if ap.is_file():
        m = re.search(r"([a-z0-9_]+_" + re.escape(dev.codename) + r")\.mk", ap.read_text(encoding="utf-8", errors="replace"))
        if m:
            return m.group(1)
    return f"twrp_{dev.codename}"


def write_forge_report(
    dt_dir: Path,
    dev: DeviceIdentity,
    disp: DisplayInfo,
    layout: PartitionLayout,
    flavor: str,
    build_target: str,
    makefile_name: str,
    used_twrpdtgen: bool,
    ko_names: List[str],
) -> None:
    report = f"""# ANI-DeviceTree-Forge — Recovery Tree Report (`{dev.vendor}/{dev.codename}`)

| Property | Value |
| :--- | :--- |
| **Device** | {dev.brand} {dev.model} (`{dev.codename}`) |
| **Vendor / Platform** | `{dev.vendor}` / `{dev.platform}` |
| **Android / API** | Android {dev.android_version} (SDK {dev.sdk_version}, Shipping API {dev.first_api_level}) |
| **Kernel** | `{dev.kernel_version}` ({'GKI' if dev.is_gki else 'Non-GKI'}) |
| **Partition Layout** | {'Virtual A/B' if dev.virtual_ab else ('A/B' if dev.is_ab else 'A-only')} / {'Dynamic (`super`)' if layout.dynamic_partitions else 'Legacy'} |
| **Recovery Flavor** | `{flavor}` (`{makefile_name}`) |
| **Build Target** | `{build_target}image` |
| **Display** | `{disp.width}x{disp.height}` (`{disp.twrp_theme}`) |
| **Generator Engine** | `{'twrpdtgen + ANI Live Patcher' if used_twrpdtgen else 'ANI Built-in Skeleton + Live Patcher'}` |
| **Bundled GKI `.ko` Modules** | `{len(ko_names)}` |

## Safety & Testing Instructions

> **ALWAYS test with `fastboot boot` before permanently flashing!**

```bash
# 1. Boot temporarily without modifying any partition (safe!)
fastboot boot {build_target}.img
```

- **Target Scope:** Boot + Touch + ADB + USB-OTG/SD + Flashing.
- **FBE `/data` Decryption:** Stock `fileencryption=` flags were preserved as comments inside `recovery/root/system/etc/recovery.fstab`. Adding full Android 13–16+ Keymint/Gatekeeper FBE decryption requires matching vendor crypto HAL blobs and is intentionally left as an optional manual post-bringup step so the recovery boots reliably first.
- **GKI `vendor_boot` Caution:** On Android 12–16+ devices where recovery lives inside `vendor_boot`, **never** flash an untested image directly over `vendor_boot_a`/`vendor_boot_b` without keeping a backup of your stock `vendor_boot.img` (already saved inside your ANI dump!).

## Bundled Kernel Modules (`recovery/root/vendor/lib/modules/`)

{chr(10).join(f'- `{m}`' for m in ko_names) if ko_names else '_None (built-in kernel drivers or skipped by user)._'}
"""
    (dt_dir / "FORGE_REPORT.md").write_text(report, encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description="ANI-DeviceTree-Forge Recovery Device Tree Generator")
    ap.add_argument("--dump", required=True, help="Path to recovery_dump_<codename>.zip/.tar.gz or extracted directory")
    ap.add_argument("--output-dir", default=".", help="Repository root where device/<vendor>/<codename> will be written")
    ap.add_argument("--recovery-flavor", default="twrp", choices=["twrp", "orangefox", "pbrp"])
    ap.add_argument("--maintainer", default="ANI-DeviceTree-Forge")
    ap.add_argument("--vendor", default="", help="Optional vendor override")
    ap.add_argument("--codename", default="", help="Optional codename override")
    ap.add_argument("--skip-twrpdtgen", action="store_true", help="Skip invoking twrpdtgen and use built-in generator")
    ap.add_argument("--meta-out", default="", help="Optional JSON file path to write resolved build metadata")
    args = ap.parse_args()

    with tempfile.TemporaryDirectory(prefix="ani_forge_rec_") as tmp:
        tmp_path = Path(tmp)
        dump_dir = extract_dump_archive(Path(args.dump), tmp_path / "dump")
        manifest = load_manifest(dump_dir)
        props = parse_props(dump_dir)
        dev = resolve_device_identity(manifest, props, args.vendor, args.codename)
        disp = parse_display_info(dump_dir)
        layout = parse_partitions(dump_dir, dev.vendor)
        fstab_entries = parse_fstab_files(dump_dir)

        primary_img, build_target = detect_primary_image(dump_dir, manifest, dev)
        dt_rel = f"device/{dev.vendor}/{dev.codename}"
        dt_dir = Path(args.output_dir).resolve() / dt_rel

        if dt_dir.exists():
            shutil.rmtree(dt_dir)
        dt_dir.mkdir(parents=True, exist_ok=True)

        used_twrpdtgen = False
        if primary_img is not None and not args.skip_twrpdtgen:
            gen_dir = run_twrpdtgen(primary_img, tmp_path / "twrpdtgen_out")
            if gen_dir is not None and gen_dir.is_dir():
                shutil.copytree(gen_dir, dt_dir, dirs_exist_ok=True)
                used_twrpdtgen = True

        if not used_twrpdtgen:
            print(f"[forge] Building clean recovery tree skeleton for {dt_rel} (target: {build_target}image)...")
            generate_fallback_skeleton(dt_dir, dev, disp, layout, build_target, dump_dir)

        ko_count, ko_names = patch_recovery_tree(
            dt_dir=dt_dir,
            dump_dir=dump_dir,
            dev=dev,
            disp=disp,
            layout=layout,
            fstab_entries=fstab_entries,
            flavor=args.recovery_flavor,
            maintainer=args.maintainer,
            build_target=build_target,
        )

        makefile_name = detect_makefile_name(dt_dir, dev, args.recovery_flavor)
        write_forge_report(
            dt_dir=dt_dir,
            dev=dev,
            disp=disp,
            layout=layout,
            flavor=args.recovery_flavor,
            build_target=build_target,
            makefile_name=makefile_name,
            used_twrpdtgen=used_twrpdtgen,
            ko_names=ko_names,
        )

        meta = {
            "vendor": dev.vendor,
            "codename": dev.codename,
            "device_path": dt_rel,
            "makefile_name": makefile_name,
            "build_target": build_target,
            "recovery_flavor": args.recovery_flavor,
            "ab_device": "1" if dev.is_ab else "0",
            "virtual_ab": "1" if dev.virtual_ab else "0",
            "dynamic_partitions": "1" if layout.dynamic_partitions else "0",
            "android_version": dev.android_version,
            "gki_modules_count": str(ko_count),
            "used_twrpdtgen": "true" if used_twrpdtgen else "false",
        }

        if args.meta_out:
            meta_p = Path(args.meta_out)
            meta_p.parent.mkdir(parents=True, exist_ok=True)
            meta_p.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

        write_github_output(meta)
        print(f"[forge] Recovery device tree ready at: {dt_dir}")
        print(json.dumps(meta, indent=2))


if __name__ == "__main__":
    main()
