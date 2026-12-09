#!/usr/bin/env python3
"""Offline Rockchip pin2dts *-pinctrl.dtsi extractor for socs/<soc>.xml.

Maintainer-only build-time script (not exposed to runtime SKILL.md).
Python 3.9+ standard library only; zero hardcoded references/ paths.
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

import _core  # noqa: E402

# AD-12 wide fixed buses and non-user internal/debug signals excluded from multiplexed <pads>.
SKIP_GROUP_PREFIXES = (
    "aupll",
    "cam_clk",
    "clk0_32k",
    "clk1_32k",
    "clk_32k",
    "cpubig",
    "cpulit",
    "ddr",
    "debug",
    "dp",
    "dsm",
    "edp",
    "emmc",
    "eth",
    "flexbus",
    "fspi",
    "gmac",
    "gpu",
    "hdmi",
    "i3c",
    "isp_",
    "jtag",
    "mipi",
    "npu",
    "pcie",
    "pmic",
    "pmu",
    "ref_clk",
    "refclk",
    "rgmii",
    "sata",
    "sdmmc",
    "sfc",
    "spdif",
    "test_clk",
    "tsadc",
    "ufs",
    "vi_cif",
    "vo",
    "vp",
)

GROUP_INTERFACE_MAP: Tuple[Tuple[re.Pattern, str], ...] = (
    (re.compile(r"^i2c(\d+)$"), "i2c"),
    (re.compile(r"^spi(\d+)$"), "spi"),
    (re.compile(r"^uart(\d+)$"), "uart"),
    (re.compile(r"^can(\d+)$"), "can"),
    (re.compile(r"^pwm(\d+)$"), "pwm"),
    (re.compile(r"^(?:sai|i2s)(\d+)$"), "i2s"),
    (re.compile(r"^pdm(\d+)$"), "audio"),
)

RK_PIN_ENTRY_RE = re.compile(
    r"(?:/\*\s*([A-Za-z0-9_]+)\s*\*/\s*)?<\s*(\d+)\s+RK_P([A-D])([0-7])\s+\d+\s+(&[A-Za-z0-9_]+)\s*>"
)
PAD_NAME_RE = re.compile(r"^GPIO(\d+)_([A-D])([0-7])$")
PWM_PIN_CH_RE = re.compile(r"pwm(\d+)(?:m(\d+))?_ch(\d+)")
MUX_GROUP_RE = re.compile(r"(?:_|^)(m\d+)(?:_|$)")
LABEL_DECL_RE = re.compile(r"^([A-Za-z0-9_]+)\s*:\s*[A-Za-z0-9_-]+\s*\{")


def _pad_index(pad_name: str) -> int:
    m = PAD_NAME_RE.match(pad_name.strip())
    if not m:
        raise ValueError(f"Invalid Rockchip pad name '{pad_name}'")
    bank = int(m.group(1))
    port = ord(m.group(2)) - ord("A")
    pin = int(m.group(3))
    return bank * 32 + port * 8 + pin


def _load_power_domain_resolver(spec: str) -> List[Tuple[str, Any, str]]:
    """Parse --power-domains (JSON file path or inline JSON string) into ordered matchers."""
    p = Path(spec)
    if p.is_file():
        raw_map = json.loads(p.read_text(encoding="utf-8"))
    else:
        raw_map = json.loads(spec)
    if not isinstance(raw_map, dict):
        raise ValueError("--power-domains must decode to a JSON object mapping GPIO ranges to domain names")

    matchers: List[Tuple[str, Any, str]] = []
    for key, dom in raw_map.items():
        if not isinstance(dom, str) or not dom.strip():
            raise ValueError(f"Invalid power_domain value for key '{key}'")
        k = key.strip()
        if k == "default":
            matchers.append(("default", None, dom.strip()))
        elif "-" in k:
            lo_s, hi_s = (x.strip() for x in k.split("-", 1))
            matchers.append(("range", (_pad_index(lo_s), _pad_index(hi_s)), dom.strip()))
        elif k.endswith("*"):
            matchers.append(("prefix", k[:-1], dom.strip()))
        elif PAD_NAME_RE.match(k):
            matchers.append(("exact", k, dom.strip()))
        else:
            matchers.append(("prefix", k, dom.strip()))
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


def _should_skip_group(group_name: str) -> bool:
    low = group_name.lower()
    if any(low.startswith(pref) for pref in SKIP_GROUP_PREFIXES):
        return True
    return not any(pat.match(low) for pat, _iface in GROUP_INTERFACE_MAP)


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
            return f"PWM{m.group(1)}_CH{m.group(3)}"
    return s.upper()


def _derive_controller_ref(
    group_name: str,
    label: str,
    fn_name: str,
    iface: str,
    known_ctrls: Set[str],
) -> Optional[str]:
    if iface == "pwm":
        m = PWM_PIN_CH_RE.search(fn_name) or PWM_PIN_CH_RE.search(label)
        if m:
            ch_id = f"pwm{m.group(1)}-ch{m.group(3)}"
            if not known_ctrls or ch_id in known_ctrls:
                return ch_id
        if not known_ctrls or group_name in known_ctrls:
            return group_name
        return None
    if not known_ctrls or group_name in known_ctrls:
        return group_name
    return None


def parse_pinctrl_dtsi(
    dtsi_text: str,
    *,
    known_ctrls: Optional[Set[str]] = None,
) -> Dict[str, List[Dict[str, str]]]:
    """Parse Rockchip pin2dts *-pinctrl.dtsi into pad_name -> list of alt dicts."""
    known_ctrls = known_ctrls or set()
    pads: Dict[str, List[Dict[str, str]]] = {}
    seen_alts: Dict[str, Set[Tuple[str, Optional[str]]]] = {}

    lines = dtsi_text.splitlines()
    in_pinctrl = False
    depth = 0
    current_group: Optional[str] = None
    group_depth = 0
    current_label: Optional[str] = None
    label_depth = 0
    in_pins_stmt = False
    pins_buf: List[str] = []

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            continue

        if not in_pinctrl:
            if stripped.startswith("&pinctrl") and "{" in stripped:
                in_pinctrl = True
                depth = stripped.count("{") - stripped.count("}")
            continue

        open_braces = stripped.count("{")
        close_braces = stripped.count("}")

        if current_group is None:
            m_grp = re.match(r"^([A-Za-z0-9_]+)\s*\{$", stripped)
            if m_grp:
                current_group = m_grp.group(1)
                group_depth = depth + 1
                depth += open_braces - close_braces
                continue

        if current_group is not None and current_label is None:
            m_lbl = LABEL_DECL_RE.match(stripped)
            if m_lbl:
                current_label = m_lbl.group(1)
                label_depth = depth + open_braces - close_braces
                depth += open_braces - close_braces
                continue

        if current_group is not None and current_label is not None:
            if stripped.startswith("rockchip,pins"):
                in_pins_stmt = True
                pins_buf = [stripped]
            elif in_pins_stmt:
                pins_buf.append(stripped)

            if in_pins_stmt and ";" in stripped:
                stmt = "\n".join(pins_buf)
                in_pins_stmt = False
                pins_buf = []
                if not _should_skip_group(current_group):
                    iface = next(
                        ifc for pat, ifc in GROUP_INTERFACE_MAP if pat.match(current_group.lower())
                    )
                    for m in RK_PIN_ENTRY_RE.finditer(stmt):
                        cmt_fn, bank_s, port_ch, pin_num, _pcfg = m.groups()
                        pad_name = f"GPIO{int(bank_s)}_{port_ch}{int(pin_num)}"
                        fn_name = (cmt_fn or current_label).strip()
                        cref = _derive_controller_ref(
                            current_group, current_label, fn_name, iface, known_ctrls
                        )
                        if known_ctrls and cref is None:
                            continue
                        mux_group = _derive_mux_group(current_label, fn_name)
                        signal = _derive_signal_name(fn_name, current_group, iface)
                        alt: Dict[str, str] = {
                            "fn": fn_name,
                            "interface": iface,
                            "signal": signal,
                            "dt_pinctrl": f"&{current_label}",
                        }
                        if cref:
                            alt["controller_ref"] = cref
                        if mux_group:
                            alt["mux_group"] = mux_group

                        dedup_key = (fn_name, alt.get("dt_pinctrl"))
                        pad_seen = seen_alts.setdefault(pad_name, set())
                        if dedup_key not in pad_seen:
                            pad_seen.add(dedup_key)
                            pads.setdefault(pad_name, []).append(alt)

        depth += open_braces - close_braces
        if current_label is not None and depth < label_depth:
            current_label = None
        if current_group is not None and depth < group_depth:
            current_group = None
        if depth <= 0:
            in_pinctrl = False

    return pads


def _extract_dtsi_compatibles(dtsi_text: str) -> Dict[str, str]:
    """Optional base .dtsi helper extracting node_label -> compatible string."""
    out: Dict[str, str] = {}
    cur_label: Optional[str] = None
    for raw_line in dtsi_text.splitlines():
        s = raw_line.strip()
        m_lbl = LABEL_DECL_RE.match(s)
        if m_lbl:
            cur_label = m_lbl.group(1)
        elif cur_label and s.startswith("compatible"):
            m_cmp = re.search(r'"([^"]+)"', s)
            if m_cmp:
                out[cur_label] = m_cmp.group(1)
        elif s == "};":
            cur_label = None
    return out


def _merge_soc_xml(
    *,
    soc_xml_path: Path,
    extracted_pads: Dict[str, List[Dict[str, str]]],
    domain_matchers: List[Tuple[str, Any, str]],
    dtsi_compats: Dict[str, str],
) -> None:
    if soc_xml_path.is_file():
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
        tree = ET.parse(soc_xml_path, parser=parser)
        root = tree.getroot()
    else:
        soc_id = soc_xml_path.stem
        root = ET.Element("soc", {"id": soc_id, "schema_version": _core.SCHEMA_VERSION})
        ET.SubElement(root, "name").text = soc_id.upper()
        ET.SubElement(root, "controllers")
        ET.SubElement(root, "pads")

    ctrl_node = root.find("controllers")
    known_ctrls: Set[str] = set()
    if ctrl_node is not None:
        for c in ctrl_node.findall("controller"):
            cid = c.attrib.get("id")
            if cid:
                known_ctrls.add(cid)
            if dtsi_compats and not c.attrib.get("compatible"):
                lbl = (c.attrib.get("dt_label") or "").lstrip("&")
                if lbl in dtsi_compats:
                    c.set("compatible", dtsi_compats[lbl])

    existing_pads_meta: Dict[str, Dict[str, str]] = {}
    pads_node = root.find("pads")
    if pads_node is None:
        bw = root.find("boot_and_wdt")
        pads_node = ET.Element("pads")
        if bw is not None:
            idx = list(root).index(bw)
            root.insert(idx, pads_node)
        else:
            root.append(pads_node)
    else:
        for p in pads_node.findall("pad"):
            pname = p.attrib.get("name")
            if not pname:
                continue
            meta: Dict[str, str] = {}
            if p.attrib.get("default_fn"):
                meta["default_fn"] = p.attrib["default_fn"]
            if p.attrib.get("notes"):
                meta["notes"] = p.attrib["notes"]
            existing_pads_meta[pname] = meta

    # Clear old <pad> children while preserving any non-pad comments if present
    for p in list(pads_node.findall("pad")):
        pads_node.remove(p)

    all_pad_names = sorted(set(extracted_pads.keys()) | set(existing_pads_meta.keys()), key=_pad_index)
    for pname in all_pad_names:
        m = PAD_NAME_RE.match(pname)
        if not m:
            continue
        bank = int(m.group(1))
        port_ch = m.group(2).lower()
        pin_num = int(m.group(3))
        power_domain = _resolve_power_domain(pname, domain_matchers)
        meta = existing_pads_meta.get(pname, {})
        pad_attrs = {"name": pname, "power_domain": power_domain}
        pad_attrs["default_fn"] = meta.get("default_fn", f"gpio{bank}")
        if "notes" in meta:
            pad_attrs["notes"] = meta["notes"]

        pad_el = ET.SubElement(pads_node, "pad", pad_attrs)
        gpio_ctrl = f"gpio{bank}"
        if not known_ctrls or gpio_ctrl in known_ctrls:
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
        for alt in extracted_pads.get(pname, []):
            attrs = {"fn": alt["fn"]}
            for k in ("controller_ref", "interface", "signal", "mux_group", "dt_pinctrl"):
                if alt.get(k):
                    attrs[k] = alt[k]
            ET.SubElement(pad_el, "alt", attrs)

    ET.indent(root, space="  ")
    xml_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    soc_xml_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = soc_xml_path.with_suffix(".xml.tmp")
    tmp_path.write_bytes(xml_bytes + b"\n")
    tmp_path.replace(soc_xml_path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="extract_soc_dtsi.py",
        description="Offline Rockchip pin2dts *-pinctrl.dtsi extractor for socs/<soc>.xml",
    )
    parser.add_argument(
        "--pinctrl-dtsi",
        action="append",
        required=True,
        help="Path to Rockchip *-pinctrl.dtsi (repeatable for split pinctrl files)",
    )
    parser.add_argument("--dtsi", default=None, help="Optional SoC base .dtsi path")
    parser.add_argument(
        "--power-domains",
        required=True,
        help="Path to JSON file or inline JSON mapping GPIO ranges to power_domain",
    )
    parser.add_argument("--soc-xml", required=True, help="Target assets/data/socs/<soc>.xml path")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    pinctrl_paths = [Path(p) for p in args.pinctrl_dtsi]
    for pinctrl_path in pinctrl_paths:
        if not pinctrl_path.is_file():
            print(f"[ERROR] pinctrl dtsi not found: {pinctrl_path}", file=sys.stderr)
            return 1

    soc_xml_path = Path(args.soc_xml)
    known_ctrls: Set[str] = set()
    if soc_xml_path.is_file():
        try:
            existing_root = ET.fromstring(soc_xml_path.read_bytes())
            cnode = existing_root.find("controllers")
            if cnode is not None:
                known_ctrls = {c.attrib["id"] for c in cnode.findall("controller") if c.attrib.get("id")}
        except ET.ParseError as exc:
            print(f"[ERROR] invalid existing soc XML {soc_xml_path}: {exc}", file=sys.stderr)
            return 1

    try:
        domain_matchers = _load_power_domain_resolver(args.power_domains)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"[ERROR] invalid --power-domains: {exc}", file=sys.stderr)
        return 1

    dtsi_compats: Dict[str, str] = {}
    if args.dtsi:
        dtsi_path = Path(args.dtsi)
        if not dtsi_path.is_file():
            print(f"[ERROR] base dtsi not found: {dtsi_path}", file=sys.stderr)
            return 1
        dtsi_compats = _extract_dtsi_compatibles(dtsi_path.read_text(encoding="utf-8"))

    extracted: Dict[str, List[Dict[str, str]]] = {}
    seen_alts: Dict[str, Set[Tuple[str, Optional[str]]]] = {}
    for pinctrl_path in pinctrl_paths:
        part = parse_pinctrl_dtsi(
            pinctrl_path.read_text(encoding="utf-8"),
            known_ctrls=known_ctrls,
        )
        for pad_name, alts in part.items():
            pad_seen = seen_alts.setdefault(pad_name, set())
            dest = extracted.setdefault(pad_name, [])
            for alt in alts:
                dedup_key = (alt["fn"], alt.get("dt_pinctrl"))
                if dedup_key not in pad_seen:
                    pad_seen.add(dedup_key)
                    dest.append(alt)
    _merge_soc_xml(
        soc_xml_path=soc_xml_path,
        extracted_pads=extracted,
        domain_matchers=domain_matchers,
        dtsi_compats=dtsi_compats,
    )
    print(
        json.dumps(
            {
                "status": "ok",
                "soc_xml": soc_xml_path.as_posix(),
                "pads_extracted": len(extracted),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
