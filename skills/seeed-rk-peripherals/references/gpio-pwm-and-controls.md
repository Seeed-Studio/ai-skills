---
schema_version: "2.0.0"
topic_id: gpio-pwm-and-controls
skill: seeed-rk-peripherals
title: GPIO, I2C Expanders, PWM, SARADC, and Onboard Controls
covers_journeys:
  - UJ-2
peripheral_queries:
  - "--connector <id> --interface gpio --fields pins"
  - "--connector <id> --interface pwm --fields dt"
  - "--fields power"
  - "--fields occupied"
decision_axes:
  - native_vs_io_expander
  - branch_dt_label_disambiguation
  - overlays_vs_user_overlays
  - prerequisite_power_and_shifter
  - mmio_to_chardev_resolution
interfaces:
  - gpio
  - pwm
  - adc
  - fan
  - led
  - key
  - rtc
---

# GPIO, I2C Expanders, PWM, SARADC, and Onboard Controls

Use this guide when adding a control output or reading low-speed signals alongside an
existing bus (`UJ-2`), choosing between native SoC GPIO and an I2C GPIO expander, enabling
PWM channels across `vendor`/`edge` branches, or inspecting SARADC, fan, LED, key, and RTC
nodes.

## 1. Scope, Branch Disambiguation, and Prerequisite Checks

Before proposing a GPIO line or PWM channel:

1. Lock `(board, revision)` and query `--connector <id> --interface <gpio|pwm|...> --fields pins`
   plus `--fields dt`.
2. If `branch_disambiguation_required` (top level of `dt` or per-image entry under
   `image_dt_context`) is `true` and `--image` was omitted, disambiguate `vendor` vs `edge`
   before emitting DT labels or overlay instructions.
3. Inspect `prerequisite_summary` (`--fields pins`) and `board_resources.prerequisites`
   (`--fields dt`) in dependency order (topologically sorted):
   - Check upstream switched power rails (`--fields power`), I2C expanders, `hardware_condition`
     (DIP switches), and `dtb_state` (`okay_by_default` vs `disabled_by_default`).
   - Check `active_path_constraints` (e.g., `TXS0108E` weak internal pull-ups and drive-load
     limits), `conflict_groups`, and `default_state` (`nc_by_default` vs `connected`).
4. Check `lookup --fields occupied` so you do not repurpose an `onboard_occupied` line or
   collide with a kernel-claimed `onboard_controls` item.

## 2. Native SoC GPIO vs. I2C GPIO Expander (`PCA9535`)

`lookup --fields pins` marks each GPIO pin's `endpoint_kind` as `soc_pad` or `io_expander`:

| Characteristic | Native SoC GPIO (`soc_pad`) | I2C Expander (`io_expander`, e.g., `PCA9535`) |
| --- | --- | --- |
| **Access path** | Direct MMIO register bank | Serialized over parent I2C bus (`controller_ref`) |
| **Latency / rate** | Sub-microsecond / fast toggle | Millisecond-scale I2C transaction |
| **Hardware IRQ / PWM** | Supports edge IRQ & pinmux to PWM | Not suitable for hardware PWM or high-rate IRQ |
| **Prerequisites** | Only pinmux & power/shifter chain | Requires parent `i2c` bus, expander power rail, and `CONFIG_GPIO_PCA953X` |
| **Default state** | Verify IOMUX `default_fn` / `conflict_groups` | Verify `onboard_occupied` usage & `nc_by_default` |

When adding a control line next to an active bus (`UJ-2`):
- Confirm the selected pin's controller/pad does not conflict with the active bus's
  `mux_group` (`mux_group_conflicts`) or `conflict_groups`.
- If the pin defaults to another peripheral function in the active DTB, check whether a
  prebuilt overlay frees it or whether a custom `user_overlay` / pinmux change is needed.

## 3. DT Enablement: Prebuilt `overlays=` Before `user_overlays=`

1. **Check `available_overlays` first (`overlays=`):** Inspect
   `image_dt_context.dt_overlay_contract.available_overlays` from `lookup --fields dt`. If a
   prebuilt `.dtbo` enables the needed PWM/GPIO/fan node, configure `overlays=` in
   `/boot/armbianEnv.txt` (`builtin_env_key`).
