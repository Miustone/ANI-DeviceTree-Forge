# ANI-DeviceTree-Forge — Recovery Tree Report (`google/cheetah`)

| Property | Value |
| :--- | :--- |
| **Device** | google Pixel 7 Pro (`cheetah`) |
| **Vendor / Platform** | `google` / `gs201` |
| **Android / API** | Android 17 (SDK 37, Shipping API 33) |
| **Kernel** | `6.1.162-android14-11-g9dd05ae3a1de-ab16261587` (GKI) |
| **Partition Layout** | Virtual A/B / Dynamic (`super`) |
| **Recovery Flavor** | `aera` (`twrp_cheetah`) |
| **Build Target** | `vendorbootimage` |
| **Display** | `1440x3120` (`portrait_hdpi`) |
| **Generator Engine** | `ANI Built-in Skeleton + Live Patcher` |
| **Bundled GKI `.ko` Modules** | `32` |

## Safety & Testing Instructions

> **ALWAYS test with `fastboot boot` before permanently flashing!**

```bash
# 1. Boot temporarily without modifying any partition (safe!)
fastboot boot vendorboot.img
```

- **Target Scope:** Boot + Touch + ADB + USB-OTG/SD + Flashing.
- **FBE `/data` Decryption:** Stock `fileencryption=` flags were preserved as comments inside `recovery/root/system/etc/recovery.fstab`. Adding full Android 13–16+ Keymint/Gatekeeper FBE decryption requires matching vendor crypto HAL blobs and is intentionally left as an optional manual post-bringup step so the recovery boots reliably first.
- **GKI `vendor_boot` Caution:** On Android 12–16+ devices where recovery lives inside `vendor_boot`, **never** flash an untested image directly over `vendor_boot_a`/`vendor_boot_b` without keeping a backup of your stock `vendor_boot.img` (already saved inside your ANI dump!).

## Bundled Kernel Modules (`recovery/root/vendor/lib/modules/`)

- `bbd_pps_gpio.ko`
- `cl_dsp-core.ko`
- `focal_touch.ko`
- `goog_touch_interface.ko`
- `gs-panel.ko`
- `libarc4.ko`
- `max77779-charger-i2c.ko`
- `max77779-fg-i2c.ko`
- `max77779_i2cm.ko`
- `max77779_pmic_i2c.ko`
- `max77779_pmic_irq.ko`
- `max77779_pmic_pinctrl.ko`
- `max77779_pmic_sgpio.ko`
- `max77779-sp.ko`
- `max77779-vimon.ko`
- `panel-common.ko`
- `pinctrl-slg51000.ko`
- `pinctrl-slg51002.ko`
- `rfkill.ko`
- `rt9471_charger.ko`
- `slg51000-regulator.ko`
- `slg51002-regulator.ko`
- `syna_touch.ko`
- `usb_f_etr_miu.ko`
- `cs40l26-core.ko`
- `fps_touch_handler.ko`
- `max77779_i2cm_i2c.ko`
- `max77779-sp-i2c.ko`
- `max77779-vimon-i2c.ko`
- `cfg80211.ko`
- `cs40l26-i2c.ko`
- `bcmdhd4389.ko`
