#!/usr/bin/env python3
"""
ANI-DeviceTree-Forge — Shared Dump Extraction & Metadata Parsing Utilities.
Python 3 stdlib only (zero external runtime dependencies).
"""

from __future__ import annotations

import json
import os
import re
import tarfile
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple


@dataclass
class DeviceIdentity:
    vendor: str
    codename: str
    brand: str
    model: str
    android_version: str
    sdk_version: str
    first_api_level: int
    arch: str
    abi32: List[str]
    abi64: List[str]
    platform: str
    bootloader_board: str
    kernel_version: str
    is_gki: bool
    is_ab: bool
    virtual_ab: bool
    slot_suffix: str
    dynamic_partitions: bool
    fingerprint: str
    build_description: str
    security_patch: str
    recovery_type: str


@dataclass
class DisplayInfo:
    width: int = 1080
    height: int = 2400
    density: int = 440
    backlight_path: str = ""
    max_brightness: int = 255

    @property
    def twrp_theme(self) -> str:
        if self.width > self.height:
            return "landscape_hdpi"
        if self.width >= 720:
            return "portrait_hdpi"
        return "portrait_mdpi"


@dataclass
class FstabEntry:
    src: str
    mnt_point: str
    fs_type: str
    mnt_flags: str
    fs_mgr_flags: str
    source_file: str = ""


@dataclass
class VintfHal:
    name: str
    hal_format: str  # "aidl" | "hidl"
    versions: List[str] = field(default_factory=list)
    interfaces: List[str] = field(default_factory=list)
    source: str = ""


@dataclass
class PartitionLayout:
    by_name_dir: str = "/dev/block/by-name"
    slot_suffix: str = ""
    is_ab: bool = False
    virtual_ab: bool = False
    dynamic_partitions: bool = False
    partitions: Dict[str, int] = field(default_factory=dict)
    mapper: Dict[str, int] = field(default_factory=dict)
    super_size: int = 0
    super_group_name: str = ""
    super_group_size: int = 0
    logical_partitions: List[str] = field(default_factory=list)


def sanitize_id(raw: str, fallback: str = "generic") -> str:
    cleaned = re.sub(r"[^a-z0-9._-]+", "_", (raw or "").strip().lower()).strip("_.-")
    return cleaned[:48] if cleaned else fallback


def _is_within_directory(base: Path, target: Path) -> bool:
    try:
        target.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False


def extract_dump_archive(archive_path: Path, dest_dir: Path) -> Path:
    """
    Safely extract a .zip, .tar.gz/.tgz/.tar archive (or pass through a directory)
    with full Zip-Slip / Tar-Slip path traversal protection.
    """
    archive_path = archive_path.resolve()
    if archive_path.is_dir():
        return archive_path

    if not archive_path.is_file():
        raise FileNotFoundError(f"Dump archive not found: {archive_path}")

    dest_dir.mkdir(parents=True, exist_ok=True)
    name_lower = archive_path.name.lower()
    with open(archive_path, "rb") as fh:
        head = fh.read(512)

    if head.startswith(b"version https://git-lfs.github.com/spec/v1"):
        raise ValueError(
            f"Dump file '{archive_path.name}' is an unfetched Git LFS pointer! "
            "Ensure checkout uses 'lfs: true' or pass a direct release asset URL via dump_url."
        )
    if head.lstrip().lower().startswith((b"<!doctype html", b"<html")):
        raise ValueError(
            f"Dump file '{archive_path.name}' is an HTML page instead of an archive "
            "(check that dump_url is a direct raw/release download link, not a web preview page)."
        )

    is_gzip = head[:2] == b"\x1f\x8b"
    is_ustar = len(head) >= 262 and head[257:262] == b"ustar"

    if zipfile.is_zipfile(archive_path):
        with zipfile.ZipFile(archive_path, "r") as zf:
            for member in zf.infolist():
                if member.is_dir():
                    continue
                target = dest_dir / member.filename
                if not _is_within_directory(dest_dir, target):
                    raise ValueError(f"Unsafe path in ZIP archive: {member.filename}")
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member, "r") as src, open(target, "wb") as dst:
                    dst.write(src.read())
    elif is_gzip or is_ustar or tarfile.is_tarfile(archive_path) or name_lower.endswith((".tar.gz", ".tgz", ".tar")):
        with tarfile.open(archive_path, "r:*") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                target = dest_dir / member.name
                if not _is_within_directory(dest_dir, target):
                    raise ValueError(f"Unsafe path in TAR archive: {member.name}")
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(member)
                if src is not None:
                    with src, open(target, "wb") as dst:
                        dst.write(src.read())
    else:
        raise ValueError(f"Unsupported dump archive format: {archive_path.name}")

    # Unwrap single top-level directory if present (e.g. if repacked manually)
    if not (dest_dir / "manifest.json").exists():
        children = [p for p in dest_dir.iterdir() if p.is_dir()]
        if len(children) == 1 and (children[0] / "manifest.json").exists():
            return children[0]
    return dest_dir


