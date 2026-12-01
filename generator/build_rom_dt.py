#!/usr/bin/env python3
"""
ANI-DeviceTree-Forge — Mode 2: Custom ROM Bringup Device Tree Generator (AOSP / LineageOS).

Processes the compact (~15-50 MB) `rom_dump_<codename>.zip` created on-device by ANI
and generates a clean, clone-ready bringup skeleton in `device/<vendor>/<codename>`:
  - Android.bp, Android.mk, AndroidProducts.mk
  - lineage_<codename>.mk (or aosp_<codename>.mk)
  - BoardConfig.mk (exact partition sizes, dynamic partition groups, AB/VAB, VINTF, SELinux)
  - device.mk (auto-detected AIDL/HIDL HAL packages from VINTF + lshal, configs copy rules)
  - proprietary-files.txt (categorized from on-device vendor_inventory.tsv)
  - extract-files.py & setup-makefiles.py (modern LineageOS extract_utils Python templates)
  - system.prop, vendor.prop, configs/, rootdir/etc/, vintf/, BRINGUP_CHECKLIST.md
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402
    DeviceIdentity,
    DisplayInfo,
    PartitionLayout,
    VintfHal,
    extract_dump_archive,
    load_manifest,
    parse_display_info,
    parse_partitions,
    parse_props,
    parse_vintf_hals,
    resolve_device_identity,
    write_github_output,
)

# Categorization rules for proprietary-files.txt generation
# Structural file types (Kernel Modules, Firmware) take precedence over substring hints.
BLOB_CATEGORIES: List[Tuple[str, re.Pattern]] = [
    ("Kernel Modules", re.compile(r"\.ko(\.[a-z0-9]+)*$", re.I)),
    ("Firmware", re.compile(r"(^vendor/firmware/|^odm/firmware/|\.mbn$|\.mdt$|\.bin$|\.fw$|\.elf$)", re.I)),
    ("Audio", re.compile(r"(audio|acdb|soundtrigger|tinymix|cirrus|aw88|tas25|mixer_paths|dolby)", re.I)),
    ("Bluetooth", re.compile(r"(bluetooth|bt_|libbt|bthost|wcnss|qca_cld)", re.I)),
    ("Camera", re.compile(r"(camera|camx|chi|chromatix|mmcamera|ois|actuator|eeprom|sensor_.*_lib|libmorpho|arcsoft)", re.I)),
    ("Display & Graphics", re.compile(r"(display|gralloc|hwcomposer|composer|egl|vulkan|adreno|mali|pvr|qdcm|sde_|sdm_|libdrm|libGLES)", re.I)),
    ("DRM", re.compile(r"(drm|widevine|wvdrm|clearkey|oemcrypto|hdcp)", re.I)),
    ("Fingerprint & Biometrics", re.compile(r"(fingerprint|biometrics|goodix|fpc|silead|egis|focal_fp|face)", re.I)),
    ("Gatekeeper & Keymint", re.compile(r"(gatekeeper|keymaster|keymint|weaver|strongbox|qsee|trustzone|tee|km_|gk_)", re.I)),
    ("GNSS / GPS", re.compile(r"(gnss|gps|loc_|iztaf|xtwifi|flp|sap\.conf|izat)", re.I)),
    ("Media & Codecs", re.compile(r"(media|codec|c2_|omx|vpp|stagefright|video|hevc|avc)", re.I)),
    ("NFC & Secure Element", re.compile(r"(nfc|nqnfc|nxp|st21|ese|secure_element)", re.I)),
    ("Power, Perf & Thermal", re.compile(r"(power|perf|thermal|mi_thermal|iop|energy|boost)", re.I)),
    ("Radio / RIL / IMS", re.compile(r"(ril|qcril|qmi|imsrc|ims|radio|modem|telephony|cne|dpm|netmgr|rmt_storage|tftp_server|pd-mapper)", re.I)),
    ("Sensors", re.compile(r"(sensor|ssc|slpi|sns_|qsh)", re.I)),
    ("Wi-Fi", re.compile(r"(wifi|wlan|wpa_supplicant|hostapd|cnss|cld80211|wifi_hal)", re.I)),
]

# Files typically built from AOSP/LineageOS source (excluded from proprietary-files.txt)
AOSP_SKIP_PATTERNS = re.compile(
    r"(^vendor/etc/vintf/|"
    r"^vendor/etc/selinux/|"
    r"^vendor/etc/init/android\.hardware\.|"
    r"^vendor/etc/fstab\.|"
    r"^vendor/build\.prop$|"
    r"^vendor/default\.prop$|"
    r"^vendor/etc/build\.prop$|"
    r"^vendor/etc/permissions/android\.hardware\.|"
    r"libbase\.so$|libc\+\+\.so$|liblog\.so$|libutils\.so$|libcutils\.so$|libhidlbase\.so$|libbinder_ndk\.so$)",
    re.I,
)

# Map VINTF HAL prefixes to common AOSP/LineageOS PRODUCT_PACKAGES hints
HAL_PACKAGE_HINTS: Dict[str, List[str]] = {
    "android.hardware.audio": ["android.hardware.audio.service"],
    "android.hardware.bluetooth": ["android.hardware.bluetooth.audio-impl"],
    "android.hardware.drm": ["android.hardware.drm-service.clearkey"],
    "android.hardware.gatekeeper": ["android.hardware.gatekeeper@1.0-service"],
    "android.hardware.gnss": ["android.hardware.gnss@2.1-service"],
    "android.hardware.graphics.allocator": ["android.hardware.graphics.allocator-service"],
    "android.hardware.graphics.composer": ["android.hardware.graphics.composer3-service"],
    "android.hardware.health": ["android.hardware.health-service.example"],
    "android.hardware.light": ["android.hardware.lights-service.example"],
    "android.hardware.media.c2": ["android.hardware.media.c2@1.2-default"],
    "android.hardware.memtrack": ["android.hardware.memtrack-service.example"],
    "android.hardware.nfc": ["android.hardware.nfc-service.nxp"],
    "android.hardware.power": ["android.hardware.power-service"],
    "android.hardware.sensors": ["android.hardware.sensors-service.multihal"],
    "android.hardware.thermal": ["android.hardware.thermal-service"],
    "android.hardware.usb": ["android.hardware.usb-service"],
    "android.hardware.vibrator": ["android.hardware.vibrator-service.example"],
    "android.hardware.wifi": ["android.hardware.wifi-service"],
}


def filter_device_props(props: Dict[str, str], prefixes: Tuple[str, ...]) -> List[str]:
    """Filter stable device-relevant properties, omitting volatile runtime & build-date keys."""
    volatile = re.compile(
        r"^(ro\.build\.date|ro\.boot\.serialno|ro\.serialno|init\.svc\.|sys\.|persist\.sys\.boot|"
        r"ro\.boot\.vbmeta|ro\.boot\.verifiedbootstate|ro\.boot\.slot|debug\.|log\.|gsm\.|"
        r"dhcp\.|net\.|ril\.|vendor\.debug\.|ro\.boottime\.|ro\.crypto\.)",
        re.I,
    )
    out: List[str] = []
    for k in sorted(props.keys()):
        if not k.startswith(prefixes):
            continue
        if volatile.match(k):
            continue
        v = props[k]
        if not v or len(v) > 200 or "\n" in v:
            continue
        out.append(f"{k}={v}")
    return out


def build_proprietary_files_txt(dump_dir: Path, dev: DeviceIdentity) -> Tuple[str, int]:
    """Parse vendor_inventory.tsv and output a categorized proprietary-files.txt."""
    inv = dump_dir / "vendor_inventory.tsv"
    categorized: Dict[str, List[str]] = defaultdict(list)
    total = 0

    if inv.is_file():
        for line in inv.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split("\t")
            if not parts or not parts[0].strip():
                continue
            rel = parts[0].strip().lstrip("/")
            if AOSP_SKIP_PATTERNS.search(rel):
                continue

            # Format path for LineageOS extract_utils: vendor/... stays vendor/...
            matched_cat = "Miscellaneous"
            for cat, pat in BLOB_CATEGORIES:
                if pat.search(rel):
                    matched_cat = cat
                    break
            categorized[matched_cat].append(rel)
            total += 1

    lines = [
        f"# Proprietary files for {dev.brand} {dev.model} ({dev.vendor}/{dev.codename})",
        "# Auto-scanned & categorized by ANI-DeviceTree-Forge.",
        "# Review & trim AOSP-built or OEM bloat files before running ./extract-files.py!",
        "",
    ]

    if total == 0:
        lines.extend(
            [
                "# No vendor_inventory.tsv entries were found in the dump.",
                "# Re-run ANI-DeviceTree-Forge with 'Vendor & ODM Proprietary Blob Scan' enabled,",
                "# or populate your vendor blobs here manually.",
                "",
            ]
        )
        return "\n".join(lines), 0

    ordered_cats = [c for c, _ in BLOB_CATEGORIES] + ["Miscellaneous"]
    for cat in ordered_cats:
        items = sorted(set(categorized.get(cat, [])))
        if not items:
            continue
        lines.append(f"# {cat} ({len(items)})")
        lines.extend(items)
        lines.append("")

    return "\n".join(lines), total


def copy_dumped_configs(dump_dir: Path, dt_dir: Path) -> Dict[str, List[Tuple[str, str]]]:
    """
    Copy dumped audio/media/permission XMLs, fstab, init rc, and VINTF manifests
    into the generated device tree and return PRODUCT_COPY_FILES mappings.
    """
    copied: Dict[str, List[Tuple[str, str]]] = {
        "audio": [],
        "media": [],
        "permissions": [],
        "rootdir": [],
        "vintf": [],
    }

    # Audio XMLs
    src_audio = dump_dir / "configs" / "audio"
    if src_audio.is_dir():
        dst_audio = dt_dir / "configs" / "audio"
        for f in sorted(src_audio.glob("*")):
            if f.is_file():
                dst_audio.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, dst_audio / f.name)
                copied["audio"].append((f"configs/audio/{f.name}", f"$(TARGET_COPY_OUT_VENDOR)/etc/{f.name}"))

    # Media XMLs
    src_media = dump_dir / "configs" / "media"
    if src_media.is_dir():
        dst_media = dt_dir / "configs" / "media"
        for f in sorted(src_media.glob("*")):
            if f.is_file():
                dst_media.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, dst_media / f.name)
                copied["media"].append((f"configs/media/{f.name}", f"$(TARGET_COPY_OUT_VENDOR)/etc/{f.name}"))

    # Rootdir: fstab & vendor init rc
    dst_etc = dt_dir / "rootdir" / "etc"
    src_fstab = dump_dir / "fstab"
    if src_fstab.is_dir():
        for f in sorted(src_fstab.glob("*")):
            if f.is_file() and "vendor__etc__fstab" in f.name:
                orig_name = f.name.split("vendor__etc__", 1)[1]
                dst_etc.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, dst_etc / orig_name)
                copied["rootdir"].append((f"rootdir/etc/{orig_name}", f"$(TARGET_COPY_OUT_VENDOR)/etc/{orig_name}"))

    src_init = dump_dir / "init" / "vendor"
    if src_init.is_dir():
        for f in sorted(src_init.rglob("*.rc")):
            if f.is_file():
                rel = f.relative_to(src_init)
                target = dst_etc / "init" / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, target)
                copied["rootdir"].append((f"rootdir/etc/init/{rel.as_posix()}", f"$(TARGET_COPY_OUT_VENDOR)/etc/init/{rel.as_posix()}"))

    # VINTF manifests
    src_vintf = dump_dir / "vintf" / "vendor"
    if src_vintf.is_dir():
        dst_vintf = dt_dir / "vintf"
        for f in sorted(src_vintf.glob("*.xml")):
            if f.is_file():
                dst_vintf.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, dst_vintf / f.name)
                copied["vintf"].append((f"vintf/{f.name}", f.name))

    # Reference SELinux contexts (copied into sepolicy/reference/ so they never break initial build)
    src_se = dump_dir / "selinux"
    if src_se.is_dir() and any(src_se.iterdir()):
        dst_se_ref = dt_dir / "sepolicy" / "reference"
        dst_se_ref.mkdir(parents=True, exist_ok=True)
        for f in sorted(src_se.iterdir()):
            if f.is_file():
                shutil.copy2(f, dst_se_ref / f.name)

    return copied


def generate_rom_tree(
    dump_dir: Path,
    out_root: Path,
    dev: DeviceIdentity,
    disp: DisplayInfo,
    layout: PartitionLayout,
    props: Dict[str, str],
    hals: List[VintfHal],
    rom_flavor: str,
    target_branch: str,
    maintainer: str,
) -> Dict[str, str]:
    dt_rel = f"device/{dev.vendor}/{dev.codename}"
    dt_dir = out_root / dt_rel
    if dt_dir.exists():
        shutil.rmtree(dt_dir)
    dt_dir.mkdir(parents=True, exist_ok=True)

    is_64 = "64" in dev.arch
    has_32 = bool(dev.abi32)
    product_prefix = "lineage" if rom_flavor == "lineage" else "aosp"
    product_mk = f"{product_prefix}_{dev.codename}.mk"

    copied = copy_dumped_configs(dump_dir, dt_dir)
    prop_files_txt, blob_count = build_proprietary_files_txt(dump_dir, dev)

    # 1. Android.bp
    (dt_dir / "Android.bp").write_text(
        f"""// Automatically generated by ANI-DeviceTree-Forge for {dev.vendor}/{dev.codename}
