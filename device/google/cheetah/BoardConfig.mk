DEVICE_PATH := device/google/cheetah

# Minimal manifest compatibility
ALLOW_MISSING_DEPENDENCIES := true
BUILD_BROKEN_DUP_RULES := true
BUILD_BROKEN_ELF_PREBUILT_PRODUCT_COPY_FILES := true

# Architecture
TARGET_ARCH := arm64
TARGET_ARCH_VARIANT := armv8-a
TARGET_CPU_ABI := arm64-v8a
TARGET_CPU_VARIANT := generic


# Platform & Bootloader
TARGET_BOARD_PLATFORM := gs201
TARGET_BOOTLOADER_BOARD_NAME := cheetah
TARGET_NO_BOOTLOADER := true

# Kernel & Boot Image Header
BOARD_KERNEL_PAGESIZE := 2048
BOARD_BOOT_HEADER_VERSION := 4
BOARD_MKBOOTIMG_ARGS += --header_version $(BOARD_BOOT_HEADER_VERSION)
TARGET_NO_KERNEL := true
BOARD_KERNEL_CMDLINE := fips140.load_sequential=1 exynos_drm.load_sequential=1 swiotlb=noforce earlycon=exynos4210,0x10A00000 console=ttySAC0,115200 androidboot.console=ttySAC0 printk.devkmsg=on cma_sysfs.experimental=Y rcupdate.rcu_expedited=1 rcu_nocbs=all rcutree.enable_rcu_lazy swiotlb=1024 cgroup.memory=nokmem disable_dma32=on rodata=on at24.write_timeout=100 log_buf_len=1024K android_arch_task_struct_size=784 bootconfig

# Partitions
BOARD_FLASH_BLOCK_SIZE := 131072
BOARD_BOOTIMAGE_PARTITION_SIZE := 67108864
BOARD_INCLUDE_RECOVERY_RAMDISK_IN_VENDOR_BOOT := true
BOARD_MOVE_RECOVERY_RESOURCES_TO_VENDOR_BOOT := true
BOARD_RAMDISK_USE_LZ4 := true
BOARD_VENDOR_BOOTIMAGE_PARTITION_SIZE := 67108864
AB_OTA_UPDATER := true
BOARD_USES_METADATA_PARTITION := true
BOARD_VENDORIMAGE_FILE_SYSTEM_TYPE := ext4
TARGET_COPY_OUT_VENDOR := vendor
TARGET_USERIMAGES_USE_EXT4 := true
TARGET_USERIMAGES_USE_F2FS := true
# Dynamic Partitions
BOARD_SUPER_PARTITION_SIZE := 8531214336
BOARD_SUPER_PARTITION_GROUPS := google_dynamic_partitions
BOARD_GOOGLE_DYNAMIC_PARTITIONS_SIZE := 8527020032
BOARD_GOOGLE_DYNAMIC_PARTITIONS_PARTITION_LIST := system system_dlkm system_ext product vendor vendor_dlkm

# Verified Boot
BOARD_AVB_ENABLE := true

# Recovery fstab
TARGET_RECOVERY_FSTAB := $(DEVICE_PATH)/recovery/root/system/etc/recovery.fstab

# === ANI-DeviceTree-Forge Live Patches ===
TW_THEME := portrait_hdpi
TARGET_SCREEN_WIDTH := 1440
TARGET_SCREEN_HEIGHT := 3120
TW_EXTRA_LANGUAGES := true
TW_INPUT_BLACKLIST := "hbtp_vm"
TW_USE_TOOLBOX := true
TW_INCLUDE_REPACKTOOLS := true
TW_INCLUDE_RESETPROP := true
TW_INCLUDE_FASTBOOTD := true
TW_NO_SCREEN_BLANK := true
TWRP_INCLUDE_LOGCAT := true
TARGET_USES_LOGD := true
PLATFORM_SECURITY_PATCH := 2026-10-05
VENDOR_SECURITY_PATCH := 2026-10-05
TW_BRIGHTNESS_PATH := "/sys/class/backlight/panel0-backlight/brightness"
TW_MAX_BRIGHTNESS := 4095
TW_DEFAULT_BRIGHTNESS := 2047
TW_LOAD_VENDOR_MODULES := "bbd_pps_gpio.ko cl_dsp-core.ko focal_touch.ko goog_touch_interface.ko gs-panel.ko libarc4.ko max77779-charger-i2c.ko max77779-fg-i2c.ko max77779_i2cm.ko max77779_pmic_i2c.ko max77779_pmic_irq.ko max77779_pmic_pinctrl.ko max77779_pmic_sgpio.ko max77779-sp.ko max77779-vimon.ko panel-common.ko pinctrl-slg51000.ko pinctrl-slg51002.ko rfkill.ko rt9471_charger.ko slg51000-regulator.ko slg51002-regulator.ko syna_touch.ko usb_f_etr_miu.ko cs40l26-core.ko fps_touch_handler.ko max77779_i2cm_i2c.ko max77779-sp-i2c.ko max77779-vimon-i2c.ko cfg80211.ko cs40l26-i2c.ko bcmdhd4389.ko"
AB_OTA_UPDATER := true
ENABLE_VIRTUAL_AB := true