def load_manifest(dump_dir: Path) -> Dict:
    mf = dump_dir / "manifest.json"
    if mf.is_file():
        try:
            return json.loads(mf.read_text(encoding="utf-8", errors="replace"))
        except json.JSONDecodeError:
            return {}
    return {}


def parse_props(dump_dir: Path) -> Dict[str, str]:
    """
    Parse getprop.txt ([key]: [value]) and all dumped *.prop files into a merged dict.
    """
    props: Dict[str, str] = {}
    props_dir = dump_dir / "props"
    if not props_dir.is_dir():
        return props

    # Parse *.prop files first (lower priority than live getprop)
    for pf in sorted(props_dir.glob("*.prop")):
        for line in pf.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip()
            if k and k not in props:
                props[k] = v

    # Live getprop.txt overrides static prop files
    gp = props_dir / "getprop.txt"
    if gp.is_file():
        gp_re = re.compile(r"^\[([^\]]+)\]:\s*\[(.*)\]\s*$")
        for line in gp.read_text(encoding="utf-8", errors="replace").splitlines():
            m = gp_re.match(line.strip())
            if m:
                props[m.group(1).strip()] = m.group(2).strip()

    return props


def _first_prop(props: Dict[str, str], keys: List[str], default: str = "") -> str:
    for k in keys:
        val = props.get(k, "").strip()
        if val:
            return val
    return default


