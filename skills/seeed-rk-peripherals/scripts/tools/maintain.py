#!/usr/bin/env python3
"""Maintainer CLI for seeed-rk-peripherals v2.0.0: build and check.

Pure Python >= 3.11 standard library only (not exposed to runtime SKILL.md).
Implements E02-REQ-08, E02-REQ-08a, E02-REQ-12, E02-REQ-13, E02-REQ-13a,
E02-REQ-13b, E02-REQ-13c, AD-21, AD-22, AD-27, OKR-1, OKR-2, OKR-3.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import random
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

TOOLS_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import cli  # noqa: E402
import compiler  # noqa: E402
import extract_board  # noqa: E402
import extract_soc  # noqa: E402
import schema  # noqa: E402

TOPIC_MAX_BYTES = 30720
SKILL_MD_MAX_LINES = 500
SKILL_MD_TARGET_LINES = 250
MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")

SKILL_MD_FORBIDDEN_MENTIONS: Tuple[str, ...] = (
    "scripts/tools/",
    "maintain.py",
    "extract_soc.py",
    "extract_board.py",
    "extract_soc_dtsi.py",
    "armbian-skills/",
    "_core.py",
    "_xml_archive.py",
    "_dt_graph.py",
    "_probe.py",
)

LEGACY_PROTOTYPE_FILES: Tuple[str, ...] = (
    "scripts/_core.py",
    "scripts/_xml_archive.py",
    "scripts/_dt_graph.py",
    "scripts/_probe.py",
    "scripts/maintain.py",
    "scripts/extract_soc_dtsi.py",
)


def _slugify_heading(text: str) -> str:
    s = text.strip().lower()
    s = re.sub(r"[`*_~]", "", s)
    s = re.sub(r"[^\w\s-]", "", s, flags=re.UNICODE)
    s = re.sub(r"\s+", "-", s)
    return s


def extract_heading_anchors(md_text: str) -> Set[str]:
    anchors: Set[str] = set()
    counts: Dict[str, int] = {}
    in_code = False
    for line in md_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        m = HEADING_RE.match(line)
        if not m:
            continue
        base = _slugify_heading(m.group(2))
        if not base:
            continue
        idx = counts.get(base, 0)
        counts[base] = idx + 1
        anchors.add(base if idx == 0 else f"{base}-{idx}")
    return anchors


def _check_skill_md(
    skill_dir: Path,
    skill_name: str,
    errors: List[str],
    warnings: List[str],
    *,
    strict_v2: bool,
) -> None:
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        errors.append(f"{skill_name}/SKILL.md: missing SKILL.md")
        return
    text = skill_md.read_text(encoding="utf-8")
    lines = text.splitlines()
    rel = f"{skill_name}/SKILL.md"

    if len(lines) > SKILL_MD_MAX_LINES:
        errors.append(f"{rel}: {len(lines)} lines exceeds hard limit of {SKILL_MD_MAX_LINES} lines")
    elif len(lines) > SKILL_MD_TARGET_LINES:
        warnings.append(f"{rel}: {len(lines)} lines exceeds target of {SKILL_MD_TARGET_LINES} lines")

    meta, _body, fm_errs = compiler.parse_markdown_frontmatter(text)
    if fm_errs:
        errors.extend(f"{rel}: {e}" for e in fm_errs)
    elif isinstance(meta, dict):
        for req in ("name", "description"):
            val = meta.get(req)
            if not isinstance(val, str) or not val.strip():
                errors.append(f"{rel}: frontmatter missing required '{req}'")

    if strict_v2:
        for tok in SKILL_MD_FORBIDDEN_MENTIONS:
            if tok in text:
                errors.append(f"{rel}: forbidden mention '{tok}' in runtime SKILL.md")
    elif "armbian-skills/" in text:
        errors.append(f"{rel}: must not reference deprecated armbian-skills/")

    anchor_cache: Dict[Path, Set[str]] = {}
    for m in MD_LINK_RE.finditer(text):
        target = m.group(1).strip()
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        path_part, _, anchor = target.partition("#")
        if not path_part.startswith("references/"):
            continue
        sub_parts = Path(path_part).parts
        if len(sub_parts) != 2 or not path_part.endswith(".md"):
            errors.append(f"{rel}: reference link '{target}' must be single-level references/<topic>.md")
            continue
        target_path = skill_dir / path_part
        if not target_path.is_file():
            if path_part == "references/SUPPORT.md" and skill_name == "seeed-rk-peripherals":
                continue
            errors.append(f"{rel}: broken reference link '{target}' (file not found)")
            continue
        if anchor:
            if target_path not in anchor_cache:
                anchor_cache[target_path] = extract_heading_anchors(
                    target_path.read_text(encoding="utf-8")
                )
            if anchor.lower() not in anchor_cache[target_path]:
                errors.append(f"{rel}: broken anchor '#{anchor}' in '{path_part}'")


def _check_references_dir(
    skill_dir: Path,
    skill_name: str,
    schemas_dir: Path,
    errors: List[str],
) -> List[Dict[str, Any]]:
    refs_dir = skill_dir / "references"
    if not refs_dir.is_dir():
        return []

    for nested in sorted(refs_dir.rglob("*.md")):
        if nested.parent != refs_dir:
            rel = nested.relative_to(skill_dir).as_posix()
            errors.append(f"{skill_name}/{rel}: references/ must be flat single-level")

    for zh in sorted(skill_dir.rglob("*.zh-CN.md")):
        rel = zh.relative_to(skill_dir).as_posix()
        errors.append(f"{skill_name}/{rel}: localized *.zh-CN.md must be removed (AD-20)")

    topics, topic_errs = compiler.load_topics(skill_dir, schemas_dir)
    errors.extend(f"{skill_name}/{e}" for e in topic_errs)

    for t in topics:
        rel = f"{skill_name}/{t['path']}"
        meta = t.get("meta", {})
        if meta.get("skill") and meta.get("skill") != skill_name:
            errors.append(
                f"{rel}: frontmatter skill='{meta.get('skill')}' does not match directory '{skill_name}'"
            )
        if t["size_bytes"] > TOPIC_MAX_BYTES:
            errors.append(f"{rel}: size {t['size_bytes']} B exceeds {TOPIC_MAX_BYTES} B budget")
        full_path = skill_dir / t["path"]
        body = full_path.read_text(encoding="utf-8")
        if "armbian-skills/" in body:
            errors.append(f"{rel}: must not reference deprecated armbian-skills/")
        for m in MD_LINK_RE.finditer(body):
            target = m.group(1).strip()
            if target.startswith("#"):
                anchors = extract_heading_anchors(body)
                if target[1:].lower() not in anchors:
                    errors.append(f"{rel}: broken local anchor '{target}'")
    return topics


def _check_evals_isolation(peri_dir: Path, errors: List[str]) -> None:
    evals_dir = peri_dir / "evals"
    if not evals_dir.is_dir():
        return
    grade_py = evals_dir / "grade_evals.py"
    if grade_py.is_file():
        try:
            tree = ast.parse(grade_py.read_text(encoding="utf-8"), filename=str(grade_py))
        except SyntaxError as exc:
            errors.append(f"evals/grade_evals.py: syntax error: {exc}")
            return
        allowed_stdlib = frozenset(sys.stdlib_module_names)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top not in allowed_stdlib:
                        errors.append(f"evals/grade_evals.py:{node.lineno}: non-stdlib import '{alias.name}'")
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                if top not in allowed_stdlib:
                    errors.append(f"evals/grade_evals.py:{node.lineno}: non-stdlib import '{node.module}'")
    evals_json = evals_dir / "evals.json"
    if evals_json.is_file():
        try:
            doc = json.loads(evals_json.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"evals/evals.json: invalid JSON: {exc}")
            return
        iso = doc.get("isolation_rules", {})
        if iso.get("forbid_repo_references") is not True:
            errors.append("evals/evals.json: isolation_rules.forbid_repo_references must be true")


def simulate_query_space(
    catalog: Dict[str, Any],
    *,
    infos_out: Optional[List[str]] = None,
) -> List[str]:
    """Enumerate full query space across boards/revs/branches/targets/interfaces/fields and enforce budgets."""
    errors: List[str] = []

    def _assert_ok_budget(
        resp: Dict[str, Any],
        exit_code: int,
        cap: int,
        label: str,
    ) -> None:
        if exit_code != 0 or resp.get("status") != "ok":
            errors.append(f"query-space {label}: unexpected status={resp.get('status')} code={resp.get('code')} exit={exit_code}")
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
                # Unscoped board-wide --fields pins: measure and log exact byte count in infos_out
                resp_pins, rc_pins = cli.run_lookup(catalog, board=bid, revision=rev, branch=br, fields="pins")
                if rc_pins != 0 or resp_pins.get("status") != "ok":
                    errors.append(
                        f"query-space {bid}/{rev} br={br} fields=pins: unexpected status={resp_pins.get('status')} exit={rc_pins}"
                    )
                elif infos_out is not None:
                    nbytes = cli._json_bytes(resp_pins)
                    infos_out.append(
                        f"unscoped board-wide pins {bid}/{rev} br={br}: {nbytes} B (broad cap {cli.BROAD_MAX_BYTES} B)"
                    )

                # Board-wide slices (summary <= 40960 B; narrow slices <= 15360 B)
                for fld, cap in (
                    ("summary", cli.BROAD_MAX_BYTES),
                    ("power", cli.TARGETED_MAX_BYTES),
                    ("system-traits", cli.TARGETED_MAX_BYTES),
                    ("occupied", cli.TARGETED_MAX_BYTES),
                    ("modules", cli.TARGETED_MAX_BYTES),
                ):
                    resp, rc = cli.run_lookup(catalog, board=bid, revision=rev, branch=br, fields=fld)
                    _assert_ok_budget(resp, rc, cap, f"{bid}/{rev} br={br} fields={fld}")

                # Board-wide per-interface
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

                # Per-target queries
                for tid, target in targets.items():
                    tkind = target.get("target_kind")
                    if tkind == "internal_module":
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


def _check_upstream_parity(peri_dir: Path, upstream_dir: Path) -> List[str]:
    """Pure-stdlib upstream parity: schematic/PDF existence + SHA-256 + deterministic XML re-extraction."""
    data_dir = peri_dir / "assets" / "data"
    schemas_dir = peri_dir / "assets" / "schemas"
    errors = schema.check_upstream_source_files(data_dir, upstream_dir)

    with tempfile.TemporaryDirectory() as td:
        tmp_gen = Path(td) / "generated"
        recipes_dir = data_dir / "inputs" / "recipes"
        for rp in sorted(recipes_dir.glob("soc-*.recipe.xml")):
            try:
                extract_soc.extract_soc_from_recipe(rp, upstream_dir, tmp_gen, schemas_dir)
            except Exception as exc:
                errors.append(f"upstream re-extract failed for {rp.name}: {exc}")
                return errors

        for rp in sorted(recipes_dir.glob("*.recipe.xml")):
            if rp.name.startswith("soc-"):
                continue
            try:
                extract_board.extract_board_from_recipe(rp, upstream_dir, tmp_gen, schemas_dir)
            except Exception as exc:
                errors.append(f"upstream re-extract failed for {rp.name}: {exc}")
                return errors

        for committed in sorted((data_dir / "generated").rglob("*.xml")):
            rel = committed.relative_to(data_dir / "generated")
            rebuilt = tmp_gen / rel
            if not rebuilt.is_file():
                errors.append(f"upstream parity: committed '{rel}' was not regenerated from recipes")
                continue
            h_com = hashlib.sha256(committed.read_bytes()).hexdigest()
            h_reb = hashlib.sha256(rebuilt.read_bytes()).hexdigest()
            if h_com != h_reb:
                errors.append(f"upstream parity mismatch on '{rel}' (committed {h_com} != rebuilt {h_reb})")

        for rebuilt in sorted(tmp_gen.rglob("*.xml")):
            rel = rebuilt.relative_to(tmp_gen)
            committed = data_dir / "generated" / rel
            if not committed.is_file():
                errors.append(f"upstream parity: rebuilt '{rel}' is missing from committed generated/ (uncommitted XML)")

    return errors


def sample_lookup_facts(
    catalog: Dict[str, Any],
    count: int,
    *,
    board_filter: Optional[str] = None,
    seed: int = 42,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Sample N deterministic lookup facts with locatable sources[] for OKR-2 auditing."""
    errors: List[str] = []
    if count <= 0:
        return [], errors

    pool: List[Dict[str, Any]] = []
    boards = catalog.get("boards", {})
    if board_filter and board_filter not in boards:
        return [], [f"--sample-facts board '{board_filter}' not found in catalog"]

    target_boards = [board_filter] if board_filter else sorted(boards.keys())
    for bid in target_boards:
        bdata = boards[bid]
        for rev, rdata in sorted(bdata.get("revisions", {}).items()):
            # Pin facts
            pins_resp, rc = cli.run_lookup(catalog, board=bid, revision=rev, fields="pins")
            if rc == 0:
                srcs = pins_resp.get("sources", [])
                for conn in pins_resp["data"]["connectors"]:
                    for p in conn.get("pins", []):
                        if p.get("endpoint_kind") in ("nc", "gnd"):
                            continue
                        pool.append(
                            {
                                "board": bid,
                                "revision": rev,
                                "kind": "pin",
                                "target": conn["id"],
                                "pin": p["number"],
                                "name": p.get("name") or p.get("net_name"),
                                "endpoint_kind": p["endpoint_kind"],
                                "soc_pad": p.get("soc_pad"),
                                "voltage_mv": p.get("voltage_mv"),
                                "part_limits": p.get("part_limits", []),
                                "sources": srcs,
                            }
                        )
            # Internal module facts
            mods_resp, mrc = cli.run_lookup(catalog, board=bid, revision=rev, fields="modules")
            if mrc == 0:
                msrcs = mods_resp.get("sources", [])
                for m in mods_resp["data"]["internal_modules"]:
                    pool.append(
                        {
                            "board": bid,
                            "revision": rev,
                            "kind": "internal_module",
                            "target": m["id"],
                            "interface": m["interface"],
                            "mmio": m["mmio"],
                            "default_status": m["default_status"],
                            "sources": m.get("sources") or msrcs,
                        }
                    )
            # Power rail facts
            pwr_resp, prc = cli.run_lookup(catalog, board=bid, revision=rev, fields="power")
            if prc == 0:
                psrcs = pwr_resp.get("sources", [])
                for rail in pwr_resp["data"]["dvfs_rails"] + pwr_resp["data"]["switched_peripheral_rails"]:
                    pool.append(
                        {
                            "board": bid,
                            "revision": rev,
                            "kind": "power_rail",
                            "rail_id": rail["id"],
                            "nominal_mv": rail.get("nominal_mv"),
                            "min_mv": rail.get("min_mv"),
                            "max_mv": rail.get("max_mv"),
                            "sources": rail.get("sources") or psrcs,
                        }
                    )

    if not pool:
        return [], ["no facts available for sampling"]

    rng = random.Random(seed)
    if len(pool) >= count:
        sampled = rng.sample(pool, count)
    else:
        sampled = [rng.choice(pool) for _ in range(count)]

    for idx, fact in enumerate(sampled):
        srcs = fact.get("sources", [])
        if not srcs:
            errors.append(f"sampled fact #{idx} ({fact.get('board')}:{fact.get('kind')}) has empty sources[]")
        for s in srcs:
            if not s.get("kind") or not s.get("path_or_url") or not s.get("locator"):
                errors.append(f"sampled fact #{idx} has incomplete source entry: {s}")
    return sampled, errors


