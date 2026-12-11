#!/usr/bin/env python3
"""S2 verification tests for compiler.py, cli.py, maintain.py, and schema gates."""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Tuple

TESTS_DIR = Path(__file__).resolve().parent
SKILL_DIR = TESTS_DIR.parent
REPO_ROOT = SKILL_DIR.parent.parent
SKILLS_DIR = SKILL_DIR.parent
SCRIPTS_DIR = SKILL_DIR / "scripts"
TOOLS_DIR = SCRIPTS_DIR / "tools"
ASSETS_DIR = SKILL_DIR / "assets"
DATA_DIR = ASSETS_DIR / "data"
REFS_DIR = SKILL_DIR / "references"

if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import cli  # noqa: E402
import compiler  # noqa: E402
import maintain  # noqa: E402
import schema  # noqa: E402


def _make_temp_repo_copy(tmp_root: Path) -> Path:
    """Copy skills/seeed-rk-peripherals (and lightweight references/) into tmp_root."""
    tmp_skill = tmp_root / "skills" / "seeed-rk-peripherals"
    shutil.copytree(SKILL_DIR, tmp_skill)
    return tmp_root


def _simulate_query_space(catalog: Dict[str, Any]) -> List[str]:
    """Enumerate full query space across boards/revs/branches/targets/interfaces/fields and enforce budgets."""
    errors: List[str] = []

    def _assert_ok_budget(resp: Dict[str, Any], exit_code: int, cap: int, label: str) -> None:
        if exit_code != 0 or resp.get("status") != "ok":
            errors.append(
                f"query-space {label}: unexpected status={resp.get('status')} code={resp.get('code')} exit={exit_code}"
            )
            return
        data = resp.get("data", {})
        if "_budget_notice" in data:
            errors.append(f"query-space {label}: emitted _budget_notice: {data['_budget_notice']}")
        nbytes = cli._json_bytes(resp)
        if nbytes > cap:
            errors.append(f"query-space {label}: {nbytes} B > cap {cap} B")

    for sid in sorted(catalog.get("socs", {})):
        resp, rc = cli.run_lookup(catalog, soc=sid, fields="summary")
        _assert_ok_budget(resp, rc, cli.BROAD_MAX_BYTES, f"soc={sid} fields=summary")

    for bid, bdata in sorted(catalog.get("boards", {}).items()):
        for rev, rdata in sorted(bdata.get("revisions", {}).items()):
            targets = rdata.get("targets", {})
            all_ifaces = sorted({ifc for t in targets.values() for ifc in t.get("interfaces", [])})

            for br in (None, "vendor", "edge"):
                resp_pins, rc_pins = cli.run_lookup(catalog, board=bid, revision=rev, branch=br, fields="pins")
                if rc_pins != 0 or resp_pins.get("status") != "ok":
                    errors.append(
                        f"query-space {bid}/{rev} br={br} fields=pins: unexpected status={resp_pins.get('status')} exit={rc_pins}"
                    )

                for fld, cap in (
                    ("summary", cli.BROAD_MAX_BYTES),
                    ("power", cli.TARGETED_MAX_BYTES),
                    ("system-traits", cli.TARGETED_MAX_BYTES),
                    ("occupied", cli.TARGETED_MAX_BYTES),
                    ("modules", cli.TARGETED_MAX_BYTES),
                ):
                    resp, rc = cli.run_lookup(catalog, board=bid, revision=rev, branch=br, fields=fld)
                    _assert_ok_budget(resp, rc, cap, f"{bid}/{rev} br={br} fields={fld}")

                for ifc in all_ifaces:
                    for fld, cap in (
                        ("summary", cli.BROAD_MAX_BYTES),
                        ("pins", cli.BROAD_MAX_BYTES),
                        ("dt", cli.BROAD_MAX_BYTES),
                        ("power", cli.TARGETED_MAX_BYTES),
                        ("system-traits", cli.TARGETED_MAX_BYTES),
                        ("occupied", cli.TARGETED_MAX_BYTES),
                        ("modules", cli.TARGETED_MAX_BYTES),
                    ):
                        resp, rc = cli.run_lookup(
                            catalog, board=bid, revision=rev, branch=br, interface=ifc, fields=fld
                        )
                        _assert_ok_budget(resp, rc, cap, f"{bid}/{rev} br={br} iface={ifc} fields={fld}")

                for tid, target in targets.items():
                    if target.get("target_kind") == "internal_module":
                        for fld in cli.SUPPORTED_FIELDS:
                            cap = cli.BROAD_MAX_BYTES if fld == "all" else cli.TARGETED_MAX_BYTES
                            resp, rc = cli.run_lookup(
                                catalog, board=bid, revision=rev, branch=br, target=tid, fields=fld
                            )
                            _assert_ok_budget(resp, rc, cap, f"{bid}/{rev} br={br} target={tid} fields={fld}")
                    else:
                        pin_count = len(target.get("pins", [])) or int(target.get("pin_count") or 0)
                        conn_flds: Tuple[Tuple[str, int], ...] = (
                            ("summary", cli.BROAD_MAX_BYTES),
                            ("pins", cli.BROAD_MAX_BYTES),
                            ("dt", cli.BROAD_MAX_BYTES),
                            ("power", cli.TARGETED_MAX_BYTES),
                            ("system-traits", cli.TARGETED_MAX_BYTES),
                            ("occupied", cli.TARGETED_MAX_BYTES),
                            ("modules", cli.TARGETED_MAX_BYTES),
                        )
                        if not (target.get("class") == "pin_header" and pin_count >= 40):
                            conn_flds = conn_flds + (("all", cli.BROAD_MAX_BYTES),)
                        for fld, cap in conn_flds:
                            resp, rc = cli.run_lookup(
                                catalog, board=bid, revision=rev, branch=br, target=tid, fields=fld
                            )
                            _assert_ok_budget(resp, rc, cap, f"{bid}/{rev} br={br} target={tid} fields={fld}")

                        for ifc in target.get("interfaces", []):
                            for fld, cap in (
                                ("summary", cli.TARGETED_MAX_BYTES),
                                ("pins", cli.TARGETED_MAX_BYTES),
                                ("dt", cli.TARGETED_MAX_BYTES),
                                ("modules", cli.TARGETED_MAX_BYTES),
                                ("all", cli.BROAD_MAX_BYTES),
                            ):
                                resp, rc = cli.run_lookup(
                                    catalog,
                                    board=bid,
                                    revision=rev,
                                    branch=br,
                                    target=tid,
                                    interface=ifc,
                                    fields=fld,
                                )
                                _assert_ok_budget(
                                    resp,
                                    rc,
                                    cap,
                                    f"{bid}/{rev} br={br} target={tid} iface={ifc} fields={fld}",
                                )

    return errors


