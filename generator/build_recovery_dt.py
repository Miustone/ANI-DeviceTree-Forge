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
import gzip
import json
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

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


@dataclass
class VendorBootHeader:
    header_version: int = 4
    page_size: int = 4096
    kernel_addr: int = 0
    ramdisk_addr: int = 0
    tags_addr: int = 0
    cmdline: str = ""
    dtb_size: int = 0
    bootconfig_size: int = 0
    dtb_bytes: bytes = b""
    bootconfig_bytes: bytes = b""


def _align_up(val: int, page: int) -> int:
    if page <= 0:
        return val
    return ((val + page - 1) // page) * page


def parse_vendor_boot_header(img_path: Optional[Path]) -> Optional[VendorBootHeader]:
    """Pure-Python parser for Android vendor_boot v3/v4 (VNDRBOOT) headers."""
    if img_path is None or not img_path.is_file():
        return None
    try:
        data = img_path.read_bytes()
    except OSError:
        return None
    if len(data) < 2112 or data[:8] != b"VNDRBOOT":
        return None

    hdr_ver, page_size, kernel_addr, ramdisk_addr, vram_size = struct.unpack_from("<5I", data, 8)
    cmdline_raw = data[28:2076]
    cmdline = cmdline_raw.split(b"\x00", 1)[0].decode("utf-8", errors="ignore").strip()
    tags_addr, = struct.unpack_from("<I", data, 2076)
    header_size, dtb_size = struct.unpack_from("<2I", data, 2096)

    vtable_size = 0
    bootconfig_size = 0
    if hdr_ver >= 4 and len(data) >= 2128:
        vtable_size, _vtable_num, _vtable_entsz, bootconfig_size = struct.unpack_from("<4I", data, 2112)

    if page_size not in (2048, 4096, 8192, 16384):
        page_size = 4096
    if header_size == 0:
        header_size = 2128 if hdr_ver >= 4 else 2112

    off_ramdisk = _align_up(header_size, page_size)
    off_dtb = off_ramdisk + _align_up(vram_size, page_size)
    dtb_bytes = b""
    if dtb_size > 0 and off_dtb + dtb_size <= len(data):
        dtb_bytes = data[off_dtb : off_dtb + dtb_size]

    off_vtable = off_dtb + _align_up(dtb_size, page_size)
    off_bc = off_vtable + _align_up(vtable_size, page_size)
    bc_bytes = b""
    if bootconfig_size > 0 and off_bc + bootconfig_size <= len(data):
        bc_bytes = data[off_bc : off_bc + bootconfig_size]

    return VendorBootHeader(
        header_version=hdr_ver,
        page_size=page_size,
        kernel_addr=kernel_addr,
        ramdisk_addr=ramdisk_addr,
        tags_addr=tags_addr,
        cmdline=cmdline,
        dtb_size=dtb_size,
        bootconfig_size=bootconfig_size,
        dtb_bytes=dtb_bytes,
        bootconfig_bytes=bc_bytes,
    )


def _decompress_lz4_legacy(buf: bytes) -> bytes:
    """Pure-Python decompressor for Android kernel LZ4 legacy streams (magic 0x184C2102)."""
    pos = 0
    n = len(buf)
    out = bytearray()
    while pos + 4 <= n:
        if struct.unpack_from("<I", buf, pos)[0] != 0x184C2102:
            break
        pos += 4
        while pos + 4 <= n:
            blk_sz = struct.unpack_from("<I", buf, pos)[0]
            if blk_sz == 0x184C2102:
                break
            pos += 4
            end = min(pos + blk_sz, n)
            while pos < end:
                token = buf[pos]
                pos += 1
                lit_len = token >> 4
                if lit_len == 15:
                    while pos < end:
                        b = buf[pos]
                        pos += 1
                        lit_len += b
                        if b != 255:
                            break
                out.extend(buf[pos : pos + lit_len])
                pos += lit_len
                if pos >= end:
                    break
                if pos + 2 > end:
                    break
                offset = struct.unpack_from("<H", buf, pos)[0]
                pos += 2
                if offset == 0 or offset > len(out):
                    return bytes(out)
                match_len = (token & 0x0F) + 4
                if (token & 0x0F) == 15:
                    while pos < end:
                        b = buf[pos]
                        pos += 1
                        match_len += b
                        if b != 255:
                            break
                start = len(out) - offset
                if offset >= match_len:
                    out.extend(out[start : start + match_len])
                else:
                    for i in range(match_len):
                        out.append(out[start + i])
            if pos + 4 <= n and struct.unpack_from("<I", buf, pos)[0] == 0x184C2102:
                break
    return bytes(out)


def extract_first_stage_modules(vkb_path: Optional[Path]) -> Set[str]:
    """
    Parse vendor_kernel_boot.img (VNDRBOOT v3/v4) and return normalized names of `.ko`
    modules already loaded in first-stage boot so we avoid redundant bloat in recovery.cpio.
    """
    mods: Set[str] = set()
    if vkb_path is None or not vkb_path.is_file():
        return mods
    try:
        data = vkb_path.read_bytes()
    except OSError:
        return mods
    if len(data) < 2112 or data[:8] != b"VNDRBOOT":
        return mods

    hdr_ver, page_size, _, _, vram_size = struct.unpack_from("<5I", data, 8)
    header_size, _ = struct.unpack_from("<2I", data, 2096)
    if page_size not in (2048, 4096, 8192, 16384):
        page_size = 4096
    if header_size == 0:
        header_size = 2128 if hdr_ver >= 4 else 2112
    off_ramdisk = _align_up(header_size, page_size)
    if vram_size == 0 or off_ramdisk + vram_size > len(data):
        return mods
    vram = data[off_ramdisk : off_ramdisk + vram_size]

    cpio = b""
    if vram[:4] == b"\x02\x21\x4c\x18":
        cpio = _decompress_lz4_legacy(vram)
    elif vram[:2] == b"\x1f\x8b":
        try:
            cpio = gzip.decompress(vram)
        except OSError:
            cpio = b""
    elif vram[:6] == b"070701":
        cpio = vram

    pos = 0
    clen = len(cpio)
    while pos + 110 <= clen and cpio[pos : pos + 6] == b"070701":
        try:
            namesize = int(cpio[pos + 94 : pos + 102], 16)
            filesize = int(cpio[pos + 54 : pos + 62], 16)
        except ValueError:
            break
        name = cpio[pos + 110 : pos + 110 + max(0, namesize - 1)].decode("utf-8", "replace")
        data_start = (pos + 110 + namesize + 3) & ~3
        if name == "TRAILER!!!":
            break
        if re.search(r"\.ko(\.[a-z0-9]+)*$", name):
            mods.add(_norm_mod(name))
        pos = (data_start + filesize + 3) & ~3
    return mods


def parse_hardware_extras(dump_dir: Path) -> Dict[str, str]:
    """Read optional system_info/hardware_extras.txt emitted by dump_recovery.sh v1.3+."""
    res: Dict[str, str] = {}
    p = dump_dir / "system_info" / "hardware_extras.txt"
    if not p.is_file():
        return res
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            res[k.strip()] = v.strip()
    return res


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
    enable_fbe: bool = False,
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
                if enable_fbe:
                    clean_flags.append(fp)
                else:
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
    if _has_part("vendor_kernel_boot"):
        flag_lines.append(
            f"/vendor_kernel_boot emmc     {by_name}/vendor_kernel_boot{' ' * max(1, 24 - len(by_name))} flags=display=\"Vendor Kernel Boot\";backup=1;flashimg=1{slot_flag}"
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
    flavor: str = "twrp",
    vboot_hdr: Optional[VendorBootHeader] = None,
    vkb_hdr: Optional[VendorBootHeader] = None,
) -> None:
    """Create a complete TWRP/AERA-compatible device tree skeleton when twrpdtgen is skipped or fails."""
    dt_dir.mkdir(parents=True, exist_ok=True)
    is_64 = "64" in dev.arch
    is_64_only = is_64 and len(dev.abi32) == 0
    arch = "arm64" if is_64 else "arm"

    # Copy any dumped prebuilt images into prebuilt/
    prebuilt_dir = dt_dir / "prebuilt"
    prebuilt_dir.mkdir(parents=True, exist_ok=True)
    for img_name in ("dtbo.img", "dtb.img"):
        src_img = dump_dir / "images" / img_name
        if src_img.is_file():
            shutil.copy2(src_img, prebuilt_dir / img_name)

    # Extract DTB / bootconfig from parsed vendor_boot (or vendor_kernel_boot) headers if available
    has_vboot_dtb = False
    if vboot_hdr and vboot_hdr.dtb_bytes:
        (prebuilt_dir / "dtb.img").write_bytes(vboot_hdr.dtb_bytes)
        has_vboot_dtb = True
    elif vkb_hdr and vkb_hdr.dtb_bytes and not (prebuilt_dir / "dtb.img").is_file():
        # Store vendor_kernel_boot DTB for reference; vendor_boot itself has DTB_SZ=0
        (prebuilt_dir / "vendor_kernel_dtb.img").write_bytes(vkb_hdr.dtb_bytes)

    if vboot_hdr and vboot_hdr.bootconfig_bytes:
        (prebuilt_dir / "bootconfig").write_bytes(vboot_hdr.bootconfig_bytes)

    # Android 16+ Soong denylists Android.mk under device/google/, device/generic/, device/common/
    use_bp_only = flavor == "aera" or dev.vendor in ("google", "generic", "common", "sample")
    if use_bp_only:
        (dt_dir / "Android.bp").write_text("soong_namespace {\n}\n", encoding="utf-8")
    else:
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

    has_vkb = any(k.startswith("vendor_kernel_boot") for k in layout.partitions)
    has_init_boot = any(k.startswith("init_boot") for k in layout.partitions)
    ab_parts = ["boot", "dtbo", "product", "system", "system_ext", "vendor", "vendor_boot"]
    if has_init_boot:
        ab_parts.append("init_boot")
    if has_vkb:
        ab_parts.append("vendor_kernel_boot")
    if "vendor_dlkm" in layout.logical_partitions:
        ab_parts.append("vendor_dlkm")
    if "system_dlkm" in layout.logical_partitions:
        ab_parts.append("system_dlkm")
    ab_parts_str = " \\\n    ".join(ab_parts)

    ab_block = "# A-only device"
    if dev.is_ab:
        ab_block = (
            "AB_OTA_UPDATER := true\n"
            "AB_OTA_PARTITIONS += \\\n"
            f"    {ab_parts_str}\n\n"
            "PRODUCT_PACKAGES += \\\n"
            "    update_engine_sideload \\\n"
            "    otapreopt_script"
        )

    aera_dev_extras = ""
    if flavor == "aera":
        aera_dev_extras = (
            "\n# AERA 16.0 runtime requirements (libandroidfw -> libincfs.so, wpa_supplicant -> secureclock-V1-ndk, AeraGpu -> libnativewindow, A17 HAL compat -> libaera_a17_compat, logd -> task_profiles.json)\n"
            "PRODUCT_PACKAGES += \\\n"
            "    libincfs \\\n"
            "    libnativewindow \\\n"
            "    libaera_a17_compat \\\n"
            "    android.hardware.security.secureclock-V1-ndk\n\n"
            "PRODUCT_COPY_FILES += \\\n"
            "    system/core/libprocessgroup/profiles/task_profiles.json:recovery/root/system/etc/task_profiles.json\n"
        )

    (dt_dir / "device.mk").write_text(
        f"""LOCAL_PATH := device/{dev.vendor}/{dev.codename}

# Dynamic Partitions & Shipping API Level
PRODUCT_SHIPPING_API_LEVEL := {dev.first_api_level}
{'PRODUCT_USE_DYNAMIC_PARTITIONS := true' if layout.dynamic_partitions else '# Non-dynamic partitions'}
{'PRODUCT_BUILD_VENDOR_BOOT_IMAGE := true' if build_target == 'vendorboot' else ''}

# A/B & Virtual A/B Support
{ab_block}

# Fastbootd
PRODUCT_PACKAGES += \\
    android.hardware.fastboot@1.1-impl-mock \\
    fastbootd
{aera_dev_extras}""",
        encoding="utf-8",
    )

    base_arch_mk = "core_64_bit_only.mk" if is_64_only else ("core_64_bit.mk" if is_64 else "full_base_telephony.mk")
    extra_inherits = ""
    if flavor == "aera":
        extra_inherits = (
            "$(call inherit-product, $(SRC_TARGET_DIR)/product/virtual_ab_ota/compression.mk)\n"
            "$(call inherit-product, $(SRC_TARGET_DIR)/product/emulated_storage.mk)\n"
        )

    fp_block = ""
    if dev.fingerprint:
        fp_block = f"\nBUILD_FINGERPRINT := {dev.fingerprint}\n"

    (dt_dir / f"twrp_{dev.codename}.mk").write_text(
        f"""# Inherit from common AOSP/TWRP configuration
$(call inherit-product, $(SRC_TARGET_DIR)/product/base.mk)
$(call inherit-product, $(SRC_TARGET_DIR)/product/{base_arch_mk})
{extra_inherits}$(call inherit-product, vendor/twrp/config/common.mk)
$(call inherit-product, device/{dev.vendor}/{dev.codename}/device.mk)

PRODUCT_DEVICE := {dev.codename}
PRODUCT_NAME := twrp_{dev.codename}
PRODUCT_BRAND := {dev.brand}
PRODUCT_MODEL := {dev.model}
PRODUCT_MANUFACTURER := {dev.vendor}
{fp_block}""",
        encoding="utf-8",
    )

    boot_sz = layout.partitions.get(f"boot{dev.slot_suffix}", layout.partitions.get("boot", 67108864))
    rec_sz = layout.partitions.get(f"recovery{dev.slot_suffix}", layout.partitions.get("recovery", 100663296))
    vboot_sz = layout.partitions.get(f"vendor_boot{dev.slot_suffix}", layout.partitions.get("vendor_boot", 67108864))

    pagesize = vboot_hdr.page_size if vboot_hdr else 4096
    hdr_ver = vboot_hdr.header_version if vboot_hdr else (4 if dev.is_gki else 3)
    flash_blk = pagesize * 64

    rec_target_flags = ""
    if build_target == "boot":
        rec_target_flags = "BOARD_USES_RECOVERY_AS_BOOT := true"
    elif build_target == "vendorboot":
        rec_target_flags = (
            "BOARD_INCLUDE_RECOVERY_RAMDISK_IN_VENDOR_BOOT := true\n"
            "BOARD_MOVE_RECOVERY_RESOURCES_TO_VENDOR_BOOT := true\n"
            "BOARD_RAMDISK_USE_LZ4 := true\n"
            f"BOARD_VENDOR_BOOTIMAGE_PARTITION_SIZE := {vboot_sz}"
        )
    else:
        rec_target_flags = f"BOARD_RECOVERYIMAGE_PARTITION_SIZE := {rec_sz}"

    dtb_block = ""
    if has_vboot_dtb:
        dtb_block = (
            "TARGET_PREBUILT_DTB := $(DEVICE_PATH)/prebuilt/dtb.img\n"
            "BOARD_MKBOOTIMG_ARGS += --dtb $(TARGET_PREBUILT_DTB)\n"
        )

    cmdline_block = ""
    if vboot_hdr and vboot_hdr.cmdline:
        # Strip quoted key="val with spaces" tokens (e.g. dyndbg="...") that break Make/mkbootimg shell quoting
        clean_cmd = re.sub(r'\S+="[^"]*"', "", vboot_hdr.cmdline)
        clean_cmd = re.sub(r"\s+", " ", clean_cmd).strip()
        if clean_cmd:
            cmdline_block = f"BOARD_KERNEL_CMDLINE := {clean_cmd}\n"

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

    second_arch_block = ""
    if is_64 and not is_64_only:
        second_arch_block = """TARGET_2ND_ARCH := arm
TARGET_2ND_ARCH_VARIANT := armv8-a
TARGET_2ND_CPU_ABI := armeabi-v7a
TARGET_2ND_CPU_ABI2 := armeabi
TARGET_2ND_CPU_VARIANT := generic"""

    (dt_dir / "BoardConfig.mk").write_text(
        f"""DEVICE_PATH := device/{dev.vendor}/{dev.codename}

# Minimal manifest compatibility
ALLOW_MISSING_DEPENDENCIES := true
BUILD_BROKEN_DUP_RULES := true
BUILD_BROKEN_ELF_PREBUILT_PRODUCT_COPY_FILES := true

# Architecture
TARGET_ARCH := {arch}
TARGET_ARCH_VARIANT := {'armv8-a' if is_64 else 'armv7-a-neon'}
TARGET_CPU_ABI := {'arm64-v8a' if is_64 else 'armeabi-v7a'}
TARGET_CPU_VARIANT := generic
{second_arch_block}

# Platform & Bootloader
TARGET_BOARD_PLATFORM := {dev.platform}
TARGET_BOOTLOADER_BOARD_NAME := {dev.bootloader_board}
TARGET_NO_BOOTLOADER := true

# Kernel & Boot Image Header
BOARD_KERNEL_PAGESIZE := {pagesize}
BOARD_BOOT_HEADER_VERSION := {hdr_ver}
BOARD_MKBOOTIMG_ARGS += --header_version $(BOARD_BOOT_HEADER_VERSION)
TARGET_NO_KERNEL := true
{cmdline_block}{dtb_block}
# Partitions
BOARD_FLASH_BLOCK_SIZE := {flash_blk}
BOARD_BOOTIMAGE_PARTITION_SIZE := {boot_sz}
{rec_target_flags}
{'AB_OTA_UPDATER := true' if dev.is_ab else ''}
{'BOARD_USES_METADATA_PARTITION := true' if any(k.startswith('metadata') for k in layout.partitions) else ''}
BOARD_VENDORIMAGE_FILE_SYSTEM_TYPE := ext4
TARGET_COPY_OUT_VENDOR := vendor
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
    props: Optional[Dict[str, str]] = None,
    enable_fbe: bool = False,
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
    rec_fstab_text, twrp_flags_text = sanitize_recovery_fstab(
        fstab_entries, dev, layout, enable_fbe=enable_fbe
    )
    (etc_dir / "recovery.fstab").write_text(rec_fstab_text, encoding="utf-8")
    (etc_dir / "twrp.flags").write_text(twrp_flags_text, encoding="utf-8")
    # Also keep legacy root copy if twrpdtgen references $(DEVICE_PATH)/recovery.fstab
    (dt_dir / "recovery.fstab").write_text(rec_fstab_text, encoding="utf-8")

    # 2. Inject GKI Touch, Display & Wi-Fi .ko modules (deduplicating first-stage vendor_kernel_boot modules!)
    first_stage_mods = extract_first_stage_modules(dump_dir / "images" / "vendor_kernel_boot.img")
    hw_extras = parse_hardware_extras(dump_dir)
    ko_src_dir = dump_dir / "vendor_dlkm" / "modules"
    combined_dep = dump_dir / "vendor_dlkm" / "meta" / "combined_modules.dep"
    ordered_names: List[str] = []
    deduped_count = 0

    if ko_src_dir.is_dir():
        ko_skip_re = re.compile(r"^(usbnet|usbserial|ppp_generic|pppox|l2tp_|slhc|mii)", re.IGNORECASE)
        all_ko_files = sorted(
            p for p in ko_src_dir.iterdir()
            if p.is_file()
            and re.search(r"\.ko(\.[a-z0-9]+)*$", p.name)
            and not ko_skip_re.search(p.name)
        )
        # Broadcom bcmdhd is FullMAC (uses cfg80211 directly, never mac80211) — skip mac80211.ko to save ~2 MB
        has_bcmdhd = any(p.name.lower().startswith("bcmdhd") for p in all_ko_files)
        ko_files: List[Path] = []
        for p in all_ko_files:
            if _norm_mod(p.name) in first_stage_mods:
                deduped_count += 1
                continue
            if has_bcmdhd and p.name.lower().startswith("mac80211."):
                continue
            ko_files.append(p)
        if deduped_count:
            print(f"[forge] Deduplicated {deduped_count} first-stage .ko module(s) already loaded by vendor_kernel_boot.img.")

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

            # Write init.recovery.forge_modules.rc in exact topological order
            # (guarantees PCIe / rfkill / bus parents load BEFORE touch, haptics & Wi-Fi drivers!)
            rc_lines = [
                "# Auto-generated by ANI-DeviceTree-Forge — GKI Touch, Display, Haptics & Wi-Fi Module Loader",
                "on boot",
            ]
            for name in ordered_names:
                rc_lines.append(f"    insmod /vendor/lib/modules/{name}")
            rc_lines.append("    setprop twrp.modules.loaded true")
            (init_dir / "init.recovery.forge_modules.rc").write_text(
                "\n".join(rc_lines) + "\n",
                encoding="utf-8",
            )

    # 2b. Copy dumped Wi-Fi & haptic firmware blobs into recovery/root/vendor/firmware/
    fw_dst = dt_dir / "recovery" / "root" / "vendor" / "firmware"
    fw_copied_names: List[str] = []
    for fw_src_dir in (dump_dir / "wifi" / "firmware", dump_dir / "firmware"):
        if fw_src_dir.is_dir():
            for fp in sorted(fw_src_dir.iterdir()):
                if fp.is_file():
                    if fp.name.endswith(".map") or "_EVT" in fp.name or "_PROTO" in fp.name:
                        continue
                    fw_dst.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(fp, fw_dst / fp.name)
                    fw_copied_names.append(fp.name)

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

    # Detect FF haptics / Tensor-Exynos pixel format / f2fs /data from dump
    input_txt = ""
    input_file = dump_dir / "system_info" / "input_devices.txt"
    if input_file.is_file():
        input_txt = input_file.read_text(encoding="utf-8", errors="replace").lower()
    has_ff_haptics = any(k in input_txt for k in ("cs40l26", "haptic", "vibrator", "qcom-hv-haptics", "aw86"))
    is_exynos_tensor = any(
        dev.platform.lower().startswith(p)
        for p in ("gs101", "gs201", "zuma", "zumapro", "laguna", "exynos", "s5e")
    )
    data_is_f2fs = any(e.mnt_point == "/data" and e.fs_type.lower() == "f2fs" for e in fstab_entries)

    # Flavor-specific configuration
    if flavor == "aera":
        # Android 16 Soong denylists Android.mk under device/google/ (and other AOSP paths)
        if dev.vendor in ("google", "generic", "common", "sample"):
            amk = dt_dir / "Android.mk"
            if amk.is_file():
                amk.unlink()
            if not (dt_dir / "Android.bp").is_file():
                (dt_dir / "Android.bp").write_text("soong_namespace {\n}\n", encoding="utf-8")

        # AERA UI uses a 1080-wide reference space scaled by 4/3 to its native 1440-wide canvas.
        # Setting AERA_SCREEN_W to physical 1440 would upscale the canvas to 1920x4160 (tiny + slow!).
        # Leaving AERA_SCREEN_W unset and computing AERA_SCREEN_H in 1080-wide units gives a crisp 1:1 native UI.
        ref_h = round(disp.height * 1080 / disp.width) if disp.width > 0 else 2340
        status_h = 141 if disp.height >= 3000 else 120
        aera_mk_lines = [
            f"# Auto-generated AERA Recovery configuration by ANI-DeviceTree-Forge",
            f"# Device: {dev.brand} {dev.model} ({dev.vendor}/{dev.codename})",
            "",
            f"AERA_MAINTAINER := {maintainer}",
            "# Use Beta build type so AERA does not force OF_ADVANCED_SECURITY=1 (which kills adbd & MTP on boot)",
            "AERA_BUILD_TYPE := Beta",
            f"# 1080-wide reference height ({disp.width}x{disp.height} physical -> 1080x{ref_h} -> 1:1 native AERA canvas)",
            f"AERA_SCREEN_H := {ref_h}",
            f"AERA_STATUS_H := {status_h}",
            "AERA_HIDE_NOTCH := 1",
            "AERA_STATUS_INDENT_LEFT := 48",
            "AERA_STATUS_INDENT_RIGHT := 48",
            "AERA_UI_ADAPTIVE_RESOLUTION := true",
            "AERA_FRAMERATE := 120",
            "AERA_ENABLE_ALL_PARTITION_TOOLS := 1",
            "AERA_WORKAROUND_BACKUP_BUG := 1",
            "AERA_NO_TREBLE_COMPATIBILITY_CHECK := 1",
            "AERA_USE_LZ4_COMPRESSION := 1",
            "AERA_DISPLAY_FORMAT_FILESYSTEMS_DEBUG_INFO := 1",
            "AERA_WIPE_METADATA_AFTER_DATAFORMAT := 1",
            "# Enable AERA WLAN stack (wpa_supplicant, wpa_cli, dhcptool, Wi-Fi UI & Wireless ADB)",
            "AERA_ENABLE_WLAN := 1",
            "OF_ENABLE_WLAN := 1",
            "# Bundle AERA prebuilt busybox (required for Wi-Fi connection test ping + HTTPS wget in Plugin Store / Updater / Fonts)",
            "AERA_USE_BUSYBOX_BINARY := 1",
        ]
        if dev.first_api_level >= 33:
            aera_mk_lines.append("AERA_USE_AIDL_BOOT_CONTROL := 1")
        if data_is_f2fs:
            aera_mk_lines.append("AERA_FORCE_DATA_FORMAT_F2FS := 1")
            aera_mk_lines.append("AERA_UNBIND_SDCARD_F2FS := 1")
        if layout.super_size > 0:
            aera_mk_lines.append(f"AERA_DYNAMIC_FULL_SIZE := {layout.super_size}")
        if build_target == "vendorboot":
            aera_mk_lines.append("AERA_VENDOR_BOOT_RECOVERY := 1")
        elif build_target == "recovery" and dev.is_ab:
            aera_mk_lines.append("AERA_AB_DEVICE_WITH_RECOVERY_PARTITION := 1")
        if dev.is_ab:
            aera_mk_lines.append("AERA_AB_DEVICE := 1")
        if dev.virtual_ab:
            aera_mk_lines.append("AERA_VIRTUAL_AB_DEVICE := 1")

        (dt_dir / f"aera_{dev.codename}.mk").write_text(
            "\n".join(aera_mk_lines) + "\n",
            encoding="utf-8",
        )

        # Also emit AERA vendorsetup.sh so standalone local builds enable prebuilt busybox & AERA flags
        aera_vsetup_lines = [
            f"# Auto-generated AERA Recovery environment variables for {dev.vendor}/{dev.codename} by ANI-DeviceTree-Forge",
            f'export AERA_MAINTAINER="{maintainer}"',
            f'export AERA_AB_DEVICE={1 if dev.is_ab else 0}',
            f'export AERA_VIRTUAL_AB_DEVICE={1 if dev.virtual_ab else 0}',
            "export AERA_USE_BUSYBOX_BINARY=1",
            "export AERA_BUILD_TYPE=Beta",
            "export AERA_VANILLA_BUILD=1",
        ]
        if build_target == "vendorboot":
            aera_vsetup_lines.append("export AERA_VENDOR_BOOT_RECOVERY=1")
        (dt_dir / "vendorsetup.sh").write_text(
            "\n".join(aera_vsetup_lines) + "\n",
            encoding="utf-8",
        )

        # Resolve live USB UDC controller (props first, then dumped /sys/class/udc fallback)
        usb_ctrl = ""
        if props:
            usb_ctrl = (
                props.get("sys.usb.controller")
                or props.get("ro.boot.usbcontroller")
                or ""
            ).strip()
        if not usb_ctrl and hw_extras.get("udc_list"):
            usb_ctrl = hw_extras["udc_list"].split()[0].strip()

        rec_root = dt_dir / "recovery" / "root"
        rec_root.mkdir(parents=True, exist_ok=True)

        # Emit minimal base VINTF device & framework manifests so servicemanager loads
        # /vendor/etc/vintf/manifest/*.xml fragments (required by AOSP 16 AIDL wpa_supplicant & HALs!)
        for vintf_sub, mtype in (("vendor/etc/vintf", "device"), ("system/etc/vintf", "framework")):
            vintf_dir = rec_root / vintf_sub
            vintf_dir.mkdir(parents=True, exist_ok=True)
            vintf_xml = vintf_dir / "manifest.xml"
            if not vintf_xml.is_file():
                vintf_xml.write_text(
                    f'<manifest version="9.0" type="{mtype}">\n</manifest>\n',
                    encoding="utf-8",
                )

        # Emit Android 17+ vendor HAL compatibility shim (recovery-only ~5 KB shared library):
        # provides std::__1::__hash_memory (for A17 Mali EGL / gralloc mapper) and
        # android::BBinder::setTransactionCodeMap (for A17 Citadel/Weaver HALs on A16 libbinder).
        compat_dir = dt_dir / "recovery" / "aera_compat"
        compat_dir.mkdir(parents=True, exist_ok=True)
        (compat_dir / "Android.bp").write_text(
            """// Auto-generated by ANI-DeviceTree-Forge — Android 17+ vendor HAL & exynos-drm compat shim for AERA 16.0
cc_library_shared {
    name: "libaera_a17_compat",
    recovery: true,
    srcs: ["aera_a17_compat.c"],
    shared_libs: ["libdl"],
    cflags: ["-Wall", "-Wextra"],
}
""",
            encoding="utf-8",
        )
        (compat_dir / "aera_a17_compat.c").write_text(
            """#define _GNU_SOURCE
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
            target[n] = '\\0';
            if (strncmp(target, "/data/media/", 12) == 0) {
                errno = 0;
                return 0;
            }
        }
    }

    return ret;
}