def _validate_base(peri_dir: Path, skills_dir: Path) -> Tuple[List[str], List[str], List[str]]:
    errors: List[str] = []
    warnings: List[str] = []
    infos: List[str] = []

    schemas_dir = peri_dir / "assets" / "schemas"
    data_dir = peri_dir / "assets" / "data"

    # Legacy cleanup checks
    for rel_legacy in LEGACY_PROTOTYPE_FILES:
        if (peri_dir / rel_legacy).exists():
            errors.append(f"legacy v1 file still exists: {rel_legacy}")

    # AD-22 layout & closed schemas
    errors.extend(schema.check_data_layout(data_dir))
    errors.extend(schema.validate_all(schemas_dir, data_dir))

    # AST & zero-board-branch gates
    errors.extend(schema.check_cross_skill_isolation(peri_dir))
    errors.extend(schema.check_cli_isolation(peri_dir))
    errors.extend(schema.check_probe_isolation(peri_dir))
    errors.extend(schema.check_zero_board_branches(peri_dir))

    # References & SKILL.md
    _check_references_dir(peri_dir, "seeed-rk-peripherals", schemas_dir, errors)
    _check_skill_md(peri_dir, "seeed-rk-peripherals", errors, warnings, strict_v2=True)
    _check_evals_isolation(peri_dir, errors)

    sys_dir = skills_dir / "seeed-rk-system"
    if not sys_dir.is_dir():
        infos.append(f"seeed-rk-system not found at {sys_dir}; skipping system topic checks")
    else:
        _check_references_dir(sys_dir, "seeed-rk-system", schemas_dir, errors)
        _check_skill_md(sys_dir, "seeed-rk-system", errors, warnings, strict_v2=False)

    return errors, warnings, infos


