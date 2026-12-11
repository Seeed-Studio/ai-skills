#!/usr/bin/env python3
"""Maintainer build CLI for seeed-rk-peripherals v2.0.0.

Pure Python >= 3.11 standard library only (not exposed to runtime SKILL.md).
Compiles assets/catalog.json, assets/wiring/*.svg, and references/SUPPORT.md.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import compiler  # noqa: E402


def run_build(skills_dir: Path) -> Tuple[bool, Dict[str, Any], List[str]]:
    """Compile catalog artifacts, remove orphan wiring SVGs, and write outputs atomically."""
    peri_dir = skills_dir / "seeed-rk-peripherals"
    if not peri_dir.is_dir():
        return False, {}, [f"seeed-rk-peripherals directory not found under {skills_dir}"]

    try:
        catalog, svg_map, support_md = compiler.compile_catalog(peri_dir)
    except Exception as exc:
        return False, {}, [f"compile_catalog failed: {exc}"]

    generated: List[str] = []
    removed_orphans: List[str] = []

    wiring_dir = peri_dir / "assets" / "wiring"
    wiring_dir.mkdir(parents=True, exist_ok=True)
    expected_svg_names = {Path(rel).name for rel in svg_map}
    for existing in sorted(wiring_dir.iterdir()):
        if existing.name.endswith(".tmp") or (existing.suffix == ".svg" and existing.name not in expected_svg_names):
            existing.unlink()
            removed_orphans.append(existing.relative_to(peri_dir).as_posix())

    for rel, svg_text in sorted(svg_map.items()):
        target = peri_dir / rel
        tmp = target.with_suffix(".svg.tmp")
        tmp.write_text(svg_text, encoding="utf-8")
        tmp.replace(target)
        generated.append(target.as_posix())

    cat_path = peri_dir / "assets" / "catalog.json"
    cat_tmp = cat_path.with_suffix(".json.tmp")
    cat_tmp.write_text(compiler.serialize_catalog_json(catalog), encoding="utf-8")
    cat_tmp.replace(cat_path)
    generated.append(cat_path.as_posix())

    sup_path = peri_dir / "references" / "SUPPORT.md"
    sup_tmp = sup_path.with_suffix(".md.tmp")
    sup_tmp.write_text(support_md, encoding="utf-8")
    sup_tmp.replace(sup_path)
    generated.append(sup_path.as_posix())

    return True, {"generated": generated, "removed_orphan_svgs": removed_orphans}, []


def build_parser() -> argparse.ArgumentParser:
    """Build the maintainer CLI argument parser."""
    sub_common = argparse.ArgumentParser(add_help=False)
    sub_common.add_argument(
        "--skills-dir",
        default=argparse.SUPPRESS,
        help="Path to skills directory containing seeed-rk-peripherals (default: skills)",
    )
    parser = argparse.ArgumentParser(
        prog="maintain.py",
        description="Maintainer build CLI for seeed-rk-peripherals v2.0.0",
    )
    parser.add_argument(
        "--skills-dir",
        default="skills",
        help="Path to skills directory containing seeed-rk-peripherals (default: skills)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("build", parents=[sub_common], help="Clean orphan SVGs and generate catalog.json, wiring/*.svg, SUPPORT.md")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    skills_dir = Path(getattr(args, "skills_dir", "skills"))

    if args.command == "build":
        ok, payload, errors = run_build(skills_dir)
        for err in errors:
            print(f"[ERROR] {err}", file=sys.stderr)
        if not ok:
            return 1
        print(json.dumps({"status": "ok", **payload}, ensure_ascii=False))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