soong_namespace {{
    imports: [
    ],
}}
""",
        encoding="utf-8",
    )

    # 2. Android.mk
    (dt_dir / "Android.mk").write_text(
        f"""LOCAL_PATH := $(call my-dir)

ifeq ($(TARGET_DEVICE),{dev.codename})
include $(call all-subdir-makefiles,$(LOCAL_PATH))
endif
""",
        encoding="utf-8",
    )

    # 3. AndroidProducts.mk
    (dt_dir / "AndroidProducts.mk").write_text(
        f"""PRODUCT_MAKEFILES := \\
    $(LOCAL_DIR)/{product_mk}

COMMON_LUNCH_CHOICES := \\
    {product_prefix}_{dev.codename}-user \\
    {product_prefix}_{dev.codename}-userdebug \\
    {product_prefix}_{dev.codename}-eng
""",
        encoding="utf-8",
    )

    # 4. lineage_<codename>.mk / aosp_<codename>.mk
    core_abi_mk = "core_64_bit_only.mk" if (is_64 and not has_32) else ("core_64_bit.mk" if is_64 else "core_base.mk")
    lineage_inherit = (
        "$(call inherit-product, vendor/lineage/config/common_full_phone.mk)\n"
        if rom_flavor == "lineage"
        else ""
    )
    fp_override = ""
    if dev.fingerprint:
        fp_override = f'\nBUILD_FINGERPRINT := {dev.fingerprint}\n'
        if dev.build_description:
            fp_override += f'PRODUCT_BUILD_PROP_OVERRIDES += \\\n    BuildDesc="{dev.build_description}" \\\n    BuildFingerprint={dev.fingerprint}\n'

    (dt_dir / product_mk).write_text(
        f"""# Inherit from common AOSP configuration
