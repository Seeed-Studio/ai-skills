---
schema_version: "2.0.0"
topic_id: media-and-mipi-bringup
skill: seeed-rk-peripherals
title: MIPI CSI, DSI, HDMI, DP, and Audio/I2S Bring-Up
covers_journeys:
  - UJ-5
  - UJ-11
peripheral_queries:
  - "--connector <id> --interface mipi_csi --fields dt"
  - "--connector <id> --interface mipi_dsi --fields dt"
  - "--connector <id> --interface hdmi --fields dt"
  - "--connector <id> --interface dp --fields dt"
  - "--connector <id> --interface i2s --fields dt"
  - "--fields power"
decision_axes:
  - scarce_vop2_vp_slots
  - multi_node_pipelines_and_endpoints
  - rockchip_camera_module_and_simple_audio_card
  - prerequisites_clocks_and_control_polarity
  - branch_kconfig_differences
interfaces:
  - mipi_csi
  - mipi_dsi
  - hdmi
  - dp
  - i2s
  - audio
---

# MIPI CSI, DSI, HDMI, DP, and Audio/I2S Bring-Up

Use this guide for MIPI CSI camera integration (including camera modules not in the catalog
per `UJ-11`), MIPI DSI panels, HDMI TX/RX, DisplayPort Alt-Mode, and onboard or header
I2S/SAI audio.

## 1. Multi-Node Pipelines, Scarce Slots, and Branch Checks

Unlike flat serial buses, media and display interfaces rely on multi-stage SoC pipelines
and scarce hardware blocks. Always query `lookup --connector <conn> --fields dt` (and
`--fields pins` / `--fields power` as needed):

1. **Disambiguate branch (`vendor` vs `edge`):** Media drivers and Kconfigs differ sharply
   between `vendor` (Rockchip `rkcif`/`rkisp`/`csi2_dphy`) and `edge` (mainline V4L2/PHY
   symbols). Confirm `image` branch before writing overlays or checking `kernel_configs`.
2. **Inspect `pipelines` (`stages` & `ports_hint`):** Every stage in the pipeline (e.g.,
   `csi2_dphy -> mipi_csi2 -> rkcif -> rkisp`, or `vop2_vp -> dsi/hdmi/dp -> phy`) must be
   enabled and linked via `port`/`endpoint` nodes.
3. **Inspect `slot_allocations` (`vop2_vp`):** Display video ports (`vp0`..`vp3`) are a
   scarce SoC pool. Check `owner_connector_ref` and `status` (`occupied`, `shared`, `free`)
   before enabling DSI, HDMI, or DP Alt-Mode so two displays do not collide on the same VP.
4. **Inspect `board_resources.prerequisites`, `board_clocks`, and `power_rails`:**
   Camera and display connectors frequently depend on an I2C GPIO expander (`PCA9535` or
   equivalent), a switched power rail (`cam*_pwr`), a board clock (`24 MHz` sensor XCLK
   with branch-specific `dtb_state`), and `control_signals` (`reset`, `pwdn`, `hpd`).
5. **Inspect `dt_discrepancies` and `conflict_groups`:** Check for swapped camera
   reset/pwdn signals or shared companion I2C buses with headers before powering on.

## 2. MIPI CSI Camera Bring-Up & Unarchived Module Adaptation (`UJ-11`)

### Prebuilt Overlays First
Check `image_dt_context.dt_overlay_contract.available_overlays` for prebuilt camera
`.dtbo` entries (such as supported RPi camera overlays) and enable via `overlays=` when
applicable.

### Adapting a Camera Module Not in the Catalog (`unverified`)
When the user brings a new sensor datasheet not yet archived:

1. **Electrical & Pin Compatibility (`--fields pins` + datasheet):**
   - Compare `fpc_spec.fpc_pins` signal order (MIPI data/clock lanes, lane count, GND,
     companion I2C SDA/SCL, MCLK, power supply voltage) against the module's FPC pinout.
   - Check `fpc_spec.control_signals` (`role`, `active_state`: `high`, `low`, or
     `module_defined`, and `soc_pad` vs `expander_ref`). Verify reset/power-down polarities
     against `dt_discrepancies` and the sensor datasheet.
   - Trace `board_resources.prerequisites` to ensure the upstream I2C expander and
     switched camera supply rail are enabled and within current limits.
2. **Driver & Kconfig Check (`--fields dt`):**
   - Check `kernel_configs` for the sensor driver (`CONFIG_VIDEO_<SENSOR>`) and Rockchip
     capture stack (`CONFIG_VIDEO_ROCKCHIP_CIF`, `CONFIG_VIDEO_ROCKCHIP_ISP`,
     `CONFIG_PHY_ROCKCHIP_CSI2_DPHY` on `vendor`, or mainline equivalents on `edge`).
   - If the sensor driver or required pipeline Kconfig is `n`, block runtime
     `user_overlays=` (`AD-15`) and hand off via `handoff.json`.