/* Redirect /vendor/lib64/egl and /vendor/lib64/hw dlopen calls to RAM-staged /tmp/vend/lib64/...
 * whenever staged in tmpfs so AeraGpu never races with PartitionManager temporarily
 * over-mounting /vendor during boot and never pins a super-backed mount busy. */
__attribute__((visibility("default")))
void* dlopen(const char* filename, int flags) {
    typedef void* (*real_dlopen_fn)(const char*, int);
    static real_dlopen_fn real_dlopen = NULL;
    if (!real_dlopen) {
        real_dlopen = (real_dlopen_fn)dlsym(RTLD_NEXT, "dlopen");
    }
    if (filename != NULL &&
        (strncmp(filename, "/vendor/lib64/egl/", 18) == 0 ||
         strncmp(filename, "/vendor/lib64/hw/", 17) == 0)) {
        char ram_path[256];
        int n = snprintf(ram_path, sizeof(ram_path), "/tmp/vend%s", filename + 7);
        if (n > 0 && (size_t)n < sizeof(ram_path) && access(ram_path, R_OK) == 0) {
            return real_dlopen(ram_path, flags);
        }
    }
    return real_dlopen(filename, flags);
}
""",
            encoding="utf-8",
        )

        # Ensure device.mk exposes our Soong namespace and includes libaera_a17_compat
        # (and storageproxyd_recovery when FBE is enabled)
        dev_mk_path = dt_dir / "device.mk"
        if dev_mk_path.is_file():
            dev_mk_txt = dev_mk_path.read_text(encoding="utf-8", errors="replace")
            ns_line = f"PRODUCT_SOONG_NAMESPACES += device/{dev.vendor}/{dev.codename}"
            additions: List[str] = []
            if ns_line not in dev_mk_txt:
                additions.append(ns_line)
            extra_pkgs = []
            if "libaera_a17_compat" not in dev_mk_txt:
                extra_pkgs.append("libaera_a17_compat")
            if enable_fbe and "storageproxyd_recovery" not in dev_mk_txt:
                extra_pkgs.append("storageproxyd_recovery")
            if extra_pkgs:
                additions.append("PRODUCT_PACKAGES += \\\n    " + " \\\n    ".join(extra_pkgs))
            if additions:
                dev_mk_txt = dev_mk_txt.rstrip() + "\n\n" + "\n\n".join(additions) + "\n"
                dev_mk_path.write_text(dev_mk_txt, encoding="utf-8")

        # Emit static VINTF fragments (schema 2.0) BEFORE servicemanager starts in `on init`
        # so runtime RO-mounted vendor GPU & FBE HALs register cleanly without restarting servicemanager.
        vintf_frag_dir = rec_root / "vendor" / "etc" / "vintf" / "manifest"
        vintf_frag_dir.mkdir(parents=True, exist_ok=True)
        (vintf_frag_dir / "manifest_gralloc_aidl2.xml").write_text(
            """<manifest version="2.0" type="device">
    <hal format="aidl">
        <name>android.hardware.graphics.allocator</name>
        <version>2</version>
        <fqname>IAllocator/default</fqname>
    </hal>
