#!/sbin/sh
# ANI-DeviceTree-Forge — Mode 2: Custom ROM Bringup Metadata Dumper (~15-50 MB)
# Collects NO full 8 GB system/vendor partitions — only clean bringup metadata:
#   - All *.prop files (/system, /vendor, /odm, /product, /system_ext, *_dlkm) + getprop
#   - VINTF manifests & compatibility matrices + lshal / service list (AIDL & HIDL HALs)
#   - init.*.rc, fstab.*, audio/media XMLs, hardware permissions, overlay inventory
#   - Partition sizes (lpdump + blockdev) & vendor SELinux contexts/policies
#   - Automated scan of /vendor & /odm for categorized proprietary-files.txt
#   - Optional SEPARATE local PC blob archive: local_blobs_<codename>.tar (never upload to GitHub!)
# Output: /sdcard/ANI-DT-Forge/rom_dump_<codename>.zip (or .tar.gz fallback)

_forge_copy_dir_filtered() {
  local src="$1"
  local dst="$2"
  local pattern="$3"
  [ -d "$src" ] || return 0
  mkdir -p "$dst"
  find "$src" -maxdepth 3 -type f -name "$pattern" 2>/dev/null | while IFS= read -r f; do
    local rel
    rel="${f#"$src"/}"
    mkdir -p "$dst/$(dirname "$rel")" 2>/dev/null || true
    cp -f "$f" "$dst/$rel" 2>/dev/null || true
  done
}

_forge_scan_vendor_blobs() {
  local out_tsv="$1"
  : > "$out_tsv"

  local part root sub
  for part in vendor odm vendor_dlkm; do
    root="/$part"
    [ -d "$root" ] || continue
    for sub in bin lib lib64 etc firmware overlay rfs; do
      [ -d "$root/$sub" ] || continue
      find "$root/$sub" -maxdepth 6 \( -type f -o -type l \) 2>/dev/null | sort | while IFS= read -r f; do
        local rel sz ftype
        rel="${f#/}"
        if [ -L "$f" ]; then
          ftype="L"
          sz="0"
        else
          ftype="F"
          sz="$(ls -l "$f" 2>/dev/null | awk '{print $5}' | tr -dc '0-9')"
        fi
        printf '%s\t%s\t%s\n' "$rel" "${sz:-0}" "$ftype" >> "$out_tsv"
      done
    done
  done
}

_forge_backup_local_blobs() {
  local out_tar="$FORGE_OUT_DIR/local_blobs_${FORGE_CODENAME}.tar"
  local free_mb
  free_mb="$(forge_free_mb "$FORGE_OUT_DIR")"

  forge_print "- Optional Local Blobs Backup requested (free space: ${free_mb} MB)..."
  if [ "$free_mb" -gt 0 ] && [ "$free_mb" -lt 1500 ]; then
    forge_warn "Less than 1500 MB free ($free_mb MB). Skipping local_blobs backup to avoid filling storage."
    return 1
  fi

  local targets=""
  [ -d /vendor ] && targets="$targets vendor"
  [ -d /odm ] && targets="$targets odm"
  [ -d /vendor_dlkm ] && targets="$targets vendor_dlkm"

  if [ -z "$targets" ]; then
    forge_warn "No /vendor or /odm directories readable for local blob backup."
    return 1
  fi

  rm -f "$out_tar" 2>/dev/null || true
  forge_print "  - Archiving $targets to $out_tar (keep on PC — DO NOT upload to GitHub!)..."

  if [ -n "$FORGE_BUSYBOX" ]; then
    (cd / && "$FORGE_BUSYBOX" tar -cf "$out_tar" $targets 2>/dev/null) || true
  elif command -v tar >/dev/null 2>&1; then
    (cd / && tar -cf "$out_tar" $targets 2>/dev/null) || true
  fi

  if [ -f "$out_tar" ] && [ -s "$out_tar" ]; then
    LOCAL_BLOBS_ARCHIVE="$out_tar"
    export LOCAL_BLOBS_ARCHIVE
    local sz_mb
    sz_mb="$(ls -l "$out_tar" 2>/dev/null | awk '{printf "%.1f", $5/1048576}')"
    forge_print "  - Saved local vendor blobs: $out_tar (${sz_mb:-?} MB)"
    return 0
  fi

  rm -f "$out_tar" 2>/dev/null || true
  forge_warn "Local vendor blob archive could not be created (read permissions or storage limit)."
  return 1
}

