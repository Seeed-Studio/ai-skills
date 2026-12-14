---
schema_version: "2.0.0"
topic_id: media-and-mipi-bringup
skill: seeed-rk-peripherals
title: MIPI CSI/DSI, HDMI/DP, Audio/I2S, and SoC Multimedia Accelerators
covers_journeys:
  - UJ-5
  - UJ-11
  - UJ-16
peripheral_queries:
  - "--target <id> --interface mipi_csi --fields dt"
  - "--target <id> --interface mipi_dsi --fields dt"
  - "--target <id> --interface i2s --fields dt"
  - "--target-kind internal_module --fields modules"
  - "--fields power"
decision_axes:
  - scarce_vop2_vp_slots
  - multi_node_pipelines_and_endpoints
  - rockchip_camera_and_audio_dt_patterns
  - internal_module_opp_and_rails
  - prerequisites_clocks_and_control_polarity
interfaces:
  - mipi_csi
  - mipi_dsi
  - hdmi
  - dp
  - i2s
  - audio
  - gpu
  - npu
  - video_codec
  - rga
  - display
---

# MIPI CSI/DSI, HDMI/DP, Audio/I2S, and SoC Multimedia Accelerators

Use this guide to bring up multi-stage camera, display, and audio pipelines, troubleshoot streaming drops, and tune SoC internal multimedia and accelerator blocks (`gpu`, `npu`, `video_codec`, `rga`, `display`).

## Multi-Stage Pipelines and Scarce VOP2 Video Ports

Unlike a single SPI or UART bus, cameras and displays chain several SoC blocks (`sensor -> csi2_dphy -> mipi_csi2 -> rkcif -> rkisp`, or `vop2_vp -> dsi/hdmi/dp`) and compete for finite video port slots. Query `lookup --target <id> --fields dt`, `--fields power`, and `--fields occupied` before editing DT overlays:

- **Trace `pipelines` end to end:** Every stage (`sensor`, `dphy`, `csi`, `cif`, `isp`, `vop`, `encoder`) plus companion `board_clocks` (`MCLK`/`XCLK`) and upstream power/reset prerequisites must agree and end up enabled (`status = "okay"`).
- **Check `slot_allocations` (`vop2_vp`):** Verify which VOP2 video port serves the display target and whether `shared` or `shared_with` ties it to another port (such as Type-C DP Alt-Mode vs HDMI).
- **Inspect `dt_discrepancies` and `conflict_groups`:** Catch swapped reset/power-down GPIO polarities or companion I2C buses shared with expansion headers before powering hardware.

## MIPI CSI Cameras and Unarchived Sensor Adaptation

Check `branch_context.available_overlays` first; if a prebuilt camera `.dtbo` matches the sensor and board, enable it with `overlays=`. When adapting a camera sensor not in the catalog from a datasheet:

1. **Verify FPC electrical compatibility:** Match data/clock lane count and order, companion I2C bus/address (`conflict_groups`, `onboard_occupied`), MCLK voltage, and power rails (`--fields pins` and `--fields power`). Verify `control_signals` (`reset`, `pwdn`, active polarity, `soc_pad` vs I2C expander) and upstream `board_resources.prerequisites`.
2. **Check target kernel config (`/proc/config.gz`):** Confirm both the sensor driver (`CONFIG_VIDEO_<SENSOR>`) and the Rockchip capture pipeline (`CONFIG_VIDEO_ROCKCHIP_CIF`, `CONFIG_VIDEO_ROCKCHIP_ISP`, `CONFIG_PHY_ROCKCHIP_CSI2_DPHY` on `vendor`, or mainline equivalents on `edge`) are built (`=y`/`=m`). If a required driver is `n`, runtime overlays alone cannot create the device; switch to a build-time handoff checklist.
3. **Follow the Rockchip DT OF-graph pattern:** Attach the sensor node under the companion I2C `dt_label` (`clk`, `reset-gpios`, `pwdn-gpios`, `pinctrl-0`), populate `rockchip,camera-module-index`, `rockchip,camera-module-facing`, `rockchip,camera-module-name`, and `rockchip,camera-module-lens-name` when targeting the vendor ISP stack, and wire `port`/`endpoint` `remote-endpoint` links across every stage listed in `pipelines[*].stages`.
4. **Verify link topology before tuning apps:** Inspect the live media graph with `media-ctl -p -d /dev/mediaN` and capture test frames with `v4l2-ctl --stream-mmap` or `gst-launch-1.0`. Treat an adapted sensor as unverified until physical capture succeeds.

