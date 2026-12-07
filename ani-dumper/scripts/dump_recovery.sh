#!/sbin/sh
# ANI-DeviceTree-Forge — Mode 1: Recovery Device Tree Dumper (~40-120 MB)
# Collects:
#   - Raw active-slot boot/recovery/vendor_boot/dtbo/init_boot/vbmeta images
#   - Live getprop, build.props, real /vendor/etc/fstab.*, mounts, partitions, lpdump
#   - Display resolution/density/backlight & /proc/bus/input/devices
#   - Modern GKI (Android 13-16+) loaded touch & display .ko modules + modules.dep closure
# Output: /sdcard/ANI-DT-Forge/recovery_dump_<codename>.zip (or .tar.gz fallback)

# Collect GKI / vendor_dlkm kernel modules (.ko) + dependency metadata
_forge_collect_gki_modules() {
  local dst_root="$1"
  local mode="${KO_MODE:-smart}"
  local mod_dst="$dst_root/vendor_dlkm"
  local meta_dst="$mod_dst/meta"
  local ko_dst="$mod_dst/modules"
  local copied=0

  [ "$mode" = "none" ] && {
    forge_print "- Skipping kernel modules (.ko) per user selection."
    FORGE_COPIED_KO_COUNT=0
    return 0
  }

  mkdir -p "$meta_dst" "$ko_dst"

  # 1. Capture live loaded module list
  if command -v lsmod >/dev/null 2>&1; then
    lsmod > "$meta_dst/lsmod.txt" 2>/dev/null || true
  fi
  [ -r /proc/modules ] && cp -f /proc/modules "$meta_dst/proc_modules.txt" 2>/dev/null || true

  # 2. Discover module directories: put system_dlkm FIRST so GKI-signed modules
  # (~Module signature appended~, required by CONFIG_MODULE_SIG_PROTECT=y on Android 13-17+)
  # take precedence over unsigned copies in vendor_dlkm (e.g. rfkill.ko, libarc4.ko).
  local mdirs="" d
  for d in /system_dlkm/lib/modules /vendor_dlkm/lib/modules /vendor/lib/modules /odm_dlkm/lib/modules; do
    if [ -d "$d" ]; then
      mdirs="$mdirs $d"
    fi
  done

  if [ -z "$mdirs" ]; then
    forge_print "- No vendor_dlkm / vendor/lib/modules directory found (built-in drivers)."
    FORGE_COPIED_KO_COUNT=0
    return 0
  fi

  # 3. Copy modules.dep / modules.load* / modules.alias / modules.softdep metadata
  local mf idx=0
  for d in $mdirs; do
    idx=$((idx + 1))
    find "$d" -maxdepth 3 -type f \( \
      -name 'modules.dep' -o \
      -name 'modules.load' -o \
      -name 'modules.load.recovery' -o \
      -name 'modules.load.normal' -o \
      -name 'modules.alias' -o \
      -name 'modules.softdep' \
    \) 2>/dev/null | while IFS= read -r mf; do
      local rel
      rel="$(printf '%s' "$mf" | sed 's#^/##; s#/#__#g')"
      cp -f "$mf" "$meta_dst/$rel" 2>/dev/null || true
    done
  done

  # Build a unified index of all available .ko files: "<norm_name>\t<abs_path>"
  local ko_index="$meta_dst/available_ko.tsv"
  : > "$ko_index"
  for d in $mdirs; do
    find "$d" -type f \( -name '*.ko' -o -name '*.ko.gz' -o -name '*.ko.xz' \) 2>/dev/null | while IFS= read -r kf; do
      local bn norm
      bn="$(basename "$kf")"
      norm="$(printf '%s' "$bn" | sed 's/\.ko\(\.[a-z0-9]*\)*$//' | tr '-' '_')"
      printf '%s\t%s\n' "$norm" "$kf" >> "$ko_index"
    done
  done

  if [ ! -s "$ko_index" ]; then
    forge_print "- No .ko files located in vendor module directories."
    FORGE_COPIED_KO_COUNT=0
    return 0
  fi

  # 4. Determine seed module names based on mode (smart vs all)
  local seeds="$meta_dst/selected_seeds.txt"
  : > "$seeds"

  # Loaded module names from /proc/modules (normalized '-' -> '_')
  local loaded_list="$meta_dst/loaded_norm.txt"
  if [ -r /proc/modules ]; then
    awk '{ gsub(/-/, "_", $1); print $1 }' /proc/modules 2>/dev/null | sort -u > "$loaded_list"
  else
    : > "$loaded_list"
  fi

  if [ "$mode" = "all" ]; then
    forge_print "- Collecting ALL loaded vendor/odm .ko modules..."
    cp -f "$loaded_list" "$seeds" 2>/dev/null || true
  else
    forge_print "- Identifying GKI touch, display, panel & bus .ko modules (smart mode)..."
    # A) Stock modules.load.recovery is the highest-signal source when present!
    find /vendor_dlkm/lib/modules /vendor/lib/modules /odm_dlkm/lib/modules -maxdepth 3 -type f -name 'modules.load.recovery' 2>/dev/null | while IFS= read -r mlr; do
      while IFS= read -r line; do
        line="$(printf '%s' "$line" | sed 's/#.*//; s/^[[:space:]]*//; s/[[:space:]]*$//')"
        [ -z "$line" ] && continue
        basename "$line" | sed 's/\.ko\(\.[a-z0-9]*\)*$//' | tr '-' '_' >> "$seeds"
      done < "$mlr"
    done

    # B) Match loaded modules against touch, display, panel, input, haptics, USB, Wi-Fi & bus patterns
    if [ -s "$loaded_list" ]; then
      grep -iE '(touch|ts_|_ts$|tp_|_tp$|goodix|gt9|gt1|focaltech|focal_touch|ft5|ft8|fts|novatek|nt36|synaptics|syna|s390|himax|hx83|ilitek|ili9|sec_ts|sec_touch|goog_touch|fps_touch|xiaomi_touch|oplus_bsp_tp|oneplus|xiaomi_disp|panel|gs_panel|display|drm|exynos_drm|msm_drm|mi_disp|mtk_disp|dsi|backlight|bl_|i2c|spi_|gpio|pinctrl|pmic|regulator|phy|dwc3|usb|typec|tcpc|extcon|battery|charger|haptic|vibrator|aw86|cs40l26|cl_dsp|input|key|hall|fingerprint|bcmdhd|cfg80211|mac80211|qca_cld3|cnss|wlan|wcn|mt76)' \
        "$loaded_list" \
        | grep -ivE '(audio|snd_soc|cam|camera|sensor|modem|bluetooth|bt_|nfc|uwb|dw3000|mcps|mali|gxp|lwis|bigwave|unit_test|kutf|sample_test|usbnet|usbserial|ppp|l2tp|slhc|mii)' \
        >> "$seeds" 2>/dev/null || true
    fi

    # C) Cross-check touchscreen driver names mentioned in /proc/bus/input/devices
    if [ -r /proc/bus/input/devices ]; then
      grep -iE '^N: Name=' /proc/bus/input/devices 2>/dev/null \
        | sed 's/.*Name="//; s/"$//' \
        | tr 'A-Z -' 'a-z__' \
        | while IFS= read -r iname; do
            [ -z "$iname" ] && continue
            grep -iF "$iname" "$loaded_list" >> "$seeds" 2>/dev/null || true
          done
    fi
  fi

  sort -u "$seeds" -o "$seeds" 2>/dev/null || true

  # 5. Resolve transitive dependencies via modules.dep (up to 6 hops, pure POSIX awk)
  local resolved="$meta_dst/resolved_modules.txt"
  cp -f "$seeds" "$resolved" 2>/dev/null || : > "$resolved"

  local combined_dep="$meta_dst/combined_modules.dep"
  : > "$combined_dep"
  for d in $mdirs; do
    find "$d" -maxdepth 3 -type f -name 'modules.dep' 2>/dev/null | while IFS= read -r df_file; do
      cat "$df_file" >> "$combined_dep" 2>/dev/null || true
    done
  done

  if [ -s "$combined_dep" ] && [ -s "$resolved" ]; then
    awk '
      function norm(p,    n, a) {
        n = split(p, a, "/");
        p = a[n];
        sub(/\.ko(\.[a-z0-9]+)*$/, "", p);
        gsub(/-/, "_", p);
        return p;
      }
      NR == FNR {
        if ($0 != "") want[$0] = 1;
        next;
      }
      {
        idx = index($0, ":");
        if (idx == 0) next;
        lhs = norm(substr($0, 1, idx - 1));
        rhs = substr($0, idx + 1);
        deps[lhs] = rhs;
      }
      END {
        for (iter = 0; iter < 8; iter++) {
          changed = 0;
          for (m in want) {
            if (m in deps) {
              n = split(deps[m], arr, /[ \t]+/);
              for (i = 1; i <= n; i++) {
                if (arr[i] == "") continue;
                dn = norm(arr[i]);
                if (dn != "" && !(dn in want)) {
                  want[dn] = 1;
                  changed = 1;
                }
              }
            }
          }
          if (!changed) break;
        }
        for (m in want) print m;
      }
    ' "$resolved" "$combined_dep" | sort -u > "$resolved.tmp" 2>/dev/null && mv -f "$resolved.tmp" "$resolved"
  fi

  # 6. Copy resolved .ko files into staging folder
  local copied_list="$meta_dst/copied_modules.txt"
  : > "$copied_list"
  while IFS= read -r modname; do
    [ -z "$modname" ] && continue
    local match_path
    match_path="$(awk -F '\t' -v m="$modname" '$1 == m { print $2; exit }' "$ko_index")"
    if [ -n "$match_path" ] && [ -f "$match_path" ]; then
      local bname
      bname="$(basename "$match_path")"
      if cp -f "$match_path" "$ko_dst/$bname" 2>/dev/null; then
        printf '%s\n' "$bname" >> "$copied_list"
        copied=$((copied + 1))
      fi
    fi
  done < "$resolved"

  FORGE_COPIED_KO_COUNT="$copied"
  forge_print "- Collected $copied kernel module(s) (.ko) + dependency metadata."
}