def resolve_device_identity(
    manifest: Dict,
    props: Dict[str, str],
    vendor_override: str = "",
    codename_override: str = "",
) -> DeviceIdentity:
    m_dev = manifest.get("device", {})
    m_lay = manifest.get("layout", {})

    codename_raw = (
        codename_override
        or m_dev.get("codename")
        or _first_prop(
            props,
            [
                "ro.product.vendor.device",
                "ro.product.device",
                "ro.product.system.device",
                "ro.build.product",
            ],
            "unknown",
        )
    )
    vendor_raw = (
        vendor_override
        or m_dev.get("vendor")
        or _first_prop(
            props,
            [
                "ro.product.vendor.manufacturer",
                "ro.product.manufacturer",
                "ro.product.brand",
            ],
            "generic",
        )
    )

    brand = m_dev.get("brand") or _first_prop(
        props, ["ro.product.vendor.brand", "ro.product.brand", "ro.product.manufacturer"], vendor_raw
    )
    model = m_dev.get("model") or _first_prop(
        props, ["ro.product.vendor.model", "ro.product.model"], codename_raw
    )
    android_ver = m_dev.get("android_version") or _first_prop(
        props, ["ro.build.version.release", "ro.system.build.version.release"], "14"
    )
    sdk_ver = m_dev.get("sdk_version") or _first_prop(
        props, ["ro.build.version.sdk", "ro.system.build.version.sdk"], "34"
    )
    first_api_str = str(
        m_dev.get("first_api_level")
        or _first_prop(props, ["ro.product.first_api_level", "ro.board.first_api_level"], sdk_ver)
    )
    try:
        first_api_level = int(re.sub(r"\D+", "", first_api_str) or "31")
    except ValueError:
        first_api_level = 31

    arch = m_dev.get("arch") or _first_prop(props, ["ro.product.cpu.abi"], "arm64-v8a")
    abi64 = [x for x in _first_prop(props, ["ro.product.cpu.abilist64"], "arm64-v8a" if "64" in arch else "").split(",") if x]
    abi32 = [x for x in _first_prop(props, ["ro.product.cpu.abilist32"], "").split(",") if x]

    platform = m_dev.get("platform") or _first_prop(
        props, ["ro.board.platform", "ro.hardware.chipname", "ro.hardware"], "generic"
    )
    bootloader_board = _first_prop(
        props, ["ro.product.board", "ro.bootloader", "ro.board.platform"], platform
    )
    kernel_ver = m_dev.get("kernel_version") or "unknown"
    is_gki = bool(m_dev.get("is_gki", False))
    if not is_gki and re.search(r"android(1[2-9]|2\d)|gki", kernel_ver, re.IGNORECASE):
        is_gki = True

    slot_suffix = m_lay.get("slot_suffix") or _first_prop(props, ["ro.boot.slot_suffix"], "")
    is_ab = bool(m_lay.get("is_ab", False)) or _first_prop(props, ["ro.build.ab_update"]) == "true" or bool(slot_suffix)
    virtual_ab = bool(m_lay.get("virtual_ab", False)) or _first_prop(props, ["ro.virtual_ab.enabled"]) == "true"
    dynamic_parts = bool(m_lay.get("dynamic_partitions", False)) or _first_prop(props, ["ro.boot.dynamic_partitions"]) == "true"

    fingerprint = _first_prop(
        props,
        [
            "ro.system.build.fingerprint",
            "ro.build.fingerprint",
            "ro.vendor.build.fingerprint",
        ],
        "",
    )
    build_desc = _first_prop(props, ["ro.build.description"], "")
    security_patch = _first_prop(
        props,
        ["ro.build.version.security_patch", "ro.vendor.build.security_patch"],
        "2026-01-01",
    )
    rec_type = m_lay.get("recovery_type") or "recovery"

    return DeviceIdentity(
        vendor=sanitize_id(vendor_raw, "generic"),
        codename=sanitize_id(codename_raw, "unknown"),
        brand=brand,
        model=model,
        android_version=android_ver,
        sdk_version=sdk_ver,
        first_api_level=first_api_level,
        arch=arch,
        abi32=abi32,
        abi64=abi64,
        platform=platform,
        bootloader_board=bootloader_board,
        kernel_version=kernel_ver,
        is_gki=is_gki,
        is_ab=is_ab,
        virtual_ab=virtual_ab,
        slot_suffix=slot_suffix,
        dynamic_partitions=dynamic_parts,
        fingerprint=fingerprint,
        build_description=build_desc,
        security_patch=security_patch,
        recovery_type=rec_type,
    )


def parse_display_info(dump_dir: Path) -> DisplayInfo:
    info = DisplayInfo()
    disp_file = dump_dir / "system_info" / "display.txt"
    if not disp_file.is_file():
        return info

    text = disp_file.read_text(encoding="utf-8", errors="replace")
    # Match WxH from wm_size, drm_mode, or fb0_virtual_size (e.g. 1080x2400 or 1080,2400)
    m_res = re.search(r"Physical size:\s*(\d+)x(\d+)", text)
    if not m_res:
        m_res = re.search(r"drm_mode=(\d+)x(\d+)", text)
    if not m_res:
        m_res = re.search(r"fb0_virtual_size=(\d+)[,x](\d+)", text)
    if m_res:
        w, h = int(m_res.group(1)), int(m_res.group(2))
        if w > 0 and h > 0:
            # fb0 virtual_size sometimes doubles height for double-buffering
            if h > w * 3:
                h = h // 2
            info.width = w
            info.height = h

    m_den = re.search(r"Physical density:\s*(\d+)", text)
    if m_den:
        info.density = int(m_den.group(1))

    m_bl = re.search(r"^backlight_path=(.+)$", text, re.MULTILINE)
    if m_bl:
        info.backlight_path = m_bl.group(1).strip()

    m_max = re.search(r"^max_brightness=(\d+)$", text, re.MULTILINE)
    if m_max:
        info.max_brightness = int(m_max.group(1))

    return info


