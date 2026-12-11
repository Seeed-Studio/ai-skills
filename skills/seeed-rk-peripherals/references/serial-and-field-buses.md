---
schema_version: "2.0.0"
topic_id: serial-and-field-buses
skill: seeed-rk-peripherals
title: I2C, SPI, UART, and CAN Bus Bring-Up
covers_journeys:
  - UJ-1
  - UJ-15
peripheral_queries:
  - "--connector <id> --interface i2c --fields pins"
  - "--connector <id> --interface spi --fields dt"
  - "--connector <id> --interface uart --fields dt"
  - "--connector <id> --interface can --fields dt"
decision_axes:
  - branch_dt_label_and_debug_uart
  - prebuilt_vs_spidev_user_overlay
  - mux_group_and_level_shifter_limits
  - prerequisites_and_dip_switches
  - mmio_to_dev_resolution
interfaces:
  - i2c
  - spi
  - uart
  - can
---

# I2C, SPI, UART, and CAN Bus Bring-Up

Use this guide to bring up I2C, SPI, UART, and CAN buses on Seeed Rockchip boards (`UJ-1`,
`UJ-15`), preserve the debug console, resolve `vendor`/`edge` DT differences, synthesize
`spidev` or bus `user_overlays`, and map MMIO controllers to live `/dev/*` nodes.

## 1. Scope, Branch Disambiguation, and Prerequisite Chain

1. Lock `(board, revision)` and query both `--fields pins` and `--fields dt` with
   `--connector <conn> --interface <i2c|spi|uart|can>`.
2. If `branch_disambiguation_required` is `true` and `--image` was omitted, ask or run
   `cli.py probe` to lock `vendor` vs `edge` before giving DT labels or Kconfig checks.
3. Inspect `board_resources.prerequisites` and `prerequisite_summary`:
   - Confirm upstream switched power rails (`--fields power`), I2C buffers (`TCA9801`),
     level shifters (`TXS0108E`), and physical DIP switches (`hardware_condition`) are set
     to route the bus to the connector.
   - Check `conflict_groups` (shared across connectors), `mux_group_conflicts` (mutually
     exclusive pinmux groups on the same SoC controller), and `onboard_occupied` (never
     collide with internal EEPROM/RTC/codec/PD devices).

## 2. DT Enablement: `overlays=` Before `user_overlays=`

1. **Check prebuilt `overlays=` first:** Inspect `image_dt_context.dt_overlay_contract.available_overlays`
   in `lookup --fields dt`. If a matching `.dtbo` exists, enable it via `overlays=` in
   `/boot/armbianEnv.txt`.
2. **Custom `user_overlays=` (e.g., `spidev` or custom `mux_group`):**
   - Run the `AD-15` check first: verify `boot_overlay_delivery != "signed_fit"`,
     `dt_symbols_present == true`, and all required `kernel_configs` (`CONFIG_I2C_CHARDEV`,
     `CONFIG_SPI_ROCKCHIP`, `CONFIG_SPI_SPIDEV`, `CONFIG_SERIAL_8250_DW`,
     `CONFIG_CAN_ROCKCHIP` / `CONFIG_CAN_ROCKCHIP_CANFD`) are `y` or `m`.
   - Use exact `dt_label_by_branch`, `dt_pinctrl_phandles`, and `dt_binding_notes` from
     `lookup --fields dt` (do not guess `&spiN` or `&i2cN` pinctrl names).
   - Install with `armbian-add-overlay`. Remember that `.dts` files using
     `#include <dt-bindings/...>` require `cpp` and matching `linux-headers` on target.

## 3. Bus-Specific Engineering Rules

### I2C
- **Address & bus isolation:** Check `onboard_occupied` before connecting devices on shared
  buses, and verify `active_path_constraints` (`TXS0108E` weak internal pull-ups or
  `TCA9801` offset side). Excess bus capacitance or stacked external pull-ups can cause
  NACKs or slow rising edges; drop clock speed or shorten leads if errors appear.
- **Userspace access:** Verify `CONFIG_I2C_CHARDEV=y|m` and `/dev/i2c-N` creation.

