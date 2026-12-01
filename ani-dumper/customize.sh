#!/sbin/sh
# ANI-DeviceTree-Forge — Unified BOOTMODE=0 (Recovery) & BOOTMODE=1 (Magisk/KSU/APatch) Runner
#
# Execution Flow:
#   - BOOTMODE=1 (Magisk / KernelSU / APatch):
#       Calls aroma_run_config_if_needed -> launches ANI's native Volume Key Selector
#       directly from META-INF/com/google/android/aroma-config, then runs the chosen
#       modular shell dumper(s) and marks this one-shot stub for auto-removal on reboot.
#   - BOOTMODE=0 (Custom Recovery):
#       AROMA-Next Touch GUI (or EXIT 77 VolKey fallback) has already populated $AROMA_TMP/*.prop.
#       This script runs the chosen modular shell dumper(s) and streams live progress to ANI.

SKIPUNZIP=0

# Locate and load ANI helper library (aroma-mod-lib.sh)
MODLIB_PATH=""
for cand in \
  "$MODPATH/META-INF/com/google/android/aroma-mod-lib.sh" \
  "$TMPDIR/META-INF/com/google/android/aroma-mod-lib.sh"; do
  if [ -f "$cand" ]; then
    MODLIB_PATH="$cand"
    break
  fi
done
if [ -z "$MODLIB_PATH" ] && [ -n "$ZIPFILE" ]; then
  unzip -o "$ZIPFILE" "META-INF/com/google/android/aroma-mod-lib.sh" -d "${TMPDIR:-/dev/tmp}" >/dev/null 2>&1
  MODLIB_PATH="${TMPDIR:-/dev/tmp}/META-INF/com/google/android/aroma-mod-lib.sh"
fi
[ -f "$MODLIB_PATH" ] && . "$MODLIB_PATH"

# In BOOTMODE=1 (Magisk / KernelSU / APatch), launch native ANI Volume Key Selector
if command -v aroma_run_config_if_needed >/dev/null 2>&1; then
  aroma_run_config_if_needed
  VK_RC=$?
  if [ "$VK_RC" -ne 0 ] && [ "$AROMA_DONE" != "1" ]; then
    ui_print "! ANI wizard aborted or exited with code $VK_RC."
    abort "Dump cancelled by user."
  fi
fi

AROMA_PROP_DIR="${AROMA_TMP:-/tmp/aroma}"

# Ensure modular scripts exist in $SCRIPTS_DIR
SCRIPTS_DIR=""
for sc in "$MODPATH/scripts" "$TMPDIR/scripts"; do
  if [ -f "$sc/common.sh" ]; then
    SCRIPTS_DIR="$sc"
    break
  fi
done
if [ -z "$SCRIPTS_DIR" ] && [ -n "$ZIPFILE" ]; then
  SCRIPTS_DIR="${TMPDIR:-/dev/tmp}/forge-scripts"
  mkdir -p "$SCRIPTS_DIR"
  unzip -o "$ZIPFILE" "scripts/*" -d "${TMPDIR:-/dev/tmp}/forge-unzip" >/dev/null 2>&1
  if [ -d "${TMPDIR:-/dev/tmp}/forge-unzip/scripts" ]; then
    SCRIPTS_DIR="${TMPDIR:-/dev/tmp}/forge-unzip/scripts"
  fi
fi

if [ ! -f "$SCRIPTS_DIR/common.sh" ]; then
  abort "Missing scripts/common.sh in package."
fi

. "$SCRIPTS_DIR/common.sh"

# Read user selections written by aroma-config (identical for Touch GUI and VolKey!)
FORGE_MODE="$(forge_read_aroma_prop "mode.prop" "selected" "1")"
KO_MODE="$(forge_read_aroma_prop "rec_opts.prop" "ko_mode" "smart")"
INCLUDE_BOOT="$(forge_read_aroma_prop "rec_opts.prop" "include_boot" "1")"
INCLUDE_DTBO="$(forge_read_aroma_prop "rec_opts.prop" "include_dtbo" "1")"
INCLUDE_VBMETA="$(forge_read_aroma_prop "rec_opts.prop" "include_vbmeta" "0")"

SCAN_VENDOR="$(forge_read_aroma_prop "rom_opts.prop" "scan_vendor" "1")"
DUMP_SELINUX="$(forge_read_aroma_prop "rom_opts.prop" "dump_selinux" "1")"
DUMP_OVERLAYS="$(forge_read_aroma_prop "rom_opts.prop" "dump_overlays" "1")"
LOCAL_BLOBS="$(forge_read_aroma_prop "rom_opts.prop" "local_blobs" "0")"

