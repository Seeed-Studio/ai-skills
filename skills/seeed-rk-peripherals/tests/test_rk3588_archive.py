"""Tests for the RK3588 DevKit v1.11 XML archive, maintain build, isolation, and 4-tier lookups."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
SKILLS_DIR = SKILL_ROOT.parent
SCRIPTS_DIR = SKILL_ROOT / "scripts"
ASSETS_DIR = SKILL_ROOT / "assets"
DATA_DIR = ASSETS_DIR / "data"
WIRING_DIR = ASSETS_DIR / "wiring"
SUPPORT_MD = SKILL_ROOT / "references" / "SUPPORT.md"

sys.path.insert(0, str(SCRIPTS_DIR))

import _core  # noqa: E402
import cli  # noqa: E402
import maintain  # noqa: E402

SOC_ID = "rk3588"
BOARD_ID = "recomputer-rk3588-devkit"
REVISION = "v1.11"
_FIXED_RAIL_RE = re.compile(r"dcin|sys[_-]s5|nldo[_-]s3|pldo[_-]s3|vdd[_-]rtc|poe[_-]12v|\b(?:emc|emi|esd|tvs)\b", re.I)
SHIPPED_TOPIC_RE = re.compile(r"^references/[a-z0-9-]+\.md$")


def _strip_validated_related_topics(
    tc: unittest.TestCase, obj: object, skill_root: Path = SKILL_ROOT
) -> object:
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k == "related_topics" and isinstance(v, list):
                for item in v:
                    tc.assertIsInstance(item, str)
                    tc.assertRegex(item, SHIPPED_TOPIC_RE)
                    tc.assertTrue((skill_root / item).is_file(), f"Missing shipped topic: {item}")
                continue
            out[k] = _strip_validated_related_topics(tc, v, skill_root)
        return out
    if isinstance(obj, list):
        return [_strip_validated_related_topics(tc, x, skill_root) for x in obj]
    return obj


class RK3588ArchiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ok, cls.archive, cls.topics, cls.errors, cls.warnings, cls.infos = maintain.run_check(SKILLS_DIR)
        assert cls.ok, f"maintain check failed: {cls.errors}"
        cls.catalog = json.loads((ASSETS_DIR / "catalog.json").read_text(encoding="utf-8"))
        cls.soc = cls.catalog["socs"][SOC_ID]
        cls.board = cls.catalog["boards"][BOARD_ID]
        cls.rev = cls.board["revisions"][REVISION]

    def test_e02_req_11_dual_board_check_build_purity_and_svgs(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-I", "-S", str(SCRIPTS_DIR / "maintain.py"), "check", "--skills-dir", str(SKILLS_DIR)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        check_obj = json.loads(proc.stdout.splitlines()[-1])
        self.assertEqual(check_obj["status"], "ok")
        self.assertEqual(check_obj["warnings"], 0)

        # SoC purity: element text & attributes in socs/rk3588.xml must contain no board/silkscreen/dtbo leaks
        soc_root = ET.parse(DATA_DIR / "socs" / "rk3588.xml").getroot()
        for el in soc_root.iter():
            blob = " ".join([el.text or "", *el.attrib.values()])
            low = blob.lower()
            self.assertNotIn("recomputer-", low)
            self.assertNotIn(".dtbo", low)
            self.assertIsNone(re.search(r"\bJ\d+(?:[:/,-]\w+)?\b", blob), f"Connector leak in rk3588.xml: {blob}")

        # 130 pads extracted across all 9 RK3588 IO power domains
        self.assertEqual(len(self.soc["pads"]), 130)
        domains = {p["power_domain"] for p in self.soc["pads"]}
        self.assertEqual(
            domains,
            {"PMUIO1_1V8", "PMUIO2", "VCCIO1_1V8", "VCCIO2", "VCCIO3_1V8", "VCCIO4", "VCCIO5", "VCCIO6", "EMMCIO_1V8"},
        )
        ctrl_by_id = {c["id"]: c for c in self.soc["controllers"]}
        self.assertEqual(ctrl_by_id["uart2"]["dt_label"], "&fiq_debugger")
        self.assertEqual(ctrl_by_id["uart2"]["dt_label_edge"], "&uart2")
        self.assertEqual(ctrl_by_id["usb0"]["dt_label"], "&usbdrd_dwc3_0")
        self.assertEqual(ctrl_by_id["usb0"]["dt_label_edge"], "&usb_host0_xhci")
        self.assertEqual(ctrl_by_id["usb1"]["dt_label"], "&usbdrd_dwc3_1")
        self.assertEqual(ctrl_by_id["usb1"]["dt_label_edge"], "&usb_host1_xhci")
        self.assertEqual(ctrl_by_id["hdmirx"]["dt_label"], "&hdmirx_ctrler")
        self.assertEqual(ctrl_by_id["hdmirx"]["dt_label_edge"], "&hdmi_receiver")

        # 23 connectors (6 pin_header, 3 fpc_ribbon, 5 expansion_slot, 9 standard_port), all documented
        by_class = {}
        for c in self.rev["connectors"]:
            by_class.setdefault(c["class"], []).append(c["id"])
        self.assertEqual(len(self.rev["connectors"]), 23)
        self.assertEqual(set(by_class["pin_header"]), {"j2-40pin", "j9-fan", "j4-rtc-bat", "j25-dc12v-aux", "j7-poe-power", "j12-poe-in"})
        self.assertEqual(set(by_class["fpc_ribbon"]), {"j8-csi0", "j3-csi1", "j10-dsi"})
        self.assertEqual(set(by_class["expansion_slot"]), {"j11-m2-nvme-x4", "j13-m2-nvme-x1", "j23-mpcie", "j21-microsd", "j24-sim"})
        self.assertEqual(
            set(by_class["standard_port"]),
            {"j5-usbc-otg", "j19-usb3-stack-a", "j20-usb3-stack-b", "j15-hdmi0-tx", "j14-hdmi1-tx", "j16-hdmi-rx", "j17-eth0-2p5g", "j17-eth1-2p5g", "j6-audio-jack"},
        )

        # SVGs generated ONLY for pin_header connectors on both RK3576 and RK3588
        rk3588_svgs = sorted(p.name for p in WIRING_DIR.glob(f"{BOARD_ID}-{REVISION}-*.svg"))
        self.assertEqual(
            rk3588_svgs,
            sorted(f"{BOARD_ID}-{REVISION}-{cid}.svg" for cid in by_class["pin_header"]),
        )
        self.assertTrue((WIRING_DIR / "recomputer-rk3576-devkit-v1.0-j3-40pin.svg").is_file())

        # SUPPORT.md & zero validated leakage across catalog
        rk3588_rows = [r for r in self.catalog["support_matrix"] if r["board"] == BOARD_ID]
        self.assertEqual(len(rk3588_rows), 23)
        self.assertTrue(all(r["support_state"] == "documented" for r in rk3588_rows))
        total_documented = sum(
            len(rdata["connectors"])
            for bdata in self.catalog["boards"].values()
            for rdata in bdata.get("revisions", {}).values()
        )
        support_text = SUPPORT_MD.read_text(encoding="utf-8")
        self.assertIn("`validated`: 0", support_text)
        self.assertIn(f"`documented`: {total_documented}", support_text)
        self.assertIn(f"`{BOARD_ID}`", support_text)
        self.assertIn("`recomputer-rk3576-devkit`", support_text)
        catalog_doc = json.loads((ASSETS_DIR / "catalog.json").read_text(encoding="utf-8"))
        self.assertNotIn("references/", json.dumps(_strip_validated_related_topics(self, catalog_doc)).lower())

    def test_e02_req_11a_11c_board_topology_images_and_budgets(self) -> None:
        # Identity: hw_id=none, <differentiator> set, SARADC_VIN5_HW_ID only in XML comment
        self.assertEqual(self.board["system_traits"]["hw_id"]["method"], "none")
        self.assertIn("rk35xx00B0", self.board["identity"]["differentiator"])
        board_root = ET.parse(DATA_DIR / "boards" / "seeed" / BOARD_ID / "board.xml").getroot()
        for el in board_root.iter():
            self.assertNotIn("SARADC_VIN5_HW_ID", " ".join([el.text or "", *el.attrib.values()]))

        # Zero I2C expander on RK3588; occupied vs controls disjoint
        occ_ids = {x["id"] for x in self.board["onboard_occupied"]}
        ctrl_ids = {x["id"] for x in self.board["onboard_controls"]}
        self.assertFalse(any("pca9535" in oid for oid in occ_ids))
        self.assertTrue(occ_ids.isdisjoint(ctrl_ids))

        # Dual images linked via @kernel_profile_ref + RK3588 overrides + uncalibrated scope
        v_img = self.board["images"][f"{BOARD_ID}-vendor"]
        e_img = self.board["images"][f"{BOARD_ID}-edge"]
        self.assertEqual(v_img["kernel_profile_ref"], "rk35xx-vendor")
        self.assertEqual(e_img["kernel_profile_ref"], "rockchip64-edge")
        self.assertEqual(v_img["fdt_file"], "rockchip/rk3588-recomputer-rk3588-devkit.dtb")
        self.assertEqual(e_img["fdt_file"], "rockchip/rk3588-recomputer-devkit.dtb")
        self.assertEqual(v_img["default_overlays"], ["rockchip-rk3588-panthor-gpu"])
        self.assertEqual(len(v_img["dt_overlay_contract"]["available_overlays"]), 13)
        self.assertEqual(len(e_img["dt_overlay_contract"]["available_overlays"]), 9)
        self.assertIn("uncalibrated", v_img["scope"]["note"].lower())
        self.assertIn("uncalibrated", e_img["scope"]["note"].lower())

        v_cfgs = {c["name"]: c["state"] for c in v_img["kernel_configs"]}
        e_cfgs = {c["name"]: c["state"] for c in e_img["kernel_configs"]}
        self.assertEqual(v_cfgs["CONFIG_MFD_RK806_SPI"], "y")
        self.assertEqual(v_cfgs["CONFIG_REGULATOR_RK808"], "y")
        self.assertEqual(e_cfgs["CONFIG_MFD_RK8XX_SPI"], "y")
        self.assertEqual(v_cfgs["CONFIG_R8169"], "m")
        self.assertEqual(e_cfgs["CONFIG_R8169"], "m")

        # Budgets & slice checks across ALL connectors and interfaces
        for fld in ("summary", "pins", "occupied", "system-traits", "power"):
            resp = cli.run_lookup(self.catalog, board=BOARD_ID, revision=REVISION, fields=fld)
            self.assertEqual(resp["status"], "ok")
            limit = cli.TARGETED_MAX_BYTES if fld == "power" else cli.SUMMARY_MAX_BYTES
            self.assertLessEqual(cli._json_bytes(resp), limit, f"board fields={fld} exceeded {limit}")
            self.assertNotIn("_budget_notice", resp["data"], f"board fields={fld} emitted budget notice")
            if fld == "pins":
                self.assertIn("prerequisite_summary", resp["data"])
            if fld == "occupied":
                self.assertIn("board_bridges", resp["data"])
            if fld == "power":
                all_rails = resp["data"]["dvfs_rails"] + resp["data"]["switched_peripheral_rails"]
                self.assertEqual(len(resp["data"]["dvfs_rails"]), 7)
                self.assertEqual(len(resp["data"]["switched_peripheral_rails"]), 6)
                vdd_usb_eth = next(r for r in resp["data"]["switched_peripheral_rails"] if r["id"] == "vdd-usb-eth-en")
                self.assertEqual(vdd_usb_eth["voltage"], "1.05V/0.95V")
                for rail in all_rails:
                    blob = " ".join(str(rail.get(k, "")) for k in ("id", "dt_label", "dt_label_edge", "domain"))
                    self.assertIsNone(_FIXED_RAIL_RE.search(blob), f"Fixed/EMC rail leaked in power output: {rail}")

        for conn in self.rev["connectors"]:
            flds = ("pins", "dt") if len(conn.get("header_pins", [])) >= 30 else ("pins", "dt", "all")
            for fld in flds:
                c_resp = cli.run_lookup(self.catalog, board=BOARD_ID, revision=REVISION, connector=conn["id"], fields=fld)
                self.assertEqual(c_resp["status"], "ok")
                self.assertLessEqual(cli._json_bytes(c_resp), cli.SUMMARY_MAX_BYTES, f"{conn['id']} fields={fld}")
                self.assertNotIn("_budget_notice", c_resp["data"])
            for iface in conn.get("interfaces", []):
                for fld in ("pins", "dt"):
                    ci_resp = cli.run_lookup(
                        self.catalog, board=BOARD_ID, revision=REVISION, connector=conn["id"], interface=iface, fields=fld
                    )
                    self.assertEqual(ci_resp["status"], "ok")
                    self.assertLessEqual(cli._json_bytes(ci_resp), cli.TARGETED_MAX_BYTES, f"{conn['id']}/{iface}/{fld}")
                    self.assertNotIn("_budget_notice", ci_resp["data"])

    def test_e02_req_12_cross_soc_sibling_and_dual_board_isolation(self) -> None:
        # Unarchived sibling on another SoC -> not_found + isolation notice
        sib = cli.run_lookup(self.catalog, board="recomputer-rk3576-industrial", fields="summary")
        self.assertEqual(sib["status"], "not_found")
        self.assertIn("not_applicable_isolation", sib["data"])

        # Mismatched --soc rk3576 --board recomputer-rk3588-devkit -> not_found
        mismatch = cli.run_lookup(self.catalog, soc="rk3576", board=BOARD_ID, fields="summary")
        self.assertEqual(mismatch["status"], "not_found")

        # Omitted --board with multiple archived boards -> ambiguous_hard_block listing both DevKits
        omitted = cli.run_lookup(self.catalog, interface="i2c", fields="pins")
        self.assertEqual(omitted["status"], "ambiguous_hard_block")
        cand_ids = {c["board"] for c in omitted["ambiguous_candidates"]}
        self.assertTrue({"recomputer-rk3576-devkit", BOARD_ID}.issubset(cand_ids))
        self.assertTrue(omitted["minimal_discriminating_check"])

        # Same-SoC dual-board fixture: auto-merges archived=true (<differentiator>) + archived=false not_applicable_to
        with tempfile.TemporaryDirectory() as td:
            skills_copy = Path(td) / "skills"
            shutil.copytree(SKILL_ROOT, skills_copy / "seeed-rk-peripherals")
            peri_copy = skills_copy / "seeed-rk-peripherals"

            # Add not_applicable_to unarchived sibling to copy of recomputer-rk3588-devkit/board.xml
            dk_board_xml = peri_copy / "assets/data/boards/seeed" / BOARD_ID / "board.xml"
            txt = dk_board_xml.read_text(encoding="utf-8")
            txt = txt.replace(
                "</identity>",
                '    <not_applicable_to>\n      <board reason="Unarchived industrial variant uses different carrier pinout">recomputer-rk3588-unarchived</board>\n    </not_applicable_to>\n  </identity>',
            )
            dk_board_xml.write_text(txt, encoding="utf-8")

            # Add synthetic archived second RK3588 board sharing SoC rk3588
            synth_dir = peri_copy / "assets/data/boards/seeed/recomputer-rk3588-synth"
            (synth_dir / "revisions/v1.0").mkdir(parents=True)
            (synth_dir / "board.xml").write_text(
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<board id="recomputer-rk3588-synth" schema_version="1.2.2">\n'
                '  <identity>\n'
                '    <commercial_name>reComputer RK3588 Synth</commercial_name>\n'
                '    <vendor>seeed</vendor>\n'
                '    <soc_ref>rk3588</soc_ref>\n'
                '    <differentiator>Synthetic twin RK3588 carrier with isolated RS485 header</differentiator>\n'
                '  </identity>\n'
                '  <onboard_occupied/>\n'
                '  <onboard_controls/>\n'
                '  <system_traits>\n'
                '    <boot_soc>rk3588</boot_soc>\n'
                '    <boardfamily>rockchip-rk3588</boardfamily>\n'
                '    <identity_eeprom present="false"/>\n'
                '    <hw_id method="none"/>\n'
                '    <boot_media_topology spi_nor_present="false" uboot_env_location="/boot/armbianEnv.txt">\n'
                '      <boot_order_vendor><item>mmc1</item></boot_order_vendor>\n'
                '      <boot_order_edge><item>mmc1</item></boot_order_edge>\n'
                '      <storage_controllers><item>fe2c0000.mmc</item></storage_controllers>\n'
                '    </boot_media_topology>\n'
                '    <dtb_and_overlays vendor_fdt="rockchip/rk3588-synth.dtb" edge_fdt="rockchip/rk3588-synth.dtb" overlay_prefix="rk3588-synth">\n'
                '      <default_overlays_vendor/>\n'
                '    </dtb_and_overlays>\n'
                '    <watchdog topology="soc_internal" reset_persists_across_reboot="false"><required_systemd_knobs/></watchdog>\n'
                '    <power_and_suspend default_allow_suspend="false"><switched_peripheral_rails/></power_and_suspend>\n'
                '    <recovery_controls maskrom_trigger="button" recovery_trigger="button"/>\n'
                '    <dkms_requirements install_headers_required="false"><packages/></dkms_requirements>\n'
                '  </system_traits>\n'
                '</board>\n',
                encoding="utf-8",
            )
            (synth_dir / "revisions/v1.0/pins.xml").write_text(
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<pins id="recomputer-rk3588-synth-v1-0-pins" schema_version="1.2.2" board_ref="recomputer-rk3588-synth" revision="v1.0">\n'
                '  <connectors>\n'
                '    <connector id="j99-synth" class="pin_header" label="Synth Header" silkscreen="J99" pin_count="2" pitch_mm="2.54" voltage_nominal="3.3V">\n'
                '      <interfaces><interface>gpio</interface></interfaces>\n'
                '      <header_pins>\n'
                '        <pin number="1" name="GPIO0_C0" default_state="connected" endpoint_kind="soc_pad" soc_pad="GPIO0_C0" controller_ref="gpio0" voltage="3.3V"/>\n'
                '        <pin number="2" name="GND" default_state="gnd" endpoint_kind="gnd" voltage="0V"/>\n'
                '      </header_pins>\n'
                '    </connector>\n'
                '  </connectors>\n'
                '</pins>\n',
                encoding="utf-8",
            )
            (peri_copy / "assets/data/images/recomputer-rk3588-synth-vendor.xml").write_text(
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<image id="recomputer-rk3588-synth-vendor" schema_version="1.2.2" board_ref="recomputer-rk3588-synth" branch="vendor" kernel_profile_ref="rk35xx-vendor">\n'
                '  <kernel_version>6.1-vendor</kernel_version>\n'
                '  <armbian_version>26.x</armbian_version>\n'
                '  <fdt_file>rockchip/rk3588-synth.dtb</fdt_file>\n'
                '  <overlay_prefix>rk3588-synth</overlay_prefix>\n'
                '  <dt_overlay_contract root_compatible="seeed,synth" boot_overlay_delivery="bootscr_extlinux"/>\n'
                '  <kernel_configs/>\n'
                '</image>\n',
                encoding="utf-8",
            )

            ok, arch, topics, errs, _warns, _infos = maintain.run_check(skills_copy)
            self.assertTrue(ok, f"dual-board fixture check failed: {errs}")
            sim_cat = _core.build_catalog_dict(arch, topics)

            dk_sum = cli.run_lookup(sim_cat, board=BOARD_ID, revision=REVISION, fields="summary")
            self.assertEqual(dk_sum["status"], "ok")
            nats = {n["board"]: n for n in dk_sum["data"]["not_applicable_to"]}
            self.assertIn("recomputer-rk3588-synth", nats)
            self.assertTrue(nats["recomputer-rk3588-synth"]["archived"])
            self.assertIn("Synthetic twin RK3588 carrier", nats["recomputer-rk3588-synth"]["reason"])
            self.assertIn("recomputer-rk3588-unarchived", nats)
            self.assertFalse(nats["recomputer-rk3588-unarchived"]["archived"])
            # Zero cross-board pin leakage
            dk_cids = {c["id"] for c in dk_sum["data"]["connectors"]}
            self.assertNotIn("j99-synth", dk_cids)

            soc_ambig = cli.run_lookup(sim_cat, soc=SOC_ID, fields="pins")
            self.assertEqual(soc_ambig["status"], "ambiguous_hard_block")
            self.assertEqual({c["board"] for c in soc_ambig["ambiguous_candidates"]}, {BOARD_ID, "recomputer-rk3588-synth"})

    def test_e02_req_19_isolated_references_blackbox_4_tiers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            isolated_skill = Path(td) / "seeed-rk-peripherals"
            shutil.copytree(SKILL_ROOT, isolated_skill)
            isolated_cli = isolated_skill / "scripts" / "cli.py"

            def _run(args: list[str], *, limit: int) -> dict:
                proc = subprocess.run(
                    [sys.executable, "-I", "-S", str(isolated_cli), "lookup", *args],
                    cwd=td,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertLessEqual(len(proc.stdout.encode("utf-8")), limit)
                obj = json.loads(proc.stdout)
                self.assertNotIn(
                    "references/",
                    json.dumps(_strip_validated_related_topics(self, obj, isolated_skill)).lower(),
                )
                self.assertEqual(obj["status"], "ok")
                self.assertEqual(obj["support_state"], "documented")
                self.assertNotIn("_budget_notice", obj["data"])
                return obj

            # Tier 1: 40-pin J2 + 3x TXS0108E + UART2 / I2C3 / SPI1 / PWM
            j2_pins = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j2-40pin", "--fields", "pins"], limit=cli.SUMMARY_MAX_BYTES)
            c_j2 = j2_pins["data"]["connectors"][0]
            j2_bridge_refs = {ref for a in c_j2["active_path_constraints"] for ref in a["board_resource_ref"]}
            self.assertEqual(j2_bridge_refs, {"bridge-txs0108e-u43", "bridge-txs0108e-u44", "bridge-txs0108e-u46"})
            uart_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j2-40pin", "--interface", "uart", "--fields", "dt"], limit=cli.TARGETED_MAX_BYTES)
            uart2 = next(c for c in uart_dt["data"]["controllers"] if c["id"] == "uart2")
            self.assertEqual(uart2["dt_label_by_branch"], {"default": "&fiq_debugger", "edge": "&uart2"})
            spi_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j2-40pin", "--interface", "spi", "--fields", "dt"], limit=cli.TARGETED_MAX_BYTES)
            self.assertTrue(any(c["id"] == "spi1" for c in spi_dt["data"]["controllers"]))
            i2c_pins = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j2-40pin", "--interface", "i2c", "--fields", "pins"], limit=cli.TARGETED_MAX_BYTES)
            self.assertTrue(any(cg["id"] == "cg-i2c3-j2-j8" for cg in i2c_pins["data"]["conflict_groups"]))
            pwm_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j2-40pin", "--interface", "pwm", "--fields", "dt"], limit=cli.TARGETED_MAX_BYTES)
            self.assertTrue({"pwm0", "pwm1", "pwm14", "pwm15"}.issubset({c["id"] for c in pwm_dt["data"]["controllers"]}))

            # Tier 2: CSI0/CSI1/DSI + HDMI0/HDMI1/HDMI-RX VOP2 VP0..VP3 slot allocations
            csi0_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j8-csi0", "--interface", "mipi_csi", "--fields", "dt"], limit=cli.TARGETED_MAX_BYTES)
            self.assertTrue(any(d["id"] == "disc-cam-rst-swapped" for d in csi0_dt["data"]["dt_discrepancies"]))
            csi1_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j3-csi1", "--interface", "mipi_csi", "--fields", "dt"], limit=cli.TARGETED_MAX_BYTES)
            self.assertEqual(csi1_dt["data"]["pipelines"][0]["id"], "pipe-csi1-dphy3")
            self.assertIn("bridge-txs0108e-u46", [p["id"] for p in csi1_dt["data"]["board_resources"]["prerequisites"]])
            dsi_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j10-dsi", "--interface", "mipi_dsi", "--fields", "dt"], limit=cli.TARGETED_MAX_BYTES)
            vp_map = {a["slot"]: a["owner_connector_ref"] for a in dsi_dt["data"]["slot_allocations"] if a["pool"] == "vop2_vp"}
            self.assertEqual(vp_map["vp0"], "j15-hdmi0-tx")
            self.assertEqual(vp_map["vp1"], "j14-hdmi1-tx")
            self.assertEqual(vp_map["vp2"], "j5-usbc-otg")
            self.assertEqual(vp_map["vp3"], "j10-dsi")
            hdmi0_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j15-hdmi0-tx", "--interface", "hdmi", "--fields", "dt"], limit=cli.TARGETED_MAX_BYTES)
            self.assertEqual(next(c for c in hdmi0_dt["data"]["controllers"] if c["id"] == "hdmi0")["dt_label"], "&hdmi0")
            hdmi1_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j14-hdmi1-tx", "--interface", "hdmi", "--fields", "dt"], limit=cli.TARGETED_MAX_BYTES)
            self.assertEqual(next(c for c in hdmi1_dt["data"]["controllers"] if c["id"] == "hdmi1")["dt_label"], "&hdmi1")
            hdmirx_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j16-hdmi-rx", "--interface", "hdmi", "--fields", "dt"], limit=cli.TARGETED_MAX_BYTES)
            hdmirx_c = next(c for c in hdmirx_dt["data"]["controllers"] if c["id"] == "hdmirx")
            self.assertEqual(hdmirx_c["dt_label_by_branch"], {"default": "&hdmirx_ctrler", "edge": "&hdmi_receiver"})
            self.assertTrue(any(s["name"] == "HDMIIRX_PLUGIN_DET_L" and s["soc_pad"] == "GPIO1_D5" for s in hdmirx_dt["data"]["board_resources"]["control_signals"]))

            # Tier 3: J11 M.2 x4 + PI6C557 clock (J13 & J17 use SoC internal PCIE20 refclk), Mini-PCIe TCA9801+SW4, dual RTL8125, VL822-Q7 USB3 Hub, USB-C AW35615, SDIO pwrseq
            j11_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j11-m2-nvme-x4", "--interface", "pcie", "--fields", "dt"], limit=cli.TARGETED_MAX_BYTES)
            j11_prereqs = [p["id"] for p in j11_dt["data"]["board_resources"]["prerequisites"]]
            self.assertLess(j11_prereqs.index("vcc3v3-pcie-clk-pwr"), j11_prereqs.index("clk-pcie-u9"))
            j13_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j13-m2-nvme-x1", "--interface", "pcie", "--fields", "dt"], limit=cli.TARGETED_MAX_BYTES)
            j13_prereqs = {p["id"] for p in j13_dt["data"]["board_resources"]["prerequisites"]}
            self.assertNotIn("clk-pcie-u9", j13_prereqs)
            self.assertNotIn("vcc3v3-pcie-clk-pwr", j13_prereqs)

            mpcie_i2c = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j23-mpcie", "--interface", "i2c", "--fields", "dt"], limit=cli.TARGETED_MAX_BYTES)
            mpcie_prereq_ids = {p["id"] for p in mpcie_i2c["data"]["board_resources"]["prerequisites"]}
            self.assertIn("bridge-tca9801", mpcie_prereq_ids)
            self.assertIn("bridge-txs0108e-u43", mpcie_prereq_ids)
            self.assertIn("SW4", json.dumps(mpcie_i2c["data"]["board_resources"]))

            for eth_conn, eth_ctrl in (("j17-eth0-2p5g", "pcie2x1l2"), ("j17-eth1-2p5g", "pcie2x1l0")):
                eth_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", eth_conn, "--interface", "ethernet", "--fields", "dt"], limit=cli.TARGETED_MAX_BYTES)
                self.assertTrue(any(c["id"] == eth_ctrl for c in eth_dt["data"]["controllers"]))
                self.assertIn("vdd-usb-eth-en", [p["id"] for p in eth_dt["data"]["board_resources"]["prerequisites"]])

            for usb_conn in ("j19-usb3-stack-a", "j20-usb3-stack-b"):
                usb_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", usb_conn, "--interface", "usb", "--fields", "dt"], limit=cli.TARGETED_MAX_BYTES)
                usb_prereqs = [p["id"] for p in usb_dt["data"]["board_resources"]["prerequisites"]]
                self.assertLess(usb_prereqs.index("vdd-usb-eth-en"), usb_prereqs.index("bridge-usb-hub-vl822"))

            usbc_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j5-usbc-otg", "--interface", "usb", "--fields", "dt"], limit=cli.TARGETED_MAX_BYTES)
            self.assertIn("occ-usbc-pd-aw35615", [p["id"] for p in usbc_dt["data"]["board_resources"]["prerequisites"]])
            usb0_pipe = next(p for p in usbc_dt["data"]["pipelines"] if p["id"] == "pipe-usb0-otg")
            usbc_phy = next(s for s in usb0_pipe["stages"] if s["role"] == "usb3_dp_phy")
            self.assertEqual(usbc_phy["dt_label_edge"], "&usbdp_phy0")

            occ_resp = _run(["--board", BOARD_ID, "--fields", "occupied"], limit=cli.SUMMARY_MAX_BYTES)
            bridges = {b["id"]: b for b in occ_resp["data"]["board_bridges"]}
            self.assertEqual(bridges["bridge-sdio-pwrseq"]["depends_on_refs"], ["occ-rtc-pcf8563", "clk-rtc-32k"])

            # Tier 4: --fields power DVFS + switched peripheral rails
            pwr = _run(["--board", BOARD_ID, "--revision", REVISION, "--fields", "power"], limit=cli.TARGETED_MAX_BYTES)
            rail_ids = {r["id"] for r in (pwr["data"]["dvfs_rails"] + pwr["data"]["switched_peripheral_rails"])}
            self.assertTrue({"vdd-cpu-big0", "vdd-cpu-big1", "vdd-cpu-lit", "vdd-npu", "vdd-gpu", "vdd-usb-eth-en", "vdd-typec-5v", "vdd-sdmmc-3v3", "vcc3v3-pcie-clk-pwr"}.issubset(rail_ids))


if __name__ == "__main__":
    unittest.main()
