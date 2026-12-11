#!/usr/bin/env python3
"""Pure-stdlib static compiler for seeed-rk-peripherals v2.0.0.

Implements AD-18, AD-19, AD-20, AD-24, E02-REQ-08, E02-REQ-09:
- Reads validated generated/{socs,boards}/, inputs/{parts,observations,schematics}/,
  and English references/*.md frontmatter.
- Pre-joins connector pins -> part_limits -> soc_pad -> functions.
- Unifies connectors and SoC internal modules under per-revision targets{}.
- Computes cycle-safe bounded BFS (max_depth=4) + Kahn DAG prerequisites.
- Expands branch-variant fields into {vendor, edge} maps.
- Detects and preserves cross-source conflicts[] and missing observation gaps[].
- Renders byte-deterministic assets/catalog.json v2, pin-header assets/wiring/*.svg,
  and objective references/SUPPORT.md.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import schema  # noqa: E402

SCHEMA_VERSION = "2.0.0"
MAX_PREREQ_DEPTH = 4
LOCALIZED_DOC_SUFFIX = ".zh-CN.md"

INIT_ROLE_RANK: Dict[str, int] = {
    "power_rail": 0,
    "clock_buffer": 1,
    "power_sequence": 2,
    "io_expander": 3,
    "bus_buffer_mux": 4,
    "level_shifter": 5,
    "typec_pd_mux": 6,
    "reset_hog": 7,
    "phy_reset": 8,
    "other": 9,
}

# Datasheet electrical attributes projected into compact pin part_limits
_PART_LIMIT_OPERATING_ATTRS: Tuple[str, ...] = (
    "operating_vcca_mv",
    "operating_vccb_mv",
    "vcc_min_mv",
    "vcc_max_mv",
    "max_push_pull_kbps",
    "max_open_drain_kbps",
    "max_i2c_khz",
    "max_spi_khz",
    "max_output_current_ma",
    "max_sink_current_ma",
)


# ---------------------------------------------------------------------------
# Pure-stdlib Markdown YAML frontmatter parser & topic indexer
# ---------------------------------------------------------------------------


def _parse_yaml_scalar(raw: str) -> Any:
    s = raw.strip()
    if not s:
        return ""
    if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] == "'" and s[-1] == "'")):
        return s[1:-1]
    low = s.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "~"):
        return None
    if re.match(r"^-?[0-9]+$", s):
        return int(s)
    return s


def _parse_yaml_inline_list(raw: str) -> List[Any]:
    inner = raw.strip()[1:-1].strip()
    if not inner:
        return []
    items: List[Any] = []
    buf: List[str] = []
    in_quote: Optional[str] = None
    for ch in inner:
        if in_quote:
            buf.append(ch)
            if ch == in_quote:
                in_quote = None
        elif ch in ("'", '"'):
            in_quote = ch
            buf.append(ch)
        elif ch == ",":
            items.append(_parse_yaml_scalar("".join(buf)))
            buf = []
        else:
            buf.append(ch)
    if buf:
        items.append(_parse_yaml_scalar("".join(buf)))
    return items


def parse_markdown_frontmatter(text: str) -> Tuple[Optional[Dict[str, Any]], str, List[str]]:
    """Parse YAML frontmatter (stdlib subset: scalars, block scalars |/>, lists, shallow maps)."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, text, ["missing opening '---' YAML frontmatter delimiter"]
    end_idx = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end_idx is None:
        return None, text, ["missing closing '---' YAML frontmatter delimiter"]

    fm_lines = lines[1:end_idx]
    body = "\n".join(lines[end_idx + 1 :])
    data: Dict[str, Any] = {}
    errors: List[str] = []
    current_key: Optional[str] = None
    block_key: Optional[str] = None
    block_style = "|"
    block_lines: List[str] = []
    block_indent: Optional[int] = None

    def _flush_block() -> None:
        nonlocal block_key, block_lines, block_indent
        if block_key is None:
            return
        if block_style.startswith(">"):
            paragraphs: List[str] = []
            cur: List[str] = []
            for bl in block_lines:
                if bl == "":
                    if cur:
                        paragraphs.append(" ".join(cur))
                        cur = []
                    paragraphs.append("")
                else:
                    cur.append(bl)
            if cur:
                paragraphs.append(" ".join(cur))
            joined = "\n".join(paragraphs)
        else:
            joined = "\n".join(block_lines)
        data[block_key] = joined if block_style.endswith("+") else joined.rstrip("\n")
        block_key, block_lines, block_indent = None, [], None

    for line_no, raw_line in enumerate(fm_lines, start=2):
        stripped = raw_line.strip()
        indent = len(raw_line) - len(raw_line.lstrip(" "))

        if block_key is not None:
            if not stripped:
                block_lines.append("")
                continue
            if indent > 0:
                block_indent = indent if block_indent is None else block_indent
                block_lines.append(raw_line[min(block_indent, indent) :])
                continue
            _flush_block()

        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- "):
            if current_key is None:
                errors.append(f"frontmatter line {line_no}: list item without list key")
            elif not isinstance(data.get(current_key), list):
                errors.append(f"frontmatter line {line_no}: list item under non-list key '{current_key}'")
            else:
                data[current_key].append(_parse_yaml_scalar(stripped[2:]))
            continue
        if raw_line.startswith((" ", "\t")) and current_key is not None and ":" in stripped:
            sub_k, sub_v = (p.strip() for p in stripped.split(":", 1))
            if data.get(current_key) in (None, []):
                data[current_key] = {}
            if isinstance(data.get(current_key), dict):
                data[current_key][sub_k] = (
                    _parse_yaml_inline_list(sub_v)
                    if (sub_v.startswith("[") and sub_v.endswith("]"))
                    else _parse_yaml_scalar(sub_v)
                )
                continue
        if ":" not in raw_line:
            errors.append(f"frontmatter line {line_no}: expected 'key: value'")
            continue
        key, val = (p.strip() for p in raw_line.split(":", 1))
        if not key:
            errors.append(f"frontmatter line {line_no}: empty key")
            continue
        if val in ("|", "|-", "|+", ">", ">-", ">+"):
            block_key, block_style, block_lines, block_indent, current_key = key, val, [], None, None
        elif val == "":
            data[key] = []
            current_key = key
        elif val.startswith("[") and val.endswith("]"):
            data[key] = _parse_yaml_inline_list(val)
            current_key = None
        else:
            data[key] = _parse_yaml_scalar(val)
            current_key = None

    _flush_block()
    return data, body, errors


def is_non_runtime_reference_md(filename: str) -> bool:
    """Return True for generated SUPPORT.md or localized *.zh-CN.md docs."""
    return filename == "SUPPORT.md" or filename.endswith(LOCALIZED_DOC_SUFFIX)