$(call inherit-product, $(SRC_TARGET_DIR)/product/{core_abi_mk})
$(call inherit-product, $(SRC_TARGET_DIR)/product/full_base_telephony.mk)

# Inherit device configuration
$(call inherit-product, {dt_rel}/device.mk)

# Inherit ROM-specific configuration
{lineage_inherit}
# Device identifier
PRODUCT_NAME := {product_prefix}_{dev.codename}
PRODUCT_DEVICE := {dev.codename}
PRODUCT_MANUFACTURER := {dev.vendor}
PRODUCT_BRAND := {dev.brand}
PRODUCT_MODEL := {dev.model}

PRODUCT_GMS_CLIENTID_BASE := android-{dev.vendor}
{fp_override}""",
        encoding="utf-8",
    )

    # 5. BoardConfig.mk
    boot_sz = layout.partitions.get(f"boot{dev.slot_suffix}", layout.partitions.get("boot", 67108864))
    dtbo_sz = layout.partitions.get(f"dtbo{dev.slot_suffix}", layout.partitions.get("dtbo", 0))
    vboot_sz = layout.partitions.get(f"vendor_boot{dev.slot_suffix}", layout.partitions.get("vendor_boot", 0))
    init_boot_sz = layout.partitions.get(f"init_boot{dev.slot_suffix}", layout.partitions.get("init_boot", 0))
    rec_sz = layout.partitions.get(f"recovery{dev.slot_suffix}", layout.partitions.get("recovery", 0))

    part_lines = [f"BOARD_BOOTIMAGE_PARTITION_SIZE := {boot_sz}"]
    if init_boot_sz:
        part_lines.append(f"BOARD_INIT_BOOT_IMAGE_PARTITION_SIZE := {init_boot_sz}")
    if vboot_sz:
        part_lines.append(f"BOARD_VENDOR_BOOTIMAGE_PARTITION_SIZE := {vboot_sz}")
    if dtbo_sz:
        part_lines.append(f"BOARD_DTBOIMG_PARTITION_SIZE := {dtbo_sz}")
    if rec_sz:
        part_lines.append(f"BOARD_RECOVERYIMAGE_PARTITION_SIZE := {rec_sz}")
    elif dev.is_ab:
        part_lines.append("BOARD_USES_RECOVERY_AS_BOOT := true")
        if vboot_sz:
            part_lines.append("BOARD_MOVE_RECOVERY_RESOURCES_TO_VENDOR_BOOT := true")

    super_section = ""
    if layout.dynamic_partitions and layout.super_size > 0:
        lp_list = " ".join(layout.logical_partitions or ["system", "system_ext", "product", "vendor", "odm"])
        gname = layout.super_group_name
        super_section = f"""# Dynamic Partitions (from live lpdump / blockdev)