</manifest>
""",
            encoding="utf-8",
        )
        if is_exynos_tensor:
            (vintf_frag_dir / "mapper.pixel.xml").write_text(
                """<manifest version="2.0" type="device">
    <hal format="native">
        <name>mapper</name>
        <fqname>@5.0/pixel</fqname>
    </hal>
</manifest>
""",
                encoding="utf-8",
            )
        if enable_fbe:
            vintf_fbe_frags = {
                "android.hardware.security.keymint-service.trusty.xml": """<manifest version="2.0" type="device">
    <hal format="aidl">
        <name>android.hardware.security.keymint</name>
        <version>4</version>
        <fqname>IKeyMintDevice/default</fqname>
    </hal>
    <hal format="aidl">
        <name>android.hardware.security.keymint</name>
        <version>3</version>
        <fqname>IRemotelyProvisionedComponent/default</fqname>
    </hal>
    <hal format="aidl">
        <name>android.hardware.security.secureclock</name>
        <fqname>ISecureClock/default</fqname>
    </hal>
    <hal format="aidl">
        <name>android.hardware.security.sharedsecret</name>
        <fqname>ISharedSecret/default</fqname>
    </hal>
</manifest>
""",
                "android.hardware.gatekeeper-service.trusty.xml": """<manifest version="2.0" type="device">
    <hal format="aidl">
        <name>android.hardware.gatekeeper</name>
        <fqname>IGatekeeper/default</fqname>
    </hal>
