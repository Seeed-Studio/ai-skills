#!/usr/bin/env python3
"""Comprehensive S1 test suite: closed schemas 2.0.0, pure-stdlib validator, AST isolation,
schematic.xsd invariants, and SoC & board extractors (python3 -I -S clean).
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = TESTS_DIR.parent
TOOLS_DIR = SKILL_ROOT / "scripts" / "tools"
SCHEMAS_DIR = SKILL_ROOT / "assets" / "schemas"
DATA_DIR = SKILL_ROOT / "assets" / "data"
REPO_ROOT = SKILL_ROOT.parents[1]
UPSTREAM_DIR = REPO_ROOT / "references"

if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import extract_board  # noqa: E402
import extract_soc  # noqa: E402
import schema  # noqa: E402


class TestSchemaClosedWorld(unittest.TestCase):
    """Closed XSD 1.0 & JSON Schema 2020-12 subset checks + cross-file invariants."""

    def test_validate_all_passes_under_isolated_stdlib(self) -> None:
        errors = schema.validate_all(SCHEMAS_DIR, DATA_DIR)
        self.assertEqual(errors, [])

    def test_load_xsd_enums_exposes_closed_sets(self) -> None:
        enums = schema.load_xsd_enums(SCHEMAS_DIR)
        self.assertIn("InterfaceType", enums)
        self.assertEqual(len(enums["InterfaceType"]), 28)
        self.assertEqual(enums["BranchNameType"], ("vendor", "edge"))
        self.assertEqual(enums["CadFormatType"], ("cadence", "kicad"))
        self.assertEqual(
            enums["TraceHopKindType"],
            ("level_shifter", "bus_buffer", "isolator", "series_passive", "diode", "io_expander", "other"),
        )
        self.assertIn("open_drain_nmos", enums["IsolatorKindType"])
        self.assertIn("seeed-rk-peripherals", enums["SkillNameType"])

    def test_negative_closed_world_xml_mutations(self) -> None:
        board_xsd = schema.compile_xsd(SCHEMAS_DIR / "board.xsd")
        soc_xsd = schema.compile_xsd(SCHEMAS_DIR / "soc.xsd")
        sch_xsd = schema.compile_xsd(SCHEMAS_DIR / "schematic.xsd")
        board_xml = (DATA_DIR / "generated" / "boards" / "recomputer-rk3576-devkit" / "v1.0.board.xml").read_text(
            encoding="utf-8"
        )
        soc_xml = (DATA_DIR / "generated" / "socs" / "rk3576.soc.xml").read_text(encoding="utf-8")
        sch_xml = (DATA_DIR / "inputs" / "schematics" / "recomputer-rk3576-devkit-v1.0.sch.xml").read_text(
            encoding="utf-8"
        )

        # 1. Undeclared attribute on <pin>
        bad_attr = board_xml.replace('number="1" name=', 'number="1" unknown_attr="x" name=', 1)
        self.assertTrue(
            any("undeclared attribute '@unknown_attr'" in e for e in board_xsd.validate_xml_bytes(bad_attr.encode(), "bad_attr.xml"))
        )

        # 2. Undeclared element inside <soc>
        bad_elem = soc_xml.replace("<controllers>", "<rogue_elem/>\n  <controllers>", 1)
        self.assertTrue(
            any("rogue_elem" in e for e in soc_xsd.validate_xml_bytes(bad_elem.encode(), "bad_elem.xml"))
        )

        # 3. Wrong schema_version
        bad_ver = board_xml.replace('schema_version="2.0.0"', 'schema_version="1.2.2"', 1)
        self.assertTrue(board_xsd.validate_xml_bytes(bad_ver.encode(), "bad_ver.xml"))

        # 4. Undeclared attribute & bad hop ordering in schematic.xsd
        bad_sch_attr = sch_xml.replace('cad_format="cadence"', 'cad_format="cadence" rogue="1"', 1)
        self.assertTrue(
            any("undeclared attribute '@rogue'" in e for e in sch_xsd.validate_xml_bytes(bad_sch_attr.encode(), "bad_sch.xml"))
        )
        bad_hop_order = sch_xml.replace('<hop order="1"', '<hop order="9"', 1)
        self.assertTrue(
            any("non-contiguous trace_chain hop ordering" in e for e in sch_xsd.validate_xml_bytes(bad_hop_order.encode(), "bad_hop.xml"))
        )

    def test_negative_cross_file_dangling_and_structural_refs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_data = Path(td) / "data"
            shutil.copytree(DATA_DIR, tmp_data)
            bpath = tmp_data / "generated" / "boards" / "recomputer-rk3576-devkit" / "v1.0.board.xml"
            orig = bpath.read_text(encoding="utf-8")

            # A. Dangling soc_pad on a pin
            soc_path = tmp_data / "generated" / "socs" / "rk3576.soc.xml"
            soc_orig = soc_path.read_text(encoding="utf-8")
            soc_path.write_text(soc_orig.replace('<pad name="GPIO3_B0"', '<pad name="GPIO3_B9_NO"', 1), encoding="utf-8")
            errs = schema.check_cross_file_refs(tmp_data)
            self.assertTrue(any("pin/@soc_pad" in e for e in errs), f"Expected dangling soc_pad error, got: {errs}")
            soc_path.write_text(soc_orig, encoding="utf-8")

            # B. Non-expander occ item passed as expander_ref (dead-exp_ids regression guard)
            bpath.write_text(orig.replace('expander_ref="occ-ioexp-pca9535"', 'expander_ref="occ-eeprom-at24c256"', 1), encoding="utf-8")
            errs = schema.check_cross_file_refs(tmp_data)
            self.assertTrue(any("expander_ref" in e and "occ-eeprom-at24c256" in e for e in errs), f"Expected non-expander error, got: {errs}")

            # C. Non-contiguous pin numbering (1, 99, 3, 4) -> rejected by XsdValidator/validate_all
            bpath.write_text(orig.replace('<pin number="2" name="FAN_TACH_CON"', '<pin number="99" name="FAN_TACH_CON"', 1), encoding="utf-8")
            errs = schema.validate_all(SCHEMAS_DIR, tmp_data)
            self.assertTrue(any("non-contiguous" in e for e in errs), f"Expected non-contiguous error, got: {errs}")

            # D. Duplicate sibling id -> rejected by XsdValidator/validate_all
            bpath.write_text(orig.replace('id="j9-fan"', 'id="j3-40pin"', 1), encoding="utf-8")
            errs = schema.validate_all(SCHEMAS_DIR, tmp_data)
            self.assertTrue(any("duplicate sibling id 'j3-40pin'" in e for e in errs), f"Expected duplicate id error, got: {errs}")

            # E. Duplicate branch name="vendor" -> rejected by XsdValidator/validate_all
            bpath.write_text(orig.replace('<branch name="edge" kernel_series=', '<branch name="vendor" kernel_series=', 1), encoding="utf-8")
            errs = schema.validate_all(SCHEMAS_DIR, tmp_data)
            self.assertTrue(any('duplicate <branch name="vendor">' in e for e in errs), f"Expected duplicate branch error, got: {errs}")

            # F. Five dangling ref invariants: owner_target_ref, pipeline_ref_item/@ref, controller_item/@ref, fpc_meta/@i2c_controller_ref, fpc_meta/@clock_ref
            for target_attr, replacement, label in [
                ('owner_target_ref="j20-m2-nvme"', 'owner_target_ref="no-such-target"', "owner_target_ref"),
                ('<pipeline_ref_item ref="csi0-dphy0-pipeline"', '<pipeline_ref_item ref="no-such-pipe"', "pipeline_ref_item/@ref"),
                ('<controller_item ref="i2c3"', '<controller_item ref="no-such-ctrl"', "controller_item/@ref"),
                ('i2c_controller_ref="i2c4"', 'i2c_controller_ref="no-such-i2c"', "i2c_controller_ref"),
                ('clock_ref="clk-cam-24m"', 'clock_ref="no-such-clock"', "clock_ref"),
            ]:
                bpath.write_text(orig.replace(target_attr, replacement, 1), encoding="utf-8")
                errs = schema.check_cross_file_refs(tmp_data)
                self.assertTrue(any(label in e for e in errs), f"Expected dangling {label}, got: {errs}")

    def test_schematic_xsd_cross_file_negative_cases(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_data = Path(td) / "data"
            shutil.copytree(DATA_DIR, tmp_data)
            sch_path = tmp_data / "inputs" / "schematics" / "recomputer-rk3576-devkit-v1.0.sch.xml"
            orig = sch_path.read_text(encoding="utf-8")

            # 1. Missing extract_pins="true" connector in sch.xml
            missing_conn = re.sub(r'<connector id="j9-fan".*?</connector>', "", orig, flags=re.S)
            sch_path.write_text(missing_conn, encoding="utf-8")
            errs = schema.check_cross_file_refs(tmp_data)
            self.assertTrue(any("missing extract_pins='true' connector 'j9-fan'" in e for e in errs), errs)

            # 2. Non-contiguous pins / refdes mismatch in sch.xml
            bad_refdes = orig.replace('<connector id="j9-fan" refdes="J9"', '<connector id="j9-fan" refdes="J99"', 1)
            sch_path.write_text(bad_refdes, encoding="utf-8")
            errs = schema.check_cross_file_refs(tmp_data)
            self.assertTrue(any("@refdes" in e and "j9-fan" in e for e in errs), errs)

            bad_pins = orig.replace('<pin number="2" name="FAN_TACH_CON"', '<pin number="99" name="FAN_TACH_CON"', 1)
            sch_path.write_text(bad_pins, encoding="utf-8")
            errs = schema.validate_all(SCHEMAS_DIR, tmp_data)
            self.assertTrue(any("non-contiguous pin numbering" in e for e in errs), errs)

            # 3. Missing SoC power_domain in <io_domains>
            missing_dom = re.sub(r'<domain name="VCCIO1_VCC"[^>]*/>', "", orig)
            missing_dom = re.sub(r'<domain name="VCCIO1_VCC".*?</domain>', "", missing_dom, flags=re.S)
            sch_path.write_text(missing_dom, encoding="utf-8")
            errs = schema.check_cross_file_refs(tmp_data)
            self.assertTrue(any("missing SoC power_domain" in e and "VCCIO1_VCC" in e for e in errs), errs)

            # 4. Dangling soc_pad (syntactically valid absent pad) and non-expander expander_ref in sch.xml
            bad_pad = orig.replace('soc_pad="GPIO3_C7"', 'soc_pad="GPIO4_D7"', 1)
            sch_path.write_text(bad_pad, encoding="utf-8")
            errs = schema.check_cross_file_refs(tmp_data)
            self.assertTrue(any("schematic pin/@soc_pad" in e and "GPIO4_D7" in e for e in errs), errs)

            bad_exp = orig.replace('expander_ref="occ-ioexp-pca9535"', 'expander_ref="occ-eeprom-at24c256"', 1)
            sch_path.write_text(bad_exp, encoding="utf-8")
            errs = schema.check_cross_file_refs(tmp_data)
            self.assertTrue(any("schematic pin/@expander_ref" in e and "occ-eeprom-at24c256" in e for e in errs), errs)

            # 4b. Recipe schematic_input/@path pointing to wrong schematic file
            rec_p = tmp_data / "inputs" / "recipes" / "recomputer-rk3576-devkit.recipe.xml"
            rec_orig = rec_p.read_text(encoding="utf-8")
            rec_p.write_text(
                rec_orig.replace("recomputer-rk3576-devkit-v1.0.sch.xml", "recomputer-rk3588-devkit-v1.11.sch.xml", 1),
                encoding="utf-8",
            )
            errs = schema.check_cross_file_refs(tmp_data)
            self.assertTrue(any("schematic_input/@path" in e for e in errs), errs)
            rec_p.write_text(rec_orig, encoding="utf-8")

            # 5. Illegal hop/@part_ref and mismatched <pin_pairs>
            bad_hop_part = orig.replace('part_ref="txs0108e"', 'part_ref="no-such-shifter"', 1)
            sch_path.write_text(bad_hop_part, encoding="utf-8")
            errs = schema.check_cross_file_refs(tmp_data)
            self.assertTrue(any("hop/@part_ref" in e and "no-such-shifter" in e for e in errs), errs)

            bad_pair = orig.replace('in_pin="B1" out_pin="A1"', 'in_pin="B1" out_pin="A8"', 1)
            sch_path.write_text(bad_pair, encoding="utf-8")
            errs = schema.check_cross_file_refs(tmp_data)
            self.assertTrue(any("<pin_pairs>" in e for e in errs), errs)

            # 6. Differential/other pin carrying voltage_mv without shifter/buffer/diode hop
            bad_other_mv = re.sub(
                r'(<pin number="\d+" name="[^"]+" net="[^"]+" default_state="connected" endpoint_kind="other")',
                r'\1 voltage_mv="3300"',
                orig,
                count=1,
            )
            sch_path.write_text(bad_other_mv, encoding="utf-8")
            errs = schema.check_cross_file_refs(tmp_data)
            self.assertTrue(any("endpoint_kind='other' must omit @voltage_mv" in e for e in errs), errs)

    def test_forbidden_schema_keywords_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad_xsd = Path(td) / "bad.xsd"
            bad_xsd.write_text(
                '<?xml version="1.0"?><xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema">'
                '<xs:element name="root"><xs:complexType><xs:sequence><xs:any/></xs:sequence></xs:complexType></xs:element></xs:schema>',
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                schema.compile_xsd(bad_xsd)

            bad_json = Path(td) / "bad.schema.json"
            bad_json.write_text(json.dumps({"oneOf": [{"type": "string"}]}), encoding="utf-8")
            with self.assertRaises(ValueError):
                schema.compile_json_schema(bad_json)

    def test_json_schemas_enforce_closed_world_and_topic_if_then(self) -> None:
        probe_v = schema.compile_json_schema(SCHEMAS_DIR / "probe-snapshot.schema.json")
        probe_sample = DATA_DIR / "samples" / "recomputer-rk3576-devkit-v1.0-vendor-probe.json"
        self.assertEqual(probe_v.validate_file(probe_sample), [])
        bad_probe = json.loads(probe_sample.read_text(encoding="utf-8"))
        bad_probe["extra_undeclared_key"] = True
        self.assertTrue(any("additionalProperties=false" in e for e in probe_v.validate(bad_probe, "bad_probe")))

        tf_v = schema.compile_json_schema(SCHEMAS_DIR / "topic-frontmatter.schema.json")
        base_tf = {
            "schema_version": "2.0.0",
            "topic_id": "serial-and-field-buses",
            "skill": "seeed-rk-peripherals",
            "title": "Serial and Field Buses",
            "covers_journeys": ["J1"],
            "peripheral_queries": ["i2c", "spi", "uart"],
            "decision_axes": ["voltage_mv", "bus_allocation"],
            "interfaces": ["i2c", "spi", "uart"],
        }
        self.assertEqual(tf_v.validate(base_tf, "ok_periph"), [])
        sys_tf = {
            "schema_version": "2.0.0",
            "topic_id": "boot-media-recovery",
            "skill": "seeed-rk-system",
            "title": "Boot Media and Recovery",
            "covers_journeys": ["J5"],
            "peripheral_queries": ["spi-nor", "eeprom"],
            "decision_axes": ["boot_order"],
            "entry_materials": ["source_tree", "image_artifact", "live_device"],
        }
        self.assertEqual(tf_v.validate(sys_tf, "ok_sys"), [])

        no_skill = dict(base_tf)
        del no_skill["skill"]
        errs_no_skill = tf_v.validate(no_skill, "bad_no_skill")
        self.assertTrue(any("missing required key 'skill'" in e for e in errs_no_skill), f"Got: {errs_no_skill}")

        bad_sys = dict(sys_tf, interfaces=["i2c"])
        self.assertTrue(tf_v.validate(bad_sys, "bad_sys_iface"))


class TestDirectionAIsolationAndUpstream(unittest.TestCase):
    """AST zero-coupling gate & pure-stdlib upstream existence/SHA-256 drift checks."""

    def test_cross_skill_ast_isolation_gate(self) -> None:
        self.assertEqual(schema.check_cross_skill_isolation(SKILL_ROOT), [])

        ext_pkg = "-".join(["schematic", "analyzer"])
        ext_cli = "-".join(["schematic", "cli.py"])
        ext_pdf = "_".join(["pdf", "tools.py"])
        tp_mod = "ya" + "ml"
        with tempfile.TemporaryDirectory() as td:
            fake_root = Path(td) / "pkg"
            for sub in ("scripts", "scripts/tools", "tests"):
                (fake_root / sub).mkdir(parents=True)
            bad_py = fake_root / "scripts" / "tools" / "bad_mod.py"
            bad_py.write_text(
                "\n".join(
                    [
                        "import importlib",
                        "import importlib.util",
                        "import os",
                        "import subprocess",
                        "import sys",
                        f"import {tp_mod}",
                        "from pathlib import Path",
                        f'EXT_DIR = "/tmp/{ext_pkg}/scripts"',
                        "sys.path.insert(0, EXT_DIR)",
                        'sys.path.append("/tmp/site-packages")',
                        'OTHER = Path(__file__).resolve().parents[3] / "other-pkg" / "scripts"',
                        "sys.path.insert(0, str(OTHER))",
                        'os.environ["PYTHONPATH"] = "/tmp/other"',
                        f'importlib.util.spec_from_file_location("x", "/tmp/{ext_pkg}/scripts/x.py")',
                        f'importlib.import_module("{tp_mod}")',
                        f'subprocess.run(["python3", "/tmp/{ext_cli}"])',
                        f'os.system("python3 /tmp/{ext_pdf}")',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            errs = schema.check_cross_skill_isolation(fake_root)
            self.assertTrue(any(tp_mod in e for e in errs), errs)
            self.assertTrue(any("sys.path.insert" in e for e in errs), errs)
            self.assertTrue(any("sys.path.append" in e for e in errs), errs)
            self.assertTrue(any("PYTHONPATH" in e for e in errs), errs)
            self.assertTrue(any("importlib external-skill load" in e for e in errs), errs)
            self.assertTrue(any("importlib.import_module" in e for e in errs), errs)
            self.assertTrue(any(ext_cli in e for e in errs), errs)
            self.assertTrue(any(ext_pdf in e for e in errs), errs)

    def test_cli_subprocesses_under_isolated_stdlib(self) -> None:
        for flag in ("--check-all", "--check-isolation"):
            proc = subprocess.run(
                [sys.executable, "-I", "-S", str(TOOLS_DIR / "schema.py"), flag],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, f"schema.py {flag} failed: {proc.stderr}")
            self.assertEqual(json.loads(proc.stdout)["status"], "ok")

        proc_up = subprocess.run(
            [sys.executable, "-I", "-S", str(TOOLS_DIR / "schema.py"), "--check-upstream", str(UPSTREAM_DIR)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc_up.returncode, 0, proc_up.stderr)

        # Mutually exclusive flags fail non-zero
        proc_bad_cli = subprocess.run(
            [sys.executable, "-I", "-S", str(TOOLS_DIR / "schema.py"), "--check-all", "--check-isolation"],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(proc_bad_cli.returncode, 0)

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "gen"
            p_soc = subprocess.run(
                [sys.executable, "-I", "-S", str(TOOLS_DIR / "extract_soc.py"), "--all", "--upstream", str(UPSTREAM_DIR), "--out-dir", str(out_dir)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_soc.returncode, 0, p_soc.stderr)
            p_brd = subprocess.run(
                [sys.executable, "-I", "-S", str(TOOLS_DIR / "extract_board.py"), "--all", "--upstream", str(UPSTREAM_DIR), "--out-dir", str(out_dir)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_brd.returncode, 0, p_brd.stderr)

    def test_upstream_schematic_and_pdf_existence_and_sha256_drift(self) -> None:
        self.assertEqual(schema.check_upstream_source_files(DATA_DIR, UPSTREAM_DIR), [])

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            tmp_data = tdp / "data"
            shutil.copytree(DATA_DIR, tmp_data)

            # 1. Drifted source_sha256
            sch_p = tmp_data / "inputs" / "schematics" / "recomputer-rk3576-devkit-v1.0.sch.xml"
            orig_sch = sch_p.read_text(encoding="utf-8")
            sch_p.write_text(re.sub(r'source_sha256="[0-9a-f]{64}"', f'source_sha256="{"0" * 64}"', orig_sch), encoding="utf-8")
            errs = schema.check_upstream_source_files(tmp_data, UPSTREAM_DIR)
            self.assertTrue(any("SHA-256 drift" in e for e in errs), errs)
            sch_p.write_text(orig_sch, encoding="utf-8")

            # 2. Missing upstream schematic project
            sch_p.write_text(orig_sch.replace("recomputer rk3576_v1.0_sch_20260825.xml", "missing_sch.xml", 1), encoding="utf-8")
            errs = schema.check_upstream_source_files(tmp_data, UPSTREAM_DIR)
            self.assertTrue(any("missing upstream schematic project" in e for e in errs), errs)
            sch_p.write_text(orig_sch, encoding="utf-8")

            # 3. Missing upstream datasheet PDF
            part_p = tmp_data / "inputs" / "parts" / "tca9801.part.xml"
            part_p.write_text(part_p.read_text(encoding="utf-8").replace("tca9801.pdf", "missing_part.pdf"), encoding="utf-8")
            errs = schema.check_upstream_source_files(tmp_data, UPSTREAM_DIR)
            self.assertTrue(any("missing upstream datasheet PDF" in e for e in errs), errs)


class TestLegacyCleanup(unittest.TestCase):
    """Ensure deprecated v1 schema/data directories and prose-bloat fields are removed."""

    def test_no_legacy_v1_dirs_or_files_remain(self) -> None:
        for legacy in (
            DATA_DIR / "kernel_profiles",
            DATA_DIR / "socs",
            DATA_DIR / "boards",
            DATA_DIR / "images",
            SKILL_ROOT / "scripts" / "extract_soc_dtsi.py",
        ):
            self.assertFalse(legacy.exists(), f"Legacy artifact still exists: {legacy}")
        for forbidden_dir_name in ("peripherals", "stacks", "verified"):
            self.assertEqual(list(SKILL_ROOT.rglob(forbidden_dir_name)), [])
        self.assertEqual(list(SKILL_ROOT.rglob("*.zh-CN.md")), [])

    def test_zero_board_branches_in_tools(self) -> None:
        pat = re.compile(r"rk3576|rk3588|recomputer|0057|0050")
        for pyf in sorted(TOOLS_DIR.glob("*.py")):
            txt = pyf.read_text(encoding="utf-8")
            self.assertIsNone(pat.search(txt), f"Board/SoC-specific token leaked in {pyf.name}")

    def test_no_ungrounded_prose_or_legacy_attributes_in_v2_data(self) -> None:
        for xmlp in list((DATA_DIR / "generated").rglob("*.xml")) + list((DATA_DIR / "inputs").rglob("*.xml")):
            txt = xmlp.read_text(encoding="utf-8")
            for forbidden in ("preferred_fn=", "differentiator=", "not_applicable_to=", 'severity="'):
                self.assertNotIn(forbidden, txt, f"Forbidden attribute {forbidden} in {xmlp}")


class TestSocExtractor(unittest.TestCase):
    """Test extract_soc.py fidelity, hard-fail guards, atomic writes, and determinism."""

    def test_generated_socs_fidelity_and_invariants(self) -> None:
        for sid, expected_min_pads in (("rk3576", 148), ("rk3588", 149)):
            root = ET.parse(DATA_DIR / "generated" / "socs" / f"{sid}.soc.xml").getroot()
            pads = root.findall("./pads/pad")
            self.assertEqual(len(pads), expected_min_pads)
            self.assertTrue(any(p.attrib["name"] == "GPIO0_A6" for p in pads))
            for alt in root.findall("./pads/pad/alt"):
                self.assertFalse(alt.attrib["fn"].endswith(("_idle", "_gpio", "_gpio_func", "_sleep")))
            for ot in root.findall(".//opp_table"):
                freqs = [o.attrib["freq_hz"] for o in ot.findall("./opp")]
                self.assertEqual(len(freqs), len(set(freqs)), f"Duplicate OPP freq_hz in {sid}")

    def test_soc_extractor_hard_fails_and_preserves_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            rec = tdp / "soc-rk3576.recipe.xml"
            rec_orig = (DATA_DIR / "inputs" / "recipes" / "soc-rk3576.recipe.xml").read_text(encoding="utf-8")
            out_dir = tdp / "out"

            rec.write_text(re.sub(r'<controller_spec id="i2c9"[^/]*/>', "", rec_orig), encoding="utf-8")
            with self.assertRaises(ValueError):
                extract_soc.extract_soc_from_recipe(rec, UPSTREAM_DIR, out_dir, SCHEMAS_DIR)

            rec.write_text(rec_orig.replace("<skip_group>tsadc</skip_group>", "", 1), encoding="utf-8")
            with self.assertRaises(ValueError):
                extract_soc.extract_soc_from_recipe(rec, UPSTREAM_DIR, out_dir, SCHEMAS_DIR)

            with self.assertRaises(ValueError):
                extract_soc.check_balanced_braces("a { b { c; }", "broken.dtsi")

            rec.write_text(re.sub(r"<controller_spec[^>]*/>", "", rec_orig), encoding="utf-8")
            out_soc = out_dir / "socs" / "rk3576.soc.xml"
            out_soc.parent.mkdir(parents=True, exist_ok=True)
            out_soc.write_bytes(b"SENTINEL_UNTOUCHED\n")
            with self.assertRaises(ValueError):
                extract_soc.extract_soc_from_recipe(rec, UPSTREAM_DIR, out_dir, SCHEMAS_DIR)
            self.assertEqual(out_soc.read_bytes(), b"SENTINEL_UNTOUCHED\n")


class TestBoardAndPartsPipeline(unittest.TestCase):
    """Test extract_board.py schematic consumption, Loopback 1/Direction A invariants, & determinism."""

    def test_parts_numeric_citations_and_shifter_pin_pairs(self) -> None:
        part_files = sorted((DATA_DIR / "inputs" / "parts").glob("*.part.xml"))
        self.assertEqual(len(part_files), 11)
        for pf in part_files:
            root = ET.parse(pf).getroot()
            cits = root.findall(".//citation")
            self.assertGreater(len(cits), 0, f"{pf.name} missing datasheet citations")
            for c in cits:
                q = (c.findtext("quote") or "").strip()
                self.assertTrue(any(ch.isdigit() for ch in q), f"Non-numeric citation in {pf.name}: {q!r}")
        for sh in ("txs0108e", "tca9801", "sn74lvc1t45"):
            root = ET.parse(DATA_DIR / "inputs" / "parts" / f"{sh}.part.xml").getroot()
            self.assertGreater(len(root.findall("./pin_pairs/pin_pair")), 0)

    def test_board_invariants_schematic_sources_and_mpcie_fan_csi_mipi(self) -> None:
        rk3576 = ET.parse(DATA_DIR / "generated" / "boards" / "recomputer-rk3576-devkit" / "v1.0.board.xml").getroot()
        rk3588 = ET.parse(DATA_DIR / "generated" / "boards" / "recomputer-rk3588-devkit" / "v1.11.board.xml").getroot()

        # Verify schematic <source kind="schematic" ...> page locators exist on both boards
        for broot in (rk3576, rk3588):
            sch_srcs = [s for s in broot.findall("./sources/source") if s.attrib.get("kind") == "schematic"]
            self.assertTrue(any("schematic-analyzer" in s.attrib["locator"] for s in sch_srcs))
            self.assertTrue(any("page " in s.attrib["locator"] and "connector " in s.attrib["locator"] for s in sch_srcs))

        # RK3576 J21 mPCIe has TCA9801 on I2C + HaLow overlay targets j21-mpcie
        j21 = next(c for c in rk3576.findall("./connectors/connector") if c.attrib["id"] == "j21-mpcie")
        j21_pins = {p.attrib["number"]: p for p in j21.findall("./pins/pin")}
        self.assertEqual(len(j21_pins), 52)
        self.assertIn("tca9801", {pr.attrib["ref"] for pr in j21_pins["30"].findall("./part_refs/part_ref_item")})
        halow76 = next(o for o in rk3576.findall("./branches/branch/available_overlays/overlay") if o.attrib["short_name"] == "halow-wifi")
        self.assertIn("j21-mpcie", [t.attrib["ref"] for t in halow76.findall("./target_connectors/connector_ref")])

        # RK3588 J23 mPCIe has TCA9801 on I2C + HaLow overlay targets j23-mpcie
        j23 = next(c for c in rk3588.findall("./connectors/connector") if c.attrib["id"] == "j23-mpcie")
        j23_pins = {p.attrib["number"]: p for p in j23.findall("./pins/pin")}
        self.assertEqual(len(j23_pins), 52)
        self.assertIn("tca9801", {pr.attrib["ref"] for pr in j23_pins["30"].findall("./part_refs/part_ref_item")})
        halow88 = next(o for o in rk3588.findall("./branches/branch/available_overlays/overlay") if o.attrib["short_name"] == "halow-wifi")
        self.assertIn("j23-mpcie", [t.attrib["ref"] for t in halow88.findall("./target_connectors/connector_ref")])

        # J9 fan isolator & 5V level shift on both boards
        for board_root, q_ref in ((rk3576, "Q27"), (rk3588, "Q4")):
            j9 = next(c for c in board_root.findall("./connectors/connector") if c.attrib["id"] == "j9-fan")
            j9_pins = {p.attrib["number"]: p for p in j9.findall("./pins/pin")}
            self.assertEqual(j9_pins["1"].attrib["voltage_mv"], "5000")
            self.assertEqual(j9_pins["2"].attrib["isolator_ref"], q_ref)
            self.assertEqual(j9_pins["2"].attrib["isolator_kind"], "open_drain_nmos")

        # J10-CSI0 pin 17 uses PCA9535 line 0 named CSI0_IO1; MIPI D-PHY differential pins omit 3300 mV
        j10 = next(c for c in rk3576.findall("./connectors/connector") if c.attrib["id"] == "j10-csi0")
        j10_pins = {p.attrib["number"]: p for p in j10.findall("./pins/pin")}
        self.assertEqual(j10_pins["17"].attrib["name"], "CSI0_IO1")
        self.assertEqual(j10_pins["17"].attrib["expander_ref"], "occ-ioexp-pca9535")
        self.assertEqual(j10_pins["17"].attrib["expander_line"], "0")
        for board_root in (rk3576, rk3588):
            for c in board_root.findall("./connectors/connector"):
                if c.attrib["class"] == "fpc_ribbon":
                    for p in c.findall("./pins/pin"):
                        if p.attrib["endpoint_kind"] == "other":
                            self.assertNotIn("voltage_mv", p.attrib)

        obs_files = list((DATA_DIR / "inputs" / "observations").glob("*.obs.xml"))
        self.assertEqual([f.name for f in obs_files], ["recomputer-rk3576-devkit-v1.0.obs.xml"])

    def test_upstream_dts_armbian_perturbation_and_single_input_byte_stability(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            up_copy = tdp / "references"
            up_copy.mkdir()
            (up_copy / "hardware").symlink_to(UPSTREAM_DIR / "hardware")
            shutil.copytree(UPSTREAM_DIR / "linux-rockchip", up_copy / "linux-rockchip")
            shutil.copytree(UPSTREAM_DIR / "armbian-build", up_copy / "armbian-build")

            # Perturb ONLY RK3576 DTS & Armbian conf
            dts_p = up_copy / "linux-rockchip" / "arch" / "arm64" / "boot" / "dts" / "rockchip" / "rk3576-recomputer-rk3576-devkit.dts"
            dts_txt = dts_p.read_text(encoding="utf-8")
            dts_perturbed, n_rep = re.subn(
                r'(vcc3v3_pcie:\s*vcc3v3-pcie\s*\{[^}]*regulator-min-microvolt\s*=\s*<)3300000(>;\s*regulator-max-microvolt\s*=\s*<)3300000(>;)',
                r"\g<1>3200000\g<2>3200000\g<3>",
                dts_txt,
                count=1,
            )
            self.assertEqual(n_rep, 1)
            dts_p.write_text(dts_perturbed, encoding="utf-8")
            conf_p = up_copy / "armbian-build" / "config" / "boards" / "recomputer-rk3576-devkit.conf"
            conf_p.write_text(
                conf_p.read_text(encoding="utf-8").replace('OVERLAY_PREFIX_BOARD="recomputer-rk3576-devkit"', 'OVERLAY_PREFIX_BOARD="recomputer-rk3576-devkit custom-test-pfx"', 1),
                encoding="utf-8",
            )

            out_dir = tdp / "gen"
            shutil.copytree(DATA_DIR / "generated" / "socs", out_dir / "socs")
            out76 = extract_board.extract_board_from_recipe(
                DATA_DIR / "inputs" / "recipes" / "recomputer-rk3576-devkit.recipe.xml",
                up_copy,
                out_dir,
                SCHEMAS_DIR,
            )
            out88 = extract_board.extract_board_from_recipe(
                DATA_DIR / "inputs" / "recipes" / "recomputer-rk3588-devkit.recipe.xml",
                up_copy,
                out_dir,
                SCHEMAS_DIR,
            )
            broot = ET.parse(out76).getroot()
            v_br = next(b for b in broot.findall("./branches/branch") if b.attrib["name"] == "vendor")
            self.assertIn("custom-test-pfx", [p.text for p in v_br.findall("./overlay_prefixes/prefix")])
            vcc_pcie = next(r for r in broot.findall("./power_rails/rail") if r.attrib["id"] == "vcc3v3-pcie")
            self.assertEqual(vcc_pcie.attrib.get("nominal_mv"), "3200")

            # OKR-3 / E02-REQ-07: unaffected RK3588 board XML remains byte-identical!
            h88_orig = hashlib.sha256(
                (DATA_DIR / "generated" / "boards" / "recomputer-rk3588-devkit" / "v1.11.board.xml").read_bytes()
            ).hexdigest()
            h88_new = hashlib.sha256(out88.read_bytes()).hexdigest()
            self.assertEqual(h88_orig, h88_new)

    def test_board_extractor_schematic_hard_fails_and_atomic_preserve(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            tmp_inputs = tdp / "inputs"
            shutil.copytree(DATA_DIR / "inputs", tmp_inputs)
            out_dir = tdp / "gen"
            shutil.copytree(DATA_DIR / "generated" / "socs", out_dir / "socs")
            rec_path = tmp_inputs / "recipes" / "recomputer-rk3576-devkit.recipe.xml"
            sch_path = tmp_inputs / "schematics" / "recomputer-rk3576-devkit-v1.0.sch.xml"
            sch_orig = sch_path.read_text(encoding="utf-8")

            sentinel_path = out_dir / "boards" / "recomputer-rk3576-devkit" / "v1.0.board.xml"
            sentinel_path.parent.mkdir(parents=True, exist_ok=True)
            sentinel_path.write_bytes(b"BOARD_SENTINEL_UNTOUCHED\n")

            # 1. Missing SoC IO domain in sch.xml must hard-fail and preserve sentinel
            bad_dom_sch = re.sub(r'<domain name="VCCIO1_VCC".*?</domain>|<domain name="VCCIO1_VCC"[^>]*/>', "", sch_orig, flags=re.S)
            sch_path.write_text(bad_dom_sch, encoding="utf-8")
            with self.assertRaises(ValueError) as cm_dom:
                extract_board.extract_board_from_recipe(rec_path, UPSTREAM_DIR, out_dir, SCHEMAS_DIR)
            self.assertIn("VCCIO1_VCC", str(cm_dom.exception))
            self.assertEqual(sentinel_path.read_bytes(), b"BOARD_SENTINEL_UNTOUCHED\n")

            # 2. Dangling hop/@part_ref in sch.xml must hard-fail and preserve sentinel
            sch_path.write_text(sch_orig.replace('part_ref="tca9801"', 'part_ref="no-such-shifter"', 1), encoding="utf-8")
            with self.assertRaises(ValueError) as cm_part:
                extract_board.extract_board_from_recipe(rec_path, UPSTREAM_DIR, out_dir, SCHEMAS_DIR)
            self.assertIn("no-such-shifter", str(cm_part.exception))
            self.assertEqual(sentinel_path.read_bytes(), b"BOARD_SENTINEL_UNTOUCHED\n")

            # 3. Mismatched <pin_pairs> in sch.xml must hard-fail and preserve sentinel
            sch_path.write_text(sch_orig.replace('in_pin="B1" out_pin="A1"', 'in_pin="B1" out_pin="A8"', 1), encoding="utf-8")
            with self.assertRaises(ValueError) as cm_pair:
                extract_board.extract_board_from_recipe(rec_path, UPSTREAM_DIR, out_dir, SCHEMAS_DIR)
            self.assertIn("pin_pairs", str(cm_pair.exception))
            self.assertEqual(sentinel_path.read_bytes(), b"BOARD_SENTINEL_UNTOUCHED\n")
            # 3b. source_sha256 drift, missing connector, undeclared connector, dangling soc_pad/expander_ref, other+voltage_mv
            sch_path.write_text(
                re.sub(r'source_sha256="[0-9a-f]{64}"', f'source_sha256="{"0" * 64}"', sch_orig),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError) as cm_sha:
                extract_board.extract_board_from_recipe(rec_path, UPSTREAM_DIR, out_dir, SCHEMAS_DIR)
            self.assertIn("SHA-256 drift", str(cm_sha.exception))

            sch_path.write_text(re.sub(r'<connector id="j9-fan".*?</connector>', "", sch_orig, flags=re.S), encoding="utf-8")
            with self.assertRaises(ValueError) as cm_mc:
                extract_board.extract_board_from_recipe(rec_path, UPSTREAM_DIR, out_dir, SCHEMAS_DIR)
            self.assertIn("j9-fan", str(cm_mc.exception))

            sch_path.write_text(sch_orig.replace('<connector id="j9-fan"', '<connector id="j99-rogue"', 1), encoding="utf-8")
            with self.assertRaises(ValueError) as cm_uc:
                extract_board.extract_board_from_recipe(rec_path, UPSTREAM_DIR, out_dir, SCHEMAS_DIR)
            self.assertIn("j99-rogue", str(cm_uc.exception))

            sch_path.write_text(sch_orig.replace('soc_pad="GPIO3_C7"', 'soc_pad="GPIO4_D7"', 1), encoding="utf-8")
            with self.assertRaises(ValueError) as cm_pad:
                extract_board.extract_board_from_recipe(rec_path, UPSTREAM_DIR, out_dir, SCHEMAS_DIR)
            self.assertIn("GPIO4_D7", str(cm_pad.exception))

            sch_path.write_text(
                sch_orig.replace('expander_ref="occ-ioexp-pca9535"', 'expander_ref="occ-eeprom-at24c256"', 1),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError) as cm_exp:
                extract_board.extract_board_from_recipe(rec_path, UPSTREAM_DIR, out_dir, SCHEMAS_DIR)
            self.assertIn("occ-eeprom-at24c256", str(cm_exp.exception))

            sch_path.write_text(
                re.sub(
                    r'(<pin number="\d+" name="[^"]+" net="[^"]+" default_state="connected" endpoint_kind="other")',
                    r'\1 voltage_mv="3300"',
                    sch_orig,
                    count=1,
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError) as cm_omv:
                extract_board.extract_board_from_recipe(rec_path, UPSTREAM_DIR, out_dir, SCHEMAS_DIR)
            self.assertIn("voltage_mv", str(cm_omv.exception))

            sch_path.write_text(sch_orig, encoding="utf-8")
            self.assertEqual(sentinel_path.read_bytes(), b"BOARD_SENTINEL_UNTOUCHED\n")

            # 4. XSD failure on recipe before atomic replace must preserve sentinel
            rec_orig = rec_path.read_text(encoding="utf-8")
            bad_xsd_rec = tdp / "bad_xsd_board.recipe.xml"
            bad_xsd_rec.write_text(
                re.sub(r"<rail_bind[^>]*/>", "", re.sub(r"<rail_bind[^>]*>.*?</rail_bind>", "", rec_orig, flags=re.S)),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                extract_board.extract_board_from_recipe(
                    bad_xsd_rec, UPSTREAM_DIR, out_dir, SCHEMAS_DIR, inputs_dir=tmp_inputs
                )
            self.assertEqual(sentinel_path.read_bytes(), b"BOARD_SENTINEL_UNTOUCHED\n")

    def test_clean_temp_sha256_determinism(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "generated"
            for sid in ("rk3576", "rk3588"):
                extract_soc.extract_soc_from_recipe(
                    DATA_DIR / "inputs" / "recipes" / f"soc-{sid}.recipe.xml",
                    UPSTREAM_DIR,
                    out_dir,
                    SCHEMAS_DIR,
                )
            for bid in ("recomputer-rk3576-devkit", "recomputer-rk3588-devkit"):
                extract_board.extract_board_from_recipe(
                    DATA_DIR / "inputs" / "recipes" / f"{bid}.recipe.xml",
                    UPSTREAM_DIR,
                    out_dir,
                    SCHEMAS_DIR,
                )

            for sub in (
                "socs/rk3576.soc.xml",
                "socs/rk3588.soc.xml",
                "boards/recomputer-rk3576-devkit/v1.0.board.xml",
                "boards/recomputer-rk3588-devkit/v1.11.board.xml",
            ):
                h_committed = hashlib.sha256((DATA_DIR / "generated" / sub).read_bytes()).hexdigest()
                h_rebuilt = hashlib.sha256((out_dir / sub).read_bytes()).hexdigest()
                self.assertEqual(h_committed, h_rebuilt, f"Non-deterministic bytes on {sub}")


if __name__ == "__main__":
    unittest.main()
