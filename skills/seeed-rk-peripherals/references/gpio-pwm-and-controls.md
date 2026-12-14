---
schema_version: "2.0.0"
topic_id: gpio-pwm-and-controls
skill: seeed-rk-peripherals
title: GPIO, I2C Expanders, PWM, SARADC, Controls, and Watchdog
covers_journeys:
  - UJ-2
peripheral_queries:
  - "--target <id> --interface gpio --fields pins"
  - "--target <id> --interface pwm --fields dt"
  - "--fields occupied"
  - "--fields system-traits"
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
  - watchdog
---

# GPIO, I2C Expanders, PWM, SARADC, Controls, and Watchdog

Use this guide when adding discrete control lines or PWM alongside existing buses, deciding between native SoC GPIOs and I2C expanders, reading SARADC inputs, handling onboard controls (fan, LEDs, keys, RTC, hardware watchdog), and binding `libgpiod` or sysfs code cleanly.

## Native SoC GPIO vs. I2C Expanders (`endpoint_kind`)

Query `lookup --board <board> --revision <rev> --target <id> --interface gpio --fields pins` and inspect each pin's `endpoint_kind` (`soc_pad` vs `io_expander`):

| Property | Native SoC GPIO (`soc_pad`) | I2C Expander (`io_expander`, e.g., `PCA9535`) |
| --- | --- | --- |
| **Access path** | Direct SoC MMIO register bank | Serialized over parent I2C bus (`controller_ref`) |
| **Latency & rate** | Sub-microsecond; fast toggle & edge IRQ | Millisecond-scale I2C round trip; no hardware PWM |
| **Prerequisites** | Pinmux (`default_fn` / `conflict_groups`) and level shifter | Parent I2C bus, expander power rail, `CONFIG_GPIO_PCA953X` |

When adding a control line next to an active peripheral, verify the candidate pin does not collide with `conflict_groups` or `mux_group_conflicts` on the active bus. If the base DTB assigns the pin to another function by default, check whether a prebuilt overlay frees it or whether a custom `user_overlay` is needed.

## Device Tree Enablement: `overlays=` Before `user_overlays=`

Check `branch_context.available_overlays` in `lookup --fields dt` first (specifying `--branch vendor` or `--branch edge` so `dt_label` and `default_status` resolve cleanly). If a prebuilt `.dtbo` enables the target PWM or control block, add it to `overlays=` in `/boot/armbianEnv.txt`.

When writing a custom `.dts` for `user_overlays=`, first confirm the runtime overlay boundary holds (`boot_overlay_delivery != "signed_fit"`, live `dt_symbols_present == true`, and target kernel config drivers are `=y` or `=m`). Never guess `&pwmN` labels—they often differ between `vendor` and `edge` kernels—and always take the exact `dt_label` and `pinctrl_groups` `dt_pinctrl_phandles` from `lookup --fields dt`. Compile and install with `armbian-add-overlay`, noting that `#include <dt-bindings/...>` requires `cpp` and matching `linux-headers` on the board (otherwise inline raw numeric constants).

## Subsystem Engineering Notes

- **PWM:** Check level shifters (`TXS0108E` capacitive loading rounds fast PWM edges), `mux_group_conflicts`, and `CONFIG_PWM_ROCKCHIP` in the target `/proc/config.gz`.
- **SARADC:** Check `onboard_occupied` first because some Rockchip SARADC channels sample board `hw_id` resistors and must not be repurposed. Read raw counts from `/sys/bus/iio/devices/iio:device*/in_voltage*_raw`, and strictly stay within the SoC ADC analog ceiling (typically 1.8 V on RK35xx—use a resistor divider for higher voltages).
- **Fan, LEDs, and Keys:** Inspect `onboard_controls` in `--fields occupied` and `dt_discrepancies`. Lines owned by `pwm-fan`, `gpio-leds` (`/sys/class/leds/`), or `gpio-keys` (`/proc/bus/input/devices`) will report `EBUSY` in `gpioinfo` unless released or accessed through their kernel class interface.
- **RTC:** Check `onboard_occupied` (`PCF8563` or equivalent) so external I2C hardware never collides with the RTC address, and verify backup coin-cell polarity before powering.
- **Hardware Watchdog:** Query `--fields system-traits` to inspect the board's `watchdog` entry (`dt_label`, `default_status`, driver). Enabling a hardware watchdog in production protects unattended edge deployments, but once `/dev/watchdog0` is opened by `systemd` (`RuntimeWatchdogSec`) or a custom daemon, failing to pet it within the timeout or closing it without the magic-close sequence forces a hard reset.

## Resolving `gpiochipN` and `pwmchipN` via MMIO Anchors

Never assume `/dev/gpiochip0` or `/sys/class/pwm/pwmchip0` stays fixed across reboots or kernel branches:

- **Native SoC GPIO:** Match `controllers[*].mmio` from `lookup --fields dt` against `controller_nodes.gpiochips` from `probe`, `readlink -f /sys/bus/gpio/devices/gpiochip*` (matching `<mmio>.gpio`), or `.../of_node` (matching `gpio@<mmio>`).
- **I2C Expander GPIO:** Match `<i2c-mmio>` plus bus address (`<bus>-00<addr>`) in `probe` `controller_nodes.gpiochips` (`label` / `sysfs_path`).
- **PWM chip:** Match `controllers[*].mmio` against `readlink -f /sys/class/pwm/pwmchip*/device`.
- **Verify consumer state before driving:** Run `gpioinfo` (read-only) to confirm the exact line offset reads `[unused]` before requesting it, and check `packages.versions` from `probe` (`libgpiod2` v1 vs `libgpiod3` v2) so generated C/Python code uses the matching `libgpiod` API.

## Verification and Application Integration

Verify voltages safely (multimeter or scope) before connecting actuators, confirm toggle or PWM edges, and re-verify any sibling bus in the same `conflict_groups` to prove zero regression. In userspace services, bind by chip label or `udev` `KERNELS=="<mmio>.*"` rules, implement debounce and edge-IRQ loops on `soc_pad` lines, and keep `io_expander` calls at low rates compatible with I2C latency.