</manifest>
""",
                "android.hardware.weaver-service.citadel.xml": """<manifest version="2.0" type="device">
    <hal format="aidl">
        <name>android.hardware.weaver</name>
        <version>3</version>
        <fqname>IWeaver/default</fqname>
    </hal>
</manifest>
""",
                "android.hardware.security.keymint-service-v3.citadel.xml": """<manifest version="2.0" type="device">
    <hal format="aidl">
        <name>android.hardware.security.keymint</name>
        <version>3</version>
        <fqname>IKeyMintDevice/strongbox</fqname>
    </hal>
    <hal format="aidl">
        <name>android.hardware.security.keymint</name>
        <version>3</version>
        <fqname>IRemotelyProvisionedComponent/strongbox</fqname>
    </hal>
</manifest>
""",
                "android.hardware.security.sharesecret-service.citadel.xml": """<manifest version="2.0" type="device">
    <hal format="aidl">
        <name>android.hardware.security.sharedsecret</name>
        <fqname>ISharedSecret/strongbox</fqname>
    </hal>
</manifest>
""",
                "android.hardware.authsecret-service.citadel.xml": """<manifest version="2.0" type="device">
    <hal format="aidl">
        <name>android.hardware.authsecret</name>
        <fqname>IAuthSecret/default</fqname>
    </hal>
</manifest>
""",
            }
            for fname, fxml in vintf_fbe_frags.items():
                (vintf_frag_dir / fname).write_text(fxml, encoding="utf-8")

        # Collect any device-specific GPU kernel modules reported by dump_recovery.sh
        dumped_gpu_mods: List[str] = []
        raw_gpu_mods = hw_extras.get("gpu_modules", "").strip()
        if raw_gpu_mods:
            for gm in raw_gpu_mods.split():
                gm_clean = gm.strip()
                if gm_clean and not gm_clean.endswith(".ko"):
                    gm_clean += ".ko"
                if gm_clean and gm_clean not in dumped_gpu_mods:
                    dumped_gpu_mods.append(gm_clean)
        default_gpu_mods = [
            "mali_pixel.ko",
            "mali_kbase.ko",
            "bifrost_kbase.ko",
            "ged.ko",
            "msm_kgsl.ko",
            "kgsl.ko",
            "sgpu.ko",
            "pvrsrvkm.ko",
        ]
        all_gpu_mods = dumped_gpu_mods + [m for m in default_gpu_mods if m not in dumped_gpu_mods]
        gpu_mods_shell = " ".join(all_gpu_mods)

        # Emit RAM-staged RO-/vendor GPU + FBE HAL bootstrapper:
        # Copies required runtime blobs into tmpfs RAM (/tmp/vend) and immediately unmounts
        # vendor & vendor_dlkm so 0 dynamic-partition mounts remain open during ZIP flashing.
        sys_bin_dir = rec_root / "system" / "bin"
        sys_bin_dir.mkdir(parents=True, exist_ok=True)
        hal_init_sh = sys_bin_dir / "aera_vendor_hal_init.sh"
        hal_init_sh.write_text(
            f"""#!/system/bin/sh
# Auto-generated by ANI-DeviceTree-Forge — RAM-staged RO-/vendor Multi-GPU & FBE HAL bringup
# Matches official OnePlus 15 (infiniti) AERA runtime pattern + multi-GPU support (Adreno, Mali, Xclipse, PowerVR):
#   - Mounts vendor & vendor_dlkm RO temporarily to stage firmware/HALs/libs into tmpfs RAM (/tmp/vend)
#   - Immediately unmounts super-backed mounts BEFORE starting HALs or /system/bin/recovery
#   - Leaves 0 dynamic-partition-backed mounts open so ZIP flashing & Super unmap succeed cleanly!

SLOT="$(getprop ro.boot.slot_suffix)"
[ -z "$SLOT" ] && SLOT="_a"