# AERA Recovery Project (aera-16.0 / Android 16 bp2a) Flags
include $(DEVICE_PATH)/aera_cheetah.mk
ALLOW_MISSING_DEPENDENCIES := true
BUILD_BROKEN_DUP_RULES := true
BUILD_BROKEN_ELF_PREBUILT_PRODUCT_COPY_FILES := true
BUILD_BROKEN_PLUGIN_VALIDATION := soong-libaosprecovery_defaults soong-libguitwrp_defaults soong-libminuitwrp_defaults soong-vold_defaults
# Ensure libincfs.so, libnativewindow.so & secureclock-V1-ndk.so are always relinked into recovery
AERA_RECOVERY_ADDITIONAL_RELINK_LIBRARY_FILES += $(TARGET_OUT_SHARED_LIBRARIES)/libincfs.so
AERA_RECOVERY_ADDITIONAL_RELINK_LIBRARY_FILES += $(TARGET_OUT_SHARED_LIBRARIES)/libnativewindow.so
AERA_RECOVERY_ADDITIONAL_RELINK_LIBRARY_FILES += $(TARGET_OUT_SHARED_LIBRARIES)/android.hardware.security.secureclock-V1-ndk.so
AERA_THEME := portrait_hdpi
AERA_UI_ADAPTIVE_RESOLUTION := true
AERA_FRAMERATE := 120
AERA_INCLUDE_REPACKTOOLS := true
AERA_INCLUDE_RESETPROP := true
AERA_INCLUDE_LIBRESETPROP := true
AERA_INCLUDE_LPDUMP := true
AERA_INCLUDE_LPTOOLS := true
AERA_INCLUDE_FASTBOOTD := true
AERA_INCLUDE_LOGCAT := true
AERA_INCLUDE_7ZA := true
AERA_INCLUDE_ZSTD := true
AERA_NO_SCREEN_BLANK := true
AERA_USE_DMCTL := true
AERA_SKIP_ADDITIONAL_FSTAB := true
# Prevent anti-rollback mismatch on Android 16/17 vendor partitions (OnePlus 15 AERA parity)
PLATFORM_VERSION := 99.87.36
PLATFORM_VERSION_LAST_STABLE := $(PLATFORM_VERSION)
PLATFORM_SECURITY_PATCH := 2099-12-31
VENDOR_SECURITY_PATCH := $(PLATFORM_SECURITY_PATCH)
BOOT_SECURITY_PATCH := $(PLATFORM_SECURITY_PATCH)
# Stability & clean runtime parity with official OnePlus 15 (infiniti) AERA port
AERA_EXCLUDE_APEX := true
AERA_USE_SERIALNO_PROPERTY_FOR_DEVICE_ID := true
AERA_USE_TOOLBOX := true
AERA_INPUT_BLACKLIST := "hbtp_vm"
RECOVERY_SDCARD_ON_DATA := true
AERA_ENABLE_FS_COMPRESSION := true
AERA_COPY_RUNTIME_TO_RAM := 1
AERA_NO_RELOAD_AFTER_DECRYPTION := 1
# FBE /data Decryption (opt-in via --enable-fbe)
BOARD_USES_METADATA_PARTITION := true
AERA_INCLUDE_CRYPTO := true
AERA_INCLUDE_CRYPTO_FBE := true
AERA_INCLUDE_FBE_METADATA_DECRYPT := true
AERA_USE_FSCRYPT_POLICY := 2
TW_INCLUDE_CRYPTO := true
TW_INCLUDE_CRYPTO_FBE := true
TW_INCLUDE_FBE_METADATA_DECRYPT := true
TW_USE_FSCRYPT_POLICY := 2
# Use device ConfigFS init.recovery.usb.rc instead of legacy android_usb default
AERA_EXCLUDE_DEFAULT_USB_INIT := true
TW_EXCLUDE_DEFAULT_USB_INIT := true
BOARD_INCLUDE_RECOVERY_RAMDISK_IN_VENDOR_BOOT := true
BOARD_MOVE_RECOVERY_RESOURCES_TO_VENDOR_BOOT := true
BOARD_RAMDISK_USE_LZ4 := true
TARGET_RECOVERY_PIXEL_FORMAT := RGBX_8888
TW_SUPPORT_INPUT_FF_HAPTICS := true
AERA_BRIGHTNESS_PATH := "/sys/class/backlight/panel0-backlight/brightness"
AERA_MAX_BRIGHTNESS := 4095
AERA_DEFAULT_BRIGHTNESS := 2047
BOARD_VENDORIMAGE_FILE_SYSTEM_TYPE := ext4
TARGET_COPY_OUT_VENDOR := vendor
AERA_LOAD_VENDOR_MODULES := "bbd_pps_gpio.ko cl_dsp-core.ko focal_touch.ko goog_touch_interface.ko gs-panel.ko libarc4.ko max77779-charger-i2c.ko max77779-fg-i2c.ko max77779_i2cm.ko max77779_pmic_i2c.ko max77779_pmic_irq.ko max77779_pmic_pinctrl.ko max77779_pmic_sgpio.ko max77779-sp.ko max77779-vimon.ko panel-common.ko pinctrl-slg51000.ko pinctrl-slg51002.ko rfkill.ko rt9471_charger.ko slg51000-regulator.ko slg51002-regulator.ko syna_touch.ko usb_f_etr_miu.ko cs40l26-core.ko fps_touch_handler.ko max77779_i2cm_i2c.ko max77779-sp-i2c.ko max77779-vimon-i2c.ko cfg80211.ko cs40l26-i2c.ko bcmdhd4389.ko"
AERA_LOAD_VENDOR_MODULES_EXCLUDE_GKI := true
