#!/sbin/sh
# ANI-DeviceTree-Forge — Shared POSIX Shell Helpers (BusyBox ash / Android mksh compatible)
# Provides: logging, device/slot/partition detection, safe dd, display probing, archiving.

# Add root-manager tool directories to PATH as fallbacks without clobbering /system/bin
for _extra_bin in /sbin /system/bin /vendor/bin /data/adb/magisk /data/adb/ksu/bin /data/adb/ap/bin; do
  if [ -d "$_extra_bin" ]; then
    case ":$PATH:" in
      *":$_extra_bin:"*) ;;
      *) PATH="$PATH:$_extra_bin" ;;
    esac
  fi
done
export PATH

# Locate a busybox binary if present (useful for tar/gzip/sha256sum/awk in minimal recoveries)
FORGE_BUSYBOX=""
for _bb in /data/adb/magisk/busybox /data/adb/ksu/bin/busybox /data/adb/ap/bin/busybox /sbin/busybox /system/xbin/busybox; do
  if [ -x "$_bb" ]; then
    FORGE_BUSYBOX="$_bb"
    break
  fi
done

forge_print() {
  if command -v ui_print >/dev/null 2>&1; then
    ui_print "$1"
  elif [ -n "$OUTFD" ] && [ -e "/proc/self/fd/$OUTFD" ]; then
    printf 'ui_print %s\nui_print\n' "$1" > "/proc/self/fd/$OUTFD" 2>/dev/null || printf '%s\n' "$1"
  else
    printf '%s\n' "$1"
  fi
}

forge_warn() {
  forge_print "  [WARN] $1"
}

forge_err() {
  forge_print "  [ERR]  $1"
}

forge_progress() {
  local frac="$1"
  local title="$2"
  if command -v aroma_progress >/dev/null 2>&1; then
    aroma_progress "$frac" "$title"
  elif [ "$BOOTMODE" != "true" ] && [ -n "$OUTFD" ] && [ -e "/proc/self/fd/$OUTFD" ]; then
    [ -n "$frac" ] && printf 'set_progress %s\n' "$frac" > "/proc/self/fd/$OUTFD" 2>/dev/null || true
    [ -n "$title" ] && printf 'ui_print @%s\nui_print\n' "$title" > "/proc/self/fd/$OUTFD" 2>/dev/null || true
  fi
  [ -n "$title" ] && forge_print ">> $title"
}

forge_read_aroma_prop() {
  local pfile="${AROMA_PROP_DIR:-${AROMA_TMP:-/tmp/aroma}}/$1"
  local key="$2"
  local def="$3"
  local val=""
  if [ -f "$pfile" ]; then
    val="$(grep -E "^${key}=" "$pfile" 2>/dev/null | head -n1 | cut -d'=' -f2- | tr -d '\r\n')"
  fi
  if [ -n "$val" ]; then
    printf '%s' "$val"
  else
    printf '%s' "$def"
  fi
}

# Read Android property with fallback to build.prop files (for recovery environments)
forge_getprop() {
  local key="$1"
  local val=""
  if command -v getprop >/dev/null 2>&1; then
    val="$(getprop "$key" 2>/dev/null | tr -d '\r\n')"
  fi
  if [ -z "$val" ]; then
    local pf
    for pf in /system/build.prop /system/system/build.prop /system_root/system/build.prop \
              /vendor/build.prop /vendor/default.prop /odm/etc/build.prop \
              /product/etc/build.prop /default.prop /prop.default; do
      if [ -f "$pf" ]; then
        val="$(grep -E "^${key}=" "$pf" 2>/dev/null | head -n1 | cut -d'=' -f2- | tr -d '\r\n')"
        [ -n "$val" ] && break
      fi
    done
  fi
  printf '%s' "$val"
}

forge_sanitize_id() {
  printf '%s' "$1" \
    | tr 'A-Z' 'a-z' \
    | tr -cs 'a-z0-9._-' '_' \
    | sed 's/^[_.-]*//; s/[_.-]*$//' \
    | cut -c1-48
}

forge_json_escape() {
  printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g' | tr '\r\n' '  '
}

