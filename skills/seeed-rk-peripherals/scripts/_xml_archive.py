"""XML archive parsers and cross-reference validator for seeed-rk-peripherals.

Internal module re-exported by _core.py. Python 3.9+ standard library only.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

import _core

# ---------------------------------------------------------------------------
# Low-level XML extraction helpers
# ---------------------------------------------------------------------------


def _req_attr(
    elem: ET.Element,
    name: str,
    ctx: str,
    errors: List[str],
    pattern: Any = None,
    allowed: Optional[frozenset] = None,
) -> str:
    val = elem.attrib.get(name)
    if val is None or not val.strip():
        errors.append(f"{ctx}: missing required attribute '{name}'")
        return ""
    val = val.strip()
    if pattern is not None and not pattern.match(val):
        errors.append(f"{ctx}: attribute '{name}' value '{val}' does not match {pattern.pattern}")
    if allowed is not None and val not in allowed:
        errors.append(f"{ctx}: attribute '{name}' value '{val}' not in {sorted(allowed)}")
    return val


def _opt_attr(
    elem: ET.Element,
    name: str,
    ctx: str,
    errors: List[str],
    pattern: Any = None,
    allowed: Optional[frozenset] = None,
) -> Optional[str]:
    val = elem.attrib.get(name)
    if val is None or not val.strip():
        return None
    val = val.strip()
    if pattern is not None and not pattern.match(val):
        errors.append(f"{ctx}: attribute '{name}' value '{val}' does not match {pattern.pattern}")
    if allowed is not None and val not in allowed:
        errors.append(f"{ctx}: attribute '{name}' value '{val}' not in {sorted(allowed)}")
    return val


def _copy_opt_attrs(
    target: Dict[str, Any],
    elem: ET.Element,
    names: Sequence[str],
    ctx: str,
    errors: List[str],
    pattern: Any = None,
) -> None:
    for name in names:
        val = _opt_attr(elem, name, ctx, errors, pattern=pattern)
        if val is not None:
            target[name] = val


def _req_text(
    parent: ET.Element,
    tag: str,
    ctx: str,
    errors: List[str],
    pattern: Any = None,
    allowed: Optional[frozenset] = None,
) -> str:
    child = parent.find(tag)
    if child is None or child.text is None or not child.text.strip():
        errors.append(f"{ctx}: missing required element <{tag}>")
        return ""
    val = child.text.strip()
    if pattern is not None and not pattern.match(val):
        errors.append(f"{ctx}: <{tag}> value '{val}' does not match {pattern.pattern}")
    if allowed is not None and val not in allowed:
        errors.append(f"{ctx}: <{tag}> value '{val}' not in {sorted(allowed)}")
    return val


def _parse_string_list(
    parent: ET.Element, tag: str, required: bool, ctx: str, errors: List[str]
) -> List[str]:
    node = parent.find(tag)
    if node is None:
        if required:
            errors.append(f"{ctx}: missing required element <{tag}>")
        return []
    items: List[str] = []
    for child in node.findall("item"):
        if child.text and child.text.strip():
            items.append(child.text.strip())
        else:
            errors.append(f"{ctx}: empty <item> in <{tag}>")
    return items


_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_UNSHIPPED_SOURCE_PREFIXES = (
    "references/",
    "./references/",
    "/references/",
    "../",
    "/home/",
    "/users/",
    "/tmp/",
)


def _is_unshipped_source_path(val: str) -> bool:
    norm = val.strip().replace("\\", "/")
    low = norm.lower()
    return low.startswith(_UNSHIPPED_SOURCE_PREFIXES) or bool(_WIN_DRIVE_RE.match(val.strip()))


def _parse_sources(
    root: ET.Element, ctx: str, errors: List[str], *, required: bool = False
) -> List[Dict[str, Any]]:
    node = root.find("sources")
    if node is None:
        if required:
            errors.append(f"{ctx}: missing required <sources> element")
        return []
    sources: List[Dict[str, Any]] = []
    for idx, src in enumerate(node.findall("source")):
        sctx = f"{ctx}/sources/source[{idx}]"
        path_or_url = _req_attr(src, "path_or_url", sctx, errors)
        if path_or_url and _is_unshipped_source_path(path_or_url):
            errors.append(
                f"{sctx}: path_or_url '{path_or_url}' points to an unshipped local/maintainer path; "
                "distill facts into XML elements and keep build-time provenance in XML comments"
            )
        entry: Dict[str, Any] = {
            "kind": _req_attr(src, "kind", sctx, errors, allowed=_core.VALID_SOURCE_KINDS),
            "path_or_url": path_or_url,
            "locator": _req_attr(src, "locator", sctx, errors),
        }
        _copy_opt_attrs(entry, src, ("note",), sctx, errors)
        sources.append(entry)
    if required and not sources:
        errors.append(f"{ctx}: <sources> must contain at least one <source>")
    return sources


def _check_no_unshipped_references(root: ET.Element, ctx: str, errors: List[str]) -> None:
    for elem in root.iter():
        if elem.text and "references/" in elem.text.lower():
            errors.append(
                f"{ctx}/<{elem.tag}>: text references unshipped 'references/' path; "
                "keep maintainer provenance in XML comments only"
            )
        for attr, val in elem.attrib.items():
            if elem.tag == "source" and attr == "path_or_url":
                continue
            if "references/" in val.lower():
                errors.append(
                    f"{ctx}/<{elem.tag}>/@{attr}: references unshipped 'references/' path; "
                    "keep maintainer provenance in XML comments only"
                )


def _parse_scope(root: ET.Element, ctx: str, errors: List[str]) -> Dict[str, Any]:
    node = root.find("scope")
    if node is None:
        return {}
    scope: Dict[str, Any] = {}
    _copy_opt_attrs(scope, node, ("soc", "board", "image"), f"{ctx}/scope", errors, pattern=_core.KEBAB_RE)
    _copy_opt_attrs(scope, node, ("revision", "branch", "note"), f"{ctx}/scope", errors)
    return scope


def _parse_depends_on(
    root: ET.Element, required: bool, ctx: str, errors: List[str]
) -> List[Dict[str, str]]:
    node = root.find("depends_on")
    if node is None:
        if required:
            errors.append(f"{ctx}: missing required <depends_on> element")
        return []
    deps: List[Dict[str, str]] = []
    for idx, dep in enumerate(node.findall("dep")):
        dctx = f"{ctx}/depends_on/dep[{idx}]"
        entry: Dict[str, str] = {
            "ref": _req_attr(dep, "ref", dctx, errors),
            "sha256": _req_attr(dep, "sha256", dctx, errors, pattern=_core.SHA256_RE),
        }
        _copy_opt_attrs(entry, dep, ("kind",), dctx, errors)
        deps.append(entry)
    if required and not deps:
        errors.append(f"{ctx}: <depends_on> must contain at least one <dep>")
    return deps


def _parse_verification_transaction(root: ET.Element, ctx: str, errors: List[str]) -> Dict[str, str]:
    vt = root.find("verification_transaction")
    if vt is None:
        errors.append(f"{ctx}: missing required <verification_transaction>")
        return {"stimulus": "", "command_or_entry": "", "expected_external_observation": ""}
    vctx = f"{ctx}/verification_transaction"
    return {
        "stimulus": _req_text(vt, "stimulus", vctx, errors),
        "command_or_entry": _req_text(vt, "command_or_entry", vctx, errors),
        "expected_external_observation": _req_text(vt, "expected_external_observation", vctx, errors),
    }


_FORBIDDEN_PINS_DT_ATTRS = (
    "dt_label",
    "dt_label_edge",
    "dt_label_overrides",
    "dt_binding_notes",
    "default_pinctrl",
    "mux_group",
    "dt_pinctrl",
)
_SOC_SILKSCREEN_RE = re.compile(r"\bJ\d+(?:[:/,-]\w+)?\b", re.IGNORECASE)
_FIXED_RAIL_RE = re.compile(
    r"dcin|sys[_-]s5|nldo[_-]s3|pldo[_-]s3|vdd[_-]rtc|poe[_-]12v|\b(?:emc|emi|esd|tvs)\b",
    re.IGNORECASE,
)


def _parse_id_list(elem: ET.Element, name: str, ctx: str, errors: List[str]) -> List[str]:
    raw = _opt_attr(elem, name, ctx, errors)
    if not raw:
        return []
    out: List[str] = []
    for tok in raw.split():
        if not _core.KEBAB_RE.match(tok):
            errors.append(f"{ctx}: attribute '{name}' token '{tok}' does not match {_core.KEBAB_RE.pattern}")
        else:
            out.append(tok)
    return out


def _parse_string_tokens(elem: ET.Element, name: str) -> List[str]:
    raw = elem.attrib.get(name)
    if not raw or not raw.strip():
        return []
    return raw.strip().split()


def _parse_dt_label_attrs(
    elem: ET.Element, ctx: str, errors: List[str], target: Dict[str, Any]
) -> None:
    import _dt_graph

    dt_label = _opt_attr(elem, "dt_label", ctx, errors)
    dt_label_edge = _opt_attr(elem, "dt_label_edge", ctx, errors)
    dt_label_overrides = _opt_attr(elem, "dt_label_overrides", ctx, errors)
    if dt_label is not None:
        target["dt_label"] = dt_label
    if dt_label_edge is not None:
        target["dt_label_edge"] = dt_label_edge
    if dt_label_overrides is not None:
        for tok in dt_label_overrides.split():
            if not _core.DT_LABEL_OVERRIDE_RE.match(tok):
                errors.append(
                    f"{ctx}: attribute 'dt_label_overrides' token '{tok}' must match branch:&label"
                )
        target["dt_label_overrides"] = dt_label_overrides
    by_branch = _dt_graph.normalize_dt_labels(dt_label, dt_label_edge, dt_label_overrides)
    if by_branch:
        target["dt_label_by_branch"] = by_branch


def _parse_dtb_state(elem: ET.Element, ctx: str, errors: List[str]) -> Optional[Dict[str, str]]:
    raw = _opt_attr(elem, "dtb_state", ctx, errors)
    if not raw:
        return None
    tokens = raw.split()
    if len(tokens) == 1 and tokens[0] in _core.VALID_DTB_INIT_STATES:
        return {"*": tokens[0]}
    out: Dict[str, str] = {}
    for tok in tokens:
        if not _core.DTB_STATE_BRANCH_RE.match(tok):
            errors.append(
                f"{ctx}: invalid dtb_state token '{tok}'; expected bare state or branch:state"
            )
            continue
        branch, state = tok.split(":", 1)
        out[branch] = state
    return out or None


def _parse_required_configs(elem: ET.Element, ctx: str, errors: List[str]) -> List[str]:
    raw = _opt_attr(elem, "required_configs", ctx, errors)
    if not raw:
        return []
    out: List[str] = []
    for tok in raw.split():
        if not _core.KCONFIG_NAME_RE.match(tok):
            errors.append(f"{ctx}: invalid required_configs token '{tok}' (expected CONFIG_*)")
        else:
            out.append(tok)
    return out


def _parse_shared_prereq_attrs(
    elem: ET.Element, ctx: str, errors: List[str], target: Dict[str, Any]
) -> None:
    _parse_dt_label_attrs(elem, ctx, errors, target)
    init_role = _opt_attr(elem, "init_role", ctx, errors, allowed=_core.VALID_INIT_ROLES)
    if init_role is not None:
        target["init_role"] = init_role
    cref = _opt_attr(elem, "controller_ref", ctx, errors, pattern=_core.KEBAB_RE)
    if cref is not None:
        target["controller_ref"] = cref
    prail = _opt_attr(elem, "power_rail_ref", ctx, errors, pattern=_core.KEBAB_RE)
    if prail is not None:
        target["power_rail_ref"] = prail
    deps = _parse_id_list(elem, "depends_on_refs", ctx, errors)
    if deps:
        target["depends_on_refs"] = deps
    rcfgs = _parse_required_configs(elem, ctx, errors)
    if rcfgs:
        target["required_configs"] = rcfgs
    _copy_opt_attrs(target, elem, ("hardware_condition", "gpio_or_control", "notes"), ctx, errors)
    dtb_state = _parse_dtb_state(elem, ctx, errors)
    if dtb_state is not None:
        target["dtb_state"] = dtb_state


def _parse_alts(
    parent: ET.Element, ctx: str, errors: List[str], *, include_soc_dt: bool = False
) -> List[Dict[str, Any]]:
    alts: List[Dict[str, Any]] = []
    for idx, alt in enumerate(parent.findall("alt")):
        actx = f"{ctx}/alt[{idx}]"
        entry: Dict[str, Any] = {"fn": _req_attr(alt, "fn", actx, errors)}
        _copy_opt_attrs(entry, alt, ("controller_ref",), actx, errors, pattern=_core.KEBAB_RE)
        iface = _opt_attr(alt, "interface", actx, errors, allowed=_core.VALID_INTERFACES_SET)
        if iface is not None:
            entry["interface"] = iface
        _copy_opt_attrs(entry, alt, ("signal",), actx, errors)
        if include_soc_dt:
            _copy_opt_attrs(entry, alt, ("mux_group", "dt_pinctrl"), actx, errors)
        else:
            for forbidden in _FORBIDDEN_PINS_DT_ATTRS:
                if forbidden in alt.attrib:
                    errors.append(
                        f"{actx}: attribute '{forbidden}' is not allowed in pins.xml; "
                        "define SoC DT attributes only in socs/*.xml (AD-2)"
                    )
        alts.append(entry)
    return alts


def _parse_interfaces_el(parent: Optional[ET.Element], ctx: str, errors: List[str]) -> List[str]:
    if parent is None:
        return []
    out: List[str] = []
    for el in parent.findall("interface"):
        val = (el.text or "").strip()
        if val not in _core.VALID_INTERFACES_SET:
            errors.append(f"{ctx}: invalid interface '{val}'")
        else:
            out.append(val)
    return out


def _load_xml_root(
    path: Path, expected_tags: Tuple[str, ...]
) -> Tuple[Optional[ET.Element], bytes, List[str]]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return None, b"", [f"{path}: unable to read file ({exc})"]
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        return None, raw, [f"{path}: XML parse error ({exc})"]
    if root.tag not in expected_tags:
        return None, raw, [f"{path}: unexpected root tag <{root.tag}>, expected one of {expected_tags}"]
    return root, raw, []


def _parse_common_header(
    root: ET.Element,
    rel_path: str,
    raw: bytes,
    errors: List[str],
    *,
    require_depends: bool = False,
    require_sources: bool = False,
) -> Dict[str, Any]:
    _check_no_unshipped_references(root, rel_path, errors)
    return {
        "id": _req_attr(root, "id", rel_path, errors, pattern=_core.KEBAB_RE),
        "schema_version": _req_attr(root, "schema_version", rel_path, errors),
        "sources": _parse_sources(root, rel_path, errors, required=require_sources),
        "scope": _parse_scope(root, rel_path, errors),
        "depends_on": _parse_depends_on(root, require_depends, rel_path, errors),
        "_file": rel_path,
        "_sha256": _core.xml_c14n_sha256(raw),
    }


# ---------------------------------------------------------------------------
# Entity XML parsers (socs, boards, pins, peripherals, stacks, images, verified)
# ---------------------------------------------------------------------------


def _check_soc_purity_static(root: ET.Element, rel_path: str, errors: List[str]) -> None:
    """Enforce SoC-level purity in elements and attributes (XML comments exempt)."""
    for elem in root.iter():
        candidates: List[Tuple[str, str]] = []
        if elem.text and elem.text.strip():
            candidates.append((f"{rel_path}/<{elem.tag}>", elem.text.strip()))
        for attr, val in elem.attrib.items():
            if val and val.strip():
                candidates.append((f"{rel_path}/<{elem.tag}>/@{attr}", val.strip()))
        for where, val in candidates:
            low = val.lower()
            if "recomputer-" in low:
                errors.append(f"{where}: SoC purity violation ('recomputer-' board leak in '{val}')")
            if ".dtbo" in low:
                errors.append(f"{where}: SoC purity violation ('.dtbo' board overlay leak in '{val}')")
            m = _SOC_SILKSCREEN_RE.search(val)
            if m:
                errors.append(
                    f"{where}: SoC purity violation (board connector silkscreen '{m.group(0)}' in '{val}')"
                )


def parse_and_validate_soc(path: Path, rel_path: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    root, raw, errors = _load_xml_root(path, ("soc",))
    if root is None:
        return None, errors
    _check_soc_purity_static(root, rel_path, errors)
    rec = _parse_common_header(root, rel_path, raw, errors)
    rec["name"] = _req_text(root, "name", rel_path, errors)

    controllers: List[Dict[str, Any]] = []
    ctrl_node = root.find("controllers")
    if ctrl_node is None:
        errors.append(f"{rel_path}: missing required <controllers>")
    else:
        seen_cids: Set[str] = set()
        for idx, c in enumerate(ctrl_node.findall("controller")):
            cctx = f"{rel_path}/controllers/controller[{idx}]"
            cid = _req_attr(c, "id", cctx, errors, pattern=_core.KEBAB_RE)
            if cid and cid in seen_cids:
                errors.append(f"{cctx}: duplicate controller id '{cid}'")
            seen_cids.add(cid)
            entry: Dict[str, Any] = {
                "id": cid,
                "type": _req_attr(c, "type", cctx, errors, allowed=_core.VALID_INTERFACES_SET),
                "mmio": _req_attr(c, "mmio", cctx, errors),
            }
            _copy_opt_attrs(
                entry,
                c,
                ("compatible", "bus_hint", "max_freq_hz", "dma", "irq", "dt_binding_notes", "notes"),
                cctx,
                errors,
            )
            _parse_dt_label_attrs(c, cctx, errors, entry)
            dp_tokens = _parse_string_tokens(c, "default_pinctrl")
            if dp_tokens:
                entry["default_pinctrl"] = dp_tokens
            controllers.append(entry)

    pipelines: List[Dict[str, Any]] = []
    pl_node = root.find("pipelines")
    if pl_node is not None:
        seen_pids: Set[str] = set()
        for idx, p in enumerate(pl_node.findall("pipeline")):
            pctx = f"{rel_path}/pipelines/pipeline[{idx}]"
            pid = _req_attr(p, "id", pctx, errors, pattern=_core.KEBAB_RE)
            if pid and pid in seen_pids:
                errors.append(f"{pctx}: duplicate pipeline id '{pid}'")
            seen_pids.add(pid)
            pentry: Dict[str, Any] = {
                "id": pid,
                "interface": _req_attr(p, "interface", pctx, errors, allowed=_core.VALID_INTERFACES_SET),
                "head_controller_ref": _req_attr(p, "head_controller_ref", pctx, errors, pattern=_core.KEBAB_RE),
            }
            _copy_opt_attrs(pentry, p, ("branch",), pctx, errors)
            stages: List[Dict[str, Any]] = []
            for sidx, st in enumerate(p.findall("stage")):
                stctx = f"{pctx}/stage[{sidx}]"
                sentry: Dict[str, Any] = {"role": _req_attr(st, "role", stctx, errors)}
                _parse_dt_label_attrs(st, stctx, errors, sentry)
                if "dt_label" not in sentry and "dt_label_overrides" not in sentry:
                    errors.append(f"{stctx}: stage must define dt_label or dt_label_overrides")
                _copy_opt_attrs(sentry, st, ("ports_hint",), stctx, errors)
                sdp = _parse_string_tokens(st, "default_pinctrl")
                if sdp:
                    sentry["default_pinctrl"] = sdp
                stages.append(sentry)
            if not stages:
                errors.append(f"{pctx}: <pipeline> must contain at least one <stage>")
            pentry["stages"] = stages
            pipelines.append(pentry)

    pads: List[Dict[str, Any]] = []
    pads_node = root.find("pads")
    if pads_node is None:
        errors.append(f"{rel_path}: missing required <pads>")
    else:
        for idx, p in enumerate(pads_node.findall("pad")):
            pctx = f"{rel_path}/pads/pad[{idx}]"
            pentry = {
                "name": _req_attr(p, "name", pctx, errors),
                "power_domain": _req_attr(p, "power_domain", pctx, errors),
                "alts": _parse_alts(p, pctx, errors, include_soc_dt=True),
            }
            _copy_opt_attrs(pentry, p, ("default_fn", "notes"), pctx, errors)
            pads.append(pentry)

    boot_and_wdt: Optional[Dict[str, Any]] = None
    bw = root.find("boot_and_wdt")
    if bw is not None:
        bctx = f"{rel_path}/boot_and_wdt"
        boot_and_wdt = {"boot_soc": _req_attr(bw, "boot_soc", bctx, errors, pattern=_core.BOOT_SOC_RE)}
        _copy_opt_attrs(boot_and_wdt, bw, ("internal_watchdog", "spl_loader", "notes"), bctx, errors)

    rec.update({"controllers": controllers, "pipelines": pipelines, "pads": pads, "boot_and_wdt": boot_and_wdt})
    return rec, errors


def _parse_system_traits(
    st_node: ET.Element, board_id: str, ctx: str, errors: List[str]
) -> Dict[str, Any]:
    sctx = f"{ctx}/system_traits"

    def _req_section(tag: str, default: Dict[str, Any], parse_fn: Callable[[ET.Element, str], Dict[str, Any]]) -> Dict[str, Any]:
        node = st_node.find(tag)
        if node is None:
            errors.append(f"{sctx}: missing required <{tag}>")
            return default
        return parse_fn(node, f"{sctx}/{tag}")

    def _parse_eeprom(n: ET.Element, c: str) -> Dict[str, Any]:
        return {
            "present": _core.parse_bool(n.attrib.get("present"), "present", c, errors),
            "i2c_controller": _opt_attr(n, "i2c_controller", c, errors),
            "bus_hint": _core.parse_opt_int(n.attrib.get("bus_hint"), "bus_hint", c, errors),
            "address": _opt_attr(n, "address", c, errors),
            "magic_hex": _opt_attr(n, "magic_hex", c, errors),
            "board_code": _opt_attr(n, "board_code", c, errors),
        }

    def _parse_hwid(n: ET.Element, c: str) -> Dict[str, Any]:
        return {
            "method": _req_attr(n, "method", c, errors, allowed=_core.VALID_HW_ID_METHODS),
            "channel_or_gpios": _opt_attr(n, "channel_or_gpios", c, errors),
        }

    def _parse_bmt(n: ET.Element, c: str) -> Dict[str, Any]:
        return {
            "spi_nor_present": _core.parse_bool(n.attrib.get("spi_nor_present"), "spi_nor_present", c, errors),
            "uboot_env_location": _req_attr(n, "uboot_env_location", c, errors),
            "boot_order_vendor": _parse_string_list(n, "boot_order_vendor", True, c, errors),
            "boot_order_edge": _parse_string_list(n, "boot_order_edge", True, c, errors),
            "storage_controllers": _parse_string_list(n, "storage_controllers", True, c, errors),
        }

    def _parse_dtb(n: ET.Element, c: str) -> Dict[str, Any]:
        return {
            "vendor_fdt": _req_attr(n, "vendor_fdt", c, errors),
            "edge_fdt": _req_attr(n, "edge_fdt", c, errors),
            "overlay_prefix": _req_attr(n, "overlay_prefix", c, errors),
            "default_overlays_vendor": _parse_string_list(n, "default_overlays_vendor", True, c, errors),
        }

    def _parse_wdt(n: ET.Element, c: str) -> Dict[str, Any]:
        raw_topo = _req_attr(n, "topology", c, errors, allowed=_core.VALID_WATCHDOG_TOPOLOGIES)
        topo = "external_i2c_rtc_wdt" if raw_topo == "external_i2c_pcf8563t" else raw_topo
        device = _opt_attr(n, "device", c, errors)
        if raw_topo == "external_i2c_pcf8563t" and device is None:
            device = "PCF8563T"
        i2c_ba = _opt_attr(n, "i2c_bus_and_addr", c, errors)
        if topo == "soc_internal" and i2c_ba is not None:
            errors.append(f"{c}: i2c_bus_and_addr must be omitted/null when topology is soc_internal")
        return {
            "topology": topo,
            "device": device,
            "reset_persists_across_reboot": _core.parse_bool(
                n.attrib.get("reset_persists_across_reboot"), "reset_persists_across_reboot", c, errors
            ),
            "i2c_bus_and_addr": i2c_ba,
            "required_systemd_knobs": _parse_string_list(n, "required_systemd_knobs", True, c, errors),
        }

    def _parse_power(n: ET.Element, c: str) -> Dict[str, Any]:
        return {
            "default_allow_suspend": _core.parse_bool(
                n.attrib.get("default_allow_suspend"), "default_allow_suspend", c, errors
            ),
            "switched_peripheral_rails": _parse_string_list(n, "switched_peripheral_rails", True, c, errors),
        }

    def _parse_recovery(n: ET.Element, c: str) -> Dict[str, Any]:
        return {
            "maskrom_trigger": _req_attr(n, "maskrom_trigger", c, errors),
            "recovery_trigger": _req_attr(n, "recovery_trigger", c, errors),
            "reset_trigger": _opt_attr(n, "reset_trigger", c, errors),
        }

    def _parse_dkms(n: ET.Element, c: str) -> Dict[str, Any]:
        return {
            "install_headers_required": _core.parse_bool(
                n.attrib.get("install_headers_required"), "install_headers_required", c, errors
            ),
            "packages": _parse_string_list(n, "packages", True, c, errors),
        }

    return {
        "board_id": board_id,
        "boot_soc": _req_text(st_node, "boot_soc", sctx, errors, pattern=_core.BOOT_SOC_RE),
        "boardfamily": _req_text(st_node, "boardfamily", sctx, errors),
        "identity_eeprom": _req_section(
            "identity_eeprom",
            {"present": False, "i2c_controller": None, "bus_hint": None, "address": None, "magic_hex": None, "board_code": None},
            _parse_eeprom,
        ),
        "hw_id": _req_section("hw_id", {"method": "none", "channel_or_gpios": None}, _parse_hwid),
        "boot_media_topology": _req_section(
            "boot_media_topology",
            {"spi_nor_present": False, "uboot_env_location": "", "boot_order_vendor": [], "boot_order_edge": [], "storage_controllers": []},
            _parse_bmt,
        ),
        "dtb_and_overlays": _req_section(
            "dtb_and_overlays",
            {"vendor_fdt": "", "edge_fdt": "", "overlay_prefix": "", "default_overlays_vendor": []},
            _parse_dtb,
        ),
        "watchdog": _req_section(
            "watchdog",
            {"topology": "soc_internal", "device": None, "reset_persists_across_reboot": False, "i2c_bus_and_addr": None, "required_systemd_knobs": []},
            _parse_wdt,
        ),
        "power_and_suspend": _req_section(
            "power_and_suspend",
            {"default_allow_suspend": False, "switched_peripheral_rails": []},
            _parse_power,
        ),
        "recovery_controls": _req_section(
            "recovery_controls",
            {"maskrom_trigger": "", "recovery_trigger": "", "reset_trigger": None},
            _parse_recovery,
        ),
        "dkms_requirements": _req_section(
            "dkms_requirements",
            {"install_headers_required": False, "packages": []},
            _parse_dkms,
        ),
    }


def parse_and_validate_board(path: Path, rel_path: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    root, raw, errors = _load_xml_root(path, ("board",))
    if root is None:
        return None, errors
    rec = _parse_common_header(root, rel_path, raw, errors)

    identity: Dict[str, Any] = {}
    ident_node = root.find("identity")
    if ident_node is None:
        errors.append(f"{rel_path}: missing required <identity>")
    else:
        ictx = f"{rel_path}/identity"
        al_node = ident_node.find("aliases")
        aliases = [a.text.strip() for a in (al_node.findall("alias") if al_node is not None else []) if a.text and a.text.strip()]
        diff_node = ident_node.find("differentiator")
        differentiator = diff_node.text.strip() if (diff_node is not None and diff_node.text and diff_node.text.strip()) else None
        nat_node = ident_node.find("not_applicable_to")
        not_applicable_to: List[Dict[str, Any]] = []
        if nat_node is not None:
            for b in nat_node.findall("board"):
                if b.text and b.text.strip():
                    item: Dict[str, Any] = {"board": b.text.strip()}
                    reason = b.attrib.get("reason")
                    if reason and reason.strip():
                        item["reason"] = reason.strip()
                    not_applicable_to.append(item)
                else:
                    errors.append(f"{ictx}/not_applicable_to: empty <board> element")
            if not not_applicable_to:
                errors.append(f"{ictx}/not_applicable_to: <not_applicable_to> must contain at least one <board> when present")
        identity = {
            "commercial_name": _req_text(ident_node, "commercial_name", ictx, errors),
            "vendor": _req_text(ident_node, "vendor", ictx, errors, pattern=_core.KEBAB_RE),
            "soc_ref": _req_text(ident_node, "soc_ref", ictx, errors, pattern=_core.KEBAB_RE),
            "aliases": aliases,
            "not_applicable_to": not_applicable_to,
        }
        if differentiator is not None:
            identity["differentiator"] = differentiator

    onboard_occupied: List[Dict[str, Any]] = []
    occ_node = root.find("onboard_occupied")
    if occ_node is None:
        errors.append(f"{rel_path}: missing required <onboard_occupied>")
    else:
        for idx, item in enumerate(occ_node.findall("item")):
            octx = f"{rel_path}/onboard_occupied/item[{idx}]"
            entry: Dict[str, Any] = {
                "id": _req_attr(item, "id", octx, errors, pattern=_core.KEBAB_RE),
                "interface": _req_attr(item, "interface", octx, errors, allowed=_core.VALID_INTERFACES_SET),
                "device": _req_attr(item, "device", octx, errors),
                "reason": _req_attr(item, "reason", octx, errors),
            }
            _copy_opt_attrs(entry, item, ("address",), octx, errors)
            _parse_shared_prereq_attrs(item, octx, errors, entry)
            onboard_occupied.append(entry)

    onboard_controls: List[Dict[str, Any]] = []
    ctrl_node = root.find("onboard_controls")
    if ctrl_node is None:
        errors.append(f"{rel_path}: missing required <onboard_controls>")
    else:
        for idx, c in enumerate(ctrl_node.findall("control")):
            cctx = f"{rel_path}/onboard_controls/control[{idx}]"
            entry = {
                "id": _req_attr(c, "id", cctx, errors, pattern=_core.KEBAB_RE),
                "kind": _req_attr(c, "kind", cctx, errors, allowed=_core.VALID_CONTROL_KINDS),
                "label": _req_attr(c, "label", cctx, errors),
            }
            _copy_opt_attrs(entry, c, ("controller_ref",), cctx, errors, pattern=_core.KEBAB_RE)
            _copy_opt_attrs(entry, c, ("gpio_or_node", "active_state", "notes"), cctx, errors)
            onboard_controls.append(entry)

    slot_allocations: List[Dict[str, Any]] = []
    sa_node = root.find("slot_allocations")
    if sa_node is not None:
        for idx, alloc in enumerate(sa_node.findall("allocation")):
            actx = f"{rel_path}/slot_allocations/allocation[{idx}]"
            aentry: Dict[str, Any] = {
                "pool": _req_attr(alloc, "pool", actx, errors),
                "slot": _req_attr(alloc, "slot", actx, errors),
                "status": _req_attr(alloc, "status", actx, errors, allowed=_core.VALID_SLOT_STATUSES),
            }
            _copy_opt_attrs(aentry, alloc, ("owner_connector_ref",), actx, errors, pattern=_core.KEBAB_RE)
            _copy_opt_attrs(aentry, alloc, ("owner_dt_label", "notes"), actx, errors)
            slot_allocations.append(aentry)

    power_rails: List[Dict[str, Any]] = []
    pr_node = root.find("power_rails")
    if pr_node is not None:
        for idx, rail in enumerate(pr_node.findall("rail")):
            rctx = f"{rel_path}/power_rails/rail[{idx}]"
            rid = _req_attr(rail, "id", rctx, errors, pattern=_core.KEBAB_RE)
            cat = _req_attr(rail, "category", rctx, errors, allowed=_core.VALID_POWER_RAIL_CATEGORIES)
            rentry: Dict[str, Any] = {"id": rid, "category": cat}
            _copy_opt_attrs(
                rentry,
                rail,
                ("domain", "voltage", "voltage_range_mv", "enable_gpio", "active_state", "suspend_policy", "shared_connectors"),
                rctx,
                errors,
            )
            _copy_opt_attrs(rentry, rail, ("pmic_ref",), rctx, errors, pattern=_core.KEBAB_RE)
            _parse_shared_prereq_attrs(rail, rctx, errors, rentry)

            # AD-11 fixed-rail / passive EMC exclusion guard
            for check_field in ("id", "dt_label", "dt_label_edge", "domain"):
                cval = rentry.get(check_field)
                if cval and _FIXED_RAIL_RE.search(cval):
                    errors.append(
                        f"{rctx}: AD-11 violation: '{check_field}={cval}' matches excluded fixed power or EMC/EMI rail"
                    )
            if cat == "dvfs":
                if not rentry.get("domain") or not rentry.get("pmic_ref"):
                    errors.append(f"{rctx}: dvfs rail must specify both @domain and @pmic_ref")
            elif cat == "peripheral_switched":
                has_sw = any(
                    rentry.get(k)
                    for k in ("enable_gpio", "dt_label", "dt_label_edge", "dt_label_overrides", "suspend_policy")
                )
                if not has_sw:
                    errors.append(
                        f"{rctx}: peripheral_switched rail must specify at least one software-control marker "
                        "(enable_gpio, dt_label, dt_label_edge, dt_label_overrides, or suspend_policy)"
                    )
            power_rails.append(rentry)

    board_clocks: List[Dict[str, Any]] = []
    bc_node = root.find("board_clocks")
    if bc_node is not None:
        for idx, clk in enumerate(bc_node.findall("clock")):
            kctx = f"{rel_path}/board_clocks/clock[{idx}]"
            kentry: Dict[str, Any] = {
                "id": _req_attr(clk, "id", kctx, errors, pattern=_core.KEBAB_RE),
                "kind": _req_attr(clk, "kind", kctx, errors, allowed=_core.VALID_BOARD_CLOCK_KINDS),
            }
            _copy_opt_attrs(kentry, clk, ("freq_hz",), kctx, errors)
            _parse_shared_prereq_attrs(clk, kctx, errors, kentry)
            board_clocks.append(kentry)

    board_bridges: List[Dict[str, Any]] = []
    bb_node = root.find("board_bridges")
    if bb_node is not None:
        for idx, br in enumerate(bb_node.findall("bridge")):
            bctx = f"{rel_path}/board_bridges/bridge[{idx}]"
            bentry: Dict[str, Any] = {
                "id": _req_attr(br, "id", bctx, errors, pattern=_core.KEBAB_RE),
                "init_role": _req_attr(br, "init_role", bctx, errors, allowed=_core.VALID_INIT_ROLES),
                "device": _req_attr(br, "device", bctx, errors),
            }
            _parse_shared_prereq_attrs(br, bctx, errors, bentry)
            board_bridges.append(bentry)

    st_node = root.find("system_traits")
    if st_node is None:
        errors.append(f"{rel_path}: missing required <system_traits>")
        system_traits: Dict[str, Any] = {}
    else:
        system_traits = _parse_system_traits(st_node, rec["id"], rel_path, errors)

    rec.update(
        {
            "identity": identity,
            "onboard_occupied": onboard_occupied,
            "onboard_controls": onboard_controls,
            "slot_allocations": slot_allocations,
            "power_rails": power_rails,
            "board_clocks": board_clocks,
            "board_bridges": board_bridges,
            "system_traits": system_traits,
        }
    )
    return rec, errors


def _parse_header_pins(hp_node: ET.Element, cctx: str, errors: List[str]) -> List[Dict[str, Any]]:
    header_pins: List[Dict[str, Any]] = []
    for pidx, p in enumerate(hp_node.findall("pin")):
        pctx = f"{cctx}/header_pins/pin[{pidx}]"
        pnum = _core.parse_opt_int(p.attrib.get("number"), "number", pctx, errors)
        if pnum is None or pnum <= 0:
            errors.append(f"{pctx}: pin 'number' must be a positive integer")
        pentry: Dict[str, Any] = {
            "number": pnum or 0,
            "name": _req_attr(p, "name", pctx, errors),
            "default_state": _req_attr(p, "default_state", pctx, errors, allowed=_core.VALID_PIN_DEFAULT_STATES),
            "endpoint_kind": _req_attr(p, "endpoint_kind", pctx, errors, allowed=_core.VALID_ENDPOINT_KINDS),
            "voltage": _req_attr(p, "voltage", pctx, errors),
        }
        _copy_opt_attrs(pentry, p, ("net", "soc_pad", "expander_ref", "expander_line", "bus_hint", "notes"), pctx, errors)
        _copy_opt_attrs(
            pentry, p, ("controller_ref", "conflict_group_ref", "active_path_constraint_ref"), pctx, errors, pattern=_core.KEBAB_RE
        )
        for forbidden in _FORBIDDEN_PINS_DT_ATTRS:
            if forbidden in p.attrib:
                errors.append(
                    f"{pctx}: attribute '{forbidden}' is not allowed in pins.xml; "
                    "define SoC DT attributes only in socs/*.xml (AD-2)"
                )
        mc = _core.parse_opt_int(p.attrib.get("max_current_ma"), "max_current_ma", pctx, errors)
        if mc is not None:
            pentry["max_current_ma"] = mc
        alts_node = p.find("iomux_alts")
        if alts_node is not None:
            alts = _parse_alts(alts_node, f"{pctx}/iomux_alts", errors)
            if alts:
                pentry["iomux_alts"] = alts
        header_pins.append(pentry)
    if not header_pins:
        errors.append(f"{cctx}/header_pins: must contain at least one <pin>")
    return header_pins


def _parse_control_signals(parent: ET.Element, ctx: str, errors: List[str]) -> List[Dict[str, Any]]:
    cs_node = parent.find("control_signals")
    if cs_node is None:
        return []
    signals: List[Dict[str, Any]] = []
    for idx, sig in enumerate(cs_node.findall("signal")):
        sctx = f"{ctx}/control_signals/signal[{idx}]"
        entry: Dict[str, Any] = {
            "name": _req_attr(sig, "name", sctx, errors),
            "role": _req_attr(sig, "role", sctx, errors, allowed=_core.VALID_CONTROL_SIGNAL_ROLES),
            "active_state": _req_attr(sig, "active_state", sctx, errors, allowed=_core.VALID_CONTROL_ACTIVE_STATES),
        }
        _copy_opt_attrs(entry, sig, ("soc_pad", "expander_ref", "expander_line", "dt_ref", "notes"), sctx, errors)
        signals.append(entry)
    return signals


def _parse_fpc_spec(fpc_node: ET.Element, cctx: str, errors: List[str]) -> Dict[str, Any]:
    fctx = f"{cctx}/fpc_spec"
    spec: Dict[str, Any] = {}
    _copy_opt_attrs(spec, fpc_node, ("lanes", "mclk"), fctx, errors)
    _copy_opt_attrs(spec, fpc_node, ("i2c_controller_ref", "clock_ref"), fctx, errors, pattern=_core.KEBAB_RE)
    pl_refs = _parse_id_list(fpc_node, "pipeline_ref", fctx, errors)
    if pl_refs:
        spec["pipeline_ref"] = pl_refs
    dp_tokens = _parse_string_tokens(fpc_node, "default_pinctrl")
    if dp_tokens:
        spec["default_pinctrl"] = dp_tokens
    sec_ctrls = _parse_id_list(fpc_node, "secondary_controller_refs", fctx, errors)
    if sec_ctrls:
        spec["secondary_controller_refs"] = sec_ctrls

    fpc_pins: List[Dict[str, Any]] = []
    fp_node = fpc_node.find("fpc_pins")
    if fp_node is not None:
        for pidx, p in enumerate(fp_node.findall("pin")):
            pctx = f"{fctx}/fpc_pins/pin[{pidx}]"
            pnum = _core.parse_opt_int(p.attrib.get("number"), "number", pctx, errors)
            if pnum is None or pnum <= 0:
                errors.append(f"{pctx}: pin 'number' must be a positive integer")
            pentry: Dict[str, Any] = {"number": pnum or 0, "name": _req_attr(p, "name", pctx, errors)}
            _copy_opt_attrs(
                pentry,
                p,
                ("net", "role", "voltage", "soc_pad", "expander_ref", "expander_line", "notes"),
                pctx,
                errors,
            )
            _copy_opt_attrs(pentry, p, ("controller_ref",), pctx, errors, pattern=_core.KEBAB_RE)
            srole = _opt_attr(p, "signal_role", pctx, errors, allowed=_core.VALID_CONTROL_SIGNAL_ROLES)
            if srole is not None:
                pentry["signal_role"] = srole
            astate = _opt_attr(p, "active_state", pctx, errors, allowed=_core.VALID_CONTROL_ACTIVE_STATES)
            if astate is not None:
                pentry["active_state"] = astate
            fpc_pins.append(pentry)
    spec["fpc_pins"] = fpc_pins
    csigs = _parse_control_signals(fpc_node, fctx, errors)
    if csigs:
        spec["control_signals"] = csigs
    spec["control_gpios"] = _parse_string_list(fpc_node, "control_gpios", False, fctx, errors)
    return spec


def _parse_slot_spec(slot_node: ET.Element, cctx: str, errors: List[str]) -> Dict[str, Any]:
    sctx = f"{cctx}/slot_spec"
    spec: Dict[str, Any] = {}
    if "sim_slot" in slot_node.attrib:
        spec["sim_slot"] = _core.parse_bool(slot_node.attrib.get("sim_slot"), "sim_slot", sctx, errors)
    _copy_opt_attrs(spec, slot_node, ("form_factor",), sctx, errors)
    buses: List[Dict[str, Any]] = []
    bnode = slot_node.find("buses")
    if bnode is not None:
        for bidx, b in enumerate(bnode.findall("bus")):
            bctx = f"{sctx}/buses/bus[{bidx}]"
            bentry: Dict[str, Any] = {
                "interface": _req_attr(b, "interface", bctx, errors, allowed=_core.VALID_INTERFACES_SET)
            }
            _copy_opt_attrs(bentry, b, ("controller_ref", "clock_ref"), bctx, errors, pattern=_core.KEBAB_RE)
            _copy_opt_attrs(bentry, b, ("lanes", "bus_hint", "notes"), bctx, errors)
            pl_refs = _parse_id_list(b, "pipeline_ref", bctx, errors)
            if pl_refs:
                bentry["pipeline_ref"] = pl_refs
            dp_tokens = _parse_string_tokens(b, "default_pinctrl")
            if dp_tokens:
                bentry["default_pinctrl"] = dp_tokens
            sec_ctrls = _parse_id_list(b, "secondary_controller_refs", bctx, errors)
            if sec_ctrls:
                bentry["secondary_controller_refs"] = sec_ctrls
            buses.append(bentry)
    spec["buses"] = buses
    csigs = _parse_control_signals(slot_node, sctx, errors)
    if csigs:
        spec["control_signals"] = csigs
    spec["control_gpios"] = _parse_string_list(slot_node, "control_gpios", False, sctx, errors)
    swnode = slot_node.find("dip_switches")
    spec["dip_switches"] = [
        {
            "ref": _req_attr(sw, "ref", f"{sctx}/dip_switches/switch[{i}]", errors),
            "state": _req_attr(sw, "state", f"{sctx}/dip_switches/switch[{i}]", errors),
            "effect": _req_attr(sw, "effect", f"{sctx}/dip_switches/switch[{i}]", errors),
        }
        for i, sw in enumerate(swnode.findall("switch") if swnode is not None else [])
    ]
    return spec


def _parse_connector(c: ET.Element, cctx: str, errors: List[str]) -> Dict[str, Any]:
    cid = _req_attr(c, "id", cctx, errors, pattern=_core.KEBAB_RE)
    cclass = _req_attr(c, "class", cctx, errors, allowed=_core.VALID_CONNECTOR_CLASSES)
    label = _req_attr(c, "label", cctx, errors)

    power_rails: List[Dict[str, Any]] = []
    pr_node = c.find("power_rails")
    for ridx, r in enumerate(pr_node.findall("rail") if pr_node is not None else []):
        rctx = f"{cctx}/power_rails/rail[{ridx}]"
        rentry: Dict[str, Any] = {
            "name": _req_attr(r, "name", rctx, errors),
            "voltage": _req_attr(r, "voltage", rctx, errors),
        }
        mc = _core.parse_opt_int(r.attrib.get("max_current_ma"), "max_current_ma", rctx, errors)
        if mc is not None:
            rentry["max_current_ma"] = mc
        if "switched" in r.attrib:
            rentry["switched"] = _core.parse_bool(r.attrib.get("switched"), "switched", rctx, errors)
        _copy_opt_attrs(rentry, r, ("rail_ref",), rctx, errors, pattern=_core.KEBAB_RE)
        _copy_opt_attrs(rentry, r, ("notes",), rctx, errors)
        power_rails.append(rentry)

    active_constraints: List[Dict[str, Any]] = []
    ac_node = c.find("active_path_constraints")
    for aidx, a in enumerate(ac_node.findall("constraint") if ac_node is not None else []):
        actx = f"{cctx}/active_path_constraints/constraint[{aidx}]"
        aentry: Dict[str, Any] = {
            "id": _req_attr(a, "id", actx, errors, pattern=_core.KEBAB_RE),
            "ic": _req_attr(a, "ic", actx, errors),
            "type": _req_attr(a, "type", actx, errors),
        }
        _copy_opt_attrs(aentry, a, ("voltage_side_a", "voltage_side_b", "max_freq_hz", "direction", "notes"), actx, errors)
        brefs = _parse_id_list(a, "board_resource_ref", actx, errors)
        if brefs:
            aentry["board_resource_ref"] = brefs
        active_constraints.append(aentry)

    conn_obj: Dict[str, Any] = {
        "id": cid,
        "class": cclass,
        "label": label,
        "interfaces": _parse_interfaces_el(c.find("interfaces"), f"{cctx}/interfaces", errors),
        "power_rails": power_rails,
        "active_path_constraints": active_constraints,
    }
    _copy_opt_attrs(conn_obj, c, ("silkscreen", "pitch_mm", "voltage_nominal"), cctx, errors)
    prereq_refs = _parse_id_list(c, "prerequisite_refs", cctx, errors)
    if prereq_refs:
        conn_obj["prerequisite_refs"] = prereq_refs
    pc = _core.parse_opt_int(c.attrib.get("pin_count"), "pin_count", cctx, errors)
    if pc is not None:
        conn_obj["pin_count"] = pc
    cnotes = _opt_attr(c, "notes", cctx, errors)
    if cnotes is not None:
        conn_obj["connector_notes"] = cnotes

    hp_node = c.find("header_pins")
    if cclass == "pin_header":
        if hp_node is None:
            errors.append(f"{cctx}: pin_header connector must include <header_pins>")
        else:
            conn_obj["header_pins"] = _parse_header_pins(hp_node, cctx, errors)

    fpc_node = c.find("fpc_spec")
    if fpc_node is not None:
        conn_obj["fpc_spec"] = _parse_fpc_spec(fpc_node, cctx, errors)

    slot_node = c.find("slot_spec")
    if slot_node is not None:
        conn_obj["slot_spec"] = _parse_slot_spec(slot_node, cctx, errors)

    port_node = c.find("port_spec")
    if port_node is not None:
        pctx = f"{cctx}/port_spec"
        port_spec: Dict[str, Any] = {}
        _copy_opt_attrs(port_spec, port_node, ("controller_ref", "clock_ref"), pctx, errors, pattern=_core.KEBAB_RE)
        _copy_opt_attrs(port_spec, port_node, ("hub_or_phy", "shared_with", "max_capability", "notes"), pctx, errors)
        pl_refs = _parse_id_list(port_node, "pipeline_ref", pctx, errors)
        if pl_refs:
            port_spec["pipeline_ref"] = pl_refs
        dp_tokens = _parse_string_tokens(port_node, "default_pinctrl")
        if dp_tokens:
            port_spec["default_pinctrl"] = dp_tokens
        sec_ctrls = _parse_id_list(port_node, "secondary_controller_refs", pctx, errors)
        if sec_ctrls:
            port_spec["secondary_controller_refs"] = sec_ctrls
        csigs = _parse_control_signals(port_node, pctx, errors)
        if csigs:
            port_spec["control_signals"] = csigs
        conn_obj["port_spec"] = port_spec

    return conn_obj


def parse_and_validate_pins(path: Path, rel_path: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    root, raw, errors = _load_xml_root(path, ("pins",))
    if root is None:
        return None, errors
    rec = _parse_common_header(root, rel_path, raw, errors)
    rec["board_ref"] = _req_attr(root, "board_ref", rel_path, errors, pattern=_core.KEBAB_RE)
    rec["revision"] = _req_attr(root, "revision", rel_path, errors)

    connectors: List[Dict[str, Any]] = []
    conns_node = root.find("connectors")
    if conns_node is None:
        errors.append(f"{rel_path}: missing required <connectors>")
    else:
        seen_conns: Set[str] = set()
        for idx, c in enumerate(conns_node.findall("connector")):
            cctx = f"{rel_path}/connectors/connector[{idx}]"
            conn_obj = _parse_connector(c, cctx, errors)
            if conn_obj["id"] and conn_obj["id"] in seen_conns:
                errors.append(f"{cctx}: duplicate connector id '{conn_obj['id']}'")
            seen_conns.add(conn_obj["id"])
            connectors.append(conn_obj)
        if not connectors:
            errors.append(f"{rel_path}/connectors: must contain at least one <connector>")

    conflict_groups: List[Dict[str, Any]] = []
    cg_node = root.find("conflict_groups")
    for idx, cg in enumerate(cg_node.findall("conflict_group") if cg_node is not None else []):
        cgctx = f"{rel_path}/conflict_groups/conflict_group[{idx}]"
        members: List[Dict[str, Any]] = []
        mnode = cg.find("members")
        if mnode is None:
            errors.append(f"{cgctx}: missing required <members>")
        else:
            for midx, m in enumerate(mnode.findall("member")):
                mctx = f"{cgctx}/members/member[{midx}]"
                mentry: Dict[str, Any] = {"connector_ref": _req_attr(m, "connector_ref", mctx, errors, pattern=_core.KEBAB_RE)}
                _copy_opt_attrs(mentry, m, ("pin", "signal"), mctx, errors)
                members.append(mentry)
            if not members:
                errors.append(f"{cgctx}/members: must contain at least one <member>")
        conflict_groups.append(
            {
                "id": _req_attr(cg, "id", cgctx, errors, pattern=_core.KEBAB_RE),
                "severity": _req_attr(cg, "severity", cgctx, errors, allowed=_core.VALID_CONFLICT_SEVERITIES),
                "description": _req_attr(cg, "description", cgctx, errors),
                "members": members,
            }
        )

    dt_discrepancies: List[Dict[str, Any]] = []
    dt_node = root.find("dt_discrepancies")
    for idx, d in enumerate(dt_node.findall("discrepancy") if dt_node is not None else []):
        dctx = f"{rel_path}/dt_discrepancies/discrepancy[{idx}]"
        dentry: Dict[str, Any] = {
            "id": _req_attr(d, "id", dctx, errors, pattern=_core.KEBAB_RE),
            "branch": _req_attr(d, "branch", dctx, errors),
            "status": _req_attr(d, "status", dctx, errors, allowed=_core.VALID_DISCREPANCY_STATUSES),
            "description": _req_attr(d, "description", dctx, errors),
        }
        _copy_opt_attrs(dentry, d, ("connector_ref",), dctx, errors, pattern=_core.KEBAB_RE)
        _copy_opt_attrs(dentry, d, ("resolution",), dctx, errors)
        dt_discrepancies.append(dentry)

    rec.update({"connectors": connectors, "conflict_groups": conflict_groups, "dt_discrepancies": dt_discrepancies})
    return rec, errors


def parse_and_validate_peripheral(path: Path, rel_path: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    root, raw, errors = _load_xml_root(path, ("peripheral",))
    if root is None:
        return None, errors
    rec = _parse_common_header(root, rel_path, raw, errors)
    rec["name"] = _req_text(root, "name", rel_path, errors)
    rec["model"] = _req_text(root, "model", rel_path, errors)
    rec["hardware_revision"] = _req_text(root, "hardware_revision", rel_path, errors)

    if_node = root.find("interfaces")
    if if_node is None:
        errors.append(f"{rel_path}: missing required <interfaces>")
        interfaces: List[str] = []
    else:
        interfaces = _parse_interfaces_el(if_node, f"{rel_path}/interfaces", errors)
        if not interfaces:
            errors.append(f"{rel_path}/interfaces: must contain at least one <interface>")

    electrical: Dict[str, Any] = {}
    el_node = root.find("electrical")
    if el_node is None:
        errors.append(f"{rel_path}: missing required <electrical>")
    else:
        ectx = f"{rel_path}/electrical"
        electrical = {
            "supply_voltage": _req_attr(el_node, "supply_voltage", ectx, errors),
            "logic_voltage_nominal": _req_attr(el_node, "logic_voltage_nominal", ectx, errors),
        }
        _copy_opt_attrs(electrical, el_node, ("logic_voltage_min", "logic_voltage_max"), ectx, errors)
        mc = _core.parse_opt_int(el_node.attrib.get("max_current_ma"), "max_current_ma", ectx, errors)
        if mc is not None:
            electrical["max_current_ma"] = mc

    protocol: Dict[str, Any] = {}
    pr_node = root.find("protocol")
    if pr_node is not None:
        _copy_opt_attrs(protocol, pr_node, ("default_address", "max_freq_hz", "notes"), f"{rel_path}/protocol", errors)

    software: Dict[str, Any] = {}
    sw_node = root.find("software")
    if sw_node is not None:
        sctx = f"{rel_path}/software"
        _copy_opt_attrs(software, sw_node, ("kernel_driver", "dt_overlay"), sctx, errors)
        _copy_opt_attrs(software, sw_node, ("stack_ref",), sctx, errors, pattern=_core.KEBAB_RE)

    exclusions: List[Dict[str, Any]] = []
    ex_node = root.find("exclusions")
    for idx, ex in enumerate(ex_node.findall("exclusion") if ex_node is not None else []):
        exctx = f"{rel_path}/exclusions/exclusion[{idx}]"
        entry: Dict[str, Any] = {
            "board_ref": _req_attr(ex, "board_ref", exctx, errors, pattern=_core.KEBAB_RE),
            "reason": _req_attr(ex, "reason", exctx, errors),
        }
        _copy_opt_attrs(entry, ex, ("revision",), exctx, errors)
        _copy_opt_attrs(entry, ex, ("connector_ref",), exctx, errors, pattern=_core.KEBAB_RE)
        exclusions.append(entry)

    rec.update(
        {
            "interfaces": interfaces,
            "electrical": electrical,
            "protocol": protocol,
            "software": software,
            "verification_transaction": _parse_verification_transaction(root, rel_path, errors),
            "exclusions": exclusions,
        }
    )
    return rec, errors


def parse_and_validate_stack(path: Path, rel_path: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    root, raw, errors = _load_xml_root(path, ("stack",))
    if root is None:
        return None, errors
    rec = _parse_common_header(root, rel_path, raw, errors)
    elem_id = _req_text(root, "id", rel_path, errors, pattern=_core.KEBAB_RE)
    if rec["id"] and elem_id and rec["id"] != elem_id:
        errors.append(f"{rel_path}: @id '{rec['id']}' does not match <id> '{elem_id}'")
    rec["name"] = _req_text(root, "name", rel_path, errors)
    rec["kind"] = _req_text(root, "kind", rel_path, errors, allowed=_core.VALID_STACK_KINDS)
    for tag in ("supported_versions", "apt_or_repo_packages", "build_dependencies", "compatible_branches", "entry_headers_or_cli"):
        rec[tag] = _parse_string_list(root, tag, True, rel_path, errors)
    return rec, errors


def _parse_kernel_configs(
    parent: ET.Element, ctx: str, errors: List[str], *, required: bool = False
) -> List[Dict[str, Any]]:
    kc_node = parent.find("kernel_configs")
    if kc_node is None:
        if required:
            errors.append(f"{ctx}: missing required <kernel_configs>")
        return []
    kernel_configs: List[Dict[str, Any]] = []
    seen_kconfigs: Set[str] = set()
    for idx, cfg in enumerate(kc_node.findall("config")):
        kctx = f"{ctx}/kernel_configs/config[{idx}]"
        kname = _req_attr(cfg, "name", kctx, errors, pattern=_core.KCONFIG_NAME_RE)
        if kname and kname in seen_kconfigs:
            errors.append(f"{kctx}: duplicate kernel config '{kname}'")
        seen_kconfigs.add(kname)
        kentry: Dict[str, Any] = {
            "name": kname,
            "state": _req_attr(cfg, "state", kctx, errors, allowed=_core.VALID_KCONFIG_STATES),
        }
        cat = _opt_attr(cfg, "category", kctx, errors, allowed=_core.VALID_KCONFIG_CATEGORIES)
        if cat is not None:
            kentry["category"] = cat
        _copy_opt_attrs(kentry, cfg, ("note",), kctx, errors)
        kernel_configs.append(kentry)
    return kernel_configs


def _parse_available_overlays(doc_node: ET.Element, dctx: str, errors: List[str]) -> List[Any]:
    av_node = doc_node.find("available_overlays")
    if av_node is None:
        return []
    out: List[Any] = []
    for idx, child in enumerate(av_node):
        if child.tag == "item":
            if child.text and child.text.strip():
                out.append(child.text.strip())
            else:
                errors.append(f"{dctx}/available_overlays: empty <item>")
        elif child.tag == "overlay":
            octx = f"{dctx}/available_overlays/overlay[{idx}]"
            entry: Dict[str, Any] = {
                "name": _req_attr(child, "name", octx, errors),
            }
            _copy_opt_attrs(entry, child, ("short_name", "purpose"), octx, errors)
            tconns = _opt_attr(child, "target_connectors", octx, errors)
            if tconns is not None:
                entry["target_connectors"] = [t for t in re.split(r"[\s,]+", tconns) if t]
            tifaces = _opt_attr(child, "interfaces", octx, errors)
            if tifaces is not None:
                iface_list: List[str] = []
                for itok in re.split(r"[\s,]+", tifaces):
                    if not itok:
                        continue
                    if itok not in ("all", "*") and itok not in _core.VALID_INTERFACES_SET:
                        errors.append(f"{octx}: invalid interface '{itok}' in @interfaces")
                    else:
                        iface_list.append(itok)
                entry["interfaces"] = iface_list
            out.append(entry)
        else:
            errors.append(f"{dctx}/available_overlays: unexpected child <{child.tag}>")
    return out


def parse_and_validate_kernel_profile(path: Path, rel_path: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    root, raw, errors = _load_xml_root(path, ("kernel_profile",))
    if root is None:
        return None, errors
    rec = _parse_common_header(root, rel_path, raw, errors)
    rec["family"] = _req_attr(root, "family", rel_path, errors)
    rec["branch"] = _req_attr(root, "branch", rel_path, errors)
    rec["kernel_configs"] = _parse_kernel_configs(root, rel_path, errors, required=True)
    return rec, errors


def parse_and_validate_image(path: Path, rel_path: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    root, raw, errors = _load_xml_root(path, ("image",))
    if root is None:
        return None, errors
    rec = _parse_common_header(root, rel_path, raw, errors)
    rec["board_ref"] = _req_attr(root, "board_ref", rel_path, errors, pattern=_core.KEBAB_RE)
    rec["branch"] = _req_attr(root, "branch", rel_path, errors)
    kpref = _opt_attr(root, "kernel_profile_ref", rel_path, errors, pattern=_core.KEBAB_RE)
    if kpref is not None:
        rec["kernel_profile_ref"] = kpref
    for tag in ("kernel_version", "armbian_version", "fdt_file", "overlay_prefix"):
        rec[tag] = _req_text(root, tag, rel_path, errors)
    for tag in ("default_overlays", "preinstalled_packages", "system_policies"):
        rec[tag] = _parse_string_list(root, tag, False, rel_path, errors)

    doc_node = root.find("dt_overlay_contract")
    dt_overlay_contract: Optional[Dict[str, Any]] = None
    if doc_node is not None:
        dctx = f"{rel_path}/dt_overlay_contract"
        req_headers = True
        if "requires_headers_for_includes" in doc_node.attrib:
            req_headers = _core.parse_bool(
                doc_node.attrib.get("requires_headers_for_includes"),
                "requires_headers_for_includes",
                dctx,
                errors,
            )
        dt_overlay_contract = {
            "root_compatible": _req_attr(doc_node, "root_compatible", dctx, errors),
            "boot_overlay_delivery": _req_attr(
                doc_node, "boot_overlay_delivery", dctx, errors, allowed=_core.VALID_BOOT_OVERLAY_DELIVERIES
            ),
            "builtin_overlay_dir": _opt_attr(doc_node, "builtin_overlay_dir", dctx, errors)
            or "/boot/dtb/rockchip/overlay",
            "user_overlay_dir": _opt_attr(doc_node, "user_overlay_dir", dctx, errors) or "/boot/overlay-user",
            "env_file": _opt_attr(doc_node, "env_file", dctx, errors) or "/boot/armbianEnv.txt",
            "env_key": _opt_attr(doc_node, "env_key", dctx, errors) or "user_overlays",
            "builtin_env_key": _opt_attr(doc_node, "builtin_env_key", dctx, errors) or "overlays",
            "builtin_prefix_rule": _opt_attr(doc_node, "builtin_prefix_rule", dctx, errors)
            or "try_prefix_in_order_then_full_name",
            "helper_cmd": _opt_attr(doc_node, "helper_cmd", dctx, errors) or "armbian-add-overlay",
            "requires_headers_for_includes": req_headers,
            "available_overlays": _parse_available_overlays(doc_node, dctx, errors),
        }
    rec["dt_overlay_contract"] = dt_overlay_contract
    rec["kernel_configs"] = _parse_kernel_configs(root, rel_path, errors, required=False)
    return rec, errors


def parse_and_validate_verified(path: Path, rel_path: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    root, raw, errors = _load_xml_root(path, ("verified",))
    if root is None:
        return None, errors
    rec = _parse_common_header(root, rel_path, raw, errors, require_depends=True, require_sources=True)

    bnode = root.find("binding")
    if bnode is None:
        errors.append(f"{rel_path}: missing required <binding>")
        binding: Dict[str, Any] = {}
    else:
        bctx = f"{rel_path}/binding"
        binding = {
            "board_ref": _req_attr(bnode, "board_ref", bctx, errors, pattern=_core.KEBAB_RE),
            "revision": _req_attr(bnode, "revision", bctx, errors),
            "image_ref": _req_attr(bnode, "image_ref", bctx, errors, pattern=_core.KEBAB_RE),
            "connector_ref": _req_attr(bnode, "connector_ref", bctx, errors, pattern=_core.KEBAB_RE),
            "peripheral_ref": _opt_attr(bnode, "peripheral_ref", bctx, errors, pattern=_core.KEBAB_RE),
            "stack_ref": _opt_attr(bnode, "stack_ref", bctx, errors, pattern=_core.KEBAB_RE),
        }

    obs_node = root.find("observed_external_result")
    observed_text, physical_io_confirmed = "", False
    if obs_node is None or obs_node.text is None or not obs_node.text.strip():
        errors.append(f"{rel_path}: missing required <observed_external_result>")
    else:
        observed_text = obs_node.text.strip()
        physical_io_confirmed = _core.parse_bool(
            obs_node.attrib.get("physical_io_confirmed"),
            "physical_io_confirmed",
            f"{rel_path}/observed_external_result",
            errors,
        )

    rec_at = root.findtext("recorded_at")
    rec_by = root.findtext("recorded_by")
    rec.update(
        {
            "binding": binding,
            "operating_conditions": _req_text(root, "operating_conditions", rel_path, errors),
            "verification_transaction": _parse_verification_transaction(root, rel_path, errors),
            "observed_external_result": {"text": observed_text, "physical_io_confirmed": physical_io_confirmed},
            "recorded_at": rec_at.strip() if rec_at else None,
            "recorded_by": rec_by.strip() if rec_by else None,
        }
    )
    return rec, errors


# ---------------------------------------------------------------------------
# Archive loading & cross-reference validation
# ---------------------------------------------------------------------------


def _iter_soc_strings(obj: Any) -> List[str]:
    out: List[str] = []
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, list):
        for x in obj:
            out.extend(_iter_soc_strings(x))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("_file", "_sha256", "id"):
                continue
            out.extend(_iter_soc_strings(v))
    return out


def _validate_soc_and_board_refs(
    socs: Dict[str, Dict[str, Any]],
    boards: Dict[str, Dict[str, Any]],
    soc_ctrl_ids: Dict[str, Set[str]],
    errors: List[str],
) -> None:
    import _dt_graph

    board_leak_patterns: List[Tuple[str, re.Pattern]] = []
    for bid, board in boards.items():
        board_leak_patterns.append(
            (bid, re.compile(rf"(?<![a-z0-9-]){re.escape(bid.lower())}(?![a-z0-9-])"))
        )
        cname = board.get("identity", {}).get("commercial_name", "").strip()
        if cname:
            board_leak_patterns.append((cname, re.compile(re.escape(cname.lower()))))

    for sid, soc in socs.items():
        valid_ctrls = soc_ctrl_ids[sid]
        for pad in soc["pads"]:
            for alt in pad.get("alts", []):
                cref = alt.get("controller_ref")
                if cref and cref not in valid_ctrls:
                    errors.append(
                        f"{soc['_file']}: pad '{pad['name']}' alt '{alt['fn']}' references unknown controller '{cref}'"
                    )
        for pl in soc.get("pipelines", []):
            hcref = pl.get("head_controller_ref")
            if hcref and hcref not in valid_ctrls:
                errors.append(
                    f"{soc['_file']}: pipeline '{pl['id']}' references unknown head_controller_ref '{hcref}'"
                )
        if board_leak_patterns:
            soc_strings = _iter_soc_strings(soc)
            for s in soc_strings:
                low = s.lower()
                for leak_label, pat in board_leak_patterns:
                    if pat.search(low):
                        errors.append(
                            f"{soc['_file']}: SoC purity violation (archived board leak '{leak_label}' in '{s}')"
                        )
                        break

    for bid, board in boards.items():
        ctx = board["_file"]
        soc_ref = board["identity"].get("soc_ref", "")
        soc_known = soc_ref in socs
        if not soc_known:
            errors.append(f"{ctx}: board references unknown soc_ref '{soc_ref}'")
            valid_ctrls: Set[str] = set()
        else:
            valid_ctrls = soc_ctrl_ids[soc_ref]

        for nat in board["identity"].get("not_applicable_to", []):
            if nat.get("board") == bid:
                errors.append(f"{ctx}: <not_applicable_to> cannot list self board '{bid}'")

        _dt_graph.validate_board_resource_graph(board, valid_ctrls, soc_known, errors)
        resources = _dt_graph.collect_board_resources(board)
        for rail in board.get("power_rails", []):
            pmic = rail.get("pmic_ref")
            if pmic and pmic not in resources:
                errors.append(f"{ctx}: power_rail '{rail['id']}' pmic_ref '{pmic}' references unknown board resource")


def _validate_pins_refs(
    boards: Dict[str, Dict[str, Any]],
    socs: Dict[str, Dict[str, Any]],
    soc_ctrl_ids: Dict[str, Set[str]],
    pins_by_board_rev: Dict[Tuple[str, str], Dict[str, Any]],
    errors: List[str],
) -> None:
    import _dt_graph

    soc_pipeline_ids = {
        sid: {p["id"] for p in s.get("pipelines", [])} for sid, s in socs.items()
    }
    board_conn_ids: Dict[str, Set[str]] = {}
    for (bref, _rev), prec in pins_by_board_rev.items():
        board_conn_ids.setdefault(bref, set()).update(c["id"] for c in prec["connectors"])

    for bid, board in boards.items():
        all_conns = board_conn_ids.get(bid, set())
        for alloc in board.get("slot_allocations", []):
            ocref = alloc.get("owner_connector_ref")
            if ocref and all_conns and ocref not in all_conns:
                errors.append(
                    f"{board['_file']}: slot_allocation ({alloc['pool']}:{alloc['slot']}) references unknown connector '{ocref}'"
                )

    for (bref, _rev), prec in pins_by_board_rev.items():
        ctx = prec["_file"]
        soc_known = False
        board_resources: Dict[str, Dict[str, Any]] = {}
        board_rail_ids: Set[str] = set()
        board_clock_ids: Set[str] = set()
        if bref not in boards:
            errors.append(f"{ctx}: pins references unknown board_ref '{bref}'")
            valid_ctrls: Set[str] = set()
            valid_pipelines: Set[str] = set()
        else:
            bobj = boards[bref]
            soc_ref = bobj["identity"].get("soc_ref", "")
            soc_known = soc_ref in socs
            valid_ctrls = soc_ctrl_ids.get(soc_ref, set())
            valid_pipelines = soc_pipeline_ids.get(soc_ref, set())
            board_resources = _dt_graph.collect_board_resources(bobj)
            board_rail_ids = {r["id"] for r in bobj.get("power_rails", []) if r.get("id")}
            board_clock_ids = {c["id"] for c in bobj.get("board_clocks", []) if c.get("id")}

        def _check_ctrl(cref: Optional[str], where: str) -> None:
            if cref and soc_known and cref not in valid_ctrls:
                errors.append(f"{ctx}: {where} references unknown controller '{cref}'")

        def _check_pipelines(pids: List[str], where: str) -> None:
            for pid in pids:
                if soc_known and pid not in valid_pipelines:
                    errors.append(f"{ctx}: {where} references unknown pipeline '{pid}'")

        def _check_clock(cid_ref: Optional[str], where: str) -> None:
            if cid_ref and bref in boards and cid_ref not in board_clock_ids and cid_ref not in board_resources:
                errors.append(f"{ctx}: {where} references unknown clock_ref '{cid_ref}'")

        conn_ids = {c["id"] for c in prec["connectors"]}
        cg_ids = {cg["id"] for cg in prec["conflict_groups"]}

        for cg in prec["conflict_groups"]:
            for m in cg["members"]:
                if m["connector_ref"] not in conn_ids:
                    errors.append(f"{ctx}: conflict_group '{cg['id']}' references unknown connector '{m['connector_ref']}'")
        for d in prec["dt_discrepancies"]:
            if d.get("connector_ref") and d["connector_ref"] not in conn_ids:
                errors.append(f"{ctx}: dt_discrepancy '{d['id']}' references unknown connector '{d['connector_ref']}'")

        for conn in prec["connectors"]:
            cid = conn["id"]
            if bref in boards:
                for pr_id in conn.get("prerequisite_refs", []):
                    if pr_id not in board_resources:
                        errors.append(f"{ctx}: connector '{cid}' prerequisite_refs references unknown resource '{pr_id}'")
                for prail in conn.get("power_rails", []):
                    rref = prail.get("rail_ref")
                    if rref and rref not in board_rail_ids:
                        errors.append(f"{ctx}: connector '{cid}' rail '{prail['name']}' references unknown board power_rail '{rref}'")
                for ac in conn.get("active_path_constraints", []):
                    for bref_id in ac.get("board_resource_ref", []):
                        if bref_id not in board_resources:
                            errors.append(
                                f"{ctx}: connector '{cid}' constraint '{ac['id']}' board_resource_ref references unknown resource '{bref_id}'"
                            )

            ac_ids = {ac["id"] for ac in conn.get("active_path_constraints", [])}
            for pin in conn.get("header_pins", []):
                _check_ctrl(pin.get("controller_ref"), f"connector '{cid}' pin {pin['number']}")
                for alt in pin.get("iomux_alts", []):
                    _check_ctrl(alt.get("controller_ref"), f"connector '{cid}' pin {pin['number']} alt '{alt['fn']}'")
                if pin.get("conflict_group_ref") and pin["conflict_group_ref"] not in cg_ids:
                    errors.append(f"{ctx}: connector '{cid}' pin {pin['number']} references unknown conflict_group '{pin['conflict_group_ref']}'")
                if pin.get("active_path_constraint_ref") and pin["active_path_constraint_ref"] not in ac_ids:
                    errors.append(f"{ctx}: connector '{cid}' pin {pin['number']} references unknown active_path_constraint '{pin['active_path_constraint_ref']}'")
            fpc = conn.get("fpc_spec")
            if fpc:
                _check_ctrl(fpc.get("i2c_controller_ref"), f"connector '{cid}' fpc_spec")
                for sc in fpc.get("secondary_controller_refs", []):
                    _check_ctrl(sc, f"connector '{cid}' fpc_spec secondary_controller_refs")
                _check_pipelines(fpc.get("pipeline_ref", []), f"connector '{cid}' fpc_spec")
                _check_clock(fpc.get("clock_ref"), f"connector '{cid}' fpc_spec")
                for fp in fpc.get("fpc_pins", []):
                    _check_ctrl(fp.get("controller_ref"), f"connector '{cid}' fpc_spec pin {fp['number']}")
            for bus in (conn.get("slot_spec") or {}).get("buses", []):
                _check_ctrl(bus.get("controller_ref"), f"connector '{cid}' slot_spec bus")
                for sc in bus.get("secondary_controller_refs", []):
                    _check_ctrl(sc, f"connector '{cid}' slot_spec bus secondary_controller_refs")
                _check_pipelines(bus.get("pipeline_ref", []), f"connector '{cid}' slot_spec bus")
                _check_clock(bus.get("clock_ref"), f"connector '{cid}' slot_spec bus")
            if conn.get("port_spec"):
                port = conn["port_spec"]
                _check_ctrl(port.get("controller_ref"), f"connector '{cid}' port_spec")
                for sc in port.get("secondary_controller_refs", []):
                    _check_ctrl(sc, f"connector '{cid}' port_spec secondary_controller_refs")
                _check_pipelines(port.get("pipeline_ref", []), f"connector '{cid}' port_spec")
                _check_clock(port.get("clock_ref"), f"connector '{cid}' port_spec")


def _validate_periph_image_verified_refs(
    archive: Dict[str, Any],
    sha_by_ref: Dict[str, str],
    errors: List[str],
    warnings: List[str],
) -> None:
    import _dt_graph

    boards = archive["boards"]
    pins_by_board_rev = archive["pins_by_board_rev"]
    peripherals = archive["peripherals"]
    stacks = archive["stacks"]
    images = archive["images"]
    kernel_profiles = archive.get("kernel_profiles", {})

    for periph in peripherals.values():
        ctx = periph["_file"]
        sref = periph["software"].get("stack_ref")
        if sref and sref not in stacks:
            errors.append(f"{ctx}: peripheral references unknown stack_ref '{sref}'")
        for ex in periph["exclusions"]:
            eb, erev, econn = ex["board_ref"], ex.get("revision"), ex.get("connector_ref")
            if eb not in boards:
                errors.append(f"{ctx}: peripheral exclusion references unknown board_ref '{eb}'")
            elif erev:
                if (eb, erev) not in pins_by_board_rev:
                    errors.append(f"{ctx}: peripheral exclusion references unknown revision ({eb}, {erev})")
                elif econn and econn not in {c["id"] for c in pins_by_board_rev[(eb, erev)]["connectors"]}:
                    errors.append(f"{ctx}: peripheral exclusion references unknown connector '{econn}' on ({eb}, {erev})")
            elif econn:
                board_cids = {c["id"] for (pb, _), pr in pins_by_board_rev.items() if pb == eb for c in pr["connectors"]}
                if board_cids and econn not in board_cids:
                    errors.append(f"{ctx}: peripheral exclusion references unknown connector '{econn}' on board '{eb}'")

    board_req_configs: Dict[str, List[Tuple[str, str]]] = {}
    for bid, bobj in boards.items():
        reqs: List[Tuple[str, str]] = []
        for rid, res in _dt_graph.collect_board_resources(bobj).items():
            for cfg in res.get("required_configs", []):
                reqs.append((rid, cfg))
        board_req_configs[bid] = reqs

    for img in images.values():
        bref = img["board_ref"]
        if bref not in boards:
            errors.append(f"{img['_file']}: image references unknown board_ref '{bref}'")
        kpref = img.get("kernel_profile_ref")
        if kpref and kpref not in kernel_profiles:
            errors.append(f"{img['_file']}: image references unknown kernel_profile_ref '{kpref}'")
        else:
            effective_img = _core.merge_image_with_profile(img, kernel_profiles)
            eff_cfgs = effective_img.get("kernel_configs", [])
            if eff_cfgs and bref in board_req_configs:
                declared_names = {c["name"] for c in eff_cfgs}
                for rid, req_cfg in board_req_configs[bref]:
                    if req_cfg not in declared_names:
                        errors.append(
                            f"{img['_file']}: board '{bref}' resource '{rid}' requires '{req_cfg}', "
                            "which is missing from effective merged kernel_configs"
                        )

    for key in ("socs", "boards", "pins_by_board_rev", "peripherals", "stacks", "kernel_profiles", "images"):
        for rec in archive.get(key, {}).values():
            for dep in rec.get("depends_on", []):
                if dep["ref"] not in sha_by_ref:
                    errors.append(f"{rec['_file']}: depends_on references unknown ref '{dep['ref']}'")

    for vrec in archive["verified"].values():
        ctx = vrec["_file"]
        b = vrec["binding"]
        bref, rev, iref, cref = b.get("board_ref", ""), b.get("revision", ""), b.get("image_ref", ""), b.get("connector_ref", "")
        pref, sref = b.get("peripheral_ref"), b.get("stack_ref")

        if bref not in boards:
            errors.append(f"{ctx}: verified binding references unknown board_ref '{bref}'")
        if (bref, rev) not in pins_by_board_rev:
            errors.append(f"{ctx}: verified binding references unknown pins ({bref}, {rev})")
        elif cref not in {c["id"] for c in pins_by_board_rev[(bref, rev)]["connectors"]}:
            errors.append(f"{ctx}: verified binding references unknown connector_ref '{cref}'")
        if iref not in images:
            errors.append(f"{ctx}: verified binding references unknown image_ref '{iref}'")
        elif bref in boards and images[iref]["board_ref"] != bref:
            errors.append(f"{ctx}: verified binding image_ref '{iref}' belongs to board '{images[iref]['board_ref']}', not '{bref}'")
        if pref and pref not in peripherals:
            errors.append(f"{ctx}: verified binding references unknown peripheral_ref '{pref}'")
        if sref and sref not in stacks:
            errors.append(f"{ctx}: verified binding references unknown stack_ref '{sref}'")

        # Transitive kernel_profile dependency check
        if iref in images and images[iref].get("kernel_profile_ref"):
            kpref = images[iref]["kernel_profile_ref"]
            valid_profile_refs = {kpref}
            if kpref in kernel_profiles:
                valid_profile_refs.add(kernel_profiles[kpref]["_file"])
            dep_refs = {d["ref"] for d in vrec["depends_on"]}
            if not (dep_refs & valid_profile_refs):
                errors.append(
                    f"{ctx}: verified record bound to image '{iref}' (kernel_profile_ref='{kpref}') "
                    f"must include '{kpref}' in <depends_on>"
                )

        stale_deps: List[Dict[str, str]] = []
        for dep in vrec["depends_on"]:
            actual_sha = sha_by_ref.get(dep["ref"])
            if actual_sha is None:
                errors.append(f"{ctx}: depends_on references unknown ref '{dep['ref']}'")
            elif actual_sha != dep["sha256"]:
                stale_deps.append({"ref": dep["ref"], "expected_sha256": dep["sha256"], "actual_sha256": actual_sha})
                warnings.append(f"{ctx}: upstream digest mismatch for '{dep['ref']}' -> derived state stale_needs_retest")

        if stale_deps:
            vrec["derived_state"] = "stale_needs_retest"
        elif vrec["observed_external_result"]["physical_io_confirmed"]:
            vrec["derived_state"] = "validated"
        else:
            vrec["derived_state"] = "documented"
        vrec["stale_deps"] = stale_deps


def load_archive(skill_dir: Path) -> Tuple[Dict[str, Any], List[str], List[str]]:
    """Load all XML data files under assets/data/, validate schemas, cross-refs, and digests."""
    data_dir = skill_dir / "assets" / "data"
    errors: List[str] = []
    warnings: List[str] = []

    socs: Dict[str, Dict[str, Any]] = {}
    boards: Dict[str, Dict[str, Any]] = {}
    pins_by_board_rev: Dict[Tuple[str, str], Dict[str, Any]] = {}
    peripherals: Dict[str, Dict[str, Any]] = {}
    stacks: Dict[str, Dict[str, Any]] = {}
    kernel_profiles: Dict[str, Dict[str, Any]] = {}
    images: Dict[str, Dict[str, Any]] = {}
    verified: Dict[str, Dict[str, Any]] = {}
    sha_by_ref: Dict[str, str] = {}

    def _load_group(
        glob_root: Path,
        pattern: str,
        parser: Callable[[Path, str], Tuple[Optional[Dict[str, Any]], List[str]]],
        store: Dict[str, Dict[str, Any]],
        label: str,
    ) -> None:
        if not glob_root.is_dir():
            return
        for p in sorted(glob_root.glob(pattern)):
            rel = p.relative_to(data_dir).as_posix()
            rec, errs = parser(p, rel)
            errors.extend(errs)
            if rec is None:
                continue
            rid = rec["id"]
            if rid in store:
                errors.append(f"{rel}: duplicate {label} id '{rid}'")
            store[rid] = rec
            sha_by_ref[rid] = rec["_sha256"]
            sha_by_ref[rel] = rec["_sha256"]

    if data_dir.is_dir():
        _load_group(data_dir / "socs", "*.xml", parse_and_validate_soc, socs, "soc")
        _load_group(data_dir / "boards", "*/*/board.xml", parse_and_validate_board, boards, "board")

        boards_root = data_dir / "boards"
        if boards_root.is_dir():
            seen_pins_ids: Set[str] = set()
            for p in sorted(boards_root.glob("*/*/revisions/*/pins.xml")):
                rel = p.relative_to(data_dir).as_posix()
                rec, errs = parse_and_validate_pins(p, rel)
                errors.extend(errs)
                if rec is None:
                    continue
                key = (rec["board_ref"], rec["revision"])
                if key in pins_by_board_rev:
                    errors.append(f"{rel}: duplicate pins archive for board='{key[0]}' revision='{key[1]}'")
                if rec["id"] in seen_pins_ids:
                    errors.append(f"{rel}: duplicate pins id '{rec['id']}'")
                seen_pins_ids.add(rec["id"])
                pins_by_board_rev[key] = rec
                sha_by_ref[rec["id"]] = rec["_sha256"]
                sha_by_ref[rel] = rec["_sha256"]

        _load_group(data_dir / "peripherals", "*.xml", parse_and_validate_peripheral, peripherals, "peripheral")
        _load_group(data_dir / "stacks", "*.xml", parse_and_validate_stack, stacks, "stack")
        _load_group(data_dir / "kernel_profiles", "*.xml", parse_and_validate_kernel_profile, kernel_profiles, "kernel_profile")
        _load_group(data_dir / "images", "*.xml", parse_and_validate_image, images, "image")
        _load_group(data_dir / "verified", "*.xml", parse_and_validate_verified, verified, "verified")

    archive: Dict[str, Any] = {
        "socs": socs,
        "boards": boards,
        "pins_by_board_rev": pins_by_board_rev,
        "peripherals": peripherals,
        "stacks": stacks,
        "kernel_profiles": kernel_profiles,
        "images": images,
        "verified": verified,
    }
    soc_ctrl_ids = {sid: {c["id"] for c in s["controllers"]} for sid, s in socs.items()}
    _validate_soc_and_board_refs(socs, boards, soc_ctrl_ids, errors)
    _validate_pins_refs(boards, socs, soc_ctrl_ids, pins_by_board_rev, errors)
    _validate_periph_image_verified_refs(archive, sha_by_ref, errors, warnings)
    return archive, errors, warnings