BOARD_SUPER_PARTITION_SIZE := {layout.super_size}
BOARD_SUPER_PARTITION_GROUPS := {gname}
BOARD_{gname.upper()}_SIZE := {layout.super_group_size}
BOARD_{gname.upper()}_PARTITION_LIST := {lp_list}
"""

    vintf_section = []
    if (dt_dir / "vintf" / "manifest.xml").is_file():
        vintf_section.append("DEVICE_MANIFEST_FILE += $(DEVICE_PATH)/vintf/manifest.xml")
    if (dt_dir / "vintf" / "compatibility_matrix.xml").is_file():
        vintf_section.append("DEVICE_MATRIX_FILE := $(DEVICE_PATH)/vintf/compatibility_matrix.xml")
    if not vintf_section:
        vintf_section.append("# Add DEVICE_MANIFEST_FILE / DEVICE_FRAMEWORK_COMPATIBILITY_MATRIX_FILE here")

    second_arch_block = ""
    if is_64 and has_32:
        second_arch_block = """TARGET_2ND_ARCH := arm
TARGET_2ND_ARCH_VARIANT := armv8-a
TARGET_2ND_CPU_ABI := armeabi-v7a
TARGET_2ND_CPU_ABI2 := armeabi
TARGET_2ND_CPU_VARIANT := generic
"""

    (dt_dir / "BoardConfig.mk").write_text(
        f"""#
