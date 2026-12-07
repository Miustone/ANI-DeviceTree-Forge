#!/usr/bin/env python3
"""
End-to-end verification tests for ANI-DeviceTree-Forge cloud generators:
  - Mode 1: Recovery Device Tree generation (TWRP / OrangeFox / PBRP),
            live fstab patching, and topological GKI .ko module ordering.
  - Mode 2: Custom ROM Bringup Tree generation (LineageOS / AOSP),
            VINTF AIDL/HIDL HAL parsing, dynamic partitions, and proprietary-files.txt.
  - Security: Zip-Slip path traversal rejection.
"""

from __future__ import annotations

import json
import py_compile
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
GEN_DIR = REPO_ROOT / "generator"
sys.path.insert(0, str(GEN_DIR))

from common import extract_dump_archive  # noqa: E402


def _create_synthetic_recovery_zip(dest_zip: Path) -> None:
    manifest = {
        "schema_version": 1,
        "mode": "recovery",
        "device": {
            "codename": "aurora",
            "vendor": "xiaomi",
            "brand": "Xiaomi",
            "model": "14 Ultra",
            "android_version": "15",
            "sdk_version": "35",
            "first_api_level": "34",
            "arch": "arm64-v8a",
            "platform": "pineapple",
            "kernel_version": "6.1.75-android14-11-gki",
            "is_gki": True,
        },
        "layout": {
            "is_ab": True,
            "virtual_ab": True,
            "slot_suffix": "_a",
            "dynamic_partitions": True,
            "recovery_type": "vendor_boot",
            "primary_image": "vendor_boot.img",
            "dumped_partitions": "vendor_boot boot dtbo",
        },
        "modules": {"ko_mode": "smart", "copied_count": 3},
    }
    partitions = {
        "by_name_dir": "/dev/block/bootdevice/by-name",
        "slot_suffix": "_a",
        "is_ab": True,
        "virtual_ab": True,
        "dynamic_partitions": True,
        "partitions": {
            "boot_a": 100663296,
            "vendor_boot_a": 100663296,
            "dtbo_a": 25165824,
            "metadata": 67108864,
            "super": 9126805504,
            "userdata": 200000000000,
        },
        "mapper": {
            "system_a": 2000000000,
            "system_ext_a": 500000000,
            "product_a": 1500000000,
            "vendor_a": 1200000000,
            "odm_a": 200000000,
            "vendor_dlkm_a": 100000000,
        },
    }
    getprop = (
        "[ro.product.vendor.device]: [aurora]\n"
        "[ro.product.vendor.manufacturer]: [Xiaomi]\n"
        "[ro.product.model]: [24030PN60G]\n"
        "[ro.board.platform]: [pineapple]\n"
        "[ro.build.ab_update]: [true]\n"
        "[ro.virtual_ab.enabled]: [true]\n"
        "[ro.boot.dynamic_partitions]: [true]\n"
        "[ro.build.version.security_patch]: [2026-03-01]\n"
    )
    live_fstab = (
        "# Stock vendor fstab\n"
        "system /system erofs ro wait,slotselect,avb=vbmeta_system,logical,first_stage_mount\n"
        "vendor /vendor erofs ro wait,slotselect,avb,logical,first_stage_mount\n"
        "/dev/block/bootdevice/by-name/metadata /metadata ext4 noatime,nosuid,nodev,discard wait,check,formattable,first_stage_mount\n"
        "/dev/block/bootdevice/by-name/userdata /data f2fs noatime,nosuid,nodev,discard latemount,wait,check,formattable,fileencryption=aes-256-xts:aes-256-cts:v2+inlinecrypt_optimized+wrappedkey_v0,metadata_encryption=aes-256-xts:wrappedkey_v0,keydirectory=/metadata/vold/metadata_encryption,checkpoint=fs\n"
    )
    display = (
        "wm_size=Physical size: 1440x3200\n"
        "wm_density=Physical density: 560\n"
        "backlight_path=/sys/class/backlight/panel0-backlight/brightness\n"
        "max_brightness=4095\n"
    )
    modules_dep = (
        "goodix_ts.ko: disp_panel.ko bus_core.ko\n"
        "disp_panel.ko: bus_core.ko\n"
        "bus_core.ko:\n"
    )

    with zipfile.ZipFile(dest_zip, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr("partitions.json", json.dumps(partitions))
        zf.writestr("props/getprop.txt", getprop)
        zf.writestr("fstab/vendor__etc__fstab.qcom", live_fstab)
        zf.writestr("system_info/display.txt", display)
        zf.writestr("vendor_dlkm/meta/combined_modules.dep", modules_dep)
        zf.writestr("vendor_dlkm/modules/goodix_ts.ko", b"\x7fELFfake_goodix")
        zf.writestr("vendor_dlkm/modules/disp_panel.ko", b"\x7fELFfake_disp")
        zf.writestr("vendor_dlkm/modules/bus_core.ko", b"\x7fELFfake_bus")
        # Dummy vendor_boot image so primary_image detection picks vendorboot
        zf.writestr("images/vendor_boot.img", b"VNDRBOOT" + b"\x00" * 64)


def _create_synthetic_rom_tgz(dest_tgz: Path) -> None:
    with tempfile.TemporaryDirectory() as src_tmp:
        root = Path(src_tmp)
        (root / "props").mkdir()
        (root / "vintf" / "vendor").mkdir(parents=True)
        (root / "configs" / "audio").mkdir(parents=True)
        (root / "fstab").mkdir()
        (root / "system_info").mkdir()

        manifest = {
            "schema_version": 1,
            "mode": "rom_meta",
            "device": {
                "codename": "lynx",
                "vendor": "google",
                "brand": "google",
                "model": "Pixel 7a",
                "android_version": "15",
                "sdk_version": "35",
                "first_api_level": "33",
                "arch": "arm64-v8a",
                "platform": "gs201",
                "kernel_version": "5.10.209-android13-4",
                "is_gki": True,
            },
            "layout": {
                "is_ab": True,
                "virtual_ab": True,
                "slot_suffix": "_b",
                "dynamic_partitions": True,
                "recovery_type": "vendor_boot",
            },
        }
        (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        (root / "partitions.json").write_text(
            json.dumps(
                {
                    "by_name_dir": "/dev/block/by-name",
                    "slot_suffix": "_b",
                    "is_ab": True,
                    "virtual_ab": True,
                    "dynamic_partitions": True,
                    "partitions": {"super": 8531214336, "boot_b": 67108864, "vendor_boot_b": 67108864},
                    "mapper": {"system_b": 1500000000, "vendor_b": 900000000, "product_b": 2000000000},
                }
            ),
            encoding="utf-8",
        )
        (root / "system_info" / "lpdump.txt").write_text(
            "Group table:\n"
            "  Name: google_dynamic_partitions_b\n"
            "  Maximum size: 8527020032 bytes\n"
            "Partition table:\n"
            "  Name: system_b\n"
            "  Name: system_ext_b\n"
            "  Name: product_b\n"
            "  Name: vendor_b\n"
            "  Name: vendor_dlkm_b\n",
            encoding="utf-8",
        )
        (root / "props" / "getprop.txt").write_text(
            "[ro.product.vendor.device]: [lynx]\n"
            "[ro.product.vendor.manufacturer]: [Google]\n"
            "[ro.product.cpu.abilist64]: [arm64-v8a]\n"
            "[ro.product.cpu.abilist32]: []\n"
            "[ro.system.build.fingerprint]: [google/lynx/lynx:15/AP3A/12345:user/release-keys]\n"
            "[ro.vendor.audio.sdk.fluencetype]: [fluence]\n",
            encoding="utf-8",
        )
        (root / "vintf" / "vendor" / "manifest.xml").write_text(
            """<manifest version="7.0" type="device">
  <hal format="aidl">
    <name>android.hardware.power</name>
    <version>4</version>
    <interface><name>IPower</name><instance>default</instance></interface>
  </hal>
  <hal format="aidl">
    <name>android.hardware.graphics.composer3</name>
    <version>2</version>
  </hal>
  <hal format="hidl">
    <name>android.hardware.audio</name>
    <version>7.1</version>
  </hal>
</manifest>
""",
            encoding="utf-8",
        )
        (root / "configs" / "audio" / "mixer_paths.xml").write_text("<mixer/>\n", encoding="utf-8")
        (root / "fstab" / "vendor__etc__fstab.gs201").write_text(
            "system /system erofs ro wait,slotselect,logical,first_stage_mount\n",
            encoding="utf-8",
        )
        (root / "vendor_inventory.tsv").write_text(
            "vendor/lib64/hw/audio.primary.gs201.so\t123456\tF\n"
            "vendor/lib64/libcamx_core.so\t999999\tF\n"
            "vendor/firmware/mfc_fw.bin\t65536\tF\n"
            "vendor_dlkm/lib/modules/goodix_ts.ko\t44000\tF\n"
            "vendor/etc/vintf/manifest.xml\t1024\tF\n",
            encoding="utf-8",
        )

        with tarfile.open(dest_tgz, "w:gz") as tf:
            for p in root.rglob("*"):
                if p.is_file():
                    tf.add(p, arcname=p.relative_to(root).as_posix())


class TestForgeGenerators(unittest.TestCase):
    def test_mode1_recovery_orangefox_and_topological_ko(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dump_zip = tmp_path / "recovery_dump_aurora.zip"
            _create_synthetic_recovery_zip(dump_zip)

            out_repo = tmp_path / "repo"
            meta_json = tmp_path / "build_meta.json"
            res = subprocess.run(
                [
                    sys.executable,
                    str(GEN_DIR / "build_recovery_dt.py"),
                    "--dump",
                    str(dump_zip),
                    "--output-dir",
                    str(out_repo),
                    "--recovery-flavor",
                    "orangefox",
                    "--maintainer",
                    "ForgeTester",
                    "--skip-twrpdtgen",
                    "--meta-out",
                    str(meta_json),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("Recovery device tree ready", res.stdout)

            meta = json.loads(meta_json.read_text(encoding="utf-8"))
            self.assertEqual(meta["vendor"], "xiaomi")
            self.assertEqual(meta["codename"], "aurora")
            self.assertEqual(meta["build_target"], "vendorboot")
            self.assertEqual(meta["gki_modules_count"], "3")

            dt = out_repo / "device" / "xiaomi" / "aurora"
            self.assertTrue((dt / "BoardConfig.mk").is_file())
            self.assertTrue((dt / "vendorsetup.sh").is_file())
            self.assertTrue((dt / "FORGE_REPORT.md").is_file())

            # Verify topological dependency order: bus_core -> disp_panel -> goodix_ts
            load_order = (
                dt / "recovery" / "root" / "vendor" / "lib" / "modules" / "modules.load.recovery"
            ).read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(load_order, ["bus_core.ko", "disp_panel.ko", "goodix_ts.ko"])

            init_rc = (
                dt / "recovery" / "root" / "system" / "etc" / "init" / "init.recovery.forge_modules.rc"
            ).read_text(encoding="utf-8")
            self.assertLess(init_rc.index("bus_core.ko"), init_rc.index("disp_panel.ko"))
            self.assertLess(init_rc.index("disp_panel.ko"), init_rc.index("goodix_ts.ko"))

            # Verify live fstab sanitization (AVB stripped, FBE noted as comment, OTG added)
            rec_fstab = (
                dt / "recovery" / "root" / "system" / "etc" / "recovery.fstab"
            ).read_text(encoding="utf-8")
            self.assertIn("[FBE stock flags for /data]", rec_fstab)
            self.assertNotIn("avb=vbmeta_system", rec_fstab)
            twrp_flags = (
                dt / "recovery" / "root" / "system" / "etc" / "twrp.flags"
            ).read_text(encoding="utf-8")
            self.assertIn("/usb_otg", twrp_flags)
            self.assertIn("/vendor_boot", twrp_flags)

            # Verify OrangeFox flags & display geometry
            bc = (dt / "BoardConfig.mk").read_text(encoding="utf-8")
            self.assertIn("TARGET_SCREEN_WIDTH := 1440", bc)
            self.assertIn("TARGET_SCREEN_HEIGHT := 3200", bc)
            self.assertIn("OF_MAINTAINER := ForgeTester", bc)
            self.assertIn("TW_BRIGHTNESS_PATH :=", bc)

    def test_mode2_rom_bringup_from_targz(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dump_tgz = tmp_path / "rom_dump_lynx.tar.gz"
            _create_synthetic_rom_tgz(dump_tgz)

            out_repo = tmp_path / "repo"
            meta_json = tmp_path / "rom_meta.json"
            subprocess.run(
                [
                    sys.executable,
                    str(GEN_DIR / "build_rom_dt.py"),
                    "--dump",
                    str(dump_tgz),
                    "--output-dir",
                    str(out_repo),
                    "--rom-flavor",
                    "lineage",
                    "--target-branch",
                    "lineage-22.2",
                    "--meta-out",
                    str(meta_json),
                ],
                capture_output=True,
                text=True,
                check=True,
            )

            meta = json.loads(meta_json.read_text(encoding="utf-8"))
            self.assertEqual(meta["device_path"], "device/google/lynx")
            self.assertEqual(meta["aidl_hal_count"], "2")
            self.assertEqual(meta["hidl_hal_count"], "1")
            self.assertEqual(meta["proprietary_blob_count"], "4")

            dt = out_repo / "device" / "google" / "lynx"
            for req in (
                "Android.bp",
                "Android.mk",
                "AndroidProducts.mk",
                "lineage_lynx.mk",
                "BoardConfig.mk",
                "device.mk",
                "proprietary-files.txt",
                "extract-files.py",
                "setup-makefiles.py",
                "BRINGUP_CHECKLIST.md",
            ):
                self.assertTrue((dt / req).is_file(), f"Missing {req}")

            # Ensure generated Python extract_utils scripts compile cleanly
            py_compile.compile(str(dt / "extract-files.py"), doraise=True)
            py_compile.compile(str(dt / "setup-makefiles.py"), doraise=True)

            # Verify 64-bit-only detection & super partition sizes
            lineage_mk = (dt / "lineage_lynx.mk").read_text(encoding="utf-8")
            self.assertIn("core_64_bit_only.mk", lineage_mk)

            bc = (dt / "BoardConfig.mk").read_text(encoding="utf-8")
            self.assertIn("BOARD_SUPER_PARTITION_SIZE := 8531214336", bc)
            self.assertIn("BOARD_GOOGLE_DYNAMIC_PARTITIONS_SIZE := 8527020032", bc)

            pf = (dt / "proprietary-files.txt").read_text(encoding="utf-8")
            self.assertIn("# Audio", pf)
            self.assertIn("# Camera", pf)
            self.assertIn("# Firmware", pf)
            self.assertIn("# Kernel Modules", pf)
            self.assertNotIn("vendor/etc/vintf/manifest.xml", pf)

    def test_mode1_recovery_aera_pixel_vendor_boot_v4(self) -> None:
        """Verify AERA Recovery (aera-16.0) generation for split vendor_boot v4 + vendor_kernel_boot Pixel Tensor devices."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dump_zip = tmp_path / "recovery_dump_cheetah.zip"

            # Construct realistic VNDRBOOT v4 header (PAGESIZE=2048, DTB_SZ=0, BOOTCONFIG_SZ=24)
            vboot_hdr = bytearray(4096)
            vboot_hdr[0:8] = b"VNDRBOOT"
            struct.pack_into("<5I", vboot_hdr, 8, 4, 2048, 0x10000000, 0x11000000, 0)
            cmdline = b"exynos_drm.load_sequential=1 console=ttySAC0,115200 bootconfig"
            vboot_hdr[28 : 28 + len(cmdline)] = cmdline
            struct.pack_into("<I", vboot_hdr, 2076, 0x10000100)
            struct.pack_into("<2I", vboot_hdr, 2096, 2128, 0)
            struct.pack_into("<4I", vboot_hdr, 2112, 0, 0, 0, 0)

            # vendor_kernel_boot v4 carrying a first-stage CPIO (exynos-drm.ko) + DTB
            def _cpio_entry(fname: str, payload: bytes) -> bytes:
                nb = fname.encode() + b"\x00"
                hdr = (
                    "070701"
                    + f"{0:08x}{0o100644:08x}{0:08x}{0:08x}{1:08x}{0:08x}{len(payload):08x}"
                    f"{0:08x}{0:08x}{0:08x}{0:08x}{len(nb):08x}{0:08x}"
                ).encode()
                rec = hdr + nb
                rec += b"\x00" * ((4 - len(rec) % 4) % 4)
                rec += payload
                rec += b"\x00" * ((4 - len(rec) % 4) % 4)
                return rec

            vkb_cpio = _cpio_entry("lib/modules/exynos-drm.ko", b"\x7fELFdrm") + _cpio_entry("TRAILER!!!", b"")
            vkb_ram_aligned = ((len(vkb_cpio) + 2047) // 2048) * 2048
            vkb_hdr = bytearray(4096 + vkb_ram_aligned + 2048)
            vkb_hdr[0:8] = b"VNDRBOOT"
            struct.pack_into("<5I", vkb_hdr, 8, 4, 2048, 0, 0, len(vkb_cpio))
            struct.pack_into("<2I", vkb_hdr, 2096, 2128, 16)
            vkb_hdr[4096 : 4096 + len(vkb_cpio)] = vkb_cpio
            vkb_hdr[4096 + vkb_ram_aligned : 4096 + vkb_ram_aligned + 16] = b"\xd0\x0d\xfe\xed" + b"\x00" * 12

            manifest = {
                "schema_version": 1,
                "mode": "recovery",
                "device": {
                    "codename": "cheetah",
                    "vendor": "google",
                    "brand": "google",
                    "model": "Pixel 7 Pro",
                    "android_version": "17",
                    "sdk_version": "37",
                    "first_api_level": "33",
                    "arch": "arm64-v8a",
                    "platform": "gs201",
                    "kernel_version": "6.1.162-android14-11",
                    "is_gki": True,
                },
                "layout": {
                    "is_ab": True,
                    "virtual_ab": True,
                    "slot_suffix": "_a",
                    "dynamic_partitions": True,
                    "recovery_type": "vendor_boot",
                    "primary_image": "vendor_boot.img",
                    "dumped_partitions": "vendor_boot boot dtbo init_boot vendor_kernel_boot",
                },
                "modules": {"ko_mode": "smart", "copied_count": 2},
            }
            partitions = {
                "by_name_dir": "/dev/block/by-name",
                "slot_suffix": "_a",
                "is_ab": True,
                "virtual_ab": True,
                "dynamic_partitions": True,
                "partitions": {
                    "boot_a": 67108864,
                    "init_boot_a": 8388608,
                    "vendor_boot_a": 67108864,
                    "vendor_kernel_boot_a": 67108864,
                    "dtbo_a": 16777216,
                    "metadata": 67108864,
                    "super": 8531214336,
                },
                "mapper": {"system_a": 1, "vendor_a": 1, "vendor_dlkm_a": 1, "system_dlkm_a": 1},
            }
            getprop = (
                "[ro.product.vendor.device]: [cheetah]\n"
                "[ro.product.vendor.manufacturer]: [Google]\n"
                "[ro.product.cpu.abilist64]: [arm64-v8a]\n"
                "[ro.product.cpu.abilist32]: []\n"
                "[ro.board.platform]: [gs201]\n"
                "[sys.usb.controller]: [11210000.dwc3]\n"
                "[ro.build.fingerprint]: [google/cheetah/cheetah:17/CP3A/16269273:user/release-keys]\n"
            )
            display = (
                "wm_size=Physical size: 1440x3120\n"
                "wm_density=Physical density: 560\n"
                "backlight_path=/sys/class/backlight/panel0-backlight/brightness\n"
                "max_brightness=4095\n"
            )
            with zipfile.ZipFile(dump_zip, "w") as zf:
                zf.writestr("manifest.json", json.dumps(manifest))
                zf.writestr("partitions.json", json.dumps(partitions))
                zf.writestr("props/getprop.txt", getprop)
                zf.writestr("fstab/vendor__etc__fstab.gs201", "/dev/block/by-name/userdata /data f2fs noatime wait,fileencryption=::inlinecrypt_optimized\n")
                zf.writestr("system_info/display.txt", display)
                zf.writestr("system_info/input_devices.txt", 'N: Name="synaptics_tcm_touch"\nN: Name="cs40l26_input"\n')
                zf.writestr("vendor_dlkm/meta/combined_modules.dep", "syna_touch.ko: goog_touch_interface.ko\ngoog_touch_interface.ko:\nbcmdhd4389.ko: cfg80211.ko\ncfg80211.ko:\n")
                zf.writestr("vendor_dlkm/modules/syna_touch.ko", b"\x7fELFsyna")
                zf.writestr("vendor_dlkm/modules/goog_touch_interface.ko", b"\x7fELFgti")
                zf.writestr("vendor_dlkm/modules/exynos-drm.ko", b"\x7fELFdrm_dup")
                zf.writestr("vendor_dlkm/modules/cfg80211.ko", b"\x7fELFcfg")
                zf.writestr("vendor_dlkm/modules/bcmdhd4389.ko", b"\x7fELFbcm")
                zf.writestr("wifi/firmware/fw_bcmdhd.bin", b"FAKE_WIFI_FW")
                zf.writestr("images/vendor_boot.img", bytes(vboot_hdr))
                zf.writestr("images/vendor_kernel_boot.img", bytes(vkb_hdr))

            out_repo = tmp_path / "repo"
            meta_json = tmp_path / "aera_meta.json"
            subprocess.run(
                [
                    sys.executable,
                    str(GEN_DIR / "build_recovery_dt.py"),
                    "--dump",
                    str(dump_zip),
                    "--output-dir",
                    str(out_repo),
                    "--recovery-flavor",
                    "aera",
                    "--maintainer",
                    "Miustone",
                    "--meta-out",
                    str(meta_json),
                ],
                capture_output=True,
                text=True,
                check=True,
            )

            dt = out_repo / "device" / "google" / "cheetah"
            self.assertTrue((dt / "aera_cheetah.mk").is_file())
            self.assertTrue((dt / "Android.bp").is_file())
            self.assertFalse((dt / "Android.mk").exists())
            aera_mk = (dt / "aera_cheetah.mk").read_text(encoding="utf-8")
            self.assertIn("AERA_MAINTAINER := Miustone", aera_mk)
            self.assertIn("AERA_BUILD_TYPE := Beta", aera_mk)
            self.assertIn("AERA_VENDOR_BOOT_RECOVERY := 1", aera_mk)
            self.assertNotIn("AERA_SCREEN_W :=", aera_mk)
            self.assertIn("AERA_SCREEN_H := 2340", aera_mk)
            self.assertIn("AERA_STATUS_H := 141", aera_mk)
            self.assertIn("AERA_USE_AIDL_BOOT_CONTROL := 1", aera_mk)
            self.assertIn("AERA_ENABLE_WLAN := 1", aera_mk)
            self.assertTrue((dt / "recovery" / "root" / "init.recovery.usb.rc").is_file())
            usb_rc = (dt / "recovery" / "root" / "init.recovery.usb.rc").read_text(encoding="utf-8")
            self.assertIn("11210000.dwc3", usb_rc)
            self.assertIn('write /config/usb_gadget/g1/UDC ""', usb_rc)
            self.assertNotIn("\non early-init\n", usb_rc)
            hw_rc = (dt / "recovery" / "root" / "init.recovery.cheetah.rc").read_text(encoding="utf-8")
            self.assertIn("import /init.recovery.wifi.rc", hw_rc)
            self.assertIn("setprop sys.usb.configfs 1", hw_rc)
            self.assertIn("min_vrefresh 120", hw_rc)
            self.assertTrue((dt / "recovery" / "root" / "init.recovery.gs201.rc").is_file())
            wifi_rc = (dt / "recovery" / "root" / "init.recovery.wifi.rc").read_text(encoding="utf-8")
            self.assertIn("on property:twrp.modules.loaded=true", wifi_rc)
            self.assertIn("wpa_supplicant", wifi_rc)
            forge_mod_rc = (dt / "recovery" / "root" / "system" / "etc" / "init" / "init.recovery.forge_modules.rc").read_text(encoding="utf-8")
            self.assertLess(forge_mod_rc.index("cfg80211.ko"), forge_mod_rc.index("bcmdhd4389.ko"))
            self.assertTrue((dt / "recovery" / "root" / "vendor" / "etc" / "wifi" / "wpa_supplicant.conf").is_file())
            self.assertTrue((dt / "recovery" / "root" / "vendor" / "etc" / "vintf" / "manifest.xml").is_file())
            self.assertTrue((dt / "recovery" / "root" / "system" / "etc" / "vintf" / "manifest.xml").is_file())
            self.assertTrue((dt / "recovery" / "root" / "vendor" / "etc" / "vintf" / "manifest" / "manifest_gralloc_aidl2.xml").is_file())
            self.assertTrue((dt / "recovery" / "root" / "vendor" / "etc" / "vintf" / "manifest" / "mapper.pixel.xml").is_file())
            self.assertTrue((dt / "recovery" / "aera_compat" / "Android.bp").is_file())
            self.assertTrue((dt / "recovery" / "aera_compat" / "aera_a17_compat.c").is_file())
            hal_sh = (dt / "recovery" / "root" / "system" / "bin" / "aera_vendor_hal_init.sh").read_text(encoding="utf-8")
            self.assertIn("libEGL_adreno.so", hal_sh)
            self.assertIn("libGLES_mali.so", hal_sh)
            self.assertIn("libEGL_mali.so", hal_sh)
            self.assertIn("libEGL_samsung.so", hal_sh)
            self.assertIn("libEGL_POWERVR_ROGUE.so", hal_sh)
            self.assertIn("libEGL.so", hal_sh)
            self.assertIn("sgpu.ko", hal_sh)
            self.assertIn("pvrsrvkm.ko", hal_sh)
            self.assertIn("aera_vendor_hal_init.sh", hw_rc)
            self.assertIn("libaera_a17_compat.so", hw_rc)
            self.assertIn("service aera-allocator", hw_rc)
            self.assertTrue((dt / "recovery" / "root" / "vendor" / "firmware" / "fw_bcmdhd.bin").is_file())
            # Verify first-stage vendor_kernel_boot .ko (exynos-drm.ko) was deduplicated
            self.assertFalse((dt / "recovery" / "root" / "vendor" / "lib" / "modules" / "exynos-drm.ko").exists())
            dev_mk = (dt / "device.mk").read_text(encoding="utf-8")
            self.assertIn("PRODUCT_SOONG_NAMESPACES += device/google/cheetah", dev_mk)
            self.assertIn("libincfs", dev_mk)
            self.assertIn("libaera_a17_compat", dev_mk)
            self.assertIn("task_profiles.json", dev_mk)

            bc = (dt / "BoardConfig.mk").read_text(encoding="utf-8")
            self.assertIn("BOARD_KERNEL_PAGESIZE := 2048", bc)
            self.assertIn("BOARD_BOOT_HEADER_VERSION := 4", bc)
            self.assertIn("BUILD_BROKEN_PLUGIN_VALIDATION :=", bc)
            self.assertIn("TARGET_RECOVERY_PIXEL_FORMAT := RGBX_8888", bc)
            self.assertIn("TW_SUPPORT_INPUT_FF_HAPTICS := true", bc)
            self.assertIn("BOARD_INCLUDE_RECOVERY_RAMDISK_IN_VENDOR_BOOT := true", bc)
            self.assertIn("TARGET_COPY_OUT_VENDOR := vendor", bc)
            self.assertIn("AERA_EXCLUDE_DEFAULT_USB_INIT := true", bc)
            self.assertIn("TW_EXCLUDE_DEFAULT_USB_INIT := true", bc)
            self.assertIn("goog_touch_interface.ko", bc)
            self.assertIn("syna_touch.ko", bc)
            self.assertNotIn("exynos-drm.ko", bc)

            twrp_mk = (dt / "twrp_cheetah.mk").read_text(encoding="utf-8")
            self.assertIn("core_64_bit_only.mk", twrp_mk)
            self.assertIn("virtual_ab_ota/compression.mk", twrp_mk)

            flags = (dt / "recovery" / "root" / "system" / "etc" / "twrp.flags").read_text(encoding="utf-8")
            self.assertIn("/vendor_kernel_boot", flags)

    def test_zip_slip_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            evil_zip = tmp_path / "evil.zip"
            with zipfile.ZipFile(evil_zip, "w") as zf:
                zf.writestr("../escape.txt", "pwned")
            with self.assertRaises(ValueError):
                extract_dump_archive(evil_zip, tmp_path / "out")

    def test_extensionless_targz_and_lfs_html_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # Simulate curl -o /tmp/forge-dump/input_dump downloading a .tar.gz
            raw_tgz = tmp_path / "input_dump"
            _create_synthetic_rom_tgz(raw_tgz)
            extracted = extract_dump_archive(raw_tgz, tmp_path / "ext_tgz")
            self.assertTrue((extracted / "manifest.json").is_file())

            # Unfetched Git LFS pointer must raise a helpful ValueError
            lfs_ptr = tmp_path / "lfs_dump.tar.gz"
            lfs_ptr.write_text(
                "version https://git-lfs.github.com/spec/v1\n"
                "oid sha256:0000000000000000000000000000000000000000000000000000000000000000\n"
                "size 123456789\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError) as ctx:
                extract_dump_archive(lfs_ptr, tmp_path / "ext_lfs")
            self.assertIn("Git LFS", str(ctx.exception))

            # HTML error page from wrong dump_url must raise a helpful ValueError
            html_file = tmp_path / "input_dump_html"
            html_file.write_text("<!DOCTYPE html><html><body>Login</body></html>", encoding="utf-8")
            with self.assertRaises(ValueError) as ctx2:
                extract_dump_archive(html_file, tmp_path / "ext_html")
            self.assertIn("HTML", str(ctx2.exception))


if __name__ == "__main__":
    unittest.main()