# Ensure logical vendor & vendor_dlkm partitions are mapped temporarily for RAM staging
if [ -x /system/bin/lptools ]; then
    [ -e "/dev/block/mapper/vendor${{SLOT}}" ] || /system/bin/lptools map "vendor${{SLOT}}" >/dev/null 2>&1 || true
    [ -e "/dev/block/mapper/vendor_dlkm${{SLOT}}" ] || /system/bin/lptools map "vendor_dlkm${{SLOT}}" >/dev/null 2>&1 || true
fi

VSRC="/tmp/vend_src"
DSRC="/tmp/vdlkm_src"
VRAM="/tmp/vend"

mkdir -p "$VSRC" "$DSRC" "$VRAM/bin/hw" "$VRAM/lib64/egl" "$VRAM/lib64/hw" \
    /tmp/mlib /tmp/ss /mnt/vendor/persist /vendor/lib64/egl /vendor/lib64/hw /vendor/firmware /data/vendor/gpu

VEND_MOUNTED=0
VDLKM_MOUNTED=0
if [ -e "/dev/block/mapper/vendor${{SLOT}}" ] && ! grep -q " $VSRC " /proc/mounts; then
    mount -o ro "/dev/block/mapper/vendor${{SLOT}}" "$VSRC" 2>/dev/null && VEND_MOUNTED=1
fi
if [ -e "/dev/block/mapper/vendor_dlkm${{SLOT}}" ] && ! grep -q " $DSRC " /proc/mounts; then
    mount -o ro "/dev/block/mapper/vendor_dlkm${{SLOT}}" "$DSRC" 2>/dev/null && VDLKM_MOUNTED=1
fi

# 1. Stage GPU firmware into RAM (/vendor/firmware) BEFORE loading GPU kernel modules / starting AeraGpu
#    Supports ARM Mali CSF, Qualcomm Adreno (SQE/GMU/ZAP), Samsung Xclipse (AMD RDNA), and PowerVR Rogue.
if [ -d "$VSRC/firmware" ]; then
    for f in \
        "$VSRC"/firmware/mali_csffw*.bin \
        "$VSRC"/firmware/a6*.fw "$VSRC"/firmware/a7*.fw "$VSRC"/firmware/a8*.fw \
        "$VSRC"/firmware/gen7*.fw "$VSRC"/firmware/gen8*.fw \
        "$VSRC"/firmware/gmu_*.bin "$VSRC"/firmware/a6*zap* "$VSRC"/firmware/a7*zap* \
        "$VSRC"/firmware/sgpu*.bin "$VSRC"/firmware/amdgpu*.bin \
        "$VSRC"/firmware/rgx.fw* "$VSRC"/firmware/rgx.sh*; do
        [ -f "$f" ] || continue
        b="$(basename "$f")"
        [ -e "/vendor/firmware/$b" ] || cp -f "$f" "/vendor/firmware/$b" 2>/dev/null || true
    done
    if [ ! -e /vendor/firmware/mali_csffw.bin ]; then
        for f in /vendor/firmware/mali_csffw-r54p3.bin /vendor/firmware/mali_csffw-*.bin; do
            if [ -f "$f" ]; then
                ln -sf "$f" /vendor/firmware/mali_csffw.bin
                break
            fi
        done
    fi
fi

# 2. Load GPU kernel modules from temporary RO vendor_dlkm (kernel copies modules into kernel RAM)
if [ ! -e /dev/mali0 ] && [ ! -e /dev/kgsl-3d0 ] && [ ! -e /dev/pvr_sync ] && [ -d "$DSRC/lib/modules" ]; then
    for m in {gpu_mods_shell}; do
        for p in "$DSRC"/lib/modules/"$m" "$DSRC"/lib/modules/*/"$m"; do
            if [ -f "$p" ]; then
                insmod "$p" 2>/dev/null || true
                break
            fi
        done
    done
fi

# 3. Copy required GPU + FBE HAL binaries and shared libraries into tmpfs RAM ($VRAM)
if [ -d "$VSRC/bin/hw" ]; then
    for hbin in \
        android.hardware.graphics.allocator-V2-service \
        android.hardware.security.keymint-service.trusty \
        android.hardware.gatekeeper-service.trusty \
        citadeld \
        android.hardware.weaver-service.citadel \
        android.hardware.security.keymint-service.citadel \
        android.hardware.authsecret-service.citadel; do
        if [ -f "$VSRC/bin/hw/$hbin" ]; then
            cp -f "$VSRC/bin/hw/$hbin" "$VRAM/bin/hw/$hbin" 2>/dev/null || true
            chmod 0755 "$VRAM/bin/hw/$hbin" 2>/dev/null || true
        fi
    done
    # Also stage any vendor-specific graphics allocator HAL binary (AIDL/HIDL/QTI)
    for abin in "$VSRC"/bin/hw/*graphics.allocator* "$VSRC"/bin/hw/*display.allocator*; do
        [ -f "$abin" ] || continue
        abn="$(basename "$abin")"
        if [ ! -f "$VRAM/bin/hw/$abn" ]; then
            cp -f "$abin" "$VRAM/bin/hw/$abn" 2>/dev/null || true
            chmod 0755 "$VRAM/bin/hw/$abn" 2>/dev/null || true
        fi
    done
fi

if [ -d "$VSRC/lib64" ]; then
    for f in "$VSRC"/lib64/*.so; do
        [ -f "$f" ] || continue
        b="$(basename "$f")"
        cp -f "$f" "$VRAM/lib64/$b" 2>/dev/null || true
    done
    for f in "$VSRC"/lib64/egl/*.so; do
        [ -f "$f" ] || continue
        b="$(basename "$f")"
        cp -f "$f" "$VRAM/lib64/egl/$b" 2>/dev/null || true
    done
    for f in "$VSRC"/lib64/hw/*mapper*.so "$VSRC"/lib64/hw/*gralloc*.so "$VSRC"/lib64/hw/*allocator*.so; do
        [ -f "$f" ] || continue
        b="$(basename "$f")"
        cp -f "$f" "$VRAM/lib64/hw/$b" 2>/dev/null || true
    done
fi

# 4. Read ROM OS release & security patchlevel BEFORE unmounting $VSRC and BEFORE KeyMint Configure()!
if [ -f "$VSRC/build.prop" ] && [ -x /sbin/resetprop ]; then
    VREL="$(grep -m1 '^ro.vendor.build.version.release=' "$VSRC/build.prop" | cut -d= -f2)"
    VPATCH="$(grep -m1 '^ro.vendor.build.security_patch=' "$VSRC/build.prop" | cut -d= -f2)"
    [ -n "$VREL" ] && /sbin/resetprop ro.build.version.release "$VREL"
    if [ -n "$VPATCH" ]; then
        /sbin/resetprop ro.build.version.security_patch "$VPATCH"
        /sbin/resetprop ro.vendor.build.security_patch "$VPATCH"
    fi
fi

# 5. IMMEDIATELY unmount temporary super-backed mounts so 0 dynamic-partition mounts remain open!
if [ "$VDLKM_MOUNTED" = "1" ]; then
    umount "$DSRC" 2>/dev/null || umount -l "$DSRC" 2>/dev/null || true
fi
if [ "$VEND_MOUNTED" = "1" ]; then
    umount "$VSRC" 2>/dev/null || umount -l "$VSRC" 2>/dev/null || true
fi
rmdir "$DSRC" "$VSRC" 2>/dev/null || true

# 6. Wire isolated vendor HAL library shim & /vendor/lib64 symlinks strictly to tmpfs RAM ($VRAM)
if [ -d "$VRAM/lib64" ]; then
    [ -f "$VRAM/lib64/libc++.so" ] && ln -sf "$VRAM/lib64/libc++.so" /tmp/mlib/libc++.so
    [ -f /system/lib64/libbinder.so ] && ln -sf /system/lib64/libbinder.so /tmp/mlib/libbinder.so
    [ -f /system/lib64/libbinder_ndk.so ] && ln -sf /system/lib64/libbinder_ndk.so /tmp/mlib/libbinder_ndk.so
    [ -f /system/lib64/libnativewindow.so ] && ln -sf /system/lib64/libnativewindow.so /tmp/mlib/libnativewindow.so

    # Expose missing vendor helper libraries + EGL/gralloc mapper to recovery without shadowing /system/lib64
    for f in "$VRAM"/lib64/*.so; do
        [ -f "$f" ] || continue
        b="$(basename "$f")"
        [ -e "/system/lib64/$b" ] || [ -e "/vendor/lib64/$b" ] || ln -sf "$f" "/vendor/lib64/$b"
    done
    for f in "$VRAM"/lib64/egl/*.so; do
        [ -f "$f" ] || continue
        b="$(basename "$f")"
        [ -e "/vendor/lib64/egl/$b" ] || ln -sf "$f" "/vendor/lib64/egl/$b"
    done
    # Multi-GPU AeraGpu compatibility: expose native drivers in both $VRAM/lib64/egl and /vendor/lib64/egl,
    # and add Adreno fallback symlinks in BOTH places so libaera_a17_compat's /tmp/vend dlopen redirect
    # stays immune to PartitionManager temporarily over-mounting /vendor during boot.
    if [ ! -e "$VRAM/lib64/egl/libEGL_adreno.so" ]; then
        if [ -f "$VRAM/lib64/egl/libGLES_mali.so" ]; then
            ln -sf "$VRAM/lib64/egl/libGLES_mali.so" "$VRAM/lib64/egl/libEGL_adreno.so"
            [ -e "$VRAM/lib64/egl/libGLESv2_adreno.so" ] || ln -sf "$VRAM/lib64/egl/libGLES_mali.so" "$VRAM/lib64/egl/libGLESv2_adreno.so"
        elif [ -f "$VRAM/lib64/egl/libEGL_mali.so" ] && [ -f "$VRAM/lib64/egl/libGLESv2_mali.so" ]; then
            ln -sf "$VRAM/lib64/egl/libEGL_mali.so" "$VRAM/lib64/egl/libEGL_adreno.so"
            [ -e "$VRAM/lib64/egl/libGLESv2_adreno.so" ] || ln -sf "$VRAM/lib64/egl/libGLESv2_mali.so" "$VRAM/lib64/egl/libGLESv2_adreno.so"
        elif [ -f "$VRAM/lib64/egl/libEGL_samsung.so" ] && [ -f "$VRAM/lib64/egl/libGLESv2_samsung.so" ]; then
            ln -sf "$VRAM/lib64/egl/libEGL_samsung.so" "$VRAM/lib64/egl/libEGL_adreno.so"
            [ -e "$VRAM/lib64/egl/libGLESv2_adreno.so" ] || ln -sf "$VRAM/lib64/egl/libGLESv2_samsung.so" "$VRAM/lib64/egl/libGLESv2_adreno.so"
        elif [ -f "$VRAM/lib64/egl/libEGL_POWERVR_ROGUE.so" ] && [ -f "$VRAM/lib64/egl/libGLESv2_POWERVR_ROGUE.so" ]; then
            ln -sf "$VRAM/lib64/egl/libEGL_POWERVR_ROGUE.so" "$VRAM/lib64/egl/libEGL_adreno.so"
            [ -e "$VRAM/lib64/egl/libGLESv2_adreno.so" ] || ln -sf "$VRAM/lib64/egl/libGLESv2_POWERVR_ROGUE.so" "$VRAM/lib64/egl/libGLESv2_adreno.so"
        elif [ -f "$VRAM/lib64/egl/libEGL.so" ] && [ -f "$VRAM/lib64/egl/libGLESv2.so" ]; then
            ln -sf "$VRAM/lib64/egl/libEGL.so" "$VRAM/lib64/egl/libEGL_adreno.so"
            [ -e "$VRAM/lib64/egl/libGLESv2_adreno.so" ] || ln -sf "$VRAM/lib64/egl/libGLESv2.so" "$VRAM/lib64/egl/libGLESv2_adreno.so"
        fi
    fi
    for f in "$VRAM"/lib64/egl/*.so; do
        [ -e "$f" ] || continue
        b="$(basename "$f")"
        [ -e "/vendor/lib64/egl/$b" ] || ln -sf "$f" "/vendor/lib64/egl/$b"
    done
    [ -f /system/lib64/libnativewindow.so ] && ln -sf /system/lib64/libnativewindow.so /vendor/lib64/libnativewindow.so
    for f in "$VRAM"/lib64/hw/*mapper*.so "$VRAM"/lib64/hw/*gralloc*.so "$VRAM"/lib64/hw/*allocator*.so; do
        [ -f "$f" ] || continue
        b="$(basename "$f")"
        [ -e "/vendor/lib64/hw/$b" ] || ln -sf "$f" "/vendor/lib64/hw/$b"
    done
fi

# 7. Start graphics allocator V2 HAL (from tmpfs RAM) for AeraGpu zero-copy native buffers
if [ -x "$VRAM/bin/hw/android.hardware.graphics.allocator-V2-service" ]; then
    start aera-allocator
fi

# 8. FBE /data decryption HALs (Trusty TEE + Titan M2 / Citadel) — all running from tmpfs RAM
if [ "{1 if enable_fbe else 0}" = "1" ]; then
    # Mount persist RO temporarily, copy persist/ss into RAM /tmp/ss/persist, then unmount persist
    PERSIST_MOUNTED=0
    for pdev in /dev/block/platform/*/by-name/persist /dev/block/by-name/persist; do
        if [ -e "$pdev" ]; then
            mount -o ro "$pdev" /mnt/vendor/persist 2>/dev/null && PERSIST_MOUNTED=1
            break
        fi
    done
    if [ -d /mnt/vendor/persist/ss ]; then
        rm -rf /tmp/ss/persist
        mkdir -p /tmp/ss/persist
        cp -a /mnt/vendor/persist/ss/. /tmp/ss/persist/ 2>/dev/null || true
    fi
    if [ "$PERSIST_MOUNTED" = "1" ]; then
        umount /mnt/vendor/persist 2>/dev/null || true
    fi

    # Start AOSP 16 recovery storageproxyd (no IVold / SystemSuspend dependency) BEFORE KeyMint
    if [ -e /dev/trusty-ipc-dev0 ] && [ -x /system/bin/storageproxyd_recovery ]; then
        start aera-storageproxyd
        sleep 1
    fi
    if [ -e /dev/trusty-ipc-dev0 ]; then
        [ -x "$VRAM/bin/hw/android.hardware.security.keymint-service.trusty" ] && start aera-keymint-trusty
        [ -x "$VRAM/bin/hw/android.hardware.gatekeeper-service.trusty" ] && start aera-gatekeeper-trusty
    fi
    if [ -e /dev/gsc0 ] && [ -x "$VRAM/bin/hw/citadeld" ]; then
        # In recovery's flat linker namespace, libnos_citadeld_proxy calls initWithDriver("/dev/vndbinder")
        # before libbinder_ndk registers AIDL HALs. Pointing /dev/vndbinder -> /dev/binderfs/binder lets
        # citadeld, weaver-service.citadel, keymint-strongbox & authsecret register directly on servicemanager!
        stop vndservicemanager 2>/dev/null || true
        ln -sf /dev/binderfs/binder /dev/vndbinder
        start aera-citadeld
        sleep 1
        [ -x "$VRAM/bin/hw/android.hardware.weaver-service.citadel" ] && start aera-weaver-citadel
        [ -x "$VRAM/bin/hw/android.hardware.security.keymint-service.citadel" ] && start aera-keymint-citadel
        [ -x "$VRAM/bin/hw/android.hardware.authsecret-service.citadel" ] && start aera-authsecret-citadel
    fi
    sleep 1
    restart keystore2 2>/dev/null || start keystore2 2>/dev/null || true
