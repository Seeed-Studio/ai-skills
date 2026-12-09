---
name: seeed-rk-peripherals
description: |
  Use when selecting, wiring, enabling via Device Tree overlays, or diagnosing hardware
  interfaces on Seeed Rockchip Armbian boards (GPIO, I2C expander, PWM, ADC, I2C, SPI, UART,
  CAN, I2S/audio, MIPI CSI/DSI, HDMI/DP, PCIe, Mini-PCIe, USB-C/Hub, Ethernet, storage,
  power/DVFS rails, onboard controls). Trigger on connector pinouts, level shifters, bus
  conflicts, overlays=/user_overlays= configuration, dynamic /dev/* node resolution,
  new module bring-up, frame-drop/hardware triage, or preparing system handoff.json.
---

# Seeed RK Peripherals

Evidence-grounded hardware lookup, Device Tree enablement, and read-only diagnostics for
Seeed Rockchip Armbian boards. Synthesize `scripts/cli.py` facts with user code, datasheets,
and live observations instead of guessing pins, DT labels, or `/dev/*` numbers.

## Boundaries & Non-Negotiable Gates

1. **Exact Scope (`INV-1`):** Bind every pinout, wiring, DT overlay, or electrical claim to an
   exact `(board, revision)` and, when DT/driver details vary, `image` branch (`vendor` vs `edge`).
   If `--board` or `--revision` is missing or ambiguous, stop and resolve it first.
2. **Cross-Board Isolation (`INV-5`):** Never extrapolate pinouts, EEPROMs, or DT quirks across
   boards sharing the same SoC (`not_applicable_to`). If a board is unarchived, refuse wiring
   and report the isolation boundary.
3. **Hard-Block & Exclusion Safety (`INV-3`):** When `cli.py lookup` returns
   `status="ambiguous_hard_block"` (board/revision ambiguity or peripheral logic-voltage
   conflict) or `support_state="excluded"`, halt `block_actions` (`wiring`, `power_on`,
   `gpio_drive`, `flash_write`), report `ambiguous_candidates`, and ask the single
   `minimal_discriminating_check`.
4. **Honest Evidence States (`INV-2`):** Distinguish the 4 evidence layers:
   (1) Schematic & datasheet (`documented`), (2) Armbian DT/Kconfig baseline,
   (3) Target read-only snapshot (`cli.py probe` / sysfs), (4) Physical external I/O
   observation (`validated`). Never present `documented`, `unverified`, or
   `stale_needs_retest` combinations as `validated`.
5. **Context Budget (`INV-4`):** Keep routine static loads `<= 50 KB` and `<= 3` CLI calls.
   Start with targeted `--connector` + `--interface` queries (`<= 15 KB`); avoid `--fields all`
   at board scope.

## Host vs. Target Execution Split

| Environment | Allowed Actions | Guardrails |
| --- | --- | --- |
| **Development Host** | Run `python3 -I -S scripts/cli.py lookup ...`; inspect `assets/wiring/*.svg`; analyze user code/datasheets; draft `.dts` overlays or `handoff.json`. | **Do not** treat `probe` on host as target truth (`probe` returns `status="host_mismatch"`). Never fabricate live `/dev/*` paths. |
| **Seeed RK Target** | Run `python3 -I -S scripts/cli.py probe` (read-only `shell=False` snapshot); run read-only subsystem checks (`media-ctl`, `gpioinfo`, `/sys/class/drm`, `lspci`, `/proc/config.gz`); apply DT/overlay changes after scope & `AD-15` checks. | **Never** run `i2cdetect`, `i2cset`, `gpioset`, `fw_setenv`, or `armbian-ota` blindly. Confirm voltage, `conflict_groups`, and `prerequisites` before driving pins. |

## Standard Workflow

### Step 1: Identify Entry & Lock Scope

- **On target board (or user provides a snapshot):** Run `cli.py probe` first to observe
  `identity.compatible`, `os_and_image.kernel_release` / `armbian_release.BRANCH`,
  `dt_symbols_present`, `armbian_env` (`overlays=`, `user_overlays=`), and MMIO-anchored
  `controller_nodes`:
  ```bash
  python3 -I -S scripts/cli.py probe --timeout 10 --output /tmp/probe-snapshot.json
  ```
- **On development host:** Extract board, revision, branch, connector, or interface from the
  user's project config/logs. If `--image` is omitted and `branch_disambiguation_required` is
  `true`, ask the user to confirm `vendor` vs `edge` before giving branch-specific DT labels
  or `/dev/*` mappings.

### Step 2: Run Minimal Targeted Lookups

Use `python3 -I -S scripts/cli.py lookup` (pure stdlib, read-only against `assets/catalog.json`):

```bash
# 1. Discover connectors, onboard_controls, and isolated siblings
python3 -I -S scripts/cli.py lookup --board <board> --revision <rev> --fields summary

# 2. Check filtered pins, level shifters, conflicts, and prerequisite_summary (<= 15 KB)
python3 -I -S scripts/cli.py lookup --board <board> --revision <rev> \
  --connector <conn> --interface <iface> --fields pins

# 3. Project 4-layer DT enablement: controllers, pipelines, slots, pinctrl, prerequisites, Kconfigs
python3 -I -S scripts/cli.py lookup --board <board> --revision <rev> \
  --connector <conn> --interface <iface> --fields dt [--image <image-id>]

# 4. Inspect DVFS/switched power rails (<= 15 KB) or onboard occupied/bridges
python3 -I -S scripts/cli.py lookup --board <board> --fields power
python3 -I -S scripts/cli.py lookup --board <board> --fields occupied
```

Optional flags: `--peripheral <id>`, `--stack <id>`, `--soc <soc>`, `--fields system-traits`,
`--fields verification`.

### Step 3: Check Prerequisites, DT Enablement & `AD-15` Gate

Before wiring or writing Device Tree overlays:
1. Check `board_resources.prerequisites` (Kahn-ordered upstream rails -> clocks/expanders ->
   bridges/reset hogs), DIP `hardware_condition`, and branch `dtb_state`.
2. Check `slot_allocations` (`vop2_vp`, `combphy`) and `mux_group_conflicts`.
3. **Prefer prebuilt `overlays=` before custom `user_overlays=`:** Inspect
   `image_dt_context.dt_overlay_contract.available_overlays` first.
4. **Enforce `AD-15` (Runtime vs. Buildtime Split):** Check `dt_overlay_contract.boot_overlay_delivery`,
   `dt_symbols_present` (from `probe`), and `kernel_configs` (`CONFIG_*`).
   - **Block runtime `user_overlays=` / `armbian-add-overlay`** if `boot_overlay_delivery == "signed_fit"`,
     `dt_symbols_present` is `false`, or a required `CONFIG_*` is `n`.
   - Instead, record the blocker and assemble `.armbian/runs/<slug>/handoff.json` for
     `seeed-rk-system` (`references/diagnostics-and-handoff.md`).

### Step 4: Resolve Dynamic Nodes & Verify External I/O

Never assume `/dev/i2c-N`, `/dev/spidevB.C`, `/dev/gpiochipN`, `/dev/ttySN`, `/dev/pwmchipN`,
or `/dev/videoN` from connector labels. Map `controllers[*].mmio` from `lookup --fields dt`
against `/sys/devices/platform/` or `probe` `controller_nodes`, then verify external physical
input/output (oscilloscope/loopback/sensor frame/ACK) and check existing shared buses.

## Reference Topics (Load Only What This Task Needs)

Read at most 1–2 relevant single-level guides under `references/`:

| Topic | When to Load |
| --- | --- |
| [Selection and Wiring](references/selection-and-wiring.md) | Port choice, level shifters, `--fields power` budgets, `conflict_groups`, DIP/prerequisites, `assets/wiring/*.svg` |
| [GPIO, PWM, and Controls](references/gpio-pwm-and-controls.md) | Native GPIO vs I2C expander, PWM branch labels, SARADC, fan/LED/key/RTC, MMIO-to-`gpiochipN`/`pwmchipN` |
| [Serial and Field Buses](references/serial-and-field-buses.md) | I2C, SPI (`spidev` custom overlay), UART (preserving debug console), CAN/transceivers, MMIO-to-`/dev/*` |
| [Media and MIPI Bring-Up](references/media-and-mipi-bringup.md) | MIPI CSI (incl. unarchived cameras), DSI, HDMI/DP, `vop2_vp` slots, `ES8311` & extension I2S/SAI audio |
| [High-Speed Storage and Net](references/highspeed-storage-and-net.md) | M.2 NVMe, Mini-PCIe + SIM + DIP switches, USB-C OTG/PD/DP, USB Hub reset/VBUS chains, Ethernet, SDIO/TF |
| [Diagnostics and Handoff](references/diagnostics-and-handoff.md) | 4-layer triage, `probe` reading, U-Boot `overlay_error` fallback, deep read-only checks, `AD-15` & `handoff.json` |
| [Support Matrix](references/SUPPORT.md) | Auto-generated board × connector × support_state inventory (do not edit manually) |