forge_run_rom_dump() {
  local stage="${TMPDIR:-/dev/tmp}/forge_rom_${FORGE_CODENAME}"
  rm -rf "$stage"
  mkdir -p \
    "$stage/props" \
    "$stage/vintf" \
    "$stage/init" \
    "$stage/fstab" \
    "$stage/configs/audio" \
    "$stage/configs/media" \
    "$stage/configs/permissions" \
    "$stage/selinux" \
    "$stage/system_info"

  # 1. All *.prop files + live getprop
  forge_progress 0.20 "Collecting partition *.prop files & getprop..."
  if command -v getprop >/dev/null 2>&1; then
    getprop > "$stage/props/getprop.txt" 2>/dev/null || true
  fi

  local pf safe_pf
  for pf in \
    /system/build.prop /system/system/build.prop /system_root/system/build.prop \
    /vendor/build.prop /vendor/default.prop /vendor/etc/build.prop /vendor/odm/etc/build.prop \
    /odm/etc/build.prop /odm/build.prop \
    /product/etc/build.prop /product/build.prop \
    /system_ext/etc/build.prop /system_ext/build.prop \
    /vendor_dlkm/etc/build.prop /system_dlkm/etc/build.prop \
    /default.prop /prop.default; do
    if [ -f "$pf" ]; then
      safe_pf="$(printf '%s' "$pf" | sed 's#^/##; s#/#__#g')"
      cp -f "$pf" "$stage/props/$safe_pf" 2>/dev/null || true
    fi
  done

  # 2. VINTF manifests, compatibility matrices & live HALs (lshal / service list)
  forge_progress 0.35 "Collecting VINTF manifests & live AIDL/HIDL HALs..."
  _forge_copy_dir_filtered /vendor/etc/vintf "$stage/vintf/vendor" "*.xml"
  _forge_copy_dir_filtered /odm/etc/vintf "$stage/vintf/odm" "*.xml"
  _forge_copy_dir_filtered /system/etc/vintf "$stage/vintf/system" "*.xml"
  _forge_copy_dir_filtered /system_ext/etc/vintf "$stage/vintf/system_ext" "*.xml"
  _forge_copy_dir_filtered /product/etc/vintf "$stage/vintf/product" "*.xml"

  if command -v lshal >/dev/null 2>&1; then
    lshal --neat > "$stage/vintf/lshal_neat.txt" 2>/dev/null || true
    lshal -itp > "$stage/vintf/lshal_full.txt" 2>/dev/null || true
  fi
  if command -v service >/dev/null 2>&1; then
    service list > "$stage/vintf/service_list.txt" 2>/dev/null || true
  fi
  if command -v dumpsys >/dev/null 2>&1; then
    dumpsys -l > "$stage/vintf/dumpsys_services.txt" 2>/dev/null || true
  fi

  # 3. init.*.rc & fstab.*
  forge_progress 0.48 "Collecting init.*.rc & fstab.* configurations..."
  _forge_copy_dir_filtered /vendor/etc/init "$stage/init/vendor" "*.rc"
  _forge_copy_dir_filtered /odm/etc/init "$stage/init/odm" "*.rc"

  local fs
  for fs in /vendor/etc/fstab.* /odm/etc/fstab.* /system/etc/fstab.* /first_stage_ramdisk/fstab.*; do
    if [ -f "$fs" ]; then
      safe_pf="$(printf '%s' "$fs" | sed 's#^/##; s#/#__#g')"
      cp -f "$fs" "$stage/fstab/$safe_pf" 2>/dev/null || true
    fi
  done

  # 4. Audio, Media, Permissions & Overlay metadata
  if [ "${DUMP_OVERLAYS:-1}" = "1" ]; then
    forge_progress 0.58 "Collecting audio/media XMLs, permissions & overlay list..."
    local cfg
    for cfg in \
      /vendor/etc/audio*.xml /vendor/etc/audio*.conf \
      /vendor/etc/mixer_paths*.xml /vendor/etc/sound_trigger*.xml \
      /vendor/etc/audio/audio*.xml /vendor/etc/audio/mixer_paths*.xml; do
      [ -f "$cfg" ] && cp -f "$cfg" "$stage/configs/audio/$(basename "$cfg")" 2>/dev/null || true
    done

    for cfg in \
      /vendor/etc/media_codecs*.xml /vendor/etc/media_profiles*.xml \
      /vendor/etc/media_profiles*.xsd /vendor/etc/seccomp_policy/*; do
      [ -f "$cfg" ] && cp -f "$cfg" "$stage/configs/media/$(basename "$cfg")" 2>/dev/null || true
    done

    _forge_copy_dir_filtered /vendor/etc/permissions "$stage/configs/permissions/vendor" "*.xml"
    _forge_copy_dir_filtered /odm/etc/permissions "$stage/configs/permissions/odm" "*.xml"

    if command -v cmd >/dev/null 2>&1; then
      cmd overlay list > "$stage/system_info/overlays.txt" 2>/dev/null || true
    fi
    find /vendor/overlay /product/overlay /odm/overlay /system_ext/overlay -maxdepth 2 -name '*.apk' 2>/dev/null \
      | sort > "$stage/system_info/overlay_apks.txt" || true
  fi

  # 5. SELinux contexts & vendor policies
  if [ "${DUMP_SELINUX:-1}" = "1" ]; then
    forge_progress 0.68 "Collecting vendor SELinux contexts & policies..."
    local se
    for se in \
      /vendor/etc/selinux/vendor_file_contexts \
      /vendor/etc/selinux/vendor_hwservice_contexts \
      /vendor/etc/selinux/vendor_property_contexts \
      /vendor/etc/selinux/vendor_service_contexts \
      /vendor/etc/selinux/vendor_seapp_contexts \
      /vendor/etc/selinux/vendor_mac_permissions.xml \
      /vendor/etc/selinux/plat_pub_versioned.cil \
      /vendor/etc/selinux/vendor_sepolicy.cil \
      /odm/etc/selinux/odm_file_contexts \
      /odm/etc/selinux/odm_property_contexts; do
      if [ -f "$se" ]; then
        safe_pf="$(printf '%s' "$se" | sed 's#^/##; s#/#__#g')"
        cp -f "$se" "$stage/selinux/$safe_pf" 2>/dev/null || true
      fi
    done
  fi

  # 6. Partition sizes, display, mounts, cmdline, kernel modules list
  [ -r /proc/mounts ] && cp -f /proc/mounts "$stage/system_info/proc_mounts.txt" 2>/dev/null || true
  [ -r /proc/cmdline ] && cp -f /proc/cmdline "$stage/system_info/proc_cmdline.txt" 2>/dev/null || true
  [ -r /proc/version ] && cp -f /proc/version "$stage/system_info/proc_version.txt" 2>/dev/null || true
  [ -r /proc/modules ] && cp -f /proc/modules "$stage/system_info/proc_modules.txt" 2>/dev/null || true
  uname -a > "$stage/system_info/uname.txt" 2>/dev/null || true
  forge_collect_display_info "$stage/system_info/display.txt"
  forge_collect_partition_table "$stage/partitions.json" "$stage/system_info/lpdump.txt"

  # 7. Automated Vendor/ODM blob scan for proprietary-files.txt
  local blob_count=0
  if [ "${SCAN_VENDOR:-1}" = "1" ]; then
    forge_progress 0.78 "Scanning /vendor & /odm for proprietary-files.txt inventory..."
    _forge_scan_vendor_blobs "$stage/vendor_inventory.tsv"
    blob_count="$(wc -l < "$stage/vendor_inventory.tsv" 2>/dev/null | tr -dc '0-9')"
    forge_print "- Indexed ${blob_count:-0} vendor/odm files for proprietary-files.txt."
  fi

  # Write manifest.json
  local ts_utc
  ts_utc="$(date -u '+%Y-%m-%dT%H:%M:%SZ' 2>/dev/null || echo 'unknown')"
  cat > "$stage/manifest.json" <<EOF
{
  "schema_version": 1,
  "mode": "rom_meta",
  "timestamp_utc": "$(forge_json_escape "$ts_utc")",
  "device": {
    "codename": "$(forge_json_escape "$FORGE_CODENAME")",
    "codename_raw": "$(forge_json_escape "$FORGE_CODENAME_RAW")",
    "vendor": "$(forge_json_escape "$FORGE_VENDOR")",
    "brand": "$(forge_json_escape "$FORGE_BRAND")",
    "model": "$(forge_json_escape "$FORGE_MODEL")",
    "android_version": "$(forge_json_escape "$FORGE_ANDROID_VER")",
    "sdk_version": "$(forge_json_escape "$FORGE_SDK_VER")",
    "first_api_level": "$(forge_json_escape "$FORGE_FIRST_API")",
    "arch": "$(forge_json_escape "$FORGE_ARCH")",
    "platform": "$(forge_json_escape "$FORGE_PLATFORM")",
    "kernel_version": "$(forge_json_escape "$FORGE_KERNEL_VER")",
    "is_gki": $([ "$FORGE_IS_GKI" = "1" ] && echo true || echo false)
  },
  "layout": {
    "is_ab": $([ "$FORGE_IS_AB" = "1" ] && echo true || echo false),
    "virtual_ab": $([ "$FORGE_VIRTUAL_AB" = "true" ] && echo true || echo false),
    "slot_suffix": "$(forge_json_escape "$FORGE_SLOT_SUFFIX")",
    "dynamic_partitions": $([ "$FORGE_IS_DYNAMIC" = "1" ] && echo true || echo false),
    "recovery_type": "$(forge_json_escape "$FORGE_REC_TYPE")"
  },
  "rom_meta": {
    "scan_vendor": $([ "${SCAN_VENDOR:-1}" = "1" ] && echo true || echo false),
    "dump_selinux": $([ "${DUMP_SELINUX:-1}" = "1" ] && echo true || echo false),
    "dump_overlays": $([ "${DUMP_OVERLAYS:-1}" = "1" ] && echo true || echo false),
    "vendor_inventory_count": ${blob_count:-0}
  }
}
EOF

  forge_progress 0.86 "Computing checksums & packaging rom_dump_${FORGE_CODENAME}..."
  forge_write_checksums "$stage"

  local out_base="$FORGE_OUT_DIR/rom_dump_${FORGE_CODENAME}"
  ROM_ARCHIVE="$(forge_package_dir "$stage" "$out_base")"
  local pkg_rc=$?

  rm -rf "$stage" 2>/dev/null || true

  if [ "$pkg_rc" -ne 0 ] || [ -z "$ROM_ARCHIVE" ] || [ ! -f "$ROM_ARCHIVE" ]; then
    forge_err "Failed to create Custom ROM metadata dump archive."
    return 1
  fi

  local size_mb
  size_mb="$(ls -l "$ROM_ARCHIVE" 2>/dev/null | awk '{printf "%.1f", $5/1048576}')"
  forge_print "- Created ROM Metadata Dump: $ROM_ARCHIVE (${size_mb:-?} MB)"
  export ROM_ARCHIVE

  # 8. Optional separate local PC vendor blobs archive (NEVER uploaded to GitHub)
  if [ "${LOCAL_BLOBS:-0}" = "1" ]; then
    forge_progress 0.92 "Creating separate local PC vendor blobs backup..."
    _forge_backup_local_blobs || true
  fi

  return 0
}