fi

exit 0
""",
            encoding="utf-8",
        )
        try:
            hal_init_sh.chmod(0o755)
        except OSError:
            pass

        # Emit clean AOSP 16-compatible wpa_supplicant.conf (filtering vendor-only Android 17+ keys like rsn_overriding)
        wifi_etc_dst = rec_root / "vendor" / "etc" / "wifi"
        wifi_etc_dst.mkdir(parents=True, exist_ok=True)
        dumped_wpa_conf = dump_dir / "wifi" / "etc" / "wpa_supplicant.conf"
        if dumped_wpa_conf.is_file() and dumped_wpa_conf.stat().st_size > 0:
            clean_wpa_lines = [
                ln for ln in dumped_wpa_conf.read_text(encoding="utf-8", errors="replace").splitlines()
                if not ln.strip().lower().startswith(("rsn_overriding",))
            ]
            (wifi_etc_dst / "wpa_supplicant.conf").write_text(
                "\n".join(clean_wpa_lines).rstrip() + "\n",
                encoding="utf-8",
            )
        else:
            (wifi_etc_dst / "wpa_supplicant.conf").write_text(
                "update_config=1\n"
                "eapol_version=1\n"
                "ap_scan=1\n"
                "fast_reauth=1\n"
                "pmf=1\n",
                encoding="utf-8",
            )

        # Emit init.recovery.wifi.rc (waits for topological module load, then brings up wpa_supplicant)
        bcmdhd_mods = [Path(n).stem.replace("-", "_") for n in ordered_names if n.lower().startswith("bcmdhd")]
        bcmdhd_opmode_lines = "".join(
            f"    write /sys/module/{bm}/parameters/op_mode 1\n" for bm in bcmdhd_mods
        )
        wifi_trigger = (
            f"on property:twrp.modules.loaded=true\n{bcmdhd_opmode_lines}    start aera-wlan-ready\n"
            if ordered_names
            else "on boot\n    start aera-wlan-ready\n"
        )
        wifi_rc_text = wifi_trigger + """
on property:wifi.driver.ready=true
    write /proc/sys/net/ipv4/ping_group_range "0 2147483647"
    mkdir /tmp/recovery 0777 root root
    mkdir /tmp/recovery/sockets 0777 root root
    start wpa_supplicant

on property:sys.aera.wlan.up=1 && property:wifi.driver.ready=true
    setprop sys.aera.wlan.up 0
    mkdir /tmp/recovery 0777 root root
    mkdir /tmp/recovery/sockets 0777 root root
    start wpa_supplicant

service wpa_supplicant /system/bin/wpa_supplicant -Dnl80211 -iwlan0 -dd -O/tmp/recovery/sockets -c/vendor/etc/wifi/wpa_supplicant.conf
    disabled
    seclabel u:r:recovery:s0

service aera-wlan-ready /system/bin/sh -c "until test -e /sys/class/net/wlan0; do sleep 1; done; ifconfig wlan0 up 2>/dev/null; setprop wifi.driver.ready true"
    disabled
    oneshot
    user root
    group root
    seclabel u:r:recovery:s0
"""
        (rec_root / "init.recovery.wifi.rc").write_text(wifi_rc_text, encoding="utf-8")

        # Emit clean, non-conflicting ConfigFS init.recovery.usb.rc (harmonized with AERA's init.rc)
        if usb_ctrl:
            (rec_root / "init.recovery.usb.rc").write_text(
                f"""# Auto-generated ConfigFS USB ADB/MTP/Fastbootd setup by ANI-DeviceTree-Forge