export FORGE_MODE KO_MODE INCLUDE_BOOT INCLUDE_DTBO INCLUDE_VBMETA
export SCAN_VENDOR DUMP_SELINUX DUMP_OVERLAYS LOCAL_BLOBS
export AROMA_PROP_DIR SCRIPTS_DIR

forge_print "========================================"
forge_print "  ANI-DeviceTree-Forge v1.0.0"
forge_print "========================================"
forge_detect_device
forge_init_output_dir || abort "No writable storage directory found for dump output."

forge_print "- Device   : $FORGE_BRAND $FORGE_MODEL ($FORGE_CODENAME)"
forge_print "- Android  : $FORGE_ANDROID_VER (API $FORGE_SDK_VER) | Arch: $FORGE_ARCH"
forge_print "- Kernel   : $FORGE_KERNEL_VER ($FORGE_GKI_LABEL)"
forge_print "- Layout   : $FORGE_AB_LABEL ($FORGE_SLOT_LABEL) | $FORGE_DYN_LABEL"
forge_print "- Recovery : $FORGE_REC_TYPE"
forge_print "- Output   : $FORGE_OUT_DIR"

RUN_RC=0
REC_ARCHIVE=""
ROM_ARCHIVE=""
LOCAL_BLOBS_ARCHIVE=""

case "$FORGE_MODE" in
  1)
    forge_progress 0.10 "Running Mode 1: Recovery Device Tree Dump..."
    . "$SCRIPTS_DIR/dump_recovery.sh"
    forge_run_recovery_dump || RUN_RC=$?
    ;;
  2)
    forge_progress 0.10 "Running Mode 2: Custom ROM Bringup Dump..."
    . "$SCRIPTS_DIR/dump_rom_meta.sh"
    forge_run_rom_dump || RUN_RC=$?
    ;;
  3)
    forge_progress 0.08 "Running Dual Mode (1/2): Recovery Dump..."
    . "$SCRIPTS_DIR/dump_recovery.sh"
    forge_run_recovery_dump || RUN_RC=$?
    if [ "$RUN_RC" -eq 0 ]; then
      forge_progress 0.55 "Running Dual Mode (2/2): Custom ROM Dump..."
      . "$SCRIPTS_DIR/dump_rom_meta.sh"
      forge_run_rom_dump || RUN_RC=$?
    fi
    ;;
  *)
    forge_warn "Unknown mode '$FORGE_MODE'; defaulting to Mode 1 (Recovery Dump)."
    . "$SCRIPTS_DIR/dump_recovery.sh"
    forge_run_recovery_dump || RUN_RC=$?
    ;;
esac

forge_progress 0.96 "Finalizing dump & cleaning temporary files..."

# In BOOTMODE=1 (Magisk / KernelSU / APatch), leave zero persistent system changes
# and schedule clean auto-removal of the empty dumper stub on next reboot.
if [ "$ANI_STANDALONE_RECOVERY" != "1" ] && [ -n "$MODPATH" ] && [ -d "$MODPATH" ]; then
  rm -rf "$MODPATH/META-INF" "$MODPATH/scripts" 2>/dev/null || true
  touch "$MODPATH/disable" 2>/dev/null || true
  touch "$MODPATH/remove" 2>/dev/null || true
  forge_print "- One-shot dumper stub marked for clean auto-removal on reboot."
  forge_print "- No system/boot partitions were modified."
fi

forge_print "========================================"
if [ "$RUN_RC" -eq 0 ]; then
  forge_progress 1.00 "ANI-DeviceTree-Forge Complete!"
  [ -n "$REC_ARCHIVE" ] && forge_print "  [OK] Recovery Dump : $REC_ARCHIVE"
  [ -n "$ROM_ARCHIVE" ] && forge_print "  [OK] ROM Meta Dump : $ROM_ARCHIVE"
  [ -n "$LOCAL_BLOBS_ARCHIVE" ] && forge_print "  [PC] Local Blobs   : $LOCAL_BLOBS_ARCHIVE (DO NOT upload to GitHub!)"
  forge_print "========================================"
else
  forge_print "  [!] Completed with warnings/errors (code $RUN_RC)"
  forge_print "========================================"
  abort "ANI-DeviceTree-Forge encountered an error (code $RUN_RC). Check logs in $FORGE_OUT_DIR."
fi