class TestS2CompilerCliAndMaintain(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = json.loads((ASSETS_DIR / "catalog.json").read_text(encoding="utf-8"))

    def test_legacy_files_deleted_and_static_gates_clean(self) -> None:
        deleted_scripts = [
            SCRIPTS_DIR / "_core.py",
            SCRIPTS_DIR / "_dt_graph.py",
            SCRIPTS_DIR / "_xml_archive.py",
            SCRIPTS_DIR / "_probe.py",
            SCRIPTS_DIR / "maintain.py",
        ]
        deleted_tests = [
            TESTS_DIR / "test_peripherals_engine.py",
            TESTS_DIR / "test_rk3576_archive.py",
            TESTS_DIR / "test_rk3588_archive.py",
            TESTS_DIR / "test_skill_package_and_evals.py",
        ]
        for p in deleted_scripts + deleted_tests:
            self.assertFalse(p.exists(), f"Legacy v1 file still exists: {p}")

        self.assertEqual(schema.check_data_layout(DATA_DIR), [])

    def test_compile_determinism_unified_targets_and_kahn_dag(self) -> None:
        cat1, svgs1, md1 = compiler.compile_catalog(SKILL_DIR)
        cat2, svgs2, md2 = compiler.compile_catalog(SKILL_DIR)

        b1 = compiler.serialize_catalog_json(cat1)
        b2 = compiler.serialize_catalog_json(cat2)
        self.assertEqual(b1, b2)
        self.assertEqual(svgs1, svgs2)
        self.assertEqual(md1, md2)
        self.assertEqual(cat1["schema_version"], "2.0.0")

        disk_bytes = (ASSETS_DIR / "catalog.json").read_text(encoding="utf-8")
        self.assertEqual(b1, disk_bytes)
        self.assertEqual((REFS_DIR / "SUPPORT.md").read_text(encoding="utf-8"), md1)

        wiring_dir = ASSETS_DIR / "wiring"
        disk_svgs = {
            f"assets/wiring/{p.name}": p.read_text(encoding="utf-8")
            for p in sorted(wiring_dir.iterdir())
            if p.is_file()
        }
        self.assertEqual(disk_svgs, svgs1)

        # Unified targets on both archived boards
        for bid, rev, expected_mod in (
            ("recomputer-rk3576-devkit", "v1.0", "rknpu"),
            ("recomputer-rk3588-devkit", "v1.11", "gpu"),
        ):
            rev_data = cat1["boards"][bid]["revisions"][rev]
            targets = rev_data["targets"]
            self.assertIn(expected_mod, targets)
            self.assertEqual(targets[expected_mod]["target_kind"], "internal_module")
            for k in ("compatible", "dt_label", "default_status", "opp_table", "normal_rates_hz", "supply_rail_refs", "supply_rails", "companion_nodes", "available_overlays", "sources"):
                self.assertIn(k, targets[expected_mod])

            # Pin headers carry SVG links
            for tid, tobj in targets.items():
                if tobj.get("class") == "pin_header":
                    svg_rel = tobj.get("wiring_svg")
                    self.assertTrue(svg_rel and svg_rel in svgs1, f"Missing SVG for {bid}/{tid}")

            # Kahn topological order check: dependencies always appear before dependents
            prereqs = rev_data["board_resources"]["prerequisites"]
            pos = {pr["id"]: idx for idx, pr in enumerate(prereqs)}
            for pr in prereqs:
                for dep in pr.get("depends_on", []):
                    self.assertIn(dep, pos)
                    self.assertLess(pos[dep], pos[pr["id"]], f"Topological order violated: {dep} vs {pr['id']}")

    def test_synthetic_prerequisite_cycle_fails_compile(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_root = _make_temp_repo_copy(Path(td))
            tmp_skill = tmp_root / "skills" / "seeed-rk-peripherals"
            bpath = tmp_skill / "assets" / "data" / "generated" / "boards" / "recomputer-rk3588-devkit" / "v1.11.board.xml"
            tree = ET.parse(bpath)
            root = tree.getroot()
            pr_els = root.findall("./power_rails/rail")
            self.assertGreaterEqual(len(pr_els), 2)
            r0, r1 = pr_els[0], pr_els[1]
            id0, id1 = r0.attrib["id"], r1.attrib["id"]

            r0.attrib["power_rail_ref"] = id1
            r1.attrib["power_rail_ref"] = id0
            tree.write(bpath, encoding="utf-8", xml_declaration=True)

            with self.assertRaises(ValueError) as ctx:
                compiler.compile_catalog(tmp_skill)
            self.assertIn("Cycle", str(ctx.exception))

    def test_orphan_svg_cleanup_and_objective_support_md(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_root = _make_temp_repo_copy(Path(td))
            tmp_skills = tmp_root / "skills"
            tmp_skill = tmp_skills / "seeed-rk-peripherals"
            orphan = tmp_skill / "assets" / "wiring" / "orphan-test.svg"
            orphan.write_text("<svg/>", encoding="utf-8")

            ok, payload, errs = maintain.run_build(tmp_skills)
            self.assertTrue(ok, f"build failed: {errs}")
            self.assertFalse(orphan.exists())
            self.assertIn("assets/wiring/orphan-test.svg", payload["removed_orphan_svgs"])

            sup_md = (tmp_skill / "references" / "SUPPORT.md").read_text(encoding="utf-8")
            self.assertIn("recomputer-rk3576-devkit", sup_md)
            self.assertIn("recomputer-rk3588-devkit", sup_md)
            self.assertNotIn("armbian-skills/", sup_md)

    def test_observations_gaps_poe_and_synthetic_conflict(self) -> None:
        # 1. RK3588 has missing observation gaps and no inferred PoE voltages on j12-poe-in
        rev88 = self.catalog["boards"]["recomputer-rk3588-devkit"]["revisions"]["v1.11"]
        self.assertEqual(rev88["observation_status"]["state"], "missing")
        self.assertTrue(any(g.get("kind") == "missing_observation" for g in rev88["gaps"]))
        j12 = rev88["targets"]["j12-poe-in"]
        self.assertNotIn("nominal_mv", j12)
        for pin in j12["pins"]:
            self.assertIsNone(pin["voltage_mv"])

        # 2. RK3576 vendor present, edge missing, and eeprom_sample (0057 vs 0050) NOT in static conflicts
        rev76 = self.catalog["boards"]["recomputer-rk3576-devkit"]["revisions"]["v1.0"]
        self.assertEqual(rev76["observation_status"]["by_branch"]["vendor"]["state"], "present")
        self.assertEqual(rev76["observation_status"]["by_branch"]["edge"]["state"], "missing")
        self.assertTrue(any(g.get("branch") == "edge" for g in rev76["gaps"]))
        self.assertEqual(rev76["conflicts"], [])

        # 3. Synthetic schematic pin voltage disagreement preserved in conflicts[]
        with tempfile.TemporaryDirectory() as td:
            tmp_root = _make_temp_repo_copy(Path(td))
            tmp_skill = tmp_root / "skills" / "seeed-rk-peripherals"
            sch_path = tmp_skill / "assets" / "data" / "inputs" / "schematics" / "recomputer-rk3588-devkit-v1.11.sch.xml"
            tree = ET.parse(sch_path)
            root = tree.getroot()
            target_pin = root.find("./connectors/connector[@id='j2-40pin']/pins/pin[@number='1']")
            self.assertIsNotNone(target_pin)
            assert target_pin is not None
            target_pin.attrib["voltage_mv"] = "5000"
            tree.write(sch_path, encoding="utf-8", xml_declaration=True)

            cat_mut, _, _ = compiler.compile_catalog(tmp_skill)
            conflicts = cat_mut["boards"]["recomputer-rk3588-devkit"]["revisions"]["v1.11"]["conflicts"]
            pin1_conflicts = [c for c in conflicts if c["subject"] == "connector:j2-40pin:pin:1"]
            self.assertEqual(len(pin1_conflicts), 1)
            vals = {v["value"] for v in pin1_conflicts[0]["values"]}
            self.assertEqual(vals, {3300, 5000})
            src_kinds = {s["kind"] for v in pin1_conflicts[0]["values"] for s in v["sources"]}
            self.assertEqual(src_kinds, {"schematic"})

    def test_cli_inv5_and_resolution_envelopes(self) -> None:
        # 1. Pure --soc summary succeeds
        env_soc, rc_soc = cli.run_lookup(self.catalog, soc="rk3588", fields="summary")
        self.assertEqual(rc_soc, 0)
        self.assertEqual(env_soc["status"], "ok")
        self.assertIsNone(env_soc["scope"]["board"])
        self.assertIn("recomputer-rk3588-devkit", env_soc["data"]["archived_boards"])

        # 2. --soc without --board + --fields pins MUST block (INV-5)
        env_blk, rc_blk = cli.run_lookup(self.catalog, soc="rk3588", fields="pins")
        self.assertEqual(rc_blk, 2)
        self.assertEqual(env_blk["status"], "blocked")
        self.assertEqual(env_blk["code"], "BOARD_REQUIRED")
        self.assertTrue(env_blk["candidates"])
        self.assertTrue(env_blk["block_actions"])

        # 3. Unknown board -> exit 2 blocked
        env_ub, rc_ub = cli.run_lookup(self.catalog, board="unknown-board", fields="summary")
        self.assertEqual(rc_ub, 2)
        self.assertEqual(env_ub["code"], "UNKNOWN_BOARD")
        self.assertTrue(env_ub["block_actions"])

        # 4. Board-SoC mismatch -> exit 2 blocked
        env_mm, rc_mm = cli.run_lookup(
            self.catalog, board="recomputer-rk3588-devkit", soc="rk3576", fields="summary"
        )
        self.assertEqual(rc_mm, 2)
        self.assertEqual(env_mm["code"], "BOARD_SOC_MISMATCH")
        self.assertTrue(env_mm["block_actions"])

        # 5. Unknown revision -> exit 2 blocked
        env_ur, rc_ur = cli.run_lookup(
            self.catalog, board="recomputer-rk3588-devkit", revision="v9.9", fields="summary"
        )
        self.assertEqual(rc_ur, 2)
        self.assertEqual(env_ur["code"], "UNKNOWN_REVISION")

        # 6. Synthetic multi-revision ambiguity -> REVISION_REQUIRED exit 2
        cat_2rev = copy.deepcopy(self.catalog)
        b88 = cat_2rev["boards"]["recomputer-rk3588-devkit"]
        b88["revisions"]["v1.12"] = copy.deepcopy(b88["revisions"]["v1.11"])
        env_mr, rc_mr = cli.run_lookup(cat_2rev, board="recomputer-rk3588-devkit", fields="summary")
        self.assertEqual(rc_mr, 2)
        self.assertEqual(env_mr["code"], "REVISION_REQUIRED")
        self.assertEqual(env_mr["candidates"][0]["available_revisions"], ["v1.11", "v1.12"])

        # 7. Subprocess invocation under python3 -I -S produces single-line JSON & empty stderr
        proc = subprocess.run(
            [sys.executable, "-I", "-S", str(SCRIPTS_DIR / "cli.py"), "lookup", "--soc", "rk3588", "--fields", "pins"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stderr, "")
        lines = proc.stdout.strip().splitlines()
        self.assertEqual(len(lines), 1)
        parsed = json.loads(lines[0])
        self.assertEqual(parsed["code"], "BOARD_REQUIRED")

        # 8. Removed v1 arguments rejected with exit 1
        for bad_args in (["--image", "vendor"], ["--peripheral", "i2c"], ["--stack", "linux"], ["--fields", "verification"]):
            proc_bad = subprocess.run(
                [sys.executable, "-I", "-S", str(SCRIPTS_DIR / "cli.py"), "lookup", "--board", "recomputer-rk3588-devkit"] + bad_args,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_bad.returncode, 1)
            self.assertEqual(json.loads(proc_bad.stdout)["code"], "INVALID_ARGUMENT")

    def test_all_8_fields_power_mv_interface_filter_and_empty_iface(self) -> None:
        board_wide_strict = ("summary", "power", "system-traits", "occupied", "modules")
        for bid, rev, small_tgt, hdr_tgt in (
            ("recomputer-rk3576-devkit", "v1.0", "j9-fan", "j3-40pin"),
            ("recomputer-rk3588-devkit", "v1.11", "j9-fan", "j2-40pin"),
        ):
            for f in board_wide_strict:
                env, rc = cli.run_lookup(self.catalog, board=bid, fields=f)
                self.assertEqual(rc, 0, f"failed on {bid} {f}: {env}")
                self.assertEqual(env["status"], "ok")
                self.assertEqual(env["scope"]["revision"], rev)
                self.assertNotIn("_budget_notice", env["data"])
            env_pins_all, rc_pins_all = cli.run_lookup(self.catalog, board=bid, fields="pins")
            self.assertEqual(rc_pins_all, 0)
            self.assertTrue(env_pins_all["data"]["connectors"])
            for t_check, fld_check in ((small_tgt, "dt"), (small_tgt, "all"), (hdr_tgt, "dt"), (hdr_tgt, "pins")):
                env_t, rc_t = cli.run_lookup(self.catalog, board=bid, target=t_check, fields=fld_check)
                self.assertEqual(rc_t, 0, f"failed on {bid} {t_check} {fld_check}: {env_t}")
                self.assertNotIn("_budget_notice", env_t["data"])

            # F-7 #2: every DVFS and switched peripheral rail carries integer _mv
            pwr, prc = cli.run_lookup(self.catalog, board=bid, fields="power")
            self.assertEqual(prc, 0)
            for rail in pwr["data"]["dvfs_rails"] + pwr["data"]["switched_peripheral_rails"]:
                has_nom = isinstance(rail.get("nominal_mv"), int)
                has_range = isinstance(rail.get("min_mv"), int) and isinstance(rail.get("max_mv"), int)
                self.assertTrue(has_nom or has_range, f"Missing integer _mv on {bid} rail {rail['id']}")

        # --target j2-40pin --interface uart --fields pins keeps uart + power/gnd + conflict peers
        uart_pins, rc_u = cli.run_lookup(
            self.catalog, board="recomputer-rk3588-devkit", target="j2-40pin", interface="uart", fields="pins"
        )
        self.assertEqual(rc_u, 0)
        pins = uart_pins["data"]["connectors"][0]["pins"]
        self.assertLess(len(pins), 40)
        self.assertTrue(any(p["endpoint_kind"] in ("power", "gnd") for p in pins))

        # Single internal module query with branch
        gpu_mod, rc_g = cli.run_lookup(
            self.catalog, board="recomputer-rk3588-devkit", branch="vendor", target="gpu", target_kind="internal_module", fields="modules"
        )
        self.assertEqual(rc_g, 0)
        self.assertEqual(gpu_mod["data"]["internal_modules"][0]["id"], "gpu")
        self.assertTrue(gpu_mod["data"]["internal_modules"][0]["opp_table"]["entries"])

        # Empty-interface targets MUST return related_topics == []
        for bid, tid in (
            ("recomputer-rk3576-devkit", "j22-dc12v-aux"),
            ("recomputer-rk3588-devkit", "j25-dc12v-aux"),
            ("recomputer-rk3588-devkit", "j24-sim"),
        ):
            env_e, rc_e = cli.run_lookup(self.catalog, board=bid, target=tid, fields="summary")
            self.assertEqual(rc_e, 0)
            self.assertEqual(env_e["related_topics"], [])

        # Missing target -> TARGET_NOT_FOUND exit 1
        env_nf, rc_nf = cli.run_lookup(self.catalog, board="recomputer-rk3588-devkit", target="does-not-exist", fields="summary")
        self.assertEqual(rc_nf, 1)
        self.assertEqual(env_nf["code"], "TARGET_NOT_FOUND")

    def test_compaction_honesty_never_truncate_and_query_space_budget(self) -> None:
        self.assertEqual(_simulate_query_space(self.catalog), [])

        # Synthetic tight compaction check on dt response for gpu (has opp_table & overlays, zero observation_hints/ports_hint)
        env_all, rc = cli.run_lookup(
            self.catalog, board="recomputer-rk3588-devkit", target="j2-40pin", fields="dt"
        )
        self.assertEqual(rc, 0)
        tiny_env = cli.compact_response(
            env_all,
            2000,
            matched_conn_ids={"j2-40pin"},
            requested_interface="i2c",
            matched_mod_labels=set(),
            has_target_or_iface_scope=True,
        )
        self.assertIn("_budget_notice", tiny_env["data"])
        compacted = tiny_env["data"].get("_compacted_fields", [])
        # auxiliary_stage_metadata cannot shrink a response with 0 pipelines, so must NOT appear
        self.assertNotIn("auxiliary_stage_metadata", compacted)
        # Protected fields remain untouched
        self.assertEqual(tiny_env["sources"], env_all["sources"])
        self.assertEqual(tiny_env["gaps"], env_all["gaps"])
        self.assertEqual(tiny_env["conflicts"], env_all["conflicts"])
        self.assertEqual(
            tiny_env["data"]["board_resources"]["prerequisites"],
            env_all["data"]["board_resources"]["prerequisites"],
        )

        # Synthetic oversized catalog triggers _simulate_query_space failure
        cat_big = copy.deepcopy(self.catalog)
        rev88 = cat_big["boards"]["recomputer-rk3588-devkit"]["revisions"]["v1.11"]
        rev88["board_resources"]["prerequisites"].append(
            {
                "id": "synthetic-bloat",
                "source_section": "board_bridges",
                "init_role": "other",
                "device": "X" * 45000,
                "dt_label": {"vendor": None, "edge": None},
                "controller_ref": None,
                "depends_on": [],
                "hardware_condition": None,
                "dtb_state": {"vendor": "absent", "edge": "absent"},
                "gpio_or_control": None,
            }
        )
        rev88["targets"]["j2-40pin"]["prerequisite_ids"].append("synthetic-bloat")
        budget_errs = _simulate_query_space(cat_big)
        self.assertTrue(any("_budget_notice" in e for e in budget_errs))

    def test_maintain_build_cli_and_schema_drift(self) -> None:
        # 1. maintain.py is build-only (no run_check or check subcommand)
        self.assertFalse(hasattr(maintain, "run_check"))
        proc_chk = subprocess.run(
            [sys.executable, "-I", "-S", str(TOOLS_DIR / "maintain.py"), "check", "--skills-dir", str(SKILLS_DIR)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc_chk.returncode, 0)

        # 2. Negative layout / stale artifact rebuild / upstream drift checks in temp copy
        with tempfile.TemporaryDirectory() as td:
            tmp_root = _make_temp_repo_copy(Path(td))
            tmp_skills = tmp_root / "skills"
            tmp_skill = tmp_skills / "seeed-rk-peripherals"

            # 2a. AD-22 stray file in assets/data/
            rogue = tmp_skill / "assets" / "data" / "rogue.txt"
            rogue.write_text("bad", encoding="utf-8")
            self.assertTrue(schema.check_data_layout(tmp_skill / "assets" / "data"))
            rogue.unlink()

            # 2b. Stale SUPPORT.md is restored deterministically by maintain.py build under python3 -I -S
            sup_path = tmp_skill / "references" / "SUPPORT.md"
            orig_sup = sup_path.read_text(encoding="utf-8")
            sup_path.write_text(orig_sup + "\n<!-- stale -->\n", encoding="utf-8")
            proc_bld = subprocess.run(
                [sys.executable, "-I", "-S", str(TOOLS_DIR / "maintain.py"), "build", "--skills-dir", str(tmp_skills)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_bld.returncode, 0, f"maintain.py build failed: {proc_bld.stderr}")
            self.assertEqual(json.loads(proc_bld.stdout)["status"], "ok")
            self.assertEqual(sup_path.read_text(encoding="utf-8"), orig_sup)

            # 2c. Upstream SHA-256 drift and missing file detected
            tmp_upstream = tmp_root / "references"
            sch_up = tmp_upstream / "hardware" / "reComputer-rk3576-devkit" / "recomputer rk3576_v1.0_sch_20260825.xml"
            sch_up.parent.mkdir(parents=True, exist_ok=True)
            real_sch = REPO_ROOT / "references" / "hardware" / "reComputer-rk3576-devkit" / "recomputer rk3576_v1.0_sch_20260825.xml"
            sch_up.write_bytes(real_sch.read_bytes() + b"\n<!-- drift -->\n")
            drift_errs = schema.check_upstream_source_files(tmp_skill / "assets" / "data", tmp_upstream)
            self.assertTrue(any("SHA-256" in e or "mismatch" in e or "missing" in e for e in drift_errs))

    def test_review_regressions_svg_interfaces_parts_scoping_and_branches(self) -> None:
        # 1. Auto-derived interfaces on 40-pin headers & mPCIe; 0 false bus on j9-fan
        rev76 = self.catalog["boards"]["recomputer-rk3576-devkit"]["revisions"]["v1.0"]
        rev88 = self.catalog["boards"]["recomputer-rk3588-devkit"]["revisions"]["v1.11"]
        j3_76 = rev76["targets"]["j3-40pin"]
        j2_88 = rev88["targets"]["j2-40pin"]
        for hdr in (j3_76, j2_88):
            self.assertIn("i2s", hdr["interfaces"])
            self.assertIn("audio", hdr["interfaces"])
        self.assertEqual(rev76["targets"]["j9-fan"]["interfaces"], ["fan", "pwm"])
        self.assertEqual(rev88["targets"]["j9-fan"]["interfaces"], ["fan", "pwm"])

        # 2. F-1 SVG isomorphism: every non-GPIO fn on 40-pin headers appears verbatim in rendered SVG
        for bid, rev, tid, target in (
            ("recomputer-rk3576-devkit", "v1.0", "j3-40pin", j3_76),
            ("recomputer-rk3588-devkit", "v1.11", "j2-40pin", j2_88),
        ):
            svg_text = (ASSETS_DIR / "wiring" / f"{bid}-{rev}-{tid}.svg").read_text(encoding="utf-8")
            non_gpio_fns = {
                fn["fn"]
                for p in target["pins"]
                for fn in p.get("functions", [])
                if fn.get("interface") != "gpio"
            }
            self.assertTrue(non_gpio_fns)
            for fname in sorted(non_gpio_fns):
                self.assertIn(fname, svg_text, f"Missing non-GPIO fn '{fname}' in {bid}-{rev}-{tid}.svg")

        # 3. txs0108e operating_point 1.8V->3.3V applies max_open_drain_kbps == 800
        txs_pins = [p for p in j2_88["pins"] if any(pl.get("part_id") == "txs0108e" for pl in p.get("part_limits", []))]
        self.assertTrue(txs_pins)
        for p in txs_pins:
            for pl in p["part_limits"]:
                if pl["part_id"] == "txs0108e":
                    self.assertEqual(pl["max_open_drain_kbps"], 800)

        # 4. j21-mpcie --interface gpio retains io_expander pins 22/25 & occ-ioexp-pca9535
        mp_gpio, rc_mp = cli.run_lookup(
            self.catalog, board="recomputer-rk3576-devkit", target="j21-mpcie", interface="gpio", fields="pins"
        )
        self.assertEqual(rc_mp, 0)
        mp_nums = {p["number"]: p for p in mp_gpio["data"]["connectors"][0]["pins"]}
        self.assertIn(22, mp_nums)
        self.assertIn(25, mp_nums)
        self.assertEqual(mp_nums[22]["endpoint_kind"], "io_expander")
        self.assertIn("occ-ioexp-pca9535", {pr["id"] for pr in mp_gpio["data"]["prerequisite_summary"]})

        # 5. j10-csi0 --interface mipi_csi --fields dt retains occ-ioexp-pca9535
        csi_dt, rc_csi = cli.run_lookup(
            self.catalog, board="recomputer-rk3576-devkit", target="j10-csi0", interface="mipi_csi", fields="dt"
        )
        self.assertEqual(rc_csi, 0)
        self.assertIn("occ-ioexp-pca9535", {pr["id"] for pr in csi_dt["data"]["board_resources"]["prerequisites"]})

        # 6. Branchless pipeline emits {vendor, edge} dt_label dicts when stages diverge
        dp_dt, rc_dp = cli.run_lookup(self.catalog, board="recomputer-rk3576-devkit", target="j17-usbc-otg", fields="dt")
        self.assertEqual(rc_dp, 0)
        dp_stages = dp_dt["data"]["pipelines"][0]["stages"]
        self.assertTrue(any(isinstance(s.get("dt_label"), dict) and s["dt_label"].get("edge") == "&dp0_out" for s in dp_stages))

        # 7. --branch edge excludes vendor-probe.json; branchless dt keeps branch-keyed observation_hints
        edge_dt, rc_ed = cli.run_lookup(self.catalog, board="recomputer-rk3576-devkit", branch="edge", fields="dt")
        self.assertEqual(rc_ed, 0)
        self.assertFalse(any("vendor-probe" in s.get("path_or_url", "") for s in edge_dt["sources"]))
        uart_dt, rc_udt = cli.run_lookup(
            self.catalog, board="recomputer-rk3576-devkit", target="j3-40pin", interface="uart", fields="dt"
        )
        self.assertEqual(rc_udt, 0)
        u0 = next(c for c in uart_dt["data"]["controllers"] if c["id"] == "uart0")
        self.assertIn("vendor", u0.get("observation_hints", {}))
        self.assertNotIn("chardev_hint", u0)

        # 8. --target gpu --fields all has empty conflict_groups and scoped power rails
        gpu_all, rc_ga = cli.run_lookup(self.catalog, board="recomputer-rk3588-devkit", target="gpu", fields="all")
        self.assertEqual(rc_ga, 0)
        self.assertEqual(gpu_all["data"]["pins"]["conflict_groups"], [])
        gpu_rails = {r["id"] for r in gpu_all["data"]["power"]["dvfs_rails"] + gpu_all["data"]["power"]["switched_peripheral_rails"]}
        self.assertEqual(gpu_rails, {"vdd-gpu-s0"})

        # 9. j21-mpcie & j23-mpcie --fields all <= 40960 B with 0 _budget_notice
        for bid, tid in (("recomputer-rk3576-devkit", "j21-mpcie"), ("recomputer-rk3588-devkit", "j23-mpcie")):
            mp_all, rc_ma = cli.run_lookup(self.catalog, board=bid, target=tid, fields="all")
            self.assertEqual(rc_ma, 0)
            self.assertNotIn("_budget_notice", mp_all["data"])
            self.assertLessEqual(cli._json_bytes(mp_all), cli.BROAD_MAX_BYTES)

        # 10. Unscoped compaction never deletes functions, dt_pinctrl, or mux_group
        j2_pins_env, rc_j2 = cli.run_lookup(self.catalog, board="recomputer-rk3588-devkit", target="j2-40pin", fields="pins")
        self.assertEqual(rc_j2, 0)
        compacted_unscoped = cli.compact_response(
            j2_pins_env,
            2000,
            matched_conn_ids={"j2-40pin"},
            requested_interface=None,
            matched_mod_labels=set(),
            has_target_or_iface_scope=True,
        )
        orig_funcs = [p.get("functions") for p in j2_pins_env["data"]["connectors"][0]["pins"]]
        new_funcs = [p.get("functions") for p in compacted_unscoped["data"]["connectors"][0]["pins"]]
        self.assertEqual(new_funcs, orig_funcs)


if __name__ == "__main__":
    unittest.main()
