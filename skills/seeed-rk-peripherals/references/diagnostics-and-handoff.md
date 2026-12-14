---
schema_version: "2.0.0"
topic_id: diagnostics-and-handoff
skill: seeed-rk-peripherals
title: Layered Evidence Triage, Probe Reconciliation, and Build-Time Handoff
covers_journeys:
  - UJ-5
  - UJ-16
peripheral_queries:
  - "--fields dt"
  - "--fields occupied"
  - "--fields system-traits"
  - "--fields modules"
  - "reconcile --probe <file>"
decision_axes:
  - layered_evidence_triage
  - probe_and_reconcile_interpretation
  - uboot_overlay_error_recovery
  - frame_drop_and_concurrency_triage
  - runtime_vs_buildtime_handoff
interfaces:
  - gpio
  - pwm
  - adc
  - i2c
  - spi
  - uart
  - can
  - i2s
  - audio
  - mipi_csi
  - mipi_dsi
  - hdmi
  - dp
  - pcie
  - usb
  - sdio
  - ethernet
  - storage
  - rtc
  - led
  - key
  - fan
  - watchdog
  - gpu
  - npu
  - video_codec
  - rga
  - display
---

# Layered Evidence Triage, Probe Reconciliation, and Build-Time Handoff

Use this guide to isolate bring-up failures by layer without destructive writes, interpret `probe.py` and `cli.py reconcile --probe` results, recover from U-Boot overlay failures, debug sustained-load frame drops, and handle the runtime-overlay vs image-rebuild boundary cleanly.

## Isolate Failures by Layer (Cheapest Falsifiable Check First)

Keep evidence honest across four layers: (1) Schematic/Datasheet archive (`catalog.json`), (2) Armbian DT/Kconfig baseline, (3) Read-only target observation (`probe.py` / sysfs), and (4) Attributable external physical I/O (`i2cget`, `v4l2-ctl` frame, scope waveform). Never claim physical I/O works based solely on driver registration or archive docs.

When a peripheral fails (NACKs, `0x00`/`0xFF` reads, `EBUSY`, missing `/dev/*`, or dropped frames), isolate top-down instead of guessing:

1. **Physical, power, and prerequisite layer:** Verify logic levels, `part_limits`, `conflict_groups`, switched power rails (`/sys/class/regulator/`), DIP switches (`hardware_condition`), and upstream reset hogs/expanders.
2. **DT and overlay layer:** Confirm the expected DT node exists and reads `"okay"` under `/proc/device-tree/`, `pinctrl` does not collide (`mux_group_conflicts`), and U-Boot did not hit `overlay_error`.
3. **Kernel driver and Kconfig layer:** Check `loaded_modules`, `zcat /proc/config.gz`, `/sys/bus/...`, `dmesg`, and IRQ/DMA counters.
4. **Userspace and application layer:** Confirm MMIO-to-`/dev/*` binding, group permissions (`i2c`, `spi`, `dialout`, `video`, `audio`), `libgpiod` v1 vs v2 API match, timeouts, and ring buffering.

## Interpreting `probe.py` and `cli.py reconcile --probe`

Run `scripts/probe.py` directly on the board (via `ssh <board> 'python3 -' < <skill-dir>/scripts/probe.py > /tmp/probe.json`) and reconcile it against `catalog.json` via `cli.py reconcile --probe /tmp/probe.json` (or `cli.py probe --reconcile` on the target). `probe.py` uses `shell=False` over its strict command whitelist (`uname`, `dpkg-query`, `findmnt`, `lsmod`) after checking `/proc/device-tree/compatible`:

- **`HOST_MISMATCH` (`status == "host_mismatch"`):** `/proc/device-tree/compatible` lacked `rockchip` or `seeed` (run on a PC or unsupported host). Zero probe commands ran; re-run on the actual Seeed Rockchip board.
- **Tri-state field wrappers (`{value, state, source}`):** Always check `state` (`observed`, `not_present`, `permission_denied`, `tool_missing`, `unknown`) before treating a missing `value` as hardware absence. For instance, `nvmem_devices` in `permission_denied` or unmapped state emits a gap in `gaps[]` rather than a hard failure.
- **What `reconcile` reports:** Inspect `detected_branch` (`vendor` vs `edge`), `revision_disambiguation_required` (confirm PCB silkscreen when true), `overlay_readiness` (`dt_symbols_present`, `boot_overlay_delivery`, installed `user_overlays`), `controller_bindings` (live MMIO-to-`/dev/*` nodes), `internal_module_runtime` (`devfreq`, `drm_accel`, `regulators` matched against catalog `internal_modules`), `kernel_config_access`, `mismatches[]` (e.g., active `dt_discrepancies` or missing configured `user_overlays`), and `gaps[]` (unobserved fields plus minimal checks to close them).

## U-Boot `overlay_error` Automatic Rollback

On Seeed RK Armbian (`bootscr_extlinux`), `CONFIG_OF_OVERLAY=n` so U-Boot merges `overlays=` and `user_overlays=` before Linux boots:

