---
schema_version: "2.0.0"
topic_id: highspeed-storage-and-net
skill: seeed-rk-peripherals
title: PCIe, Mini-PCIe, USB-C/Hub, Ethernet, and Storage Bring-Up
covers_journeys:
  - UJ-5
peripheral_queries:
  - "--target <id> --interface pcie --fields dt"
  - "--target <id> --interface usb --fields dt"
  - "--target <id> --interface ethernet --fields dt"
  - "--fields power"
  - "--fields system-traits"
decision_axes:
  - scarce_combphy_slots
  - prerequisite_chains_and_dip_switches
  - power_rail_and_reset_timing
  - usb_hub_and_typec_pd_topology
  - dynamic_link_enumeration
interfaces:
  - pcie
  - usb
  - sdio
  - ethernet
  - storage
---

# PCIe, Mini-PCIe, USB-C/Hub, Ethernet, and Storage Bring-Up

Use this guide for M.2 Key-M NVMe, Mini-PCIe modems/cards (with SIM and DIP switches), USB-C (OTG/DRD, PD, DP Alt-Mode), onboard USB Hubs, RGMII/PCIe Ethernet, SDIO Wi-Fi, and eMMC/MicroSD storage topology.

## Scarce ComboPHY (`combphy`) Slots and Multi-Stage Pipelines

High-speed links frequently multiplex shared SoC `combphy` SerDes lanes across `pcie`, `usb3`, and `sata`, and compose multi-stage chains (`pcie -> combphy`, `usb -> combphy`, `gmac -> mdio -> phy`). Query `--target <id> --fields dt`, `--fields power`, and `--fields occupied` to check `slot_allocations` (`combphy` ownership and whether a slot is `shared`) and ensure every controller and downstream PHY stage in `pipelines` is enabled together.

## Multi-Hop Prerequisite Chains Before Link Training

Always read `board_resources.prerequisites` (ordered topologically) when a PCIe, USB, cellular, or Wi-Fi device fails to enumerate:

1. **Switched rails and shared regulators (`--fields power`):** Check `switched_peripheral_rails` (`enable_gpio`, `active_state`, `suspend_policy`, `shared_targets`). Several high-speed slots can share a single switched regulator, so power-cycling or suspending one port can drop sibling links.
2. **External PCIe clock buffers vs. internal refclk:** Some M.2 slots depend on an external PCIe reference clock generator (`init_role="clock_buffer"`) powered by its own rail, whereas others use internal SoC refclk. Follow `board_resources.prerequisites` for the exact connector instead of assuming.
3. **Mini-PCIe, `hardware_condition` DIP switches, and SIM:** Mini-PCIe slots often route PCIe, USB, I2C, or SPI through onboard buffers/shifters gated by physical DIP switches (`hardware_condition`, `dip_switches`). Confirm physical DIP switch positions match the intended bus and inspect `sim_slot` and `control_signals` (`reset`, `pwdn`, `det` on native SoC GPIO vs I2C expander) before debugging modem drivers.
4. **USB Hub reset and VBUS chains:** Type-A ports behind an onboard USB Hub (such as `GL852G` or `VL822`) rely on a strict chain: logic power -> I2C expander (if controlling VBUS/reset) -> VBUS rail -> Hub reset hog (`init_role="reset_hog"`). Missing any step prevents all downstream ports from enumerating.
5. **USB-C OTG / PD / Alt-Mode:** Check `onboard_occupied` for the Type-C PD controller (e.g., `AW35615` / `FUSB302` on I2C) and VBUS OTG rail. Remember that Armbian images sometimes bind the DRD USB0 port to USB Gadget (`usb0` / `ttyGS0`) by default—inspect `/sys/class/typec/` and `ip link` to confirm the live role.
6. **SDIO / Wi-Fi power sequences (`sdio_pwrseq`):** Check `board_bridges` (`init_role="power_sequence"`) and dependencies (commonly an external 32 kHz RTC clock in `board_clocks` plus a switched regulator) and verify `onboard_occupied` so header cards do not collide with onboard Wi-Fi/BT.

## Ethernet and Boot/Storage Topology

- **RGMII GMAC vs. PCIe NIC:** Native GMAC ports follow `gmac -> mdio -> phy` (`phy_reset`, `default_pinctrl`), whereas PCIe NICs (such as 2.5GbE `RTL8125`) depend on PCIe link training, a switched rail, and NIC driver Kconfigs (`CONFIG_R8169` etc.). Check `/proc/cmdline` for `pcie_aspm=off` if PCIe NIC link instability or AER errors appear. Never assume `eth0`/`end0` ordering—resolve `/sys/class/net/<iface>/device` (`mmio` vs PCI BDF) via `probe` `controller_nodes.net`.
- **Storage media (`--fields system-traits`):** Inspect `system_traits.boot_media_topology` (`spi_nor_present`, `boot_order`, `uboot_env_location`, storage controllers). Because `/dev/mmcblk0` and `/dev/mmcblk1` can swap between MicroSD and eMMC across kernels (`vendor` vs `edge`), always verify `/sys/block/mmcblk*/device/type` (`SD` vs `MMC`) or `findmnt` before partitioning or flashing.

## Read-Only Link Checks and Durable Integration

Inspect live link state read-only (`lspci -nnvv`, `/sys/bus/pci/devices/*/current_link_{speed,width}`, `lsusb -t`, `/sys/class/typec/`, `ip -s link`, `ethtool <iface>`, `/sys/class/regulator/regulator.*/{name,state,microvolts}`) before tweaking drivers. Anchor `udev` or `systemd.link` rules to PCI BDF, USB physical port paths, MMIO controller paths, or filesystem UUIDs—and when renaming network interfaces via `udev`, assign custom non-colliding interface names rather than reusing kernel-assigned `ethN` names. Tie cellular modem scripts (ModemManager/QMI/MBIM) to the board's DIP switches and power/reset sequence, and verify sustained throughput under load.
