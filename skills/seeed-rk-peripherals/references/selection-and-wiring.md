---
topic_id: selection-and-wiring
skill: seeed-rk-peripherals
title: Cross-Interface Port Selection, Electrical Boundaries, and Wiring
covers_journeys:
  - UJ-1
  - UJ-2
  - UJ-15
peripheral_queries:
  - "--fields summary"
  - "--connector <id> --interface <iface> --fields pins"
  - "--fields power"
  - "--fields occupied"
decision_axes:
  - board_revision_scope
  - voltage_level_and_shifters
  - conflict_groups_and_mux_group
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
  - storage
---

# Cross-Interface Port Selection, Electrical Boundaries, and Wiring

Use this guide to choose the safest connector on a Seeed Rockchip board, check voltage
domains and active path constraints, resolve shared-bus conflicts, and verify physical
prerequisites before connecting or powering external hardware.

## 1. Scope Binding and Cross-Board Isolation

Never recommend pins, voltages, or connectors from memory or from another board that uses
the same SoC:

1. Require an explicit `board` and `revision` (plus `image` branch when DT/driver details
   differ). If omitted, run `cli.py lookup --fields summary` to inspect candidates or run
   `cli.py probe` on the target board.
2. Inspect `not_applicable_to` in `--fields summary`. It lists both archived same-SoC
   siblings (`archived: true`, with `<differentiator>`) and known unarchived variants
   (`archived: false`). Never carry over connector pinouts, EEPROM buses, or expander
   offsets across siblings.
3. If `cli.py lookup` returns `status="not_found"` with `not_applicable_isolation` or
   `status="ambiguous_hard_block"`, stop the actions listed in `block_actions` and ask the
   single `minimal_discriminating_check`. If `support_state="excluded"`, stop `block_actions`
   and report `data.exclusions[*].reason`. For boards not in the catalog, do not extrapolate
   pinouts; still assist via `--soc <soc> --fields summary`, live `probe` or sysfs
   inspection, user schematics, and portable Linux software design.

## 2. Minimal Query Sequence for Port Selection

1. **Discover available connectors and controls:**
   ```bash
   python3 -I -S scripts/cli.py lookup --board <board> --revision <rev> --fields summary
   ```
2. **Filter candidate connector(s) by interface (`<= 15 KB`):**
   ```bash
   python3 -I -S scripts/cli.py lookup --board <board> --revision <rev> \
     --connector <conn> --interface <iface> --fields pins
   ```
   With `--interface`, `header_pins` returns only pins matching the interface plus power/GND
   reference pins and any pins linked via `conflict_groups`.
3. **Check shared/switched power rails (`<= 15 KB`) and internal reservations:**
   ```bash
   python3 -I -S scripts/cli.py lookup --board <board> --fields power
   python3 -I -S scripts/cli.py lookup --board <board> --fields occupied
   ```

## 3. Electrical Boundaries and Active Level Shifters

Check `voltage_nominal`, per-pin `voltage`, and `active_path_constraints` in `--fields pins`:

- **Logic-level compatibility:** If you pass `--peripheral <id>` and `cli.py lookup` flags
  `ambiguous_hard_block` for a logic-voltage mismatch (e.g., 1.8 V vs 3.3 V or 5 V), do not
  connect directly; require an external level shifter or a matching-voltage connector.
- **Auto-direction level shifters (such as `TXS0108E`):**
  - Integrated weak pull-ups (~10 kOhm) and edge-rate accelerators are sensitive to heavy
    capacitive loads, long unshielded cables, and strong external pull-downs/pull-ups.
  - High-speed push-pull buses (SPI, high-rate UART, I2S) degrade first when cable
    capacitance increases; keep leads short and honor `max_freq_hz` in
    `active_path_constraints`.
  - When driving an external pull-down or optocoupler input, verify the external sink/source
    load does not fight the one-shot edge accelerator and cause oscillation.
- **Directional level shifters (such as `SN74LVC1T45`) and I2C bus buffers (`TCA9801`):**
  - Directional shifters have fixed A->B or B->A signal flow; never swap input/output roles.
  - `TCA9801` uses an offset-voltage low-level threshold on one side; do not cascade two
    offset-side ports together, and check `hardware_condition` if gated by a mux or DIP switch.