def parse_partitions(dump_dir: Path, vendor: str = "qti") -> PartitionLayout:
    layout = PartitionLayout()
    pj = dump_dir / "partitions.json"
    if pj.is_file():
        try:
            data = json.loads(pj.read_text(encoding="utf-8", errors="replace"))
            layout.by_name_dir = data.get("by_name_dir") or "/dev/block/by-name"
            layout.slot_suffix = data.get("slot_suffix") or ""
            layout.is_ab = bool(data.get("is_ab", False))
            layout.virtual_ab = bool(data.get("virtual_ab", False))
            layout.dynamic_partitions = bool(data.get("dynamic_partitions", False))
            layout.partitions = {k: int(v) for k, v in (data.get("partitions") or {}).items()}
            layout.mapper = {k: int(v) for k, v in (data.get("mapper") or {}).items()}
        except (json.JSONDecodeError, ValueError):
            pass

    if "super" in layout.partitions and layout.partitions["super"] > 0:
        layout.super_size = layout.partitions["super"]
        layout.dynamic_partitions = True

    # Parse lpdump.txt for exact super group name, max size, and logical partition names
    lpdump = dump_dir / "system_info" / "lpdump.txt"
    if lpdump.is_file():
        lp_text = lpdump.read_text(encoding="utf-8", errors="replace")
        # Super block device size
        m_sup = re.search(r"Partition name:\s*super.*?Size:\s*(\d+)\s*bytes", lp_text, re.DOTALL)
        if m_sup and layout.super_size == 0:
            layout.super_size = int(m_sup.group(1))

        # Group table: Name: qti_dynamic_partitions_a / Maximum size: 9122611200 bytes
        group_matches = re.findall(
            r"Name:\s*([A-Za-z0-9_-]+)\s*\n\s*Maximum size:\s*(\d+)\s*bytes",
            lp_text,
        )
        for gname, gsize in group_matches:
            if gname == "default":
                continue
            base_g = re.sub(r"_[ab]$", "", gname)
            gsize_int = int(gsize)
            if gsize_int > layout.super_group_size:
                layout.super_group_name = base_g
                layout.super_group_size = gsize_int

        # Logical partitions inside Partition table
        p_names = re.findall(r"^\s*Name:\s*([a-z0-9_]+)\s*$", lp_text, re.MULTILINE)
        known_logical = {
            "system",
            "system_ext",
            "product",
            "vendor",
            "odm",
            "vendor_dlkm",
            "system_dlkm",
            "odm_dlkm",
            "mi_ext",
            "my_product",
        }
        seen = set()
        for pn in p_names:
            base_p = re.sub(r"_[ab]$", "", pn)
            if base_p in known_logical and base_p not in seen:
                seen.add(base_p)
                layout.logical_partitions.append(base_p)

    # Fallback logical partition list from /dev/block/mapper
    if not layout.logical_partitions and layout.mapper:
        seen = set()
        for mname in sorted(layout.mapper.keys()):
            base_m = re.sub(r"_[ab]$", "", mname)
            if base_m in {
                "system",
                "system_ext",
                "product",
                "vendor",
                "odm",
                "vendor_dlkm",
                "system_dlkm",
                "odm_dlkm",
            } and base_m not in seen:
                seen.add(base_m)
                layout.logical_partitions.append(base_m)

    if layout.dynamic_partitions and not layout.super_group_name:
        layout.super_group_name = f"{sanitize_id(vendor, 'main')}_dynamic_partitions"
    if layout.dynamic_partitions and layout.super_size > 0 and layout.super_group_size == 0:
        # Standard AOSP formula: super_size - 4 MB overhead (or half for A/B with overhead)
        layout.super_group_size = max(layout.super_size - 4194304, 0)

    return layout