2. **When no prebuilt `.dtbo` fits (`user_overlays=`):**
   - Enforce the `AD-15` gate first (`boot_overlay_delivery != "signed_fit"`,
     `dt_symbols_present == true`, and all `required_configs` / `CONFIG_PWM_*` /
     `CONFIG_GPIO_*` are `y` or `m`).
   - Read the exact branch DT label from `dt.controllers[*].dt_label_by_branch` (for example,
     PWM controller node labels often change between `vendor` and `edge` kernels) and the
     exact pinctrl phandle from `pinctrl_groups[*].dt_pinctrl_phandles`.
   - Write a minimal `.dts` plugin targeting that exact `&label`, `pinctrl-0 = <&...>`,
     and `status = "okay"`, then compile/register it with `armbian-add-overlay`.
   - Note: if the `.dts` uses `#include <dt-bindings/...>`, the target board must have `cpp`
     and matching `linux-headers` installed; otherwise inline raw numeric constants or follow
     `AD-15` handoff.

## 4. PWM, SARADC, Fan, LED, Key, and RTC Notes

- **PWM:** Verify `dt_label_by_branch`, `mux_group_conflicts`, `CONFIG_PWM_ROCKCHIP` (or
  branch equivalent in `kernel_configs`), and whether the pin passes through a level
  shifter (`TXS0108E` capacitive load affects high-frequency PWM edges).
- **SARADC:** Check `CONFIG_ROCKCHIP_SARADC` and `onboard_occupied` (some ADC channels are
  reserved for board `hw_id` sampling). Read channels via `/sys/bus/iio/devices/iio:device*/in_voltage*_raw`
  and never exceed the SoC ADC reference voltage (typically 1.8 V on RK35xx SARADC).
- **Fan:** Check whether the connector uses a PWM output (`CONFIG_SENSORS_PWM_FAN`) plus
  tachometer input or fixed voltage; verify fan nominal voltage before wiring.
- **LEDs & Keys:** Check `onboard_controls` in `--fields occupied` and `dt_discrepancies`.
  Some LEDs/keys are bound to `gpio-leds` (`/sys/class/leds/`) or `gpio-keys`
  (`/proc/bus/input/devices`), while unbound expander lines are controlled via `libgpiod`.
- **RTC:** Check `onboard_occupied` (`PCF8563` etc.) and `CONFIG_RTC_DRV_PCF8563`; avoid
  scanning or overwriting occupied I2C RTC addresses, and check battery connector polarity.

## 5. Dynamic Node Resolution via MMIO Anchors (`AD-13`)

Never hardcode `/dev/gpiochipN` or `/sys/class/pwm/pwmchipN` numbers across boots or kernel
branches:

- **Native SoC GPIO:** Match `controllers[*].mmio` from `lookup --fields dt` against
  `cli.py probe` `controller_nodes.gpiochips` or `/sys/bus/gpio/devices/gpiochip*/of_node`
  / `/sys/class/gpio/gpiochip*/device` symlink (`<mmio>.gpio`).
- **I2C Expander GPIO:** Match `<i2c-mmio>` + `<bus>-00<addr>` (e.g., via `probe`
  `controller_nodes.gpiochips` `label` and `sysfs_path`).
- **Verify line offset & consumer before driving:** Run `gpioinfo` (read-only) to confirm
  the line offset is `[unused]` and matches the expected chip label.
- **PWM chip:** Resolve `/sys/class/pwm/pwmchipN` by inspecting
  `readlink -f /sys/class/pwm/pwmchip*/device` and matching the controller `mmio` address.

## 6. Safe Verification (`UJ-2`)

1. Confirm signal voltage with a multimeter or oscilloscope before connecting external
   loads.
2. Toggle or generate PWM using safe non-destructive test tools and observe the physical
   output at the target pin.
3. Re-test the pre-existing bus/peripheral sharing the connector (`conflict_groups`) to
   prove the added control line caused no regression.

## 应用集成与持续负载

Synthesize runnable C, Python, or Rust control code directly from the resolved MMIO-anchored
`gpiochipN` / line offset, `pwmchipN`, or IIO SARADC channel and verified electrical limits:

- Check `packages.versions` from `cli.py probe` so GPIO code matches `libgpiod` v1 (`libgpiod2`)
  or v2 (`libgpiod3`) APIs, and bind by chip label or `udev` `KERNELS=="<mmio>.*"` rather than
  hardcoding chip indices.
- Implement sysfs/libpwm period and duty-cycle control, software debounce, edge-IRQ loops, and
  expander-latency-aware scheduling (avoiding sub-millisecond toggles or software PWM on
  `io_expander` pins, and respecting `conflict_groups` on shared headers).
