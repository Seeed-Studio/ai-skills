"""Pure-stdlib package, 6-topic contract, and comparative eval tests for seeed-rk-peripherals.

Runs cleanly under `python3 -I -S -m unittest discover -s skills/seeed-rk-peripherals/tests -v`.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import sysconfig
import tempfile
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = TESTS_DIR.parent
SKILLS_DIR = SKILL_ROOT.parent
SCRIPTS_DIR = SKILL_ROOT / "scripts"
REFS_DIR = SKILL_ROOT / "references"
EVALS_DIR = SKILL_ROOT / "evals"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _core  # noqa: E402
import maintain  # noqa: E402

EXPECTED_TOPICS = (
    "selection-and-wiring.md",
    "diagnostics-and-handoff.md",
    "gpio-pwm-and-controls.md",
    "serial-and-field-buses.md",
    "media-and-mipi-bringup.md",
    "highspeed-storage-and-net.md",
)

HARDCODED_BOARD_PIN_RE = re.compile(
    r"\b(?:pin\s*[0-9]{1,2}|J[0-9]{1,2}|gpiochip[0-9]+:[0-9]+|recomputer-rk35(?:76|88)-devkit)\b",
    re.I,
)
FIXED_DEV_NODE_RE = re.compile(
    r"/dev/(?:i2c-[0-9]+|spidev[0-9]+\.[0-9]+|gpiochip[0-9]+|ttyS[0-9]+|video[0-9]+|media[0-9]+)|pwmchip[0-9]+"
)
UNSHIPPED_LEAK_RE = re.compile(
    r"(?:armbian-skills/|references/(?:hardware|armbian-build|linux-rockchip)/?)"
)


class TestSkillPackageAndEvals(unittest.TestCase):
    def test_e02_req_13_skill_md_contract_and_maintain_check(self) -> None:
        skill_md = SKILL_ROOT / "SKILL.md"
        self.assertTrue(skill_md.is_file())
        text = skill_md.read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertLessEqual(len(lines), 250, f"SKILL.md exceeded 250-line target ({len(lines)})")

        meta, _body, errs = _core.parse_markdown_frontmatter(text)
        self.assertEqual(errs, [])
        self.assertIsInstance(meta, dict)
        self.assertEqual(meta.get("name"), "seeed-rk-peripherals")
        self.assertTrue(isinstance(meta.get("description"), str) and meta["description"].strip())

        self.assertNotIn("maintain.py", text)
        self.assertNotIn("extract_soc_dtsi.py", text)
        self.assertIsNone(UNSHIPPED_LEAK_RE.search(text))

        for topic in EXPECTED_TOPICS:
            self.assertIn(f"references/{topic}", text)
        self.assertIn("references/SUPPORT.md", text)
        for token in ("cli.py lookup", "cli.py probe", "ambiguous_hard_block", "AD-15", "host_mismatch"):
            self.assertIn(token, text)

        ok, _arch, topics, errors, warnings, _infos = maintain.run_check(SKILLS_DIR)
        self.assertTrue(ok, f"maintain.run_check failed: {errors}")
        self.assertEqual(warnings, [], f"Expected 0 warnings, got: {warnings}")
        self.assertEqual(len(topics), 6)

    def test_e02_req_14_six_topics_isolation_budget_and_anchors(self) -> None:
        actual_mds = sorted(
            p.name for p in REFS_DIR.glob("*.md") if not _core.is_non_runtime_reference_md(p.name)
        )
        self.assertEqual(actual_mds, sorted(EXPECTED_TOPICS))
        nested_dirs = [p for p in REFS_DIR.iterdir() if p.is_dir()]
        self.assertEqual(nested_dirs, [], "references/ must remain 1-level flat")

        all_text_parts = []
        for fname in EXPECTED_TOPICS:
            fpath = REFS_DIR / fname
            raw = fpath.read_text(encoding="utf-8")
            size_b = len(raw.encode("utf-8"))
            self.assertLessEqual(size_b, 30720, f"{fname} exceeded 30 KB ({size_b} B)")

            meta, _body, fm_errs = _core.parse_markdown_frontmatter(raw)
            self.assertEqual(fm_errs, [], f"{fname}: {fm_errs}")
            self.assertEqual(_core.validate_topic_frontmatter(meta, fname), [])
            self.assertIn("## 应用集成与持续负载", raw, f"{fname} missing E01 anchor")

            self.assertIsNone(
                HARDCODED_BOARD_PIN_RE.search(raw),
                f"{fname} contains hardcoded board pin/id: {HARDCODED_BOARD_PIN_RE.findall(raw)}",
            )
            self.assertIsNone(
                FIXED_DEV_NODE_RE.search(raw),
                f"{fname} contains fixed /dev/* number: {FIXED_DEV_NODE_RE.findall(raw)}",
            )
            self.assertIsNone(
                UNSHIPPED_LEAK_RE.search(raw),
                f"{fname} leaks unshipped repo-root path",
            )
            all_text_parts.append(raw)

        combined = "\n".join(all_text_parts)
        for req_concept in (
            "vendor",
            "edge",
            "overlays=",
            "user_overlays=",
            "armbian-add-overlay",
            "linux-headers",
            "cpp",
            "--fields power",
            "board_resources.prerequisites",
            "prerequisite_summary",
            "hardware_condition",
            "dtb_state",
            "required_configs",
            "rockchip,camera-module-index",
            "rockchip,camera-module-facing",
            "rockchip,camera-module-name",
            "rockchip,camera-module-lens-name",
            "simple-audio-card",
            "linux,spdif-dit",
            "vop2_vp",
            "combphy",
            "overlay_error",
            "signed_fit",
            "__symbols__",
            "target_identity",
            "verified_changes",
            "hardware_constraints_ref",
            "verification_transaction",
            "stimulus",
            "command_or_entry",
            "expected_external_observation",
        ):
            self.assertIn(req_concept, combined, f"6 topics missing required concept '{req_concept}'")

        # catalog.json connectors_index[*].related_topics must be populated & valid
        catalog = _core.load_catalog(SKILL_ROOT)
        for ci in catalog["connectors_index"]:
            rtopics = ci.get("related_topics", [])
            self.assertTrue(len(rtopics) >= 1, f"{ci['board']}:{ci['connector_id']} missing related_topics")
            for rt in rtopics:
                self.assertRegex(rt, r"^references/[a-z0-9-]+\.md$")
                self.assertTrue((SKILL_ROOT / rt).is_file())

    def test_e02_req_15_19_evals_isolation_and_baseline_gate(self) -> None:
        # 1. grade_evals.py must be stdlib-only
        tree = ast.parse((EVALS_DIR / "grade_evals.py").read_text(encoding="utf-8"))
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
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    self.assertIn(top, stdlib_names, f"Non-stdlib import '{top}' in grade_evals.py")
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                self.assertIn(top, stdlib_names, f"Non-stdlib import '{top}' in grade_evals.py")

        # 2. evals.json covers 8 cases including UJ-1/2/5/11/15, sibling isolation, 4-tier, AD-15
        evals_doc = json.loads((EVALS_DIR / "evals.json").read_text(encoding="utf-8"))
        self.assertEqual(len(evals_doc["cases"]), 8)
        journeys = {c["journey"] for c in evals_doc["cases"]}
        self.assertTrue({"UJ-1", "UJ-2", "UJ-5", "UJ-11", "UJ-15", "E02-REQ-15a", "E02-REQ-19", "UJ-4"}.issubset(journeys))

        # 3. Staging excludes maintainer scripts and repo-root /references/
        with tempfile.TemporaryDirectory() as td:
            stage_proc = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    str(EVALS_DIR / "grade_evals.py"),
                    "--stage",
                    str(Path(td) / "stage"),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(stage_proc.returncode, 0, stage_proc.stderr or stage_proc.stdout)
            info = json.loads(stage_proc.stdout)
            en_dir = Path(info["enabled_skill_dir"])
            dis_dir = Path(info["disabled_dir"])
            self.assertTrue((en_dir / "SKILL.md").is_file())
            self.assertFalse((en_dir / "scripts" / "maintain.py").exists())
            self.assertFalse((en_dir / "scripts" / "extract_soc_dtsi.py").exists())
            self.assertEqual(list(en_dir.rglob("*.zh-CN.md")), [])
            self.assertEqual(list(dis_dir.iterdir()), [])

        # 4. Deterministic grading passes on results.json under python3 -I -S
        with tempfile.TemporaryDirectory() as td:
            tmp_report = Path(td) / "report.md"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    str(EVALS_DIR / "grade_evals.py"),
                    "--grade",
                    str(EVALS_DIR / "results.json"),
                    "--report",
                    str(tmp_report),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            summary = json.loads(proc.stdout)
            self.assertTrue(summary["gate_passed"])
            self.assertGreaterEqual(summary["enabled_completion_rate"], summary["disabled_completion_rate"])
            self.assertEqual(summary["enabled_critical_errors"], 0)
            self.assertEqual(summary["isolation_violations_total"], 0)
            self.assertLessEqual(summary["max_static_bytes"], 51200)
            self.assertLessEqual(summary["max_cli_calls"], 3)

        report_text = (EVALS_DIR / "baseline-report.md").read_text(encoding="utf-8")
        self.assertIn("OQ-4", report_text)
        self.assertIn("`PASS`", report_text)

    def test_zh_cn_companion_docs_ignored_by_runtime_and_eval_staging(self) -> None:
        self.assertTrue(_core.is_non_runtime_reference_md("SUPPORT.md"))
        self.assertTrue(_core.is_non_runtime_reference_md("SKILL.zh-CN.md"))
        self.assertTrue(_core.is_non_runtime_reference_md("selection-and-wiring.zh-CN.md"))
        self.assertFalse(_core.is_non_runtime_reference_md("selection-and-wiring.md"))

        import importlib.util

        spec = importlib.util.spec_from_file_location("grade_evals", EVALS_DIR / "grade_evals.py")
        self.assertIsNotNone(spec)
        assert spec is not None and spec.loader is not None
        grade_evals = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(grade_evals)

        sample_topic = (REFS_DIR / "selection-and-wiring.md").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            synth_skill = root / "synth-skill"
            synth_refs = synth_skill / "references"
            synth_scripts = synth_skill / "scripts"
            synth_refs.mkdir(parents=True)
            synth_scripts.mkdir(parents=True)

            (synth_skill / "SKILL.md").write_text("---\nname: synth\ndescription: test\n---\n", encoding="utf-8")
            (synth_skill / "SKILL.zh-CN.md").write_text("# 中文入口\n", encoding="utf-8")
            (synth_refs / "selection-and-wiring.md").write_text(sample_topic, encoding="utf-8")
            (synth_refs / "selection-and-wiring.zh-CN.md").write_text("# 中文参考\n", encoding="utf-8")
            (synth_refs / "SUPPORT.md").write_text("# Support\n", encoding="utf-8")
            (synth_scripts / "cli.py").write_text("# cli\n", encoding="utf-8")
            (synth_scripts / "maintain.py").write_text("# maintain\n", encoding="utf-8")

            topics, errs = _core.load_topics(synth_skill)
            self.assertEqual(errs, [])
            self.assertEqual([t["path"] for t in topics], ["references/selection-and-wiring.md"])

            matched = _core._match_topics_for_interfaces(["i2c"], topics)
            self.assertEqual(matched, ["references/selection-and-wiring.md"])

            stage_dir = root / "stage"
            orig_skill_root = grade_evals.SKILL_ROOT
            try:
                grade_evals.SKILL_ROOT = synth_skill
                info = grade_evals.stage_isolated_workspaces(stage_dir)
            finally:
                grade_evals.SKILL_ROOT = orig_skill_root

            staged_enabled = Path(info["enabled_skill_dir"])
            self.assertTrue((staged_enabled / "SKILL.md").is_file())
            self.assertTrue((staged_enabled / "references" / "selection-and-wiring.md").is_file())
            self.assertEqual(list(staged_enabled.rglob("*.zh-CN.md")), [])
            self.assertFalse((staged_enabled / "scripts" / "maintain.py").exists())


if __name__ == "__main__":
    unittest.main()