def parse_fstab_files(dump_dir: Path) -> List[FstabEntry]:
    """Parse all live fstab.* files collected in dump_dir/fstab/."""
    fstab_dir = dump_dir / "fstab"
    if not fstab_dir.is_dir():
        return []

    entries: List[FstabEntry] = []
    # Prioritize /vendor/etc/fstab.* over other copies
    files = sorted(
        fstab_dir.iterdir(),
        key=lambda p: (0 if "vendor__etc__fstab" in p.name else 1, p.name),
    )

    for fp in files:
        if not fp.is_file():
            continue
        for raw_line in fp.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) < 5:
                continue
            entries.append(
                FstabEntry(
                    src=parts[0],
                    mnt_point=parts[1],
                    fs_type=parts[2],
                    mnt_flags=parts[3],
                    fs_mgr_flags=parts[4],
                    source_file=fp.name,
                )
            )
    return entries


def parse_vintf_hals(dump_dir: Path) -> List[VintfHal]:
    """Parse all dumped VINTF XML manifests and lshal_neat.txt into unified HAL objects."""
    hals: Dict[Tuple[str, str], VintfHal] = {}
    vintf_dir = dump_dir / "vintf"
    if not vintf_dir.is_dir():
        return []

    for xml_path in sorted(vintf_dir.rglob("*.xml")):
        try:
            tree = ET.parse(xml_path)
            root = tree.getroot()
        except ET.ParseError:
            continue

        # Only parse manifest files (skip compatibility_matrix files)
        if root.tag.endswith("compatibility-matrix"):
            continue

        for hal_el in root.findall(".//hal"):
            hal_fmt = (hal_el.attrib.get("format") or "hidl").strip().lower()
            name_el = hal_el.find("name")
            if name_el is None or not (name_el.text or "").strip():
                continue
            name = name_el.text.strip()
            versions = [
                v.text.strip()
                for v in hal_el.findall("version")
                if v.text and v.text.strip()
            ]
            # AIDL HALs may specify version via fqname or default to "1"
            if not versions:
                for fq in hal_el.findall("fqname"):
                    if fq.text and "@" in fq.text:
                        ver = fq.text.split("@", 1)[1].split("::", 1)[0].strip()
                        if ver and ver not in versions:
                            versions.append(ver)
            if hal_fmt == "aidl" and not versions:
                versions = ["1"]

            interfaces = [
                i.find("name").text.strip()
                for i in hal_el.findall("interface")
                if i.find("name") is not None and i.find("name").text
            ]

            key = (hal_fmt, name)
            if key not in hals:
                hals[key] = VintfHal(
                    name=name,
                    hal_format=hal_fmt,
                    versions=list(versions),
                    interfaces=list(interfaces),
                    source=xml_path.name,
                )
            else:
                for v in versions:
                    if v not in hals[key].versions:
                        hals[key].versions.append(v)
                for iface in interfaces:
                    if iface not in hals[key].interfaces:
                        hals[key].interfaces.append(iface)

    # Supplement with lshal_neat.txt (HIDL live services)
    lshal_neat = vintf_dir / "lshal_neat.txt"
    if lshal_neat.is_file():
        lshal_re = re.compile(r"^([a-zA-Z0-9_.]+)@([0-9.]+)::([A-Za-z0-9_]+)/")
        for line in lshal_neat.read_text(encoding="utf-8", errors="replace").splitlines():
            m = lshal_re.match(line.strip())
            if not m:
                continue
            name, ver, iface = m.group(1), m.group(2), m.group(3)
            key = ("hidl", name)
            if key not in hals:
                hals[key] = VintfHal(
                    name=name,
                    hal_format="hidl",
                    versions=[ver],
                    interfaces=[iface],
                    source="lshal",
                )
            else:
                if ver not in hals[key].versions:
                    hals[key].versions.append(ver)
                if iface not in hals[key].interfaces:
                    hals[key].interfaces.append(iface)

    return sorted(hals.values(), key=lambda h: (h.hal_format, h.name))


def write_github_output(values: Dict[str, str]) -> None:
    gh_out = os.environ.get("GITHUB_OUTPUT", "").strip()
    if not gh_out:
        return
    with open(gh_out, "a", encoding="utf-8") as f:
        for k, v in values.items():
            clean_v = str(v).replace("\r", " ").replace("\n", " ")
            f.write(f"{k}={clean_v}\n")
