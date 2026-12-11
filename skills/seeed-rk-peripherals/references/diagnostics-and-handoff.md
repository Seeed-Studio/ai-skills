---
schema_version: "2.0.0"
topic_id: diagnostics-and-handoff
skill: seeed-rk-peripherals
title: Four-Layer Evidence Triage, Read-Only Diagnostics, and System Handoff
covers_journeys:
  - UJ-4
  - UJ-5
peripheral_queries:
  - "--fields dt"
  - "--fields occupied"
  - "--fields verification"
  - "--fields system-traits"
  - "probe"
decision_axes:
  - four_layer_evidence
  - probe_state_interpretation
  - uboot_overlay_error_recovery
  - ad15_runtime_vs_buildtime_gate
  - handoff_json_contract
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
---

# Four-Layer Evidence Triage, Read-Only Diagnostics, and System Handoff

Use this guide to separate hardware, Device Tree, driver, and application issues using
non-destructive checks, interpret `cli.py probe` and U-Boot overlay failures, enforce the
`AD-15` runtime-vs-buildtime gate, and emit `.armbian/runs/<slug>/handoff.json`.

## 1. Four-Layer Evidence Model and Honest Support States

Classify every hardware claim across four evidence layers (`AD-4`):

1. **Layer 1 — Schematic & Datasheet (`documented`):** Connector pinout, voltage domains,
   level shifters, and upstream board bridges/rails from `assets/data/`.
2. **Layer 2 — Build / DT / Kconfig Baseline:** SoC DT labels, pinctrl `mux_group`s,
   prebuilt `overlays=`, and `kernel_configs` (`y`/`m`/`n`) from `lookup --fields dt`.
3. **Layer 3 — Target Read-Only Snapshot:** Live `/proc/device-tree`, `/sys`, and
   `cli.py probe` observations confirming what kernel/DTB actually booted.
4. **Layer 4 — Physical External I/O (`validated`):** Attributable stimulus and external
   response (sensor frame, bus ACK/echo, oscilloscope waveform) on the stated
   `(board, revision, image, connector)`.

Support states: `validated`, `documented`, `stale_needs_retest` (upstream XML changed),
`excluded`, `unverified`. Never upgrade `documented` or `unverified` to `validated` solely
from `probe` or driver enumeration without Layer 4 external I/O observation.

## 2. Interpreting `cli.py probe` Snapshots

`python3 scripts/cli.py probe --timeout 10` runs only on the Seeed RK target using a
strict `shell=False` command whitelist (`uname`, `dpkg-query`, `findmnt`, `lsmod`):

- **`status == "host_mismatch"`:** `/proc/device-tree/compatible` lacked `rockchip` or
  `seeed`. You ran `probe` on a development host or unsupported platform; discard hardware
  fields and run `probe` on the target device.
- **Field wrapper `{value, state, source}`:**
  - `observed`: value directly read from target sysfs/proc/command.
  - `not_present`: sysfs node or file does not exist (e.g., disabled DT controller or
    no `/boot/overlay-user/*.dtbo`).
  - `permission_denied`: retry/check with appropriate user privileges (e.g., EEPROM nvmem).
  - `tool_missing` / `unknown`: install missing diagnostic package or inspect `source`.
- **Key fields to compare against `lookup --fields dt`:**
  - `identity.compatible` & `identity.model`: note that `vendor` DTB compatible strings
    can contain spaces while `edge` uses hyphens.
  - `os_and_image.kernel_release` & `armbian_release.BRANCH`: locks `vendor` vs `edge`.
  - `boot_and_storage.armbian_env`: shows active `fdtfile`, `overlay_prefix`, `overlays`,
    and `user_overlays`.
  - `devicetree_and_drivers.dt_symbols_present`: must be `true` for runtime `user_overlays`.
  - `controller_nodes`: `i2c`, `spi`, `gpiochips`, `tty`, and `net` expose
    `sysfs_path`/`device_path` MMIO mappings, while `video_media` lists
    `/sys/class/video4linux` `{"node", "name"}` pairs (use `media-ctl -p` or sysfs for
    full media graph/MMIO resolution).

## 3. U-Boot `overlay_error` Automatic Fallback Triage

On Seeed RK Armbian (`bootscr_extlinux`), U-Boot merges `overlays=` and `user_overlays=`
at boot via `fdt apply` (note `CONFIG_OF_OVERLAY=n`, so sysfs/configfs runtime DT patching
is unavailable):

1. For each entry `<name>` in `overlays=`, `boot.cmd` tries `<prefix>-<name>.dtbo` for
   each token in `overlay_prefix` in order, then falls back to `<name>.dtbo` in
   `builtin_overlay_dir` (typically `/boot/dtb/rockchip/overlay`).
2. For each entry in `user_overlays=`, it loads `/boot/overlay-user/<name>.dtbo`.
3. **If any `fdt apply` fails**, the bootscript sets `overlay_error="true"` and reloads
   the clean base DTB—meaning **all** overlays for that boot are skipped, not just the
   broken one.
4. **How to isolate `overlay_error`:**
   - Check `/boot/armbianEnv.txt` (`overlays`, `user_overlays`, `overlay_prefix`) and
     confirm the `.dtbo` files actually exist in `/boot/dtb/rockchip/overlay/` or
     `/boot/overlay-user/`.
   - Verify the target `.dtbo` was compiled against the booted branch (`vendor` vs `edge`
     phandle mismatch is a frequent cause of `fdt apply` failure) and that
     `dt_symbols_present` is `true` in the base DTB.
   - Temporarily test one overlay at a time (or inspect serial boot log on the debug UART)
     to identify which `.dtbo` triggered `overlay_error`.