def load_topics(skill_dir: Path, schemas_dir: Optional[Path] = None) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Load and validate English references/*.md topics directly against topic-frontmatter.schema.json 2.0.0."""
    sdir = schemas_dir if schemas_dir is not None else (skill_dir / "assets" / "schemas")
    tf_validator = schema.compile_json_schema(sdir / "topic-frontmatter.schema.json")
    refs_dir = skill_dir / "references"
    topics: List[Dict[str, Any]] = []
    errors: List[str] = []
    if not refs_dir.is_dir():
        return topics, errors
    for md_path in sorted(refs_dir.glob("*.md")):
        if is_non_runtime_reference_md(md_path.name):
            continue
        text = md_path.read_text(encoding="utf-8")
        meta, _body, fm_errors = parse_markdown_frontmatter(text)
        rel = f"references/{md_path.name}"
        if fm_errors:
            errors.extend(f"{rel}: {e}" for e in fm_errors)
            continue
        val_errs = tf_validator.validate(meta, source_name=rel)
        if val_errs:
            errors.extend(val_errs)
        topics.append({"path": rel, "meta": meta or {}, "size_bytes": len(text.encode("utf-8"))})
    return topics, errors


def build_topic_interface_index(topics: List[Dict[str, Any]]) -> Dict[str, List[str]]:
    """Pre-index interface -> sorted list of English reference topic paths."""
    idx: Dict[str, Set[str]] = {}
    for t in topics:
        meta = t.get("meta", {})
        if meta.get("skill") != "seeed-rk-peripherals":
            continue
        for iface in meta.get("interfaces", []):
            idx.setdefault(iface, set()).add(t["path"])
    return {k: sorted(v) for k, v in sorted(idx.items())}


# ---------------------------------------------------------------------------
# XML helpers
# ---------------------------------------------------------------------------


def _parse_source_el(el: ET.Element) -> Dict[str, Any]:
    d: Dict[str, Any] = {
        "kind": el.attrib["kind"],
        "path_or_url": el.attrib["path_or_url"],
        "locator": el.attrib["locator"],
    }
    if el.attrib.get("quote"):
        d["quote"] = el.attrib["quote"]
    return d


def _dedupe_sources(sources: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen: Set[Tuple[str, str, str, str]] = set()
    out: List[Dict[str, Any]] = []
    for s in sources:
        key = (
            str(s.get("kind", "")),
            str(s.get("path_or_url", "")),
            str(s.get("locator", "")),
            str(s.get("quote", "")),
        )
        if key not in seen:
            seen.add(key)
            out.append(dict(s))
    return out


def _branch_map_from_el(
    parent: ET.Element,
    *,
    default_dt_label: Optional[str] = None,
) -> Tuple[Dict[str, Optional[str]], Dict[str, str]]:
    """Extract {vendor, edge} dt_label and state maps from a <branches> child."""
    dt_labels: Dict[str, Optional[str]] = {}
    states: Dict[str, str] = {}
    brs = parent.find("./branches")
    if brs is not None:
        for br in brs.findall("./branch"):
            bname = br.attrib["name"]
            if "dt_label" in br.attrib:
                dt_labels[bname] = br.attrib["dt_label"]
            elif default_dt_label and br.attrib.get("state") != "absent":
                dt_labels[bname] = default_dt_label
            else:
                dt_labels[bname] = None
            if "state" in br.attrib:
                states[bname] = br.attrib["state"]
    return dt_labels, states


# ---------------------------------------------------------------------------
# Loaders for parts, SoCs, schematics, observations
# ---------------------------------------------------------------------------


def _load_parts(parts_dir: Path) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, List[Dict[str, Any]]]]:
    """Load compact numeric part limits and deduplicated datasheet citations keyed by part_id."""
    limits_by_id: Dict[str, Dict[str, Any]] = {}
    sources_by_id: Dict[str, List[Dict[str, Any]]] = {}

    for p in sorted(parts_dir.glob("*.part.xml")):
        root = ET.fromstring(p.read_bytes())
        pid = root.attrib["id"]
        pnum = root.attrib["part_number"]
        pkind = root.attrib["part_kind"]
        el = root.find("./electrical_limits")
        assert el is not None
        compact: Dict[str, Any] = {
            "part_id": pid,
        }
        for attr in _PART_LIMIT_OPERATING_ATTRS:
            if attr in el.attrib:
                compact[attr] = int(el.attrib[attr])
        if "operating_vcca_mv" not in compact:
            for attr in ("vcca_min_mv", "vcca_max_mv"):
                if attr in el.attrib:
                    compact[attr] = int(el.attrib[attr])
        if "operating_vccb_mv" not in compact:
            for attr in ("vccb_min_mv", "vccb_max_mv"):
                if attr in el.attrib:
                    compact[attr] = int(el.attrib[attr])
        for op in el.findall("./operating_points/operating_point"):
            vcca_match = (
                "operating_vcca_mv" in compact
                and "operating_vccb_mv" in compact
                and op.attrib.get("vcca_mv") == str(compact["operating_vcca_mv"])
                and op.attrib.get("vccb_mv") == str(compact["operating_vccb_mv"])
            )
            vcc_match = (
                "operating_vcc_mv" in compact
                and op.attrib.get("vcc_mv") == str(compact["operating_vcc_mv"])
            )
            if vcca_match or vcc_match:
                for ov_attr in ("max_push_pull_kbps", "max_open_drain_kbps", "max_i2c_khz"):
                    if ov_attr in op.attrib:
                        compact[ov_attr] = int(op.attrib[ov_attr])
        if "vccb_max_mv" in el.attrib:
            compact["_vccb_max_mv"] = int(el.attrib["vccb_max_mv"])
        limits_by_id[pid] = compact

        # Merge citations sharing the exact same (pdf_file, page, quote)
        grouped_cits: Dict[Tuple[str, str, str], List[str]] = {}
        for cit in el.findall("./citations/citation"):
            q = " ".join((cit.findtext("quote") or "").split())
            gkey = (cit.attrib["pdf_file"], cit.attrib["page"], q)
            grouped_cits.setdefault(gkey, []).append(cit.attrib["attribute"])
        cits: List[Dict[str, Any]] = []
        for (pdf_f, page, q), attrs in grouped_cits.items():
            cits.append(
                {
                    "kind": "datasheet",
                    "path_or_url": f"hardware/datasheets/{pdf_f}",
                    "locator": f"{pnum} {','.join(attrs)} p.{page}",
                    "quote": q,
                }
            )
        sources_by_id[pid] = _dedupe_sources(cits)
    return limits_by_id, sources_by_id


def _load_soc_dict(soc_path: Path) -> Dict[str, Any]:
    root = ET.fromstring(soc_path.read_bytes())
    sid = root.attrib["id"]
    sources = [_parse_source_el(s) for s in root.findall("./sources/source")]

    controllers: Dict[str, Dict[str, Any]] = {}
    for c in root.findall("./controllers/controller"):
        cid = c.attrib["id"]
        cd: Dict[str, Any] = {
            "id": cid,
            "type": c.attrib["type"],
            "mmio": c.attrib["mmio"],
            "dt_label": c.attrib["dt_label"],
        }
        for opt in ("compatible", "bus_hint", "dma", "irq", "default_pinctrl"):
            if opt in c.attrib:
                cd[opt] = c.attrib[opt]
        if "max_freq_hz" in c.attrib:
            cd["max_freq_hz"] = int(c.attrib["max_freq_hz"])
        brs = c.find("./branches")
        if brs is not None:
            bmap: Dict[str, Dict[str, Any]] = {}
            for br in brs.findall("./branch"):
                bname = br.attrib["name"]
                bobj: Dict[str, Any] = {}
                for opt in ("dt_label", "compatible", "default_pinctrl", "state"):
                    if opt in br.attrib:
                        bobj[opt] = br.attrib[opt]
                bmap[bname] = bobj
            cd["branches"] = bmap
            cd["dt_label_by_branch"] = {
                bn: bo["dt_label"] for bn, bo in bmap.items() if bo.get("dt_label")
            }
        controllers[cid] = cd

    internal_modules: Dict[str, Dict[str, Any]] = {}
    for m in root.findall("./internal_modules/internal_module"):
        mid = m.attrib["id"]
        companions = [dict(cp.attrib) for cp in m.findall("./companion_nodes/companion")]
        bmap_mod: Dict[str, Dict[str, Any]] = {}
        for br in m.findall("./branches/branch"):
            bname = br.attrib["name"]
            bobj: Dict[str, Any] = {}
            for opt in ("dt_label", "compatible", "state"):
                if opt in br.attrib:
                    bobj[opt] = br.attrib[opt]
            ot_el = br.find("./opp_table")
            if ot_el is not None:
                entries: List[Dict[str, Any]] = []
                normal_rates: List[int] = []
                for opp in ot_el.findall("./opp"):
                    oe: Dict[str, Any] = {"freq_hz": int(opp.attrib["freq_hz"])}
                    for iattr in ("volt_uv", "volt_min_uv", "volt_max_uv"):
                        if iattr in opp.attrib:
                            oe[iattr] = int(opp.attrib[iattr])
                    if opp.attrib.get("suspend") == "true":
                        oe["suspend"] = True
                    else:
                        normal_rates.append(oe["freq_hz"])
                    entries.append(oe)
                ot_obj: Dict[str, Any] = {"id": ot_el.attrib["id"], "entries": entries}
                if ot_el.attrib.get("compatible"):
                    ot_obj["compatible"] = ot_el.attrib["compatible"]
                bobj["opp_table"] = ot_obj
                bobj["normal_rates_hz"] = normal_rates
            bmap_mod[bname] = bobj

        md: Dict[str, Any] = {
            "id": mid,
            "interface": m.attrib["interface"],
            "mmio": m.attrib["mmio"],
            "dt_label": m.attrib["dt_label"],
            "companion_nodes": companions,
            "branches": bmap_mod,
        }
        if m.attrib.get("compatible"):
            md["compatible"] = m.attrib["compatible"]
        internal_modules[mid] = md

    pipelines: Dict[str, Dict[str, Any]] = {}
    for pl in root.findall("./pipelines/pipeline"):
        pid = pl.attrib["id"]
        stages: List[Dict[str, Any]] = []
        for st in pl.findall("./stage"):
            sd: Dict[str, Any] = {"role": st.attrib["role"], "dt_label": st.attrib["dt_label"]}
            for opt in ("default_pinctrl", "ports_hint"):
                if opt in st.attrib:
                    sd[opt] = st.attrib[opt]
            brs = st.find("./branches")
            if brs is not None:
                sd["branches"] = {
                    br.attrib["name"]: {
                        k: br.attrib[k] for k in ("dt_label", "default_pinctrl") if k in br.attrib
                    }
                    for br in brs.findall("./branch")
                }
            stages.append(sd)
        pd: Dict[str, Any] = {
            "id": pid,
            "interface": pl.attrib["interface"],
            "head_controller_ref": pl.attrib["head_controller_ref"],
            "stages": stages,
        }
        if pl.attrib.get("branch"):
            pd["branch"] = pl.attrib["branch"]
        pipelines[pid] = pd

    pads: Dict[str, Dict[str, Any]] = {}
    for p in root.findall("./pads/pad"):
        pname = p.attrib["name"]
        alts = []
        for alt in p.findall("./alt"):
            ad = {
                "fn": alt.attrib["fn"],
                "controller_ref": alt.attrib["controller_ref"],
                "interface": alt.attrib["interface"],
                "signal": alt.attrib["signal"],
            }
            for opt in ("mux_group", "dt_pinctrl"):
                if opt in alt.attrib:
                    ad[opt] = alt.attrib[opt]
            alts.append(ad)
        pads[pname] = {
            "name": pname,
            "power_domain": p.attrib["power_domain"],
            "default_fn": p.attrib["default_fn"],
            "alts": alts,
        }

    bw_el = root.find("./boot_and_wdt")
    boot_and_wdt = dict(bw_el.attrib) if bw_el is not None else {}

    return {
        "id": sid,
        "schema_version": root.attrib["schema_version"],
        "name": root.attrib["name"],
        "boot_soc": root.attrib["boot_soc"],
        "sources": sources,
        "controllers": controllers,
        "internal_modules": internal_modules,
        "pipelines": pipelines,
        "pads": pads,
        "boot_and_wdt": boot_and_wdt,
    }


def _load_observations(obs_dir: Path) -> Dict[Tuple[str, str], List[Dict[str, Any]]]:
    """Load optional board observations keyed by (board_ref, revision)."""
    by_board_rev: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    if not obs_dir.is_dir():
        return by_board_rev
    for p in sorted(obs_dir.glob("*.obs.xml")):
        root = ET.fromstring(p.read_bytes())
        key = (root.attrib["board_ref"], root.attrib["revision"])
        sources = [_parse_source_el(s) for s in root.findall("./sources/source")]
        ctrl_bindings: Dict[str, Dict[str, str]] = {}
        for b in root.findall("./controller_bindings/binding"):
            cref = b.attrib["controller_ref"]
            ctrl_bindings[cref] = {
                k: b.attrib[k]
                for k in ("controller_ref", "os_name", "chardev_hint", "bus_hint", "sysfs_path")
                if k in b.attrib
            }
        exp_bindings: Dict[str, Dict[str, Any]] = {}
        for exp in root.findall("./expander_bindings/expander"):
            eref = exp.attrib["ref"]
            exp_bindings[eref] = {
                "ref": eref,
                "os_chip": exp.attrib["os_chip"],
                "ngpio": int(exp.attrib["ngpio"]),
                "sysfs_path": exp.attrib["sysfs_path"],
            }
        by_board_rev.setdefault(key, []).append(
            {
                "id": root.attrib["id"],
                "branch": root.attrib["branch"],
                "observed_at": root.attrib["observed_at"],
                "path": f"inputs/observations/{p.name}",
                "sources": sources,
                "controller_bindings": ctrl_bindings,
                "expander_bindings": exp_bindings,
            }
        )
    return by_board_rev


def _load_schematic_domains_and_pins(
    sch_dir: Path,
) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Index schematic IO domain voltages and pin voltages for cross-source verification."""
    out: Dict[Tuple[str, str], Dict[str, Any]] = {}
    if not sch_dir.is_dir():
        return out
    for p in sorted(sch_dir.glob("*.sch.xml")):
        root = ET.fromstring(p.read_bytes())
        key = (root.attrib["board_id"], root.attrib["revision"])
        domains = {
            d.attrib["name"]: {
                "voltage_mv": int(d.attrib["voltage_mv"]),
                "page_index": d.attrib["page_index"],
                "page_name": d.attrib["page_name"],
                "net": d.attrib["net"],
            }
            for d in root.findall("./io_domains/domain")
        }
        conn_pins: Dict[Tuple[str, int], Dict[str, Any]] = {}
        for c in root.findall("./connectors/connector"):
            cid = c.attrib["id"]
            for pin in c.findall("./pins/pin"):
                pnum = int(pin.attrib["number"])
                conn_pins[(cid, pnum)] = {
                    "voltage_mv": int(pin.attrib["voltage_mv"]) if "voltage_mv" in pin.attrib else None,
                    "page_index": pin.attrib.get("page_index") or c.attrib["page_index"],
                    "page_name": pin.attrib.get("page_name") or c.attrib["page_name"],
                    "net": pin.attrib.get("net"),
                }
        out[key] = {
            "path": f"inputs/schematics/{p.name}",
            "domains": domains,
            "conn_pins": conn_pins,
        }
    return out


# ---------------------------------------------------------------------------
# Kahn DAG prerequisites (max_depth=4, cycle-hard-fail)
# ---------------------------------------------------------------------------


def _build_resource_index(
    board_root: ET.Element,
    obs_by_branch: Dict[str, Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """Index all board resources across power_rails, board_clocks, onboard_occupied, board_bridges."""
    resources: Dict[str, Dict[str, Any]] = {}

    for rail in board_root.findall("./power_rails/rail"):
        rid = rail.attrib["id"]
        dt_lbl, br_states = _branch_map_from_el(rail)
        deps = [r.attrib["ref"] for r in rail.findall("./depends_on_refs/ref_item")]
        prail = rail.attrib.get("power_rail_ref")
        if prail and prail not in deps:
            deps.insert(0, prail)
        resources[rid] = {
            "id": rid,
            "source_section": "power_rails",
            "init_role": rail.attrib.get("init_role") or "power_rail",
            "device": rail.attrib.get("domain") or dt_lbl.get("vendor") or dt_lbl.get("edge") or rid,
            "dt_label": dt_lbl,
            "controller_ref": rail.attrib.get("controller_ref"),
            "depends_on": deps,
            "hardware_condition": None,
            "dtb_state": br_states,
            "gpio_or_control": rail.attrib.get("enable_gpio"),
        }

    for clk in board_root.findall("./board_clocks/clock"):
        rid = clk.attrib["id"]
        dt_lbl, br_states = _branch_map_from_el(clk)
        deps = [r.attrib["ref"] for r in clk.findall("./depends_on_refs/ref_item")]
        prail = clk.attrib.get("power_rail_ref")
        if prail and prail not in deps:
            deps.insert(0, prail)
        default_role = "clock_buffer" if clk.attrib.get("kind") == "clock" else "other"
        resources[rid] = {
            "id": rid,
            "source_section": "board_clocks",
            "init_role": clk.attrib.get("init_role") or default_role,
            "device": dt_lbl.get("vendor") or dt_lbl.get("edge") or rid,
            "dt_label": dt_lbl,
            "controller_ref": clk.attrib.get("controller_ref"),
            "depends_on": deps,
            "hardware_condition": None,
            "dtb_state": br_states,
            "gpio_or_control": clk.attrib.get("gpio_or_control"),
        }

    for occ in board_root.findall("./onboard_occupied/item"):
        rid = occ.attrib["id"]
        dt_lbl, br_states = _branch_map_from_el(occ)
        deps = [r.attrib["ref"] for r in occ.findall("./depends_on_refs/ref_item")]
        prail = occ.attrib.get("power_rail_ref")
        if prail and prail not in deps:
            deps.insert(0, prail)
        res_entry: Dict[str, Any] = {
            "id": rid,
            "source_section": "onboard_occupied",
            "init_role": occ.attrib["init_role"],
            "device": occ.attrib["device"],
            "dt_label": dt_lbl,
            "controller_ref": occ.attrib["controller_ref"],
            "depends_on": deps,
            "hardware_condition": None,
            "dtb_state": br_states,
            "gpio_or_control": occ.attrib.get("gpio_or_control"),
        }
        resources[rid] = res_entry

    for br in board_root.findall("./board_bridges/bridge"):
        rid = br.attrib["id"]
        dt_lbl, br_states = _branch_map_from_el(br)
        deps = [r.attrib["ref"] for r in br.findall("./depends_on_refs/ref_item")]
        prail = br.attrib.get("power_rail_ref")
        if prail and prail not in deps:
            deps.insert(0, prail)
        resources[rid] = {
            "id": rid,
            "source_section": "board_bridges",
            "init_role": br.attrib["init_role"],
            "device": br.attrib["device"],
            "dt_label": dt_lbl,
            "controller_ref": br.attrib.get("controller_ref"),
            "depends_on": deps,
            "hardware_condition": br.attrib.get("hardware_condition"),
            "dtb_state": br_states,
            "gpio_or_control": br.attrib.get("gpio_or_control"),
        }

    # Verify full-board acyclicity via Kahn topological sort
    in_degree: Dict[str, int] = {rid: 0 for rid in resources}
    adj: Dict[str, List[str]] = {rid: [] for rid in resources}
    for rid, res in resources.items():
        for dep in res["depends_on"]:
            if dep == rid:
                raise ValueError(f"Self-dependency on board resource '{rid}'")
            if dep not in resources:
                raise ValueError(f"Dangling dependency '{dep}' on board resource '{rid}'")
            adj[dep].append(rid)
            in_degree[rid] += 1

    stack = [rid for rid, deg in in_degree.items() if deg == 0]
    visited = 0
    while stack:
        cur = stack.pop()
        visited += 1
        for nxt in adj[cur]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                stack.append(nxt)
    if visited != len(resources):
        cyclic = sorted(rid for rid, deg in in_degree.items() if deg > 0)
        raise ValueError(f"Cycle detected in board resource dependency DAG involving {cyclic}")

    return resources


def _kahn_order_subset(subset_ids: Set[str], resources: Dict[str, Dict[str, Any]]) -> List[str]:
    import heapq

    in_degree: Dict[str, int] = {rid: 0 for rid in subset_ids}
    adj: Dict[str, List[str]] = {rid: [] for rid in subset_ids}
    for rid in subset_ids:
        for dep in resources[rid]["depends_on"]:
            if dep in subset_ids:
                adj[dep].append(rid)
                in_degree[rid] += 1

    heap: List[Tuple[int, str]] = [
        (INIT_ROLE_RANK.get(resources[rid]["init_role"], 9), rid)
        for rid, deg in in_degree.items()
        if deg == 0
    ]
    heapq.heapify(heap)
    ordered: List[str] = []
    while heap:
        _rank, cur = heapq.heappop(heap)
        ordered.append(cur)
        for nxt in adj[cur]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                heapq.heappush(heap, (INIT_ROLE_RANK.get(resources[nxt]["init_role"], 9), nxt))
    return ordered


def _expand_prerequisites_for_seeds(
    seeds: Set[str],
    resources: Dict[str, Dict[str, Any]],
    *,
    max_depth: int = MAX_PREREQ_DEPTH,
) -> List[str]:
    valid_seeds = {s for s in seeds if s in resources}
    if not valid_seeds:
        return []
    visited: Set[str] = set(valid_seeds)
    frontier: List[Tuple[str, int]] = [(sid, 0) for sid in sorted(valid_seeds)]
    idx = 0
    while idx < len(frontier):
        cur_id, depth = frontier[idx]
        idx += 1
        if depth >= max_depth:
            continue
        for dep in resources[cur_id]["depends_on"]:
            if dep in resources and dep not in visited:
                visited.add(dep)
                frontier.append((dep, depth + 1))
    return _kahn_order_subset(visited, resources)


# ---------------------------------------------------------------------------
# Board compilation
# ---------------------------------------------------------------------------


def _compile_board_revision(
    board_path: Path,
    soc_dict: Dict[str, Any],
    parts_limits: Dict[str, Dict[str, Any]],
    parts_sources: Dict[str, List[Dict[str, Any]]],
    obs_list: List[Dict[str, Any]],
    sch_info: Optional[Dict[str, Any]],
    topic_iface_idx: Dict[str, List[str]],
) -> Tuple[Dict[str, Any], Dict[str, List[Dict[str, Any]]]]:
    root = ET.fromstring(board_path.read_bytes())
    bid = root.attrib["id"]
    rev = root.attrib["revision"]
    soc_ref = root.attrib["soc_ref"]

    board_sources = [_parse_source_el(s) for s in root.findall("./sources/source")]
    aliases = [el.text.strip() for el in root.findall("./aliases/alias") if el.text and el.text.strip()]

    obs_by_branch: Dict[str, Dict[str, Any]] = {o["branch"]: o for o in obs_list}
    obs_sources_by_branch: Dict[str, List[Dict[str, Any]]] = {
        bname: (_dedupe_sources(obs_by_branch[bname]["sources"]) if bname in obs_by_branch else [])
        for bname in ("vendor", "edge")
    }

    # Branches
    branches_map: Dict[str, Dict[str, Any]] = {}
    for br in root.findall("./branches/branch"):
        bname = br.attrib["name"]
        overlays: List[Dict[str, Any]] = []
        for ov in br.findall("./available_overlays/overlay"):
            overlays.append(
                {
                    "name": ov.attrib["name"],
                    "short_name": ov.attrib["short_name"],
                    "dt_source": ov.attrib["dt_source"],
                    "target_connectors": [
                        r.attrib["ref"] for r in ov.findall("./target_connectors/connector_ref")
                    ],
                    "interfaces": [i.text.strip() for i in ov.findall("./interfaces/interface") if i.text],
                    "target_labels": [l.text.strip() for l in ov.findall("./target_labels/label") if l.text],
                }
            )
        branches_map[bname] = {
            "branch": bname,
            "kernel_series": br.attrib["kernel_series"],
            "fdt_file": br.attrib["fdt_file"],
            "overlay_prefix": [p.text.strip() for p in br.findall("./overlay_prefixes/prefix") if p.text],
            "default_overlays": [o.text.strip() for o in br.findall("./default_overlays/overlay_name") if o.text],
            "boot_overlay_delivery": br.attrib["boot_overlay_delivery"],
            "root_compatible": br.attrib["root_compatible"],
            "builtin_overlay_dir": br.attrib["builtin_overlay_dir"],
            "user_overlay_dir": br.attrib["user_overlay_dir"],
            "env_file": br.attrib["env_file"],
            "builtin_env_key": br.attrib["builtin_env_key"],
            "user_env_key": br.attrib["user_env_key"],
            "builtin_prefix_rule": br.attrib["builtin_prefix_rule"],
            "helper_cmd": br.attrib["helper_cmd"],
            "requires_headers_for_includes": br.attrib["requires_headers_for_includes"] == "true",
            "uboot_env_location": br.attrib["uboot_env_location"],
            "boot_order": [b.text.strip() for b in br.findall("./boot_order/item") if b.text],
            "available_overlays": overlays,
        }

    primary_dts_sources = [
        s for s in board_sources if s["kind"] == "dts" and s["locator"] in ("vendor board DTS", "edge board DTS")
    ]
    # Keep only the top-level vendor & edge board DTS paths (first of each) for compact per-item provenance
    compact_dts_sources: List[Dict[str, Any]] = []
    seen_dts_locs: Set[str] = set()
    for s in primary_dts_sources:
        if s["locator"] not in seen_dts_locs:
            seen_dts_locs.add(s["locator"])
            compact_dts_sources.append(s)

    # Power rails (enforce integer _mv fields for F-7)
    power_rails: List[Dict[str, Any]] = []
    rail_by_id: Dict[str, Dict[str, Any]] = {}
    for rail in root.findall("./power_rails/rail"):
        rid = rail.attrib["id"]
        cat = rail.attrib["category"]
        dt_lbl, br_states = _branch_map_from_el(rail)
        r_sources = [_parse_source_el(s) for s in rail.findall("./sources/source")]
        if not r_sources:
            r_sources = compact_dts_sources
        rd: Dict[str, Any] = {
            "id": rid,
            "category": cat,
            "dt_label": dt_lbl,
            "default_status": br_states,
            "sources": _dedupe_sources(r_sources),
        }
        for opt in ("domain", "pmic_ref", "enable_gpio", "active_state", "suspend_policy", "init_role", "controller_ref", "power_rail_ref"):
            if opt in rail.attrib:
                rd[opt] = rail.attrib[opt]
        if "always_on" in rail.attrib:
            rd["always_on"] = rail.attrib["always_on"] == "true"
        for mv_attr in ("nominal_mv", "min_mv", "max_mv"):
            if mv_attr in rail.attrib:
                rd[mv_attr] = int(rail.attrib[mv_attr])
        has_mv = ("nominal_mv" in rd) or ("min_mv" in rd and "max_mv" in rd)
        if not has_mv:
            raise ValueError(f"{board_path}: rail '{rid}' ({cat}) missing integer _mv voltage")
        deps = [r.attrib["ref"] for r in rail.findall("./depends_on_refs/ref_item")]
        if deps:
            rd["depends_on_refs"] = deps
        st_refs = [r.attrib["ref"] for r in rail.findall("./shared_targets/ref_item")]
        if st_refs:
            rd["shared_targets"] = st_refs
        power_rails.append(rd)
        rail_by_id[rid] = rd

    # Board resources & Kahn DAG prerequisites
    resources_by_id = _build_resource_index(root, obs_by_branch)
    all_seed_ids: Set[str] = set()
    used_part_ids: Set[str] = set()

    # Pre-build pad voltage map from schematic io_domains + soc pads
    soc_pads = soc_dict["pads"]
    soc_ctrls = soc_dict["controllers"]
    soc_mods = soc_dict["internal_modules"]
    pad_domain_mv: Dict[str, int] = {}
    if sch_info:
        for pname, pinfo in soc_pads.items():
            dom = sch_info["domains"].get(pinfo["power_domain"])
            if dom:
                pad_domain_mv[pname] = dom["voltage_mv"]

    conflicts: List[Dict[str, Any]] = []
    gaps: List[Dict[str, Any]] = []
    dt_discrepancies: List[Dict[str, Any]] = []

    # Check controller observation MMIO mismatches (cross-source conflicts)
    for branch_name, obs in sorted(obs_by_branch.items()):
        obs_src = obs["sources"][0] if obs["sources"] else {"kind": "board_observation", "path_or_url": obs["path"], "locator": f"{branch_name} observation"}
        for cref, binding in sorted(obs["controller_bindings"].items()):
            sc = soc_ctrls.get(cref)
            if sc and binding.get("sysfs_path"):
                mmio = sc["mmio"]
                sysfs_p = binding["sysfs_path"]
                # Extract `<hex>.<dev>` tokens from sysfs_path to detect MMIO address disagreement
                found_mmios = re.findall(r"([0-9a-fA-F]{8}\.[A-Za-z0-9_-]+)", sysfs_p)
                if found_mmios and mmio.lower() not in [m.lower() for m in found_mmios]:
                    soc_src = next((s for s in soc_dict["sources"] if s["kind"] == "dts"), {"kind": "dts", "path_or_url": f"generated/socs/{soc_ref}.soc.xml", "locator": f"controller {cref}"})
                    conflicts.append(
                        {
                            "id": f"conflict-obs-mmio-{branch_name}-{cref}",
                            "subject": f"controller:{cref}",
                            "attribute": "mmio",
                            "branch": branch_name,
                            "values": [
                                {"value": mmio, "sources": [soc_src]},
                                {"value": found_mmios[-1], "sources": [obs_src]},
                            ],
                        }
                    )

    # Conflict groups
    conflict_groups: List[Dict[str, Any]] = []
    for cg in root.findall("./conflict_groups/conflict_group"):
        members = []
        for mem in cg.findall("./members/member"):
            md: Dict[str, Any] = {"connector_ref": mem.attrib["connector_ref"]}
            if "pin" in mem.attrib:
                md["pin"] = int(mem.attrib["pin"])
            for opt in ("signal", "net"):
                if opt in mem.attrib:
                    md[opt] = mem.attrib[opt]
            members.append(md)
        cgd: Dict[str, Any] = {"id": cg.attrib["id"], "members": members}
        for opt in ("signal", "net"):
            if opt in cg.attrib:
                cgd[opt] = cg.attrib[opt]
        conflict_groups.append(cgd)

    # Unified targets: connectors + internal_modules
    targets: Dict[str, Dict[str, Any]] = {}

    for conn in root.findall("./connectors/connector"):
        cid = conn.attrib["id"]
        c_ifaces = [i.text.strip() for i in conn.findall("./interfaces/interface") if i.text]
        prereq_refs = [r.attrib["ref"] for r in conn.findall("./prerequisite_refs/ref_item")]
        power_rail_refs = [r.attrib["ref"] for r in conn.findall("./power_rail_refs/ref_item")]
        pipeline_refs = [r.attrib["ref"] for r in conn.findall("./pipeline_refs/pipeline_ref_item")]
        controller_refs = [r.attrib["ref"] for r in conn.findall("./controller_refs/controller_item")]

        conn_seeds: Set[str] = set(prereq_refs) | set(power_rail_refs)
        fpc_el = conn.find("./fpc_meta")
        fpc_meta = dict(fpc_el.attrib) if fpc_el is not None else None
        if fpc_meta and fpc_meta.get("clock_ref"):
            conn_seeds.add(fpc_meta["clock_ref"])
        slot_meta = [dict(b.attrib) for b in conn.findall("./slot_meta/bus")]
        for sm in slot_meta:
            if sm.get("clock_ref"):
                conn_seeds.add(sm["clock_ref"])
        dip_switches = [dict(sw.attrib) for sw in conn.findall("./dip_switches/switch")]
        control_signals = [dict(sig.attrib) for sig in conn.findall("./control_signals/signal")]
        for csig in control_signals:
            if csig.get("expander_ref"):
                conn_seeds.add(csig["expander_ref"])

        pins_out: List[Dict[str, Any]] = []
        for pin in conn.findall("./pins/pin"):
            pnum = int(pin.attrib["number"])
            ekind = pin.attrib["endpoint_kind"]
            dstate = pin.attrib["default_state"]
            spad = pin.attrib.get("soc_pad")
            eref = pin.attrib.get("expander_ref")
            eline = pin.attrib.get("expander_line")
            vmv = int(pin.attrib["voltage_mv"]) if "voltage_mv" in pin.attrib else None
            if eref:
                conn_seeds.add(eref)

            part_limits: List[Dict[str, Any]] = []
            for pref_el in pin.findall("./part_refs/part_ref_item"):
                pid = pref_el.attrib["ref"]
                used_part_ids.add(pid)
                plim = {k: v for k, v in parts_limits[pid].items() if not k.startswith("_")}
                if pref_el.attrib.get("ic_ref"):
                    plim["ic_ref"] = pref_el.attrib["ic_ref"]
                part_limits.append(plim)

            functions: List[Dict[str, Any]] = []
            if spad and spad in soc_pads:
                functions = [dict(a) for a in soc_pads[spad]["alts"]]

            cg_refs = [r.attrib["ref"] for r in pin.findall("./conflict_group_refs/ref_item")]

            # Cross-source conflict check: schematic voltage vs board voltage, or unshifted pad domain mismatch
            if sch_info and (cid, pnum) in sch_info["conn_pins"]:
                sp_info = sch_info["conn_pins"][(cid, pnum)]
                sch_mv = sp_info["voltage_mv"]
                if sch_mv is not None and vmv is not None and sch_mv != vmv:
                    conflicts.append(
                        {
                            "id": f"conflict-pin-mv-{cid}-{pnum}",
                            "subject": f"connector:{cid}:pin:{pnum}",
                            "attribute": "voltage_mv",
                            "values": [
                                {"value": vmv, "sources": [{"kind": "schematic", "path_or_url": f"generated/boards/{bid}/{rev}.board.xml", "locator": f"{cid} pin {pnum}"}]},
                                {"value": sch_mv, "sources": [{"kind": "schematic", "path_or_url": sch_info["path"], "locator": f"page {sp_info['page_index']} ({sp_info['page_name']}) {cid} pin {pnum}"}]},
                            ],
                        }
                    )
            if spad and vmv is not None and spad in pad_domain_mv and not part_limits and not pin.attrib.get("isolator_ref"):
                pmv = pad_domain_mv[spad]
                if vmv != pmv:
                    sch_src = {"kind": "schematic", "path_or_url": sch_info["path"] if sch_info else f"inputs/schematics/{bid}-{rev}.sch.xml", "locator": f"io_domain for {spad}"}
                    brd_src = {"kind": "schematic", "path_or_url": f"generated/boards/{bid}/{rev}.board.xml", "locator": f"{cid} pin {pnum}"}
                    conflicts.append(
                        {
                            "id": f"conflict-unshifted-mv-{cid}-{pnum}",
                            "subject": f"connector:{cid}:pin:{pnum}",
                            "attribute": "voltage_mv",
                            "values": [
                                {"value": vmv, "sources": [brd_src]},
                                {"value": pmv, "sources": [sch_src]},
                            ],
                        }
                    )
            # Check part_limits voltage envelope against pin_mv and pad_mv
            for plim in part_limits:
                vmax = parts_limits[plim["part_id"]].get("_vccb_max_mv")
                if vmv is not None and vmax is not None and vmv > vmax:
                    conflicts.append(
                        {
                            "id": f"conflict-part-vmax-{cid}-{pnum}-{plim['part_id']}",
                            "subject": f"connector:{cid}:pin:{pnum}",
                            "attribute": "max_voltage_mv",
                            "values": [
                                {"value": vmv, "sources": [{"kind": "schematic", "path_or_url": f"generated/boards/{bid}/{rev}.board.xml", "locator": f"{cid} pin {pnum}"}]},
                                {"value": vmax, "sources": parts_sources.get(plim["part_id"], [])},
                            ],
                        }
                    )

            pin_obj: Dict[str, Any] = {
                "number": pnum,
                "name": pin.attrib["name"],
                "net_name": pin.attrib.get("net"),
                "endpoint_kind": ekind,
                "default_state": dstate,
                "soc_pad": spad,
                "expander_ref": eref,
                "expander_line": eline,
                "voltage_mv": vmv,
                "part_limits": part_limits,
                "functions": functions,
                "conflict_group_refs": cg_refs,
            }
            if pin.attrib.get("isolator_ref"):
                pin_obj["isolator_ref"] = pin.attrib["isolator_ref"]
            if pin.attrib.get("isolator_kind"):
                pin_obj["isolator_kind"] = pin.attrib["isolator_kind"]
            pins_out.append(pin_obj)

        all_seed_ids.update(conn_seeds)
        conn_prereq_ids = _expand_prerequisites_for_seeds(conn_seeds, resources_by_id)

        # Pre-index related_topics strictly from non-empty interfaces (F-9)
        rel_topics = (
            sorted({tp for ifc in c_ifaces for tp in topic_iface_idx.get(ifc, [])})
            if c_ifaces
            else []
        )

        # Pre-compute per-connector pinctrl_groups and mux_group_conflicts
        pinctrl_acc: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for p in pins_out:
            sp = p.get("soc_pad")
            if not sp:
                continue
            for fn in p["functions"]:
                mgrp = fn.get("mux_group")
                dt_pc = fn.get("dt_pinctrl")
                if mgrp is None and dt_pc is None:
                    continue
                mgrp_key = mgrp or "default"
                cref = fn["controller_ref"]
                grp = pinctrl_acc.setdefault(
                    (cref, mgrp_key),
                    {"controller_ref": cref, "mux_group": mgrp_key, "pins": [], "dt_pinctrl_phandles": []},
                )
                sig_suf = f"/{fn['signal']}" if fn.get("signal") else ""
                pdesc = f"{cid}:{p['number']}({sp}:{fn['fn']}{sig_suf})"
                if pdesc not in grp["pins"]:
                    grp["pins"].append(pdesc)
                if dt_pc:
                    for tok in dt_pc.split():
                        if tok not in grp["dt_pinctrl_phandles"]:
                            grp["dt_pinctrl_phandles"].append(tok)

        conn_obj: Dict[str, Any] = {
            "id": cid,
            "target_kind": "connector",
            "class": conn.attrib["class"],
            "label": conn.attrib["label"],
            "silkscreen": conn.attrib["silkscreen"],
            "interfaces": c_ifaces,
            "related_topics": rel_topics,
            "prerequisite_refs": prereq_refs,
            "prerequisite_ids": conn_prereq_ids,
            "power_rail_refs": power_rail_refs,
            "pipeline_refs": pipeline_refs,
            "controller_refs": controller_refs,
            "pins": pins_out,
            "pinctrl_groups": [pinctrl_acc[k] for k in sorted(pinctrl_acc)],
        }
        for opt in ("pitch_mm", "form_factor", "max_capability", "shared_with", "default_pinctrl"):
            if opt in conn.attrib:
                conn_obj[opt] = conn.attrib[opt]
        if "pin_count" in conn.attrib:
            conn_obj["pin_count"] = int(conn.attrib["pin_count"])
        if "nominal_mv" in conn.attrib:
            conn_obj["nominal_mv"] = int(conn.attrib["nominal_mv"])
        if "sim_slot" in conn.attrib:
            conn_obj["sim_slot"] = conn.attrib["sim_slot"] == "true"
        if conn.attrib["class"] == "pin_header":
            conn_obj["wiring_svg"] = f"assets/wiring/{bid}-{rev}-{cid}.svg"
        if fpc_meta is not None:
            conn_obj["fpc_meta"] = fpc_meta
        if slot_meta:
            conn_obj["slot_meta"] = slot_meta
        if dip_switches:
            conn_obj["dip_switches"] = dip_switches
        if control_signals:
            conn_obj["control_signals"] = control_signals
        targets[cid] = conn_obj

    # Internal modules unified into targets{}
    for mod in root.findall("./internal_modules/module"):
        mid = mod.attrib["id"]
        sref = mod.attrib["soc_module_ref"]
        miface = mod.attrib["interface"]
        smod = soc_mods[sref]

        dt_lbl_map, br_states = _branch_map_from_el(mod, default_dt_label=smod["dt_label"])
        compat_map: Dict[str, Optional[str]] = {}
        opp_map: Dict[str, Optional[Dict[str, Any]]] = {}
        rates_map: Dict[str, List[int]] = {}
        for bname in ("vendor", "edge"):
            sbr = smod["branches"].get(bname)
            b_state = br_states.get(bname, "absent")
            if b_state == "absent":
                compat_map[bname] = None
                opp_map[bname] = None
                rates_map[bname] = []
                continue
            b_comp = None
            for mb_el in mod.findall("./branches/branch"):
                if mb_el.attrib["name"] == bname and mb_el.attrib.get("compatible"):
                    b_comp = mb_el.attrib["compatible"]
            if b_comp is None and sbr:
                b_comp = sbr.get("compatible")
            if b_comp is None:
                b_comp = smod.get("compatible")
            compat_map[bname] = b_comp
            opp_map[bname] = sbr.get("opp_table") if sbr else None
            rates_map[bname] = list(sbr.get("normal_rates_hz", [])) if sbr else []

        sup_refs = [
            {"ref": rr.attrib["ref"], "supply_name": rr.attrib["supply_name"]}
            for rr in mod.findall("./supply_rail_refs/rail_ref_item")
        ]
        for sr in sup_refs:
            all_seed_ids.add(sr["ref"])
        sup_rails: List[Dict[str, Any]] = []
        for sr in sup_refs:
            r_obj = rail_by_id.get(sr["ref"])
            if r_obj:
                entry: Dict[str, Any] = {
                    "id": r_obj["id"],
                    "supply_name": sr["supply_name"],
                    "dt_label": r_obj["dt_label"],
                }
                for mv_k in ("domain", "nominal_mv", "min_mv", "max_mv"):
                    if mv_k in r_obj:
                        entry[mv_k] = r_obj[mv_k]
                sup_rails.append(entry)

        # Match overlays per branch targeting this module's dt_label or companions
        mod_ovs: Dict[str, List[Dict[str, Any]]] = {}
        comp_labels = {c["dt_label"].lstrip("&") for c in smod.get("companion_nodes", [])}
        for bname, bdata in branches_map.items():
            dl = (dt_lbl_map.get(bname) or "").lstrip("&")
            match_labels = ({dl} if dl else set()) | comp_labels
            matched = [
                {
                    "name": ov["name"],
                    "short_name": ov["short_name"],
                    "dt_source": ov["dt_source"],
                    "interfaces": ov["interfaces"],
                }
                for ov in bdata["available_overlays"]
                if (set(ov.get("target_labels", [])) & match_labels)
                or (miface in ov.get("interfaces", []))
            ]
            mod_ovs[bname] = matched

        m_sources = [_parse_source_el(s) for s in mod.findall("./sources/source")]
        if not m_sources:
            m_sources = [s for s in board_sources if s["kind"] == "dts"][:2]

        mod_prereq_ids = _expand_prerequisites_for_seeds({sr["ref"] for sr in sup_refs}, resources_by_id)
        mod_rel_topics = sorted(topic_iface_idx.get(miface, []))

        targets[mid] = {
            "id": mid,
            "target_kind": "internal_module",
            "soc_module_ref": sref,
            "interface": miface,
            "interfaces": [miface],
            "related_topics": mod_rel_topics,
            "mmio": smod["mmio"],
            "compatible": compat_map,
            "dt_label": dt_lbl_map,
            "default_status": br_states,
            "opp_table": opp_map,
            "normal_rates_hz": rates_map,
            "supply_rail_refs": sup_refs,
            "supply_rails": sup_rails,
            "prerequisite_ids": mod_prereq_ids,
            "companion_nodes": smod.get("companion_nodes", []),
            "available_overlays": mod_ovs,
            "sources": _dedupe_sources(m_sources),
        }

        for bname, st in br_states.items():
            if st == "disabled_by_default":
                dt_discrepancies.append(
                    {
                        "target_ref": mid,
                        "branch": bname,
                        "status": "disabled_by_default",
                        "dt_label": dt_lbl_map.get(bname),
                    }
                )

    # Occupied nodes, clocks, controls, bridges -> board_resources
    occupied_nodes: List[Dict[str, Any]] = []
    for occ in root.findall("./onboard_occupied/item"):
        oid = occ.attrib["id"]
        dt_lbl, br_states = _branch_map_from_el(occ)
        od: Dict[str, Any] = {
            "id": oid,
            "controller_ref": occ.attrib["controller_ref"],
            "interface": occ.attrib["interface"],
            "device": occ.attrib["device"],
            "init_role": occ.attrib["init_role"],
            "dt_label": dt_lbl,
            "default_status": br_states,
        }
        for opt in ("address", "power_rail_ref", "gpio_or_control"):
            if opt in occ.attrib:
                od[opt] = occ.attrib[opt]
        # Merge observation expander binding if present
        exp_obs: Dict[str, Any] = {}
        for bname, obs in sorted(obs_by_branch.items()):
            if oid in obs["expander_bindings"]:
                exp_obs[bname] = obs["expander_bindings"][oid]
        if exp_obs:
            od["observation_bindings"] = exp_obs
        occupied_nodes.append(od)

    onboard_controls: List[Dict[str, Any]] = []
    for ctrl in root.findall("./onboard_controls/control"):
        dt_lbl, br_states = _branch_map_from_el(ctrl)
        cd: Dict[str, Any] = {
            "id": ctrl.attrib["id"],
            "kind": ctrl.attrib["kind"],
            "label": ctrl.attrib["label"],
            "dt_label": dt_lbl,
            "default_status": br_states,
        }
        for opt in ("controller_ref", "gpio_or_node", "active_state"):
            if opt in ctrl.attrib:
                cd[opt] = ctrl.attrib[opt]
        onboard_controls.append(cd)

    board_clocks: List[Dict[str, Any]] = []
    for clk in root.findall("./board_clocks/clock"):
        dt_lbl, br_states = _branch_map_from_el(clk)
        ckd: Dict[str, Any] = {
            "id": clk.attrib["id"],
            "kind": clk.attrib["kind"],
            "freq_hz": int(clk.attrib["freq_hz"]),
            "dt_label": dt_lbl,
            "default_status": br_states,
        }
        for opt in ("init_role", "controller_ref", "power_rail_ref", "gpio_or_control"):
            if opt in clk.attrib:
                ckd[opt] = clk.attrib[opt]
        board_clocks.append(ckd)

    board_bridges: List[Dict[str, Any]] = []
    for br in root.findall("./board_bridges/bridge"):
        dt_lbl, br_states = _branch_map_from_el(br)
        bgd: Dict[str, Any] = {
            "id": br.attrib["id"],
            "init_role": br.attrib["init_role"],
            "device": br.attrib["device"],
            "dt_label": dt_lbl,
            "default_status": br_states,
        }
        for opt in ("part_ref", "controller_ref", "power_rail_ref", "hardware_condition", "gpio_or_control"):
            if opt in br.attrib:
                bgd[opt] = br.attrib[opt]
        if bgd.get("part_ref"):
            used_part_ids.add(bgd["part_ref"])
        board_bridges.append(bgd)

    all_control_signals: List[Dict[str, Any]] = []
    for tid, t in targets.items():
        if t["target_kind"] == "connector":
            for sig in t.get("control_signals", []):
                all_control_signals.append({"connector_ref": tid, **sig})

    ordered_prereq_ids = _expand_prerequisites_for_seeds(all_seed_ids, resources_by_id)
    prerequisites = [resources_by_id[rid] for rid in ordered_prereq_ids]

    board_resources = {
        "occupied_nodes": occupied_nodes,
        "board_clocks": board_clocks,
        "power_rails": [
            {
                k: r[k]
                for k in (
                    "id",
                    "category",
                    "domain",
                    "dt_label",
                    "default_status",
                    "nominal_mv",
                    "min_mv",
                    "max_mv",
                    "enable_gpio",
                    "active_state",
                )
                if k in r
            }
            for r in power_rails
        ],
        "control_signals": all_control_signals,
        "onboard_controls": onboard_controls,
        "board_bridges": board_bridges,
        "prerequisites": prerequisites,
    }

    slot_allocations = [dict(al.attrib) for al in root.findall("./slot_allocations/allocation")]

    # System traits
    st_el = root.find("./system_traits")
    assert st_el is not None
    ee_el = st_el.find("./identity_eeprom")
    assert ee_el is not None
    ee_obj: Dict[str, Any] = {"present": ee_el.attrib["present"] == "true"}
    for opt in ("i2c_controller_ref", "address", "magic_hex", "board_code"):
        ee_obj[opt] = ee_el.attrib.get(opt)
    hw_el = st_el.find("./hw_id")
    assert hw_el is not None
    hw_obj = {"method": hw_el.attrib["method"], "channel_or_gpios": hw_el.attrib.get("channel_or_gpios")}

    bmt_el = st_el.find("./boot_media_topology")
    assert bmt_el is not None
    uboot_env_loc = {
        br.attrib["name"]: br.attrib["value"] for br in bmt_el.findall("./uboot_env_location/branch")
    }
    boot_order = {
        br.attrib["name"]: [it.text.strip() for it in br.findall("./item") if it.text]
        for br in bmt_el.findall("./boot_order/branch")
    }
    storage_ctrls = [
        it.text.strip() for it in bmt_el.findall("./storage_controllers/item") if it.text
    ]

    wdt_el = st_el.find("./watchdog")
    assert wdt_el is not None
    wdt_dt_lbl, wdt_states = _branch_map_from_el(wdt_el)
    wdt_obj = {
        "topology": wdt_el.attrib["topology"],
        "device": wdt_el.attrib.get("device"),
        "mmio": wdt_el.attrib.get("mmio"),
        "dt_label": wdt_dt_lbl if wdt_dt_lbl else None,
        "default_status": wdt_states if wdt_states else None,
        "reset_persists_across_reboot": wdt_el.attrib["reset_persists_across_reboot"] == "true",
        "i2c_bus_and_addr": wdt_el.attrib.get("i2c_bus_and_addr"),
    }

    ps_el = st_el.find("./power_and_suspend")
    assert ps_el is not None
    rc_el = st_el.find("./recovery_controls")
    assert rc_el is not None

    # Observation status & missing-observation gaps (INV-3 / E02-REQ-09 / OQ-2)
    if obs_list:
        latest_obs_at = max(o["observed_at"] for o in obs_list)
        obs_status = {"state": "present", "observed_at": latest_obs_at}
    else:
        obs_status = {"state": "missing", "observed_at": None}

    obs_status_by_branch: Dict[str, Dict[str, Any]] = {}
    ctrl_obs_by_branch: Dict[str, Dict[str, Dict[str, str]]] = {}
    for bname in ("vendor", "edge"):
        o = obs_by_branch.get(bname)
        if o is not None:
            obs_status_by_branch[bname] = {"state": "present", "observed_at": o["observed_at"]}
            ctrl_obs_by_branch[bname] = o["controller_bindings"]
        else:
            obs_status_by_branch[bname] = {"state": "missing", "observed_at": None}
            ctrl_obs_by_branch[bname] = {}
            gaps.append(
                {
                    "id": f"gap-observation-{bname}",
                    "kind": "missing_observation",
                    "branch": bname,
                    "missing_fields": ["controller_bindings", "expander_bindings"],
                    "minimal_check": "ssh <board> python3 - < scripts/probe.py",
                }
            )

    # Derive dtb_and_overlays from branches_map (F-4) and switched_rail_ids from power_rails (F-4)
    system_traits: Dict[str, Any] = {
        "board_id": bid,
        "boot_soc": st_el.findtext("boot_soc", "").strip(),
        "boardfamily": st_el.findtext("boardfamily", "").strip(),
        "identity_eeprom": ee_obj,
        "hw_id": hw_obj,
        "boot_media_topology": {
            "spi_nor_present": bmt_el.attrib["spi_nor_present"] == "true",
            "uboot_env_location": uboot_env_loc,
            "boot_order": boot_order,
            "storage_controllers": storage_ctrls,
        },
        "dtb_and_overlays": {
            "fdt_file": {bn: bv["fdt_file"] for bn, bv in branches_map.items()},
            "overlay_prefix": {bn: bv["overlay_prefix"] for bn, bv in branches_map.items()},
            "default_overlays": {bn: bv["default_overlays"] for bn, bv in branches_map.items()},
            "boot_overlay_delivery": {bn: bv["boot_overlay_delivery"] for bn, bv in branches_map.items()},
        },
        "watchdog": wdt_obj,
        "switched_rail_ids": sorted(
            r["id"] for r in power_rails if r["category"] == "peripheral_switched"
        ),
        "default_allow_suspend": ps_el.attrib["default_allow_suspend"] == "true",
        "recovery_controls": dict(rc_el.attrib),
        "dkms_packages": [
            it.text.strip() for it in st_el.findall("./dkms_packages/item") if it.text
        ],
        "observation_status": obs_status,
    }

    rev_obj: Dict[str, Any] = {
        "targets": targets,
        "conflict_groups": conflict_groups,
        "power_rails": power_rails,
        "board_resources": board_resources,
        "slot_allocations": slot_allocations,
        "branches": branches_map,
        "system_traits": system_traits,
        "observation_status": {
            **obs_status,
            "by_branch": obs_status_by_branch,
            "controller_bindings": ctrl_obs_by_branch,
        },
        "gaps": gaps,
        "conflicts": conflicts,
        "observation_sources_by_branch": obs_sources_by_branch,
        "sources": _dedupe_sources(board_sources),
    }

    board_meta = {
        "id": bid,
        "commercial_name": root.attrib["commercial_name"],
        "vendor": root.attrib["vendor"],
        "soc_ref": soc_ref,
        "aliases": aliases,
        "part_sources": {pid: parts_sources[pid] for pid in sorted(used_part_ids) if pid in parts_sources},
    }
    return {"meta": board_meta, "revision": rev, "rev_data": rev_obj, "dt_discrepancies": dt_discrepancies}, {}


def compile_catalog(skill_dir: Path | str) -> Tuple[Dict[str, Any], Dict[str, str], str]:
    """Compile catalog.json v2, wiring/*.svg map, and SUPPORT.md deterministically in memory.

    Returns (catalog_dict, svg_by_rel_path, support_md_text).
    """
    root = Path(skill_dir).resolve()
    schemas_dir = root / "assets" / "schemas"
    data_dir = root / "assets" / "data"

    layout_errs = schema.check_data_layout(data_dir)
    if layout_errs:
        raise ValueError("AD-22 data layout error:\n" + "\n".join(layout_errs))
    val_errs = schema.validate_all(schemas_dir, data_dir)
    if val_errs:
        raise ValueError("Schema validation failed:\n" + "\n".join(val_errs))

    xsd_enums = schema.load_xsd_enums(schemas_dir)
    valid_interfaces = list(xsd_enums["InterfaceType"])

    topics, topic_errs = load_topics(root, schemas_dir)
    if topic_errs:
        raise ValueError("Topic frontmatter validation failed:\n" + "\n".join(topic_errs))
    topic_iface_idx = build_topic_interface_index(topics)

    parts_limits, parts_sources = _load_parts(data_dir / "inputs" / "parts")
    obs_by_board_rev = _load_observations(data_dir / "inputs" / "observations")
    sch_by_board_rev = _load_schematic_domains_and_pins(data_dir / "inputs" / "schematics")

    socs_out: Dict[str, Dict[str, Any]] = {}
    for sp in sorted((data_dir / "generated" / "socs").glob("*.soc.xml")):
        sdict = _load_soc_dict(sp)
        socs_out[sdict["id"]] = sdict

    boards_out: Dict[str, Dict[str, Any]] = {}
    support_boards: List[Dict[str, Any]] = []

    for bp in sorted((data_dir / "generated" / "boards").glob("*/*.board.xml")):
        b_root = ET.fromstring(bp.read_bytes())
        bid = b_root.attrib["id"]
        rev = b_root.attrib["revision"]
        soc_ref = b_root.attrib["soc_ref"]
        compiled_rev, _ = _compile_board_revision(
            bp,
            socs_out[soc_ref],
            parts_limits,
            parts_sources,
            obs_by_board_rev.get((bid, rev), []),
            sch_by_board_rev.get((bid, rev)),
            topic_iface_idx,
        )
        meta = compiled_rev["meta"]
        rev_data = compiled_rev["rev_data"]
        rev_data["dt_discrepancies"] = compiled_rev["dt_discrepancies"]

        if bid not in boards_out:
            boards_out[bid] = {
                "id": bid,
                "commercial_name": meta["commercial_name"],
                "vendor": meta["vendor"],
                "soc_ref": meta["soc_ref"],
                "aliases": meta["aliases"],
                "part_sources": dict(meta["part_sources"]),
                "revisions": {},
            }
        else:
            boards_out[bid]["part_sources"].update(meta["part_sources"])
        boards_out[bid]["revisions"][rev] = rev_data

    # Build objective support_index
    for bid, bdata in sorted(boards_out.items()):
        for rev, rdata in sorted(bdata["revisions"].items()):
            conns_idx: List[Dict[str, Any]] = []
            mods_idx: List[Dict[str, Any]] = []
            for tid, t in rdata["targets"].items():
                if t["target_kind"] == "connector":
                    conns_idx.append(
                        {
                            "id": tid,
                            "class": t["class"],
                            "silkscreen": t["silkscreen"],
                            "interfaces": list(t["interfaces"]),
                            "pin_count": len(t.get("pins", [])) or t.get("pin_count"),
                            "wiring_svg": t.get("wiring_svg"),
                        }
                    )
                else:
                    mods_idx.append(
                        {
                            "id": tid,
                            "interface": t["interface"],
                            "mmio": t["mmio"],
                            "default_status": dict(t["default_status"]),
                        }
                    )
            support_boards.append(
                {
                    "soc": bdata["soc_ref"],
                    "board": bid,
                    "commercial_name": bdata["commercial_name"],
                    "revision": rev,
                    "branches": sorted(rdata["branches"].keys()),
                    "observation_state": rdata["observation_status"]["state"],
                    "connectors": conns_idx,
                    "internal_modules": mods_idx,
                }
            )

    catalog: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_by": "seeed-rk-peripherals/scripts/tools/maintain.py",
        "socs": socs_out,
        "boards": boards_out,
        "support_index": {
            "valid_interfaces": valid_interfaces,
            "topic_interfaces": topic_iface_idx,
            "topics": [
                {
                    "path": t["path"],
                    "topic_id": t["meta"].get("topic_id"),
                    "title": t["meta"].get("title"),
                    "interfaces": t["meta"].get("interfaces", []),
                }
                for t in topics
                if t.get("meta", {}).get("skill") == "seeed-rk-peripherals"
            ],
            "boards": support_boards,
        },
    }

    svg_map = render_all_wiring_svgs(catalog)
    support_md = render_support_md(catalog)
    return catalog, svg_map, support_md