# Detected UDC controller: {usb_ctrl}
# NOTE: AERA's /system/etc/init/hw/init.rc resets sys.usb.configfs=0 in on early-init,
# then mounts /config + ffs.adb + ffs.fastboot in on fs when sys.usb.configfs=1.
# init.recovery.{dev.codename}.rc sets sys.usb.configfs=1 in on init (before on fs).

on fs
    write /config/usb_gadget/g1/bcdUSB 0x0200
    write /config/usb_gadget/g1/os_desc/use 1
    write /config/usb_gadget/g1/os_desc/b_vendor_code 0x1
    write /config/usb_gadget/g1/os_desc/qw_sign "MSFT100"
    symlink /config/usb_gadget/g1/configs/b.1 /config/usb_gadget/g1/os_desc/b.1
    mkdir /config/usb_gadget/g1/functions/ffs.mtp 0770 root root
    mkdir /dev/usb-ffs/mtp 0770 mtp mtp
    mount functionfs mtp /dev/usb-ffs/mtp rmode=0770,fmode=0660,uid=1024,gid=1024,no_disconnect=1
    setprop sys.usb.mtp.device_type 3
    setprop sys.usb.mtp.batchcancel true
    setprop sys.usb.configfs 1
    setprop sys.usb.controller {usb_ctrl}

on property:sys.usb.config=none && property:sys.usb.configfs=1
    write /config/usb_gadget/g1/UDC ""
    stop adbd
    stop fastbootd
    setprop sys.usb.ffs.ready 0
    setprop sys.usb.ffs.mtp.ready 0
    rm /config/usb_gadget/g1/configs/b.1/f1
    rm /config/usb_gadget/g1/configs/b.1/f2
    setprop sys.usb.state ${{sys.usb.config}}

on property:init.svc.adbd=stopped
    setprop sys.usb.ffs.ready 0

on property:sys.usb.config=mtp,adb && property:sys.usb.configfs=1
    start adbd

on property:sys.usb.ffs.ready=1 && property:sys.usb.config=mtp,adb && property:sys.usb.configfs=1
    write /config/usb_gadget/g1/configs/b.1/strings/0x409/configuration "mtp_adb"
    rm /config/usb_gadget/g1/configs/b.1/f1
    rm /config/usb_gadget/g1/configs/b.1/f2
    write /config/usb_gadget/g1/idVendor 0x18D1
    write /config/usb_gadget/g1/idProduct 0x4EE2
    symlink /config/usb_gadget/g1/functions/ffs.mtp /config/usb_gadget/g1/configs/b.1/f1
    symlink /config/usb_gadget/g1/functions/ffs.adb /config/usb_gadget/g1/configs/b.1/f2
    write /config/usb_gadget/g1/UDC {usb_ctrl}
    setprop sys.usb.state ${{sys.usb.config}}

on property:sys.usb.config=fastboot && property:sys.usb.configfs=1
    setprop sys.usb.state fastboot

# Guard against dummy_udc overriding the real hardware UDC on GKI kernels
on property:sys.usb.controller=dummy_udc.0
    setprop sys.usb.controller {usb_ctrl}
