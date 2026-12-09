"""Pure-stdlib unit test suite for seeed-rk-peripherals schemas, maintain.py, and cli.py.

Runs cleanly under `python3 -I -S -m unittest discover -s skills/seeed-rk-peripherals/tests -v`.
Uses synthetic temp fixtures only (no production RK3576/RK3588 schematic data).
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

TESTS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = TESTS_DIR.parent
SCRIPTS_DIR = SKILL_ROOT / "scripts"
SCHEMAS_DIR = SKILL_ROOT / "assets" / "schemas"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _core  # noqa: E402
import cli  # noqa: E402
import maintain  # noqa: E402


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _build_synthetic_skills_tree(root: Path, *, include_system: bool = False) -> Path:
    """Create a complete valid synthetic skills/ tree with multi-rev board & 4 connector classes."""
    skills_dir = root / "skills"
    peri = skills_dir / "seeed-rk-peripherals"
    shutil.copytree(SCHEMAS_DIR, peri / "assets" / "schemas")

    # SKILL.md (valid Agent Skills 1.0, < 250 lines, no maintain.py)
    _write(
        peri / "SKILL.md",
        """---
name: seeed-rk-peripherals
description: Synthetic test skill for Seeed RK peripherals.
---

# Seeed RK Peripherals (Test Fixture)

- See [I2C Bus Guide](references/i2c-guide.md)
- See [Support Matrix](references/SUPPORT.md)
""",
    )

    # Valid topic
    _write(
        peri / "references" / "i2c-guide.md",
        """---
topic_id: i2c-guide
skill: seeed-rk-peripherals
title: Synthetic I2C Guide
covers_journeys:
  - UJ-1
peripheral_queries:
  - "--interface i2c"
decision_axes:
  - voltage_domain
interfaces:
  - i2c
  - gpio
---

# Synthetic I2C Guide

## Overview

Use `cli.py lookup` to inspect I2C controller paths.
""",
    )

    # SoC XML
    soc_path = _write(
        peri / "assets" / "data" / "socs" / "rk-synth.xml",
        """<?xml version="1.0" encoding="UTF-8"?>
<soc id="rk-synth" schema_version="1.0.0">
  <name>Rockchip Synth SoC</name>
  <sources>
    <source kind="datasheet" path_or_url="datasheets/rk-synth.pdf" locator="p.12"/>
  </sources>
  <controllers>
    <controller id="i2c1" type="i2c" mmio="fe5a0000.i2c" compatible="rockchip,rk3399-i2c" bus_hint="1" max_freq_hz="400000"/>
    <controller id="i2c4" type="i2c" mmio="fe5d0000.i2c" compatible="rockchip,rk3399-i2c" bus_hint="4"/>
    <controller id="gpio0" type="gpio" mmio="fdd60000.gpio" compatible="rockchip,gpio-bank"/>
    <controller id="pcie0" type="pcie" mmio="fe150000.pcie"/>
    <controller id="usb0" type="usb" mmio="fc000000.usb"/>
  </controllers>
  <pads>
    <pad name="GPIO0_A1" power_domain="VCCIO_3V3" default_fn="gpio0">
      <alt fn="i2c1_sda" controller_ref="i2c1" interface="i2c" signal="SDA"/>
    </pad>
  </pads>
  <boot_and_wdt boot_soc="rksynth" internal_watchdog="dw_wdt"/>
</soc>
""",
    )

    # Board XML (with sibling isolation)
    board_path = _write(
        peri / "assets" / "data" / "boards" / "seeed" / "synth-devkit" / "board.xml",
        """<?xml version="1.0" encoding="UTF-8"?>
<board id="synth-devkit" schema_version="1.0.0">
  <sources>
    <source kind="schematic" path_or_url="schematics/synth-devkit.xml" locator="sheet 1"/>
  </sources>
  <identity>
    <commercial_name>Seeed Synth DevKit</commercial_name>
    <vendor>seeed</vendor>
    <soc_ref>rk-synth</soc_ref>
    <aliases><alias>synth-dk</alias></aliases>
    <not_applicable_to>
      <board reason="Different carrier pinout and EEPROM bus">synth-industrial</board>
    </not_applicable_to>
  </identity>
  <onboard_occupied>
    <item id="occ-eeprom" controller_ref="i2c4" interface="i2c" address="0x57" device="AT24C256" reason="Board identity EEPROM"/>
  </onboard_occupied>
  <onboard_controls>
    <control id="ctrl-led0" kind="led" label="USER_LED" controller_ref="gpio0" gpio_or_node="gpiochip0:5" active_state="high"/>
  </onboard_controls>
  <system_traits>
    <boot_soc>rksynth</boot_soc>
    <boardfamily>rk35xx</boardfamily>
    <identity_eeprom present="true" i2c_controller="fe5d0000.i2c" bus_hint="4" address="0x57" magic_hex="726b" board_code="synth00A0"/>
    <hw_id method="saradc" channel_or_gpios="in_voltage2_raw"/>
    <boot_media_topology spi_nor_present="true" uboot_env_location="spi_nor">
      <boot_order_vendor><item>emmc</item><item>nvme</item></boot_order_vendor>
      <boot_order_edge><item>emmc</item><item>sd</item></boot_order_edge>
      <storage_controllers><item>fe2e0000.mmc</item></storage_controllers>
    </boot_media_topology>
    <dtb_and_overlays vendor_fdt="rockchip/rk-synth-vendor.dtb" edge_fdt="rockchip/rk-synth-edge.dtb" overlay_prefix="rk-synth">
      <default_overlays_vendor><item>rk-synth-i2c1</item></default_overlays_vendor>
    </dtb_and_overlays>
    <watchdog topology="soc_internal" reset_persists_across_reboot="false">
      <required_systemd_knobs><item>RuntimeWatchdogSec=15</item></required_systemd_knobs>
    </watchdog>
    <power_and_suspend default_allow_suspend="false">
      <switched_peripheral_rails><item>vcc3v3_pcie</item></switched_peripheral_rails>
    </power_and_suspend>
    <recovery_controls maskrom_trigger="Hold MASKROM button on power-on" recovery_trigger="Hold RECOV button" reset_trigger="Press RESET"/>
    <dkms_requirements install_headers_required="true">
      <packages><item>aic8800-dkms</item></packages>
    </dkms_requirements>
  </system_traits>
</board>
""",
    )

    # Pins XML rev v1.0 (all 4 connector classes)
    pins_v1_path = _write(
        peri / "assets" / "data" / "boards" / "seeed" / "synth-devkit" / "revisions" / "v1.0" / "pins.xml",
        """<?xml version="1.0" encoding="UTF-8"?>
<pins id="synth-devkit-v1-0-pins" schema_version="1.0.0" board_ref="synth-devkit" revision="v1.0">
  <sources>
    <source kind="schematic" path_or_url="schematics/synth-devkit-v1.0.xml" locator="sheet 4-10"/>
  </sources>
  <connectors>
    <connector id="j1-40pin" class="pin_header" label="40-Pin Header" silkscreen="J1" pin_count="4" pitch_mm="2.54" voltage_nominal="3.3V" notes="Synthetic header notes">
      <interfaces>
        <interface>i2c</interface>
        <interface>gpio</interface>
      </interfaces>
      <power_rails>
        <rail name="VCC_3V3" voltage="3.3V" max_current_ma="500" switched="false"/>
      </power_rails>
      <active_path_constraints>
        <constraint id="ls-txs0108" ic="TXS0108E" type="level_shifter" voltage_side_a="1.8V" voltage_side_b="3.3V" max_freq_hz="400000" notes="Weak internal pull-ups; avoid heavy capacitive loads"/>
      </active_path_constraints>
      <header_pins>
        <pin number="1" name="3V3" net="VCC_3V3" default_state="power" endpoint_kind="power" voltage="3.3V"/>
        <pin number="2" name="GND" net="GND" default_state="gnd" endpoint_kind="gnd" voltage="0V"/>
        <pin number="3" name="I2C1_SDA" net="I2C1_SDA_3V3" default_state="connected" endpoint_kind="soc_pad" soc_pad="GPIO0_A1" controller_ref="i2c1" bus_hint="i2c-1" voltage="3.3V" conflict_group_ref="cg-i2c1" active_path_constraint_ref="ls-txs0108">
          <iomux_alts>
            <alt fn="i2c1_sda" interface="i2c" signal="SDA" controller_ref="i2c1"/>
            <alt fn="gpio0_a1" interface="gpio" signal="GPIO0_A1" controller_ref="gpio0"/>
          </iomux_alts>
        </pin>
        <pin number="4" name="EXP_IO0" net="PCA_P00" default_state="nc_by_default" endpoint_kind="io_expander" expander_ref="pca9535@0x21" expander_line="0" voltage="3.3V"/>
      </header_pins>
    </connector>
    <connector id="j2-csi0" class="fpc_ribbon" label="MIPI CSI0" silkscreen="J2" pin_count="22" pitch_mm="0.5" voltage_nominal="1.8V">
      <interfaces><interface>mipi_csi</interface><interface>i2c</interface></interfaces>
      <fpc_spec lanes="4-lane" i2c_controller_ref="i2c1" mclk="24MHz">
        <fpc_pins>
          <pin number="1" name="GND" role="gnd" voltage="0V"/>
          <pin number="2" name="CAM_SDA" role="i2c" voltage="1.8V" controller_ref="i2c1"/>
        </fpc_pins>
        <control_gpios><item>CAM0_RESET_L</item></control_gpios>
      </fpc_spec>
    </connector>
    <connector id="j3-mpcie" class="expansion_slot" label="Mini-PCIe" silkscreen="J3" voltage_nominal="3.3V">
      <interfaces><interface>pcie</interface><interface>usb</interface></interfaces>
      <slot_spec sim_slot="true" form_factor="mini-pcie">
        <buses>
          <bus interface="pcie" controller_ref="pcie0" lanes="x1" bus_hint="pcie0"/>
          <bus interface="usb" controller_ref="usb0" bus_hint="usb2"/>
        </buses>
        <dip_switches>
          <switch ref="SW1" state="ON" effect="Routes USB2 to Mini-PCIe"/>
        </dip_switches>
      </slot_spec>
    </connector>
    <connector id="j4-usbc" class="standard_port" label="USB-C OTG" silkscreen="J4" voltage_nominal="5.0V">
      <interfaces><interface>usb</interface></interfaces>
      <port_spec controller_ref="usb0" max_capability="USB 3.0 DRD"/>
    </connector>
  </connectors>
  <conflict_groups>
    <conflict_group id="cg-i2c1" severity="warning" description="I2C1 shared between J1 header and J2 CSI0">
      <members>
        <member connector_ref="j1-40pin" pin="3" signal="I2C1_SDA"/>
        <member connector_ref="j2-csi0" pin="2" signal="CAM_SDA"/>
      </members>
    </conflict_group>
  </conflict_groups>
  <dt_discrepancies>
    <discrepancy id="disc-i2c1" branch="vendor" connector_ref="j1-40pin" status="disabled_by_default" description="i2c1 disabled in default vendor DTB" resolution="Enable rk-synth-i2c1 overlay"/>
  </dt_discrepancies>
</pins>
""",
    )

    # Stack XML
    _write(
        peri / "assets" / "data" / "stacks" / "libi2c-stack.xml",
        """<?xml version="1.0" encoding="UTF-8"?>