# Find /dev/block/.../by-name directory
forge_find_byname_dir() {
  local d
  for d in \
    /dev/block/by-name \
    /dev/block/bootdevice/by-name \
    /dev/block/platform/*/by-name \
    /dev/block/platform/*/*/by-name; do
    if [ -d "$d" ]; then
      printf '%s' "$d"
      return 0
    fi
  done
  printf ''
  return 1
}

# Resolve a partition name (automatically trying active A/B slot suffix first)
forge_resolve_part() {
  local name="$1"
  local byname="${FORGE_BYNAME_DIR:-$(forge_find_byname_dir)}"
  local slot="${FORGE_SLOT_SUFFIX:-}"
  local cand

  if [ -n "$byname" ]; then
    if [ -n "$slot" ] && [ -e "$byname/${name}${slot}" ]; then
      printf '%s' "$byname/${name}${slot}"
      return 0
    fi
    if [ -e "$byname/$name" ]; then
      printf '%s' "$byname/$name"
      return 0
    fi
  fi

  # Fallback to mapper (logical partitions)
  for cand in \
    "/dev/block/mapper/${name}${slot}" \
    "/dev/block/mapper/${name}"; do
    if [ -n "$cand" ] && [ -e "$cand" ]; then
      printf '%s' "$cand"
      return 0
    fi
  done

  return 1
}

# Get exact byte size of a block device
forge_block_size() {
  local dev="$1"
  local sz=""
  if [ ! -e "$dev" ]; then
    printf '0'
    return 1
  fi
  if command -v blockdev >/dev/null 2>&1; then
    sz="$(blockdev --getsize64 "$dev" 2>/dev/null | tr -dc '0-9')"
  fi
  if [ -z "$sz" ] && [ -n "$FORGE_BUSYBOX" ]; then
    sz="$("$FORGE_BUSYBOX" blockdev --getsize64 "$dev" 2>/dev/null | tr -dc '0-9')"
  fi
  if [ -z "$sz" ]; then
    # Fallback via /sys/class/block/<real>/size (512-byte sectors)
    local realbase
    realbase="$(basename "$(readlink -f "$dev" 2>/dev/null || echo "$dev")")"
    if [ -f "/sys/class/block/$realbase/size" ]; then
      local sectors
      sectors="$(cat "/sys/class/block/$realbase/size" 2>/dev/null | tr -dc '0-9')"
      [ -n "$sectors" ] && sz="$(awk "BEGIN { printf \"%.0f\", $sectors * 512 }")"
    fi
  fi
  printf '%s' "${sz:-0}"
}

# Get free space in MB for a given directory
forge_free_mb() {
  local dir="$1"
  local kb=""
  kb="$(df -k "$dir" 2>/dev/null | awk 'NR==2 {print $(NF-2)}' | tr -dc '0-9')"
  if [ -z "$kb" ]; then
    kb="$(df -k "$dir" 2>/dev/null | awk 'END {print $4}' | tr -dc '0-9')"
  fi
  if [ -n "$kb" ]; then
    echo $((kb / 1024))
  else
    echo "0"
  fi
}