# Copyright (C) 2026 The LineageOS / AOSP Project
# Generated by ANI-DeviceTree-Forge ({target_branch})
#

DEVICE_PATH := {dt_rel}

# Architecture
TARGET_ARCH := {'arm64' if is_64 else 'arm'}
TARGET_ARCH_VARIANT := {'armv8-a' if is_64 else 'armv7-a-neon'}
TARGET_CPU_ABI := {'arm64-v8a' if is_64 else 'armeabi-v7a'}
TARGET_CPU_VARIANT := generic
{second_arch_block}
# Platform & Bootloader
TARGET_BOARD_PLATFORM := {dev.platform}
TARGET_BOOTLOADER_BOARD_NAME := {dev.bootloader_board}

# Kernel (GKI: {'yes' if dev.is_gki else 'no'} | Stock: {dev.kernel_version})
BOARD_KERNEL_PAGESIZE := 4096
BOARD_BOOT_HEADER_VERSION := {'4' if dev.is_gki else '3'}
BOARD_MKBOOTIMG_ARGS += --header_version $(BOARD_BOOT_HEADER_VERSION)
# TODO: Point TARGET_KERNEL_SOURCE or prebuilt kernel/dtbo paths for local builds:
# TARGET_KERNEL_SOURCE := kernel/{dev.vendor}/{dev.codename}
# TARGET_KERNEL_CONFIG := {dev.codename}_defconfig

# Partitions
BOARD_FLASH_BLOCK_SIZE := 262144
{chr(10).join(part_lines)}
{'AB_OTA_UPDATER := true' if dev.is_ab else '# Non-A/B device'}
{'BOARD_USES_METADATA_PARTITION := true' if any(k.startswith('metadata') for k in layout.partitions) else ''}
BOARD_SYSTEMIMAGE_FILE_SYSTEM_TYPE := erofs
BOARD_VENDORIMAGE_FILE_SYSTEM_TYPE := erofs
BOARD_PRODUCTIMAGE_FILE_SYSTEM_TYPE := erofs
BOARD_SYSTEM_EXTIMAGE_FILE_SYSTEM_TYPE := erofs
TARGET_COPY_OUT_VENDOR := vendor
TARGET_COPY_OUT_PRODUCT := product
TARGET_COPY_OUT_SYSTEM_EXT := system_ext
TARGET_COPY_OUT_ODM := odm

{super_section}
# Display
TARGET_SCREEN_DENSITY := {disp.density}

# Properties
TARGET_SYSTEM_PROP += $(DEVICE_PATH)/system.prop
TARGET_VENDOR_PROP += $(DEVICE_PATH)/vendor.prop

# Verified Boot (AVB)
BOARD_AVB_ENABLE := true
BOARD_AVB_MAKE_VBMETA_IMAGE_ARGS += --flags 3

# VINTF
{chr(10).join(vintf_section)}

# SELinux
BOARD_VENDOR_SEPOLICY_DIRS += $(DEVICE_PATH)/sepolicy/vendor

