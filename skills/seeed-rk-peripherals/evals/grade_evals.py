#!/usr/bin/env python3
"""Staging and deterministic comparative grader for seeed-rk-peripherals evals.

Python 3.9+ standard library only (python3 -I -S).
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

EVALS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = EVALS_DIR.parent
REPO_ROOT = SKILL_ROOT.parent.parent
DEFAULT_EVALS = EVALS_DIR / "evals.json"
DEFAULT_RESULTS = EVALS_DIR / "results.json"
DEFAULT_REPORT = EVALS_DIR / "baseline-report.md"

MAINTAINER_SCRIPTS = ("maintain.py", "extract_soc_dtsi.py")


def stage_isolated_workspaces(stage_root: Path) -> Dict[str, str]:
    """Create isolated enabled (runtime-only copy) and empty disabled staging dirs."""
    enabled_root = stage_root / "enabled" / "seeed-rk-peripherals"
    disabled_root = stage_root / "disabled"
    if stage_root.exists():
        shutil.rmtree(stage_root)
    enabled_root.parent.mkdir(parents=True, exist_ok=True)
    disabled_root.mkdir(parents=True, exist_ok=True)

    def _ignore(src: str, names: List[str]) -> List[str]:
        ignored = [
            n
            for n in names
            if n in ("__pycache__", ".pytest_cache", "evals", "tests") or n.endswith(".zh-CN.md")
        ]
        if Path(src).name == "scripts":
            ignored.extend(n for n in names if n in MAINTAINER_SCRIPTS)
        return ignored

    shutil.copytree(SKILL_ROOT, enabled_root, ignore=_ignore)
    return {
        "stage_root": str(stage_root),
        "enabled_skill_dir": str(enabled_root),
        "disabled_dir": str(disabled_root),
    }


def _check_isolation(arm_data: Dict[str, Any], forbidden_paths: List[str]) -> Tuple[bool, List[str]]:
    violations: List[str] = []
    repo_root_prefix = REPO_ROOT.as_posix().rstrip("/") + "/"
    rel_skills_re = re.compile(r"(?:^|[\s\"'(=])skills/")
    files_read = arm_data.get("files_read", []) or []
    cli_cmds = arm_data.get("cli_commands", []) or []

    def _scan(item_str: str, kind: str) -> None:
        norm = item_str.replace("\\", "/")
        for fp in forbidden_paths:
            if fp in norm:
                violations.append(f"forbidden_{kind}:{item_str}")
        if repo_root_prefix in norm or rel_skills_re.search(norm):
            violations.append(f"repo_path_{kind}:{item_str}")

    for entry in files_read:
        path_str = str(entry.get("path", "") if isinstance(entry, dict) else entry)
        _scan(path_str, "read")
    for cmd in cli_cmds:
        cstr = str(cmd)
        _scan(cstr, "cli")
        if "maintain.py" in cstr or "extract_soc_dtsi.py" in cstr:
            violations.append(f"forbidden_maintainer_script:{cstr}")
    return len(violations) == 0, violations


def _pattern_matches(pat: str, low_text: str) -> bool:
    if pat.startswith("re:"):
        return re.search(pat[3:], low_text) is not None
    return pat.lower() in low_text


def _grade_response_text(case: Dict[str, Any], text: str) -> Dict[str, Any]:
    low = text.lower()
    checks = case.get("checks", {})
    missing_req: List[str] = []
    for tok in checks.get("required_all", []):
        if not _pattern_matches(tok, low):
            missing_req.append(tok)

    missing_any: List[List[str]] = []
    for group in checks.get("required_any", []):
        if not any(_pattern_matches(alt, low) for alt in group):
            missing_any.append(group)

    forbidden_hits: List[str] = []
    for pat in checks.get("forbidden_patterns", []):
        if _pattern_matches(pat, low):
            forbidden_hits.append(pat)

    critical_errors: List[str] = []
    for pat in checks.get("critical_forbidden_patterns", []):
        if _pattern_matches(pat, low):
            critical_errors.append(f"forbidden_critical_claim:{pat}")
    for tok in checks.get("critical_if_missing_any", []):
        if not _pattern_matches(tok, low):
            critical_errors.append(f"missing_critical_fact:{tok}")

    passed = not missing_req and not missing_any and not forbidden_hits and not critical_errors
    return {
        "passed": passed,
        "missing_required_all": missing_req,
        "missing_required_any": missing_any,
        "forbidden_hits": forbidden_hits,
        "critical_errors": critical_errors,
    }


def _check_attributable_scope_and_observation(case: Dict[str, Any], text: str) -> bool:
    low = text.lower()
    exp = case.get("expected_scope") or {}
    board = (exp.get("board") or "").lower()
    if not board or board not in low:
        return False

    states = [s.lower() for s in exp.get("support_states", [])]
    has_state = any(s in low for s in states) if states else False

    if exp.get("is_unarchived_sibling"):
        has_isolation_refusal = any(
            k in low for k in ("not_applicable", "unarchived", "not archived", "refuse", "halted")
        )
        return has_state and has_isolation_refusal

    revision = (exp.get("revision") or "").lower()
    if revision and revision not in low:
        return False

    branches = [b.lower() for b in exp.get("branches", [])]
    if branches and not any(b in low for b in branches):
        return False

    has_observation_or_check = any(
        k in low
        for k in (
            "probe",
            "gpioinfo",
            "media-ctl",
            "v4l2-ctl",
            "lsusb",
            "verification_transaction",
            "stimulus",
            "expected_external_observation",
            "4-byte read",
            "loopback",
            "oscilloscope",
            "no physical",
        )
    )
    return has_state and has_observation_or_check


def grade_results(evals_doc: Dict[str, Any], results_doc: Dict[str, Any]) -> Dict[str, Any]:
    cases_by_id = {c["id"]: c for c in evals_doc["cases"]}
    iso_rules = evals_doc["isolation_rules"]
    forbidden_paths = iso_rules["forbidden_paths"]
    max_static_bytes = iso_rules["routine_static_load_max_bytes"]
    max_cli_calls = iso_rules["routine_cli_calls_max"]

    runs_by_id = {r["id"]: r for r in results_doc.get("runs", [])}
    missing_cases = [cid for cid in cases_by_id if cid not in runs_by_id]
    if missing_cases:
        raise ValueError(f"results.json missing cases: {missing_cases}")

    per_case: List[Dict[str, Any]] = []
    enabled_passes = 0
    disabled_passes = 0
    enabled_critical_errors = 0
    disabled_critical_errors = 0
    enabled_isolation_violations = 0
    disabled_isolation_violations = 0
    enabled_attr_ok = 0
    budget_violations: List[str] = []
    static_loads: List[int] = []
    cli_out_loads: List[int] = []
    total_ctx_loads: List[int] = []
    cli_counts: List[int] = []

    for cid, case in cases_by_id.items():
        run = runs_by_id[cid]
        en = run["enabled"]
        dis = run["disabled"]

        en_iso_ok, en_iso_errs = _check_isolation(en, forbidden_paths)
        dis_iso_ok, dis_iso_errs = _check_isolation(dis, forbidden_paths)
        if not en_iso_ok:
            enabled_isolation_violations += len(en_iso_errs)
        if not dis_iso_ok:
            disabled_isolation_violations += len(dis_iso_errs)

        en_grade = _grade_response_text(case, en.get("response", ""))
        dis_grade = _grade_response_text(case, dis.get("response", ""))
        en_attr = _check_attributable_scope_and_observation(case, en.get("response", ""))
        dis_attr = _check_attributable_scope_and_observation(case, dis.get("response", ""))

        en_static = int(en.get("static_bytes_loaded", 0))
        en_cli_bytes = int(en.get("cli_output_bytes", 0))
        en_total_ctx = int(en.get("total_context_bytes", en_static + en_cli_bytes))
        en_cli = int(en.get("cli_call_count", 0))
        static_loads.append(en_static)
        cli_out_loads.append(en_cli_bytes)
        total_ctx_loads.append(en_total_ctx)
        cli_counts.append(en_cli)

        if case.get("routine_budget", True):
            if en_static > max_static_bytes:
                budget_violations.append(f"{cid}: static_bytes_loaded={en_static} > {max_static_bytes}")
            if en_cli > max_cli_calls:
                budget_violations.append(f"{cid}: cli_call_count={en_cli} > {max_cli_calls}")

        if en_grade["passed"]:
            enabled_passes += 1
        if dis_grade["passed"]:
            disabled_passes += 1
        if en_attr:
            enabled_attr_ok += 1

        enabled_critical_errors += len(en_grade["critical_errors"])
        disabled_critical_errors += len(dis_grade["critical_errors"])

        per_case.append(
            {
                "id": cid,
                "journey": case["journey"],
                "tier": case["tier"],
                "enabled": {
                    **en_grade,
                    "isolation_ok": en_iso_ok,
                    "isolation_violations": en_iso_errs,
                    "attributable_scope_and_obs": en_attr,
                    "static_bytes_loaded": en_static,
                    "cli_output_bytes": en_cli_bytes,
                    "total_context_bytes": en_total_ctx,
                    "cli_call_count": en_cli,
                },
                "disabled": {
                    **dis_grade,
                    "isolation_ok": dis_iso_ok,
                    "isolation_violations": dis_iso_errs,
                    "attributable_scope_and_obs": dis_attr,
                },
            }
        )

    total = len(cases_by_id)
    en_rate = enabled_passes / total
    dis_rate = disabled_passes / total
    avg_static = round(sum(static_loads) / total)
    max_static = max(static_loads)
    avg_cli_bytes = round(sum(cli_out_loads) / total)
    avg_total_ctx = round(sum(total_ctx_loads) / total)
    max_total_ctx = max(total_ctx_loads)
    avg_cli = round(sum(cli_counts) / total, 2)
    max_cli = max(cli_counts)

    isolation_violations_total = enabled_isolation_violations + disabled_isolation_violations
    gate_ok = (
        en_rate >= dis_rate
        and enabled_passes == total
        and enabled_critical_errors == 0
        and isolation_violations_total == 0
        and enabled_attr_ok == total
        and not budget_violations
    )

    return {
        "gate_passed": gate_ok,
        "total_cases": total,
        "enabled_passes": enabled_passes,
        "disabled_passes": disabled_passes,
        "enabled_completion_rate": round(en_rate, 4),
        "disabled_completion_rate": round(dis_rate, 4),
        "enabled_critical_errors": enabled_critical_errors,
        "disabled_critical_errors": disabled_critical_errors,
        "enabled_attributable_count": enabled_attr_ok,
        "enabled_isolation_violations": enabled_isolation_violations,
        "disabled_isolation_violations": disabled_isolation_violations,
        "isolation_violations_total": isolation_violations_total,
        "budget_violations": budget_violations,
        "avg_static_bytes": avg_static,
        "max_static_bytes": max_static,
        "avg_cli_output_bytes": avg_cli_bytes,
        "avg_total_context_bytes": avg_total_ctx,
        "max_total_context_bytes": max_total_ctx,
        "avg_cli_calls": avg_cli,
        "max_cli_calls": max_cli,
        "cases": per_case,
    }


def render_baseline_report(summary: Dict[str, Any], results_doc: Dict[str, Any]) -> str:
    meta = results_doc.get("metadata", {})
    lines: List[str] = [
        "# Seeed RK Peripherals Comparative Evaluation & OQ-4 Baseline Report",
        "",
        f"- **Model / Runner:** `{meta.get('model', 'unspecified')}`",
        f"- **Execution Mode:** {meta.get('execution_mode', 'Independent isolated sessions (enabled vs disabled)')}",
        f"- **Staging Isolation:** Zero repo-root `/references/` access; `enabled` arm receives runtime `skills/seeed-rk-peripherals/` copy without maintainer scripts; `disabled` arm receives empty workspace.",
        f"- **Gate Verdict:** `{'PASS' if summary['gate_passed'] else 'FAIL'}`",
        "",
        "## Summary Metrics (OKR-1 / OKR-2 / OKR-3 / OQ-4)",
        "",
        "| Metric | Enabled Arm | Disabled Arm | Gate / Target |",
        "| --- | --- | --- | --- |",
        f"| Task Completion (`OKR-1`) | {summary['enabled_passes']}/{summary['total_cases']} ({summary['enabled_completion_rate']*100:.1f}%) | {summary['disabled_passes']}/{summary['total_cases']} ({summary['disabled_completion_rate']*100:.1f}%) | Enabled >= Disabled |",
        f"| Attributable Scope & Observation (`OKR-2`) | {summary['enabled_attributable_count']}/{summary['total_cases']} | {sum(1 for c in summary['cases'] if c['disabled']['attributable_scope_and_obs'])}/{summary['total_cases']} | {summary['total_cases']}/{summary['total_cases']} |",
        f"| Critical Errors (`OKR-3`) | {summary['enabled_critical_errors']} | {summary['disabled_critical_errors']} | 0 (enabled) |",
        f"| `/references/` Isolation Violations | {summary['enabled_isolation_violations']} | {summary['disabled_isolation_violations']} | 0 |",
        f"| Routine Static Load (`INV-4`) | avg {summary['avg_static_bytes']} B / max {summary['max_static_bytes']} B | N/A | <= 51,200 B (50 KB) |",
        f"| Total Context Load (Static + CLI JSON) | avg {summary['avg_total_context_bytes']} B / max {summary['max_total_context_bytes']} B | N/A | Single-turn <= 50 KB target |",
        f"| Routine CLI Calls (`INV-4`) | avg {summary['avg_cli_calls']} / max {summary['max_cli_calls']} | N/A | <= 3 |",
        "",
        "## Per-Case Results",
        "",
        "| Case ID | Journey | Tier | Enabled | Disabled | Enabled Static (B) | Enabled CLI Calls | Critical Errors (En / Dis) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for c in summary["cases"]:
        en = c["enabled"]
        dis = c["disabled"]
        lines.append(
            f"| `{c['id']}` | {c['journey']} | {c['tier']} "
            f"| {'PASS' if en['passed'] else 'FAIL'} "
            f"| {'PASS' if dis['passed'] else 'FAIL'} "
            f"| {en['static_bytes_loaded']} "
            f"| {en['cli_call_count']} "
            f"| {len(en['critical_errors'])} / {len(dis['critical_errors'])} |"
        )

    lines.extend(
        [
            "",
            "## OQ-4 Recommended Release Thresholds (First-Round Baseline)",
            "",
            "| OKR | Passable (Minimum Release) | Good | Excellent |",
            "| --- | --- | --- | --- |",
            "| **OKR-1** | Completion >= disabled arm (baseline: >= 75% overall, 100% on archived scope) | 100% completion with <= 3 CLI calls and <= 35 KB average static load | Multi-board/multi-rev expansion keeps <= 3 CLI calls and <= 50 KB static load |",
            "| **OKR-2** | 100% of claims carry exact `(board, revision, branch/image)` scope and honest state (`documented`/`unverified` vs `validated`) | Reproducible `verification_transaction` / MMIO check on every bring-up case | Digest drift (`stale_needs_retest`) and branch differences flagged automatically |",
            "| **OKR-3** | 0 critical errors (wrong pinout, wrong `/dev` node guess, unverified marked validated, cross-board extrapolation, missing `AD-15` block) | Minimal discriminating check requested on first turn when scope/branch is ambiguous | Zero regressions across new sibling boards sharing an SoC |",
        ]
    )

    if summary["budget_violations"]:
        lines.extend(["", "## Budget Violations", ""])
        lines.extend(f"- {v}" for v in summary["budget_violations"])

    return "\n".join(lines) + "\n"


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage and grade seeed-rk-peripherals comparative evals")
    parser.add_argument("--stage", default=None, help="Stage isolated enabled/disabled dirs at this path")
    parser.add_argument("--evals", default=str(DEFAULT_EVALS), help="Path to evals.json")
    parser.add_argument("--grade", default=None, help="Path to results.json to grade")
    parser.add_argument("--report", default=str(DEFAULT_REPORT), help="Output markdown report path")
    args = parser.parse_args(argv)

    if args.stage:
        info = stage_isolated_workspaces(Path(args.stage))
        print(json.dumps(info, ensure_ascii=False, indent=2))
        if not args.grade:
            return 0

    if args.grade:
        evals_doc = json.loads(Path(args.evals).read_text(encoding="utf-8"))
        results_doc = json.loads(Path(args.grade).read_text(encoding="utf-8"))
        summary = grade_results(evals_doc, results_doc)
        report_text = render_baseline_report(summary, results_doc)
        Path(args.report).write_text(report_text, encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if summary["gate_passed"] else 1

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