# Resolve writable output directory (/sdcard/ANI-DT-Forge preferred)
forge_init_output_dir() {
  local root cand
  FORGE_OUT_DIR=""
  for root in \
    /sdcard/ANI-DT-Forge \
    /storage/emulated/0/ANI-DT-Forge \
    /data/media/0/ANI-DT-Forge \
    /external_sd/ANI-DT-Forge \
    /usb-otg/ANI-DT-Forge \
    /tmp/ANI-DT-Forge; do
    case "$root" in
      /sdcard/*) [ -e /sdcard ] || continue ;;
      /storage/emulated/0/*) [ -d /storage/emulated/0 ] || continue ;;
      /data/media/0/*) [ -d /data/media/0 ] || continue ;;
      /external_sd/*) [ -d /external_sd ] || continue ;;
      /usb-otg/*) [ -d /usb-otg ] || continue ;;
    esac
    mkdir -p "$root" 2>/dev/null || continue
    cand="$root/.forge_write_test"
    if : > "$cand" 2>/dev/null; then
      rm -f "$cand" 2>/dev/null || true
      FORGE_OUT_DIR="$root"
      break
    fi
  done
  [ -n "$FORGE_OUT_DIR" ] || return 1
  FORGE_FREE_MB="$(forge_free_mb "$FORGE_OUT_DIR")"
  export FORGE_OUT_DIR FORGE_FREE_MB
  return 0
}

# Probe all device hardware, kernel, A/B slot, dynamic partition & recovery layout properties
forge_detect_device() {
  FORGE_CODENAME_RAW="$(forge_getprop ro.product.vendor.device)"
  [ -z "$FORGE_CODENAME_RAW" ] && FORGE_CODENAME_RAW="$(forge_getprop ro.product.device)"
  [ -z "$FORGE_CODENAME_RAW" ] && FORGE_CODENAME_RAW="$(forge_getprop ro.build.product)"
  [ -z "$FORGE_CODENAME_RAW" ] && FORGE_CODENAME_RAW="unknown"
  FORGE_CODENAME="$(forge_sanitize_id "$FORGE_CODENAME_RAW")"
  [ -z "$FORGE_CODENAME" ] && FORGE_CODENAME="unknown"

  FORGE_VENDOR_RAW="$(forge_getprop ro.product.vendor.manufacturer)"
  [ -z "$FORGE_VENDOR_RAW" ] && FORGE_VENDOR_RAW="$(forge_getprop ro.product.manufacturer)"
  [ -z "$FORGE_VENDOR_RAW" ] && FORGE_VENDOR_RAW="$(forge_getprop ro.product.brand)"
  [ -z "$FORGE_VENDOR_RAW" ] && FORGE_VENDOR_RAW="generic"
  FORGE_VENDOR="$(forge_sanitize_id "$FORGE_VENDOR_RAW")"
  [ -z "$FORGE_VENDOR" ] && FORGE_VENDOR="generic"

  FORGE_BRAND="$(forge_getprop ro.product.brand)"
  [ -z "$FORGE_BRAND" ] && FORGE_BRAND="$FORGE_VENDOR_RAW"
  FORGE_MODEL="$(forge_getprop ro.product.model)"
  [ -z "$FORGE_MODEL" ] && FORGE_MODEL="$FORGE_CODENAME"

  FORGE_ANDROID_VER="$(forge_getprop ro.build.version.release)"
  [ -z "$FORGE_ANDROID_VER" ] && FORGE_ANDROID_VER="unknown"
  FORGE_SDK_VER="$(forge_getprop ro.build.version.sdk)"
  [ -z "$FORGE_SDK_VER" ] && FORGE_SDK_VER="unknown"
  FORGE_FIRST_API="$(forge_getprop ro.product.first_api_level)"
  [ -z "$FORGE_FIRST_API" ] && FORGE_FIRST_API="$FORGE_SDK_VER"

  FORGE_ARCH="$(forge_getprop ro.product.cpu.abi)"
  [ -z "$FORGE_ARCH" ] && FORGE_ARCH="$(uname -m 2>/dev/null || echo unknown)"
  FORGE_PLATFORM="$(forge_getprop ro.board.platform)"
  [ -z "$FORGE_PLATFORM" ] && FORGE_PLATFORM="$(forge_getprop ro.hardware)"

  FORGE_KERNEL_VER="$(uname -r 2>/dev/null || echo unknown)"
  FORGE_IS_GKI="0"
  FORGE_GKI_LABEL="Non-GKI"
  case "$FORGE_KERNEL_VER" in
    *android12*|*android13*|*android14*|*android15*|*android16*|*android17*|*-gki*)
      FORGE_IS_GKI="1"
      FORGE_GKI_LABEL="GKI 2.0"
      ;;
    5.10.*|5.15.*|6.1.*|6.6.*|6.12.*)
      if [ -d /vendor_dlkm/lib/modules ] || [ -d /system_dlkm/lib/modules ]; then
        FORGE_IS_GKI="1"
        FORGE_GKI_LABEL="GKI"
      fi
      ;;
  esac

  # A/B & active slot detection
  FORGE_SLOT_SUFFIX="$(forge_getprop ro.boot.slot_suffix)"
  if [ -z "$FORGE_SLOT_SUFFIX" ] && [ -r /proc/cmdline ]; then
    FORGE_SLOT_SUFFIX="$(sed -n 's/.*androidboot\.slot_suffix=\([^ ]*\).*/\1/p' /proc/cmdline 2>/dev/null | head -n1)"
  fi
  FORGE_AB_UPDATE="$(forge_getprop ro.build.ab_update)"
  FORGE_VIRTUAL_AB="$(forge_getprop ro.virtual_ab.enabled)"

  if [ "$FORGE_AB_UPDATE" = "true" ] || [ -n "$FORGE_SLOT_SUFFIX" ]; then
    FORGE_IS_AB="1"
    if [ "$FORGE_VIRTUAL_AB" = "true" ]; then
      FORGE_AB_LABEL="Virtual A/B"
    else
      FORGE_AB_LABEL="A/B"
    fi
    FORGE_SLOT_LABEL="Slot ${FORGE_SLOT_SUFFIX:-_a}"
  else
    FORGE_IS_AB="0"
    FORGE_AB_LABEL="A-only"
    FORGE_SLOT_LABEL="No slots"
  fi

  FORGE_BYNAME_DIR="$(forge_find_byname_dir)"

  # Dynamic partitions detection
  FORGE_DYN_PROP="$(forge_getprop ro.boot.dynamic_partitions)"
  if [ "$FORGE_DYN_PROP" = "true" ] || [ -n "$(forge_resolve_part super 2>/dev/null)" ]; then
    FORGE_IS_DYNAMIC="1"
    FORGE_DYN_LABEL="Dynamic (super)"
  else
    FORGE_IS_DYNAMIC="0"
    FORGE_DYN_LABEL="Legacy Partitions"
  fi

  # Recovery partition layout detection
  FORGE_HAS_RECOVERY="0"
  FORGE_HAS_VENDOR_BOOT="0"
  FORGE_HAS_INIT_BOOT="0"
  FORGE_HAS_BOOT="0"
  FORGE_HAS_DTBO="0"

  [ -n "$(forge_resolve_part recovery 2>/dev/null)" ] && FORGE_HAS_RECOVERY="1"
  [ -n "$(forge_resolve_part vendor_boot 2>/dev/null)" ] && FORGE_HAS_VENDOR_BOOT="1"
  [ -n "$(forge_resolve_part init_boot 2>/dev/null)" ] && FORGE_HAS_INIT_BOOT="1"
  [ -n "$(forge_resolve_part boot 2>/dev/null)" ] && FORGE_HAS_BOOT="1"
  [ -n "$(forge_resolve_part dtbo 2>/dev/null)" ] && FORGE_HAS_DTBO="1"

  if [ "$FORGE_HAS_RECOVERY" = "1" ]; then
    FORGE_REC_TYPE="recovery"
    if [ "$FORGE_HAS_VENDOR_BOOT" = "1" ]; then
      FORGE_REC_TYPE="recovery (+ vendor_boot)"
    fi
  elif [ "$FORGE_HAS_VENDOR_BOOT" = "1" ]; then
    FORGE_REC_TYPE="vendor_boot"
  else
    FORGE_REC_TYPE="boot (recovery-as-boot)"
  fi

  # Count available vendor_dlkm / vendor kernel modules
  FORGE_KO_COUNT=0
  local _mdir
  for _mdir in /vendor_dlkm/lib/modules /vendor/lib/modules /odm_dlkm/lib/modules; do
    if [ -d "$_mdir" ]; then
      local _c
      _c="$(find "$_mdir" -type f \( -name '*.ko' -o -name '*.ko.gz' -o -name '*.ko.xz' \) 2>/dev/null | wc -l | tr -dc '0-9')"
      [ -n "$_c" ] && FORGE_KO_COUNT=$((FORGE_KO_COUNT + _c))
    fi
  done
  if [ "$FORGE_KO_COUNT" -gt 0 ]; then
    FORGE_DLKM_LABEL="${FORGE_KO_COUNT} .ko found"
  else
    FORGE_DLKM_LABEL="None / Built-in"
  fi

  export FORGE_CODENAME FORGE_CODENAME_RAW FORGE_VENDOR FORGE_VENDOR_RAW \
         FORGE_BRAND FORGE_MODEL FORGE_ANDROID_VER FORGE_SDK_VER FORGE_FIRST_API \
         FORGE_ARCH FORGE_PLATFORM FORGE_KERNEL_VER FORGE_IS_GKI FORGE_GKI_LABEL \
         FORGE_SLOT_SUFFIX FORGE_IS_AB FORGE_AB_LABEL FORGE_SLOT_LABEL \
         FORGE_VIRTUAL_AB FORGE_BYNAME_DIR FORGE_IS_DYNAMIC FORGE_DYN_LABEL \
         FORGE_HAS_RECOVERY FORGE_HAS_VENDOR_BOOT FORGE_HAS_INIT_BOOT FORGE_HAS_BOOT \
         FORGE_HAS_DTBO FORGE_REC_TYPE FORGE_KO_COUNT FORGE_DLKM_LABEL
}