### SPI (`spidev` Pattern)
- Enabling an SPI controller node alone only creates the master; userspace `/dev/spidevB.C`
  requires a child device node under the SPI controller in the overlay (for example,
  `compatible = "rohm,dh2228fv"` or a kernel-supported `spidev` binding with `reg = <0>;`
  and `spi-max-frequency = <...>;`), plus `pinctrl-0` combining bus pins and chip-select
  phandles noted in `dt_binding_notes`.
- Honor `active_path_constraints.max_freq_hz` when level shifters sit in the SPI path.

### UART & Debug Console Preservation (`UJ-15`)
- **Never hijack the active console UART:** Check `dt_label_by_branch` (debug UARTs often
  use `&fiq_debugger` on `vendor` vs `&uartN` on `edge`), `dt_discrepancies`, and
  `cli.py probe` `boot_and_storage.cmdline` (`console=...`).
- If a user needs bidirectional field communication while keeping the debug port usable:
  select a non-console UART connector, or explicitly warn if disabling `fiq_debugger`
  removes serial console access.
- Match peer signaling levels (3.3 V TTL vs external RS-232/RS-485 transceiver) and verify
  flow-control / RS-485 DE-RE direction timing against project response-time budgets.

### CAN / CAN-FD
- Check `pins` and `active_path_constraints` to confirm whether the connector exposes raw
  logic-level `CAN_TX`/`CAN_RX` (requiring an external CAN transceiver such as TJA1050/SN65HVD230
  before connecting to a CAN bus!) or a transceiver-buffered bus.
- Check `kernel_configs` across branches: `vendor` and `edge` can use different Kconfig
  symbols (e.g., `CONFIG_CAN_ROCKCHIP` vs `CONFIG_CAN_ROCKCHIP_CANFD`).

## 4. Dynamic `/dev/*` Resolution via MMIO Anchors (`AD-13`)

Bus numbers shift when overlays or kernel branches change. Always map the controller's
`mmio` string from `lookup --fields dt` (`controllers[*].mmio`) to the live system node:

- **I2C (`/dev/i2c-N`):** Match `probe` `controller_nodes.i2c` `sysfs_path` containing
  `<mmio>` or check `readlink -f /sys/bus/i2c/devices/i2c-*/device` (or parent platform node).
- **SPI (`/dev/spidevB.C`):** Match `probe` `controller_nodes.spi` or
  `/sys/class/spi_master/spi*/device` containing `<mmio>` to find bus `B`, then check
  `/sys/bus/spi/devices/spiB.C`.
- **UART (`/dev/ttySN`):** Match `probe` `controller_nodes.tty` `device_path` or
  `/sys/class/tty/ttyS*/device` containing `<mmio>`.
- **CAN (`canN`):** Match `/sys/class/net/can*/device` containing `<mmio>`, then bring up
  with `ip link set canN type can bitrate <bps>`.

## 5. External Handshake Verification (`UJ-1`, `UJ-15`)

1. Verify physical idle levels and baud/clock rates (short loopback first if safe, then
   real peer device).
2. Confirm an attributable external response (I2C register read matching datasheet ID, SPI
   MISO echo/ID, UART peer ACK within deadline, or CAN frame ACK) and verify the debug
   console remains responsive.

## 应用集成与持续负载

Synthesize runnable userspace `i2c-dev` (`smbus2`/ioctl), `spidev`, `termios`/RS-485, and
SocketCAN (`python-can`/netlink) code anchored to the resolved MMIO `/dev/*` nodes:

- Bind `/dev/i2c-N`, `/dev/spidevB.C`, `/dev/ttySN`, or `canN` via `udev` `KERNELS=="<mmio>.*"`
  symlinks or runtime sysfs discovery, and configure group permissions (`i2c`, `spi`, `dialout`).
- Enforce `active_path_constraints.max_freq_hz` caps, preserve the active debug console UART
  from `boot_and_storage.cmdline`, and build CRC/framing, non-blocking `poll`/`epoll`, and
  timeout/disconnect recovery directly into the driver or application loop.
