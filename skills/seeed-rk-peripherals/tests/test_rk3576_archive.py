"""Pure-stdlib verification suite for recomputer-rk3576-devkit (v1.0) archive & live calibration.

Runs cleanly under `python3 -I -S -m unittest discover -s skills/seeed-rk-peripherals/tests -v`.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Set

TESTS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = TESTS_DIR.parent
SKILLS_DIR = SKILL_ROOT.parent
SCRIPTS_DIR = SKILL_ROOT / "scripts"
DATA_DIR = SKILL_ROOT / "assets" / "data"
WIRING_DIR = SKILL_ROOT / "assets" / "wiring"
SUPPORT_MD = SKILL_ROOT / "references" / "SUPPORT.md"
PROBE_SAMPLE = DATA_DIR / "samples" / "recomputer-rk3576-devkit-v1.0-vendor-probe.json"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _core  # noqa: E402
import cli  # noqa: E402
import maintain  # noqa: E402

BOARD_ID = "recomputer-rk3576-devkit"
SOC_ID = "rk3576"
REVISION = "v1.0"
MMIO_NODE_RE = re.compile(r"\b([0-9a-f]{8}\.[a-z0-9_-]+)\b")
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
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


class TestRk3576Archive(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = _core.load_catalog(SKILL_ROOT)
        cls.board = cls.catalog["boards"][BOARD_ID]
        cls.soc = cls.catalog["socs"][SOC_ID]
        cls.rev = cls.board["revisions"][REVISION]
        cls.probe = json.loads(PROBE_SAMPLE.read_text(encoding="utf-8"))

    def test_e02_req_08_maintain_check_and_derived_artifacts(self) -> None:
        ok, _archive, _topics, errors, warnings, _infos = maintain.run_check(SKILLS_DIR)
        self.assertTrue(ok, f"maintain.run_check failed: {errors}")
        self.assertEqual(warnings, [], f"Unexpected warnings: {warnings}")

        # Exact pin_header-only SVG generation (AD-12)
        expected_svgs = sorted(
            f"{BOARD_ID}-{REVISION}-{c['id']}.svg"
            for c in self.rev["connectors"]
            if c["class"] == "pin_header"
        )
        actual_svgs = sorted(p.name for p in WIRING_DIR.glob(f"{BOARD_ID}-{REVISION}-*.svg"))
        self.assertEqual(actual_svgs, expected_svgs)
        self.assertTrue(len(expected_svgs) >= 5)

        # Every non-pin_header connector must NOT have an SVG
        for conn in self.rev["connectors"]:
            svg_path = WIRING_DIR / f"{BOARD_ID}-{REVISION}-{conn['id']}.svg"
            if conn["class"] == "pin_header":
                self.assertTrue(svg_path.is_file())
            else:
                self.assertFalse(svg_path.exists(), f"Unexpected SVG for {conn['class']} {conn['id']}")

        # Check J3 40-pin SVG contains key signals and [!] conflict badges
        j3_svg = (WIRING_DIR / f"{BOARD_ID}-{REVISION}-j3-40pin.svg").read_text(encoding="utf-8")
        self.assertIn("I2C3_SDA (3.3V)", j3_svg)
        self.assertIn("I2C4_SDA (3.3V) [!]", j3_svg)
        self.assertIn("SPI3_MOSI/U5_CTS (3.3V) [!]", j3_svg)
        self.assertIn("UART0_TX_DBG (3.3V) [!]", j3_svg)

        # Check J5 PoE SVG includes nc_by_default dashed pins
        j5_svg = (WIRING_DIR / f"{BOARD_ID}-{REVISION}-j5-poe-power.svg").read_text(encoding="utf-8")
        self.assertIn('stroke-dasharray="3,2"', j5_svg)
        self.assertIn("NC (0V)", j5_svg)

        # Check SUPPORT.md reflects multi-board catalog and zero validated rows
        support_text = SUPPORT_MD.read_text(encoding="utf-8")
        total_documented = sum(
            len(rdata["connectors"])
            for bdata in self.catalog["boards"].values()
            for rdata in bdata.get("revisions", {}).values()
        )
        rk3576_rows = [r for r in self.catalog["support_matrix"] if r["board"] == BOARD_ID]
        self.assertEqual(len(rk3576_rows), len(self.rev["connectors"]))
        self.assertTrue(all(r["support_state"] == "documented" for r in rk3576_rows))
        self.assertIn("`validated`: 0", support_text)
        self.assertIn(f"`documented`: {total_documented}", support_text)
        self.assertIn(f"`{BOARD_ID}`", support_text)

    def test_e02_req_08a_active_ics_dual_images_and_system_traits(self) -> None:
        # 1. Dual branch images (vendor + edge)
        images = self.board["images"]
        self.assertIn("recomputer-rk3576-devkit-vendor", images)
        self.assertIn("recomputer-rk3576-devkit-edge", images)
        self.assertEqual(images["recomputer-rk3576-devkit-vendor"]["fdt_file"], "rockchip/rk3576-recomputer-rk3576-devkit.dtb")
        self.assertEqual(images["recomputer-rk3576-devkit-edge"]["fdt_file"], "rockchip/rk3576-recomputer-devkit.dtb")
        self.assertTrue(len(images["recomputer-rk3576-devkit-edge"]["sources"]) >= 1)
        self.assertIn("not live-calibrated", images["recomputer-rk3576-devkit-edge"]["scope"]["note"])

        # 2. 40-pin TXS0108E + PCA9535 constraints & conflict groups
        j3_resp = cli.run_lookup(
            self.catalog,
            board=BOARD_ID,
            revision=REVISION,
            connector="j3-40pin",
            fields="pins",
        )
        self.assertEqual(j3_resp["status"], "ok")
        self.assertEqual(j3_resp["support_state"], "documented")
        j3_conn = j3_resp["data"]["connectors"][0]
        self.assertEqual(len(j3_conn["header_pins"]), 40)
        constraint_ics = {c["ic"] for c in j3_conn["active_path_constraints"]}
        self.assertIn("TXS0108ERGYR (U22)", constraint_ics)
        self.assertIn("TXS0108ERGYR (U5)", constraint_ics)
        self.assertIn("PCA9535RGER (U21)", constraint_ics)
        cg_ids = {cg["id"] for cg in j3_resp["data"]["conflict_groups"]}
        self.assertTrue({"cg-spi3-uart5-mpcie", "cg-i2c4-onboard-mpcie", "cg-uart0-debug", "cg-vsys-3v3-exp"}.issubset(cg_ids))
        disc_ids = {d["id"] for d in j3_resp["data"]["dt_discrepancies"]}
        self.assertIn("disc-vendor-40pin-disabled", disc_ids)
        self.assertIn("disc-vendor-gpio-line-names", disc_ids)

        # 3. Mini-PCIe TCA9801 + SW4 DIP switch + PCA9535 lines + per-connector dt_discrepancy
        mpcie_resp = cli.run_lookup(
            self.catalog,
            board=BOARD_ID,
            revision=REVISION,
            connector="j21-mpcie",
            fields="pins",
        )
        self.assertEqual(mpcie_resp["status"], "ok")
        mpcie_conn = mpcie_resp["data"]["connectors"][0]
        self.assertTrue(any("TCA9801" in c["ic"] for c in mpcie_conn["active_path_constraints"]))
        self.assertTrue(mpcie_conn["slot_spec"]["sim_slot"])
        sw4_states = {sw["state"] for sw in mpcie_conn["slot_spec"]["dip_switches"] if sw["ref"] == "SW4"}
        self.assertEqual(sw4_states, {"ON", "OFF"})
        ctrl_gpios = " ".join(mpcie_conn["slot_spec"]["control_gpios"])
        self.assertIn("pca9535@4-0021:4", ctrl_gpios)
        self.assertIn("pca9535@4-0021:7", ctrl_gpios)
        mpcie_discs = {d["id"] for d in mpcie_resp["data"]["dt_discrepancies"]}
        self.assertIn("disc-edge-mpcie-spi3-disabled", mpcie_discs)

        # 3b. j9-fan Q27 NMOS tach isolator (1.8V_5.0V) and U29 SN74LVC1T45 (no overstated 420MHz)
        fan_resp = cli.run_lookup(
            self.catalog,
            board=BOARD_ID,
            revision=REVISION,
            connector="j9-fan",
            fields="pins",
        )
        self.assertEqual(fan_resp["status"], "ok")
        fan_conn = fan_resp["data"]["connectors"][0]
        fan_constraints = {c["id"]: c for c in fan_conn["active_path_constraints"]}
        self.assertIn("ls-q27-2sk3018", fan_constraints)
        self.assertEqual(fan_constraints["ls-q27-2sk3018"]["ic"], "2SK3018 (Q27)")
        self.assertNotIn("max_freq_hz", fan_constraints["ls-u29-sn74lvc1t45"])
        tach_pin = next(p for p in fan_conn["header_pins"] if p["number"] == 2)
        self.assertEqual(tach_pin["voltage"], "1.8V_5.0V")
        self.assertEqual(tach_pin["active_path_constraint_ref"], "ls-q27-2sk3018")

        # 3c. Per-connector dt_discrepancies visible on targeted CSI0/CSI1/DSI lookups
        for conn_id, expected_disc in (
            ("j10-csi0", "disc-vendor-csi0-disabled"),
            ("j6-csi1", "disc-vendor-csi1-disabled"),
            ("j7-dsi", "disc-vendor-dsi-disabled"),
        ):
            c_resp = cli.run_lookup(
                self.catalog,
                board=BOARD_ID,
                revision=REVISION,
                connector=conn_id,
                fields="pins",
            )
            self.assertEqual(c_resp["status"], "ok")
            c_discs = {d["id"] for d in c_resp["data"]["dt_discrepancies"]}
            self.assertIn(expected_disc, c_discs)

        # 4. system-traits full contract payload (E04 consumer)
        st_resp = cli.run_lookup(self.catalog, board=BOARD_ID, fields="system-traits")
        self.assertEqual(st_resp["status"], "ok")
        self.assertLessEqual(cli._json_bytes(st_resp), cli.TARGETED_MAX_BYTES)
        st = st_resp["data"]
        expected_keys = {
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
        self.assertEqual(set(st.keys()), expected_keys)
        self.assertEqual(st["boot_soc"], "rk3576")
        self.assertEqual(st["boardfamily"], "rk35xx")
        self.assertTrue(st["identity_eeprom"]["present"])
        self.assertEqual(st["identity_eeprom"]["i2c_controller"], "2ac70000.i2c")
        self.assertEqual(st["identity_eeprom"]["address"], "0x57")
        self.assertEqual(st["identity_eeprom"]["board_code"], "rk35xx00A0")
        self.assertEqual(st["hw_id"]["method"], "saradc")
        self.assertIn("in_voltage2_raw", st["hw_id"]["channel_or_gpios"])
        self.assertTrue(st["boot_media_topology"]["spi_nor_present"])
        self.assertEqual(st["watchdog"]["topology"], "soc_internal")
        self.assertIsNone(st["watchdog"]["i2c_bus_and_addr"])
        self.assertFalse(st["power_and_suspend"]["default_allow_suspend"])
        self.assertTrue(st["dkms_requirements"]["install_headers_required"])
        self.assertIn("aic8800-sdio-dkms", st["dkms_requirements"]["packages"])

        # 5. Occupied vs onboard_controls separation (AD-12)
        occ_resp = cli.run_lookup(self.catalog, board=BOARD_ID, fields="occupied")
        self.assertEqual(occ_resp["status"], "ok")
        self.assertLessEqual(cli._json_bytes(occ_resp), cli.TARGETED_MAX_BYTES)
        occ_ids = {item["id"] for item in occ_resp["data"]["onboard_occupied"]}
        ctrl_ids = {c["id"] for c in occ_resp["data"]["onboard_controls"]}
        self.assertTrue({"occ-eeprom-at24c256", "occ-ioexp-pca9535", "occ-rtc-pcf8563", "occ-audio-es8311"}.issubset(occ_ids))
        self.assertTrue({"ctrl-led-rgb-b", "ctrl-key-boot", "ctrl-dip-sw4", "ctrl-fan-j9"}.issubset(ctrl_ids))
        self.assertTrue(occ_ids.isdisjoint(ctrl_ids))

    def test_inv5_not_applicable_sibling_isolation(self) -> None:
        # Both RK3576 sibling boards must be isolated and blocked from extrapolation
        for sibling in ("recomputer-rk3576-module-devkit", "recomputer-rk3576-industrial"):
            resp = cli.run_lookup(self.catalog, board=sibling, fields="summary")
            self.assertEqual(resp["status"], "not_found")
            self.assertEqual(resp["support_state"], "unverified")
            self.assertTrue(len(resp["block_actions"]) > 0)
            self.assertIn("not_applicable_isolation", resp["data"])
            self.assertEqual(resp["data"]["not_applicable_isolation"][0]["archived_board"], BOARD_ID)

        # Omitting --board for board-level query with siblings -> ambiguous_hard_block
        omitted = cli.run_lookup(self.catalog, soc=SOC_ID, fields="pins")
        self.assertEqual(omitted["status"], "ambiguous_hard_block")
        self.assertTrue(len(omitted["block_actions"]) > 0)
        self.assertTrue(len(omitted["ambiguous_candidates"]) >= 1)

        # Pure SoC summary succeeds and lists isolated siblings
        soc_only = cli.run_lookup(self.catalog, soc=SOC_ID, fields="summary")
        self.assertEqual(soc_only["status"], "ok")
        self.assertIn("recomputer-rk3576-module-devkit", soc_only["data"]["isolated_siblings"])
        self.assertIn("recomputer-rk3576-industrial", soc_only["data"]["isolated_siblings"])

    def test_e02_req_10_budgets_and_zero_validated_leakage(self) -> None:
        # Zero verified XMLs for RK3576 (INV-2)
        verified_dir = DATA_DIR / "verified"
        rk3576_verified = [
            p for p in (verified_dir.glob("*.xml") if verified_dir.is_dir() else [])
            if BOARD_ID in p.read_text(encoding="utf-8")
        ]
        self.assertEqual(rk3576_verified, [])

        # Zero validated rows in catalog support_matrix for RK3576
        rk3576_rows = [r for r in self.catalog["support_matrix"] if r["board"] == BOARD_ID]
        self.assertEqual(len(rk3576_rows), len(self.rev["connectors"]))
        self.assertTrue(all(r["support_state"] == "documented" for r in rk3576_rows))

        # Zero unshipped references/ pointers anywhere in catalog.json or lookup outputs
        catalog_doc = json.loads((SKILL_ROOT / "assets" / "catalog.json").read_text(encoding="utf-8"))
        self.assertNotIn("references/", json.dumps(_strip_validated_related_topics(self, catalog_doc)).lower())

        # Board-wide summary, pins, power, occupied, system-traits <= 40 KB (power <= 15 KB) with zero _budget_notice
        for fld in ("summary", "pins", "occupied", "system-traits", "power"):
            resp = cli.run_lookup(self.catalog, board=BOARD_ID, revision=REVISION, fields=fld)
            self.assertEqual(resp["status"], "ok")
            self.assertEqual(resp["support_state"], "documented")
            limit = cli.TARGETED_MAX_BYTES if fld == "power" else cli.SUMMARY_MAX_BYTES
            self.assertLessEqual(cli._json_bytes(resp), limit, f"fields={fld} exceeded {limit}")
            self.assertNotIn("_budget_notice", resp["data"], f"fields={fld} triggered budget notice")
            self.assertNotIn("references/", json.dumps(_strip_validated_related_topics(self, resp)).lower())
            self.assertTrue(len(resp["sources"]) > 0)

        # Connector-scoped --fields dt on j3-40pin & --fields all on non-40pin connectors <= 40 KB with zero _budget_notice
        for conn_id, fld in (("j3-40pin", "dt"), ("j3-40pin", "pins"), ("j10-csi0", "all"), ("j21-mpcie", "all")):
            c_resp = cli.run_lookup(self.catalog, board=BOARD_ID, revision=REVISION, connector=conn_id, fields=fld)
            self.assertEqual(c_resp["status"], "ok")
            self.assertLessEqual(cli._json_bytes(c_resp), cli.SUMMARY_MAX_BYTES, f"{conn_id} fields={fld}")
            self.assertNotIn("_budget_notice", c_resp["data"])

        # Full-header --fields all and unscoped board-wide --fields all preserve canonical shapes, compact without truncating protected fields
        conn_all = cli.run_lookup(
            self.catalog, board=BOARD_ID, revision=REVISION, connector="j3-40pin", fields="all"
        )
        self.assertEqual(conn_all["status"], "ok")
        self.assertIn("connectors", conn_all["data"]["summary"])
        self.assertIn("onboard_controls", conn_all["data"]["summary"])
        self.assertIsInstance(conn_all["data"]["dt"]["pinctrl_groups"], list)
        self.assertIn("dt_discrepancies", conn_all["data"]["dt"])
        self.assertIn("scope_note", conn_all["data"]["dt"]["image_dt_context"]["recomputer-rk3576-devkit-edge"])
        self.assertIsInstance(
            conn_all["data"]["dt"]["image_dt_context"]["recomputer-rk3576-devkit-vendor"]["kernel_configs"], list
        )
        self.assertTrue(
            all("pins_by_group" in c for c in conn_all["data"]["dt"]["mux_group_conflicts"])
        )

        # Unscoped board-wide --fields all preserves canonical shapes, compacts passes, emits _budget_notice without truncating protected fields
        board_all = cli.run_lookup(self.catalog, board=BOARD_ID, revision=REVISION, fields="all")
        self.assertEqual(board_all["status"], "ok")
        self.assertNotIn("references/", json.dumps(_strip_validated_related_topics(self, board_all)).lower())
        self.assertEqual(
            board_all["data"]["_compacted_fields"],
            ["non_requested_iomux_alts", "bus_hint", "dt_binding_notes", "connector_notes", "prerequisite_notes"],
        )
        self.assertIn("_budget_notice", board_all["data"])
        self.assertIn("connectors", board_all["data"]["summary"])
        self.assertIn("onboard_controls", board_all["data"]["summary"])
        self.assertIsInstance(board_all["data"]["dt"]["pinctrl_groups"], list)
        self.assertIn("dt_discrepancies", board_all["data"]["dt"])
        self.assertIn("scope_note", board_all["data"]["dt"]["image_dt_context"]["recomputer-rk3576-devkit-edge"])
        self.assertTrue(
            all("pins_by_group" in c for c in board_all["data"]["dt"]["mux_group_conflicts"])
        )
        self.assertTrue(
            all(
                isinstance(ic["kernel_configs"], list)
                for ic in board_all["data"]["dt"]["image_dt_context"].values()
            )
        )
        self.assertTrue(len(board_all["sources"]) > 0)
        self.assertTrue(len(board_all["data"]["pins"]["conflict_groups"]) >= 5)
        self.assertTrue(all("dt_label" in c for c in board_all["data"]["dt"]["controllers"]))

        for fld in ("system-traits", "occupied"):
            resp = cli.run_lookup(self.catalog, board=BOARD_ID, revision=REVISION, fields=fld)
            self.assertEqual(resp["status"], "ok")
            self.assertNotIn("references/", json.dumps(_strip_validated_related_topics(self, resp)).lower())

        for img_id in ("recomputer-rk3576-devkit-vendor", "recomputer-rk3576-devkit-edge"):
            resp = cli.run_lookup(self.catalog, board=BOARD_ID, revision=REVISION, image=img_id, fields="summary")
            self.assertEqual(resp["status"], "ok")
            self.assertNotIn("references/", json.dumps(_strip_validated_related_topics(self, resp)).lower())

        # Targeted queries <= 15 KB with zero _budget_notice
        for conn in self.rev["connectors"]:
            for iface in conn.get("interfaces", []):
                resp = cli.run_lookup(
                    self.catalog,
                    board=BOARD_ID,
                    revision=REVISION,
                    connector=conn["id"],
                    interface=iface,
                    fields="pins",
                )
                self.assertEqual(resp["status"], "ok")
                self.assertEqual(resp["support_state"], "documented")
                self.assertLessEqual(
                    cli._json_bytes(resp),
                    cli.TARGETED_MAX_BYTES,
                    f"Targeted lookup {conn['id']}/{iface} exceeded 15 KB",
                )
                self.assertNotIn("_budget_notice", resp["data"])

    def test_e02_req_09_ad13_live_probe_mmio_crosscheck(self) -> None:
        # 1. Sanitized probe sample passes probe-snapshot.schema.json and redacts UUIDs
        self.assertEqual(_core.validate_probe_snapshot(self.probe), [])
        raw_text = PROBE_SAMPLE.read_text(encoding="utf-8")
        self.assertIsNone(UUID_RE.search(raw_text), "Found unredacted UUID in sanitized probe sample")

        # 2. Verify live identity facts (space-separated vendor compatible!)
        self.assertEqual(self.probe["status"], "ok")
        self.assertEqual(
            self.probe["identity"]["compatible"]["value"],
            ["seeed,recomputer rk3576 devkit", "rockchip,rk3576"],
        )
        self.assertEqual(self.probe["os_and_image"]["kernel_release"]["value"], "6.1.172-vendor-rk35xx")
        self.assertEqual(self.probe["identity"]["eeprom_board_code"]["source"], "/sys/bus/nvmem/devices/4-00572/nvmem")

        # 3. Cross-compare EVERY physical MMIO node in live probe controller_nodes against rk3576.xml
        #    with exact per-controller ID <-> MMIO bindings (not unordered set membership)
        ctrl_by_id = {c["id"]: c["mmio"] for c in self.soc["controllers"]}
        soc_mmios: Set[str] = set(ctrl_by_id.values())
        cn = self.probe["controller_nodes"]

        observed_mmios: Set[str] = set()
        for entry in cn["i2c"]["value"]:
            observed_mmios.update(MMIO_NODE_RE.findall(entry["sysfs_path"]))
        for entry in cn["spi"]["value"]:
            observed_mmios.update(MMIO_NODE_RE.findall(entry["sysfs_path"]))
        for entry in cn["gpiochips"]["value"]:
            observed_mmios.update(MMIO_NODE_RE.findall(entry["sysfs_path"]))
        for entry in cn["tty"]["value"]:
            observed_mmios.update(MMIO_NODE_RE.findall(entry["device_path"]))
        for entry in cn["net"]["value"]:
            if entry.get("device_path"):
                observed_mmios.update(MMIO_NODE_RE.findall(entry["device_path"]))

        self.assertTrue(len(observed_mmios) >= 15, f"Expected >=15 live MMIO nodes, got {sorted(observed_mmios)}")
        missing_in_soc = sorted(observed_mmios - soc_mmios)
        self.assertEqual(
            missing_in_soc,
            [],
            f"Live probe MMIO anchors missing from rk3576.xml: {missing_in_soc}",
        )

        # Exact ID <-> MMIO bindings verified against live probe sysfs paths
        i2c_by_bus = {e["bus"]: e["sysfs_path"] for e in cn["i2c"]["value"]}
        spi_by_ctrl = {e["controller"]: e["sysfs_path"] for e in cn["spi"]["value"]}
        gpio_by_label = {e["label"]: e["sysfs_path"] for e in cn["gpiochips"]["value"]}
        tty_by_name = {e["tty"]: e["device_path"] for e in cn["tty"]["value"]}
        net_by_iface = {n["iface"]: n["device_path"] for n in cn["net"]["value"]}

        live_exact_bindings = [
            ("i2c1", i2c_by_bus["i2c-1"]),
            ("i2c4", i2c_by_bus["i2c-4"]),
            ("hdmi0", i2c_by_bus["i2c-10"]),
            ("dp0", i2c_by_bus["i2c-11"]),
            ("spi3", spi_by_ctrl["spi3"]),
            ("fspi0", spi_by_ctrl["spi5"]),
            ("gpio0", gpio_by_label["gpio0"]),
            ("gpio1", gpio_by_label["gpio1"]),
            ("gpio2", gpio_by_label["gpio2"]),
            ("gpio3", gpio_by_label["gpio3"]),
            ("gpio4", gpio_by_label["gpio4"]),
            ("uart4", tty_by_name["ttyS4"]),
            ("gmac0", net_by_iface["end0"]),
            ("gmac1", net_by_iface["end1"]),
            ("usb0", net_by_iface["usb0"]),
            ("sdio", net_by_iface["wlan0"]),
        ]
        for cid, live_path in live_exact_bindings:
            self.assertIn(
                ctrl_by_id[cid],
                live_path,
                f"Controller '{cid}' mmio='{ctrl_by_id[cid]}' does not match live path '{live_path}'",
            )

        # Explicitly guard uart0 / uart1 MMIO base addresses (U-Boot DEBUG_UART_BASE & mainline DTS)
        self.assertEqual(ctrl_by_id["uart0"], "2ad40000.serial")
        self.assertEqual(ctrl_by_id["uart1"], "27310000.serial")

        # 4. Verify live PCA9535 gpiochip6 (4-0021, 16 lines on 2ac70000.i2c) matches board.xml & pins.xml
        pca_chips = [g for g in cn["gpiochips"]["value"] if g.get("label") == "4-0021"]
        self.assertEqual(len(pca_chips), 1)
        self.assertEqual(pca_chips[0]["ngpio"], 16)
        self.assertIn("2ac70000.i2c", pca_chips[0]["sysfs_path"])

        occ_pca = [item for item in self.board["onboard_occupied"] if item["id"] == "occ-ioexp-pca9535"]
        self.assertEqual(len(occ_pca), 1)
        self.assertEqual(occ_pca[0]["controller_ref"], "i2c4")
        self.assertEqual(occ_pca[0]["address"], "0x21")
        self.assertEqual(ctrl_by_id["i2c4"], "2ac70000.i2c")

        # 5. Verify live netdev GMAC0/GMAC1 & USB0 MMIO anchors map cleanly to pins.xml connectors
        conn_by_id = {c["id"]: c for c in self.rev["connectors"]}
        self.assertIn(ctrl_by_id[conn_by_id["j13-gbe0"]["port_spec"]["controller_ref"]], net_by_iface["end0"])
        self.assertIn(ctrl_by_id[conn_by_id["j13-gbe1"]["port_spec"]["controller_ref"]], net_by_iface["end1"])
        self.assertIn(ctrl_by_id[conn_by_id["j17-usbc-otg"]["port_spec"]["controller_ref"]], net_by_iface["usb0"])

    def test_cli_subprocess_lookup_under_isolated_stdlib_python(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                str(SCRIPTS_DIR / "cli.py"),
                "lookup",
                "--board",
                BOARD_ID,
                "--revision",
                REVISION,
                "--fields",
                "system-traits",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["support_state"], "documented")
        self.assertEqual(payload["data"]["boot_soc"], "rk3576")

    def test_e02_req_18_18a_18b_dt_kconfig_backfill_and_live_probe(self) -> None:
        # 1. Live probe sample includes observed dt_symbols_present and user_overlays_installed
        dt_drv = self.probe["devicetree_and_drivers"]
        self.assertTrue(dt_drv["dt_symbols_present"]["value"])
        self.assertEqual(dt_drv["dt_symbols_present"]["state"], "observed")
        self.assertEqual(dt_drv["user_overlays_installed"]["value"], [])
        self.assertEqual(dt_drv["user_overlays_installed"]["state"], "not_present")

        # 2. All RK3576 controllers have dt_label, uart0 has dt_label_edge=&uart0, and all non-gpio pad alts have mux_group + dt_pinctrl
        for ctrl in self.soc["controllers"]:
            self.assertTrue(ctrl.get("dt_label"), f"Controller {ctrl['id']} missing dt_label")
        ctrl_by_id = {c["id"]: c for c in self.soc["controllers"]}
        self.assertEqual(ctrl_by_id["uart0"]["dt_label"], "&fiq_debugger")
        self.assertEqual(ctrl_by_id["uart0"]["dt_label_edge"], "&uart0")
        self.assertEqual(ctrl_by_id["pwm0-ch0"]["dt_label"], "&pwm0_2ch_0")
        self.assertEqual(ctrl_by_id["sai0"]["dt_label"], "&sai0")

        for pad in self.soc["pads"]:
            for alt in pad["alts"]:
                if alt.get("interface") == "gpio":
                    continue
                self.assertTrue(alt.get("mux_group"), f"Pad {pad['name']} alt {alt['fn']} missing mux_group")
                self.assertTrue(alt.get("dt_pinctrl"), f"Pad {pad['name']} alt {alt['fn']} missing dt_pinctrl")

        # 3. Both vendor and edge images link kernel_profiles (35..60 merged kernel_configs); edge marks uncalibrated status
        vendor_img = self.board["images"]["recomputer-rk3576-devkit-vendor"]
        edge_img = self.board["images"]["recomputer-rk3576-devkit-edge"]
        self.assertEqual(vendor_img["kernel_profile_ref"], "rk35xx-vendor")
        self.assertEqual(edge_img["kernel_profile_ref"], "rockchip64-edge")
        self.assertEqual(vendor_img["dt_overlay_contract"]["root_compatible"], "seeed,recomputer rk3576 devkit")
        self.assertEqual(vendor_img["dt_overlay_contract"]["boot_overlay_delivery"], "bootscr_extlinux")
        self.assertEqual(vendor_img["dt_overlay_contract"]["builtin_env_key"], "overlays")
        self.assertEqual(len(vendor_img["dt_overlay_contract"]["available_overlays"]), 13)
        self.assertTrue(35 <= len(vendor_img["kernel_configs"]) <= 60)
        self.assertEqual(edge_img["dt_overlay_contract"]["root_compatible"], "seeed,recomputer-rk3576-devkit")
        self.assertTrue(35 <= len(edge_img["kernel_configs"]) <= 60)
        self.assertIn("not live-calibrated", edge_img["scope"]["note"])

        # 4. --fields dt budgets: per-connector <= 40 KB, per-connector+interface <= 15 KB, --fields power <= 15 KB
        pwr_board = cli.run_lookup(self.catalog, board=BOARD_ID, fields="power")
        self.assertLessEqual(cli._json_bytes(pwr_board), cli.TARGETED_MAX_BYTES)
        self.assertNotIn("_budget_notice", pwr_board["data"])
        for conn in self.rev["connectors"]:
            dt_c = cli.run_lookup(self.catalog, board=BOARD_ID, revision=REVISION, connector=conn["id"], fields="dt")
            self.assertLessEqual(cli._json_bytes(dt_c), cli.SUMMARY_MAX_BYTES)
            self.assertNotIn("_budget_notice", dt_c["data"])
            for iface in conn.get("interfaces", []):
                dt_ci = cli.run_lookup(
                    self.catalog, board=BOARD_ID, revision=REVISION, connector=conn["id"], interface=iface, fields="dt"
                )
                self.assertLessEqual(cli._json_bytes(dt_ci), cli.TARGETED_MAX_BYTES)
                self.assertNotIn("_budget_notice", dt_ci["data"])

    def test_e02_req_19_isolated_references_blackbox_cross_interface(self) -> None:
        """Copy skills/seeed-rk-peripherals/ alone (no /references/) and verify all 4 tiers."""
        with tempfile.TemporaryDirectory() as td:
            isolated_skill = Path(td) / "seeed-rk-peripherals"
            shutil.copytree(SKILL_ROOT, isolated_skill)
            isolated_cli = isolated_skill / "scripts" / "cli.py"

            # Verify socs/rk3576.xml element text & attributes have zero board/silkscreen/dtbo leaks
            import xml.etree.ElementTree as ET
            soc_root = ET.parse(isolated_skill / "assets/data/socs/rk3576.xml").getroot()
            for el in soc_root.iter():
                blob = " ".join([el.text or "", *el.attrib.values()]).lower()
                self.assertNotIn("recomputer-", blob)
                self.assertNotIn(".dtbo", blob)

            def _run(args: list[str]) -> dict:
                proc = subprocess.run(
                    [sys.executable, "-I", "-S", str(isolated_cli), "lookup", *args],
                    cwd=td,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                obj = json.loads(proc.stdout)
                self.assertNotIn(
                    "references/",
                    json.dumps(_strip_validated_related_topics(self, obj, isolated_skill)).lower(),
                )
                self.assertEqual(obj["status"], "ok")
                self.assertEqual(obj["support_state"], "documented")
                self.assertNotIn("_budget_notice", obj["data"])
                return obj

            # Tier 1: 40-pin J3 (I2S + SPI3/TXS0108E + CAN + PWM/Fan + UART cross-branch)
            i2s_pins = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j3-40pin", "--interface", "i2s", "--fields", "pins"])
            self.assertLessEqual(cli._json_bytes(i2s_pins), cli.TARGETED_MAX_BYTES)
            i2s_pin_nums = {p["number"] for p in i2s_pins["data"]["connectors"][0]["header_pins"]}
            self.assertTrue({15, 18, 22, 26, 35, 37}.issubset(i2s_pin_nums))
            self.assertTrue(any(p["id"] == "vsys-3v3-exp" for p in i2s_pins["data"]["prerequisite_summary"]))

            i2s_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j3-40pin", "--interface", "i2s", "--fields", "dt"])
            self.assertLessEqual(cli._json_bytes(i2s_dt), cli.TARGETED_MAX_BYTES)
            sai0 = next(c for c in i2s_dt["data"]["controllers"] if c["id"] == "sai0")
            self.assertEqual(sai0["dt_label"], "&sai0")
            self.assertIn("rockchip,sai-tx-route", sai0["dt_binding_notes"])
            self.assertIn("CLK_SAI0_MCLKOUT_TO_IO", sai0["dt_binding_notes"])
            sai0_groups = {g["mux_group"]: g["dt_pinctrl_phandles"] for g in i2s_dt["data"]["pinctrl_groups"] if g["controller_ref"] == "sai0"}
            self.assertTrue({"&sai0m1_lrck", "&sai0m1_sclk", "&sai0m1_sdo0", "&sai0m1_mclk"}.issubset(set(sai0_groups["m1"])))
            self.assertTrue(any(c["controller_ref"] == "sai0" and c["mux_groups"] == ["m0", "m1"] for c in i2s_dt["data"]["mux_group_conflicts"]))
            vendor_kcfg = {k["name"]: k["state"] for k in i2s_dt["data"]["image_dt_context"]["recomputer-rk3576-devkit-vendor"]["kernel_configs"]}
            edge_kcfg = {k["name"]: k["state"] for k in i2s_dt["data"]["image_dt_context"]["recomputer-rk3576-devkit-edge"]["kernel_configs"]}
            self.assertEqual(vendor_kcfg["CONFIG_SND_SIMPLE_CARD"], "y")
            self.assertEqual(vendor_kcfg["CONFIG_SND_SOC_SPDIF"], "y")
            self.assertEqual(edge_kcfg["CONFIG_SND_SIMPLE_CARD"], "m")
            self.assertEqual(edge_kcfg["CONFIG_SND_SOC_SPDIF"], "m")

            spi_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j3-40pin", "--interface", "spi", "--fields", "dt"])
            self.assertLessEqual(cli._json_bytes(spi_dt), cli.TARGETED_MAX_BYTES)
            spi3 = next(c for c in spi_dt["data"]["controllers"] if c["id"] == "spi3")
            self.assertEqual(spi3["dt_label"], "&spi3")
            self.assertIn("spi3m1_pins", spi3["dt_binding_notes"])
            self.assertTrue(any(c["controller_ref"] == "spi3" and {"m0", "m1"}.issubset(set(c["mux_groups"])) for c in spi_dt["data"]["mux_group_conflicts"]))
            spi_prereqs = [p["id"] for p in spi_dt["data"]["board_resources"]["prerequisites"]]
            self.assertTrue(spi_prereqs.index("vsys-3v3-exp") < spi_prereqs.index("bridge-txs0108e-u22"))

            can_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j3-40pin", "--interface", "can", "--fields", "dt"])
            self.assertLessEqual(cli._json_bytes(can_dt), cli.TARGETED_MAX_BYTES)
            can_ctrls = {c["id"]: c["dt_label"] for c in can_dt["data"]["controllers"]}
            self.assertEqual(can_ctrls["can0"], "&can0")
            self.assertEqual(can_ctrls["can1"], "&can1")
            self.assertEqual(
                {k["name"]: k["state"] for k in can_dt["data"]["image_dt_context"]["recomputer-rk3576-devkit-vendor"]["kernel_configs"]}["CONFIG_CAN_ROCKCHIP"],
                "m",
            )
            self.assertEqual(
                {k["name"]: k["state"] for k in can_dt["data"]["image_dt_context"]["recomputer-rk3576-devkit-edge"]["kernel_configs"]}["CONFIG_CAN_ROCKCHIP_CANFD"],
                "m",
            )

            pwm_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j3-40pin", "--interface", "pwm", "--fields", "dt"])
            self.assertLessEqual(cli._json_bytes(pwm_dt), cli.TARGETED_MAX_BYTES)
            pwm_ctrls = {c["id"]: c["dt_label"] for c in pwm_dt["data"]["controllers"]}
            self.assertEqual(pwm_ctrls["pwm0-ch0"], "&pwm0_2ch_0")
            self.assertEqual(pwm_ctrls["pwm2-ch6"], "&pwm2_8ch_6")
            self.assertTrue(any(c["controller_ref"] == "pwm2-ch6" and c["mux_groups"] == ["m0", "m3"] for c in pwm_dt["data"]["mux_group_conflicts"]))

            fan_pins = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j9-fan", "--interface", "fan", "--fields", "pins"])
            self.assertEqual(len(fan_pins["data"]["connectors"][0]["header_pins"]), 4)
            uart_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j3-40pin", "--interface", "uart", "--fields", "dt"])
            self.assertLessEqual(cli._json_bytes(uart_dt), cli.TARGETED_MAX_BYTES)
            uart0 = next(c for c in uart_dt["data"]["controllers"] if c["id"] == "uart0")
            self.assertEqual(uart0["dt_label"], "&fiq_debugger")
            self.assertEqual(uart0["dt_label_edge"], "&uart0")

            # Tier 2: Multimedia / FPC (J10 CSI0, J6 CSI1, J7 DSI, J12 HDMI TX + VOP2 VP slot allocations)
            csi0_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j10-csi0", "--fields", "dt"])
            self.assertIn("csi0-dphy0-pipeline", [p["id"] for p in csi0_dt["data"]["pipelines"]])
            self.assertEqual(csi0_dt["data"]["mux_group_conflicts"], [])
            csi0_pr = [p["id"] for p in csi0_dt["data"]["board_resources"]["prerequisites"]]
            self.assertTrue(csi0_pr.index("occ-ioexp-pca9535") < csi0_pr.index("cam0-pwr"))
            self.assertIn("clk-cam0-24m", csi0_pr)
            self.assertTrue(any(c["id"] == "i2c4" for c in csi0_dt["data"]["controllers"]))
            csi0_ovs = {o["short_name"] for o in csi0_dt["data"]["image_dt_context"]["recomputer-rk3576-devkit-vendor"]["dt_overlay_contract"]["available_overlays"]}
            self.assertTrue({"cam0-rpi-v2", "cam0-rpi-v3"}.issubset(csi0_ovs))

            csi1_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j6-csi1", "--fields", "dt"])
            self.assertEqual(csi1_dt["data"]["mux_group_conflicts"], [])

            dsi_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j7-dsi", "--fields", "dt"])
            self.assertIn("dsi0-vop2-pipeline", [p["id"] for p in dsi_dt["data"]["pipelines"]])
            self.assertEqual(dsi_dt["data"]["mux_group_conflicts"], [])
            self.assertTrue(any(s["slot"] == "vp2" and s["status"] == "shared" for s in dsi_dt["data"]["slot_allocations"]))

            hdmi_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j12-hdmi-tx", "--fields", "dt"])
            self.assertIn("hdmi0-vop2-pipeline", [p["id"] for p in hdmi_dt["data"]["pipelines"]])
            self.assertIn("sai6", [c["id"] for c in hdmi_dt["data"]["controllers"]])
            self.assertTrue(any(s["slot"] == "vp0" and s["owner_connector_ref"] == "j12-hdmi-tx" for s in hdmi_dt["data"]["slot_allocations"]))

            # Tier 3: High-speed & Connectivity (GMAC0/1, USB3 hub, Mini-PCIe SW4/TCA9801, USB-C PD/DP, M.2 NVMe)
            gbe0_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j13-gbe0", "--fields", "dt"])
            self.assertIn("gmac0-rgmii-pipeline", [p["id"] for p in gbe0_dt["data"]["pipelines"]])
            self.assertIn("occ-gmac0-phy", [p["id"] for p in gbe0_dt["data"]["board_resources"]["prerequisites"]])

            usb3_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j16-usb3-stack", "--fields", "dt"])
            usb3_pr = [p["id"] for p in usb3_dt["data"]["board_resources"]["prerequisites"]]
            self.assertTrue(usb3_pr.index("vsys-3v3-exp") < usb3_pr.index("occ-ioexp-pca9535") < usb3_pr.index("vcc5v0-usb30-host") < usb3_pr.index("bridge-usb-hub-gl852g"))
            self.assertTrue(any(s["slot"] == "combphy1_psu" for s in usb3_dt["data"]["slot_allocations"]))

            mpcie_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j21-mpcie", "--fields", "dt"])
            mpcie_pr = [p["id"] for p in mpcie_dt["data"]["board_resources"]["prerequisites"]]
            self.assertTrue(mpcie_pr.index("ctrl-dip-sw4") < mpcie_pr.index("bridge-tca9801"))
            self.assertTrue({"usb1", "spi3", "i2c4"}.issubset({c["id"] for c in mpcie_dt["data"]["controllers"]}))

            usbc_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j17-usbc-otg", "--fields", "dt"])
            self.assertTrue({"usb0", "dp0", "spdif-tx3"}.issubset({c["id"] for c in usbc_dt["data"]["controllers"]}))
            self.assertIn("occ-usbc-pd-aw35615", [p["id"] for p in usbc_dt["data"]["board_resources"]["prerequisites"]])

            nvme_dt = _run(["--board", BOARD_ID, "--revision", REVISION, "--connector", "j20-m2-nvme", "--fields", "dt"])
            self.assertIn("pcie0-combphy0-pipeline", [p["id"] for p in nvme_dt["data"]["pipelines"]])
            self.assertTrue(any(s["slot"] == "combphy0_ps" for s in nvme_dt["data"]["slot_allocations"]))

            # Tier 4: Power/DVFS + Occupied bridges (AD-11 compliant, <= 15 KB)
            pwr_res = _run(["--board", BOARD_ID, "--fields", "power"])
            self.assertLessEqual(cli._json_bytes(pwr_res), cli.TARGETED_MAX_BYTES)
            dvfs_ids = {r["id"] for r in pwr_res["data"]["dvfs_rails"]}
            sw_ids = {r["id"] for r in pwr_res["data"]["switched_peripheral_rails"]}
            self.assertTrue({"vdd-cpu-big-s0", "vdd-cpu-lit-s0", "vdd-gpu-s0", "vdd-npu-s0", "vdd-ddr-s0"}.issubset(dvfs_ids))
            self.assertTrue({"vsys-3v3-exp", "vcc3v3-pcie", "vcc3v3-sd-s0", "vcc5v0-otg", "cam0-pwr"}.issubset(sw_ids))
            occ_res = _run(["--board", BOARD_ID, "--fields", "occupied"])
            self.assertIn("bridge-sdio-pwrseq", [b["id"] for b in occ_res["data"]["board_bridges"]])


if __name__ == "__main__":
    unittest.main()