def run_build(skills_dir: Path) -> Tuple[bool, Dict[str, Any], List[str], List[str], List[str]]:
    peri_dir = skills_dir / "seeed-rk-peripherals"
    if not peri_dir.is_dir():
        return False, {}, [f"seeed-rk-peripherals directory not found under {skills_dir}"], [], []

    errors, warnings, infos = _validate_base(peri_dir, skills_dir)
    if errors:
        return False, {}, errors, warnings, infos

    try:
        catalog, svg_map, support_md = compiler.compile_catalog(peri_dir)
    except Exception as exc:
        return False, {}, [f"compile_catalog failed: {exc}"], warnings, infos

    # Post-compile full query-space budget verification before committing
    q_errs = simulate_query_space(catalog, infos_out=infos)
    if q_errs:
        return False, {}, q_errs, warnings, infos

    generated: List[str] = []
    removed_orphans: List[str] = []

    # 1. Clean orphan wiring/*.svg files (E02-REQ-08a)
    wiring_dir = peri_dir / "assets" / "wiring"
    wiring_dir.mkdir(parents=True, exist_ok=True)
    expected_svg_names = {Path(rel).name for rel in svg_map}
    for existing in sorted(wiring_dir.iterdir()):
        if existing.name.endswith(".tmp") or (existing.suffix == ".svg" and existing.name not in expected_svg_names):
            existing.unlink()
            removed_orphans.append(existing.relative_to(peri_dir).as_posix())

    # 2. Write assets/wiring/*.svg atomically
    for rel, svg_text in sorted(svg_map.items()):
        target = peri_dir / rel
        tmp = target.with_suffix(".svg.tmp")
        tmp.write_text(svg_text, encoding="utf-8")
        tmp.replace(target)
        generated.append(target.as_posix())

    # 3. Write assets/catalog.json atomically
    cat_path = peri_dir / "assets" / "catalog.json"
    cat_tmp = cat_path.with_suffix(".json.tmp")
    cat_tmp.write_text(compiler.serialize_catalog_json(catalog), encoding="utf-8")
    cat_tmp.replace(cat_path)
    generated.append(cat_path.as_posix())

    # 4. Write references/SUPPORT.md atomically
    sup_path = peri_dir / "references" / "SUPPORT.md"
    sup_tmp = sup_path.with_suffix(".md.tmp")
    sup_tmp.write_text(support_md, encoding="utf-8")
    sup_tmp.replace(sup_path)
    generated.append(sup_path.as_posix())

    return True, {"generated": generated, "removed_orphan_svgs": removed_orphans}, [], warnings, infos


