---
schema_version: "2.0.0"
topic_id: selection-and-wiring
skill: seeed-rk-peripherals
title: Cross-Interface Port Selection, Electrical Boundaries, and Wiring
covers_journeys:
  - UJ-2
  - UJ-15
peripheral_queries:
  - "--fields summary"
  - "--target <id> --interface <iface> --fields pins"
  - "--fields power"
  - "--fields occupied"
decision_axes:
  - board_revision_scope
  - voltage_level_and_part_limits
  - conflict_groups_and_mux_groups
  - power_rail_budget
  - prerequisite_and_dip_conditions
interfaces:
  - gpio
  - pwm
  - adc
  - i2c
  - spi
  - uart
  - can
  - i2s
  - mipi_csi
  - mipi_dsi
  - pcie
  - usb
  - sdio
  - ethernet
---

# Cross-Interface Port Selection, Electrical Boundaries, and Wiring

Choose a port by proving electrical, conflict, and power feasibility before picking pin numbers. Hardware bugs on expansion boards usually come from overlooking a level shifter on the PCB, sharing a bus with an onboard IC, or starving a switched rail—not from mistyping a header index.

## Scope Isolation Across Sibling Boards

Boards built on the same Rockchip SoC still route different I2C expanders, level shifters, EEPROMs, and header banks. Inspect `sibling_boards` in `--fields summary` and never reuse pinouts or quirk workarounds across boards or unverified PCB revisions. If a board is absent from `catalog.json` or `cli.py lookup` returns `status: "blocked"`, stop any physical wiring or flashing recommendations and ask the single question in `disambiguation_check`, while still offering `--soc <soc> --fields summary` context, live target inspection, user-schematic review, or portable MMIO-anchored software patterns.

## Targeted Query Pattern

Start broad only once to discover target IDs, then narrow by target and interface so payloads stay focused:

```bash
python3 <skill-dir>/scripts/cli.py lookup --board <board> --revision <rev> --fields summary
python3 <skill-dir>/scripts/cli.py lookup --board <board> --revision <rev> --target <target-id> --interface <iface> --fields pins
python3 <skill-dir>/scripts/cli.py lookup --board <board> --revision <rev> --target <target-id> --fields power
python3 <skill-dir>/scripts/cli.py lookup --board <board> --revision <rev> --fields occupied
```

## Electrical Physics and Level-Shifter Limits (`part_limits`)

Inspect `voltage_mv`, `nc_by_default`, and `part_limits` in `--fields pins`. Signal paths through onboard translator ICs obey specific electrical behavior rather than acting as ideal wire:

- **Match logic voltage directly:** Never wire a 5 V or 3.3 V peer into a 1.8 V SoC bank without shifting, and verify whether header logic runs at 1.8 V vs 3.3 V before applying power.
- **Auto-direction shifters (`TXS0108E`):** Weak internal pull-ups (~10 kOhm) and edge-rate one-shot accelerators are sensitive to stray capacitance, long unshielded leads, and strong external pull-ups or pull-downs. High-speed push-pull signals (SPI, fast UART, I2S) distort first; keep wires short, honor `part_limits` frequency/capacitance ceilings, and verify optocoupler or pull-down loads cannot trigger oscillation.
- **Directional translators (`SN74LVC1T45`) and offset I2C buffers (`TCA9801`):** Directional buffers enforce fixed A-to-B or B-to-A signal flow and cannot swap RX/TX roles. `TCA9801` raises its low-level threshold on the offset side; never cascade two offset-side ports together, and check `hardware_condition` when a mux or DIP switch gates the path.
- **Default disconnected pins (`nc_by_default`):** Pins marked `nc_by_default` often sit behind an unpopulated resistor option, board mux, or DIP switch (`hardware_condition`). Confirm `notes` and `prerequisite_summary` before assuming continuity.

## Three Conflict Layers and Prerequisite Ordering

Before locking a connector plan, clear all three hardware collision layers plus upstream prerequisites:

1. **`conflict_groups` (`--fields pins`):** Multiple connectors or onboard devices can physically share the same net (`severity`: `hard` or `warning`). If a peer occupies that net, confirm chip-select/address isolation or move to an unshared controller.
2. **`mux_group_conflicts` (`--fields dt`):** A single SoC controller (I2C, SPI, PWM, SAI) may expose alternate IOMUX groups (`m0`, `m1`, ...). You cannot mix pins from `m0` and `m1` on one controller or assign two connectors to different groups of that controller simultaneously.
3. **`onboard_occupied` vs `onboard_controls` (`--fields occupied`):** Never collide with `onboard_occupied` addresses or lines (EEPROM, RTC, audio codec, Type-C PD controller, Wi-Fi/BT). `onboard_controls` (user LEDs, keys, DIP switches, fan) are accessible, though a kernel driver (`gpio-leds`, `gpio-keys`, PWM fan) may already own the line.
4. **`board_resources.prerequisites` (`--fields dt` / `prerequisite_summary`):** Returned in topological dependency order—verify switched power rails, I2C expanders, external clock buffers, reset hogs, and physical DIP switches (`hardware_condition`) are active before expecting electrical output.

## Power Budgets (`--fields power`)

`lookup --fields power` separates **DVFS rails** (`dvfs_rails`: CPU/GPU/NPU/DDR) from **peripheral rails** (`switched_peripheral_rails`). Compare external peak and inrush current (motors, cellular modems, NVMe SSDs, USB hubs) against connector rail limits so peripherals do not brown out the board. Inspect `shared_targets` and `suspend_policy` on switched rails: disabling or suspending a rail for power saving can drop power to every sibling connector sharing that regulator.

## Generated Pinout SVGs (`assets/wiring/*.svg`)

`assets/wiring/<board>-<rev>-<target>.svg` diagrams are generated for `pin_header` targets (FPC ribbons, expansion slots, and standard ports do not generate SVGs). Confirm the filename matches your locked board, revision, and target. On the diagram, red indicates power, dark indicates GND, green indicates fast native `soc_pad` pins, purple indicates slower `io_expander` lines behind I2C, dashed grey circles indicate `nc_by_default`, and `[!]` badges flag membership in a `conflict_groups` entry.

## Carrying Wiring Constraints Into Software

Translate verified electrical and topology limits straight into code parameters: cap SPI/I2C clock speeds to `part_limits`, avoid fast software bit-banging on purple `io_expander` pins, insert settle delays after toggling switched rails, schedule transactions cleanly across shared buses, and anchor device discovery to `controllers[*].mmio` rather than fragile bus indices.
