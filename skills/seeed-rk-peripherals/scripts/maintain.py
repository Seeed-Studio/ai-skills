#!/usr/bin/env python3
"""Maintainer CLI for seeed-rk-peripherals: static validation (check) and same-source build (build).

Not exposed to runtime SKILL.md instructions. Python 3.9+ standard library only.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _core  # noqa: E402
import cli as _cli  # noqa: E402

TOPIC_MAX_BYTES = 30720  # 30 KB
SKILL_MD_MAX_LINES = 500
SKILL_MD_TARGET_LINES = 250
MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


def _slugify_heading(text: str) -> str:
    """GitHub-style heading anchor slug (supports ASCII and Unicode/CJK)."""
    s = text.strip().lower()
    s = re.sub(r"[`*_~]", "", s)
    s = re.sub(r"[^\w\s-]", "", s, flags=re.UNICODE)
    s = re.sub(r"\s+", "-", s)
    return s


def _extract_heading_anchors(md_text: str) -> Set[str]:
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
    forbid_maintain: bool = False,
) -> None:
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return
    text = skill_md.read_text(encoding="utf-8")
    lines = text.splitlines()
    rel = f"{skill_name}/SKILL.md"

    if len(lines) > SKILL_MD_MAX_LINES:
        errors.append(
            f"{rel}: {len(lines)} lines exceeds hard limit of {SKILL_MD_MAX_LINES} lines"
        )
    elif len(lines) > SKILL_MD_TARGET_LINES:
        warnings.append(
            f"{rel}: {len(lines)} lines exceeds target of {SKILL_MD_TARGET_LINES} lines"
        )

    meta, _body, fm_errs = _core.parse_markdown_frontmatter(text)
    if fm_errs:
        errors.extend(f"{rel}: {e}" for e in fm_errs)
    elif isinstance(meta, dict):
        for req in ("name", "description"):
            val = meta.get(req)
            if not isinstance(val, str) or not val.strip():
                errors.append(f"{rel}: frontmatter missing required '{req}' (Agent Skills 1.0)")

    if forbid_maintain and "maintain.py" in text:
        errors.append(f"{rel}: runtime SKILL.md must not mention maintain.py (AD-7)")
    if forbid_maintain and "extract_soc_dtsi.py" in text:
        errors.append(f"{rel}: runtime SKILL.md must not mention extract_soc_dtsi.py (AD-7)")
    if "armbian-skills/" in text:
        errors.append(f"{rel}: must not reference deprecated armbian-skills/")

    # Validate single-level links into references/*.md and optional anchors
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
                anchor_cache[target_path] = _extract_heading_anchors(
                    target_path.read_text(encoding="utf-8")
                )
            if anchor.lower() not in anchor_cache[target_path]:
                errors.append(
                    f"{rel}: broken anchor '#{anchor}' in '{path_part}'"
                )


def _check_references_dir(
    skill_dir: Path,
    skill_name: str,
    errors: List[str],
    warnings: List[str],
) -> List[Dict[str, Any]]:
    refs_dir = skill_dir / "references"
    if not refs_dir.is_dir():
        return []

    # Reject nested subdirectories with markdown files
    for nested in sorted(refs_dir.rglob("*.md")):
        if nested.parent != refs_dir:
            rel = nested.relative_to(skill_dir).as_posix()
            errors.append(f"{skill_name}/{rel}: references/ must be flat single-level (no nested .md)")

    topics, topic_errs = _core.load_topics(skill_dir)
    errors.extend(f"{skill_name}/{e}" for e in topic_errs)

    for t in topics:
        rel = f"{skill_name}/{t['path']}"
        meta = t.get("meta", {})
        if meta.get("skill") and meta.get("skill") != skill_name:
            errors.append(
                f"{rel}: frontmatter skill='{meta.get('skill')}' does not match directory '{skill_name}'"
            )
        if t["size_bytes"] > TOPIC_MAX_BYTES:
            errors.append(
                f"{rel}: size {t['size_bytes']} bytes exceeds {TOPIC_MAX_BYTES}-byte (30 KB) budget"
            )
        full_path = skill_dir / t["path"]
        body = full_path.read_text(encoding="utf-8")
        if "armbian-skills/" in body:
            errors.append(f"{rel}: must not reference deprecated armbian-skills/")
    return topics


def run_check(skills_dir: Path) -> Tuple[bool, Dict[str, Any], List[Dict[str, Any]], List[str], List[str], List[str]]:
    """Run all static checks. Returns (ok, archive, topics, errors, warnings, infos)."""
    errors: List[str] = []
    warnings: List[str] = []
    infos: List[str] = []

    peri_dir = skills_dir / "seeed-rk-peripherals"
    if not peri_dir.is_dir():
        errors.append(f"seeed-rk-peripherals directory not found under {skills_dir}")
        return False, {}, [], errors, warnings, infos

    # 1. Schemas
    errors.extend(_core.validate_schema_files(peri_dir / "assets" / "schemas"))

    # 2. XML archives, cross-references, sibling isolation, C14N digests
    archive, arch_errs, arch_warns = _core.load_archive(peri_dir)
    errors.extend(arch_errs)
    warnings.extend(arch_warns)

    # 3. Validate any probe snapshot samples under assets/data/samples/ if present
    samples_dir = peri_dir / "assets" / "data" / "samples"
    if samples_dir.is_dir():
        for sp in sorted(samples_dir.glob("*probe*.json")):
            try:
                doc = json.loads(sp.read_text(encoding="utf-8"))
                errors.extend(f"{sp.name}: {e}" for e in _core.validate_probe_snapshot(doc))
            except (OSError, json.JSONDecodeError) as exc:
                errors.append(f"{sp.name}: invalid JSON ({exc})")

    # 4. References & SKILL.md for seeed-rk-peripherals
    topics = _check_references_dir(peri_dir, "seeed-rk-peripherals", errors, warnings)
    _check_skill_md(peri_dir, "seeed-rk-peripherals", errors, warnings, forbid_maintain=True)

    # 5. Simulated lookup slice budget check (<= 15 KB targeted & power, <= 40 KB summary/connector pins & dt)
    if not errors and archive.get("boards"):
        sim_catalog = _core.build_catalog_dict(archive, topics)
        for bid, bdata in sorted(sim_catalog["boards"].items()):
            pwr_resp = _cli.run_lookup(sim_catalog, board=bid, fields="power")
            if pwr_resp.get("data", {}).get("_budget_notice") or _cli._json_bytes(pwr_resp) > _cli.TARGETED_MAX_BYTES:
                errors.append(f"targeted 15 KB budget exceeded for board='{bid}' fields='power'")
            for tfld in ("system-traits", "occupied"):
                st_resp = _cli.run_lookup(sim_catalog, board=bid, fields=tfld)
                if st_resp.get("data", {}).get("_budget_notice"):
                    errors.append(f"slice budget exceeded for board='{bid}' fields='{tfld}'")
            for rev, rdata in sorted(bdata.get("revisions", {}).items()):
                for fld in ("summary", "pins"):
                    sum_resp = _cli.run_lookup(sim_catalog, board=bid, revision=rev, fields=fld)
                    if sum_resp.get("data", {}).get("_budget_notice"):
                        errors.append(f"slice budget exceeded for board='{bid}' rev='{rev}' fields='{fld}'")
                for conn in rdata.get("connectors", []):
                    conn_flds = ("pins", "dt") if len(conn.get("header_pins", [])) >= 30 else ("pins", "dt", "all")
                    for fld in conn_flds:
                        c_resp = _cli.run_lookup(
                            sim_catalog, board=bid, revision=rev, connector=conn["id"], fields=fld
                        )
                        if c_resp.get("data", {}).get("_budget_notice"):
                            errors.append(
                                f"slice budget exceeded for board='{bid}' rev='{rev}' connector='{conn['id']}' fields='{fld}'"
                            )
                    for iface in conn.get("interfaces", []):
                        for fld in ("pins", "dt"):
                            ci_resp = _cli.run_lookup(
                                sim_catalog,
                                board=bid,
                                revision=rev,
                                connector=conn["id"],
                                interface=iface,
                                fields=fld,
                            )
                            if ci_resp.get("data", {}).get("_budget_notice"):
                                errors.append(
                                    f"targeted 15 KB budget exceeded for board='{bid}' rev='{rev}' "
                                    f"connector='{conn['id']}' interface='{iface}' fields='{fld}'"
                                )

    # 6. Optional seeed-rk-system routing & anchor check (E02-REQ-01a)
    sys_dir = skills_dir / "seeed-rk-system"
    if not sys_dir.is_dir():
        infos.append(
            f"seeed-rk-system not found at {sys_dir}; skipping system routing and anchor validation"
        )
    else:
        _check_references_dir(sys_dir, "seeed-rk-system", errors, warnings)
        _check_skill_md(sys_dir, "seeed-rk-system", errors, warnings, forbid_maintain=False)

    return len(errors) == 0, archive, topics, errors, warnings, infos


def _pin_fill_color(pin: Dict[str, Any]) -> Tuple[str, str]:
    """Return (fill_hex, stroke_hex) for a pin_header pin."""
    dstate = pin.get("default_state", "")
    ekind = pin.get("endpoint_kind", "")
    if dstate == "nc_by_default" or ekind == "nc":
        return "#e9ecef", "#868e96"
    if dstate == "power" or ekind == "power":
        return "#ffe3e3", "#c92a2a"
    if dstate == "gnd" or ekind == "gnd":
        return "#343a40", "#212529"
    if ekind == "io_expander":
        return "#f3d9fa", "#7048e8"
    return "#d3f9d8", "#2b8a3e"


def _render_pin_header_svg(
    board_id: str,
    revision: str,
    connector: Dict[str, Any],
) -> str:
    """Generate a deterministic SVG 1.1 pinout diagram for a pin_header connector."""
    pins = sorted(connector.get("header_pins", []), key=lambda p: p.get("number", 0))
    two_col = len(pins) > 6 and len(pins) % 2 == 0
    rows = (len(pins) + 1) // 2 if two_col else len(pins)

    row_h = 28
    header_h = 64
    legend_h = 44
    width = 760 if two_col else 420
    height = header_h + rows * row_h + legend_h + 24

    title = html.escape(f"{board_id} ({revision}) — {connector['label']} [{connector['id']}]")
    lines: List[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="monospace, sans-serif">',
        f'  <rect x="0" y="0" width="{width}" height="{height}" fill="#ffffff"/>',
        f'  <text x="16" y="28" font-size="15" font-weight="bold" fill="#212529">{title}</text>',
        f'  <text x="16" y="48" font-size="11" fill="#495057">'
        f'Generated from pins.xml (pin_header · {len(pins)} pins)</text>',
    ]

    if two_col:
        center_x = width // 2
        for idx, pin in enumerate(pins):
            num = pin["number"]
            is_left = (num % 2 == 1)
            row_idx = (num - 1) // 2
            y = header_h + row_idx * row_h
            fill, stroke = _pin_fill_color(pin)
            text_fill = "#ffffff" if fill == "#343a40" else "#212529"
            dash = ' stroke-dasharray="3,2"' if pin.get("default_state") == "nc_by_default" else ""
            cx = center_x - 18 if is_left else center_x + 18
            lines.append(
                f'  <circle cx="{cx}" cy="{y + 12}" r="10" fill="{fill}" stroke="{stroke}" stroke-width="1.5"{dash}/>'
            )
            lines.append(
                f'  <text x="{cx}" y="{y + 16}" font-size="10" text-anchor="middle" fill="{text_fill}">{num}</text>'
            )
            badge = " [!]" if pin.get("conflict_group_ref") else ""
            label_str = html.escape(f"{pin['name']} ({pin['voltage']}){badge}")
            if is_left:
                lines.append(
                    f'  <text x="{cx - 18}" y="{y + 16}" font-size="11" text-anchor="end" fill="#212529">{label_str}</text>'
                )
            else:
                lines.append(
                    f'  <text x="{cx + 18}" y="{y + 16}" font-size="11" text-anchor="start" fill="#212529">{label_str}</text>'
                )
    else:
        for row_idx, pin in enumerate(pins):
            num = pin["number"]
            y = header_h + row_idx * row_h
            fill, stroke = _pin_fill_color(pin)
            text_fill = "#ffffff" if fill == "#343a40" else "#212529"
            dash = ' stroke-dasharray="3,2"' if pin.get("default_state") == "nc_by_default" else ""
            cx = 32
            lines.append(
                f'  <circle cx="{cx}" cy="{y + 12}" r="10" fill="{fill}" stroke="{stroke}" stroke-width="1.5"{dash}/>'
            )
            lines.append(
                f'  <text x="{cx}" y="{y + 16}" font-size="10" text-anchor="middle" fill="{text_fill}">{num}</text>'
            )
            badge = " [!]" if pin.get("conflict_group_ref") else ""
            label_str = html.escape(f"{pin['name']} ({pin['voltage']}){badge}")
            lines.append(
                f'  <text x="{cx + 18}" y="{y + 16}" font-size="11" text-anchor="start" fill="#212529">{label_str}</text>'
            )

    ly = header_h + rows * row_h + 16
    legend_items = [
        ("#ffe3e3", "#c92a2a", "Power"),
        ("#343a40", "#212529", "GND"),
        ("#d3f9d8", "#2b8a3e", "SoC Pad"),
        ("#f3d9fa", "#7048e8", "IO Expander"),
        ("#e9ecef", "#868e96", "NC by default"),
    ]
    lx = 16
    for fill, stroke, lbl in legend_items:
        lines.append(f'  <rect x="{lx}" y="{ly}" width="12" height="12" fill="{fill}" stroke="{stroke}" stroke-width="1"/>')
        lines.append(f'  <text x="{lx + 16}" y="{ly + 10}" font-size="10" fill="#495057">{html.escape(lbl)}</text>')
        lx += 92 if two_col else 76
    lines.append("</svg>\n")
    return "\n".join(lines)


def _render_support_md(catalog: Dict[str, Any]) -> str:
    """Generate references/SUPPORT.md from catalog['support_matrix']."""
    matrix = catalog.get("support_matrix", [])
    counts = {state: 0 for state in ("validated", "documented", "excluded", "unverified", "stale_needs_retest")}
    for row in matrix:
        st = row.get("support_state", "unverified")
        if st in counts:
            counts[st] += 1

    lines: List[str] = [
        "# Seeed RK Peripherals Support Matrix",
        "",
        "> Auto-generated by `maintain.py build` from `assets/data/**/*.xml` and `assets/catalog.json`.",
        "> Do not edit manually; update XML sources and re-run `maintain.py build`.",
        "",
        "## State Summary",
        "",
        f"- `validated`: {counts['validated']}",
        f"- `documented`: {counts['documented']}",
        f"- `stale_needs_retest`: {counts['stale_needs_retest']}",
        f"- `excluded`: {counts['excluded']}",
        f"- `unverified`: {counts['unverified']}",
        "",
        "## Matrix",
        "",
        "| SoC | Board | Revision | Connector | Class | Image | Peripheral | State | Verified ID | Notes |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in matrix:
        stale_deps = row.get("stale_deps") or []
        note = row.get("reason", "")
        if stale_deps:
            refs = ", ".join(d["ref"] for d in stale_deps)
            note = f"{note} (stale deps: {refs})"
        note = note.replace("|", "\\|")
        lines.append(
            f"| `{row.get('soc') or '-'}` "
            f"| `{row.get('board') or '-'}` "
            f"| `{row.get('revision') or '-'}` "
            f"| `{row.get('connector_id') or '-'}` "
            f"| `{row.get('connector_class') or '-'}` "
            f"| `{row.get('image_id') or '-'}` "
            f"| `{row.get('peripheral_id') or '-'}` "
            f"| `{row.get('support_state')}` "
            f"| `{row.get('verified_id') or '-'}` "
            f"| {note} |"
        )
    lines.append("")
    return "\n".join(lines)


def run_build(skills_dir: Path) -> Tuple[bool, List[str], List[str], List[str], List[str]]:
    """Run check, then generate catalog.json, pin_header SVGs, and SUPPORT.md."""
    ok, archive, topics, errors, warnings, infos = run_check(skills_dir)
    if not ok:
        return False, [], errors, warnings, infos

    peri_dir = skills_dir / "seeed-rk-peripherals"
    catalog = _core.build_catalog_dict(archive, topics)

    generated: List[str] = []

    # 1. Write assets/catalog.json
    cat_path = _core.write_catalog(peri_dir, catalog)
    generated.append(cat_path.as_posix())

    # 2. Generate assets/wiring/<board>-<rev>-<connector>.svg for pin_header only
    wiring_dir = peri_dir / "assets" / "wiring"
    wiring_dir.mkdir(parents=True, exist_ok=True)
    for bid, bdata in sorted(catalog["boards"].items()):
        for rev, rdata in sorted(bdata.get("revisions", {}).items()):
            for conn in rdata.get("connectors", []):
                if conn.get("class") != "pin_header":
                    continue
                svg_name = f"{bid}-{rev}-{conn['id']}.svg"
                svg_path = wiring_dir / svg_name
                tmp_svg = wiring_dir / f"{svg_name}.tmp"
                tmp_svg.write_text(_render_pin_header_svg(bid, rev, conn), encoding="utf-8")
                tmp_svg.replace(svg_path)
                generated.append(svg_path.as_posix())

    # 3. Generate references/SUPPORT.md
    refs_dir = peri_dir / "references"
    refs_dir.mkdir(parents=True, exist_ok=True)
    support_path = refs_dir / "SUPPORT.md"
    tmp_sup = refs_dir / "SUPPORT.md.tmp"
    tmp_sup.write_text(_render_support_md(catalog), encoding="utf-8")
    tmp_sup.replace(support_path)
    generated.append(support_path.as_posix())

    return True, generated, errors, warnings, infos


def build_parser() -> argparse.ArgumentParser:
    sub_common = argparse.ArgumentParser(add_help=False)
    sub_common.add_argument(
        "--skills-dir",
        default=argparse.SUPPRESS,
        help="Path to the skills directory containing seeed-rk-peripherals (default: skills)",
    )
    parser = argparse.ArgumentParser(
        prog="maintain.py",
        description="Maintainer validation and build CLI for seeed-rk-peripherals",
    )
    parser.add_argument(
        "--skills-dir",
        default="skills",
        help="Path to the skills directory containing seeed-rk-peripherals (default: skills)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", parents=[sub_common], help="Validate schemas, XML archives, frontmatter, and routes")
    sub.add_parser("build", parents=[sub_common], help="Run check and generate catalog.json, pin_header SVGs, and SUPPORT.md")
    return parser


def main(argv: List[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    skills_dir = Path(getattr(args, "skills_dir", "skills"))

    if args.command == "check":
        ok, _archive, _topics, errors, warnings, infos = run_check(skills_dir)
        for info in infos:
            print(f"[INFO] {info}")
        for warn in warnings:
            print(f"[WARN] {warn}", file=sys.stderr)
        for err in errors:
            print(f"[ERROR] {err}", file=sys.stderr)
        if not ok:
            return 1
        print(json.dumps({"status": "ok", "warnings": len(warnings), "infos": infos}, ensure_ascii=False))
        return 0

    if args.command == "build":
        ok, generated, errors, warnings, infos = run_build(skills_dir)
        for info in infos:
            print(f"[INFO] {info}")
        for warn in warnings:
            print(f"[WARN] {warn}", file=sys.stderr)
        for err in errors:
            print(f"[ERROR] {err}", file=sys.stderr)
        if not ok:
            return 1
        print(
            json.dumps(
                {"status": "ok", "generated": generated, "warnings": len(warnings)},
                ensure_ascii=False,
            )
        )
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
