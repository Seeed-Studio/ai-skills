---
schema_version: "2.0.0"
topic_id: highspeed-storage-and-net
skill: seeed-rk-peripherals
title: PCIe, Mini-PCIe, USB-C/Hub, Ethernet, and Storage Bring-Up
covers_journeys:
  - UJ-1
  - UJ-5
peripheral_queries:
  - "--connector <id> --interface pcie --fields dt"
  - "--connector <id> --interface usb --fields dt"
  - "--connector <id> --interface ethernet --fields dt"
  - "--connector <id> --interface storage --fields dt"
  - "--fields power"
  - "--fields occupied"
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

Use this guide for M.2 Key-M NVMe, Mini-PCIe (4G/LTE/LoRa + SIM + DIP switches), USB-C
(OTG/DRD, PD, DP Alt-Mode), USB Hubs, RGMII/PCIe Ethernet ports, MicroSD, and onboard
storage topology.

## 1. Scarce `combphy` Slots and Multi-Stage Topologies

High-speed interfaces frequently share SoC ComboPHYs (`combphy`) and power/clock chains.
Query `lookup --connector <conn> --fields dt`, `--fields power`, and `--fields occupied`:

- **Check `slot_allocations` (`combphy`):** Confirm which `combphy` slot serves the
  target connector (`pcie` vs `usb3` vs `sata`) and whether it is dedicated or shared.
- **Check `pipelines`:** High-speed links compose multiple nodes (`pcie -> combphy`,
  `usb -> combphy`, `gmac -> mdio -> phy`). Enablement requires both the controller and
  downstream PHY stage.
- **Check `secondary_controller_refs`:** Multifunction ports (such as USB-C OTG with DP
  Alt-Mode) reference secondary controllers (`dp`, audio) in addition to the primary USB
  controller.

## 2. Multi-Hop Prerequisites, DIP Switches, Clocks, and Power Rails

Always read `board_resources.prerequisites` (returned in dependency order) before
debugging missing PCIe/USB enumeration:

1. **Switched power & reset chains:** Check `--fields power` for `switched_peripheral_rails`
   (`enable_gpio`, `active_state`, `suspend_policy`, `shared_connectors`). Several ports
   share a single switched rail—powering down or resetting one rail can affect sibling
   high-speed ports.
2. **External PCIe clock buffers vs. SoC internal refclk:** Some M.2 slots require an
   external PCIe reference clock buffer (`init_role="clock_buffer"`) powered by its own
   switched rail before link training, whereas other slots use the SoC internal refclk.
   Follow `board_resources.prerequisites` for the exact connector rather than assuming.
3. **Mini-PCIe (4G/LTE / LoRa), `hardware_condition` DIP switches, and SIM:**
   - Mini-PCIe slots commonly combine multiple buses (`usb`, `pcie`, `i2c`, `spi`) with
     onboard buffers (`TCA9801`) or level shifters (`TXS0108E`) gated by physical DIP
     switches (`hardware_condition`, e.g., `SW*`). Verify the physical DIP switch position
     matches the intended bus before debugging software.
   - Check `slot_spec.sim_slot`, `control_signals` (`reset`, `pwdn`, `det`), and whether
     reset/CS lines route through an I2C expander (`PCA9535` etc.) or native SoC GPIO.
4. **USB Hub reset & VBUS chains:**
   - Downstream Type-A USB stacks behind an onboard Hub IC (such as `GL852G` or `VL822`)
     depend on a multi-hop chain: logic power rail -> I2C expander (if used for VBUS/reset)
     -> VBUS rail -> Hub reset hog (`init_role="reset_hog"`, `gpio_or_control`).
   - Verify all hops and `required_configs` (e.g., `CONFIG_USB_XHCI_HCD`,
     `CONFIG_USB_DWC3_OF_SIMPLE`, `CONFIG_GPIO_PCA953X`) are active.
5. **USB-C OTG / PD / Alt-Mode:**
   - Check `onboard_occupied` for the Type-C PD/Alt-Mode controller (such as `AW35615` /
     `CONFIG_TYPEC_FUSB302` on I2C), VBUS OTG rail (`vcc5v0-otg` or equivalent), and role
     configuration.
   - Note that Armbian images may bind USB0 DRD to USB Gadget (`usb0` / `ttyGS0`) by
     default; verify current role via `/sys/class/typec/` and `ip link`.
6. **SDIO / Wi-Fi power sequences (`sdio_pwrseq`):**
   - Check `board_bridges` (`init_role="power_sequence"`) and `depends_on_refs` (often
     requiring an external RTC 32 kHz clock `board_clocks` + regulator before SDIO
     probing) and verify `onboard_occupied` so external accessories do not collide with
     onboard Wi-Fi/BT.

## 3. Ethernet and Storage Notes

- **RGMII GMAC vs. PCIe Ethernet:**
  - Native RGMII ports use `gmac -> mdio -> phy` (`RTL8211F` etc.) with PHY reset timing
    (`phy_reset`) and `default_pinctrl`.
  - PCIe-attached NICs (such as 2.5GbE `RTL8125`) depend on PCIe link training, a shared
    power rail, and NIC driver Kconfigs (`CONFIG_R8169` etc.). Check `cmdline` for
    `pcie_aspm=off` if link-stability issues appear.
  - Map interface names (`ethN`, `endN`) to physical ports using `/sys/class/net/<iface>/device`
    (`mmio` for GMAC or PCI BDF for PCIe NIC)—never assume `end0`/`end1` ordering without
    checking `probe` `controller_nodes.net`.
- **Storage (M.2 NVMe, MicroSD, eMMC, SPI NOR):**
  - Check `lookup --fields system-traits` `boot_media_topology` (`spi_nor_present`,
    `boot_order_vendor`/`edge`, `storage_controllers`).
  - MicroSD vs eMMC `/dev/mmcblk*` device numbers can shift across kernels and boot order;
    always inspect `/sys/block/mmcblk*/device/type` (`SD` vs `MMC`) or `findmnt` before
    partitioning or flashing.

## 4. Link Enumeration and Health Checks (Read-Only)

- **PCIe / NVMe / PCIe NIC:** `lspci -nnvv`, `cat /sys/bus/pci/devices/*/current_link_{speed,width}`,
  `lsblk -d -o NAME,MODEL,TRAN,SIZE`.
- **USB / Hub / Type-C:** `lsusb -t`, `/sys/class/typec/`, `dmesg | grep -iE 'xhci|dwc3|usb|typec'`.
- **Ethernet:** `ip -s link show`, `ethtool <iface>` (speed, duplex, link detected),
  `readlink -f /sys/class/net/<iface>/device`.
- **Regulators:** `grep -H . /sys/class/regulator/regulator.*/{name,state,microvolts}`.

## 应用集成与持续负载

Synthesize persistent `udev` and netlink hotplug handling, modem bring-up scripts, and storage
or network throughput tooling directly from the verified topology and power/DIP constraints:

- Key `udev` rules on PCI BDF, USB physical port path, or MMIO controller path, and identify
  `/dev/mmcblk*` and NVMe devices via `/sys/block/*/device/type` or UUID rather than boot-order
  device indices.
- Integrate cellular modem setup (ModemManager, QMI, MBIM, or PPP) with the board's DIP switch
  (`hardware_condition`) and switched power/reset sequences, and instrument link/I/O throughput
  for sustained-load verification.