def run_check(
    skills_dir: Path,
    *,
    upstream: Optional[Path] = None,
    sample_facts: Optional[int] = None,
    board: Optional[str] = None,
    seed: int = 42,
) -> Tuple[bool, Dict[str, Any], List[str], List[str], List[str]]:
    peri_dir = skills_dir / "seeed-rk-peripherals"
    if not peri_dir.is_dir():
        return False, {}, [f"seeed-rk-peripherals directory not found under {skills_dir}"], [], []

    errors, warnings, infos = _validate_base(peri_dir, skills_dir)
    if errors:
        return False, {}, errors, warnings, infos

    try:
        catalog, svg_map, support_md = compiler.compile_catalog(peri_dir)
    except Exception as exc:
        return False, {}, [f"compile_catalog failed: {exc}"], warnings, infos

    # Byte-identical artifact checks
    cat_path = peri_dir / "assets" / "catalog.json"
    expected_cat_bytes = compiler.serialize_catalog_json(catalog).encode("utf-8")
    if not cat_path.is_file():
        errors.append("missing assets/catalog.json (run maintain.py build)")
    elif cat_path.read_bytes() != expected_cat_bytes:
        errors.append("assets/catalog.json differs from deterministic rebuild (run maintain.py build)")

    wiring_dir = peri_dir / "assets" / "wiring"
    if not wiring_dir.is_dir():
        errors.append("missing assets/wiring/ directory (run maintain.py build)")
    else:
        actual_svgs = {p.name: p for p in sorted(wiring_dir.iterdir()) if p.is_file()}
        expected_svgs = {Path(rel).name: text.encode("utf-8") for rel, text in svg_map.items()}
        for extra in sorted(set(actual_svgs) - set(expected_svgs)):
            errors.append(f"orphan/stale wiring file in assets/wiring/: {extra}")
        for missing in sorted(set(expected_svgs) - set(actual_svgs)):
            errors.append(f"missing wiring SVG in assets/wiring/: {missing}")
        for name in sorted(set(actual_svgs) & set(expected_svgs)):
            if actual_svgs[name].read_bytes() != expected_svgs[name]:
                errors.append(f"assets/wiring/{name} differs from deterministic rebuild (run maintain.py build)")

    sup_path = peri_dir / "references" / "SUPPORT.md"
    if not sup_path.is_file():
        errors.append("missing references/SUPPORT.md (run maintain.py build)")
    elif sup_path.read_bytes() != support_md.encode("utf-8"):
        errors.append("references/SUPPORT.md differs from deterministic rebuild (run maintain.py build)")

    # Full query-space budget simulation
    errors.extend(simulate_query_space(catalog, infos_out=infos))

    # Optional --upstream parity & source existence/SHA-256 drift check
    if upstream is not None:
        errors.extend(_check_upstream_parity(peri_dir, upstream))

    # Optional --sample-facts N seeded OKR-2 sampler
    sampled: List[Dict[str, Any]] = []
    if sample_facts is not None:
        sampled, s_errs = sample_lookup_facts(catalog, sample_facts, board_filter=board, seed=seed)
        errors.extend(s_errs)

    payload: Dict[str, Any] = {
        "status": "ok" if not errors else "error",
        "warnings": len(warnings),
        "infos": infos,
    }
    if sample_facts is not None:
        payload["sampled_facts_count"] = len(sampled)
        payload["sampled_facts"] = sampled
    return len(errors) == 0, payload, errors, warnings, infos