<stack id="libi2c-stack" schema_version="1.0.0">
  <id>libi2c-stack</id>
  <name>Linux I2C User-Space Tools</name>
  <kind>c_library</kind>
  <supported_versions><item>4.3</item></supported_versions>
  <apt_or_repo_packages><item>libi2c-dev</item></apt_or_repo_packages>
  <build_dependencies><item>gcc</item></build_dependencies>
  <compatible_branches><item>vendor</item><item>edge</item></compatible_branches>
  <entry_headers_or_cli><item>linux/i2c-dev.h</item></entry_headers_or_cli>
  <sources>
    <source kind="vendor_doc" path_or_url="https://docs.kernel.org/i2c/" locator="dev-interface"/>
  </sources>
</stack>
""",
    )

    # Peripheral XMLs: one 3.3V compatible, one 5.0V conflicting
    _write(
        peri / "assets" / "data" / "peripherals" / "sensor-3v3.xml",
        """<?xml version="1.0" encoding="UTF-8"?>
<peripheral id="sensor-3v3" schema_version="1.0.0">
  <name>Synth 3.3V I2C Sensor</name>
  <model>SENS-33</model>
  <hardware_revision>revA</hardware_revision>
  <sources>
    <source kind="datasheet" path_or_url="datasheets/sens33.pdf" locator="p.2"/>
  </sources>
  <interfaces><interface>i2c</interface></interfaces>
  <electrical supply_voltage="3.3V" logic_voltage_nominal="3.3V" logic_voltage_min="3.0V" logic_voltage_max="3.6V" max_current_ma="20"/>
  <protocol default_address="0x48" max_freq_hz="400000"/>
  <software kernel_driver="lm75" dt_overlay="rk-synth-i2c1" stack_ref="libi2c-stack"/>
  <verification_transaction>
    <stimulus>Apply warm air to sensor probe</stimulus>
    <command_or_entry>read /sys/bus/i2c/devices/1-0048/hwmon/*/temp1_input</command_or_entry>
    <expected_external_observation>Temperature reading rises measurably above ambient</expected_external_observation>
  </verification_transaction>
</peripheral>
""",
    )

    _write(
        peri / "assets" / "data" / "peripherals" / "sensor-5v.xml",
        """<?xml version="1.0" encoding="UTF-8"?>
<peripheral id="sensor-5v" schema_version="1.0.0">
  <name>Synth 5.0V-Only Sensor</name>
  <model>SENS-50</model>
  <hardware_revision>revA</hardware_revision>
  <sources>
    <source kind="datasheet" path_or_url="datasheets/sens50.pdf" locator="p.1"/>
  </sources>
  <interfaces><interface>i2c</interface></interfaces>
  <electrical supply_voltage="5.0V" logic_voltage_nominal="5.0V" logic_voltage_min="4.5V" logic_voltage_max="5.5V" max_current_ma="50"/>
  <verification_transaction>
    <stimulus>External trigger</stimulus>
    <command_or_entry>read sensor</command_or_entry>
    <expected_external_observation>Valid 5V bus response</expected_external_observation>
  </verification_transaction>
</peripheral>
""",
    )

    # Image XML
    img_path = _write(
        peri / "assets" / "data" / "images" / "synth-devkit-vendor.xml",
        """<?xml version="1.0" encoding="UTF-8"?>
<image id="synth-devkit-vendor" schema_version="1.0.0" board_ref="synth-devkit" branch="vendor">
  <sources>
    <source kind="armbian_source" path_or_url="config/boards/synth-devkit.conf" locator="L1-L20"/>
  </sources>
  <kernel_version>6.1.172-vendor-rk35xx</kernel_version>
  <armbian_version>26.11.0-trunk</armbian_version>
  <fdt_file>rockchip/rk-synth-vendor.dtb</fdt_file>
  <overlay_prefix>rk-synth</overlay_prefix>
  <default_overlays><item>rk-synth-i2c1</item></default_overlays>
</image>
""",
    )

    # Verified XML with exact C14N SHA-256 of pins_v1_path and board_path
    pins_sha = _core.xml_c14n_sha256(pins_v1_path.read_bytes())
    board_sha = _core.xml_c14n_sha256(board_path.read_bytes())
    _write(
        peri / "assets" / "data" / "verified" / "case-sens33-v1.xml",
        f"""<?xml version="1.0" encoding="UTF-8"?>
<verified id="case-sens33-v1" schema_version="1.0.0">
  <sources>
    <source kind="board_observation" path_or_url="lab/log-001.txt" locator="run-1"/>
  </sources>
  <depends_on>
    <dep ref="synth-devkit-v1-0-pins" sha256="{pins_sha}"/>
    <dep ref="synth-devkit" sha256="{board_sha}"/>
  </depends_on>
  <binding board_ref="synth-devkit" revision="v1.0" image_ref="synth-devkit-vendor" connector_ref="j1-40pin" peripheral_ref="sensor-3v3" stack_ref="libi2c-stack"/>
  <operating_conditions>Room temp 25C, 3.3V rail, rk-synth-i2c1 overlay active</operating_conditions>
  <verification_transaction>
    <stimulus>Apply warm air to sensor probe</stimulus>
    <command_or_entry>cat /sys/bus/i2c/devices/1-0048/hwmon/hwmon0/temp1_input</command_or_entry>
    <expected_external_observation>Reading increased from 25100 to 34200 mC</expected_external_observation>
  </verification_transaction>
  <observed_external_result physical_io_confirmed="true">Measured 25.1C ambient rising to 34.2C under heat gun</observed_external_result>
  <recorded_at>2026-12-07</recorded_at>
  <recorded_by>test-harness</recorded_by>
</verified>
""",
    )

    if include_system:
        sys_dir = skills_dir / "seeed-rk-system"
        _write(
            sys_dir / "SKILL.md",
            """---
name: seeed-rk-system
description: Synthetic system skill for route validation.
---

# Seeed RK System

- [OTA Guide](references/ota-guide.md#recovery-flow)
""",
        )
        _write(
            sys_dir / "references" / "ota-guide.md",
            """---
topic_id: ota-guide
skill: seeed-rk-system
title: OTA Guide
covers_journeys:
  - UJ-9
peripheral_queries:
  - "--fields system-traits"
decision_axes:
  - boot_media_topology
entry_materials:
  - live_device
---

# OTA Guide

## Recovery Flow

Inspect boot media topology first.
""",
        )

    _ = (soc_path, img_path)
    return skills_dir


class TestPeripheralsEngine(unittest.TestCase):
    def test_e02_req_01_valid_and_invalid_checks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            skills_dir = _build_synthetic_skills_tree(Path(td), include_system=False)
            ok, _arch, _topics, errors, _warns, infos = maintain.run_check(skills_dir)
            self.assertTrue(ok, f"Expected valid fixture to pass, errors={errors}")
            # E02-REQ-01a: absent seeed-rk-system yields info skip notice
            self.assertTrue(any("seeed-rk-system" in i for i in infos))

            # 1) v1.2.2: optional not_applicable_to passes; empty or self-listing fails
            board_xml = skills_dir / "seeed-rk-peripherals/assets/data/boards/seeed/synth-devkit/board.xml"
            orig_board = board_xml.read_text(encoding="utf-8")
            board_xml.write_text(
                orig_board.replace(
                    "<not_applicable_to>\n      <board reason=\"Different carrier pinout and EEPROM bus\">synth-industrial</board>\n    </not_applicable_to>",
                    "",
                ),
                encoding="utf-8",
            )
            ok, _, _, errors, _, _ = maintain.run_check(skills_dir)
            self.assertTrue(ok, f"Expected optional not_applicable_to to pass under v1.2.2, got {errors}")
            board_xml.write_text(
                orig_board.replace(
                    "<board reason=\"Different carrier pinout and EEPROM bus\">synth-industrial</board>",
                    "<board reason=\"Self\">synth-devkit</board>",
                ),
                encoding="utf-8",
            )
            ok, _, _, errors, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok)
            self.assertTrue(any("not_applicable_to" in e or "itself" in e for e in errors))
            board_xml.write_text(orig_board, encoding="utf-8")

            # 2) Dangling controller_ref -> fail
            pins_xml = skills_dir / "seeed-rk-peripherals/assets/data/boards/seeed/synth-devkit/revisions/v1.0/pins.xml"
            orig_pins = pins_xml.read_text(encoding="utf-8")
            pins_xml.write_text(orig_pins.replace('controller_ref="i2c1"', 'controller_ref="i2c99"'), encoding="utf-8")
            ok, _, _, errors, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok)
            self.assertTrue(any("i2c99" in e for e in errors))
            pins_xml.write_text(orig_pins, encoding="utf-8")

            # 3) Bad frontmatter (missing interfaces) -> fail
            topic_md = skills_dir / "seeed-rk-peripherals/references/i2c-guide.md"
            orig_topic = topic_md.read_text(encoding="utf-8")
            topic_md.write_text(orig_topic.replace("interfaces:\n  - i2c\n  - gpio\n", ""), encoding="utf-8")
            ok, _, _, errors, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok)
            self.assertTrue(any("interfaces" in e for e in errors))

            # 4) Topic > 30 KB -> fail
            topic_md.write_text(orig_topic + ("x" * 31000) + "\n", encoding="utf-8")
            ok, _, _, errors, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok)
            self.assertTrue(any("30 KB" in e for e in errors))
            topic_md.write_text(orig_topic, encoding="utf-8")

            # 5) SKILL.md > 500 lines -> fail
            skill_md = skills_dir / "seeed-rk-peripherals/SKILL.md"
            orig_skill = skill_md.read_text(encoding="utf-8")
            skill_md.write_text(orig_skill + ("\nline" * 505), encoding="utf-8")
            ok, _, _, errors, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok)
            self.assertTrue(any("500" in e for e in errors))

            # 6) SKILL.md mentioning maintain.py -> fail
            skill_md.write_text(orig_skill + "\nRun maintain.py build\n", encoding="utf-8")
            ok, _, _, errors, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok)
            self.assertTrue(any("maintain.py" in e for e in errors))
            skill_md.write_text(orig_skill, encoding="utf-8")

            # 6b) Unshipped references/ paths in <source> or element text/attrs -> fail;
            #     optional <sources> on <image> + references/ in XML comments -> pass
            img_xml = skills_dir / "seeed-rk-peripherals/assets/data/images/synth-devkit-vendor.xml"
            orig_img = img_xml.read_text(encoding="utf-8")
            img_xml.write_text(
                orig_img.replace('path_or_url="config/boards/synth-devkit.conf"', 'path_or_url="references/armbian-build/synth.conf"'),
                encoding="utf-8",
            )
            ok, _, _, errors, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok)
            self.assertTrue(any("unshipped" in e.lower() for e in errors))

            img_xml.write_text(
                orig_img.replace("</default_overlays>", "<item>see references/armbian-build/synth.conf</item></default_overlays>"),
                encoding="utf-8",
            )
            ok, _, _, errors, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok)
            self.assertTrue(any("references/" in e for e in errors))

            no_src_img = (
                "<image id=\"synth-devkit-vendor\" schema_version=\"1.0.0\" board_ref=\"synth-devkit\" branch=\"vendor\">\n"
                "  <!-- Maintainer provenance: references/armbian-build/synth.conf L1-L20 -->\n"
                + orig_img.split("</sources>\n", 1)[1]
            )
            img_xml.write_text(no_src_img, encoding="utf-8")
            ok, _, _, errors, _, _ = maintain.run_check(skills_dir)
            self.assertTrue(ok, f"Expected image without <sources> and with comment provenance to pass, errors={errors}")
            img_xml.write_text(orig_img, encoding="utf-8")

            # 7) CLI exit code verification under python3 -I -S (E02-REQ-01 & E02-REQ-01a)
            proc_ok = subprocess.run(
                [sys.executable, "-I", "-S", str(SCRIPTS_DIR / "maintain.py"), "check", "--skills-dir", str(skills_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr)
            self.assertIn("seeed-rk-system", proc_ok.stdout)

            # Invalid CLI run returns non-zero with structured error on stderr
            skill_md.write_text(orig_skill + "\nRun maintain.py check\n", encoding="utf-8")
            proc_bad = subprocess.run(
                [sys.executable, "-I", "-S", str(SCRIPTS_DIR / "maintain.py"), "check", "--skills-dir", str(skills_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc_bad.returncode, 0)
            self.assertIn("[ERROR]", proc_bad.stderr)
            skill_md.write_text(orig_skill, encoding="utf-8")

    def test_e02_req_01a_system_routing_and_anchors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            skills_dir = _build_synthetic_skills_tree(Path(td), include_system=True)
            ok, _, _, errors, _, _ = maintain.run_check(skills_dir)
            self.assertTrue(ok, f"Expected valid system routes to pass, errors={errors}")

            # Break anchor in seeed-rk-system/SKILL.md
            sys_skill = skills_dir / "seeed-rk-system/SKILL.md"
            sys_skill.write_text(
                sys_skill.read_text(encoding="utf-8").replace("#recovery-flow", "#nonexistent-anchor"),
                encoding="utf-8",
            )
            ok, _, _, errors, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok)
            self.assertTrue(any("nonexistent-anchor" in e for e in errors))

    def test_e02_req_02_and_03_build_svg_and_stale_downgrade(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            skills_dir = _build_synthetic_skills_tree(Path(td), include_system=False)
            peri = skills_dir / "seeed-rk-peripherals"

            ok, generated, errors, _warns, _infos = maintain.run_build(skills_dir)
            self.assertTrue(ok, f"Build failed: {errors}")

            # Check catalog.json
            cat_path = peri / "assets" / "catalog.json"
            self.assertTrue(cat_path.is_file())
            catalog = json.loads(cat_path.read_text(encoding="utf-8"))
            for key in _core.CATALOG_TOP_LEVEL_FIELDS:
                self.assertIn(key, catalog)

            # Check pin_header ONLY SVG generation (j1-40pin yes; j2-csi0, j3-mpcie, j4-usbc no)
            wiring_dir = peri / "assets" / "wiring"
            svgs = sorted(p.name for p in wiring_dir.glob("*.svg"))
            self.assertEqual(svgs, ["synth-devkit-v1.0-j1-40pin.svg"])
            svg_text = (wiring_dir / svgs[0]).read_text(encoding="utf-8")
            self.assertIn("<svg ", svg_text)
            self.assertIn("I2C1_SDA", svg_text)

            # Check SUPPORT.md & initial validated state
            support_md = (peri / "references" / "SUPPORT.md").read_text(encoding="utf-8")
            self.assertIn("`validated`: 1", support_md)
            self.assertIn("`stale_needs_retest`: 0", support_md)

            # E02-REQ-03 / INV-2: Modify upstream pins.xml -> verified XML untouched, derived state stale_needs_retest
            verified_xml = peri / "assets/data/verified/case-sens33-v1.xml"
            verified_before = verified_xml.read_text(encoding="utf-8")
            pins_xml = peri / "assets/data/boards/seeed/synth-devkit/revisions/v1.0/pins.xml"
            pins_xml.write_text(
                pins_xml.read_text(encoding="utf-8").replace("Synthetic header notes", "Updated header notes v2"),
                encoding="utf-8",
            )

            ok2, _gen2, errors2, warns2, _ = maintain.run_build(skills_dir)
            self.assertTrue(ok2, f"Build after upstream change should succeed with stale downgrade: {errors2}")
            self.assertTrue(any("stale_needs_retest" in w for w in warns2))
            self.assertEqual(verified_xml.read_text(encoding="utf-8"), verified_before)

            catalog2 = json.loads(cat_path.read_text(encoding="utf-8"))
            v_states = [
                row["support_state"]
                for row in catalog2["support_matrix"]
                if row.get("verified_id") == "case-sens33-v1"
            ]
            self.assertEqual(v_states, ["stale_needs_retest"])
            support_md2 = (peri / "references" / "SUPPORT.md").read_text(encoding="utf-8")
            self.assertIn("`stale_needs_retest`: 1", support_md2)
            self.assertIn("`validated`: 0", support_md2)

            # Build aborts before writing outputs if check fails
            cat_path.unlink()
            board_xml = peri / "assets/data/boards/seeed/synth-devkit/board.xml"
            board_xml.write_text("<board><broken", encoding="utf-8")
            ok3, _, errors3, _, _ = maintain.run_build(skills_dir)
            self.assertFalse(ok3)
            self.assertTrue(len(errors3) > 0)
            self.assertFalse(cat_path.exists())

    def test_e02_req_04_04a_05_lookup_system_traits_compaction_and_hard_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            skills_dir = _build_synthetic_skills_tree(Path(td), include_system=False)
            peri = skills_dir / "seeed-rk-peripherals"
            ok, _, errors, _, _ = maintain.run_build(skills_dir)
            self.assertTrue(ok, errors)
            catalog = _core.load_catalog(peri)

            # 1) Targeted lookup <= 15 KB, exact-scope validated vs broader documented, and board summary <= 40 KB
            res_exact = cli.run_lookup(
                catalog,
                board="synth-devkit",
                revision="v1.0",
                connector="j1-40pin",
                interface="i2c",
                peripheral="sensor-3v3",
                image="synth-devkit-vendor",
                fields="pins",
            )
            self.assertEqual(res_exact["status"], "ok")
            self.assertEqual(res_exact["support_state"], "validated")
            self.assertLessEqual(cli._json_bytes(res_exact), cli.TARGETED_MAX_BYTES)
            self.assertIn("references/i2c-guide.md", res_exact["related_topics"])
            self.assertTrue(len(res_exact["sources"]) >= 1)

            # Omitting --image or querying an unverified interface must NOT claim validated (INV-1 / INV-2 / AD-4)
            res_no_img = cli.run_lookup(
                catalog,
                board="synth-devkit",
                revision="v1.0",
                connector="j1-40pin",
                interface="i2c",
                fields="pins",
            )
            self.assertEqual(res_no_img["status"], "ok")
            self.assertEqual(res_no_img["support_state"], "documented")

            res_gpio = cli.run_lookup(
                catalog,
                board="synth-devkit",
                revision="v1.0",
                connector="j1-40pin",
                interface="gpio",
                image="synth-devkit-vendor",
                fields="pins",
            )
            self.assertEqual(res_gpio["support_state"], "documented")

            summary_res = cli.run_lookup(
                catalog,
                board="synth-devkit",
                revision="v1.0",
                fields="summary",
            )
            self.assertEqual(summary_res["status"], "ok")
            self.assertEqual(summary_res["support_state"], "documented")
            self.assertLessEqual(cli._json_bytes(summary_res), cli.SUMMARY_MAX_BYTES)
            self.assertEqual(len(summary_res["data"]["connectors"]), 4)

            # Pure SoC lookup works when --board omitted and fields=summary (AD-3)
            soc_only = cli.run_lookup(catalog, soc="rk-synth", fields="summary")
            self.assertEqual(soc_only["status"], "ok")
            self.assertEqual(soc_only["scope"]["soc"], "rk-synth")
            self.assertEqual(soc_only["scope"]["board"], "")
            self.assertIn("soc", soc_only["data"])

            # Omitting --board for board-level query blocks even with single archived board when siblings exist (INV-5)
            no_board = cli.run_lookup(catalog, soc="rk-synth", fields="pins")
            self.assertEqual(no_board["status"], "ambiguous_hard_block")
            self.assertTrue(len(no_board["block_actions"]) > 0)
            self.assertTrue(len(no_board["ambiguous_candidates"]) >= 1)

            # Peripheral on interface-incompatible connector -> excluded (not documented)
            incompat = cli.run_lookup(
                catalog,
                board="synth-devkit",
                revision="v1.0",
                connector="j3-mpcie",
                peripheral="sensor-3v3",
                fields="pins",
            )
            self.assertEqual(incompat["support_state"], "excluded")
            self.assertTrue(len(incompat["block_actions"]) > 0)

            # Board-wide 5V I2C sensor query (no --connector) still blocks despite 5V USB-C port
            vblock_wide = cli.run_lookup(
                catalog,
                board="synth-devkit",
                revision="v1.0",
                peripheral="sensor-5v",
                fields="pins",
            )
            self.assertEqual(vblock_wide["status"], "ambiguous_hard_block")

            # 2) --fields system-traits contains all required system_traits_payload keys
            st = cli.run_lookup(catalog, board="synth-devkit", fields="system-traits")
            self.assertEqual(st["status"], "ok")
            expected_st_keys = {
                "board_id",
                "boot_soc",
                "boardfamily",
                "identity_eeprom",
                "hw_id",
                "boot_media_topology",
                "dtb_and_overlays",
                "watchdog",
                "power_and_suspend",
                "recovery_controls",
                "dkms_requirements",
            }
            self.assertEqual(set(st["data"].keys()), expected_st_keys)

            # 3) Voltage conflict -> ambiguous_hard_block (E02-REQ-05 / INV-3)
            vblock = cli.run_lookup(
                catalog,
                board="synth-devkit",
                revision="v1.0",
                connector="j1-40pin",
                peripheral="sensor-5v",
                fields="pins",
            )
            self.assertEqual(vblock["status"], "ambiguous_hard_block")
            self.assertTrue(len(vblock["block_actions"]) > 0)
            self.assertTrue(len(vblock["ambiguous_candidates"]) > 0)
            self.assertIsInstance(vblock["minimal_discriminating_check"], str)
            self.assertTrue(len(vblock["sources"]) > 0)

            # 4) Sibling board in not_applicable_to -> not_found + isolation warning (INV-5)
            sib = cli.run_lookup(catalog, board="synth-industrial", fields="summary")
            self.assertEqual(sib["status"], "not_found")
            self.assertEqual(sib["support_state"], "unverified")
            self.assertIn("not_applicable_isolation", sib["data"])

            # 5) Multi-revision ambiguity when omitting --revision -> ambiguous_hard_block
            pins_v2 = peri / "assets/data/boards/seeed/synth-devkit/revisions/v2.0/pins.xml"
            pins_v1_text = (
                peri / "assets/data/boards/seeed/synth-devkit/revisions/v1.0/pins.xml"
            ).read_text(encoding="utf-8")
            _write(
                pins_v2,
                pins_v1_text.replace('id="synth-devkit-v1-0-pins"', 'id="synth-devkit-v2-0-pins"')
                .replace('revision="v1.0"', 'revision="v2.0"')
                .replace('voltage_nominal="3.3V"', 'voltage_nominal="1.8V"'),
            )
            ok2, _, errors2, _, _ = maintain.run_build(skills_dir)
            self.assertTrue(ok2, errors2)
            catalog2 = _core.load_catalog(peri)
            rblock = cli.run_lookup(catalog2, board="synth-devkit", connector="j1-40pin", fields="pins")
            self.assertEqual(rblock["status"], "ambiguous_hard_block")
            self.assertEqual(len(rblock["ambiguous_candidates"]), 2)
            self.assertTrue(len(rblock["block_actions"]) > 0)
            self.assertIsNotNone(rblock["minimal_discriminating_check"])

            # 6) Compaction drops non_requested_iomux_alts -> bus_hint -> connector_notes
            #    and NEVER truncates sources, conflict_groups, active_path_constraints, ambiguous_candidates
            big_catalog = json.loads(json.dumps(catalog))
            conn0 = big_catalog["boards"]["synth-devkit"]["revisions"]["v1.0"]["connectors"][0]
            conn0["connector_notes"] = "N" * 6000
            pin3 = conn0["header_pins"][2]
            pin3["bus_hint"] = "B" * 6000
            pin3["iomux_alts"] = [
                {"fn": "i2c1_sda", "interface": "i2c", "signal": "SDA"},
                *[{"fn": f"alt_{i}", "interface": "spi", "signal": "X" * 120} for i in range(60)],
            ]
            comp = cli.run_lookup(
                big_catalog,
                board="synth-devkit",
                revision="v1.0",
                connector="j1-40pin",
                interface="i2c",
                fields="pins",
            )
            self.assertLessEqual(cli._json_bytes(comp), cli.TARGETED_MAX_BYTES)
            self.assertIn("_compacted_fields", comp["data"])
            self.assertEqual(comp["data"]["_compacted_fields"][0], "non_requested_iomux_alts")
            # Protected fields intact
            self.assertTrue(len(comp["sources"]) >= 1)
            self.assertEqual(len(comp["data"]["conflict_groups"]), 1)
            self.assertEqual(len(comp["data"]["connectors"][0]["active_path_constraints"]), 1)

            # 7) Compaction boundary: _compacted_fields overhead must never push response over max_bytes
            boundary_env = {
                "status": "ok",
                "support_state": "documented",
                "scope": {"soc": "rk-synth", "board": "synth-devkit", "revision": "v1.0", "image": None},
                "block_actions": [],
                "ambiguous_candidates": [],
                "minimal_discriminating_check": None,
                "sources": [],
                "related_topics": [],
                "data": {
                    "connectors": [
                        {
                            "id": "j1",
                            "header_pins": [
                                {
                                    "number": 1,
                                    "bus_hint": "B" * 200,
                                    "iomux_alts": [{"fn": "spi0", "interface": "spi"}],
                                }
                            ],
                            "connector_notes": "N" * 500,
                        }
                    ]
                },
            }
            # Choose cap right at Pass-1 size without _compacted_fields so Pass 1 + metadata overflows and triggers Pass 2
            pass1_only = json.loads(json.dumps(boundary_env))
            pass1_only["data"]["connectors"][0]["header_pins"][0].pop("iomux_alts")
            tight_cap = cli._json_bytes(pass1_only) + 10
            comp_tight = cli._compact_response(boundary_env, tight_cap, "i2c")
            self.assertLessEqual(cli._json_bytes(comp_tight), tight_cap)
            self.assertIn("bus_hint", comp_tight["data"]["_compacted_fields"])

    def test_e02_req_06_06a_07_probe_host_guard_and_target_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            # 1) Host guard when /proc/device-tree/compatible is absent
            called: List[Any] = []

            def _fail_if_called(*args: Any, **kwargs: Any) -> Any:
                called.append(args)
                raise AssertionError("No commands should run on host_mismatch")

            snap_missing = cli.collect_probe_snapshot(_root=root, _runner=_fail_if_called)
            self.assertEqual(snap_missing["status"], "host_mismatch")
            self.assertEqual(called, [])
            self.assertEqual(_core.validate_probe_snapshot(snap_missing), [])

            # 2) Host guard when compatible is non-Rockchip/Seeed x86/other
            compat_path = root / "proc/device-tree/compatible"
            compat_path.parent.mkdir(parents=True, exist_ok=True)
            compat_path.write_bytes(b"dell,xps-15\x00intel,x86_64\x00")
            snap_other = cli.collect_probe_snapshot(_root=root, _runner=_fail_if_called)
            self.assertEqual(snap_other["status"], "host_mismatch")
            self.assertEqual(called, [])
            self.assertEqual(_core.validate_probe_snapshot(snap_other), [])

            # 3) Target board with space-containing compatible string, restricted node, and command timeout
            compat_path.write_bytes(b"seeed,recomputer rk3576 devkit\x00rockchip,rk3576\x00")
            (root / "proc/device-tree/model").write_bytes(b"Seeed reComputer RK3576 DevKit\x00")
            _write(root / "etc/armbian-release", "BOARD=recomputer-rk3576-devkit\nBRANCH=vendor\n")
            _write(root / "proc/cmdline", "root=UUID=1234 console=ttyFIQ0,1500000")
            # Restricted EEPROM file (chmod 000 if non-root), plus an unrelated OTP nvmem sorted earlier
            otp = root / "sys/bus/nvmem/devices/0-otp0/nvmem"
            otp.parent.mkdir(parents=True, exist_ok=True)
            otp.write_bytes(b"OTP_DATA")
            nvmem = root / "sys/bus/nvmem/devices/4-00572/nvmem"
            nvmem.parent.mkdir(parents=True, exist_ok=True)
            nvmem.write_bytes(b"rk35xx00A0")
            os.chmod(nvmem, 0o000)

            # Synthetic gpiochip symlink matching /sys/class/gpio/gpiochip32 -> /sys/bus/gpio/devices/gpiochip1
            gpio_dev_parent = root / "sys/devices/platform/pinctrl/2ae10000.gpio"
            gpio_bus_target = gpio_dev_parent / "gpiochip1"
            gpio_bus_target.mkdir(parents=True, exist_ok=True)
            (root / "sys/bus/gpio/devices").mkdir(parents=True, exist_ok=True)
            (root / "sys/bus/gpio/devices/gpiochip1").symlink_to(gpio_bus_target)
            gpio_class_dir = root / "sys/class/gpio/gpiochip32"
            gpio_class_dir.mkdir(parents=True, exist_ok=True)
            (gpio_class_dir / "device").symlink_to(gpio_dev_parent)
            _write(gpio_class_dir / "label", "gpio1\n")
            _write(gpio_class_dir / "ngpio", "32\n")

            class _FakeProc:
                def __init__(self, stdout: str, rc: int = 0) -> None:
                    self.stdout = stdout
                    self.returncode = rc

            def _fake_runner(argv: List[str], **kwargs: Any) -> Any:
                self.assertFalse(kwargs.get("shell", False))
                cmd = argv[0]
                if cmd == "uname":
                    return _FakeProc("6.1.172-vendor-rk35xx\n")
                if cmd == "findmnt":
                    raise subprocess.TimeoutExpired(argv, timeout=1)
                if cmd == "lsmod":
                    return _FakeProc("Module Size Used\npanfrost 100 0\n")
                if cmd == "dpkg-query":
                    return _FakeProc("python3\t3.12.3\n", rc=1)
                raise AssertionError(f"Unexpected command: {argv}")

            try:
                snap_ok = cli.collect_probe_snapshot(timeout=2, _root=root, _runner=_fake_runner)
            finally:
                os.chmod(nvmem, 0o644)

            self.assertEqual(snap_ok["status"], "ok")
            self.assertEqual(_core.validate_probe_snapshot(snap_ok), [])
            self.assertEqual(
                snap_ok["identity"]["compatible"]["value"],
                ["seeed,recomputer rk3576 devkit", "rockchip,rk3576"],
            )
            self.assertEqual(snap_ok["os_and_image"]["kernel_release"]["value"], "6.1.172-vendor-rk35xx")
            self.assertEqual(snap_ok["os_and_image"]["armbian_image_release"]["state"], "not_present")
            self.assertEqual(snap_ok["boot_and_storage"]["root_source"]["state"], "unknown")
            self.assertEqual(snap_ok["controller_nodes"]["gpiochips"]["state"], "observed")
            gchips = snap_ok["controller_nodes"]["gpiochips"]["value"]
            self.assertEqual(len(gchips), 1)
            self.assertEqual(gchips[0]["chip"], "gpiochip1")
            self.assertEqual(gchips[0]["label"], "gpio1")
            self.assertEqual(gchips[0]["ngpio"], 32)
            if os.geteuid() != 0:
                self.assertEqual(snap_ok["identity"]["eeprom_board_code"]["state"], "permission_denied")

            # 4) No -0057/-0050 EEPROM (only 0-otp0) -> not_present (never misreport OTP); findmnt rc=1 -> unknown
            nvmem.unlink()

            def _fake_runner_fail_findmnt(argv: List[str], **kwargs: Any) -> Any:
                if argv[0] == "findmnt":
                    return _FakeProc("", rc=1)
                return _fake_runner(argv, **kwargs)

            snap_no_eeprom = cli.collect_probe_snapshot(timeout=2, _root=root, _runner=_fake_runner_fail_findmnt)
            self.assertEqual(snap_no_eeprom["identity"]["eeprom_board_code"]["state"], "not_present")
            self.assertIsNone(snap_no_eeprom["identity"]["eeprom_board_code"]["value"])
            self.assertEqual(snap_no_eeprom["boot_and_storage"]["root_source"]["state"], "unknown")
            self.assertEqual(_core.validate_probe_snapshot(snap_no_eeprom), [])

    def test_frontmatter_multiline_maintain_flag_order_and_cross_refs(self) -> None:
        # 1) Multiline YAML block scalar (description: |) and nested map in frontmatter
        md = (
            "---\n"
            "name: seeed-rk-peripherals\n"
            "description: |\n"
            "  Line one with: colon.\n"
            "  Line two.\n"
            "metadata:\n"
            "  author: seeed\n"
            "---\n"
            "# Body\n"
        )
        meta, _body, errs = _core.parse_markdown_frontmatter(md)
        self.assertEqual(errs, [])
        assert meta is not None
        self.assertEqual(meta["description"], "Line one with: colon.\nLine two.")
        self.assertEqual(meta["metadata"], {"author": "seeed"})

        with tempfile.TemporaryDirectory() as td:
            skills_dir = _build_synthetic_skills_tree(Path(td), include_system=False)
            # 2) --skills-dir before subcommand works
            proc = subprocess.run(
                [sys.executable, "-I", "-S", str(SCRIPTS_DIR / "maintain.py"), "--skills-dir", str(skills_dir), "check"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

            # 3) Dangling controller_ref inside soc.xml pad alt is caught
            soc_xml = skills_dir / "seeed-rk-peripherals/assets/data/socs/rk-synth.xml"
            orig_soc = soc_xml.read_text(encoding="utf-8")
            soc_xml.write_text(orig_soc.replace('controller_ref="i2c1"', 'controller_ref="i2c99"'), encoding="utf-8")
            ok, _, _, errs_soc, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok)
            self.assertTrue(any("i2c99" in e for e in errs_soc))
            soc_xml.write_text(orig_soc, encoding="utf-8")

    def test_e02_req_16_16a_16b_17_v1_1_schema_dt_filter_compaction_and_probe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            skills_dir = _build_synthetic_skills_tree(Path(td), include_system=False)
            peri = skills_dir / "seeed-rk-peripherals"
            soc_xml = peri / "assets/data/socs/rk-synth.xml"
            pins_xml = peri / "assets/data/boards/seeed/synth-devkit/revisions/v1.0/pins.xml"
            img_xml = peri / "assets/data/images/synth-devkit-vendor.xml"

            # Add v1.1.0 SoC DT attrs (including multi-mux_group conflict on i2c1) and image DT/Kconfig elements
            soc_xml.write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<soc id="rk-synth" schema_version="1.1.0">
  <name>Rockchip Synth SoC</name>
  <sources>
    <source kind="datasheet" path_or_url="datasheets/rk-synth.pdf" locator="p.12"/>
  </sources>
  <controllers>
    <controller id="i2c1" type="i2c" mmio="fe5a0000.i2c" compatible="rockchip,rk3399-i2c" bus_hint="1" max_freq_hz="400000" dt_label="&amp;i2c1" dt_label_edge="&amp;i2c1_mainline" dt_binding_notes="Do not mix m0 and m1 pinctrls"/>
    <controller id="i2c4" type="i2c" mmio="fe5d0000.i2c" compatible="rockchip,rk3399-i2c" bus_hint="4" dt_label="&amp;i2c4"/>
    <controller id="gpio0" type="gpio" mmio="fdd60000.gpio" compatible="rockchip,gpio-bank" dt_label="&amp;gpio0"/>
    <controller id="pcie0" type="pcie" mmio="fe150000.pcie" dt_label="&amp;pcie0"/>
    <controller id="usb0" type="usb" mmio="fc000000.usb" dt_label="&amp;usb0"/>
  </controllers>
  <pads>
    <pad name="GPIO0_A1" power_domain="VCCIO_3V3" default_fn="gpio0">
      <alt fn="i2c1_sda_m0" controller_ref="i2c1" interface="i2c" signal="SDA" mux_group="m0" dt_pinctrl="&amp;i2c1m0_xfer &amp;i2c1m0_pull"/>
      <alt fn="gpio0_a1" controller_ref="gpio0" interface="gpio" signal="GPIO0_A1"/>
    </pad>
    <pad name="GPIO0_A2" power_domain="VCCIO_3V3" default_fn="gpio0">
      <alt fn="i2c1_sda_m1" controller_ref="i2c1" interface="i2c" signal="SDA" mux_group="m1" dt_pinctrl="&amp;i2c1m1_xfer"/>
    </pad>
    <pad name="GPIO0_A3" power_domain="VCCIO_3V3" default_fn="gpio0">
      <alt fn="gpio0_a3" controller_ref="gpio0" interface="gpio" signal="GPIO0_A3"/>
    </pad>
  </pads>
  <boot_and_wdt boot_soc="rksynth" internal_watchdog="dw_wdt"/>
</soc>
""",
                encoding="utf-8",
            )
            pins_text = pins_xml.read_text(encoding="utf-8")
            pins_text = pins_text.replace(
                '<alt fn="i2c1_sda" interface="i2c" signal="SDA" controller_ref="i2c1"/>',
                '<alt fn="i2c1_sda_m0" interface="i2c" signal="SDA" controller_ref="i2c1"/>',
            ).replace(
                '</header_pins>',
                '        <pin number="5" name="GPIO0_A2" default_state="connected" endpoint_kind="soc_pad" soc_pad="GPIO0_A2" controller_ref="gpio0" voltage="3.3V">'
                '<iomux_alts><alt fn="i2c1_sda_m1" interface="i2c" signal="SDA" controller_ref="i2c1"/></iomux_alts></pin>\n'
                '        <pin number="6" name="GPIO0_A3" default_state="connected" endpoint_kind="soc_pad" soc_pad="GPIO0_A3" controller_ref="gpio0" voltage="3.3V"/>\n'
                '      </header_pins>',
            )
            pins_xml.write_text(pins_text, encoding="utf-8")

            img_xml.write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<image id="synth-devkit-vendor" schema_version="1.1.0" board_ref="synth-devkit" branch="vendor">
  <sources>
    <source kind="armbian_source" path_or_url="config/boards/synth-devkit.conf" locator="L1-L20"/>
  </sources>
  <scope soc="rk-synth" board="synth-devkit" image="synth-devkit-vendor" branch="vendor" note="Synthetic calibrated scope"/>
  <kernel_version>6.1.172-vendor-rk35xx</kernel_version>
  <armbian_version>26.11.0-trunk</armbian_version>
  <fdt_file>rockchip/rk-synth-vendor.dtb</fdt_file>
  <overlay_prefix>rk-synth</overlay_prefix>
  <default_overlays><item>rk-synth-i2c1</item></default_overlays>
  <dt_overlay_contract root_compatible="seeed,synth-devkit" boot_overlay_delivery="bootscr_extlinux">
    <available_overlays><item>rk-synth-i2c1</item></available_overlays>
  </dt_overlay_contract>
  <kernel_configs>
    <config name="CONFIG_I2C_CHARDEV" state="y" note="Userspace I2C"/>
    <config name="CONFIG_SPI_SPIDEV" state="m"/>
    <config name="CONFIG_OF_OVERLAY" state="n"/>
  </kernel_configs>
</image>
""",
                encoding="utf-8",
            )

            # Update verified depends_on sha256 after pins/image edits
            pins_sha = _core.xml_c14n_sha256(pins_xml.read_bytes())
            board_sha = _core.xml_c14n_sha256((peri / "assets/data/boards/seeed/synth-devkit/board.xml").read_bytes())
            ver_xml = peri / "assets/data/verified/case-sens33-v1.xml"
            ver_xml.write_text(
                ver_xml.read_text(encoding="utf-8")
                .replace(ver_xml.read_text(encoding="utf-8").split('ref="synth-devkit-v1-0-pins" sha256="')[1][:64], pins_sha)
                .replace(ver_xml.read_text(encoding="utf-8").split('ref="synth-devkit" sha256="')[1][:64], board_sha),
                encoding="utf-8",
            )

            # Valid v1.1.0 check + build under python3 -I -S
            proc_ok = subprocess.run(
                [sys.executable, "-I", "-S", str(SCRIPTS_DIR / "maintain.py"), "check", "--skills-dir", str(skills_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr)
            ok, _gen, errs, _w, _i = maintain.run_build(skills_dir)
            self.assertTrue(ok, errs)
            catalog = _core.load_catalog(peri)

            # Invalid boot_overlay_delivery, invalid CONFIG_* name/state, and pins.xml SoC DT duplication -> fail
            orig_img = img_xml.read_text(encoding="utf-8")
            for bad_old, bad_new, err_sub in (
                ('boot_overlay_delivery="bootscr_extlinux"', 'boot_overlay_delivery="bad_mode"', "boot_overlay_delivery"),
                ('name="CONFIG_I2C_CHARDEV"', 'name="I2C_CHARDEV"', "CONFIG_"),
                ('state="y"', 'state="invalid"', "state"),
            ):
                img_xml.write_text(orig_img.replace(bad_old, bad_new), encoding="utf-8")
                bad_proc = subprocess.run(
                    [sys.executable, "-I", "-S", str(SCRIPTS_DIR / "maintain.py"), "check", "--skills-dir", str(skills_dir)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(bad_proc.returncode, 0, f"Expected failure for {bad_new}")
                self.assertIn(err_sub, bad_proc.stderr)
            img_xml.write_text(orig_img, encoding="utf-8")

            orig_pins = pins_xml.read_text(encoding="utf-8")
            pins_xml.write_text(
                orig_pins.replace('fn="i2c1_sda_m0"', 'fn="i2c1_sda_m0" mux_group="m0" dt_pinctrl="&amp;i2c1m0_xfer"'),
                encoding="utf-8",
            )
            ok_dup, _, _, dup_errs, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok_dup)
            self.assertTrue(any("mux_group" in e and "AD-2" in e for e in dup_errs))
            pins_xml.write_text(orig_pins, encoding="utf-8")

            # Also verify signed_fit is accepted as valid boot_overlay_delivery
            img_xml.write_text(orig_img.replace('bootscr_extlinux', 'signed_fit'), encoding="utf-8")
            ok_fit, _, _, fit_errs, _, _ = maintain.run_check(skills_dir)
            self.assertTrue(ok_fit, fit_errs)
            img_xml.write_text(orig_img, encoding="utf-8")

            # E02-REQ-16 / 16b: --interface pin filtering (non-mutating, keeps power/GND & shared conflict_group, drops unrelated pin 6)
            cat_before = json.dumps(catalog, sort_keys=True)
            pins_i2c = cli.run_lookup(catalog, board="synth-devkit", revision="v1.0", connector="j1-40pin", interface="i2c", fields="pins")
            self.assertEqual(json.dumps(catalog, sort_keys=True), cat_before, "run_lookup mutated catalog!")
            kept_nums = [p["number"] for p in pins_i2c["data"]["connectors"][0]["header_pins"]]
            self.assertEqual(kept_nums, [1, 2, 3, 5])

            # Omitting --interface returns all pins (including pin 4 NC and pin 6 gpio-only)
            pins_all = cli.run_lookup(catalog, board="synth-devkit", revision="v1.0", connector="j1-40pin", fields="pins")
            self.assertEqual([p["number"] for p in pins_all["data"]["connectors"][0]["header_pins"]], [1, 2, 3, 4, 5, 6])

            # --fields dt joint projection
            dt_res = cli.run_lookup(catalog, board="synth-devkit", revision="v1.0", connector="j1-40pin", interface="i2c", fields="dt")
            self.assertEqual(dt_res["status"], "ok")
            dt_data = dt_res["data"]
            self.assertEqual([c["id"] for c in dt_data["controllers"]], ["i2c1"])
            self.assertEqual(dt_data["controllers"][0]["dt_label"], "&i2c1")
            self.assertEqual(dt_data["controllers"][0]["dt_label_edge"], "&i2c1_mainline")
            self.assertEqual(len(dt_data["pinctrl_groups"]), 2)
            self.assertEqual(dt_data["pinctrl_groups"][0]["dt_pinctrl_phandles"], ["&i2c1m0_xfer", "&i2c1m0_pull"])
            self.assertEqual(len(dt_data["mux_group_conflicts"]), 1)
            self.assertEqual(dt_data["mux_group_conflicts"][0]["mux_groups"], ["m0", "m1"])
            self.assertIn("synth-devkit-vendor", dt_data["image_dt_context"])
            img_ctx = dt_data["image_dt_context"]["synth-devkit-vendor"]
            self.assertEqual(img_ctx["scope_note"], "Synthetic calibrated scope")
            self.assertEqual(img_ctx["dt_overlay_contract"]["boot_overlay_delivery"], "bootscr_extlinux")
            self.assertEqual(img_ctx["dt_overlay_contract"]["helper_cmd"], "armbian-add-overlay")
            self.assertTrue(img_ctx["dt_overlay_contract"]["requires_headers_for_includes"])

            # Single image_dt_context object when --image is given
            dt_single = cli.run_lookup(
                catalog, board="synth-devkit", revision="v1.0", connector="j1-40pin", interface="i2c", image="synth-devkit-vendor", fields="dt"
            )
            self.assertEqual(dt_single["data"]["image_dt_context"]["image_id"], "synth-devkit-vendor")

            # Compaction drops dt_binding_notes without truncating protected DT keys (dt_label, dt_pinctrl, mux_group, root_compatible)
            big_cat = json.loads(json.dumps(catalog))
            big_cat["socs"]["rk-synth"]["controllers"][0]["dt_binding_notes"] = "D" * 16000
            comp_dt = cli.run_lookup(big_cat, board="synth-devkit", revision="v1.0", connector="j1-40pin", interface="i2c", fields="dt")
            self.assertLessEqual(cli._json_bytes(comp_dt), cli.TARGETED_MAX_BYTES)
            self.assertIn("dt_binding_notes", comp_dt["data"]["_compacted_fields"])
            self.assertNotIn("dt_binding_notes", comp_dt["data"]["controllers"][0])
            self.assertEqual(comp_dt["data"]["controllers"][0]["dt_label"], "&i2c1")
            self.assertEqual(comp_dt["data"]["pinctrl_groups"][0]["dt_pinctrl_phandles"], ["&i2c1m0_xfer", "&i2c1m0_pull"])
            self.assertEqual(comp_dt["data"]["pinctrl_groups"][0]["mux_group"], "m0")
            self.assertEqual(
                comp_dt["data"]["image_dt_context"]["synth-devkit-vendor"]["dt_overlay_contract"]["root_compatible"],
                "seeed,synth-devkit",
            )

            # --fields all retains canonical summary and dt shapes even when compaction triggers
            big_cat_all = json.loads(json.dumps(catalog))
            big_cat_all["socs"]["rk-synth"]["controllers"][0]["dt_binding_notes"] = "D" * 16000
            big_cat_all["boards"]["synth-devkit"]["revisions"]["v1.0"]["connectors"][0]["connector_notes"] = "N" * 20000
            comp_all = cli.run_lookup(
                big_cat_all, board="synth-devkit", revision="v1.0", connector="j1-40pin", fields="all"
            )
            self.assertEqual(
                comp_all["data"]["_compacted_fields"],
                ["non_requested_iomux_alts", "bus_hint", "dt_binding_notes", "connector_notes"],
            )
            self.assertIn("connectors", comp_all["data"]["summary"])
            self.assertIn("onboard_controls", comp_all["data"]["summary"])
            self.assertIsInstance(comp_all["data"]["dt"]["pinctrl_groups"], list)
            self.assertIn("dt_discrepancies", comp_all["data"]["dt"])
            self.assertEqual(
                comp_all["data"]["dt"]["image_dt_context"]["synth-devkit-vendor"]["scope_note"],
                "Synthetic calibrated scope",
            )
            self.assertIsInstance(
                comp_all["data"]["dt"]["image_dt_context"]["synth-devkit-vendor"]["kernel_configs"], list
            )
            self.assertIn("pins_by_group", comp_all["data"]["dt"]["mux_group_conflicts"][0])

            # E02-REQ-17: probe dt_symbols_present & user_overlays_installed (absent vs present)
            probe_root = Path(td) / "probe_fs"
            compat = probe_root / "proc/device-tree/compatible"
            compat.parent.mkdir(parents=True, exist_ok=True)
            compat.write_bytes(b"seeed,synth-devkit\x00rockchip,rk3576\x00")
            (probe_root / "proc/device-tree/model").write_bytes(b"Synth\x00")
            snap_absent = cli.collect_probe_snapshot(_root=probe_root, _runner=lambda *a, **kw: type("P", (), {"stdout": "", "returncode": 1})())
            self.assertEqual(_core.validate_probe_snapshot(snap_absent), [])
            self.assertEqual(snap_absent["devicetree_and_drivers"]["dt_symbols_present"]["value"], False)
            self.assertEqual(snap_absent["devicetree_and_drivers"]["dt_symbols_present"]["state"], "not_present")
            self.assertEqual(snap_absent["devicetree_and_drivers"]["user_overlays_installed"]["value"], [])
            self.assertEqual(snap_absent["devicetree_and_drivers"]["user_overlays_installed"]["state"], "not_present")

            (probe_root / "proc/device-tree/__symbols__").mkdir(parents=True, exist_ok=True)
            (probe_root / "proc/device-tree/__symbols__/i2c1").write_bytes(b"/i2c@fe5a0000\x00")
            (probe_root / "boot/overlay-user").mkdir(parents=True, exist_ok=True)
            (probe_root / "boot/overlay-user/b.dtbo").write_bytes(b"dtbo")
            (probe_root / "boot/overlay-user/a.dtbo").write_bytes(b"dtbo")
            (probe_root / "boot/overlay-user/readme.txt").write_text("ignore", encoding="utf-8")
            snap_present = cli.collect_probe_snapshot(_root=probe_root, _runner=lambda *a, **kw: type("P", (), {"stdout": "", "returncode": 1})())
            self.assertEqual(_core.validate_probe_snapshot(snap_present), [])
            self.assertEqual(snap_present["devicetree_and_drivers"]["dt_symbols_present"]["value"], True)
            self.assertEqual(snap_present["devicetree_and_drivers"]["dt_symbols_present"]["state"], "observed")
            self.assertEqual(snap_present["devicetree_and_drivers"]["user_overlays_installed"]["value"], ["a.dtbo", "b.dtbo"])
            self.assertEqual(snap_present["devicetree_and_drivers"]["user_overlays_installed"]["state"], "observed")

    def test_e02_req_20_21_v1_2_2_gates_graph_compaction_and_extractor(self) -> None:
        """Exercise v1.2.2 static gates, kernel_profile transitive C14N, DAG/BFS/Kahn, power, 7-pass compaction, and extract_soc_dtsi."""
        with tempfile.TemporaryDirectory() as td:
            skills_dir = _build_synthetic_skills_tree(Path(td), include_system=False)
            peri = skills_dir / "seeed-rk-peripherals"
            board_xml = peri / "assets/data/boards/seeed/synth-devkit/board.xml"
            pins_xml = peri / "assets/data/boards/seeed/synth-devkit/revisions/v1.0/pins.xml"
            soc_xml = peri / "assets/data/socs/rk-synth.xml"
            img_xml = peri / "assets/data/images/synth-devkit-vendor.xml"
            ver_xml = peri / "assets/data/verified/case-sens33-v1.xml"

            # Add valid kernel_profile + v1.2.2 board_bridges + power_rails + board_clocks + pipeline + sibling archived board
            kp_xml = _write(
                peri / "assets/data/kernel_profiles/synth-vendor.xml",
                """<?xml version="1.0" encoding="UTF-8"?>
<kernel_profile id="synth-vendor" schema_version="1.2.2" family="rk-synth" branch="vendor">
  <sources>
    <source kind="armbian_source" path_or_url="config/kernel/linux-synth-vendor.config" locator="CONFIG_*"/>
  </sources>
  <kernel_configs>
    <config name="CONFIG_I2C_RK3X" state="y" category="bus" note="Base I2C"/>
    <config name="CONFIG_GPIO_PCA953X" state="y" category="gpio_pwm" note="PCA9535"/>
    <config name="CONFIG_DRM_PANFROST" state="m" category="display" note="GPU"/>
    <config name="CONFIG_TYPEC_FUSB302" state="y" category="usb" note="PD"/>
  </kernel_configs>
</kernel_profile>
""",
            )
            orig_soc = soc_xml.read_text(encoding="utf-8")
            soc_xml.write_text(
                orig_soc.replace(
                    'id="i2c1"',
                    'id="i2c1" dt_label="&amp;i2c1"',
                ).replace(
                    "</controllers>",
                    """</controllers>
  <pipelines>
    <pipeline id="i2c1-pipe" interface="i2c" head_controller_ref="i2c1">
      <stage role="controller" dt_label="&amp;i2c1" dt_label_overrides="edge:&amp;i2c1_mainline"/>
    </pipeline>
  </pipelines>""",
                ),
                encoding="utf-8",
            )
            orig_board = board_xml.read_text(encoding="utf-8")
            # Set occ-ioexp on i2c4 (not wired on j1-40pin) so upstream controller auto-pull into dt.controllers without polluting pinctrl_groups is verified
            board_v122 = orig_board.replace(
                "<not_applicable_to>",
                "<differentiator>Synth monolithic reference</differentiator>\n    <not_applicable_to>",
            ).replace(
                '  <onboard_occupied>\n    <item id="occ-eeprom" controller_ref="i2c4" interface="i2c" address="0x57" device="AT24C256" reason="Board identity EEPROM"/>\n  </onboard_occupied>',
                """  <onboard_occupied>
    <item id="occ-pmic" controller_ref="i2c1" interface="i2c" address="0x20" device="RK806" init_role="power_rail" dt_label="&amp;rk806" required_configs="CONFIG_I2C_RK3X" reason="System PMIC"/>
    <item id="occ-ioexp" controller_ref="i2c4" interface="i2c" address="0x21" device="PCA9535" init_role="io_expander" dt_label="&amp;pca9535" dt_label_overrides="vendor:&amp;pca9535 edge:&amp;pca_edge" required_configs="CONFIG_GPIO_PCA953X" reason="Expander"/>
  </onboard_occupied>""",
            ).replace(
                "  <system_traits>",
                """  <slot_allocations>
    <allocation pool="vop2_vp" slot="vp0" owner_connector_ref="j1-40pin" owner_dt_label="&amp;vp0" status="occupied" notes="Main"/>
  </slot_allocations>
  <power_rails>
    <rail id="vdd-gpu" category="dvfs" pmic_ref="occ-pmic" domain="vdd_gpu_s0" dt_label="&amp;vdd_gpu" voltage_range_mv="550-900" required_configs="CONFIG_DRM_PANFROST" notes="GPU DVFS"/>
    <rail id="vsys-exp" category="peripheral_switched" domain="exp_3v3" dt_label="&amp;vsys_exp" voltage="3.3V" enable_gpio="GPIO1_A0" active_state="high" depends_on_refs="occ-ioexp" shared_connectors="j1-40pin" dtb_state="vendor:okay_by_default edge:disabled_by_default" notes="Expander 3V3"/>
  </power_rails>
  <board_clocks>
    <clock id="clk-24m" kind="clock" dt_label="&amp;clk_24m" freq_hz="24000000" dtb_state="disabled_by_default" notes="24M clock"/>
  </board_clocks>
  <board_bridges>
    <bridge id="bridge-ls" init_role="level_shifter" device="TXS0108E" power_rail_ref="vsys-exp" depends_on_refs="clk-24m" notes="Level shifter"/>
  </board_bridges>
  <system_traits>""",
            )
            board_xml.write_text(board_v122, encoding="utf-8")

            orig_pins = pins_xml.read_text(encoding="utf-8")
            pins_v122 = orig_pins.replace(
                '<connector id="j1-40pin"',
                '<connector id="j1-40pin" prerequisite_refs="bridge-ls"',
            ).replace(
                '<rail name="VCC_3V3" voltage="3.3V" max_current_ma="500" switched="false"/>',
                '<rail name="VSYS_EXP" voltage="3.3V" switched="true" rail_ref="vsys-exp"/>',
            )
            pins_xml.write_text(pins_v122, encoding="utf-8")

            # Bind image to kernel_profile_ref and test inline CONFIG_* override
            img_xml.write_text(
                """<?xml version="1.0" encoding="UTF-8"?>
<image id="synth-devkit-vendor" schema_version="1.2.2" board_ref="synth-devkit" branch="vendor" kernel_profile_ref="synth-vendor">
  <sources>
    <source kind="armbian_source" path_or_url="config/boards/synth-devkit.conf" locator="L1-L20"/>
  </sources>
  <kernel_version>6.1.172-vendor-rk35xx</kernel_version>
  <armbian_version>26.11.0-trunk</armbian_version>
  <fdt_file>rockchip/rk-synth-vendor.dtb</fdt_file>
  <overlay_prefix>rk-synth</overlay_prefix>
  <default_overlays><item>rk-synth-i2c1</item></default_overlays>
  <dt_overlay_contract root_compatible="seeed,synth-devkit" boot_overlay_delivery="bootscr_extlinux" builtin_env_key="overlays" builtin_prefix_rule="try_prefix_in_order_then_full_name">
    <available_overlays>
      <overlay name="rk-synth-i2c1" short_name="i2c1" target_connectors="j1-40pin" interfaces="i2c" purpose="Enable I2C1"/>
      <overlay name="rk-synth-spi0" short_name="spi0" target_connectors="j9-other" interfaces="spi" purpose="Unrelated"/>
    </available_overlays>
  </dt_overlay_contract>
  <kernel_configs>
    <config name="CONFIG_TYPEC_FUSB302" state="m" category="usb" note="Board override wins"/>
  </kernel_configs>
</image>
""",
                encoding="utf-8",
            )

            # Inline-only second branch image (v1.1.0 without @kernel_profile_ref stays valid and creates multi-branch board)
            _write(
                peri / "assets" / "data" / "images" / "synth-devkit-edge.xml",
                """<?xml version="1.0" encoding="UTF-8"?>
<image id="synth-devkit-edge" schema_version="1.1.0" board_ref="synth-devkit" branch="edge">
  <scope note="Mainline edge test fixture (inline-only, not live-calibrated)"/>
  <kernel_version>6.12.0-edge</kernel_version>
  <armbian_version>26.11.0-trunk</armbian_version>
  <fdt_file>rockchip/rk-synth-edge.dtb</fdt_file>
  <overlay_prefix>rk-synth</overlay_prefix>
  <kernel_configs>
    <config name="CONFIG_I2C_RK3X" state="y" category="bus"/>
    <config name="CONFIG_GPIO_PCA953X" state="y" category="gpio_pwm"/>
    <config name="CONFIG_DRM_PANFROST" state="m" category="display"/>
  </kernel_configs>
</image>
""",
            )

            # Without kernel_profile dep in verified -> maintain.run_check fails
            ok, _, _, errs, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok)
            self.assertTrue(any("kernel_profile" in e or "synth-vendor" in e for e in errs), errs)

            # Update verified depends_on with pins, board, and kernel_profile SHA
            kp_sha = _core.xml_c14n_sha256(kp_xml.read_bytes())
            p_sha = _core.xml_c14n_sha256(pins_xml.read_bytes())
            b_sha = _core.xml_c14n_sha256(board_xml.read_bytes())
            ver_text = ver_xml.read_text(encoding="utf-8")
            ver_lines = [
                f'    <dep ref="synth-devkit-v1-0-pins" sha256="{p_sha}"/>',
                f'    <dep ref="synth-devkit" sha256="{b_sha}"/>',
                f'    <dep ref="synth-vendor" sha256="{kp_sha}"/>',
            ]
            ver_xml.write_text(
                ver_text[: ver_text.index("<depends_on>")]
                + "<depends_on>\n"
                + "\n".join(ver_lines)
                + "\n  </depends_on>"
                + ver_text[ver_text.index("</depends_on>") + len("</depends_on>") :],
                encoding="utf-8",
            )

            ok, _, _, errs, warns, _ = maintain.run_check(skills_dir)
            self.assertTrue(ok, f"Expected valid v1.2.2 tree to pass: {errs}")
            self.assertEqual(warns, [])

            # Check build + catalog merge: kernel_profile override & auto same-SoC sibling derivation
            b2_dir = peri / "assets/data/boards/seeed/synth-carrier2"
            _write(
                b2_dir / "board.xml",
                board_v122.replace('id="synth-devkit"', 'id="synth-carrier2"')
                .replace("Synth DevKit", "Synth Carrier 2")
                .replace("<differentiator>Synth monolithic reference</differentiator>", "<differentiator>Second carrier</differentiator>")
                .replace("<not_applicable_to>\n      <board reason=\"Different carrier pinout and EEPROM bus\">synth-industrial</board>\n    </not_applicable_to>", ""),
            )
            _write(
                b2_dir / "revisions/v1.0/pins.xml",
                pins_v122.replace('id="synth-devkit-v1-0-pins"', 'id="synth-carrier2-v1-0-pins"').replace('board_ref="synth-devkit"', 'board_ref="synth-carrier2"'),
            )
            ok, arch, topics, errs, _, _ = maintain.run_check(skills_dir)
            self.assertTrue(ok, errs)
            cat = _core.build_catalog_dict(arch, topics)

            # Kernel config override & source merge check
            merged_img = cat["boards"]["synth-devkit"]["images"]["synth-devkit-vendor"]
            kcfg_map = {c["name"]: c["state"] for c in merged_img["kernel_configs"]}
            self.assertEqual(kcfg_map["CONFIG_TYPEC_FUSB302"], "m")
            self.assertEqual(kcfg_map["CONFIG_I2C_RK3X"], "y")
            self.assertTrue(any(s["path_or_url"] == "config/kernel/linux-synth-vendor.config" for s in merged_img["sources"]))

            # Auto-merged archived + unarchived not_applicable_to
            sum_res = cli.run_lookup(cat, board="synth-devkit", revision="v1.0", fields="summary")
            nat_by_board = {x["board"]: x for x in sum_res["data"]["not_applicable_to"]}
            self.assertTrue(nat_by_board["synth-carrier2"]["archived"])
            self.assertEqual(nat_by_board["synth-carrier2"]["reason"], "Second carrier")
            self.assertFalse(nat_by_board["synth-industrial"]["archived"])

            # Kahn ordering, branch_disambiguation_required, upstream controller_ref auto-pull, occupied board_bridges, pins prerequisite_summary, power <= 15 KB
            dt_res = cli.run_lookup(cat, board="synth-devkit", revision="v1.0", connector="j1-40pin", interface="i2c", fields="dt")
            self.assertEqual(dt_res["status"], "ok")
            self.assertTrue(dt_res["data"].get("branch_disambiguation_required"))
            self.assertTrue(dt_res["data"]["image_dt_context"]["synth-devkit-vendor"]["branch_disambiguation_required"])
            dt_single_img = cli.run_lookup(
                cat, board="synth-devkit", revision="v1.0", connector="j1-40pin", interface="i2c", image="synth-devkit-vendor", fields="dt"
            )
            self.assertNotIn("branch_disambiguation_required", dt_single_img["data"])
            self.assertFalse(dt_single_img["data"]["image_dt_context"]["branch_disambiguation_required"])
            self.assertIn("i2c4", [c["id"] for c in dt_res["data"]["controllers"]])
            self.assertNotIn("i2c4", {g["controller_ref"] for g in dt_res["data"]["pinctrl_groups"]})
            pr_ids = [p["id"] for p in dt_res["data"]["board_resources"]["prerequisites"]]
            self.assertTrue(pr_ids.index("occ-ioexp") < pr_ids.index("vsys-exp") < pr_ids.index("bridge-ls"))
            pr_by_id = {p["id"]: p for p in dt_res["data"]["board_resources"]["prerequisites"]}
            self.assertEqual(pr_by_id["vsys-exp"]["dt_label_by_branch"]["default"], "&vsys_exp")
            self.assertEqual(pr_by_id["occ-ioexp"]["dt_label_by_branch"]["edge"], "&pca_edge")

            pwr_res = cli.run_lookup(cat, board="synth-devkit", fields="power")
            self.assertLessEqual(cli._json_bytes(pwr_res), cli.TARGETED_MAX_BYTES)
            self.assertEqual([r["id"] for r in pwr_res["data"]["dvfs_rails"]], ["vdd-gpu"])
            self.assertEqual([r["id"] for r in pwr_res["data"]["switched_peripheral_rails"]], ["vsys-exp"])

            occ_res = cli.run_lookup(cat, board="synth-devkit", fields="occupied")
            self.assertEqual([b["id"] for b in occ_res["data"]["board_bridges"]], ["bridge-ls"])
            pins_res = cli.run_lookup(cat, board="synth-devkit", revision="v1.0", connector="j1-40pin", interface="i2c", fields="pins")
            self.assertTrue(len(pins_res["data"]["prerequisite_summary"]) >= 3)

            # Negative static gates:
            # a) soc.xml board/silkscreen leak fails; JTAG & XML comments stay allowed
            saved_soc = soc_xml.read_text(encoding="utf-8")
            soc_xml.write_text(
                saved_soc.replace(
                    'bus_hint="1"',
                    'dt_binding_notes="Supports JTAG multiplexing" bus_hint="1"',
                )
                + "\n<!-- recomputer-foo J3 header .dtbo provenance comment -->\n",
                encoding="utf-8",
            )
            ok_jtag, _, _, errs_jtag, _, _ = maintain.run_check(skills_dir)
            self.assertTrue(ok_jtag, f"Expected JTAG + XML comment in soc.xml to be allowed: {errs_jtag}")
            soc_xml.write_text(saved_soc.replace('bus_hint="1"', 'dt_binding_notes="On recomputer-foo J3 header .dtbo" bus_hint="1"'), encoding="utf-8")
            ok_neg, _, _, errs_neg, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok_neg)
            self.assertTrue(any("purity" in e.lower() or "leak" in e.lower() or "forbidden" in e.lower() for e in errs_neg), errs_neg)
            soc_xml.write_text(saved_soc.replace('bus_hint="1"', 'dt_binding_notes="Route to j10-csi0" bus_hint="1"'), encoding="utf-8")
            ok_neg, _, _, errs_neg, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok_neg)
            self.assertTrue(any("j10-csi0" in e.lower() for e in errs_neg), errs_neg)
            soc_xml.write_text(saved_soc, encoding="utf-8")

            # b) SKILL.md mentioning extract_soc_dtsi.py fails
            skill_md = peri / "SKILL.md"
            saved_skill = skill_md.read_text(encoding="utf-8")
            skill_md.write_text(saved_skill + "\nRun scripts/extract_soc_dtsi.py\n", encoding="utf-8")
            ok_neg, _, _, errs_neg, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok_neg)
            self.assertTrue(any("extract_soc_dtsi.py" in e for e in errs_neg), errs_neg)
            skill_md.write_text(saved_skill, encoding="utf-8")

            # c) DAG cycle fails
            saved_board2 = board_xml.read_text(encoding="utf-8")
            board_xml.write_text(saved_board2.replace('id="clk-24m" kind="clock"', 'id="clk-24m" kind="clock" depends_on_refs="bridge-ls"'), encoding="utf-8")
            ok_neg, _, _, errs_neg, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok_neg)
            self.assertTrue(any("cycle" in e.lower() for e in errs_neg), errs_neg)

            # d) Cross-section @id collision fails
            board_xml.write_text(saved_board2.replace('id="bridge-ls"', 'id="occ-pmic"'), encoding="utf-8")
            ok_neg, _, _, errs_neg, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok_neg)
            self.assertTrue(any("duplicate" in e.lower() or "collision" in e.lower() for e in errs_neg), errs_neg)

            # e) AD-11 fixed/EMC rail rejected
            board_xml.write_text(saved_board2.replace('id="vsys-exp"', 'id="vcc-dcin-s5"'), encoding="utf-8")
            ok_neg, _, _, errs_neg, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok_neg)
            self.assertTrue(any("ad-11" in e.lower() or "fixed" in e.lower() for e in errs_neg), errs_neg)

            # f) Missing required_configs rejected
            board_xml.write_text(saved_board2.replace('required_configs="CONFIG_GPIO_PCA953X"', 'required_configs="CONFIG_NONEXISTENT_DRV"'), encoding="utf-8")
            ok_neg, _, _, errs_neg, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok_neg)
            self.assertTrue(any("CONFIG_NONEXISTENT_DRV" in e for e in errs_neg), errs_neg)

            # f2) Invalid dtb_state & invalid dt_label_overrides fail
            board_xml.write_text(saved_board2.replace('dtb_state="disabled_by_default"', 'dtb_state="vendor:bogus_state"'), encoding="utf-8")
            ok_neg, _, _, errs_neg, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok_neg)
            self.assertTrue(any("dtb_state" in e for e in errs_neg), errs_neg)

            board_xml.write_text(saved_board2.replace('dt_label_overrides="vendor:&amp;pca9535 edge:&amp;pca_edge"', 'dt_label_overrides="edge:no_ampersand"'), encoding="utf-8")
            ok_neg, _, _, errs_neg, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok_neg)
            self.assertTrue(any("dt_label_overrides" in e for e in errs_neg), errs_neg)
            board_xml.write_text(saved_board2, encoding="utf-8")

            # f3) Dangling pipeline_ref & secondary_controller_refs in pins.xml fail
            saved_pins2 = pins_xml.read_text(encoding="utf-8")
            pins_xml.write_text(saved_pins2.replace('<fpc_spec ', '<fpc_spec pipeline_ref="missing-pipe" '), encoding="utf-8")
            ok_neg, _, _, errs_neg, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok_neg)
            self.assertTrue(any("missing-pipe" in e for e in errs_neg), errs_neg)

            pins_xml.write_text(saved_pins2.replace('<fpc_spec ', '<fpc_spec secondary_controller_refs="missing-ctrl" '), encoding="utf-8")
            ok_neg, _, _, errs_neg, _, _ = maintain.run_check(skills_dir)
            self.assertFalse(ok_neg)
            self.assertTrue(any("missing-ctrl" in e for e in errs_neg), errs_neg)
            pins_xml.write_text(saved_pins2, encoding="utf-8")

            # g) Stale kernel_profile C14N digest downgrades verified record to stale_needs_retest
            saved_kp = kp_xml.read_text(encoding="utf-8")
            kp_xml.write_text(saved_kp.replace('note="GPU"', 'note="GPU changed"'), encoding="utf-8")
            _ok_s, arch_s, _t_s, errs_s, warns_s, _ = maintain.run_check(skills_dir)
            self.assertEqual(errs_s, [])
            self.assertTrue(any("stale" in w.lower() for w in warns_s), warns_s)
            cat_s = _core.build_catalog_dict(arch_s)
            stale_lookup = cli.run_lookup(
                cat_s, board="synth-devkit", revision="v1.0", connector="j1-40pin", peripheral="sensor-3v3", image="synth-devkit-vendor", fields="verification"
            )
            self.assertEqual(stale_lookup["support_state"], "stale_needs_retest")
            kp_xml.write_text(saved_kp, encoding="utf-8")

            # h) 7-pass compaction: test Passes 1..7 incl. non_matching_overlays, non_matching_kernel_configs (retaining prerequisite required_configs), and prerequisite_notes
            big_cat = json.loads(json.dumps(cat))
            big_cat["boards"]["synth-devkit"]["images"]["synth-devkit-vendor"]["dt_overlay_contract"]["builtin_env_key"] = "overlays"
            big_cat["boards"]["synth-devkit"]["board_bridges"][0]["notes"] = "N" * 20000
            comp = cli.run_lookup(
                big_cat, board="synth-devkit", revision="v1.0", connector="j1-40pin", interface="i2c", image="synth-devkit-vendor", fields="dt"
            )
            self.assertIn("prerequisite_notes", comp["data"]["_compacted_fields"])
            self.assertEqual(comp["data"]["image_dt_context"]["dt_overlay_contract"]["builtin_env_key"], "overlays")
            self.assertEqual(comp["data"]["image_dt_context"]["dt_overlay_contract"]["root_compatible"], "seeed,synth-devkit")
            self.assertEqual(comp["data"]["controllers"][0]["dt_label"], "&i2c1")
            self.assertEqual([p["id"] for p in comp["data"]["board_resources"]["prerequisites"]], pr_ids)
            self.assertTrue(all("notes" not in p for p in comp["data"]["board_resources"]["prerequisites"]))

            # Direct Pass 2 & Pass 3 compaction verification (non_matching_overlays + non_matching_kernel_configs while keeping prerequisite required_configs)
            env_p23 = cli.run_lookup(
                cat, board="synth-devkit", revision="v1.0", connector="j1-40pin", interface="i2c", image="synth-devkit-vendor", fields="dt"
            )
            env_p23["data"]["image_dt_context"]["dt_overlay_contract"]["available_overlays"].append(
                {"name": "rk-synth-spi0", "short_name": "spi0", "target_connectors": ["j9-other"], "interfaces": ["spi"], "purpose": "P" * 500}
            )
            env_p23["data"]["image_dt_context"]["kernel_configs"].append(
                {"name": "CONFIG_UNRELATED_PCIE", "state": "y", "category": "pcie", "note": "U" * 500}
            )
            env_p23["data"]["board_resources"]["prerequisites"][0]["notes"] = "Prereq long note " + ("N" * 400)
            limit_p23 = cli._json_bytes(env_p23) - 700
            comp_p23 = cli._compact_response(
                env_p23,
                limit_p23,
                "i2c",
                requested_connector="j1-40pin",
                matched_conn_ids={"j1-40pin"},
                protected_kconfigs={"CONFIG_GPIO_PCA953X"},
            )
            self.assertIn("non_matching_overlays", comp_p23["data"]["_compacted_fields"])
            self.assertIn("non_matching_kernel_configs", comp_p23["data"]["_compacted_fields"])
            ov_names = [o["name"] for o in comp_p23["data"]["image_dt_context"]["dt_overlay_contract"]["available_overlays"]]
            self.assertEqual(ov_names, ["rk-synth-i2c1"])
            kcfg_names = {c["name"] for c in comp_p23["data"]["image_dt_context"]["kernel_configs"]}
            self.assertIn("CONFIG_GPIO_PCA953X", kcfg_names)
            self.assertNotIn("CONFIG_UNRELATED_PCIE", kcfg_names)
            self.assertEqual([p["id"] for p in comp_p23["data"]["board_resources"]["prerequisites"]], pr_ids)

            # i) extract_soc_dtsi.py positive & negative tests
            dtsi_path = _write(
                Path(td) / "rk-test-pinctrl.dtsi",
                """&pinctrl {
    i2c1 {
        i2c1m0_xfer: i2c1m0-xfer {
            rockchip,pins =
                /* i2c1_scl_m0 */
                <0 RK_PA1 9 &pcfg_pull_none_drv_level_0>,
                /* i2c1_sda_m0 */
                <0 RK_PA2 9 &pcfg_pull_none_drv_level_0>;
        };
    };
    gmac0 {
        rgmiim0_miim: rgmiim0-miim {
            rockchip,pins = <2 RK_PA0 1 &pcfg_pull_none>;
        };
    };
    jtag {
        jtagm0_pins: jtagm0-pins {
            rockchip,pins = <0 RK_PB0 2 &pcfg_pull_none>;
        };
    };
};
""",
            )
            pdom_path = _write(Path(td) / "pdom.json", '{"GPIO0_A0-GPIO0_D7": "PMUIO_1V8"}')
            target_soc = _write(Path(td) / "out-soc.xml", saved_soc)
            proc_ok = subprocess.run(
                [sys.executable, "-I", "-S", str(SCRIPTS_DIR / "extract_soc_dtsi.py"), "--pinctrl-dtsi", str(dtsi_path), "--power-domains", str(pdom_path), "--soc-xml", str(target_soc)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr)
            out_text = target_soc.read_text(encoding="utf-8")
            self.assertIn("GPIO0_A1", out_text)
            self.assertNotIn("rgmiim0", out_text)
            self.assertNotIn("jtagm0", out_text)
            self.assertNotIn("references/", out_text)
            # Repeatable --pinctrl-dtsi merges split pinctrl files and deduplicates alts
            dtsi_extra = _write(
                Path(td) / "rk-test-vccio-pinctrl.dtsi",
                """&pinctrl {
    i2c1 {
        i2c1m0_xfer: i2c1m0-xfer {
            rockchip,pins =
                /* i2c1_scl_m0 */
                <0 RK_PA1 9 &pcfg_pull_none_drv_level_0>;
        };
    };
    i2c4 {
        i2c4m0_xfer: i2c4m0-xfer {
            rockchip,pins =
                /* i2c4_sda_m0 */
                <0 RK_PA3 9 &pcfg_pull_none>;
        };
    };
};
""",
            )
            target_soc_split = _write(Path(td) / "out-soc-split.xml", saved_soc)
            proc_split = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    str(SCRIPTS_DIR / "extract_soc_dtsi.py"),
                    "--pinctrl-dtsi",
                    str(dtsi_path),
                    "--pinctrl-dtsi",
                    str(dtsi_extra),
                    "--power-domains",
                    str(pdom_path),
                    "--soc-xml",
                    str(target_soc_split),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_split.returncode, 0, proc_split.stderr)
            split_text = target_soc_split.read_text(encoding="utf-8")
            self.assertIn("GPIO0_A1", split_text)
            self.assertIn("GPIO0_A3", split_text)
            self.assertEqual(split_text.count('fn="i2c1_scl_m0"'), 1)

            proc_bad = subprocess.run(
                [sys.executable, "-I", "-S", str(SCRIPTS_DIR / "extract_soc_dtsi.py")],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(proc_bad.returncode, 0)

    def test_static_security_and_stdlib_only_invariants(self) -> None:
        """Verify zero third-party imports, zero shell=True, zero forbidden probe commands."""
        local_modules = {"_core", "_dt_graph", "_probe", "_xml_archive", "cli", "extract_soc_dtsi", "maintain"}
        stdlib_names = set(getattr(sys, "stdlib_module_names", set())) | set(sys.builtin_module_names)
        # Python 3.9 compatibility fallback when sys.stdlib_module_names is absent
        stdlib_dir = Path(sysconfig.get_paths()["stdlib"])
        if stdlib_dir.is_dir():
            for entry in stdlib_dir.iterdir():
                if entry.suffix == ".py":
                    stdlib_names.add(entry.stem)
                elif entry.is_dir() and (entry / "__init__.py").is_file():
                    stdlib_names.add(entry.name)
        stdlib_names.add("__future__")

        py_files = list(SCRIPTS_DIR.glob("*.py")) + list(TESTS_DIR.glob("*.py"))
        self.assertTrue(len(py_files) >= 4)

        for pyf in py_files:
            src = pyf.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(pyf))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertIn(
                            top,
                            stdlib_names | local_modules,
                            f"Third-party import '{top}' in {pyf}",
                        )
                elif isinstance(node, ast.ImportFrom):
                    if node.module:
                        top = node.module.split(".")[0]
                        self.assertIn(
                            top,
                            stdlib_names | local_modules,
                            f"Third-party from-import '{top}' in {pyf}",
                        )

        # No shell=True and no forbidden probe commands anywhere in scripts/
        for pyf in SCRIPTS_DIR.glob("*.py"):
            src = pyf.read_text(encoding="utf-8")
            self.assertNotIn("shell=True", src, f"Forbidden shell=True in {pyf}")
            for forbidden in ("armbian-ota", "i2cdetect", "i2cset", "i2cget", "gpioset", "fw_setenv"):
                self.assertNotIn(forbidden, src, f"Forbidden command '{forbidden}' found in {pyf}")


if __name__ == "__main__":
    unittest.main()
