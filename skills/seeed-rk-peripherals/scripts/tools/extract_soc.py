#!/usr/bin/env python3
"""Offline deterministic SoC extractor driven purely by inputs/recipes/soc-*.recipe.xml.

Implements AD-16, AD-22, AD-27, E02-REQ-04/04a/06:
- Zero board-specific or SoC-specific branches in Python.
- Comment/string-safe DTS & pinctrl parser with strict balanced-brace checking.
- Preserves all physical GPIO pads (including RK_FUNC_GPIO and pure GPIO pads).
- Classifies pinctrl groups BEFORE skipping *_idle/*_gpio/*_sleep pseudo-alts; emits 0 pseudo-alts.
- Hard-fails on unregistered controllers, unknown mux groups, missing dts_label_edge, or unbalanced braces.
- Filters OPP entries by recipe opp_hw_mask (zero duplicate freq_hz per opp_table) strictly per branch.
- Validates serialized XML bytes against soc.xsd BEFORE writing out_path.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import schema  # noqa: E402

PAD_NAME_RE = re.compile(r"^GPIO(\d+)_([A-D])([0-7])$")
RK_PIN_ENTRY_RE = re.compile(
    r"(?:/\*\s*([A-Za-z0-9_]+)\s*\*/\s*)?<\s*(\d+)\s+RK_P([A-D])([0-7])\s+[A-Za-z0-9_]+\s+(&[A-Za-z0-9_]+)\s*>"
)
PWM_PIN_CH_RE = re.compile(r"pwm(\d+)(?:m\d+)?_ch(\d+)")
MUX_GROUP_RE = re.compile(r"(?:_|^)(m\d+)(?:_|$)")
PSEUDO_ALT_RE = re.compile(r"(?:_idle|_gpio|_gpio_func|_sleep)$")

PERIPHERAL_NODE_PREFIXES: Tuple[str, ...] = (
    "gpio@",
    "i2c@",
    "spi@",
    "serial@",
    "can@",
    "pwm@",
    "sai@",
    "i2s@",
    "pdm@",
    "spdif-tx@",
    "spdif-rx@",
    "mmc@",
    "usb@",
    "pcie@",
    "ethernet@",
    "dsi@",
    "hdmi@",
    "dp@",
    "edp@",
    "csi2-dphy",
    "saradc@",
    "watchdog@",
    "hdmirx-controller@",
)


def _blank_dts(text: str, *, blank_strings: bool) -> str:
    """Return same-length text with DTS comments (and optionally strings) blanked to spaces."""
    out: List[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "*":
            out.append("  ")
            i += 2
            while i < n:
                if text[i] == "*" and i + 1 < n and text[i + 1] == "/":
                    out.append("  ")
                    i += 2
                    break
                out.append("\n" if text[i] == "\n" else " ")
                i += 1
        elif ch == "/" and nxt == "/":
            out.append("  ")
            i += 2
            while i < n and text[i] != "\n":
                out.append(" ")
                i += 1
        elif ch == '"':
            out.append(" " if blank_strings else '"')
            i += 1
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    out.append("  " if blank_strings else text[i : i + 2])
                    i += 2
                    continue
                if text[i] == '"':
                    out.append(" " if blank_strings else '"')
                    i += 1
                    break
                if blank_strings:
                    out.append("\n" if text[i] == "\n" else " ")
                else:
                    out.append(text[i])
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def strip_dts_comments(text: str) -> str:
    """Return same-length text with DTS block and line comments blanked, preserving string literals."""
    return _blank_dts(text, blank_strings=False)


def strip_dts_comments_and_strings(text: str) -> str:
    """Return a same-length string with comments and string literals blanked to spaces (preserving newlines).

    Allows brace matching and label scanning to ignore `{` / `}` inside `/* ... */`, `// ...`, and `"..."`,
    while keeping character offsets identical to `text`.
    """
    return _blank_dts(text, blank_strings=True)


def check_balanced_braces(text: str, path_label: str) -> str:
    """Strip comments/strings and verify braces are strictly balanced."""
    clean = strip_dts_comments_and_strings(text)
    depth = 0
    line = 1
    for ch in clean:
        if ch == "\n":
            line += 1
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                raise ValueError(f"{path_label}:{line}: unexpected closing brace '}}'")
    if depth != 0:
        raise ValueError(f"{path_label}: unbalanced braces at EOF (remaining depth={depth})")
    return clean


def _find_matching_brace(clean: str, open_idx: int, path_label: str) -> int:
    depth = 0
    for idx in range(open_idx, len(clean)):
        if clean[idx] == "{":
            depth += 1
        elif clean[idx] == "}":
            depth -= 1
            if depth == 0:
                return idx
    raise ValueError(f"{path_label}: unclosed block starting at offset {open_idx}")


def parse_dts_nodes(raw_text: str, path_label: str) -> Dict[str, Dict[str, Any]]:
    """Parse DTS/DTSI into label -> node metadata (including subnodes & properties)."""
    clean = check_balanced_braces(raw_text, path_label)
    nodes: Dict[str, Dict[str, Any]] = {}

    # Scan label declarations `lbl1: lbl2: node_name {` or override `&lbl {`
    decl_re = re.compile(r"((?:[A-Za-z0-9_]+\s*:\s*)+)([A-Za-z0-9_.,@-]+)\s*\{")
    for m in decl_re.finditer(clean):
        labels = re.findall(r"([A-Za-z0-9_]+)\s*:", m.group(1))
        node_full = m.group(2)
        open_idx = m.end() - 1
        close_idx = _find_matching_brace(clean, open_idx, path_label)
        body_clean = clean[open_idx + 1 : close_idx]
        body_raw = raw_text[open_idx + 1 : close_idx]
        line_no = raw_text[: m.start()].count("\n") + 1

        # Extract top-level properties of this node (outside child braces)
        top_raw = _strip_child_blocks(body_raw, body_clean)
        compat = _extract_string_list_prop(top_raw, "compatible")
        opp_ref = _extract_phandle_prop(top_raw, "operating-points-v2")
        max_freq = _extract_int_prop(top_raw, "clock-frequency") or _extract_int_prop(top_raw, "spi-max-frequency")
        dmas = _extract_raw_prop(top_raw, "dmas")
        irqs = _extract_raw_prop(top_raw, "interrupts")
        pinctrl_0 = _extract_raw_prop(top_raw, "pinctrl-0")

        mmio = ""
        if "@" in node_full:
            nbase, addr = node_full.split("@", 1)
            mmio = f"{addr.lower()}.{nbase}"

        entry = {
            "label": labels[0],
            "labels": labels,
            "node_full": node_full,
            "mmio": mmio,
            "compatible": compat,
            "operating_points_v2": opp_ref,
            "max_freq_hz": max_freq,
            "dma": "yes" if dmas else None,
            "irq": irqs,
            "default_pinctrl": _normalize_phandle_list(pinctrl_0) if pinctrl_0 else None,
            "body_raw": body_raw,
            "body_clean": body_clean,
            "source": path_label,
            "line": line_no,
        }
        for lbl in labels:
            nodes[lbl] = entry

    # Also record `&label { ... }` override anchors (for edge DTS verification)
    ref_re = re.compile(r"(?:^|\s)&([A-Za-z0-9_]+)\s*\{", re.M)
    for m in ref_re.finditer(clean):
        lbl = m.group(1)
        open_idx = m.end() - 1
        close_idx = _find_matching_brace(clean, open_idx, path_label)
        body_raw = raw_text[open_idx + 1 : close_idx]
        body_clean = clean[open_idx + 1 : close_idx]
        top_raw = _strip_child_blocks(body_raw, body_clean)
        if lbl not in nodes:
            nodes[lbl] = {
                "label": lbl,
                "node_full": f"&{lbl}",
                "mmio": "",
                "compatible": _extract_string_list_prop(top_raw, "compatible"),
                "operating_points_v2": _extract_phandle_prop(top_raw, "operating-points-v2"),
                "max_freq_hz": None,
                "dma": None,
                "irq": None,
                "default_pinctrl": _normalize_phandle_list(_extract_raw_prop(top_raw, "pinctrl-0")),
                "body_raw": body_raw,
                "body_clean": body_clean,
                "source": path_label,
                "line": raw_text[: m.start()].count("\n") + 1,
            }
    return nodes


def _strip_child_blocks(body_raw: str, body_clean: str) -> str:
    """Return comment-stripped text of a node body with nested `{ ... }` child blocks removed."""
    stripped_raw = strip_dts_comments(body_raw)
    out: List[str] = []
    depth = 0
    for i, cch in enumerate(body_clean):
        if cch == "{":
            depth += 1
        elif cch == "}":
            depth -= 1
        elif depth == 0:
            out.append(stripped_raw[i])
    return "".join(out)


def _extract_string_list_prop(top_raw: str, prop: str) -> List[str]:
    m = re.search(rf"(?<![A-Za-z0-9_-]){re.escape(prop)}\s*=\s*([^;]+);", top_raw, re.S)
    if not m:
        return []
    return re.findall(r'"([^"]+)"', m.group(1))


def _extract_raw_prop(top_raw: str, prop: str) -> Optional[str]:
    m = re.search(rf"(?<![A-Za-z0-9_-]){re.escape(prop)}\s*=\s*([^;]+);", top_raw, re.S)
    return m.group(1).strip() if m else None


def _extract_phandle_prop(top_raw: str, prop: str) -> Optional[str]:
    raw = _extract_raw_prop(top_raw, prop)
    if not raw:
        return None
    m = re.search(r"&([A-Za-z0-9_]+)", raw)
    return m.group(1) if m else None


def _extract_int_prop(top_raw: str, prop: str) -> Optional[int]:
    raw = _extract_raw_prop(top_raw, prop)
    if not raw:
        return None
    m = re.search(r"<\s*(0x[0-9a-fA-F]+|\d+)\s*>", raw)
    return int(m.group(1), 0) if m else None


def _normalize_phandle_list(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    phandles = re.findall(r"&[A-Za-z0-9_]+", raw)
    return " ".join(phandles) if phandles else None


def _pad_index(pad_name: str) -> int:
    m = PAD_NAME_RE.match(pad_name.strip())
    if not m:
        raise ValueError(f"Invalid Rockchip pad name '{pad_name}'")
    bank = int(m.group(1))
    port = ord(m.group(2)) - ord("A")
    pin = int(m.group(3))
    return bank * 32 + port * 8 + pin


def _load_power_domain_matchers(recipe_soc: ET.Element) -> List[Tuple[str, Any, str]]:
    matchers: List[Tuple[str, Any, str]] = []
    for dom_el in recipe_soc.findall("./power_domains/domain"):
        dom = dom_el.attrib["name"].strip()
        k = dom_el.attrib["range_expr"].strip()
        if k == "default":
            matchers.append(("default", None, dom))
        elif "-" in k:
            lo_s, hi_s = (x.strip() for x in k.split("-", 1))
            matchers.append(("range", (_pad_index(lo_s), _pad_index(hi_s)), dom))
        elif k.endswith("*"):
            matchers.append(("prefix", k[:-1], dom))
        elif PAD_NAME_RE.match(k):
            matchers.append(("exact", k, dom))
        else:
            matchers.append(("prefix", k, dom))
    return matchers


def _resolve_power_domain(pad_name: str, matchers: List[Tuple[str, Any, str]]) -> str:
    idx = _pad_index(pad_name)
    default_dom: Optional[str] = None
    for kind, target, dom in matchers:
        if kind == "exact" and pad_name == target:
            return dom
        if kind == "range" and target[0] <= idx <= target[1]:
            return dom
        if kind == "prefix" and pad_name.startswith(target):
            return dom
        if kind == "default":
            default_dom = dom
    if default_dom is not None:
        return default_dom
    raise ValueError(f"No power_domain mapping matched pad '{pad_name}'")


def _derive_mux_group(label: str, fn_name: str) -> Optional[str]:
    for candidate in (fn_name, label):
        m = MUX_GROUP_RE.search(candidate)
        if m:
            return m.group(1)
        m2 = re.search(r"[a-z0-9]+(m\d+)(?:_|$)", candidate)
        if m2:
            return m2.group(1)
    return None


def _derive_signal_name(fn_name: str, group_name: str, iface: str) -> str:
    s = re.sub(r"_m\d+$", "", fn_name)
    if s.startswith(f"{group_name}_"):
        s = s[len(group_name) + 1 :]
    elif iface == "pwm":
        m = PWM_PIN_CH_RE.search(fn_name)
        if m:
            return f"PWM{m.group(1)}_CH{m.group(2)}"
    return s.upper() or fn_name.upper()


def _derive_controller_ref(
    group_name: str,
    label: str,
    fn_name: str,
    iface: str,
    registered_ctrls: Set[str],
) -> str:
    if iface == "pwm":
        m = PWM_PIN_CH_RE.search(fn_name) or PWM_PIN_CH_RE.search(label)
        if m:
            ch_id = f"pwm{m.group(1)}-ch{m.group(2)}"
            if ch_id in registered_ctrls:
                return ch_id
        if group_name in registered_ctrls:
            return group_name
        raise ValueError(
            f"Unregistered PWM controller for group='{group_name}', label='{label}', fn='{fn_name}'"
        )
    if group_name in registered_ctrls:
        return group_name
    raise ValueError(
        f"Unregistered pinctrl controller '{group_name}' (label='{label}', fn='{fn_name}')"
    )


def parse_pinctrl_dtsi(
    raw_text: str,
    path_label: str,
    *,
    skip_groups: Set[str],
    mux_rules: List[Tuple[re.Pattern[str], str]],
    registered_ctrls: Set[str],
) -> Tuple[Set[str], Dict[str, List[Dict[str, str]]]]:
    """Parse *-pinctrl.dtsi safely using comment/string-stripped brace boundaries."""
    clean = check_balanced_braces(raw_text, path_label)
    all_pads: Set[str] = set()
    pads: Dict[str, List[Dict[str, str]]] = {}
    seen_alts: Dict[str, Set[Tuple[str, Optional[str]]]] = {}

    pinctrl_matches = list(re.finditer(r"&pinctrl\s*\{", clean))
    if not pinctrl_matches:
        raise ValueError(f"{path_label}: missing '&pinctrl {{' block")

    for pinctrl_m in pinctrl_matches:
        p_open = pinctrl_m.end() - 1
        p_close = _find_matching_brace(clean, p_open, path_label)
        p_body_clean = clean[p_open + 1 : p_close]
        p_body_raw = raw_text[p_open + 1 : p_close]

        # Iterate direct children (groups) of &pinctrl
        pos = 0
        n = len(p_body_clean)
        while pos < n:
            while pos < n and (p_body_clean[pos].isspace() or p_body_clean[pos] == ";"):
                pos += 1
            if pos >= n:
                break
            brace_idx = p_body_clean.find("{", pos)
            if brace_idx == -1:
                break
            header = p_body_clean[pos:brace_idx].strip()
            grp_close = _find_matching_brace(p_body_clean, brace_idx, path_label)
            if ";" in header:
                semi = p_body_clean.find(";", pos)
                pos = semi + 1 if semi != -1 else brace_idx + 1
                continue

            group_name = header.split()[-1]
            g_clean = p_body_clean[brace_idx + 1 : grp_close]
            g_raw = p_body_raw[brace_idx + 1 : grp_close]
            pos = grp_close + 1

            # Classify group BEFORE skipping pseudo-alts (E02-REQ-04 / F-2)
            low_grp = group_name.lower()
            is_skipped = low_grp in skip_groups
            matched_iface: Optional[str] = None
            if not is_skipped:
                for pat, ifc in mux_rules:
                    if pat.match(low_grp):
                        matched_iface = ifc
                        break
                if matched_iface is None:
                    raise ValueError(
                        f"{path_label}: unknown pinctrl mux group '{group_name}' (not in skip_groups or mux_groups)"
                    )

            # Scan label blocks inside group: `lbl: node_name { ... }`
            lpos = 0
            ln = len(g_clean)
            while lpos < ln:
                while lpos < ln and (g_clean[lpos].isspace() or g_clean[lpos] == ";"):
                    lpos += 1
                if lpos >= ln:
                    break
                l_brace = g_clean.find("{", lpos)
                if l_brace == -1:
                    break
                l_hdr = g_clean[lpos:l_brace].strip()
                l_close = _find_matching_brace(g_clean, l_brace, path_label)
                if ";" in l_hdr:
                    l_semi = g_clean.find(";", lpos)
                    lpos = l_semi + 1 if l_semi != -1 else l_brace + 1
                    continue
                l_raw = g_raw[l_brace + 1 : l_close]
                lpos = l_close + 1

                l_hdr_clean = re.sub(r"(?:/[A-Za-z0-9_-]+/|\s+)+", " ", l_hdr).strip()
                m_lbl = re.match(r"^([A-Za-z0-9_]+)\s*:\s*[A-Za-z0-9_-]+$", l_hdr_clean)
                if not m_lbl:
                    continue
                current_label = m_lbl.group(1)

                # Extract all rockchip,pins statements in this label block
                for pins_m in re.finditer(r"rockchip,pins\s*=\s*([^;]+);", l_raw, re.S):
                    stmt = pins_m.group(1)
                    for pm in RK_PIN_ENTRY_RE.finditer(stmt):
                        cmt_fn, bank_s, port_ch, pin_num, _pcfg = pm.groups()
                        pad_name = f"GPIO{int(bank_s)}_{port_ch}{int(pin_num)}"
                        # Always preserve physical GPIO pad (including RK_FUNC_GPIO and skipped/idle groups)
                        all_pads.add(pad_name)

                        if is_skipped:
                            continue
                        assert matched_iface is not None

                        fn_name = (cmt_fn or current_label).strip()
                        # Classify controller_ref BEFORE skipping *_idle/*_gpio pseudo-alts
                        cref = _derive_controller_ref(
                            group_name, current_label, fn_name, matched_iface, registered_ctrls
                        )
                        if PSEUDO_ALT_RE.search(fn_name) or PSEUDO_ALT_RE.search(current_label):
                            continue

                        mux_group = _derive_mux_group(current_label, fn_name)
                        signal = _derive_signal_name(fn_name, group_name, matched_iface)
                        alt: Dict[str, str] = {
                            "fn": fn_name,
                            "controller_ref": cref,
                            "interface": matched_iface,
                            "signal": signal,
                            "dt_pinctrl": f"&{current_label}",
                        }
                        if mux_group:
                            alt["mux_group"] = mux_group
                        dedup_key = (fn_name, alt.get("dt_pinctrl"))
                        pad_seen = seen_alts.setdefault(pad_name, set())
                        if dedup_key not in pad_seen:
                            pad_seen.add(dedup_key)
                            pads.setdefault(pad_name, []).append(alt)

    return all_pads, pads


def _extract_opp_entries(
    opp_node: Dict[str, Any],
    opp_hw_mask: int,
) -> List[Dict[str, Any]]:
    """Extract OPP frequency/voltage pairs filtered by opp-supported-hw mask."""
    body_raw = opp_node["body_raw"]
    body_clean = opp_node["body_clean"]
    entries: List[Dict[str, Any]] = []
    seen_freqs: Set[int] = set()

    pos = 0
    n = len(body_clean)
    while pos < n:
        brace = body_clean.find("{", pos)
        if brace == -1:
            break
        hdr = body_clean[pos:brace].strip()
        close = _find_matching_brace(body_clean, brace, opp_node["source"])
        sub_raw = body_raw[brace + 1 : close]
        pos = close + 1
        # Only process opp-* subnodes
        last_tok = hdr.split()[-1] if hdr.split() else ""
        if not last_tok.startswith("opp-"):
            continue

        hw_raw = _extract_raw_prop(sub_raw, "opp-supported-hw")
        if hw_raw is not None:
            nums = re.findall(r"0x[0-9a-fA-F]+|\d+", hw_raw)
            if nums:
                hw_val = int(nums[0], 0)
                if (hw_val & opp_hw_mask) == 0:
                    continue

        hz_raw = _extract_raw_prop(sub_raw, "opp-hz")
        if not hz_raw:
            continue
        hz_nums = re.findall(r"(?<!/bits/\s)\b\d+\b", re.sub(r"/bits/\s*64", "", hz_raw))
        if not hz_nums:
            continue
        freq_hz = int(hz_nums[0])
        if freq_hz in seen_freqs:
            raise ValueError(
                f"Duplicate OPP freq_hz {freq_hz} in {opp_node['label']} after mask 0x{opp_hw_mask:x}"
            )
        seen_freqs.add(freq_hz)

        uv_raw = _extract_raw_prop(sub_raw, "opp-microvolt")
        volt_uv: Optional[int] = None
        volt_min_uv: Optional[int] = None
        volt_max_uv: Optional[int] = None
        if uv_raw:
            uv_nums = [int(x, 0) for x in re.findall(r"0x[0-9a-fA-F]+|\d+", uv_raw)]
            if len(uv_nums) >= 3:
                volt_uv, volt_min_uv, volt_max_uv = uv_nums[0], uv_nums[1], uv_nums[2]
            elif len(uv_nums) == 1:
                volt_uv = uv_nums[0]

        is_suspend = bool(re.search(r"(?<![A-Za-z0-9_-])opp-suspend\s*;", sub_raw))
        entries.append(
            {
                "freq_hz": freq_hz,
                "volt_uv": volt_uv,
                "volt_min_uv": volt_min_uv,
                "volt_max_uv": volt_max_uv,
                "suspend": is_suspend,
            }
        )

    entries.sort(key=lambda e: e["freq_hz"])
    return entries


def extract_soc_from_recipe(
    recipe_path: Path,
    upstream_dir: Path,
    out_dir: Path,
    schemas_dir: Path,
) -> Path:
    recipe_validator = schema.compile_xsd(schemas_dir / "recipe.xsd")
    r_errs = recipe_validator.validate_xml_file(recipe_path)
    if r_errs:
        raise ValueError(f"Invalid recipe {recipe_path}:\n" + "\n".join(r_errs))

    r_root = ET.fromstring(recipe_path.read_bytes())
    soc_rec = r_root.find("soc_recipe")
    if soc_rec is None:
        raise ValueError(f"{recipe_path}: not a <soc_recipe>")

    soc_id = soc_rec.attrib["id"]
    soc_name = soc_rec.attrib["name"]
    boot_soc = soc_rec.attrib["boot_soc"]
    opp_hw_mask = int(soc_rec.attrib["opp_hw_mask"], 0)
    internal_wdt = soc_rec.attrib.get("internal_watchdog")

    vendor_dtsi_rels = [el.text.strip() for el in soc_rec.findall("./sources/vendor_base_dtsi") if el.text]
    pinctrl_rels = [el.text.strip() for el in soc_rec.findall("./sources/pinctrl_dtsi") if el.text]
    edge_dtsi_rels = [el.text.strip() for el in soc_rec.findall("./sources/edge_base_dtsi") if el.text]
    datasheet_rel = (soc_rec.findtext("./sources/datasheet") or "").strip()

    vendor_nodes: Dict[str, Dict[str, Any]] = {}
    for rel in vendor_dtsi_rels:
        p = upstream_dir / rel
        if not p.is_file():
            raise FileNotFoundError(f"Upstream vendor_base_dtsi not found: {p}")
        vendor_nodes.update(parse_dts_nodes(p.read_text(encoding="utf-8"), rel))

    edge_nodes: Dict[str, Dict[str, Any]] = {}
    for rel in edge_dtsi_rels:
        if not rel.endswith(".dtsi"):
            raise ValueError(f"{soc_id}: edge_base_dtsi must reference a .dtsi file, got '{rel}'")
        p = upstream_dir / rel
        if not p.is_file():
            raise FileNotFoundError(f"Upstream edge_base_dtsi not found: {p}")
        edge_nodes.update(parse_dts_nodes(p.read_text(encoding="utf-8"), rel))

    domain_matchers = _load_power_domain_matchers(soc_rec)
    skip_groups = {el.text.strip().lower() for el in soc_rec.findall("./pinctrl_rules/skip_group") if el.text}
    ignored_nodes = {el.text.strip() for el in soc_rec.findall("./pinctrl_rules/ignored_dtsi_node") if el.text}
    mux_rules = [
        (re.compile(el.attrib["pattern"]), el.attrib["interface"])
        for el in soc_rec.findall("./pinctrl_rules/mux_group")
    ]

    ctrl_specs = soc_rec.findall("./controllers/controller_spec")
    registered_ctrls = {cs.attrib["id"] for cs in ctrl_specs}
    registered_dts_labels = {cs.attrib["dts_label"] for cs in ctrl_specs}

    # Check that all peripheral controller nodes in vendor DTSI are either registered or explicitly ignored
    for lbl, nd in vendor_nodes.items():
        nfull = nd["node_full"]
        if "@" in nfull and any(nfull.startswith(pref) for pref in PERIPHERAL_NODE_PREFIXES):
            if lbl not in registered_dts_labels and lbl not in ignored_nodes:
                raise ValueError(
                    f"{soc_id}: unregistered peripheral controller node '{lbl}: {nfull}' in {nd['source']}:{nd['line']}"
                )

    # Parse pinctrl DTSI files
    all_pads: Set[str] = set()
    pad_alts: Dict[str, List[Dict[str, str]]] = {}
    seen_pad_alts: Dict[str, Set[Tuple[str, Optional[str]]]] = {}
    for rel in pinctrl_rels:
        p = upstream_dir / rel
        if not p.is_file():
            raise FileNotFoundError(f"Upstream pinctrl_dtsi not found: {p}")
        p_all, p_mux = parse_pinctrl_dtsi(
            p.read_text(encoding="utf-8"),
            rel,
            skip_groups=skip_groups,
            mux_rules=mux_rules,
            registered_ctrls=registered_ctrls,
        )
        all_pads.update(p_all)
        for pname, alts in p_mux.items():
            pseen = seen_pad_alts.setdefault(pname, set())
            dest = pad_alts.setdefault(pname, [])
            for alt in alts:
                dk = (alt["fn"], alt.get("dt_pinctrl"))
                if dk not in pseen:
                    pseen.add(dk)
                    dest.append(alt)

    # Build output <soc> XML
    soc_el = ET.Element(
        "soc",
        {
            "id": soc_id,
            "schema_version": "2.0.0",
            "name": soc_name,
            "boot_soc": boot_soc,
        },
    )

    sources_el = ET.SubElement(soc_el, "sources")
    for rel in vendor_dtsi_rels:
        ET.SubElement(sources_el, "source", {"kind": "dts", "path_or_url": rel, "locator": "vendor base_dtsi"})
    for rel in pinctrl_rels:
        ET.SubElement(sources_el, "source", {"kind": "dts", "path_or_url": rel, "locator": "vendor pinctrl_dtsi"})
    for rel in edge_dtsi_rels:
        ET.SubElement(sources_el, "source", {"kind": "dts", "path_or_url": rel, "locator": "edge base_dtsi"})
    ET.SubElement(sources_el, "source", {"kind": "datasheet", "path_or_url": datasheet_rel, "locator": "SoC IO domains"})

    # Controllers
    ctrls_el = ET.SubElement(soc_el, "controllers")
    for cs in ctrl_specs:
        cid = cs.attrib["id"]
        ctype = cs.attrib["type"]
        lbl = cs.attrib["dts_label"]
        if lbl not in vendor_nodes:
            raise ValueError(f"{soc_id}: controller '{cid}' dts_label '{lbl}' not found in vendor_nodes")
        vnd = vendor_nodes[lbl]
        if not vnd["mmio"]:
            raise ValueError(f"{soc_id}: controller '{cid}' ({lbl}) missing MMIO address in DTSI")

        cattrs: Dict[str, str] = {
            "id": cid,
            "type": ctype,
            "mmio": vnd["mmio"],
            "dt_label": f"&{lbl}",
        }
        if vnd["compatible"]:
            cattrs["compatible"] = vnd["compatible"][0]
        if cs.attrib.get("bus_hint"):
            cattrs["bus_hint"] = cs.attrib["bus_hint"]
        if vnd["max_freq_hz"]:
            cattrs["max_freq_hz"] = str(vnd["max_freq_hz"])
        if vnd["dma"]:
            cattrs["dma"] = vnd["dma"]
        if vnd["default_pinctrl"]:
            cattrs["default_pinctrl"] = vnd["default_pinctrl"]
        c_el = ET.SubElement(ctrls_el, "controller", cattrs)

        edge_lbl = cs.attrib.get("dts_label_edge")
        edge_opt = cs.attrib.get("edge_optional") == "true"
        if edge_dtsi_rels:
            if edge_lbl and edge_lbl not in edge_nodes and not edge_opt:
                raise ValueError(
                    f"{soc_id}: controller '{cid}' dts_label_edge '{edge_lbl}' not found in edge_nodes"
                )
            if edge_lbl or edge_opt:
                brs = ET.SubElement(c_el, "branches")
                ET.SubElement(brs, "branch", {"name": "vendor", "dt_label": f"&{lbl}"})
                if edge_lbl and edge_lbl in edge_nodes:
                    eb = {"name": "edge", "dt_label": f"&{edge_lbl}"}
                    if edge_nodes[edge_lbl]["default_pinctrl"]:
                        eb["default_pinctrl"] = edge_nodes[edge_lbl]["default_pinctrl"]
                    ET.SubElement(brs, "branch", eb)
                else:
                    ET.SubElement(brs, "branch", {"name": "edge", "state": "absent"})
        elif edge_lbl and edge_lbl != lbl:
            brs = ET.SubElement(c_el, "branches")
            ET.SubElement(brs, "branch", {"name": "vendor", "dt_label": f"&{lbl}"})
            ET.SubElement(brs, "branch", {"name": "edge", "dt_label": f"&{edge_lbl}"})

    # Internal modules
    mods_el = ET.SubElement(soc_el, "internal_modules")
    for ms in soc_rec.findall("./internal_modules/module_spec"):
        mid = ms.attrib["id"]
        miface = ms.attrib["interface"]
        lbl = ms.attrib["dts_label"]
        if lbl not in vendor_nodes:
            raise ValueError(f"{soc_id}: internal_module '{mid}' dts_label '{lbl}' not found in vendor_nodes")
        vnd = vendor_nodes[lbl]
        mattrs: Dict[str, str] = {
            "id": mid,
            "interface": miface,
            "mmio": vnd["mmio"],
            "dt_label": f"&{lbl}",
        }
        if vnd["compatible"]:
            mattrs["compatible"] = vnd["compatible"][0]
        m_el = ET.SubElement(mods_el, "internal_module", mattrs)

        comp_raw = ms.attrib.get("companion_labels", "")
        comp_labels = [x.strip() for x in comp_raw.split(",") if x.strip()]
        if comp_labels:
            cn_el = ET.SubElement(m_el, "companion_nodes")
            for clbl in comp_labels:
                cnode = vendor_nodes.get(clbl)
                cattr: Dict[str, str] = {
                    "dt_label": f"&{clbl}",
                    "role": "iommu" if "mmu" in clbl else "companion",
                }
                if cnode and cnode["mmio"]:
                    cattr["mmio"] = cnode["mmio"]
                ET.SubElement(cn_el, "companion", cattr)

        brs_el = ET.SubElement(m_el, "branches")
        # Vendor branch (resolved strictly from vendor_nodes)
        v_br_attrs: Dict[str, str] = {"name": "vendor", "dt_label": f"&{lbl}"}
        if vnd["compatible"]:
            v_br_attrs["compatible"] = vnd["compatible"][0]
        v_br = ET.SubElement(brs_el, "branch", v_br_attrs)
        v_opp_lbl = ms.attrib.get("opp_table_vendor") or vnd.get("operating_points_v2")
        if v_opp_lbl:
            if v_opp_lbl not in vendor_nodes:
                raise ValueError(f"{soc_id}: vendor opp_table '{v_opp_lbl}' not found in vendor_nodes")
            v_opp_entries = _extract_opp_entries(vendor_nodes[v_opp_lbl], opp_hw_mask)
            if v_opp_entries:
                ot_attrs = {"id": v_opp_lbl}
                if vendor_nodes[v_opp_lbl]["compatible"]:
                    ot_attrs["compatible"] = vendor_nodes[v_opp_lbl]["compatible"][0]
                ot_el = ET.SubElement(v_br, "opp_table", ot_attrs)
                for oe in v_opp_entries:
                    oa: Dict[str, str] = {"freq_hz": str(oe["freq_hz"])}
                    if oe["volt_uv"] is not None:
                        oa["volt_uv"] = str(oe["volt_uv"])
                    if oe["volt_min_uv"] is not None:
                        oa["volt_min_uv"] = str(oe["volt_min_uv"])
                    if oe["volt_max_uv"] is not None:
                        oa["volt_max_uv"] = str(oe["volt_max_uv"])
                    if oe["suspend"]:
                        oa["suspend"] = "true"
                    ET.SubElement(ot_el, "opp", oa)

        # Edge branch (resolved strictly from edge_nodes when edge_base_dtsi is present)
        edge_lbl = ms.attrib.get("dts_label_edge")
        edge_opt = ms.attrib.get("edge_optional") == "true"
        explicit_opp_edge = ms.attrib.get("opp_table_edge")
        if edge_dtsi_rels:
            if edge_lbl and edge_lbl not in edge_nodes and not edge_opt:
                raise ValueError(
                    f"{soc_id}: internal_module '{mid}' dts_label_edge '{edge_lbl}' not found in edge_nodes"
                )
            if edge_lbl and edge_lbl in edge_nodes:
                end_node = edge_nodes[edge_lbl]
                e_br_attrs: Dict[str, str] = {"name": "edge", "dt_label": f"&{edge_lbl}"}
                if end_node["compatible"]:
                    e_br_attrs["compatible"] = end_node["compatible"][0]
                e_br = ET.SubElement(brs_el, "branch", e_br_attrs)
                if explicit_opp_edge and explicit_opp_edge not in edge_nodes:
                    raise ValueError(
                        f"{soc_id}: internal_module '{mid}' opp_table_edge '{explicit_opp_edge}' not found in edge_nodes"
                    )
                e_opp_lbl = explicit_opp_edge or end_node.get("operating_points_v2")
                if e_opp_lbl and e_opp_lbl in edge_nodes:
                    e_opp_entries = _extract_opp_entries(edge_nodes[e_opp_lbl], opp_hw_mask)
                    if e_opp_entries:
                        ot_el = ET.SubElement(e_br, "opp_table", {"id": e_opp_lbl})
                        for oe in e_opp_entries:
                            oa = {"freq_hz": str(oe["freq_hz"])}
                            if oe["volt_uv"] is not None:
                                oa["volt_uv"] = str(oe["volt_uv"])
                            if oe["volt_min_uv"] is not None:
                                oa["volt_min_uv"] = str(oe["volt_min_uv"])
                            if oe["volt_max_uv"] is not None:
                                oa["volt_max_uv"] = str(oe["volt_max_uv"])
                            if oe["suspend"]:
                                oa["suspend"] = "true"
                            ET.SubElement(ot_el, "opp", oa)
            else:
                ET.SubElement(brs_el, "branch", {"name": "edge", "state": "absent"})
        else:
            if explicit_opp_edge:
                raise ValueError(
                    f"{soc_id}: internal_module '{mid}' declares opp_table_edge '{explicit_opp_edge}' "
                    "without <edge_base_dtsi>"
                )
            if edge_lbl:
                ET.SubElement(brs_el, "branch", {"name": "edge", "dt_label": f"&{edge_lbl}"})

    # Pipelines
    pipe_specs = soc_rec.findall("./pipelines/pipeline_spec")
    if pipe_specs:
        pipes_el = ET.SubElement(soc_el, "pipelines")
        for ps in pipe_specs:
            pattrs: Dict[str, str] = {
                "id": ps.attrib["id"],
                "interface": ps.attrib["interface"],
                "head_controller_ref": ps.attrib["head_controller_ref"],
            }
            if ps.attrib.get("branch"):
                pattrs["branch"] = ps.attrib["branch"]
            p_el = ET.SubElement(pipes_el, "pipeline", pattrs)
            for st in ps.findall("stage"):
                sattrs: Dict[str, str] = {
                    "role": st.attrib["role"],
                    "dt_label": st.attrib["dt_label"],
                }
                if st.attrib.get("default_pinctrl"):
                    sattrs["default_pinctrl"] = st.attrib["default_pinctrl"]
                if st.attrib.get("ports_hint"):
                    sattrs["ports_hint"] = st.attrib["ports_hint"]
                s_el = ET.SubElement(p_el, "stage", sattrs)
                if st.attrib.get("dt_label_edge"):
                    sbrs = ET.SubElement(s_el, "branches")
                    ET.SubElement(sbrs, "branch", {"name": "vendor", "dt_label": st.attrib["dt_label"]})
                    ET.SubElement(sbrs, "branch", {"name": "edge", "dt_label": st.attrib["dt_label_edge"]})

    # Pads (sorted canonically by bank/port/pin)
    pads_el = ET.SubElement(soc_el, "pads")
    for pname in sorted(all_pads, key=_pad_index):
        m = PAD_NAME_RE.match(pname)
        assert m is not None
        bank = int(m.group(1))
        port_ch = m.group(2).lower()
        pin_num = int(m.group(3))
        dom = _resolve_power_domain(pname, domain_matchers)
        gpio_ctrl = f"gpio{bank}"
        pad_el = ET.SubElement(
            pads_el,
            "pad",
            {
                "name": pname,
                "power_domain": dom,
                "default_fn": gpio_ctrl,
            },
        )
        if gpio_ctrl in registered_ctrls:
            ET.SubElement(
                pad_el,
                "alt",
                {
                    "fn": f"gpio{bank}_{port_ch}{pin_num}",
                    "controller_ref": gpio_ctrl,
                    "interface": "gpio",
                    "signal": pname,
                },
            )
        for alt in sorted(pad_alts.get(pname, []), key=lambda a: (a["interface"], a["controller_ref"], a["fn"])):
            aattrs: Dict[str, str] = {
                "fn": alt["fn"],
                "controller_ref": alt["controller_ref"],
                "interface": alt["interface"],
                "signal": alt["signal"],
            }
            if alt.get("mux_group"):
                aattrs["mux_group"] = alt["mux_group"]
            if alt.get("dt_pinctrl"):
                aattrs["dt_pinctrl"] = alt["dt_pinctrl"]
            ET.SubElement(pad_el, "alt", aattrs)

    if internal_wdt and internal_wdt in vendor_nodes:
        wnd = vendor_nodes[internal_wdt]
        ET.SubElement(
            soc_el,
            "boot_and_wdt",
            {
                "boot_soc": boot_soc,
                "internal_watchdog": internal_wdt,
                "wdt_mmio": wnd["mmio"],
                "wdt_dt_label": f"&{internal_wdt}",
            },
        )

    ET.indent(soc_el, space="  ")
    xml_bytes = ET.tostring(soc_el, encoding="utf-8", xml_declaration=True) + b"\n"

    # Validate XML bytes BEFORE writing out_path
    soc_validator = schema.compile_xsd(schemas_dir / "soc.xsd")
    s_errs = soc_validator.validate_xml_bytes(xml_bytes, source_name=f"{soc_id}.soc.xml")
    if s_errs:
        raise ValueError(f"Generated {soc_id}.soc.xml failed soc.xsd validation:\n" + "\n".join(s_errs))

    out_path = out_dir / "socs" / f"{soc_id}.soc.xml"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".xml.tmp")
    tmp_path.write_bytes(xml_bytes)
    tmp_path.replace(out_path)
    return out_path


def main(argv: Optional[List[str]] = None) -> int:
    pkg_root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(prog="extract_soc.py", description="Deterministic SoC extractor (2.0.0)")
    parser.add_argument("--recipe", help="Path to a single soc-*.recipe.xml")
    parser.add_argument("--all", action="store_true", help="Extract all soc-*.recipe.xml under inputs/recipes/")
    parser.add_argument("--upstream", required=True, help="Path to references/ directory")
    parser.add_argument("--out-dir", default=str(pkg_root / "assets" / "data" / "generated"))
    parser.add_argument("--schemas-dir", default=str(pkg_root / "assets" / "schemas"))
    args = parser.parse_args(argv)

    upstream_dir = Path(args.upstream)
    out_dir = Path(args.out_dir)
    schemas_dir = Path(args.schemas_dir)

    if args.all:
        recipes = sorted((pkg_root / "assets" / "data" / "inputs" / "recipes").glob("soc-*.recipe.xml"))
    elif args.recipe:
        recipes = [Path(args.recipe)]
    else:
        print("Error: specify --recipe or --all", file=sys.stderr)
        return 1

    if not recipes:
        print("Error: no SoC recipes found", file=sys.stderr)
        return 1

    outputs: List[str] = []
    for rp in recipes:
        try:
            out_p = extract_soc_from_recipe(rp, upstream_dir, out_dir, schemas_dir)
            outputs.append(out_p.as_posix())
        except (OSError, ValueError, schema.SchemaSubsetError) as exc:
            print(f"[ERROR] {rp}: {exc}", file=sys.stderr)
            return 1

    print(json.dumps({"status": "ok", "generated": outputs}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