def build_parser() -> argparse.ArgumentParser:
    sub_common = argparse.ArgumentParser(add_help=False)
    sub_common.add_argument(
        "--skills-dir",
        default=argparse.SUPPRESS,
        help="Path to skills directory containing seeed-rk-peripherals (default: skills)",
    )
    parser = argparse.ArgumentParser(
        prog="maintain.py",
        description="Maintainer validation and build CLI for seeed-rk-peripherals v2.0.0",
    )
    parser.add_argument(
        "--skills-dir",
        default="skills",
        help="Path to skills directory containing seeed-rk-peripherals (default: skills)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", parents=[sub_common], help="Run all S2 static, rebuild, budget, and upstream gates")
    p_check.add_argument("--upstream", type=Path, default=None, help="Path to references/ for pure-stdlib parity & SHA-256 drift checks")
    p_check.add_argument("--sample-facts", type=int, default=None, help="Sample N seeded lookup facts with sources[]")
    p_check.add_argument("--board", default=None, help="Optional board filter for --sample-facts")
    p_check.add_argument("--seed", type=int, default=42, help="PRNG seed for --sample-facts (default: 42)")

    sub.add_parser("build", parents=[sub_common], help="Clean orphan SVGs and generate catalog.json, wiring/*.svg, SUPPORT.md")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    skills_dir = Path(getattr(args, "skills_dir", "skills"))

    if args.command == "build":
        ok, payload, errors, warnings, infos = run_build(skills_dir)
        for info in infos:
            print(f"[INFO] {info}", file=sys.stderr)
        for warn in warnings:
            print(f"[WARN] {warn}", file=sys.stderr)
        for err in errors:
            print(f"[ERROR] {err}", file=sys.stderr)
        if not ok:
            return 1
        print(json.dumps({"status": "ok", **payload, "warnings": len(warnings)}, ensure_ascii=False))
        return 0

    if args.command == "check":
        ok, payload, errors, warnings, infos = run_check(
            skills_dir,
            upstream=args.upstream,
            sample_facts=args.sample_facts,
            board=args.board,
            seed=args.seed,
        )
        for info in infos:
            print(f"[INFO] {info}", file=sys.stderr)
        for warn in warnings:
            print(f"[WARN] {warn}", file=sys.stderr)
        for err in errors:
            print(f"[ERROR] {err}", file=sys.stderr)
        if not ok:
            return 1
        print(json.dumps(payload, ensure_ascii=False))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