# ---------------------------------------------------------------------------
# Deterministic SVG & SUPPORT.md renderers
# ---------------------------------------------------------------------------


def _pin_fill_color(pin: Dict[str, Any]) -> Tuple[str, str]:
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


def render_pin_header_svg(board_id: str, revision: str, connector: Dict[str, Any]) -> str:
    """Render deterministic SVG 1.1 pinout diagram directly from compiled catalog target."""
    pins = sorted(connector.get("pins", []), key=lambda p: p.get("number", 0))
    two_col = len(pins) > 6 and len(pins) % 2 == 0
    rows = (len(pins) + 1) // 2 if two_col else len(pins)

    row_h = 38 if two_col else 36
    header_h = 64
    legend_h = 44
    width = 1360 if two_col else 720
    height = header_h + rows * row_h + legend_h + 24

    title = html.escape(f"{board_id} ({revision}) — {connector['label']} [{connector['id']}]")
    lines: List[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="monospace, sans-serif">',
        f'  <rect x="0" y="0" width="{width}" height="{height}" fill="#ffffff"/>',
        f'  <text x="16" y="28" font-size="15" font-weight="bold" fill="#212529">{title}</text>',
        f'  <text x="16" y="48" font-size="11" fill="#495057">'
        f'Generated from catalog.json v2 (pin_header · {len(pins)} pins)</text>',
    ]

    def _pin_voltage_label(p: Dict[str, Any]) -> str:
        if p.get("voltage_mv") is not None:
            return f"{p['voltage_mv']}mV"
        if p.get("endpoint_kind") == "gnd":
            return "GND"
        if p.get("endpoint_kind") == "nc":
            return "NC"
        return "unspecified"

    def _pin_line1(p: Dict[str, Any]) -> str:
        badge = " [!]" if p.get("conflict_group_refs") else ""
        pad_part = f" [{p['soc_pad']}]" if p.get("soc_pad") else ""
        return f"{p['name']}{pad_part} ({_pin_voltage_label(p)}){badge}"

    def _pin_line2(p: Dict[str, Any]) -> str:
        non_gpio_fns = [
            fn["fn"]
            for fn in p.get("functions", [])
            if fn.get("interface") != "gpio" and fn.get("fn")
        ]
        if non_gpio_fns:
            return " / ".join(non_gpio_fns)
        if p.get("endpoint_kind") == "io_expander" and p.get("expander_ref"):
            return f"io_expander:{p['expander_ref']}:{p.get('expander_line', '')}"
        return ""

    if two_col:
        center_x = width // 2
        for pin in pins:
            num = pin["number"]
            is_left = num % 2 == 1
            row_idx = (num - 1) // 2
            y = header_h + row_idx * row_h
            fill, stroke = _pin_fill_color(pin)
            text_fill = "#ffffff" if fill == "#343a40" else "#212529"
            dash = ' stroke-dasharray="3,2"' if pin.get("default_state") == "nc_by_default" else ""
            cx = center_x - 18 if is_left else center_x + 18
            lines.append(
                f'  <circle cx="{cx}" cy="{y + 16}" r="10" fill="{fill}" stroke="{stroke}" stroke-width="1.5"{dash}/>'
            )
            lines.append(
                f'  <text x="{cx}" y="{y + 20}" font-size="10" text-anchor="middle" fill="{text_fill}">{num}</text>'
            )
            l1 = html.escape(_pin_line1(pin))
            l2 = html.escape(_pin_line2(pin))
            anchor = "end" if is_left else "start"
            tx = cx - 18 if is_left else cx + 18
            lines.append(
                f'  <text x="{tx}" y="{y + 14}" font-size="11" text-anchor="{anchor}" fill="#212529">{l1}</text>'
            )
            if l2:
                lines.append(
                    f'  <text x="{tx}" y="{y + 28}" font-size="9" text-anchor="{anchor}" fill="#495057">{l2}</text>'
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
                f'  <circle cx="{cx}" cy="{y + 16}" r="10" fill="{fill}" stroke="{stroke}" stroke-width="1.5"{dash}/>'
            )
            lines.append(
                f'  <text x="{cx}" y="{y + 20}" font-size="10" text-anchor="middle" fill="{text_fill}">{num}</text>'
            )
            l1 = html.escape(_pin_line1(pin))
            l2 = html.escape(_pin_line2(pin))
            lines.append(
                f'  <text x="{cx + 18}" y="{y + 14}" font-size="11" text-anchor="start" fill="#212529">{l1}</text>'
            )
            if l2:
                lines.append(
                    f'  <text x="{cx + 18}" y="{y + 28}" font-size="9" text-anchor="start" fill="#495057">{l2}</text>'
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


def render_all_wiring_svgs(catalog: Dict[str, Any]) -> Dict[str, str]:
    """Return relative-path -> SVG XML text for every pin_header connector."""
    svgs: Dict[str, str] = {}
    for bid, bdata in sorted(catalog["boards"].items()):
        for rev, rdata in sorted(bdata["revisions"].items()):
            for tid, target in rdata["targets"].items():
                if target.get("target_kind") == "connector" and target.get("class") == "pin_header":
                    rel = f"assets/wiring/{bid}-{rev}-{tid}.svg"
                    svgs[rel] = render_pin_header_svg(bid, rev, target)
    return svgs


def render_support_md(catalog: Dict[str, Any]) -> str:
    """Render objective references/SUPPORT.md v2 from catalog['support_index'] (zero 5-state labels)."""
    boards = catalog.get("support_index", {}).get("boards", [])
    lines: List[str] = [
        "# Seeed RK Peripherals Support Catalog",
        "",
        "> Auto-generated by `maintain.py build` from `assets/catalog.json` (`schema_version: 2.0.0`).",
        "> Do not edit manually; update `assets/data/inputs/` and re-run `maintain.py build`.",
        "",
        "## Archived Boards",
        "",
        "| SoC | Board | Revision | Branches | Connectors | Internal Modules | Live Observation |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for b in boards:
        branches = ", ".join(b["branches"])
        lines.append(
            f"| `{b['soc']}` | `{b['board']}` | `{b['revision']}` | `{branches}` "
            f"| {len(b['connectors'])} | {len(b['internal_modules'])} | `{b['observation_state']}` |"
        )

    lines.extend(["", "## Connectors", ""])
    lines.extend(
        [
            "| Board | Revision | Connector | Class | Silkscreen | Interfaces | Pins | Wiring Diagram |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for b in boards:
        for c in b["connectors"]:
            ifaces = ", ".join(f"`{i}`" for i in c["interfaces"]) if c["interfaces"] else "-"
            pcount = str(c["pin_count"]) if c.get("pin_count") is not None else "-"
            svg_cell = f"[SVG](../{c['wiring_svg']})" if c.get("wiring_svg") else "-"
            lines.append(
                f"| `{b['board']}` | `{b['revision']}` | `{c['id']}` | `{c['class']}` "
                f"| `{c['silkscreen']}` | {ifaces} | {pcount} | {svg_cell} |"
            )

    lines.extend(["", "## SoC Internal Modules", ""])
    lines.extend(
        [
            "| Board | Revision | Module | Interface | MMIO | Vendor Default | Edge Default |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for b in boards:
        for m in b["internal_modules"]:
            ds = m["default_status"]
            lines.append(
                f"| `{b['board']}` | `{b['revision']}` | `{m['id']}` | `{m['interface']}` "
                f"| `{m['mmio']}` | `{ds.get('vendor', 'absent')}` | `{ds.get('edge', 'absent')}` |"
            )
    lines.append("")
    return "\n".join(lines)


def serialize_catalog_json(catalog: Dict[str, Any]) -> str:
    return json.dumps(catalog, ensure_ascii=False, indent=2) + "\n"