# Inherit proprietary vendor BoardConfig (generated by ./setup-makefiles.py)
-include vendor/{dev.vendor}/{dev.codename}/BoardConfigVendor.mk
""",
        encoding="utf-8",
    )

    # 6. device.mk (with auto-detected HALs & PRODUCT_COPY_FILES)
    suggested_hal_pkgs: List[str] = []
    seen_pkgs = set()
    for hal in hals:
        for prefix, pkgs in HAL_PACKAGE_HINTS.items():
            if hal.name.startswith(prefix):
                for p in pkgs:
                    if p not in seen_pkgs:
                        seen_pkgs.add(p)
                        suggested_hal_pkgs.append(p)

    copy_entries: List[str] = []
    for group in ("audio", "media", "rootdir"):
        for src_rel, dst_rel in copied[group]:
            copy_entries.append(f"    $(LOCAL_PATH)/{src_rel}:{dst_rel}")

    ab_block = ""
    if dev.virtual_ab:
        ab_block = """# Virtual A/B OTA
$(call inherit-product, $(SRC_TARGET_DIR)/product/virtual_ab_ota/launch_with_vendor_ramdisk.mk)
AB_OTA_POSTINSTALL_CONFIG += \\
    RUN_POSTINSTALL_system=true \\
    POSTINSTALL_PATH_system=system/bin/otapreopt_script \\
    FILESYSTEM_TYPE_system=erofs \\
    POSTINSTALL_OPTIONAL_system=true
"""
    elif dev.is_ab:
        ab_block = """# A/B OTA
PRODUCT_PACKAGES += \\
    otapreopt_script \\
    update_engine \\
    update_engine_sideload \\
    update_verifier
"""

    copy_block = ""
    if copy_entries:
        copy_block = "PRODUCT_COPY_FILES += \\\n" + " \\\n".join(copy_entries) + "\n"

    hal_pkg_block = ""
    if suggested_hal_pkgs:
        hal_pkg_block = (
            "# Auto-suggested HAL packages matched from live VINTF manifests & lshal\n"
            "# (Uncomment/replace with SoC-specific HALs from your platform tree)\n"
            "# PRODUCT_PACKAGES += \\\n"
            + "\n".join(f"#     {p} \\" for p in suggested_hal_pkgs[:-1])
            + (f"\n#     {suggested_hal_pkgs[-1]}\n" if suggested_hal_pkgs else "")
        )

    (dt_dir / "device.mk").write_text(
        f"""#
# Device bringup configuration for {dev.brand} {dev.model} ({dev.vendor}/{dev.codename})
# Generated by ANI-DeviceTree-Forge
#

LOCAL_PATH := {dt_rel}

# Shipping API level & Dynamic Partitions
PRODUCT_SHIPPING_API_LEVEL := {dev.first_api_level}
{'PRODUCT_USE_DYNAMIC_PARTITIONS := true' if layout.dynamic_partitions else '# Non-dynamic partitions'}
PRODUCT_SOONG_NAMESPACES += \\
    $(LOCAL_PATH)

{ab_block}
# Display density
PRODUCT_AAPT_CONFIG := normal
PRODUCT_AAPT_PREF_CONFIG := xxhdpi

# Fastbootd
PRODUCT_PACKAGES += \\
    fastbootd

{hal_pkg_block}
{copy_block}
# Inherit proprietary vendor blobs (generated by ./extract-files.py)
$(call inherit-product-if-exists, vendor/{dev.vendor}/{dev.codename}/{dev.codename}-vendor.mk)
""",
        encoding="utf-8",
    )

    # 7. system.prop & vendor.prop
    sys_props = filter_device_props(props, ("ro.product.", "ro.config.", "ro.surface_flinger.", "persist.sys."))
    ven_props = filter_device_props(props, ("ro.vendor.", "persist.vendor.", "vendor.", "ro.hardware."))
    (dt_dir / "system.prop").write_text(
        f"# System properties for {dev.vendor}/{dev.codename} (filtered by ANI-DeviceTree-Forge)\n"
        + "\n".join(sys_props)
        + "\n",
        encoding="utf-8",
    )
    (dt_dir / "vendor.prop").write_text(
        f"# Vendor properties for {dev.vendor}/{dev.codename} (filtered by ANI-DeviceTree-Forge)\n"
        + "\n".join(ven_props)
        + "\n",
        encoding="utf-8",
    )

    # 8. Starter sepolicy/vendor/file_contexts
    se_dir = dt_dir / "sepolicy" / "vendor"
    se_dir.mkdir(parents=True, exist_ok=True)
    (se_dir / "file_contexts").write_text(
        f"# Custom vendor SELinux file_contexts for {dev.vendor}/{dev.codename}\n"
        "# Reference stock SELinux contexts (if dumped) are saved under sepolicy/reference/.\n",
        encoding="utf-8",
    )

    # 9. proprietary-files.txt
    (dt_dir / "proprietary-files.txt").write_text(prop_files_txt, encoding="utf-8")

    # 10. extract-files.py & setup-makefiles.py (LineageOS 21/22+ extract_utils)
    extract_py = f"""#!/usr/bin/env -S PYTHONPATH=../../../tools/extract-utils python3
