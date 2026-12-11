---
name: seeed-rk-peripherals
description: |
  Use when selecting, wiring, enabling via Device Tree overlays, programming, or diagnosing
  hardware interfaces on Seeed Rockchip Armbian boards (GPIO, I2C expander, PWM, SARADC, I2C,
  SPI, UART, CAN, I2S/audio, MIPI CSI/DSI, HDMI/DP, PCIe, Mini-PCIe, USB-C/Hub, Ethernet,
  storage, power/DVFS rails, onboard controls). Trigger on connector pinouts, level shifters,
  bus conflicts, overlays=/user_overlays= configuration, dynamic /dev/* resolution, persistent
  udev/systemd device binding, writing or debugging hardware-facing C/Python/Rust applications,
  adapting peripherals not in the catalog, frame-drop/hardware triage, or preparing handoff.json.
---

# Seeed RK Peripherals

Combine verified hardware facts from `scripts/cli.py` with your embedded Linux and software
engineering expertise, user code, datasheets, and live observations to solve hardware bring-up
problems and build reliable hardware-facing applications on Seeed Rockchip Armbian boards.
Device Tree (DT) labels, electrical limits, and pin mappings come from the catalog—never from
memory.

## How to Use This Skill

| Source | What It Provides |
| --- | --- |
| **`cli.py` (verified facts — never guess)** | Board/revision pinouts, voltages, level shifters (`active_path_constraints`), switched/DVFS rails, `conflict_groups`, `mux_group_conflicts`, `onboard_occupied`, `dt_discrepancies`, `board_resources.prerequisites`, branch `dt_label_by_branch` and `dt_pinctrl_phandles`, `available_overlays`, `kernel_configs`, MMIO anchors (`controllers[*].mmio`), and live target `probe` state. |
| **Your engineering knowledge (actively synthesize)** | Translating electrical/shifter limits into software parameters (max SPI/I2C clock, avoiding fast toggles/PWM on `io_expander` pins, power/reset settle delays), writing runnable C/Python/Rust code (`libgpiod` v1/v2, `i2c-dev`, `spidev`, `termios`, SocketCAN, V4L2/GStreamer, ALSA, IIO, sysfs PWM), authoring `.dts` overlays, durable MMIO-keyed `udev` rules or runtime sysfs discovery, external datasheet adaptation, and end-to-end hardware-software debugging. |

## Scope and Safety Rules

1. **Exact scope without stalling:** Bind pinouts, wiring, electrical claims, and branch DT
   labels to an exact board and revision—and to an `image` branch (`vendor` or `edge`) when DT
   or driver details vary. If board or revision is missing, still provide parameterized
   architecture, protocol design, or datasheet checks alongside the single question needed to
   lock scope.
2. **Cross-board isolation:** Never extrapolate pinouts, EEPROM buses, or DT quirks across
   boards sharing the same SoC (check `not_applicable_to`). If a board is not in the catalog,
   do not provide wiring instructions; state the isolation boundary, and still assist via
   `--soc <soc> --fields summary`, live `probe` or sysfs inspection, user-supplied schematics,
   and portable Linux software design.
3. **Honest evidence states:** Distinguish four layers: (1) schematic and datasheet
   (`documented`), (2) Armbian DT and Kconfig baseline, (3) target read-only snapshot (`cli.py probe`
   or sysfs), and (4) physical external I/O observation (`validated`). Never present `documented`,
   `unverified`, or `stale_needs_retest` configurations as `validated`. Treat `documented`
   catalog facts as a reliable baseline for drafting overlays and code, paired with a Layer 4
   verification step.
4. **Preconditions before active I/O or boot writes:** Before running active bus probes or
   output-driving commands (`i2cdetect`, `i2cset`, `gpioset`, `spidev_test`, `cansend`),
   confirm logic voltages, `conflict_groups`, `onboard_occupied`, and `prerequisites` (and ask
   confirmation before state-mutating or output-driving commands). Before boot or OTA writes
   (`fw_setenv`, `armbian-ota`, `/boot/armbianEnv.txt`), verify overlay gates and recovery paths.

## Workflow

Invoke `cli.py` using its skill directory path (`python3 <skill-dir>/scripts/cli.py ...`)
rather than assuming the current working directory is the skill root.

### 1. Identify Environment and Lock Scope

- **On the target board, over SSH, or with a user-provided snapshot:** Collect a read-only `2.0.0`
  snapshot and reconcile it against `catalog.json` on the host:
  ```bash
  # Direct on target board (with local skill copy):
  python3 <skill-dir>/scripts/cli.py probe --timeout 10 --output /tmp/probe-snapshot.json --reconcile

  # Zero-install over SSH pipe from host -> reconcile on host:
  ssh <board> python3 - < <skill-dir>/scripts/probe.py --timeout 10 > /tmp/probe-snapshot.json
  python3 <skill-dir>/scripts/cli.py reconcile --probe /tmp/probe-snapshot.json
  ```
  - **Discard `status="host_mismatch"` (`HOST_MISMATCH`):** `/proc/device-tree/compatible` was
    missing, unreadable, or empty (development host or unsupported platform); `probe.py` exits `2`
    with zero executed commands, and `cli.py reconcile` blocks with `HOST_MISMATCH`.
  - **Confirm identity and revision:** `cli.py reconcile` matches `identity.compatible`,
    `os_and_image.armbian_release.BOARD`, and generic `identity.nvmem_devices` against catalog
    `root_compatible` and `identity_eeprom`; always confirm PCB revision via silkscreen when
    `revision_disambiguation_required` is `true`.
  - **Check wrappers and system state:** Read each field's `{value, state, source}` wrapper
    (`observed` vs `not_present`, `permission_denied`, `unknown`) rather than null values.
    Inspect `os_and_image.kernel_release`, `os_and_image.kernel_config` (`/proc/config.gz`
    readability), `armbian_release.BRANCH`, `boot_and_storage.cmdline`,
    `boot_and_storage.armbian_env`, `devicetree_and_drivers.dt_symbols_present` and
    `loaded_modules`, `controller_nodes`, `internal_modules` (`devfreq`, `drm_accel`,
    `regulators`), and `packages.versions` (`libgpiod2` v1 vs `libgpiod3` v2 APIs).
- **On a development host:** Extract board, revision, branch, connector, or interface from the
  user's request, project configuration, or logs.

### 2. Query Verified Facts

```bash
python3 <skill-dir>/scripts/cli.py lookup --board <board> [--revision <rev>] \
  [--branch <vendor|edge>] [--target <id>] [--target-kind <connector|internal_module>] \
  [--interface <iface>] --fields <field>
```

| `--fields` | Returns |
| --- | --- |
| `summary` | Unified `targets` (connectors + SoC internal modules), `onboard_controls`, `branches`, and `sibling_boards` |
| `pins` | Filtered pins with `part_limits` and `functions`, `conflict_groups`, `dt_discrepancies`, `prerequisite_summary` |
| `dt` | 4-layer DT enablement: `controllers`, `internal_modules`, `pipelines`, `slot_allocations`, pinctrl, `prerequisites`, `branch_context` |
| `power` | `dvfs_rails` and `switched_peripheral_rails` with integer `_mv` voltages |
| `occupied` | `onboard_occupied` addresses/lines, `onboard_controls`, and `board_bridges` |
| `modules` | SoC `internal_modules` with branch `dt_label`, `default_status`, `opp_table`, `normal_rates_hz`, and `supply_rails` |
| `system-traits` | Boot media topology, watchdog, EEPROM, `hw_id`, and `observation_status` traits |
| `all` | Combined projection across all fields (avoid board-wide `--fields all` to stay within context budgets) |

- **Discover valid arguments:** Find boards, revisions, connectors, and internal modules in
  `references/SUPPORT.md` or via `--soc <soc> --fields summary`. Pass `--branch` as `vendor` or
  `edge` (`branch_disambiguation_required` is `true` when omitted). Valid `--interface` values:
  `gpio`, `pwm`, `adc`, `i2c`, `spi`, `uart`, `can`, `i2s`, `audio`, `mipi_csi`, `mipi_dsi`,
  `hdmi`, `dp`, `pcie`, `usb`, `sdio`, `ethernet`, `storage`, `rtc`, `led`, `key`, `fan`,
  `watchdog`, `gpu`, `npu`, `video_codec`, `rga`, `display`.
- **Context hygiene:** Keep routine static loads compact (`<= 40 KB` broad; `<= 15 KB` targeted
  with `--target <id> --interface <iface>`, single `internal_module`, or narrow `--fields` slices
  `power`/`system-traits`/`occupied`/`modules`).
- **Always inspect response fields:**
  - **Blocked or error responses:** Omitting `--board` (outside `--soc <soc> --fields summary`),
    passing an unknown board/revision, or omitting `--revision` on a multi-revision board returns
    `status="blocked"` (`BOARD_REQUIRED`, `REVISION_REQUIRED`, `UNKNOWN_BOARD`, `UNKNOWN_REVISION`,
    `BOARD_SOC_MISMATCH`) with `block_actions`, `candidates`, and `disambiguation_check` (exit `2`).
  - **Compaction, gaps, and conflicts:** Check `data._compacted_fields`, `data._budget_notice`,
    `gaps[]`, and `conflicts[]`; narrow with `--target`, `--interface`, and `--branch` if needed.
  - **Branch disambiguation:** Without `--branch`, branch-sensitive fields return `{"vendor": ...,
    "edge": ...}` maps; confirm `vendor` or `edge` before giving branch-specific DT labels.
  - **Discrepancies & multi-port conflicts:** Inspect `dt_discrepancies` (`pins`/`dt`). Across
    multi-peripheral designs, check `conflict_groups`, `mux_group_conflicts`, `slot_allocations`,
    `switched_peripheral_rails.shared_targets`, and `onboard_occupied`.

### 3. Synthesize and Solve by Task Type

Load the matching guide(s) from `## Reference Topics` for subsystem specifics, then execute the
relevant path(s):

- **A. Selection, Wiring, and External Peripheral Adaptation:** Check `board_resources.prerequisites`
  (dependency order: upstream rails -> clocks/expanders -> bridges/reset hogs), DIP switch
  `hardware_condition`, `active_path_constraints` (level-shifter clock/capacitance/pull-up
  limits), and `switched_peripheral_rails` current limits. For external modules not in the
  catalog (`unverified`), combine verified connector constraints with the module datasheet and
  your protocol/driver knowledge. Inspect `assets/wiring/<board>-<rev>-<connector>.svg` for
  `pin_header` connectors.
- **B. Device Tree Enablement (when DT or overlay changes are needed):** Prefer prebuilt
  `overlays=` (`available_overlays`) over custom `user_overlays=`. Enforce the runtime vs.
  build-time overlay gate (`AD-15`) on both `overlays=` and `user_overlays=`: do not use
  runtime overlays or `armbian-add-overlay` if `boot_overlay_delivery == "signed_fit"`,
  `dt_symbols_present` is `false`, or a required `CONFIG_*` is `n` (check `/proc/config.gz` on
  target if absent from catalog; treat missing/null `dt_symbols_present` on host or probe as
  unverified until confirmed on target). If a driver is `CONFIG_*=n` or runtime overlays are
  blocked, first evaluate whether a userspace driver (`i2c-dev`, `spidev`, `libgpiod`, `libusb`)
  or an already-enabled controller solves the goal immediately; otherwise record the blocker and
  assemble `.armbian/runs/<slug>/handoff.json` for `seeed-rk-system` (see
  `references/diagnostics-and-handoff.md`). For custom `.dts` overlays, use exact
  `dt_label_by_branch`, `dt_pinctrl_phandles`, `pipelines`, and `dt_binding_notes`; when branch
  `dtb_state == "absent"`, define the full DT node instead of a status-only phandle; if
  `requires_headers_for_includes` is `true` and `#include <dt-bindings/...>` is used, confirm
  `cpp` and matching `linux-headers` on target or inline numeric constants. After editing
  `/boot/armbianEnv.txt`, reboot, confirm `/proc/device-tree/<node>/status` is `"okay"`
  (checking for U-Boot `overlay_error` all-or-nothing rollback), and re-run `cli.py probe`.
- **C. Hardware Application Development and Durable Device Binding:** Do not infer `/dev/i2c-N`,
  `/dev/spidevB.C`, `/dev/gpiochipN`, `/dev/ttySN`, `/dev/pwmchipN`, or `/dev/videoN` numbers
  from connector labels. Map `controllers[*].mmio` against `controller_nodes` from `probe`
  (`i2c`, `spi`, `gpiochips`, `tty`, `net`), or inspect target sysfs directly (`readlink -f
  /sys/class/pwm/pwmchip*/device`, `/sys/bus/iio/devices/`, `media-ctl -p`,
  `/sys/bus/spi/devices/spiB.C`, and parent I2C MMIO plus address for expander `gpiochips`).
  Convert MMIO anchors into durable software bindings (`udev` `SYMLINK` rules keyed on
  `KERNELS=="<mmio>.*"` or runtime sysfs/chip-label discovery) and configure user groups
  (`gpio`, `i2c`, `spi`, `dialout`, `video`, `audio`). Generate runnable C/Python/Rust code
  honoring board constraints (`packages.versions` for `libgpiod` v1 vs v2, `max_freq_hz`,
  avoiding fast toggles/PWM on `io_expander` pins, preserving the active debug UART from
  `boot_and_storage.cmdline`, settle delays, timeouts, and ring buffers). On a development host
  without a live target, deliver complete code, `udev`/discovery logic, and target verification
  commands while keeping evidence labeled `documented` or `unverified`.
- **D. Active Verification and Symptom-Driven Troubleshooting:** Once voltage, `conflict_groups`,
  `onboard_occupied`, and `prerequisites` are confirmed (with user confirmation before driving
  outputs or mutating state), run targeted active tests (`i2cdetect -y`, `i2cget`,
  `spidev_test`, `gpioset`, `cansend`/`candump`, `v4l2-ctl --stream-mmap`, `aplay`/`arecord`, or
  the user's app) to confirm external physical I/O without regressing shared buses. For failure
  symptoms (I2C NACK, SPI all-`0x00`/`0xFF`, GPIO `EBUSY`, missing camera/NVMe, overlay rollback,
  frame drops, permission denied), isolate by layer: physical/prerequisites/DIP/power ->
  DT/overlay/`overlay_error` -> kernel driver/module/Kconfig -> permissions/userspace
  API/buffering.

## Reference Topics

Load only the guide(s) relevant to the current task (typically 1–2 for single-interface work, more
for multi-subsystem integration):

| Topic | When to Load |
| --- | --- |
| [Selection and Wiring](references/selection-and-wiring.md) | Port choice, level shifters, `--fields power` budgets, `conflict_groups`, DIP switches and prerequisites, `assets/wiring/*.svg` |
| [GPIO, PWM, and Controls](references/gpio-pwm-and-controls.md) | Native GPIO vs I2C expander, PWM branch labels, SARADC, fan/LED/key/RTC, MMIO-to-`gpiochipN`/`pwmchipN`, `libgpiod`/PWM code |
| [Serial and Field Buses](references/serial-and-field-buses.md) | I2C, SPI (`spidev` custom overlay), UART (preserving debug console), CAN/transceivers, MMIO-to-`/dev/*`, bus app integration |
| [Media and MIPI Bring-Up](references/media-and-mipi-bringup.md) | MIPI CSI (including cameras not in the catalog), DSI, HDMI/DP, `vop2_vp` slots, `ES8311` and extension I2S/SAI audio |
| [High-Speed Storage and Net](references/highspeed-storage-and-net.md) | M.2 NVMe, Mini-PCIe, SIM, and DIP switches, USB-C OTG/PD/DP, USB Hub reset/VBUS chains, Ethernet, SDIO/TF |
| [Diagnostics and Handoff](references/diagnostics-and-handoff.md) | Four-layer triage, interpreting `probe` output, U-Boot `overlay_error` fallback, deep read-only checks, `AD-15` and `handoff.json` |
| [Support Matrix](references/SUPPORT.md) | Quick board, revision, connector, and `support_state` overview before or alongside running `cli.py` |
