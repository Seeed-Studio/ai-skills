---
name: seeed-rk-peripherals
description: |
  Hardware bring-up, peripheral programming, Device Tree and Armbian overlay configuration, live board troubleshooting, and SoC accelerator tuning for Seeed Rockchip Armbian boards (such as reComputer RK3576 and RK3588). Use whenever the user connects sensors, cameras, displays, audio, CAN/RS-485/UART/SPI/I2C, GPIO/PWM/ADC, PCIe/NVMe, Ethernet, or expansion cards; asks about header pinouts, voltage levels, power budgets, or pin/bus conflicts; configures Armbian overlays, udev, libgpiod, or sysfs access; troubleshoots missing devices, frame drops, bus contention, or boot/overlay failures; or works with GPU, NPU, video codecs, RGA, or hardware watchdogs on Seeed Rockchip boards—even when described casually without naming board IDs or scripts. Not for non-Seeed/non-Rockchip boards or host-only ML model conversion.
---

# Seeed RK Peripherals

`scripts/cli.py` and `scripts/probe.py` give you ground-truth schematic, Device Tree, and live runtime facts for Seeed Rockchip boards. Pair those facts with your own embedded Linux, Device Tree, and electronics judgment to design wiring, write overlays, build resilient applications, and isolate failures. Pin numbers, electrical limits, and DT labels vary across boards and kernel branches, so look them up rather than recalling them from memory.

## Core Engineering Principles

- **Ground board and DT facts in `(board, revision, branch)`:** Boards built around the same Rockchip SoC route headers, level shifters, I2C expanders, and onboard devices differently, and Armbian `vendor` vs `edge` kernels rename DT node labels and drivers (for example, `&fiq_debugger` vs `&uartN` on debug consoles). Use `cli.py lookup` (`--soc <soc> --fields summary` for SoC-level context; board-scoped queries return `status: "blocked"` with disambiguation options when board or revision is ambiguous). When board, revision, or `vendor` vs `edge` branch is unspecified, still share branch tradeoffs, portable software patterns, or SoC-level context, and ask the user to confirm the missing scope before finalizing wiring or boot-overlay edits.
- **Check electrical, power, and conflict preconditions first:** Header pins sit behind switched power rails, I2C expanders, clock buffers, physical DIP switches (`hardware_condition`), shared `conflict_groups`, and level shifters (`part_limits`). Clearing voltage compatibility, rail current, `onboard_occupied` collisions, and `board_resources.prerequisites` upfront prevents hardware damage, bus lockups, or silently disabling a sibling port or onboard RTC/codec/EEPROM. Get explicit user confirmation before driving outputs (`gpioset`, `i2cset`) or editing `/boot/armbianEnv.txt` / U-Boot variables.
- **Anchor software to hardware paths, not volatile `/dev/*` indices:** Linux renumbers `/dev/i2c-N`, `/dev/spidevB.C`, `/dev/gpiochipN`, `/dev/ttySN`, `/dev/pwmchipN`, `/dev/videoN`, and NIC names across reboots, overlays, and kernels. Resolve `controllers[*].mmio` (or PCI BDF / I2C parent+address for expanders) via sysfs or `udev` `KERNELS=="<mmio>.*"` rules instead of hardcoding indices.
- **Keep evidence honest and respect the runtime-overlay boundary:** Clearly separate archived schematic/DT facts, live board observations (`{value, state, source}`), datasheet-based adaptations for unarchived devices, and confirmed external physical I/O; surface `gaps[]` and `conflicts[]` plainly. When runtime `overlays=` / `user_overlays=` cannot load (such as a signed FIT boot image, a base DTB lacking `__symbols__`, or a required kernel driver `CONFIG_*` set to `n`) and no userspace driver (`i2c-dev`, `spidev`, `libgpiod`, `libusb`) suffices, deliver a concise plain-text build-time handoff checklist directly in your reply.
- **Inspect live state efficiently—and ask instead of guessing when offline:** `catalog.json` holds static schematic/DT facts and `probe.py` captures a compact general baseline, while task-specific runtime state (CPU `cpufreq`, DDR `dmc` devfreq, thermal trip points, active `CONFIG_*` flags, link counters, or installed tools) depends on the booted kernel and workload. When you have shell or SSH access, inspect only the needed subsystem in one compact, filtered read-only command. When the board is unreachable or a read fails, state what could not be verified and give the user one short copy-paste read-only command instead of filling gaps from memory.

## Querying Hardware Facts and Probing Live Boards

