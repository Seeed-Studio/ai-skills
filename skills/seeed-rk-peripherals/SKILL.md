---
name: seeed-rk-peripherals
description: |
  Bring up, program, tune, and debug hardware interfaces and SoC accelerators on Seeed Rockchip Armbian boards. Use whenever the user asks about connector pinouts, level shifters, wiring, Device Tree overlays (`overlays=` or `user_overlays=`), `/dev/*` mapping or `udev` rules, peripheral C/Python/Rust code, unarchived sensors or cameras, live board probing (`probe.py` / `reconcile`), missing devices or frame drops, hardware watchdogs, or tuning GPU, NPU, VPU, RGA, and display nodes across Armbian `vendor` and `edge` kernels.
---

# Seeed RK Peripherals

`scripts/cli.py` and `scripts/probe.py` give you ground-truth schematic, Device Tree, and live runtime facts for Seeed Rockchip boards. Pair those facts with your own embedded Linux, Device Tree, and electronics judgment to design wiring, write overlays, build resilient applications, and isolate failures. Pin numbers, electrical limits, and DT labels vary across boards and kernel branches, so look them up rather than recalling them from memory.

## Why These Principles Matter

- **Lock `(board, revision, branch)` before making physical or DT claims:** Boards built around the same Rockchip SoC still wire headers, level shifters, I2C expanders, and onboard devices differently, and Armbian `vendor` vs `edge` kernels rename DT node labels and drivers (for example, `&fiq_debugger` vs `&uartN` on debug consoles). `cli.py` enforces this boundary: `--soc <soc> --fields summary` works for SoC-level context, while board-scoped queries without an unambiguous board/revision return `status: "blocked"` (`candidates`, `block_actions`, `disambiguation_check`). If the user hasn't specified a board or branch yet, ask the single missing question while still offering parameterized architecture or portable code.
- **Check electrical and topology preconditions before active I/O or boot writes:** Header pins sit behind switched power rails, I2C expanders, clock buffers, physical DIP switches (`hardware_condition`), shared `conflict_groups`, and level shifters (`part_limits`). Checking voltage compatibility, rail current, `onboard_occupied` collisions, and `board_resources.prerequisites` upfront prevents hardware damage, bus lockups, or silently disabling a sibling port or onboard RTC/codec/EEPROM. Get explicit user confirmation before driving outputs (`gpioset`, `i2cset`) or modifying `/boot/armbianEnv.txt` / U-Boot variables.
- **Anchor software to MMIO/BDF paths rather than `/dev/*` indices:** Linux renumbers `/dev/i2c-N`, `/dev/spidevB.C`, `/dev/gpiochipN`, `/dev/ttySN`, `/dev/pwmchipN`, `/dev/videoN`, and `endN` whenever overlays or kernels change. Map `controllers[*].mmio` (or PCI BDF / I2C parent+address for expanders) to live sysfs nodes and emit `udev` `KERNELS=="<mmio>.*"` symlinks or runtime sysfs discovery instead of hardcoding bus indices.
- **Keep evidence honest and respect the runtime overlay boundary:** Separate schematic/DT archive facts, live board observations (`{value, state, source}`), unverified adaptations from user datasheets, and actual external physical I/O confirmation; surface `gaps[]` and `conflicts[]` verbatim instead of smoothing them over. Runtime `overlays=` and `user_overlays=` fail or cannot load dynamically whenever `boot_overlay_delivery == "signed_fit"`, the base DTB lacks `__symbols__`, or a required kernel driver `CONFIG_*` is `n`. When no userspace driver (`i2c-dev`, `spidev`, `libgpiod`, `libusb`) unblocks the task, switch directly to a concise plain-text build-time handoff checklist in your reply (never write a handoff JSON file).
- **Read live board state efficiently—and ask instead of guessing when unreachable:** `catalog.json` holds static schematic/DT facts and `probe.py` stays a compact general baseline, so volatile or task-specific runtime state (such as CPU `cpufreq` clusters and governors, DDR `dmc` devfreq, thermal zones, active `CONFIG_*` flags, live link counters, or installed tools) depends on the running kernel and workload. When you have shell or SSH access to the board, inspect only the needed subsystem in a single batched, filtered read-only command rather than running many round trips or dumping large files, and reuse facts already answered by `cli.py lookup` or a fresh probe snapshot. When the target board cannot be reached (or a read fails due to permissions or missing tools), never fill gaps from memory—tell the user which live fact is missing and why it matters, provide one short read-only command to run, and ask them to share the output.

## Querying Hardware Facts and Probing Live Boards

Check [references/SUPPORT.md](references/SUPPORT.md) or run `cli.py lookup` from the skill directory (`python3 <skill-dir>/scripts/cli.py ...`):