#
# SPDX-FileCopyrightText: 2026 The LineageOS Project
# SPDX-License-Identifier: Apache-2.0
#
# Generated by ANI-DeviceTree-Forge for {dev.vendor}/{dev.codename}.
# Usage on your local Linux build PC:
#   - From a connected ADB device:
#       ./extract-files.py
#   - From an extracted local_blobs_{dev.codename}.tar (optional ANI local backup):
#       mkdir -p ~/blobs_{dev.codename} && tar -xf local_blobs_{dev.codename}.tar -C ~/blobs_{dev.codename}
#       ./extract-files.py ~/blobs_{dev.codename}
#

from extract_utils.fixups_blob import (
    blob_fixup,
    blob_fixups_user_type,
)
from extract_utils.fixups_lib import (
    lib_fixups,
    lib_fixups_user_type,
)
from extract_utils.main import (
    ExtractUtils,
    ExtractUtilsModule,
)

namespace_imports = [
    '{dt_rel}',
]

blob_fixups: blob_fixups_user_type = {{
    # Add device-specific patchelf / binary fixups here during bringup
}}

module = ExtractUtilsModule(
    '{dev.codename}',
    '{dev.vendor}',
    blob_fixups=blob_fixups,
    lib_fixups=lib_fixups,
    namespace_imports=namespace_imports,
)

if __name__ == '__main__':
    utils = ExtractUtils.device(module)
    utils.run()
"""
    (dt_dir / "extract-files.py").write_text(extract_py, encoding="utf-8")

    setup_py = f"""#!/usr/bin/env -S PYTHONPATH=../../../tools/extract-utils python3
#
# SPDX-FileCopyrightText: 2026 The LineageOS Project
# SPDX-License-Identifier: Apache-2.0
#

from extract_utils.main import (
    ExtractUtils,
    ExtractUtilsModule,
)

module = ExtractUtilsModule(
    '{dev.codename}',
    '{dev.vendor}',
    namespace_imports=['{dt_rel}'],
)

if __name__ == '__main__':
    utils = ExtractUtils.device(module)
    utils.run()
"""
    (dt_dir / "setup-makefiles.py").write_text(setup_py, encoding="utf-8")

    # 11. BRINGUP_CHECKLIST.md
    aidl_hals = [h for h in hals if h.hal_format == "aidl"]
    hidl_hals = [h for h in hals if h.hal_format == "hidl"]

    def _fmt_hals(items: List[VintfHal]) -> str:
        if not items:
            return "_None detected in dump._"
        return "\n".join(
            f"- `{h.name}` (`{', '.join(h.versions) or '1'}`)"
            for h in items
        )

    checklist = f"""# Custom ROM Bringup Checklist — `{dev.vendor}/{dev.codename}`

Generated by **ANI-DeviceTree-Forge** (`{rom_flavor}` / `{target_branch}` | Maintainer: `{maintainer}`).

## Hardware & Partition Summary

| Field | Detected Value |
| :--- | :--- |
| **Model / Brand** | {dev.brand} {dev.model} (`{dev.codename}`) |
| **Platform / SoC** | `{dev.platform}` (`{dev.bootloader_board}`) |
| **Architecture** | `{dev.arch}` (64-bit: `{','.join(dev.abi64) or 'none'}` / 32-bit: `{','.join(dev.abi32) or '64-bit only'}`) |
| **Stock Android / Shipping API** | Android {dev.android_version} (SDK {dev.sdk_version} / First API `{dev.first_api_level}`) |
| **Kernel** | `{dev.kernel_version}` ({'GKI 2.0' if dev.is_gki else 'Non-GKI'}) |
| **OTA Layout** | {'Virtual A/B' if dev.virtual_ab else ('A/B' if dev.is_ab else 'A-only')} |
| **Dynamic `super` Partition** | `{'Yes (' + str(layout.super_size) + ' bytes)' if layout.dynamic_partitions else 'No'}` |
| **Logical Partitions** | `{', '.join(layout.logical_partitions) or 'N/A'}` |
| **Scanned Vendor Blobs** | `{blob_count}` entries in `proprietary-files.txt` |