# Collect recovery-relevant Wi-Fi, haptic & multi-GPU firmware/EGL drivers (size-capped) + hardware sysfs hints
_forge_collect_recovery_extras() {
  local dst_root="$1"
  local fw_dst="$dst_root/wifi/firmware"
  local wifi_etc="$dst_root/wifi/etc"
  local gpu_fw_dst="$dst_root/gpu/firmware"
  local gpu_egl_dst="$dst_root/gpu/egl"
  local gpu_hw_dst="$dst_root/gpu/hw"
  local extra_info="$dst_root/system_info/hardware_extras.txt"
  local fw_copied=0
  local fw_bytes=0
  local max_bytes=16777216
  local gpu_fw_copied=0
  local gpu_fw_bytes=0
  local gpu_fw_max=12582912
  local gpu_so_copied=0
  local gpu_so_bytes=0
  local gpu_so_max=50331648

  mkdir -p "$fw_dst" "$wifi_etc" "$gpu_fw_dst" "$gpu_egl_dst" "$gpu_hw_dst" "$dst_root/system_info"

  # 1. Capture live USB UDC controller, LTPO min_vrefresh sysfs path, and multi-GPU hardware/driver hints
  local gpu_family="unknown"
  if [ -f /vendor/lib64/egl/libEGL_adreno.so ] && [ -f /vendor/lib64/egl/libGLESv2_adreno.so ]; then
    gpu_family="adreno"
  elif [ -f /vendor/lib64/egl/libGLES_mali.so ]; then
    gpu_family="mali_monolithic"
  elif [ -f /vendor/lib64/egl/libEGL_mali.so ] && [ -f /vendor/lib64/egl/libGLESv2_mali.so ]; then
    gpu_family="mali_split"
  elif [ -f /vendor/lib64/egl/libEGL_samsung.so ] && [ -f /vendor/lib64/egl/libGLESv2_samsung.so ]; then
    gpu_family="samsung"
  elif [ -f /vendor/lib64/egl/libEGL_POWERVR_ROGUE.so ] && [ -f /vendor/lib64/egl/libGLESv2_POWERVR_ROGUE.so ]; then
    gpu_family="powervr"
  elif [ -f /vendor/lib64/egl/libEGL.so ] && [ -f /vendor/lib64/egl/libGLESv2.so ]; then
    gpu_family="generic"
  fi

  {
    printf 'udc_list='
    ls /sys/class/udc 2>/dev/null | tr '\n' ' '
    printf '\n'
    local vr
    for vr in /sys/devices/platform/*/primary-panel/min_vrefresh /sys/devices/platform/*/*/min_vrefresh /sys/class/drm/*/min_vrefresh; do
      if [ -e "$vr" ]; then
        printf 'min_vrefresh_path=%s\n' "$vr"
        break
      fi
    done
    printf 'gpu_driver_family=%s\n' "$gpu_family"
    local gdev
    for gdev in /dev/kgsl-3d0 /dev/mali0 /dev/pvr_sync /dev/pvrsrvkm /dev/dri/renderD128; do
      [ -e "$gdev" ] && printf 'gpu_device=%s\n' "$gdev"
    done
    if [ -r /proc/modules ]; then
      printf 'gpu_modules='
      awk '{ gsub(/-/, "_", $1); print $1 }' /proc/modules 2>/dev/null \
        | grep -iE '^(msm_kgsl|kgsl|adreno|mali_pixel|mali_kbase|mali_bifrost|mali_valhall|mali_midgard|bifrost_kbase|ged|mtk_gpu|sgpu|amdgpu|pvrsrvkm|rgx|img_rogue)' \
        | grep -ivE '(kutf|unit_test|sample_test)' \
        | sort -u | tr '\n' ' '
      printf '\n'
    fi
    local egl_so
    for egl_so in \
      /vendor/lib64/egl/*.so \
      /vendor/lib64/hw/*mapper*.so \
      /vendor/lib64/hw/*gralloc*.so \
      /vendor/bin/hw/*graphics.allocator*; do
      [ -f "$egl_so" ] && printf 'gpu_blob=%s\n' "$egl_so"
    done
  } > "$extra_info" 2>/dev/null || true

  # 2. Copy Wi-Fi & haptic firmware blobs (Broadcom bcmdhd, Qualcomm WCNSS/bdwlan, CS40L26 haptics)
  local src_dir f bn sz
  for src_dir in /vendor/firmware /vendor/firmware_mnt/image /vendor/etc/wifi /odm/etc/wifi; do
    [ -d "$src_dir" ] || continue
    for f in \
      "$src_dir"/fw_bcmdhd* \
      "$src_dir"/bcmdhd* \
      "$src_dir"/nvram* \
      "$src_dir"/clm* \
      "$src_dir"/WCNSS* \
      "$src_dir"/bdwlan* \
      "$src_dir"/cs40l26*; do
      [ -f "$f" ] || continue
      bn="$(basename "$f")"
      # Skip debug symbol maps & engineering EVT/PROTO calibration files to keep vendor_boot lean
      case "$bn" in
        *.map|*_EVT*|*_PROTO*) continue ;;
      esac
      [ -f "$fw_dst/$bn" ] && continue
      sz="$(wc -c < "$f" 2>/dev/null || echo 0)"
      [ $((fw_bytes + sz)) -gt "$max_bytes" ] && continue
      if cp -f "$f" "$fw_dst/$bn" 2>/dev/null; then
        fw_bytes=$((fw_bytes + sz))
        fw_copied=$((fw_copied + 1))
      fi
    done
  done

  # 3. Copy GPU firmware blobs for all AERA-supported GPU families
  #    (Qualcomm Adreno, ARM Mali CSF, Samsung Xclipse/AMD RDNA, Imagination PowerVR)
  for src_dir in /vendor/firmware /vendor/firmware_mnt/image /odm/firmware; do
    [ -d "$src_dir" ] || continue
    for f in \
      "$src_dir"/mali_csffw*.bin \
      "$src_dir"/a6*.fw "$src_dir"/a7*.fw "$src_dir"/a8*.fw \
      "$src_dir"/gen7*.fw "$src_dir"/gen8*.fw \
      "$src_dir"/gmu_*.bin "$src_dir"/a6*zap* "$src_dir"/a7*zap* \
      "$src_dir"/sgpu*.bin "$src_dir"/amdgpu*.bin \
      "$src_dir"/rgx.fw* "$src_dir"/rgx.sh*; do
      [ -f "$f" ] || continue
      bn="$(basename "$f")"
      case "$bn" in
        *.map|*_EVT*|*_PROTO*) continue ;;
      esac
      [ -f "$gpu_fw_dst/$bn" ] && continue
      sz="$(wc -c < "$f" 2>/dev/null || echo 0)"
      [ $((gpu_fw_bytes + sz)) -gt "$gpu_fw_max" ] && continue
      if cp -f "$f" "$gpu_fw_dst/$bn" 2>/dev/null; then
        gpu_fw_bytes=$((gpu_fw_bytes + sz))
        gpu_fw_copied=$((gpu_fw_copied + 1))
      fi
    done
  done

  # 4. Copy vendor userspace EGL/GLES & Gralloc/Mapper GPU drivers matching AERA GpuRenderer probe list
  #    (Adreno, ARM Mali monolithic & split, Samsung Xclipse, PowerVR Rogue, generic EGL/GLES)
  for f in \
    /vendor/lib64/egl/libEGL_adreno.so \
    /vendor/lib64/egl/libGLESv2_adreno.so \
    /vendor/lib64/egl/libGLESv1_CM_adreno.so \
    /vendor/lib64/egl/libGLES_mali.so \
    /vendor/lib64/egl/libEGL_mali.so \
    /vendor/lib64/egl/libGLESv2_mali.so \
    /vendor/lib64/egl/libEGL_samsung.so \
    /vendor/lib64/egl/libGLESv2_samsung.so \
    /vendor/lib64/egl/libEGL_POWERVR_ROGUE.so \
    /vendor/lib64/egl/libGLESv2_POWERVR_ROGUE.so \
    /vendor/lib64/egl/libIMGegl.so \
    /vendor/lib64/egl/libEGL.so \
    /vendor/lib64/egl/libGLESv2.so; do
    [ -f "$f" ] || continue
    bn="$(basename "$f")"
    [ -f "$gpu_egl_dst/$bn" ] && continue
    sz="$(wc -c < "$f" 2>/dev/null || echo 0)"
    [ $((gpu_so_bytes + sz)) -gt "$gpu_so_max" ] && continue
    if cp -f "$f" "$gpu_egl_dst/$bn" 2>/dev/null; then
      gpu_so_bytes=$((gpu_so_bytes + sz))
      gpu_so_copied=$((gpu_so_copied + 1))
    fi
  done

  for f in /vendor/lib64/hw/*mapper*.so /vendor/lib64/hw/*gralloc*.so; do
    [ -f "$f" ] || continue
    bn="$(basename "$f")"
    [ -f "$gpu_hw_dst/$bn" ] && continue
    sz="$(wc -c < "$f" 2>/dev/null || echo 0)"
    [ $((gpu_so_bytes + sz)) -gt "$gpu_so_max" ] && continue
    if cp -f "$f" "$gpu_hw_dst/$bn" 2>/dev/null; then
      gpu_so_bytes=$((gpu_so_bytes + sz))
      gpu_so_copied=$((gpu_so_copied + 1))
    fi
  done

  # 5. Copy stock wpa_supplicant.conf if present
  local wc_file
  for wc_file in /vendor/etc/wifi/wpa_supplicant.conf /odm/etc/wifi/wpa_supplicant.conf; do
    if [ -f "$wc_file" ]; then
      cp -f "$wc_file" "$wifi_etc/wpa_supplicant.conf" 2>/dev/null || true
      break
    fi
  done

  forge_print "- Collected $fw_copied Wi-Fi/haptic fw, $gpu_fw_copied GPU fw, $gpu_so_copied GPU EGL/mapper driver(s) [$gpu_family]."
}

forge_run_recovery_dump() {
  local stage="${TMPDIR:-/dev/tmp}/forge_recovery_${FORGE_CODENAME}"
  rm -rf "$stage"
  mkdir -p "$stage/images" "$stage/props" "$stage/fstab" "$stage/system_info"

  forge_progress 0.15 "Dumping boot & recovery partitions..."

  local dumped_parts=""
  local primary_img=""

  # 1. Dedicated recovery partition (if present)
  if forge_dd_partition "recovery" "$stage/images/recovery.img" 192; then
    dumped_parts="$dumped_parts recovery"
    primary_img="recovery.img"
  fi

  # 2. vendor_boot (Android 11-16+ GKI 2.0 recovery ramdisk / dtb / vendor ramdisk)
  if forge_dd_partition "vendor_boot" "$stage/images/vendor_boot.img" 256; then
    dumped_parts="$dumped_parts vendor_boot"
    [ -z "$primary_img" ] && primary_img="vendor_boot.img"
  fi

  # 3. boot (required for recovery-as-boot, or paired with vendor_boot)
  if [ "${INCLUDE_BOOT:-1}" = "1" ] || [ -z "$primary_img" ]; then
    if forge_dd_partition "boot" "$stage/images/boot.img" 192; then
      dumped_parts="$dumped_parts boot"
      [ -z "$primary_img" ] && primary_img="boot.img"
    fi
  fi

  # 4. dtbo, init_boot, vendor_kernel_boot (Android 13-16+ GKI)
  if [ "${INCLUDE_DTBO:-1}" = "1" ]; then
    forge_dd_partition "dtbo" "$stage/images/dtbo.img" 64 && dumped_parts="$dumped_parts dtbo"
    forge_dd_partition "init_boot" "$stage/images/init_boot.img" 64 && dumped_parts="$dumped_parts init_boot"
    forge_dd_partition "vendor_kernel_boot" "$stage/images/vendor_kernel_boot.img" 128 && dumped_parts="$dumped_parts vendor_kernel_boot"
  fi

  # 5. Optional vbmeta (read-only metadata)
  if [ "${INCLUDE_VBMETA:-0}" = "1" ]; then
    forge_dd_partition "vbmeta" "$stage/images/vbmeta.img" 16 && dumped_parts="$dumped_parts vbmeta"
  fi

  if [ -z "$primary_img" ]; then
    forge_err "Could not dump any of recovery, vendor_boot, or boot partitions!"
    rm -rf "$stage"
    return 1
  fi

  forge_progress 0.45 "Collecting live props, fstab & display geometry..."

  # Live getprop + build.prop files
  if command -v getprop >/dev/null 2>&1; then
    getprop > "$stage/props/getprop.txt" 2>/dev/null || true
  fi
  local pf safe_pf
  for pf in \
    /system/build.prop /system/system/build.prop /system_root/system/build.prop \
    /vendor/build.prop /vendor/default.prop /odm/etc/build.prop \
    /product/etc/build.prop /system_ext/etc/build.prop /default.prop /prop.default; do
    if [ -f "$pf" ]; then
      safe_pf="$(printf '%s' "$pf" | sed 's#^/##; s#/#__#g')"
      cp -f "$pf" "$stage/props/$safe_pf" 2>/dev/null || true
    fi
  done

  # Real live fstab.* files
  local fs
  for fs in \
    /vendor/etc/fstab.* \
    /odm/etc/fstab.* \
    /system/etc/fstab.* \
    /system/etc/recovery.fstab \
    /first_stage_ramdisk/fstab.* \
    /fstab.*; do
    if [ -f "$fs" ]; then
      safe_pf="$(printf '%s' "$fs" | sed 's#^/##; s#/#__#g')"
      cp -f "$fs" "$stage/fstab/$safe_pf" 2>/dev/null || true
    fi
  done

  # System / kernel / mount / input / display snapshots
  [ -r /proc/mounts ] && cp -f /proc/mounts "$stage/system_info/proc_mounts.txt" 2>/dev/null || true
  [ -r /proc/partitions ] && cp -f /proc/partitions "$stage/system_info/proc_partitions.txt" 2>/dev/null || true
  [ -r /proc/cmdline ] && cp -f /proc/cmdline "$stage/system_info/proc_cmdline.txt" 2>/dev/null || true
  [ -r /proc/version ] && cp -f /proc/version "$stage/system_info/proc_version.txt" 2>/dev/null || true
  [ -r /proc/bus/input/devices ] && cp -f /proc/bus/input/devices "$stage/system_info/input_devices.txt" 2>/dev/null || true
  uname -a > "$stage/system_info/uname.txt" 2>/dev/null || true

  forge_collect_display_info "$stage/system_info/display.txt"
  forge_collect_partition_table "$stage/partitions.json" "$stage/system_info/lpdump.txt"

  # GKI Touch, Display & Wi-Fi kernel modules (.ko) + firmware/hardware hints
  forge_progress 0.65 "Collecting GKI touch, display & Wi-Fi .ko modules + firmware..."
  _forge_collect_gki_modules "$stage"
  _forge_collect_recovery_extras "$stage"

  # Write manifest.json
  local ts_utc
  ts_utc="$(date -u '+%Y-%m-%dT%H:%M:%SZ' 2>/dev/null || echo 'unknown')"
  cat > "$stage/manifest.json" <<EOF
{
  "schema_version": 1,
  "mode": "recovery",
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
    "recovery_type": "$(forge_json_escape "$FORGE_REC_TYPE")",
    "primary_image": "$(forge_json_escape "$primary_img")",
    "dumped_partitions": "$(forge_json_escape "$(echo $dumped_parts)")"
  },
  "modules": {
    "ko_mode": "$(forge_json_escape "${KO_MODE:-smart}")",
    "copied_count": ${FORGE_COPIED_KO_COUNT:-0}
  }
}
EOF

  forge_progress 0.80 "Computing checksums & packaging recovery_dump_${FORGE_CODENAME}..."
  forge_write_checksums "$stage"

  local out_base="$FORGE_OUT_DIR/recovery_dump_${FORGE_CODENAME}"
  REC_ARCHIVE="$(forge_package_dir "$stage" "$out_base")"
  local pkg_rc=$?

  rm -rf "$stage" 2>/dev/null || true

  if [ "$pkg_rc" -ne 0 ] || [ -z "$REC_ARCHIVE" ] || [ ! -f "$REC_ARCHIVE" ]; then
    forge_err "Failed to create recovery dump archive."
    return 1
  fi

  local size_mb
  size_mb="$(ls -l "$REC_ARCHIVE" 2>/dev/null | awk '{printf "%.1f", $5/1048576}')"
  forge_print "- Created Recovery Dump: $REC_ARCHIVE (${size_mb:-?} MB)"
  export REC_ARCHIVE
  return 0
}