```bash
# Discover valid targets (connectors + internal_modules) and interfaces on a board
python3 <skill-dir>/scripts/cli.py lookup --board <board> --fields summary

# Narrow to a connector, SoC internal module, or slice within budget
python3 <skill-dir>/scripts/cli.py lookup --board <board> --revision <rev> \
  [--branch <vendor|edge>] [--target <id>] [--target-kind <connector|internal_module>] \
  [--interface <iface>] --fields <summary|pins|dt|power|system-traits|occupied|modules|all>
```

Keep routine lookups compact by scoping with `--target`, `--interface`, and `--branch` rather than running board-wide `--fields all`. Pass **one** `--fields` value per call (do not pass comma- or space-separated lists; use `--target <id> --fields all` on non-40-pin targets or a few targeted calls instead of repeating already-returned queries). Inspect `_compacted_fields`, `gaps[]`, `conflicts[]`, `dt_discrepancies`, and `branch_disambiguation_required` in every response.

To ground host work against a live board without installing anything on the target, pipe `scripts/probe.py` over SSH and reconcile on the host, or run `cli.py probe --reconcile` directly on the board:

```bash
# Zero-install SSH probe from development host -> reconcile against catalog
ssh <user>@<board> 'python3 -' < <skill-dir>/scripts/probe.py > /tmp/probe.json
python3 <skill-dir>/scripts/cli.py reconcile --probe /tmp/probe.json

# Direct shorthand when running on the target board itself
python3 <skill-dir>/scripts/cli.py probe --reconcile
```

If `/proc/device-tree/compatible` is missing or not Rockchip/Seeed (e.g., run on a PC), `probe.py` exits `2` (`host_mismatch`) without executing host commands and `reconcile` blocks with `HOST_MISMATCH`. On a board, the snapshot captures `identity` (including `nvmem_devices`), `os_and_image` (including `kernel_config` readability), `boot_and_storage`, `devicetree_and_drivers` (`dt_symbols_present`, `loaded_modules`), `controller_nodes`, `internal_modules` (`devfreq`, `drm_accel`, `regulators`), and `packages.versions` (`libgpiod2` v1 vs `libgpiod3` v2). `cli.py reconcile --probe` diffs that snapshot against `catalog.json` and reports `mismatches[]`, `gaps[]`, `overlay_readiness`, `controller_bindings`, and `internal_module_runtime`.

Keep `probe.py` for baseline reconciliation rather than expecting it to scrape every subsystem. For task-specific runtime facts outside `probe.py`, run one batched, filtered read-only check on the board (avoiding repeated SSH hops or unbounded dumps of `/proc/config.gz` or `dmesg`), or ask the user to run that single command if you cannot reach the target—see [Diagnostics and Handoff](references/diagnostics-and-handoff.md) for efficient patterns.

## Reference Topics

Read only the guide(s) needed for the current task (typically 1–2 files):

| Topic | When to Open |
| --- | --- |
| [Support Matrix](references/SUPPORT.md) | Overview of archived boards, revisions, targets, and supported interfaces |
| [Selection and Wiring](references/selection-and-wiring.md) | Port selection, level-shifter physics (`part_limits`), rail power budgets, `conflict_groups`, `mux_group_conflicts`, wiring SVGs |
| [GPIO, PWM, and Controls](references/gpio-pwm-and-controls.md) | Native SoC GPIO vs I2C expanders, PWM, SARADC, fan, LED, key, RTC, hardware watchdog, `libgpiod`/sysfs binding |
| [Serial and Field Buses](references/serial-and-field-buses.md) | I2C, SPI (`spidev` overlays), UART (preserving debug console), CAN/CAN-FD transceivers, durable MMIO `/dev/*` integration |
| [Media, MIPI, and SoC Accelerators](references/media-and-mipi-bringup.md) | MIPI CSI (including unarchived cameras), DSI, HDMI/DP, `vop2_vp` slots, I2S/audio, plus SoC `gpu`/`npu`/`video_codec`/`rga`/`display` OPP and DT tuning |
| [High-Speed Storage and Net](references/highspeed-storage-and-net.md) | `combphy` slots, M.2 NVMe, Mini-PCIe/SIM/DIP chains, USB-C OTG/PD/Hubs, RGMII/PCIe Ethernet, SDIO/Wi-Fi, eMMC/MicroSD storage |
| [Diagnostics and Handoff](references/diagnostics-and-handoff.md) | Layer-by-layer isolation, reading `probe`/`reconcile` states, U-Boot `overlay_error` recovery, frame-drop triage, build-time handoff checklist |