## Display and Audio (`ES8311` and Expansion I2S/SAI)

- **MIPI DSI, HDMI, and DP Alt-Mode:** Verify panel power, reset, backlight, and HPD `control_signals`, check `slot_allocations` (`vop2_vp`) ownership, and confirm link detection with `/sys/class/drm/*/status`, `/sys/class/drm/*/modes`, and `aplay -l` (for HDMI/DP audio).
- **Onboard codec (`ES8311` etc.) vs expansion I2S/SAI:** Never collide with `onboard_occupied` codec I2C addresses or headphone/PA GPIOs. On expansion headers, check `mux_group_conflicts` (do not mix `m0` and `m1` SAI groups), `dt_binding_notes` (`rockchip,sai-tx-route` or `CLK_SAI*_MCLKOUT_TO_IO`), and `TXS0108E` speed/capacitance `part_limits` whenever the chosen SAI pins pass through a level shifter. To verify raw I2S waveforms without an I2C codec, pair a `compatible = "linux,spdif-dit"` dummy codec node with a `compatible = "simple-audio-card"` node referencing the exact SAI `dt_label` and `dt_pinctrl_phandles`, then confirm `BCLK`/`LRCK`/`MCLK`/`SDO` on an analyzer or scope.

## SoC Internal Accelerators and Multimedia Modules

Rockchip SoC compute and multimedia engines (`gpu`, `npu`, `video_codec`, `rga`, `display`) appear as first-class targets (`target_kind: "internal_module"`):

```bash
python3 <skill-dir>/scripts/cli.py lookup --board <board> --revision <rev> \
  [--branch <vendor|edge>] --target-kind internal_module [--target <id>] --fields modules
```

`--fields modules` returns each module's branch-resolved `dt_label`, `default_status`, `opp_table` (frequencies and voltages), `normal_rates_hz`, `supply_rails`, `companion_nodes` (power domains, IOMMU, sub-cores), and prebuilt `available_overlays`. On a live board, `probe.py` collects `internal_modules.devfreq`, `drm_accel`, and `regulators`, and `cli.py reconcile --probe` compares runtime frequencies and enablement against the baseline (`internal_module_runtime`).

Because `catalog.json` focuses on static accelerator OPPs (`gpu`, `npu`, `vop`, etc.), runtime states such as CPU `cpufreq` clusters, DDR `dmc` devfreq, thermal trip points, and active governors depend on the booted kernel and workload. Read those values on demand in one batched, filtered read-only command on the target board (see [Diagnostics and Handoff](diagnostics-and-handoff.md)), or ask the user to run that command when the board is unreachable rather than recalling frequencies or paths from memory.

When tuning GPU/NPU/VPU/RGA performance or enabling disabled blocks: check both DT `default_status` and `companion_nodes`, verify `opp_table` and `supply_rails` voltage limits before lowering or raising OPPs via DT overlays, monitor thermal throttling alongside active `devfreq` rates, and remember that proprietary userspace NPU/MPP runtimes may require `vendor` kernel drivers (`rknpu`, `mpp`) that behave differently on `edge`.

## Sustained-Streaming Integration

Build V4L2, GStreamer, DRM/KMS, RKNN/MPP, and ALSA pipelines around verified `media-ctl` topologies, MMAP/DMABUF zero-copy buffers, frame-drop/overrun telemetry, and `vop2_vp`/DVFS thermal headroom so continuous media capture and inference hold deterministic latency under load.