""",
                encoding="utf-8",
            )

        # Emit hardware init.recovery.<codename>.rc (+ <platform>.rc fallback stub)
        min_vr_path = hw_extras.get("min_vrefresh_path", "").strip()
        if not min_vr_path and is_exynos_tensor:
            min_vr_path = "/sys/devices/platform/1c2c0000.drmdsim/1c2c0000.drmdsim.0/min_vrefresh"

        hw_rc_lines = [
            f"# Auto-generated hardware recovery init for {dev.brand} {dev.model} ({dev.codename})",
            "import /init.recovery.wifi.rc",
            "",
            "on init",
        ]
        if usb_ctrl:
            hw_rc_lines.append("    setprop sys.usb.configfs 1")
            hw_rc_lines.append(f"    setprop sys.usb.controller {usb_ctrl}")
            if "dwc3" in usb_ctrl.lower() or is_exynos_tensor:
                hw_rc_lines.append(f"    wait /sys/class/udc/{usb_ctrl} 5")
                if is_exynos_tensor:
                    usb_base = usb_ctrl.split(".")[0]
                    hw_rc_lines.append(f"    write /sys/devices/platform/{usb_base}.usb/usb_data_enabled 1")
                hw_rc_lines.append(f"    write /sys/class/udc/{usb_ctrl}/device/../mode peripheral")
        hw_rc_lines.extend(
            [
                "",
                "on post-fs",
                "    # Bring up RO-/vendor GPU (AeraGpu) & optional FBE HALs before recovery starts",
                "    exec u:r:recovery:s0 root root -- /system/bin/sh /system/bin/aera_vendor_hal_init.sh",
                "",
                "on boot",
            ]
        )
        if min_vr_path:
            hw_rc_lines.append("    # Unclamp LTPO OLED minimum refresh rate so AERA UI runs smoothly")
            hw_rc_lines.append(f"    write {min_vr_path} 120")
            panel_dir = min_vr_path.rsplit("/", 1)[0]
            hw_rc_lines.append(f"    write {panel_dir}/panel_idle 0")
        if usb_ctrl and ("dwc3" in usb_ctrl.lower() or is_exynos_tensor):
            if is_exynos_tensor:
                usb_base = usb_ctrl.split(".")[0]
                hw_rc_lines.append(f"    write /sys/devices/platform/{usb_base}.usb/usb_data_enabled 1")
            hw_rc_lines.append(f"    write /sys/class/udc/{usb_ctrl}/device/../mode peripheral")
        if usb_ctrl:
            hw_rc_lines.extend(
                [
                    "    start aera-usb-ensure",
                    "",
                    "# Re-trigger ConfigFS ADB once Type-C/UDC finishes binding if early on-fs adbd raced",
                    'service aera-usb-ensure /system/bin/sh -c "sleep 5; s=$(getprop sys.usb.state); if [ x$s != xadb ] && [ x$s != xmtp,adb ]; then setprop sys.usb.config none; sleep 1; setprop sys.usb.config adb; fi"',
                    "    disabled",
                    "    oneshot",
                    "    user root",
                    "    group root",
                    "    seclabel u:r:recovery:s0",
                ]
            )

        # Preload tiny A17+ libc++/libbinder compat shim into recovery so A17 vendor EGL/mapper libs load cleanly
        hw_rc_lines.extend(
            [
                "",
                "service recovery /system/bin/recovery",
                "    override",
                "    socket recovery stream 422 system system",
                "    setenv LD_PRELOAD /system/lib64/libaera_a17_compat.so",
                "    seclabel u:r:recovery:s0",
                "    user root",
                "",
                "service aera-allocator /tmp/vend/bin/hw/android.hardware.graphics.allocator-V2-service",
                "    disabled",
                "    user root",
                "    group root",
                "    setenv LD_LIBRARY_PATH /tmp/mlib:/tmp/vend/lib64:/tmp/vend/lib64/hw:/system/lib64",
                "    seclabel u:r:recovery:s0",
            ]
        )
        if enable_fbe:
            hw_rc_lines.extend(
                [
                    "",
                    "service aera-storageproxyd /system/bin/storageproxyd_recovery -d /dev/trusty-ipc-dev0 -r /dev/sg1 -p /tmp/ss -t ufs",
                    "    disabled",
                    "    user root",
                    "    group root",
                    "    seclabel u:r:recovery:s0",
                    "",
                    "service aera-keymint-trusty /tmp/vend/bin/hw/android.hardware.security.keymint-service.trusty --dev /dev/trusty-ipc-dev0",
                    "    disabled",
                    "    user root",
                    "    group root drmrpc",
                    "    setenv LD_LIBRARY_PATH /tmp/mlib:/tmp/vend/lib64:/system/lib64",
                    "    seclabel u:r:recovery:s0",
                    "",
                    "service aera-gatekeeper-trusty /tmp/vend/bin/hw/android.hardware.gatekeeper-service.trusty --dev /dev/trusty-ipc-dev0",
                    "    disabled",
                    "    user root",
                    "    group root",
                    "    setenv LD_LIBRARY_PATH /tmp/mlib:/tmp/vend/lib64:/system/lib64",
                    "    seclabel u:r:recovery:s0",
                    "",
                    "service aera-citadeld /tmp/vend/bin/hw/citadeld",
                    "    disabled",
                    "    user root",
                    "    group root",
                    "    setenv LD_LIBRARY_PATH /tmp/mlib:/tmp/vend/lib64:/system/lib64",
                    "    setenv LD_PRELOAD /system/lib64/libaera_a17_compat.so",
                    "    seclabel u:r:recovery:s0",
                    "",
                    "service aera-weaver-citadel /tmp/vend/bin/hw/android.hardware.weaver-service.citadel",
                    "    disabled",
                    "    user root",
                    "    group root",
                    "    setenv LD_LIBRARY_PATH /tmp/mlib:/tmp/vend/lib64:/system/lib64",
                    "    setenv LD_PRELOAD /system/lib64/libaera_a17_compat.so",
                    "    seclabel u:r:recovery:s0",
                    "",
                    "service aera-keymint-citadel /tmp/vend/bin/hw/android.hardware.security.keymint-service.citadel",
                    "    disabled",
                    "    user root",
                    "    group root drmrpc",
                    "    setenv LD_LIBRARY_PATH /tmp/mlib:/tmp/vend/lib64:/system/lib64",
                    "    setenv LD_PRELOAD /system/lib64/libaera_a17_compat.so",
                    "    seclabel u:r:recovery:s0",
                    "",
                    "service aera-authsecret-citadel /tmp/vend/bin/hw/android.hardware.authsecret-service.citadel",
                    "    disabled",
                    "    user root",
                    "    group root",
                    "    setenv LD_LIBRARY_PATH /tmp/mlib:/tmp/vend/lib64:/system/lib64",
                    "    setenv LD_PRELOAD /system/lib64/libaera_a17_compat.so",
                    "    seclabel u:r:recovery:s0",
                ]
            )

        (rec_root / f"init.recovery.{dev.codename}.rc").write_text(
            "\n".join(hw_rc_lines) + "\n",
            encoding="utf-8",
        )
        if dev.platform and dev.platform != dev.codename and dev.platform != "unknown":
            (rec_root / f"init.recovery.{dev.platform}.rc").write_text(
                f"# Platform fallback stub when kernel sets ro.hardware={dev.platform}\n"
                f"import /init.recovery.{dev.codename}.rc\n",
                encoding="utf-8",
            )

        patch_lines.extend(
            [
                "",
                "# AERA Recovery Project (aera-16.0 / Android 16 bp2a) Flags",
                f"include $(DEVICE_PATH)/aera_{dev.codename}.mk",
                "ALLOW_MISSING_DEPENDENCIES := true",
                "BUILD_BROKEN_DUP_RULES := true",
                "BUILD_BROKEN_ELF_PREBUILT_PRODUCT_COPY_FILES := true",
                "BUILD_BROKEN_PLUGIN_VALIDATION := soong-libaosprecovery_defaults soong-libguitwrp_defaults soong-libminuitwrp_defaults soong-vold_defaults",
                "# Ensure libincfs.so, libnativewindow.so & secureclock-V1-ndk.so are always relinked into recovery",
                "AERA_RECOVERY_ADDITIONAL_RELINK_LIBRARY_FILES += $(TARGET_OUT_SHARED_LIBRARIES)/libincfs.so",
                "AERA_RECOVERY_ADDITIONAL_RELINK_LIBRARY_FILES += $(TARGET_OUT_SHARED_LIBRARIES)/libnativewindow.so",
                "AERA_RECOVERY_ADDITIONAL_RELINK_LIBRARY_FILES += $(TARGET_OUT_SHARED_LIBRARIES)/android.hardware.security.secureclock-V1-ndk.so",
                f"AERA_THEME := {disp.twrp_theme}",
                "AERA_UI_ADAPTIVE_RESOLUTION := true",
                "AERA_FRAMERATE := 120",
                "AERA_INCLUDE_REPACKTOOLS := true",
                "AERA_INCLUDE_RESETPROP := true",
                "AERA_INCLUDE_LIBRESETPROP := true",
                "AERA_INCLUDE_LPDUMP := true",
                "AERA_INCLUDE_LPTOOLS := true",
                "AERA_INCLUDE_FASTBOOTD := true",
                "AERA_INCLUDE_LOGCAT := true",
                "AERA_INCLUDE_7ZA := true",
                "AERA_INCLUDE_ZSTD := true",
                "AERA_NO_SCREEN_BLANK := true",
                "AERA_USE_DMCTL := true",
                "AERA_SKIP_ADDITIONAL_FSTAB := true",
                "# Prevent anti-rollback mismatch on Android 16/17 vendor partitions (OnePlus 15 AERA parity)",
                "PLATFORM_VERSION := 99.87.36",
                "PLATFORM_VERSION_LAST_STABLE := $(PLATFORM_VERSION)",
                "PLATFORM_SECURITY_PATCH := 2099-12-31",
                "VENDOR_SECURITY_PATCH := $(PLATFORM_SECURITY_PATCH)",
                "BOOT_SECURITY_PATCH := $(PLATFORM_SECURITY_PATCH)",
                "# Stability & clean runtime parity with official OnePlus 15 (infiniti) AERA port",
                "AERA_EXCLUDE_APEX := true",
                "AERA_USE_SERIALNO_PROPERTY_FOR_DEVICE_ID := true",
                "AERA_USE_TOOLBOX := true",
                'AERA_INPUT_BLACKLIST := "hbtp_vm"',
                "RECOVERY_SDCARD_ON_DATA := true",
                "AERA_ENABLE_FS_COMPRESSION := true",
                "AERA_COPY_RUNTIME_TO_RAM := 1",
                "AERA_NO_RELOAD_AFTER_DECRYPTION := 1",
            ]
        )
        if enable_fbe:
            patch_lines.extend(
                [
                    "# FBE /data Decryption (opt-in via --enable-fbe)",
                    "BOARD_USES_METADATA_PARTITION := true",
                    "AERA_INCLUDE_CRYPTO := true",
                    "AERA_INCLUDE_CRYPTO_FBE := true",
                    "AERA_INCLUDE_FBE_METADATA_DECRYPT := true",
                    "AERA_USE_FSCRYPT_POLICY := 2",
                    "TW_INCLUDE_CRYPTO := true",
                    "TW_INCLUDE_CRYPTO_FBE := true",
                    "TW_INCLUDE_FBE_METADATA_DECRYPT := true",
                    "TW_USE_FSCRYPT_POLICY := 2",
                ]
            )
        if usb_ctrl:
            patch_lines.extend(
                [
                    "# Use device ConfigFS init.recovery.usb.rc instead of legacy android_usb default",
                    "AERA_EXCLUDE_DEFAULT_USB_INIT := true",
                    "TW_EXCLUDE_DEFAULT_USB_INIT := true",
                ]
            )
        if build_target == "vendorboot":
            patch_lines.extend(
                [
                    "BOARD_INCLUDE_RECOVERY_RAMDISK_IN_VENDOR_BOOT := true",
                    "BOARD_MOVE_RECOVERY_RESOURCES_TO_VENDOR_BOOT := true",
                    "BOARD_RAMDISK_USE_LZ4 := true",
                ]
            )
        # AERA's Engine::ConfigureDirectScanout() requires GGL_PIXEL_FORMAT_BGRA_8888,
        # which graphics_drm.cpp emits for RGBX_8888 (enabling zero-copy direct scanout & AeraGpu!).
        # Note: RGBA_8888 is NOT mapped in AOSP build/make and falls back to 16-bit RGB565.
        patch_lines.append("TARGET_RECOVERY_PIXEL_FORMAT := RGBX_8888")
        if has_ff_haptics:
            patch_lines.append("TW_SUPPORT_INPUT_FF_HAPTICS := true")
        if disp.backlight_path:
            patch_lines.append(f'AERA_BRIGHTNESS_PATH := "{disp.backlight_path}"')
            patch_lines.append(f"AERA_MAX_BRIGHTNESS := {disp.max_brightness}")
            patch_lines.append(f"AERA_DEFAULT_BRIGHTNESS := {max(1, disp.max_brightness // 2)}")
        if ordered_names:
            mod_list_str = " ".join(ordered_names)
            patch_lines.append("BOARD_VENDORIMAGE_FILE_SYSTEM_TYPE := ext4")
            patch_lines.append("TARGET_COPY_OUT_VENDOR := vendor")
            patch_lines.append(f'AERA_LOAD_VENDOR_MODULES := "{mod_list_str}"')
            patch_lines.append("AERA_LOAD_VENDOR_MODULES_EXCLUDE_GKI := true")
    elif flavor == "orangefox":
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
    ap.add_argument("--recovery-flavor", default="twrp", choices=["twrp", "orangefox", "pbrp", "aera"])
    ap.add_argument("--maintainer", default="ANI-DeviceTree-Forge")
    ap.add_argument("--vendor", default="", help="Optional vendor override")
    ap.add_argument("--codename", default="", help="Optional codename override")
    ap.add_argument("--skip-twrpdtgen", action="store_true", help="Skip invoking twrpdtgen and use built-in generator")
    ap.add_argument("--enable-fbe", action="store_true", help="Enable FBE /data decryption flags & crypto framework")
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
        vboot_hdr = parse_vendor_boot_header(dump_dir / "images" / "vendor_boot.img")
        vkb_hdr = parse_vendor_boot_header(dump_dir / "images" / "vendor_kernel_boot.img")
        dt_rel = f"device/{dev.vendor}/{dev.codename}"
        dt_dir = Path(args.output_dir).resolve() / dt_rel

        if dt_dir.exists():
            shutil.rmtree(dt_dir)
        dt_dir.mkdir(parents=True, exist_ok=True)

        # Split vendor_boot v4 + vendor_kernel_boot devices (e.g. Pixel 7/8/9/10 Tensor)
        # carry DTB in vendor_kernel_boot rather than vendor_boot; our native VNDRBOOT v4
        # parser produces a cleaner, exact tree than legacy twrpdtgen for these layouts.
        split_vboot_v4 = (
            build_target == "vendorboot"
            and vboot_hdr is not None
            and vboot_hdr.header_version >= 4
            and vboot_hdr.dtb_size == 0
            and vkb_hdr is not None
        )

        used_twrpdtgen = False
        if primary_img is not None and not args.skip_twrpdtgen and not split_vboot_v4:
            gen_dir = run_twrpdtgen(primary_img, tmp_path / "twrpdtgen_out")
            if gen_dir is not None and gen_dir.is_dir():
                shutil.copytree(gen_dir, dt_dir, dirs_exist_ok=True)
                used_twrpdtgen = True

        if not used_twrpdtgen:
            reason = "split vendor_boot v4 + vendor_kernel_boot layout" if split_vboot_v4 else "fallback skeleton"
            print(f"[forge] Building clean recovery tree ({reason}) for {dt_rel} (target: {build_target}image)...")
            generate_fallback_skeleton(
                dt_dir,
                dev,
                disp,
                layout,
                build_target,
                dump_dir,
                flavor=args.recovery_flavor,
                vboot_hdr=vboot_hdr,
                vkb_hdr=vkb_hdr,
            )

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
            props=props,
            enable_fbe=args.enable_fbe,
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