## Detected VINTF / Live HALs ({len(hals)} total)

### AIDL HALs ({len(aidl_hals)})
{_fmt_hals(aidl_hals)}

### HIDL HALs ({len(hidl_hals)})
{_fmt_hals(hidl_hals)}

## Local Build PC Bringup Steps

> **Note:** Full AOSP / LineageOS compilation exceeds free GitHub Actions runner disk & RAM limits. Clone this generated bringup tree onto your local Linux build machine (32+ GB RAM, 300+ GB SSD).

1. **Sync your ROM source** (e.g. LineageOS / AOSP `{target_branch}`):
   ```bash
   repo init -u https://github.com/LineageOS/android.git -b {target_branch} --git-lfs
   repo sync -c --no-clone-bundle --optimized-fetch --prune -j$(nproc)
   ```
2. **Place this device tree** at `{dt_rel}/`.
3. **Review & trim `proprietary-files.txt`**, then extract vendor blobs from your phone (via ADB) or from the optional local `local_blobs_{dev.codename}.tar` backup:
   ```bash
   cd {dt_rel}
   chmod +x extract-files.py setup-makefiles.py
   ./extract-files.py /path/to/extracted_local_blobs_or_adb
   ```
4. **Configure Kernel**: Set `TARGET_KERNEL_SOURCE` (or prebuilt GKI kernel + `vendor_dlkm` modules) in `BoardConfig.mk`.
5. **Select HAL implementations**: Uncomment/adapt the SoC-appropriate HAL packages in `device.mk` matching the AIDL/HIDL versions listed above.
6. **Test lunch & first build**:
   ```bash
   source build/envsetup.sh
   lunch {product_prefix}_{dev.codename}-userdebug
   mka bootimage vendorbootimage
   ```
"""
    (dt_dir / "BRINGUP_CHECKLIST.md").write_text(checklist, encoding="utf-8")

    return {
        "vendor": dev.vendor,
        "codename": dev.codename,
        "device_path": dt_rel,
        "product_name": f"{product_prefix}_{dev.codename}",
        "rom_flavor": rom_flavor,
        "target_branch": target_branch,
        "aidl_hal_count": str(len(aidl_hals)),
        "hidl_hal_count": str(len(hidl_hals)),
        "proprietary_blob_count": str(blob_count),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="ANI-DeviceTree-Forge Custom ROM Bringup Tree Generator")
    ap.add_argument("--dump", required=True, help="Path to rom_dump_<codename>.zip/.tar.gz or extracted directory")
    ap.add_argument("--output-dir", default=".", help="Repository root where device/<vendor>/<codename> will be written")
    ap.add_argument("--rom-flavor", default="lineage", choices=["lineage", "aosp"])
    ap.add_argument("--target-branch", default="lineage-22.2")
    ap.add_argument("--maintainer", default="ANI-DeviceTree-Forge")
    ap.add_argument("--vendor", default="", help="Optional vendor override")
    ap.add_argument("--codename", default="", help="Optional codename override")
    ap.add_argument("--meta-out", default="", help="Optional JSON file path for resolved metadata")
    args = ap.parse_args()

    with tempfile.TemporaryDirectory(prefix="ani_forge_rom_") as tmp:
        dump_dir = extract_dump_archive(Path(args.dump), Path(tmp) / "dump")
        manifest = load_manifest(dump_dir)
        props = parse_props(dump_dir)
        dev = resolve_device_identity(manifest, props, args.vendor, args.codename)
        disp = parse_display_info(dump_dir)
        layout = parse_partitions(dump_dir, dev.vendor)
        hals = parse_vintf_hals(dump_dir)

        meta = generate_rom_tree(
            dump_dir=dump_dir,
            out_root=Path(args.output_dir).resolve(),
            dev=dev,
            disp=disp,
            layout=layout,
            props=props,
            hals=hals,
            rom_flavor=args.rom_flavor,
            target_branch=args.target_branch,
            maintainer=args.maintainer,
        )

        if args.meta_out:
            meta_p = Path(args.meta_out)
            meta_p.parent.mkdir(parents=True, exist_ok=True)
            meta_p.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

        write_github_output(meta)
        print(f"[forge] Custom ROM bringup tree ready at: {Path(args.output_dir).resolve() / meta['device_path']}")
        print(json.dumps(meta, indent=2))


if __name__ == "__main__":
    main()