# Safe raw partition dump with space guard & size limit (max 256 MB per boot/rec partition)
forge_dd_partition() {
  local logical_name="$1"
  local out_file="$2"
  local max_mb="${3:-256}"
  local dev sz sz_mb free_mb

  dev="$(forge_resolve_part "$logical_name" 2>/dev/null)"
  if [ -z "$dev" ] || [ ! -e "$dev" ]; then
    return 1
  fi

  sz="$(forge_block_size "$dev")"
  sz_mb=$((sz / 1048576))
  if [ "$sz_mb" -gt "$max_mb" ]; then
    forge_warn "Skipping '$logical_name' ($sz_mb MB exceeds safety cap of $max_mb MB)."
    return 2
  fi

  free_mb="$(forge_free_mb "$(dirname "$out_file")")"
  if [ "$free_mb" -gt 0 ] && [ "$free_mb" -lt $((sz_mb + 64)) ]; then
    forge_warn "Low free space ($free_mb MB) for '$logical_name' ($sz_mb MB); skipping."
    return 3
  fi

  forge_print "  - Dumping $logical_name (${sz_mb} MB) from $dev..."
  if dd if="$dev" of="$out_file" bs=4194304 2>/dev/null || dd if="$dev" of="$out_file" bs=1048576 2>/dev/null; then
    return 0
  fi
  rm -f "$out_file" 2>/dev/null || true
  forge_warn "Failed to read $dev (permission or I/O error)."
  return 4
}