1. For each name in `overlays=`, `boot.cmd` probes `<prefix>-<name>.dtbo` across `overlay_prefix` tokens, then `<name>.dtbo` in `/boot/dtb/rockchip/overlay/`.
2. For each name in `user_overlays=`, it loads `/boot/overlay-user/<name>.dtbo`.
3. **All-or-nothing rollback:** If *any* single `fdt apply` fails (often due to a `vendor` vs `edge` phandle mismatch or missing `__symbols__`), U-Boot sets `overlay_error="true"` and reloads the clean base DTB—dropping **every** overlay for that boot, not only the bad one.
4. **Isolation:** Inspect `/boot/armbianEnv.txt`, verify every `.dtbo` path exists and matches the booted branch, confirm `dt_symbols_present` is `true`, and enable overlays one by one (or check the serial console boot log) to catch the failing `.dtbo`.

## Deep Read-Only Subsystem Checks & Frame-Drop Triage

Before running active output commands (`gpioset`, `i2cset`), gather only the live facts needed for the failing or target layer in **one batched, non-blocking, filtered read-only command** (a single shell or SSH round trip) rather than issuing repeated small hops, using blocking watchers (`dmesg -w`, continuous loops) in the initial baseline capture, or dumping noisy files like full `/proc/config.gz`, unbounded `dmesg`, or whole `/sys` trees. Combine the relevant topology, IRQ/error counters, and bounded recent kernel logs in that single snapshot, and skip re-probing values already covered by `cli.py lookup` or a fresh `probe.py` snapshot.

Select only the subsystem checks relevant to your task:

- **DT, kernel config, GPIO/pinctrl, and power:** `ls /proc/device-tree/__symbols__`, locate nodes by MMIO match under `/proc/device-tree/` (`*<mmio>/status`) rather than guessing exact OF node names, read big-endian `/proc/device-tree` integers with `od -An --endian=big -tu4` (never native-endian `od -tu4` on ARM64), `zgrep -E 'CONFIG_FOO|CONFIG_BAR' /proc/config.gz` (or `zcat /proc/config.gz | grep <CONFIG>`), `gpioinfo`, `/sys/kernel/debug/pinctrl/*/pinmux-pins`, `/sys/class/regulator/regulator.*/{name,state,microvolts}`.
- **CPU, devfreq, and thermal scaling:** `/sys/devices/system/cpu/cpufreq/policy*/{affected_cpus,scaling_governor,scaling_available_governors,scaling_cur_freq,scaling_available_frequencies}`, `/sys/class/devfreq/*/{governor,cur_freq,available_frequencies}`, and `/sys/class/thermal/thermal_zone*/{type,temp,trip_point_*_temp,trip_point_*_type}`.
- **Media, PCIe, USB, and network:** `for m in /dev/media*; do media-ctl -p -d "$m"; done` (if filtering, preserve `->`/`<-` link and `/dev/v4l-subdev*` lines), `v4l2-ctl --list-devices`, `/proc/interrupts`, `/sys/class/drm/*/status`, `lspci -vv`, `lsusb -t`, `ethtool <iface>`, `ip -s link`, and one-shot filtered `dmesg` (`dmesg | grep -iE '<subsys>|error|fail' | tail -n 40`).

If the target board is unreachable, or a live check fails due to missing tools or permissions, never substitute memorized frequencies, sysfs paths, kernel configs, or driver states. State clearly what could not be verified, give the user one compact copy-paste read-only command combining the needed checks, and ask for its output before locking board-specific tuning or commands.

When single-shot I/O succeeds but continuous capture or high-rate streaming drops frames, rule out electrical/bus bottlenecks (`TXS0108E` slew/capacitance, `conflict_groups`, shared USB/PCIe bandwidth, regulator droop under load) and compare driver error/IRQ/DMA counters (`ip -s link`, `/proc/interrupts`, `v4l2-ctl`, `dmesg`, CPU/DDR/NPU/GPU `devfreq` rates) against userspace receive counts before resizing ring buffers or pinning threads.

## Runtime Overlay vs. Image Rebuild Boundary

Never recommend runtime `overlays=`, `user_overlays=`, or `armbian-add-overlay` when **any** of these blockers holds:

1. `branch_context.boot_overlay_delivery == "signed_fit"` (overlays must be compiled into the FIT image).
2. Live `dt_symbols_present == false` (base DTB cannot resolve phandle overlays at boot).
3. Any required driver or prerequisite `CONFIG_*` symbol is `n` on the target kernel (`/proc/config.gz` or `/boot/config-$(uname -r)`).

First check whether an already-enabled controller or userspace driver (`i2c-dev`, `spidev`, `libgpiod`, `libusb`) solves the problem without a kernel or image rebuild. When a build-time change is genuinely required, give the user a concise **plain-text handoff checklist** directly in chat rather than writing a separate handoff artifact, covering:
- **Target identity:** `board`, `revision`, and `branch` (`vendor` / `edge`).
- **Build-time changes needed:** `.dts` / overlay path or base DT patch, required `CONFIG_*=y|m` options, packages, or `udev` rules.
- **Hardware & prerequisite constraints:** involved connector/module IDs, switched rails, DIP switches (`hardware_condition`), and control/reset GPIOs.
- **Verification transaction:** exact stimulus, command to run on the rebuilt image, and expected external physical observation.