Check [references/SUPPORT.md](references/SUPPORT.md) or run `cli.py lookup` from the skill directory (`python3 <skill-dir>/scripts/cli.py ...`):

```bash
# Discover valid targets (connectors + internal_modules) and interfaces on a board
python3 <skill-dir>/scripts/cli.py lookup --board <board> --fields summary

# Narrow by target and interface (--fields takes one enum per call; omit --branch when comparing vendor vs edge)
python3 <skill-dir>/scripts/cli.py lookup --board <board> --revision <rev> \
  [--branch <vendor|edge>] [--target <id>] [--target-kind <connector|internal_module>] \
  [--interface <iface>] --fields <summary|pins|dt|power|system-traits|occupied|modules|all>
```

Keep lookups focused: specify `--target` and `--interface` with `--fields all` to get `pins`, `dt`, `power`, `occupied`, and `system-traits` together, and pipe long stdout through a quick `python3 -c` filter rather than re-querying or inspecting raw `assets/catalog.json` / `assets/data/` XML files. Inspect `_compacted_fields`, `gaps[]`, `conflicts[]`, `dt_discrepancies`, and `branch_disambiguation_required` in every response.

To ground work against a live board without installing extra packages on the target, pipe `scripts/probe.py` over SSH and reconcile on the host, or run `cli.py probe --reconcile` directly on the board:

```bash
# Zero-install SSH probe from development host -> reconcile against catalog
ssh <user>@<board> 'python3 -' < <skill-dir>/scripts/probe.py > /tmp/probe.json
python3 <skill-dir>/scripts/cli.py reconcile --probe /tmp/probe.json

# Direct shorthand when running on the target board itself
python3 <skill-dir>/scripts/cli.py probe --reconcile
```

If `/proc/device-tree/compatible` is missing or not Rockchip/Seeed (e.g., run on a PC), `probe.py` exits `2` (`host_mismatch`) without running host commands and `reconcile` blocks with `HOST_MISMATCH`. On a board, the snapshot captures `identity` (including `nvmem_devices`), `os_and_image` (including `kernel_config` readability), `boot_and_storage`, `devicetree_and_drivers` (`dt_symbols_present`, `loaded_modules`), `controller_nodes`, `internal_modules` (`devfreq`, `drm_accel`, `regulators`), and `packages.versions` (`libgpiod2` v1 vs `libgpiod3` v2). `cli.py reconcile --probe` diffs that snapshot against `catalog.json` and reports `mismatches[]`, `gaps[]`, `overlay_readiness`, `controller_bindings`, and `internal_module_runtime`.

For task-specific runtime checks beyond `probe.py`, use one batched, filtered read-only command on the target (or ask the user to run it if offline)—see [Diagnostics and Handoff](references/diagnostics-and-handoff.md).

## Reference Topics

Read only the guide(s) relevant to the current task:

| Topic | When to Open |
| --- | --- |
| [Support Matrix](references/SUPPORT.md) | Overview of archived boards, revisions, targets, and supported interfaces |
| [Selection and Wiring](references/selection-and-wiring.md) | Port selection, level-shifter physics (`part_limits`), rail power budgets, `conflict_groups`, `mux_group_conflicts`, wiring SVGs |
| [GPIO, PWM, and Controls](references/gpio-pwm-and-controls.md) | Native SoC GPIO vs I2C expanders, PWM, SARADC, fan, LED, key, RTC, hardware watchdog, `libgpiod`/sysfs binding |
| [Serial and Field Buses](references/serial-and-field-buses.md) | I2C, SPI (`spidev` overlays), UART (preserving debug console), CAN/CAN-FD transceivers, durable MMIO `/dev/*` integration |
| [Media, MIPI, and SoC Accelerators](references/media-and-mipi-bringup.md) | MIPI CSI (including unarchived cameras), DSI, HDMI/DP, `vop2_vp` slots, I2S/audio, plus SoC `gpu`/`npu`/`video_codec`/`rga`/`display` OPP and DT tuning |
| [High-Speed Storage and Net](references/highspeed-storage-and-net.md) | `combphy` slots, M.2 NVMe, Mini-PCIe/SIM/DIP chains, USB-C OTG/PD/Hubs, RGMII/PCIe Ethernet, SDIO/Wi-Fi, eMMC/MicroSD storage |
| [Diagnostics and Handoff](references/diagnostics-and-handoff.md) | Layer-by-layer isolation, reading `probe`/`reconcile` states, U-Boot `overlay_error` recovery, frame-drop triage, runtime-overlay vs image-rebuild boundary |
