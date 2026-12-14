---
schema_version: "2.0.0"
topic_id: serial-and-field-buses
skill: seeed-rk-peripherals
title: I2C, SPI, UART, and CAN Bus Bring-Up
covers_journeys:
  - UJ-15
peripheral_queries:
  - "--target <id> --interface i2c --fields pins"
  - "--target <id> --interface spi --fields dt"
  - "--target <id> --interface uart --fields dt"
  - "--target <id> --interface can --fields dt"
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

Use this guide to bring up I2C, SPI, UART, and CAN/CAN-FD buses, keep the debug serial console intact, author `spidev` or controller `user_overlays`, and bind durable MMIO-anchored software interfaces.

## Lock Branch Scope and Clear Prerequisites First

1. Run `lookup` with `--board <board> --revision <rev> --target <id> --interface <i2c|spi|uart|can>` for both `--fields pins` and `--fields dt`. If `branch_disambiguation_required` is `true`, lock `vendor` or `edge` (from user input or `cli.py probe`) before trusting DT labels or driver configs.
2. Check `board_resources.prerequisites` and `prerequisite_summary`: switched power rails (`--fields power`), I2C buffers (`TCA9801`), level shifters (`TXS0108E`), and physical DIP switches (`hardware_condition`) must route signals cleanly before kernel probing can succeed.
3. Clear `conflict_groups`, `mux_group_conflicts` (`m0` vs `m1` on the same controller), and `onboard_occupied` (never collide with internal EEPROM, RTC, codec, or PD devices).

## DT Enablement: `overlays=` vs. Custom Overlays

Check `branch_context.available_overlays` in `lookup --fields dt` first and use `overlays=` in `/boot/armbianEnv.txt` whenever a built-in `.dtbo` fits. When writing a custom overlay (`user_overlays=`), verify the runtime overlay gate first (`boot_overlay_delivery != "signed_fit"`, live `dt_symbols_present == true`, and target `/proc/config.gz` has the controller/chardev driver as `=y` or `=m`), then target the exact branch `dt_label` and `dt_pinctrl_phandles` from `lookup --fields dt`. Compile and install via `armbian-add-overlay`, keeping in mind `#include <dt-bindings/...>` needs `cpp` and `linux-headers` on target.

## Bus-Specific Engineering Rules

### I2C
Check `onboard_occupied` addresses before wiring external slaves on shared buses, and inspect `part_limits` on `TXS0108E` or `TCA9801` buffers. Excess wire capacitance or stacked pull-ups produce NACKs or sluggish rising edges—lower `clock-frequency` or shorten wiring if waveforms round off. Ensure `CONFIG_I2C_CHARDEV` is `y`/`m` for `/dev/i2c-N`.

### SPI (`spidev` Child-Node Pattern)
Enabling `&spiN` (`status = "okay"`) only instantiates the kernel master controller; Linux will not create `/dev/spidevB.C` without a bound protocol child node. Add a child node inside your `.dts` overlay matching kernel `spidev` allowlists (e.g., `compatible = "rohm,dh2228fv"; reg = <C>; spi-max-frequency = <...>;`) matching the hardware chip-select index `C`, along with an explicit `pinctrl-0` override combining the bus and CS phandles from `dt_binding_notes` whenever the SoC `.dtsi` defaults to another mux group. Cap `spi-max-frequency` to `part_limits` when a level shifter sits in the signal path, and confirm `CONFIG_SPI_ROCKCHIP` + `CONFIG_SPI_SPIDEV` in target kernel config.

### UART and Debug Console Preservation
Never repurpose the active boot/debug console UART without warning the user. Debug consoles commonly bind to `&fiq_debugger` on `vendor` vs `&uartN` on `edge` (shown in `dt_label` and `dt_discrepancies`), and `probe` reports the active console in `boot_and_storage.cmdline` (`console=...`). When a design requires field serial communication while preserving debug access, choose a non-console UART connector—or warn clearly if reclaiming `fiq_debugger` drops serial console output. Verify voltage levels (3.3 V TTL vs external RS-232/RS-485 transceivers) and DE/RE turnaround timing for RS-485.

### CAN and CAN-FD
Inspect `--fields pins` and `part_limits` carefully: many board headers expose raw 3.3 V logic-level `CAN_TX`/`CAN_RX` rather than differential CANH/CANL, which requires an external CAN transceiver before touching a live CAN bus. Prefer a native 3.3 V transceiver (such as `SN65HVD230` or `TCAN330`) or a dual-supply transceiver whose `VIO` pin is tied to 3.3 V (such as `TJA1051T/3`); if using a single-supply 5 V transceiver without `VIO` (such as `TJA1050`), level-shift `RXD` from 5 V down to 3.3 V. Check `/proc/config.gz` on target because `vendor` and `edge` kernels can split between `CONFIG_CAN_ROCKCHIP` and `CONFIG_CAN_ROCKCHIP_CANFD`.

## Resolving Live `/dev/*` Nodes via MMIO Anchors

Controller numbering shifts across boots and overlays, so resolve live device nodes from `controllers[*].mmio` (`lookup --fields dt`) against `probe` `controller_nodes` or target sysfs:

- **I2C (`/dev/i2c-N`):** Match `<mmio>` in `controller_nodes.i2c` `sysfs_path` or `readlink -f /sys/bus/i2c/devices/i2c-*/device`.
- **SPI (`/dev/spidevB.C`):** Match `<mmio>` in `controller_nodes.spi` or `/sys/class/spi_master/spi*/device` to find bus `B`, then verify `/sys/bus/spi/devices/spiB.C`.
- **UART (`/dev/ttySN`):** Match `<mmio>` in `controller_nodes.tty` `device_path` or `/sys/class/tty/ttyS*/device`.
- **CAN (`canN`):** Match `<mmio>` in `/sys/class/net/can*/device`, then configure bitrate via `ip link set canN type can bitrate <bps>`.

## Handshake Verification and Application Design

Structure bring-up verification progressively before connecting live field hardware: check idle logic levels, run a concrete non-destructive local test first (such as a temporary TX–RX loopback/echo within the application's latency budget on UART/SPI, or a bus/ID probe on I2C), then confirm an attributable external peer response (ID register read, echo, peer reply, or CAN ACK), and verify that the active debug console remains responsive after any overlay or pinmux change. For production services (`smbus2`, `spidev`, `termios`, SocketCAN), install `udev` rules matching `KERNELS=="<mmio>.*"`, grant group membership (`i2c`, `spi`, `dialout`), honor `part_limits` speed caps, and build CRC checking, `poll`/`epoll`, and disconnect recovery into the loop.