## 4. Deep Read-Only Subsystem Checks (`AD-8`)

When `cli.py probe` confirms basic boot identity but a subsystem still fails, run read-only
subsystem tools on the target (keep read-only triage non-destructive; defer active bus or pin
writes like `i2cset`, `gpioset`, or `fw_setenv` until hardware prerequisites and safety checks
pass):

- **DT & kernel config:**
  - `ls /proc/device-tree/__symbols__ | head` (confirm `__symbols__` present)
  - `tr '\0' '\n' < /proc/device-tree/<node>/status` (confirm `"okay"`, not `"disabled"`)
  - `zcat /proc/config.gz | grep -E 'CONFIG_...'` (verify driver is `=y` or `=m`)
- **GPIO & Pinctrl:**
  - `gpioinfo` (confirm chip label, line offset, and consumer; `"unused"` vs kernel driver)
  - `/sys/kernel/debug/pinctrl/*/pinmux-pins` (read-only mux conflict check when debugfs mounted)
- **Regulators & Clocks:**
  - `grep -H . /sys/class/regulator/regulator.*/{name,state,microvolts}` (verify switched rail is enabled)
- **Media / Camera / Display:**
  - `media-ctl -p -d /dev/mediaN` and `v4l2-ctl --list-devices`
  - `grep -H . /sys/class/drm/*/status` and `cat /sys/class/drm/*/modes`
- **PCIe / USB / Network:**
  - `lspci -vv` and `lsusb -t`
  - `ip -s link` and `dmesg | grep -iE 'rockchip|pcie|usb|i2c|spi|sai|cif|isp|overlay'`

## 5. Concurrency and Frame-Drop Triage (`UJ-5`)

When single-shot or low-rate tests pass but high-rate continuous capture/transfer drops frames:

1. **Check physical & electrical margins first:** Verify `active_path_constraints` (e.g.,
   `TXS0108E` slew/capacitive limits), `conflict_groups`, shared USB Hub/PCIe bandwidth,
   and regulator voltage stability under load.
2. **Check DT & driver counters:** Compare kernel/driver error counts (`ip -s link`,
   `/proc/interrupts`, `dmesg` DMA/IRQ/overrun logs, `v4l2-ctl` dropped frames, CPU/DDR
   DVFS frequency under `--fields power`) against application receive counts.
3. **Escalate cleanly:** Once physical link, DT clocks/lanes, and driver IRQ/DMA delivery
   are confirmed healthy, move application buffering, threading, and timeout tuning to the
   E01 anchor below.

## 6. `AD-15` Runtime-vs-Buildtime Gate and `handoff.json` Contract

Check `image_dt_context` (from `lookup --fields dt`) and `dt_symbols_present` (from `probe`),
enforcing the `AD-15` gate on both prebuilt `overlays=` and custom `user_overlays=`:

- **Do not use runtime `overlays=` / `user_overlays=` / `armbian-add-overlay`** whenever ANY of
  these hold:
  1. `dt_overlay_contract.boot_overlay_delivery == "signed_fit"` (overlays must be rebuilt
     into the FIT image).
  2. Base DTB lacks `__symbols__` (`dt_symbols_present == false`).
  3. Any required kernel driver or prerequisite `required_configs` is `CONFIG_*=n`
     (cannot be loaded dynamically without a kernel rebuild).
- When a driver is `CONFIG_*=n` or runtime overlays are blocked, first evaluate whether a
  userspace driver (`i2c-dev`, `spidev`, `libgpiod`, `libusb`) or an already-enabled
  controller unblocks the task immediately; otherwise—or when preparing a verified setup for
  reproducible firmware builds (`UJ-4`)—write `.armbian/runs/<slug>/handoff.json` for
  `seeed-rk-system` using this exact schema:

```json
{
  "target_identity": {
    "board": "<board-id>",
    "revision": "<revision>",
    "base_image": "<image-id-or-branch-artifact>"
  },
  "verified_changes": {
    "dt_overlays": ["<overlay-name-or-dts-path>"],
    "kernel_configs": ["CONFIG_EXAMPLE=m"],
    "udev_rules": ["/etc/udev/rules.d/99-example.rules"],
    "packages": ["gpiod"]
  },
  "hardware_constraints_ref": {
    "connectors": ["<connector-id>"],
    "power_rails": ["<power-rail-id>"],
    "reset_gpios": ["<controller-or-expander-line>"]
  },
  "verification_transaction": {
    "stimulus": "<exact physical input or loopback condition>",
    "command_or_entry": "<exact CLI/app entry to run on booted firmware>",
    "expected_external_observation": "<measurable output confirming hardware I/O>"
  }
}
```

## 应用集成与持续负载

Connect confirmed Layer 1–3 triage findings directly into application-level fixes (ring-buffer
sizing, thread affinity, socket/serial timeout recovery, and shared-bus contention throttling)
or reproducible `handoff.json` verification transactions. Use the hardware/DT/driver findings
and verification transaction above as the concrete baseline for both active validation and
`seeed-rk-system` image builds.