# Collect display geometry, density & backlight sysfs info
forge_collect_display_info() {
  local out_file="$1"
  {
    printf '# Display & Backlight Probe\n'
    if command -v wm >/dev/null 2>&1; then
      printf 'wm_size=%s\n' "$(wm size 2>/dev/null | tr '\n' ';' | sed 's/;$//')"
      printf 'wm_density=%s\n' "$(wm density 2>/dev/null | tr '\n' ';' | sed 's/;$//')"
    fi
    if [ -r /sys/class/graphics/fb0/virtual_size ]; then
      printf 'fb0_virtual_size=%s\n' "$(cat /sys/class/graphics/fb0/virtual_size 2>/dev/null)"
    fi
    if [ -r /sys/class/graphics/fb0/modes ]; then
      printf 'fb0_modes=%s\n' "$(head -n1 /sys/class/graphics/fb0/modes 2>/dev/null)"
    fi
    local drm_mode
    for drm_mode in /sys/class/drm/card*/modes /sys/class/drm/card*-*/modes; do
      if [ -r "$drm_mode" ]; then
        local first_m
        first_m="$(head -n1 "$drm_mode" 2>/dev/null)"
        if [ -n "$first_m" ]; then
          printf 'drm_mode=%s\n' "$first_m"
          break
        fi
      fi
    done
    local bl
    for bl in /sys/class/backlight/*/brightness /sys/class/leds/lcd-backlight/brightness; do
      if [ -e "$bl" ]; then
        printf 'backlight_path=%s\n' "$bl"
        local bdir
        bdir="$(dirname "$bl")"
        [ -r "$bdir/max_brightness" ] && printf 'max_brightness=%s\n' "$(cat "$bdir/max_brightness" 2>/dev/null)"
        break
      fi
    done
  } > "$out_file" 2>/dev/null
}

# Collect full block partition table sizes (partitions.json + lpdump.txt)
forge_collect_partition_table() {
  local out_json="$1"
  local out_lp="$2"

  if command -v lpdump >/dev/null 2>&1; then
    lpdump > "$out_lp" 2>&1 || true
  fi

  local first=1 p pbase psize
  {
    printf '{\n'
    printf '  "by_name_dir": "%s",\n' "$(forge_json_escape "$FORGE_BYNAME_DIR")"
    printf '  "slot_suffix": "%s",\n' "$(forge_json_escape "$FORGE_SLOT_SUFFIX")"
    printf '  "is_ab": %s,\n' "$([ "$FORGE_IS_AB" = "1" ] && echo true || echo false)"
    printf '  "virtual_ab": %s,\n' "$([ "$FORGE_VIRTUAL_AB" = "true" ] && echo true || echo false)"
    printf '  "dynamic_partitions": %s,\n' "$([ "$FORGE_IS_DYNAMIC" = "1" ] && echo true || echo false)"
    printf '  "partitions": {\n'
    if [ -n "$FORGE_BYNAME_DIR" ] && [ -d "$FORGE_BYNAME_DIR" ]; then
      for p in "$FORGE_BYNAME_DIR"/*; do
        [ -e "$p" ] || continue
        pbase="$(basename "$p")"
        psize="$(forge_block_size "$p")"
        if [ "$first" -eq 1 ]; then
          first=0
        else
          printf ',\n'
        fi
        printf '    "%s": %s' "$(forge_json_escape "$pbase")" "${psize:-0}"
      done
    fi
    printf '\n  },\n'
    printf '  "mapper": {\n'
    first=1
    if [ -d /dev/block/mapper ]; then
      for p in /dev/block/mapper/*; do
        [ -e "$p" ] || continue
        pbase="$(basename "$p")"
        [ "$pbase" = "control" ] && continue
        psize="$(forge_block_size "$p")"
        if [ "$first" -eq 1 ]; then
          first=0
        else
          printf ',\n'
        fi
        printf '    "%s": %s' "$(forge_json_escape "$pbase")" "${psize:-0}"
      done
    fi
    printf '\n  }\n'
    printf '}\n'
  } > "$out_json"
}

# Generate SHA-256 checksums for all files inside a staging directory
forge_write_checksums() {
  local stage_dir="$1"
  local sha_cmd=""
  if command -v sha256sum >/dev/null 2>&1; then
    sha_cmd="sha256sum"
  elif [ -n "$FORGE_BUSYBOX" ]; then
    sha_cmd="$FORGE_BUSYBOX sha256sum"
  fi
  [ -n "$sha_cmd" ] || return 0
  (
    cd "$stage_dir" || exit 0
    find . -type f ! -name 'checksums.sha256' | sort | while IFS= read -r f; do
      $sha_cmd "$f" 2>/dev/null
    done > checksums.sha256
  )
}

# Package a staging directory into a .zip (preferred) or .tar.gz fallback if zip/7z unavailable.
# Echoes the final created archive path on stdout.
forge_package_dir() {
  local stage_dir="$1"
  local base_no_ext="$2"
  local out_zip="${base_no_ext}.zip"
  local out_tgz="${base_no_ext}.tar.gz"

  rm -f "$out_zip" "$out_tgz" 2>/dev/null || true

  if command -v zip >/dev/null 2>&1; then
    if (cd "$stage_dir" && zip -rq "$out_zip" . >/dev/null 2>&1); then
      printf '%s' "$out_zip"
      return 0
    fi
  fi

  if command -v 7za >/dev/null 2>&1; then
    if (cd "$stage_dir" && 7za a -tzip -mx=5 "$out_zip" . >/dev/null 2>&1); then
      printf '%s' "$out_zip"
      return 0
    fi
  elif command -v 7z >/dev/null 2>&1; then
    if (cd "$stage_dir" && 7z a -tzip -mx=5 "$out_zip" . >/dev/null 2>&1); then
      printf '%s' "$out_zip"
      return 0
    fi
  fi

  # Universal fallback: BusyBox / ToyBox tar + gzip (supported natively by generator/*.py!)
  if [ -n "$FORGE_BUSYBOX" ]; then
    if (cd "$stage_dir" && "$FORGE_BUSYBOX" tar -czf "$out_tgz" . 2>/dev/null); then
      printf '%s' "$out_tgz"
      return 0
    fi
  fi

  if command -v tar >/dev/null 2>&1; then
    if (cd "$stage_dir" && tar -czf "$out_tgz" . 2>/dev/null); then
      printf '%s' "$out_tgz"
      return 0
    fi
  fi

  return 1
}