- **Default open / unpopulated paths (`nc_by_default`):**
  - Pins marked `default_state="nc_by_default"` may be isolated by a board mux, DIP switch,
    or unrouted expander/option unless prerequisites are satisfied. Verify `notes` and
    `prerequisite_summary` before assuming continuity.

## 4. Power Budgets and Switched Rails (`--fields power`)

`lookup --fields power` separates **DVFS rails** (`dvfs_rails`: CPU/GPU/NPU/DDR) from
**application-relevant peripheral rails** (`switched_peripheral_rails`) while intentionally
excluding fixed always-on system supplies:

- Verify `connector.power_rails[*].max_current_ma` against the external device's peak/inrush
  current (motors, cellular modems, NVMe drives, and USB hubs often exceed header 3.3 V
  limits and need dedicated supply or the board's switched power rail).
- Check `shared_connectors` on `switched_peripheral_rails`: toggling or suspending a rail
  for one connector can drop power to another port sharing the same regulator.
- Check `suspend_policy` and `enable_gpio` / `active_state` when designing for sleep/wake
  or power cycling.

## 5. Conflict Groups, `mux_group`, and Upstream Prerequisites

Before locking a wiring plan, check three distinct conflict layers:

1. **`conflict_groups` (Board-level net sharing):** Returned in `--fields pins`. Multiple
   connectors or onboard devices can share the same physical bus or pin net (severity
   `hard` vs `warning`). If a peer device is active on that net, verify address/CS isolation
   or pick an unshared controller.
2. **`mux_group_conflicts` (SoC-level IOMUX exclusivity):** Returned in `--fields dt`.
   A single SoC controller (e.g., an SPI, I2C, PWM, or SAI block) can expose multiple pin
   groups (`m0`, `m1`, ...). You cannot mix signals from `m0` and `m1` on the same
   controller simultaneously, nor bind two connectors to different `mux_group`s of that
   controller at the same time.
3. **`onboard_occupied` vs. `onboard_controls`:** Returned in `--fields occupied`.
   Never repurpose `onboard_occupied` buses/addresses (EEPROM, RTC, codec, PD controller,
   Wi-Fi/BT). `onboard_controls` (user LEDs, buttons, DIP switches, fan) are user-facing
   but check whether a kernel driver already claims them.
4. **`prerequisite_summary` & `board_resources.prerequisites`:** Check upstream power
   rails, I2C expanders, clocks, reset hogs, and physical DIP switches (`hardware_condition`)
   required before the target connector becomes electrically active.

## 6. Using Generated Wiring Diagrams (`assets/wiring/*.svg`)

`assets/wiring/<board>-<rev>-<connector>.svg` files are generated solely for `pin_header`
connectors (`fpc_ribbon`, `expansion_slot`, and `standard_port` do not generate SVGs):

- Confirm the exact `<board>-<rev>-<connector>` prefix in the SVG filename matches your
  locked scope.
- Read the SVG color legend:
  - **Power** (red fill) and **GND** (dark fill)
  - **SoC Pad** (green fill) vs. **IO Expander** (purple fill, accessed via I2C expander
    rather than fast native SoC GPIO)
  - **NC by default** (dashed grey circle)
  - **`[!]` badge** on pin label: indicates membership in a `conflict_group` requiring a
    shared-net check in `--fields pins`.

## 应用集成与持续负载

Carry the verified port selection, level-shifter `max_freq_hz` and pull-up limits,
switched-rail current and `suspend_policy` behavior, and `conflict_groups` /
`mux_group_conflicts` constraints directly into your application architecture:

- Parameterize bus bitrates, transaction timeouts, power-cycling/settle delays, and
  multi-interface scheduling around shared rails and shared buses.
- Convert `controllers[*].mmio` anchors into durable `udev` symlinks or runtime sysfs
  discovery so application code never depends on hardcoded `/dev/*` bus numbers.
- Design protocol framing, retry/recovery, and sustained-load benchmarks against the verified
  hardware margins before claiming Layer 4 validation.