3. **Rockchip Camera DT Overlay Pattern:**
   - Place the sensor node under the companion I2C `dt_label` (`i2c_controller_ref`),
     binding `clocks` (board XCLK `dt_label`), `power`/`reset-gpios`/`pwdn-gpios`
     matching `control_signals`, and `pinctrl-0`.
   - Include Rockchip vendor sensor metadata properties when targeting the vendor ISP
     pipeline:
     - `rockchip,camera-module-index`
     - `rockchip,camera-module-facing` (`"back"` / `"front"`)
     - `rockchip,camera-module-name`
     - `rockchip,camera-module-lens-name`
   - Wire the OF graph `port`/`endpoint` chain matching `pipelines[*].stages[*].ports_hint`
     (sensor `remote-endpoint` -> `csi2_dphy` input endpoint -> `mipi_csi2` -> `rkcif` ->
     `rkisp`), and set `status = "okay"` on each required stage and `board_clocks` node.
4. **Trial Capture & Honest State:**
   - Keep `support_state` as `unverified` until physical test capture succeeds.
   - Verify link topology (`media-ctl -p -d /dev/mediaN`), subdev format/exposure, and
     capture a recognizable test frame (`v4l2-ctl --stream-mmap ...` or `gst-launch-1.0`).

## 3. Display Pipelines (MIPI DSI, HDMI TX/RX, DP Alt-Mode)

- **MIPI DSI:** Verify panel power/reset/backlight `control_signals`, lane count, and
  assigned `vop2_vp` slot in `slot_allocations`. Check whether the assigned VP is `shared`
  with another display port (such as USB-C DP Alt-Mode).
- **HDMI TX / RX & DP Alt-Mode:** Check `secondary_controller_refs` (e.g., Type-C DP Alt
  coupling `usb` + `dp` + `audio`), `vop2_vp` slot ownership, and HPD (`control_signals`
  `role="hpd"` / `role="det"`). Note `default_pinctrl` on wide fixed buses (HDMI/DP).
- **Read-only status checks:** `grep -H . /sys/class/drm/*/status` and `cat /sys/class/drm/*/modes`;
  for HDMI audio/DP audio, verify ALSA playback devices with `aplay -l`.

## 4. Audio (`ES8311` Onboard Codec & Expansion I2S/SAI)

1. **Onboard Codec (`ES8311` etc.):** Check `onboard_occupied` for the codec's I2C bus/address,
   headphone detect, and PA enable controls; verify ALSA card naming via `aplay -l` / `arecord -l`.
2. **Expansion Header I2S / SAI Bring-Up:**
   - Query `lookup --connector <id> --interface i2s --fields dt`.
   - Check `mux_group_conflicts` (do not mix `m0` and `m1` SAI pins) and `dt_binding_notes`
     (such as `rockchip,sai-tx-route` or MCLK direction clocks like `CLK_SAI*_MCLKOUT_TO_IO`).
   - Check `active_path_constraints` (`TXS0108E` capacitive/frequency limits on high bitrates).
   - **Custom dummy/codec overlay pattern:** Check `CONFIG_SND_SIMPLE_CARD` and
     `CONFIG_SND_SOC_SPDIF` in `kernel_configs`. When testing raw I2S output without an I2C
     codec, pair a `compatible = "linux,spdif-dit"` dummy codec node with a
     `compatible = "simple-audio-card"` sound node referencing the exact SAI `dt_label`
     (e.g., `&saiN`) and `pinctrl_groups` `dt_pinctrl_phandles`, setting both SAI and
     card `status = "okay"`.
   - Verify BCLK/LRCK/MCLK/SDO waveforms with a logic analyzer or oscilloscope before
     declaring external I/O `validated`.

## 应用集成与持续负载

Synthesize V4L2, GStreamer, OpenCV, DRM/KMS, and ALSA capture or playback pipelines directly
from the verified `media-ctl` topology, V4L2/DRM/ALSA nodes, and `vop2_vp` slot constraints:

- Implement format/resolution negotiation, MMAP/DMABUF ring-buffer sizing, A/V sync, and
  frame-drop or overrun instrumentation in application code (scoping NPU/MPP hardware
  acceleration separately when needed).
- Monitor shared bus contention (`conflict_groups`), power rails, and DVFS thermal throttling
  alongside userspace threads so continuous streaming remains deterministic under load.
