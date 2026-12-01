#!/sbin/sh
# ANI-DeviceTree-Forge — Startup Live Device Probe (called from aroma-config)
# Populates $AROMA_TMP/device.prop for both Touch GUI (BOOTMODE=0) and VolKey (BOOTMODE=1).

PROP_DIR="${AROMA_TMP:-/tmp/aroma}"
mkdir -p "$PROP_DIR" 2>/dev/null || true

if [ -f "$PROP_DIR/common.sh" ]; then
  . "$PROP_DIR/common.sh"
elif [ -f "$(dirname "$0")/common.sh" ]; then
  . "$(dirname "$0")/common.sh"
fi

forge_detect_device
forge_init_output_dir || {
  FORGE_OUT_DIR="/sdcard/ANI-DT-Forge"
  FORGE_FREE_MB="0"
}

cat > "$PROP_DIR/device.prop" <<EOF
codename=$FORGE_CODENAME
vendor=$FORGE_VENDOR
brand=$FORGE_BRAND
model=$FORGE_MODEL
android_ver=$FORGE_ANDROID_VER
sdk_ver=$FORGE_SDK_VER
first_api=$FORGE_FIRST_API
arch=$FORGE_ARCH
platform=$FORGE_PLATFORM
kernel_ver=$FORGE_KERNEL_VER
is_gki=$FORGE_IS_GKI
gki_label=$FORGE_GKI_LABEL
is_ab=$FORGE_IS_AB
ab_label=$FORGE_AB_LABEL
slot_suffix=$FORGE_SLOT_SUFFIX
slot_label=$FORGE_SLOT_LABEL
is_dynamic=$FORGE_IS_DYNAMIC
dyn_label=$FORGE_DYN_LABEL
rec_type=$FORGE_REC_TYPE
ko_count=$FORGE_KO_COUNT
dlkm_label=$FORGE_DLKM_LABEL
out_dir=$FORGE_OUT_DIR
free_mb=$FORGE_FREE_MB
EOF
exit 0
