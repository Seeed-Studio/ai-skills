"""Shared pure-stdlib core for seeed-rk-peripherals maintain.py and cli.py.

Python 3.9+ standard library only (zero third-party imports).
"""

from __future__ import annotations

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

SCHEMA_VERSION = "1.0.0"

REQUIRED_SCHEMA_FILES = (
    "common-types.xsd",
    "soc.xsd",
    "board.xsd",
    "pins.xsd",
    "peripheral-and-stack.xsd",
    "image-and-verified.xsd",
    "probe-snapshot.schema.json",
    "topic-frontmatter.schema.json",
)

CATALOG_TOP_LEVEL_FIELDS = (
    "schema_version",
    "generated_by",
    "socs",
    "boards",
    "connectors_index",
    "peripherals",
    "stacks",
    "support_matrix",
)

VALID_INTERFACES: Tuple[str, ...] = (
    "gpio",
    "pwm",
    "adc",
    "i2c",
    "spi",
    "uart",
    "can",
    "i2s",
    "audio",
    "mipi_csi",
    "mipi_dsi",
    "hdmi",
    "dp",
    "pcie",
    "usb",
    "sdio",
    "ethernet",
    "storage",
    "rtc",
    "led",
    "key",
    "fan",
)
VALID_INTERFACES_SET = frozenset(VALID_INTERFACES)

VALID_SUPPORT_STATES = frozenset(
    ("validated", "documented", "excluded", "unverified", "stale_needs_retest")
)
VALID_SOURCE_KINDS = frozenset(
    (
        "schematic",
        "datasheet",
        "armbian_source",
        "device_tree",
        "vendor_doc",
        "board_observation",
        "other",
    )
)
VALID_CONNECTOR_CLASSES = frozenset(
    ("pin_header", "fpc_ribbon", "expansion_slot", "standard_port")
)
VALID_PIN_DEFAULT_STATES = frozenset(("connected", "nc_by_default", "power", "gnd"))
VALID_ENDPOINT_KINDS = frozenset(
    ("soc_pad", "io_expander", "power", "gnd", "nc", "other")
)
VALID_CONFLICT_SEVERITIES = frozenset(("hard", "warning"))
VALID_DISCREPANCY_STATUSES = frozenset(
    ("disabled_by_default", "occupied_by_kernel", "mismatch")
)
VALID_HW_ID_METHODS = frozenset(("none", "saradc", "gpio_strap"))
VALID_WATCHDOG_TOPOLOGIES = frozenset(("soc_internal", "external_i2c_pcf8563t"))
VALID_CONTROL_KINDS = frozenset(("led", "key", "dip_switch", "fan", "other"))
VALID_STACK_KINDS = frozenset(
    (
        "c_library",
        "python_sdk",
        "cli_tool",
        "kernel_subsystem",
        "gstreamer_plugin",
        "other",
    )
)
VALID_PROBE_STATES = frozenset(
    ("observed", "not_present", "permission_denied", "tool_missing", "unknown")
)
VALID_ENTRY_MATERIALS = frozenset(("source_tree", "image_artifact", "live_device"))
VALID_SKILLS = frozenset(("seeed-rk-peripherals", "seeed-rk-system"))

KEBAB_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
BOOT_SOC_RE = re.compile(r"^rk[0-9a-z]+$")
VOLTAGE_NUM_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*[vV]")


def xml_c14n_sha256(xml_bytes: bytes) -> str:
    """Compute SHA-256 of W3C C14N canonical XML with strip_text=True."""
    text = xml_bytes.decode("utf-8")
    canonical = ET.canonicalize(xml_data=text, strip_text=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def parse_bool(value: Optional[str], field_name: str, ctx: str, errors: List[str]) -> bool:
    if value is None:
        errors.append(f"{ctx}: missing required boolean attribute '{field_name}'")
        return False
    low = value.strip().lower()
    if low in ("true", "1"):
        return True
    if low in ("false", "0"):
        return False
    errors.append(f"{ctx}: invalid boolean '{value}' for '{field_name}'")
    return False


def parse_opt_int(
    value: Optional[str], field_name: str, ctx: str, errors: List[str]
) -> Optional[int]:
    if value is None or value.strip() == "":
        return None
    try:
        return int(value.strip())
    except ValueError:
        errors.append(f"{ctx}: invalid integer '{value}' for '{field_name}'")
        return None


def parse_voltage_values(voltage_str: Optional[str]) -> List[float]:
    """Extract numeric voltage levels (e.g. '3.3V' -> [3.3], '1.8V_3.3V' -> [1.8, 3.3])."""
    if not voltage_str:
        return []
    return [float(m.group(1)) for m in VOLTAGE_NUM_RE.finditer(voltage_str)]


def _req_attr(
    elem: ET.Element,
    name: str,
    ctx: str,
    errors: List[str],
    pattern: Optional[re.Pattern] = None,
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
    pattern: Optional[re.Pattern] = None,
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


def _req_text(
    parent: ET.Element,
    tag: str,
    ctx: str,
    errors: List[str],
    pattern: Optional[re.Pattern] = None,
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


def _parse_string_list(parent: ET.Element, tag: str, required: bool, ctx: str, errors: List[str]) -> List[str]:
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


def _parse_sources(root: ET.Element, ctx: str, errors: List[str]) -> List[Dict[str, Any]]:
    node = root.find("sources")
    if node is None:
        errors.append(f"{ctx}: missing required <sources> element")
        return []
    sources: List[Dict[str, Any]] = []
    for idx, src in enumerate(node.findall("source")):
        sctx = f"{ctx}/sources/source[{idx}]"
        kind = _req_attr(src, "kind", sctx, errors, allowed=VALID_SOURCE_KINDS)
        path_or_url = _req_attr(src, "path_or_url", sctx, errors)
        locator = _req_attr(src, "locator", sctx, errors)
        entry: Dict[str, Any] = {
            "kind": kind,
            "path_or_url": path_or_url,
            "locator": locator,
        }
        note = _opt_attr(src, "note", sctx, errors)
        if note is not None:
            entry["note"] = note
        sources.append(entry)
    if not sources:
        errors.append(f"{ctx}: <sources> must contain at least one <source>")
    return sources


def _parse_scope(root: ET.Element, ctx: str, errors: List[str]) -> Dict[str, Any]:
    node = root.find("scope")
    if node is None:
        return {}
    scope: Dict[str, Any] = {}
    for key in ("soc", "board", "image"):
        val = _opt_attr(node, key, f"{ctx}/scope", errors, pattern=KEBAB_RE)
        if val is not None:
            scope[key] = val
    for key in ("revision", "branch", "note"):
        val = _opt_attr(node, key, f"{ctx}/scope", errors)
        if val is not None:
            scope[key] = val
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
        ref = _req_attr(dep, "ref", dctx, errors)
        sha = _req_attr(dep, "sha256", dctx, errors, pattern=SHA256_RE)
        entry: Dict[str, str] = {"ref": ref, "sha256": sha}
        kind = _opt_attr(dep, "kind", dctx, errors)
        if kind is not None:
            entry["kind"] = kind
        deps.append(entry)
    if required and not deps:
        errors.append(f"{ctx}: <depends_on> must contain at least one <dep>")
    return deps


def _parse_verification_transaction(
    root: ET.Element, ctx: str, errors: List[str]
) -> Dict[str, str]:
    vt = root.find("verification_transaction")
    if vt is None:
        errors.append(f"{ctx}: missing required <verification_transaction>")
        return {
            "stimulus": "",
            "command_or_entry": "",
            "expected_external_observation": "",
        }
    vctx = f"{ctx}/verification_transaction"
    return {
        "stimulus": _req_text(vt, "stimulus", vctx, errors),
        "command_or_entry": _req_text(vt, "command_or_entry", vctx, errors),
        "expected_external_observation": _req_text(
            vt, "expected_external_observation", vctx, errors
        ),
    }


def _load_xml_root(path: Path, expected_tags: Tuple[str, ...]) -> Tuple[Optional[ET.Element], bytes, List[str]]:
    errors: List[str] = []
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return None, b"", [f"{path}: unable to read file ({exc})"]
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        return None, raw, [f"{path}: XML parse error ({exc})"]
    if root.tag not in expected_tags:
        errors.append(f"{path}: unexpected root tag <{root.tag}>, expected one of {expected_tags}")
        return None, raw, errors
    return root, raw, errors


def parse_and_validate_soc(path: Path, rel_path: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    root, raw, errors = _load_xml_root(path, ("soc",))
    if root is None:
        return None, errors
    ctx = rel_path
    soc_id = _req_attr(root, "id", ctx, errors, pattern=KEBAB_RE)
    schema_version = _req_attr(root, "schema_version", ctx, errors)
    name = _req_text(root, "name", ctx, errors)
    sources = _parse_sources(root, ctx, errors)
    scope = _parse_scope(root, ctx, errors)
    depends_on = _parse_depends_on(root, False, ctx, errors)

    controllers: List[Dict[str, Any]] = []
    ctrl_node = root.find("controllers")
    if ctrl_node is None:
        errors.append(f"{ctx}: missing required <controllers>")
    else:
        seen_cids: Set[str] = set()
        for idx, c in enumerate(ctrl_node.findall("controller")):
            cctx = f"{ctx}/controllers/controller[{idx}]"
            cid = _req_attr(c, "id", cctx, errors, pattern=KEBAB_RE)
            if cid and cid in seen_cids:
                errors.append(f"{cctx}: duplicate controller id '{cid}'")
            seen_cids.add(cid)
            ctype = _req_attr(c, "type", cctx, errors, allowed=VALID_INTERFACES_SET)
            mmio = _req_attr(c, "mmio", cctx, errors)
            entry: Dict[str, Any] = {"id": cid, "type": ctype, "mmio": mmio}
            for opt in ("compatible", "bus_hint", "max_freq_hz", "dma", "irq", "notes"):
                v = _opt_attr(c, opt, cctx, errors)
                if v is not None:
                    entry[opt] = v
            controllers.append(entry)

    pads: List[Dict[str, Any]] = []
    pads_node = root.find("pads")
    if pads_node is None:
        errors.append(f"{ctx}: missing required <pads>")
    else:
        for idx, p in enumerate(pads_node.findall("pad")):
            pctx = f"{ctx}/pads/pad[{idx}]"
            pname = _req_attr(p, "name", pctx, errors)
            pdomain = _req_attr(p, "power_domain", pctx, errors)
            alts: List[Dict[str, Any]] = []
            for aidx, alt in enumerate(p.findall("alt")):
                actx = f"{pctx}/alt[{aidx}]"
                fn = _req_attr(alt, "fn", actx, errors)
                aentry: Dict[str, Any] = {"fn": fn}
                cref = _opt_attr(alt, "controller_ref", actx, errors, pattern=KEBAB_RE)
                if cref is not None:
                    aentry["controller_ref"] = cref
                iface = _opt_attr(alt, "interface", actx, errors, allowed=VALID_INTERFACES_SET)
                if iface is not None:
                    aentry["interface"] = iface
                sig = _opt_attr(alt, "signal", actx, errors)
                if sig is not None:
                    aentry["signal"] = sig
                alts.append(aentry)
            pentry: Dict[str, Any] = {
                "name": pname,
                "power_domain": pdomain,
                "alts": alts,
            }
            for opt in ("default_fn", "notes"):
                v = _opt_attr(p, opt, pctx, errors)
                if v is not None:
                    pentry[opt] = v
            pads.append(pentry)

    boot_and_wdt: Optional[Dict[str, Any]] = None
    bw = root.find("boot_and_wdt")
    if bw is not None:
        bctx = f"{ctx}/boot_and_wdt"
        boot_and_wdt = {
            "boot_soc": _req_attr(bw, "boot_soc", bctx, errors, pattern=BOOT_SOC_RE),
        }
        for opt in ("internal_watchdog", "spl_loader", "notes"):
            v = _opt_attr(bw, opt, bctx, errors)
            if v is not None:
                boot_and_wdt[opt] = v

    record = {
        "id": soc_id,
        "schema_version": schema_version,
        "name": name,
        "sources": sources,
        "scope": scope,
        "depends_on": depends_on,
        "controllers": controllers,
        "pads": pads,
        "boot_and_wdt": boot_and_wdt,
        "_file": rel_path,
        "_sha256": xml_c14n_sha256(raw),
    }
    return record, errors


def parse_and_validate_board(path: Path, rel_path: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    root, raw, errors = _load_xml_root(path, ("board",))
    if root is None:
        return None, errors
    ctx = rel_path
    board_id = _req_attr(root, "id", ctx, errors, pattern=KEBAB_RE)
    schema_version = _req_attr(root, "schema_version", ctx, errors)
    sources = _parse_sources(root, ctx, errors)
    scope = _parse_scope(root, ctx, errors)
    depends_on = _parse_depends_on(root, False, ctx, errors)

    ident_node = root.find("identity")
    identity: Dict[str, Any] = {}
    if ident_node is None:
        errors.append(f"{ctx}: missing required <identity>")
    else:
        ictx = f"{ctx}/identity"
        commercial_name = _req_text(ident_node, "commercial_name", ictx, errors)
        vendor = _req_text(ident_node, "vendor", ictx, errors, pattern=KEBAB_RE)
        soc_ref = _req_text(ident_node, "soc_ref", ictx, errors, pattern=KEBAB_RE)
        aliases: List[str] = []
        al_node = ident_node.find("aliases")
        if al_node is not None:
            for a in al_node.findall("alias"):
                if a.text and a.text.strip():
                    aliases.append(a.text.strip())
        nat_node = ident_node.find("not_applicable_to")
        not_applicable_to: List[Dict[str, Any]] = []
        if nat_node is None:
            errors.append(f"{ictx}: missing required <not_applicable_to> (INV-5)")
        else:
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
                errors.append(f"{ictx}/not_applicable_to: must list at least one sibling board (INV-5)")
        identity = {
            "commercial_name": commercial_name,
            "vendor": vendor,
            "soc_ref": soc_ref,
            "aliases": aliases,
            "not_applicable_to": not_applicable_to,
        }

    onboard_occupied: List[Dict[str, Any]] = []
    occ_node = root.find("onboard_occupied")
    if occ_node is None:
        errors.append(f"{ctx}: missing required <onboard_occupied>")
    else:
        for idx, item in enumerate(occ_node.findall("item")):
            octx = f"{ctx}/onboard_occupied/item[{idx}]"
            entry: Dict[str, Any] = {
                "id": _req_attr(item, "id", octx, errors, pattern=KEBAB_RE),
                "interface": _req_attr(item, "interface", octx, errors, allowed=VALID_INTERFACES_SET),
                "device": _req_attr(item, "device", octx, errors),
                "reason": _req_attr(item, "reason", octx, errors),
            }
            cref = _opt_attr(item, "controller_ref", octx, errors, pattern=KEBAB_RE)
            if cref is not None:
                entry["controller_ref"] = cref
            addr = _opt_attr(item, "address", octx, errors)
            if addr is not None:
                entry["address"] = addr
            onboard_occupied.append(entry)

    onboard_controls: List[Dict[str, Any]] = []
    ctrl_node = root.find("onboard_controls")
    if ctrl_node is None:
        errors.append(f"{ctx}: missing required <onboard_controls>")
    else:
        for idx, c in enumerate(ctrl_node.findall("control")):
            cctx = f"{ctx}/onboard_controls/control[{idx}]"
            entry = {
                "id": _req_attr(c, "id", cctx, errors, pattern=KEBAB_RE),
                "kind": _req_attr(c, "kind", cctx, errors, allowed=VALID_CONTROL_KINDS),
                "label": _req_attr(c, "label", cctx, errors),
            }
            cref = _opt_attr(c, "controller_ref", cctx, errors, pattern=KEBAB_RE)
            if cref is not None:
                entry["controller_ref"] = cref
            for opt in ("gpio_or_node", "active_state", "notes"):
                v = _opt_attr(c, opt, cctx, errors)
                if v is not None:
                    entry[opt] = v
            onboard_controls.append(entry)

    system_traits: Dict[str, Any] = {}
    st_node = root.find("system_traits")
    if st_node is None:
        errors.append(f"{ctx}: missing required <system_traits>")
    else:
        sctx = f"{ctx}/system_traits"
        boot_soc = _req_text(st_node, "boot_soc", sctx, errors, pattern=BOOT_SOC_RE)
        boardfamily = _req_text(st_node, "boardfamily", sctx, errors)

        eeprom_node = st_node.find("identity_eeprom")
        if eeprom_node is None:
            errors.append(f"{sctx}: missing required <identity_eeprom>")
            identity_eeprom: Dict[str, Any] = {
                "present": False,
                "i2c_controller": None,
                "bus_hint": None,
                "address": None,
                "magic_hex": None,
                "board_code": None,
            }
        else:
            ectx = f"{sctx}/identity_eeprom"
            identity_eeprom = {
                "present": parse_bool(eeprom_node.attrib.get("present"), "present", ectx, errors),
                "i2c_controller": _opt_attr(eeprom_node, "i2c_controller", ectx, errors),
                "bus_hint": parse_opt_int(eeprom_node.attrib.get("bus_hint"), "bus_hint", ectx, errors),
                "address": _opt_attr(eeprom_node, "address", ectx, errors),
                "magic_hex": _opt_attr(eeprom_node, "magic_hex", ectx, errors),
                "board_code": _opt_attr(eeprom_node, "board_code", ectx, errors),
            }

        hwid_node = st_node.find("hw_id")
        if hwid_node is None:
            errors.append(f"{sctx}: missing required <hw_id>")
            hw_id: Dict[str, Any] = {"method": "none", "channel_or_gpios": None}
        else:
            hctx = f"{sctx}/hw_id"
            hw_id = {
                "method": _req_attr(hwid_node, "method", hctx, errors, allowed=VALID_HW_ID_METHODS),
                "channel_or_gpios": _opt_attr(hwid_node, "channel_or_gpios", hctx, errors),
            }

        bmt_node = st_node.find("boot_media_topology")
        if bmt_node is None:
            errors.append(f"{sctx}: missing required <boot_media_topology>")
            boot_media_topology: Dict[str, Any] = {
                "spi_nor_present": False,
                "uboot_env_location": "",
                "boot_order_vendor": [],
                "boot_order_edge": [],
                "storage_controllers": [],
            }
        else:
            bctx = f"{sctx}/boot_media_topology"
            boot_media_topology = {
                "spi_nor_present": parse_bool(
                    bmt_node.attrib.get("spi_nor_present"), "spi_nor_present", bctx, errors
                ),
                "uboot_env_location": _req_attr(bmt_node, "uboot_env_location", bctx, errors),
                "boot_order_vendor": _parse_string_list(bmt_node, "boot_order_vendor", True, bctx, errors),
                "boot_order_edge": _parse_string_list(bmt_node, "boot_order_edge", True, bctx, errors),
                "storage_controllers": _parse_string_list(bmt_node, "storage_controllers", True, bctx, errors),
            }

        dtb_node = st_node.find("dtb_and_overlays")
        if dtb_node is None:
            errors.append(f"{sctx}: missing required <dtb_and_overlays>")
            dtb_and_overlays: Dict[str, Any] = {
                "vendor_fdt": "",
                "edge_fdt": "",
                "overlay_prefix": "",
                "default_overlays_vendor": [],
            }
        else:
            dctx = f"{sctx}/dtb_and_overlays"
            dtb_and_overlays = {
                "vendor_fdt": _req_attr(dtb_node, "vendor_fdt", dctx, errors),
                "edge_fdt": _req_attr(dtb_node, "edge_fdt", dctx, errors),
                "overlay_prefix": _req_attr(dtb_node, "overlay_prefix", dctx, errors),
                "default_overlays_vendor": _parse_string_list(
                    dtb_node, "default_overlays_vendor", True, dctx, errors
                ),
            }

        wdt_node = st_node.find("watchdog")
        if wdt_node is None:
            errors.append(f"{sctx}: missing required <watchdog>")
            watchdog: Dict[str, Any] = {
                "topology": "soc_internal",
                "reset_persists_across_reboot": False,
                "i2c_bus_and_addr": None,
                "required_systemd_knobs": [],
            }
        else:
            wctx = f"{sctx}/watchdog"
            topo = _req_attr(wdt_node, "topology", wctx, errors, allowed=VALID_WATCHDOG_TOPOLOGIES)
            i2c_ba = _opt_attr(wdt_node, "i2c_bus_and_addr", wctx, errors)
            if topo == "soc_internal" and i2c_ba is not None:
                errors.append(f"{wctx}: i2c_bus_and_addr must be omitted/null when topology is soc_internal")
            watchdog = {
                "topology": topo,
                "reset_persists_across_reboot": parse_bool(
                    wdt_node.attrib.get("reset_persists_across_reboot"),
                    "reset_persists_across_reboot",
                    wctx,
                    errors,
                ),
                "i2c_bus_and_addr": i2c_ba,
                "required_systemd_knobs": _parse_string_list(
                    wdt_node, "required_systemd_knobs", True, wctx, errors
                ),
            }

        ps_node = st_node.find("power_and_suspend")
        if ps_node is None:
            errors.append(f"{sctx}: missing required <power_and_suspend>")
            power_and_suspend: Dict[str, Any] = {
                "default_allow_suspend": False,
                "switched_peripheral_rails": [],
            }
        else:
            pctx = f"{sctx}/power_and_suspend"
            power_and_suspend = {
                "default_allow_suspend": parse_bool(
                    ps_node.attrib.get("default_allow_suspend"),
                    "default_allow_suspend",
                    pctx,
                    errors,
                ),
                "switched_peripheral_rails": _parse_string_list(
                    ps_node, "switched_peripheral_rails", True, pctx, errors
                ),
            }

        rec_node = st_node.find("recovery_controls")
        if rec_node is None:
            errors.append(f"{sctx}: missing required <recovery_controls>")
            recovery_controls: Dict[str, Any] = {
                "maskrom_trigger": "",
                "recovery_trigger": "",
                "reset_trigger": None,
            }
        else:
            rctx = f"{sctx}/recovery_controls"
            recovery_controls = {
                "maskrom_trigger": _req_attr(rec_node, "maskrom_trigger", rctx, errors),
                "recovery_trigger": _req_attr(rec_node, "recovery_trigger", rctx, errors),
                "reset_trigger": _opt_attr(rec_node, "reset_trigger", rctx, errors),
            }

        dkms_node = st_node.find("dkms_requirements")
        if dkms_node is None:
            errors.append(f"{sctx}: missing required <dkms_requirements>")
            dkms_requirements: Dict[str, Any] = {
                "install_headers_required": False,
                "packages": [],
            }
        else:
            kctx = f"{sctx}/dkms_requirements"
            dkms_requirements = {
                "install_headers_required": parse_bool(
                    dkms_node.attrib.get("install_headers_required"),
                    "install_headers_required",
                    kctx,
                    errors,
                ),
                "packages": _parse_string_list(dkms_node, "packages", True, kctx, errors),
            }

        system_traits = {
            "board_id": board_id,
            "boot_soc": boot_soc,
            "boardfamily": boardfamily,
            "identity_eeprom": identity_eeprom,
            "hw_id": hw_id,
            "boot_media_topology": boot_media_topology,
            "dtb_and_overlays": dtb_and_overlays,
            "watchdog": watchdog,
            "power_and_suspend": power_and_suspend,
            "recovery_controls": recovery_controls,
            "dkms_requirements": dkms_requirements,
        }

    record = {
        "id": board_id,
        "schema_version": schema_version,
        "sources": sources,
        "scope": scope,
        "depends_on": depends_on,
        "identity": identity,
        "onboard_occupied": onboard_occupied,
        "onboard_controls": onboard_controls,
        "system_traits": system_traits,
        "_file": rel_path,
        "_sha256": xml_c14n_sha256(raw),
    }
    return record, errors


def parse_and_validate_pins(path: Path, rel_path: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    root, raw, errors = _load_xml_root(path, ("pins",))
    if root is None:
        return None, errors
    ctx = rel_path
    pins_id = _req_attr(root, "id", ctx, errors, pattern=KEBAB_RE)
    schema_version = _req_attr(root, "schema_version", ctx, errors)
    board_ref = _req_attr(root, "board_ref", ctx, errors, pattern=KEBAB_RE)
    revision = _req_attr(root, "revision", ctx, errors)
    sources = _parse_sources(root, ctx, errors)
    scope = _parse_scope(root, ctx, errors)
    depends_on = _parse_depends_on(root, False, ctx, errors)

    connectors: List[Dict[str, Any]] = []
    conns_node = root.find("connectors")
    if conns_node is None:
        errors.append(f"{ctx}: missing required <connectors>")
    else:
        seen_conns: Set[str] = set()
        for idx, c in enumerate(conns_node.findall("connector")):
            cctx = f"{ctx}/connectors/connector[{idx}]"
            cid = _req_attr(c, "id", cctx, errors, pattern=KEBAB_RE)
            if cid and cid in seen_conns:
                errors.append(f"{cctx}: duplicate connector id '{cid}'")
            seen_conns.add(cid)
            cclass = _req_attr(c, "class", cctx, errors, allowed=VALID_CONNECTOR_CLASSES)
            label = _req_attr(c, "label", cctx, errors)

            interfaces: List[str] = []
            if_node = c.find("interfaces")
            if if_node is not None:
                for iface_el in if_node.findall("interface"):
                    val = (iface_el.text or "").strip()
                    if val not in VALID_INTERFACES_SET:
                        errors.append(f"{cctx}/interfaces: invalid interface '{val}'")
                    else:
                        interfaces.append(val)

            power_rails: List[Dict[str, Any]] = []
            pr_node = c.find("power_rails")
            if pr_node is not None:
                for ridx, r in enumerate(pr_node.findall("rail")):
                    rctx = f"{cctx}/power_rails/rail[{ridx}]"
                    rentry: Dict[str, Any] = {
                        "name": _req_attr(r, "name", rctx, errors),
                        "voltage": _req_attr(r, "voltage", rctx, errors),
                    }
                    mc = parse_opt_int(r.attrib.get("max_current_ma"), "max_current_ma", rctx, errors)
                    if mc is not None:
                        rentry["max_current_ma"] = mc
                    if "switched" in r.attrib:
                        rentry["switched"] = parse_bool(r.attrib.get("switched"), "switched", rctx, errors)
                    note = _opt_attr(r, "notes", rctx, errors)
                    if note is not None:
                        rentry["notes"] = note
                    power_rails.append(rentry)

            active_constraints: List[Dict[str, Any]] = []
            ac_node = c.find("active_path_constraints")
            if ac_node is not None:
                for aidx, a in enumerate(ac_node.findall("constraint")):
                    actx = f"{cctx}/active_path_constraints/constraint[{aidx}]"
                    aentry: Dict[str, Any] = {
                        "id": _req_attr(a, "id", actx, errors, pattern=KEBAB_RE),
                        "ic": _req_attr(a, "ic", actx, errors),
                        "type": _req_attr(a, "type", actx, errors),
                    }
                    for opt in ("voltage_side_a", "voltage_side_b", "max_freq_hz", "direction", "notes"):
                        v = _opt_attr(a, opt, actx, errors)
                        if v is not None:
                            aentry[opt] = v
                    active_constraints.append(aentry)

            conn_obj: Dict[str, Any] = {
                "id": cid,
                "class": cclass,
                "label": label,
                "interfaces": interfaces,
                "power_rails": power_rails,
                "active_path_constraints": active_constraints,
            }
            for opt in ("silkscreen", "pitch_mm", "voltage_nominal"):
                v = _opt_attr(c, opt, cctx, errors)
                if v is not None:
                    conn_obj[opt] = v
            pc = parse_opt_int(c.attrib.get("pin_count"), "pin_count", cctx, errors)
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
                    header_pins: List[Dict[str, Any]] = []
                    for pidx, p in enumerate(hp_node.findall("pin")):
                        pctx = f"{cctx}/header_pins/pin[{pidx}]"
                        pnum = parse_opt_int(p.attrib.get("number"), "number", pctx, errors)
                        if pnum is None or pnum <= 0:
                            errors.append(f"{pctx}: pin 'number' must be a positive integer")
                        pentry: Dict[str, Any] = {
                            "number": pnum or 0,
                            "name": _req_attr(p, "name", pctx, errors),
                            "default_state": _req_attr(
                                p, "default_state", pctx, errors, allowed=VALID_PIN_DEFAULT_STATES
                            ),
                            "endpoint_kind": _req_attr(
                                p, "endpoint_kind", pctx, errors, allowed=VALID_ENDPOINT_KINDS
                            ),
                            "voltage": _req_attr(p, "voltage", pctx, errors),
                        }
                        for opt in ("net", "soc_pad", "expander_ref", "expander_line", "bus_hint", "notes"):
                            v = _opt_attr(p, opt, pctx, errors)
                            if v is not None:
                                pentry[opt] = v
                        for ref_opt in ("controller_ref", "conflict_group_ref", "active_path_constraint_ref"):
                            v = _opt_attr(p, ref_opt, pctx, errors, pattern=KEBAB_RE)
                            if v is not None:
                                pentry[ref_opt] = v
                        mc = parse_opt_int(p.attrib.get("max_current_ma"), "max_current_ma", pctx, errors)
                        if mc is not None:
                            pentry["max_current_ma"] = mc
                        alts: List[Dict[str, Any]] = []
                        alts_node = p.find("iomux_alts")
                        if alts_node is not None:
                            for aidx, alt in enumerate(alts_node.findall("alt")):
                                actx = f"{pctx}/iomux_alts/alt[{aidx}]"
                                aentry = {"fn": _req_attr(alt, "fn", actx, errors)}
                                iface = _opt_attr(alt, "interface", actx, errors, allowed=VALID_INTERFACES_SET)
                                if iface is not None:
                                    aentry["interface"] = iface
                                sig = _opt_attr(alt, "signal", actx, errors)
                                if sig is not None:
                                    aentry["signal"] = sig
                                cref = _opt_attr(alt, "controller_ref", actx, errors, pattern=KEBAB_RE)
                                if cref is not None:
                                    aentry["controller_ref"] = cref
                                alts.append(aentry)
                        if alts:
                            pentry["iomux_alts"] = alts
                        header_pins.append(pentry)
                    if not header_pins:
                        errors.append(f"{cctx}/header_pins: must contain at least one <pin>")
                    conn_obj["header_pins"] = header_pins

            fpc_node = c.find("fpc_spec")
            if fpc_node is not None:
                fctx = f"{cctx}/fpc_spec"
                fpc_spec: Dict[str, Any] = {}
                for opt in ("lanes", "mclk"):
                    v = _opt_attr(fpc_node, opt, fctx, errors)
                    if v is not None:
                        fpc_spec[opt] = v
                i2c_ref = _opt_attr(fpc_node, "i2c_controller_ref", fctx, errors, pattern=KEBAB_RE)
                if i2c_ref is not None:
                    fpc_spec["i2c_controller_ref"] = i2c_ref
                fpc_pins: List[Dict[str, Any]] = []
                fp_node = fpc_node.find("fpc_pins")
                if fp_node is not None:
                    for pidx, p in enumerate(fp_node.findall("pin")):
                        pctx = f"{fctx}/fpc_pins/pin[{pidx}]"
                        pnum = parse_opt_int(p.attrib.get("number"), "number", pctx, errors)
                        if pnum is None or pnum <= 0:
                            errors.append(f"{pctx}: pin 'number' must be a positive integer")
                        pentry = {
                            "number": pnum or 0,
                            "name": _req_attr(p, "name", pctx, errors),
                        }
                        for opt in ("net", "role", "voltage", "notes"):
                            v = _opt_attr(p, opt, pctx, errors)
                            if v is not None:
                                pentry[opt] = v
                        cref = _opt_attr(p, "controller_ref", pctx, errors, pattern=KEBAB_RE)
                        if cref is not None:
                            pentry["controller_ref"] = cref
                        fpc_pins.append(pentry)
                fpc_spec["fpc_pins"] = fpc_pins
                fpc_spec["control_gpios"] = _parse_string_list(fpc_node, "control_gpios", False, fctx, errors)
                conn_obj["fpc_spec"] = fpc_spec

            slot_node = c.find("slot_spec")
            if slot_node is not None:
                sctx = f"{cctx}/slot_spec"
                slot_spec: Dict[str, Any] = {}
                if "sim_slot" in slot_node.attrib:
                    slot_spec["sim_slot"] = parse_bool(slot_node.attrib.get("sim_slot"), "sim_slot", sctx, errors)
                ff = _opt_attr(slot_node, "form_factor", sctx, errors)
                if ff is not None:
                    slot_spec["form_factor"] = ff
                buses: List[Dict[str, Any]] = []
                bnode = slot_node.find("buses")
                if bnode is not None:
                    for bidx, b in enumerate(bnode.findall("bus")):
                        bctx = f"{sctx}/buses/bus[{bidx}]"
                        bentry: Dict[str, Any] = {
                            "interface": _req_attr(b, "interface", bctx, errors, allowed=VALID_INTERFACES_SET)
                        }
                        cref = _opt_attr(b, "controller_ref", bctx, errors, pattern=KEBAB_RE)
                        if cref is not None:
                            bentry["controller_ref"] = cref
                        for opt in ("lanes", "bus_hint", "notes"):
                            v = _opt_attr(b, opt, bctx, errors)
                            if v is not None:
                                bentry[opt] = v
                        buses.append(bentry)
                slot_spec["buses"] = buses
                slot_spec["control_gpios"] = _parse_string_list(slot_node, "control_gpios", False, sctx, errors)
                switches: List[Dict[str, Any]] = []
                swnode = slot_node.find("dip_switches")
                if swnode is not None:
                    for swidx, sw in enumerate(swnode.findall("switch")):
                        swctx = f"{sctx}/dip_switches/switch[{swidx}]"
                        switches.append(
                            {
                                "ref": _req_attr(sw, "ref", swctx, errors),
                                "state": _req_attr(sw, "state", swctx, errors),
                                "effect": _req_attr(sw, "effect", swctx, errors),
                            }
                        )
                slot_spec["dip_switches"] = switches
                conn_obj["slot_spec"] = slot_spec

            port_node = c.find("port_spec")
            if port_node is not None:
                pctx = f"{cctx}/port_spec"
                port_spec: Dict[str, Any] = {}
                cref = _opt_attr(port_node, "controller_ref", pctx, errors, pattern=KEBAB_RE)
                if cref is not None:
                    port_spec["controller_ref"] = cref
                for opt in ("hub_or_phy", "shared_with", "max_capability", "notes"):
                    v = _opt_attr(port_node, opt, pctx, errors)
                    if v is not None:
                        port_spec[opt] = v
                conn_obj["port_spec"] = port_spec

            connectors.append(conn_obj)
        if not connectors:
            errors.append(f"{ctx}/connectors: must contain at least one <connector>")

    conflict_groups: List[Dict[str, Any]] = []
    cg_node = root.find("conflict_groups")
    if cg_node is not None:
        for idx, cg in enumerate(cg_node.findall("conflict_group")):
            cgctx = f"{ctx}/conflict_groups/conflict_group[{idx}]"
            members: List[Dict[str, Any]] = []
            mnode = cg.find("members")
            if mnode is None:
                errors.append(f"{cgctx}: missing required <members>")
            else:
                for midx, m in enumerate(mnode.findall("member")):
                    mctx = f"{cgctx}/members/member[{midx}]"
                    mentry: Dict[str, Any] = {
                        "connector_ref": _req_attr(m, "connector_ref", mctx, errors, pattern=KEBAB_RE)
                    }
                    for opt in ("pin", "signal"):
                        v = _opt_attr(m, opt, mctx, errors)
                        if v is not None:
                            mentry[opt] = v
                    members.append(mentry)
                if not members:
                    errors.append(f"{cgctx}/members: must contain at least one <member>")
            conflict_groups.append(
                {
                    "id": _req_attr(cg, "id", cgctx, errors, pattern=KEBAB_RE),
                    "severity": _req_attr(cg, "severity", cgctx, errors, allowed=VALID_CONFLICT_SEVERITIES),
                    "description": _req_attr(cg, "description", cgctx, errors),
                    "members": members,
                }
            )

    dt_discrepancies: List[Dict[str, Any]] = []
    dt_node = root.find("dt_discrepancies")
    if dt_node is not None:
        for idx, d in enumerate(dt_node.findall("discrepancy")):
            dctx = f"{ctx}/dt_discrepancies/discrepancy[{idx}]"
            dentry: Dict[str, Any] = {
                "id": _req_attr(d, "id", dctx, errors, pattern=KEBAB_RE),
                "branch": _req_attr(d, "branch", dctx, errors),
                "status": _req_attr(d, "status", dctx, errors, allowed=VALID_DISCREPANCY_STATUSES),
                "description": _req_attr(d, "description", dctx, errors),
            }
            cref = _opt_attr(d, "connector_ref", dctx, errors, pattern=KEBAB_RE)
            if cref is not None:
                dentry["connector_ref"] = cref
            res = _opt_attr(d, "resolution", dctx, errors)
            if res is not None:
                dentry["resolution"] = res
            dt_discrepancies.append(dentry)

    record = {
        "id": pins_id,
        "schema_version": schema_version,
        "board_ref": board_ref,
        "revision": revision,
        "sources": sources,
        "scope": scope,
        "depends_on": depends_on,
        "connectors": connectors,
        "conflict_groups": conflict_groups,
        "dt_discrepancies": dt_discrepancies,
        "_file": rel_path,
        "_sha256": xml_c14n_sha256(raw),
    }
    return record, errors


def parse_and_validate_peripheral(path: Path, rel_path: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    root, raw, errors = _load_xml_root(path, ("peripheral",))
    if root is None:
        return None, errors
    ctx = rel_path
    pid = _req_attr(root, "id", ctx, errors, pattern=KEBAB_RE)
    schema_version = _req_attr(root, "schema_version", ctx, errors)
    name = _req_text(root, "name", ctx, errors)
    model = _req_text(root, "model", ctx, errors)
    hardware_revision = _req_text(root, "hardware_revision", ctx, errors)
    sources = _parse_sources(root, ctx, errors)
    scope = _parse_scope(root, ctx, errors)
    depends_on = _parse_depends_on(root, False, ctx, errors)

    interfaces: List[str] = []
    if_node = root.find("interfaces")
    if if_node is None:
        errors.append(f"{ctx}: missing required <interfaces>")
    else:
        for el in if_node.findall("interface"):
            val = (el.text or "").strip()
            if val not in VALID_INTERFACES_SET:
                errors.append(f"{ctx}/interfaces: invalid interface '{val}'")
            else:
                interfaces.append(val)
        if not interfaces:
            errors.append(f"{ctx}/interfaces: must contain at least one <interface>")

    electrical: Dict[str, Any] = {}
    el_node = root.find("electrical")
    if el_node is None:
        errors.append(f"{ctx}: missing required <electrical>")
    else:
        ectx = f"{ctx}/electrical"
        electrical = {
            "supply_voltage": _req_attr(el_node, "supply_voltage", ectx, errors),
            "logic_voltage_nominal": _req_attr(el_node, "logic_voltage_nominal", ectx, errors),
        }
        for opt in ("logic_voltage_min", "logic_voltage_max"):
            v = _opt_attr(el_node, opt, ectx, errors)
            if v is not None:
                electrical[opt] = v
        mc = parse_opt_int(el_node.attrib.get("max_current_ma"), "max_current_ma", ectx, errors)
        if mc is not None:
            electrical["max_current_ma"] = mc

    protocol: Dict[str, Any] = {}
    pr_node = root.find("protocol")
    if pr_node is not None:
        for opt in ("default_address", "max_freq_hz", "notes"):
            v = _opt_attr(pr_node, opt, f"{ctx}/protocol", errors)
            if v is not None:
                protocol[opt] = v

    software: Dict[str, Any] = {}
    sw_node = root.find("software")
    if sw_node is not None:
        sctx = f"{ctx}/software"
        for opt in ("kernel_driver", "dt_overlay"):
            v = _opt_attr(sw_node, opt, sctx, errors)
            if v is not None:
                software[opt] = v
        sref = _opt_attr(sw_node, "stack_ref", sctx, errors, pattern=KEBAB_RE)
        if sref is not None:
            software["stack_ref"] = sref

    vt = _parse_verification_transaction(root, ctx, errors)

    exclusions: List[Dict[str, Any]] = []
    ex_node = root.find("exclusions")
    if ex_node is not None:
        for idx, ex in enumerate(ex_node.findall("exclusion")):
            exctx = f"{ctx}/exclusions/exclusion[{idx}]"
            entry: Dict[str, Any] = {
                "board_ref": _req_attr(ex, "board_ref", exctx, errors, pattern=KEBAB_RE),
                "reason": _req_attr(ex, "reason", exctx, errors),
            }
            rev = _opt_attr(ex, "revision", exctx, errors)
            if rev is not None:
                entry["revision"] = rev
            cref = _opt_attr(ex, "connector_ref", exctx, errors, pattern=KEBAB_RE)
            if cref is not None:
                entry["connector_ref"] = cref
            exclusions.append(entry)

    record = {
        "id": pid,
        "schema_version": schema_version,
        "name": name,
        "model": model,
        "hardware_revision": hardware_revision,
        "sources": sources,
        "scope": scope,
        "depends_on": depends_on,
        "interfaces": interfaces,
        "electrical": electrical,
        "protocol": protocol,
        "software": software,
        "verification_transaction": vt,
        "exclusions": exclusions,
        "_file": rel_path,
        "_sha256": xml_c14n_sha256(raw),
    }
    return record, errors


def parse_and_validate_stack(path: Path, rel_path: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    root, raw, errors = _load_xml_root(path, ("stack",))
    if root is None:
        return None, errors
    ctx = rel_path
    sid = _req_attr(root, "id", ctx, errors, pattern=KEBAB_RE)
    schema_version = _req_attr(root, "schema_version", ctx, errors)
    elem_id = _req_text(root, "id", ctx, errors, pattern=KEBAB_RE)
    if sid and elem_id and sid != elem_id:
        errors.append(f"{ctx}: @id '{sid}' does not match <id> '{elem_id}'")
    name = _req_text(root, "name", ctx, errors)
    kind = _req_text(root, "kind", ctx, errors, allowed=VALID_STACK_KINDS)
    supported_versions = _parse_string_list(root, "supported_versions", True, ctx, errors)
    apt_or_repo_packages = _parse_string_list(root, "apt_or_repo_packages", True, ctx, errors)
    build_dependencies = _parse_string_list(root, "build_dependencies", True, ctx, errors)
    compatible_branches = _parse_string_list(root, "compatible_branches", True, ctx, errors)
    entry_headers_or_cli = _parse_string_list(root, "entry_headers_or_cli", True, ctx, errors)
    sources = _parse_sources(root, ctx, errors)
    scope = _parse_scope(root, ctx, errors)
    depends_on = _parse_depends_on(root, False, ctx, errors)

    record = {
        "id": sid,
        "schema_version": schema_version,
        "name": name,
        "kind": kind,
        "supported_versions": supported_versions,
        "apt_or_repo_packages": apt_or_repo_packages,
        "build_dependencies": build_dependencies,
        "compatible_branches": compatible_branches,
        "entry_headers_or_cli": entry_headers_or_cli,
        "sources": sources,
        "scope": scope,
        "depends_on": depends_on,
        "_file": rel_path,
        "_sha256": xml_c14n_sha256(raw),
    }
    return record, errors


def parse_and_validate_image(path: Path, rel_path: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    root, raw, errors = _load_xml_root(path, ("image",))
    if root is None:
        return None, errors
    ctx = rel_path
    img_id = _req_attr(root, "id", ctx, errors, pattern=KEBAB_RE)
    schema_version = _req_attr(root, "schema_version", ctx, errors)
    board_ref = _req_attr(root, "board_ref", ctx, errors, pattern=KEBAB_RE)
    branch = _req_attr(root, "branch", ctx, errors)
    sources = _parse_sources(root, ctx, errors)
    scope = _parse_scope(root, ctx, errors)
    depends_on = _parse_depends_on(root, False, ctx, errors)

    record = {
        "id": img_id,
        "schema_version": schema_version,
        "board_ref": board_ref,
        "branch": branch,
        "sources": sources,
        "scope": scope,
        "depends_on": depends_on,
        "kernel_version": _req_text(root, "kernel_version", ctx, errors),
        "armbian_version": _req_text(root, "armbian_version", ctx, errors),
        "fdt_file": _req_text(root, "fdt_file", ctx, errors),
        "overlay_prefix": _req_text(root, "overlay_prefix", ctx, errors),
        "default_overlays": _parse_string_list(root, "default_overlays", False, ctx, errors),
        "preinstalled_packages": _parse_string_list(root, "preinstalled_packages", False, ctx, errors),
        "system_policies": _parse_string_list(root, "system_policies", False, ctx, errors),
        "_file": rel_path,
        "_sha256": xml_c14n_sha256(raw),
    }
    return record, errors


def parse_and_validate_verified(path: Path, rel_path: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    root, raw, errors = _load_xml_root(path, ("verified",))
    if root is None:
        return None, errors
    ctx = rel_path
    vid = _req_attr(root, "id", ctx, errors, pattern=KEBAB_RE)
    schema_version = _req_attr(root, "schema_version", ctx, errors)
    sources = _parse_sources(root, ctx, errors)
    scope = _parse_scope(root, ctx, errors)
    depends_on = _parse_depends_on(root, True, ctx, errors)

    bnode = root.find("binding")
    binding: Dict[str, Any] = {}
    if bnode is None:
        errors.append(f"{ctx}: missing required <binding>")
    else:
        bctx = f"{ctx}/binding"
        binding = {
            "board_ref": _req_attr(bnode, "board_ref", bctx, errors, pattern=KEBAB_RE),
            "revision": _req_attr(bnode, "revision", bctx, errors),
            "image_ref": _req_attr(bnode, "image_ref", bctx, errors, pattern=KEBAB_RE),
            "connector_ref": _req_attr(bnode, "connector_ref", bctx, errors, pattern=KEBAB_RE),
            "peripheral_ref": _opt_attr(bnode, "peripheral_ref", bctx, errors, pattern=KEBAB_RE),
            "stack_ref": _opt_attr(bnode, "stack_ref", bctx, errors, pattern=KEBAB_RE),
        }

    operating_conditions = _req_text(root, "operating_conditions", ctx, errors)
    vt = _parse_verification_transaction(root, ctx, errors)

    obs_node = root.find("observed_external_result")
    observed_text = ""
    physical_io_confirmed = False
    if obs_node is None or obs_node.text is None or not obs_node.text.strip():
        errors.append(f"{ctx}: missing required <observed_external_result>")
    else:
        observed_text = obs_node.text.strip()
        physical_io_confirmed = parse_bool(
            obs_node.attrib.get("physical_io_confirmed"),
            "physical_io_confirmed",
            f"{ctx}/observed_external_result",
            errors,
        )

    rec_at = root.findtext("recorded_at")
    rec_by = root.findtext("recorded_by")

    record = {
        "id": vid,
        "schema_version": schema_version,
        "sources": sources,
        "scope": scope,
        "depends_on": depends_on,
        "binding": binding,
        "operating_conditions": operating_conditions,
        "verification_transaction": vt,
        "observed_external_result": {
            "text": observed_text,
            "physical_io_confirmed": physical_io_confirmed,
        },
        "recorded_at": rec_at.strip() if rec_at else None,
        "recorded_by": rec_by.strip() if rec_by else None,
        "_file": rel_path,
        "_sha256": xml_c14n_sha256(raw),
    }
    return record, errors


def validate_schema_files(schemas_dir: Path) -> List[str]:
    errors: List[str] = []
    if not schemas_dir.is_dir():
        return [f"schemas directory missing: {schemas_dir}"]
    for fname in REQUIRED_SCHEMA_FILES:
        fpath = schemas_dir / fname
        if not fpath.is_file():
            errors.append(f"missing required schema file: {fpath}")
            continue
        if fname.endswith(".xsd"):
            try:
                root = ET.fromstring(fpath.read_bytes())
                if not root.tag.endswith("schema"):
                    errors.append(f"{fpath}: XSD root tag is '{root.tag}', expected xs:schema")
            except ET.ParseError as exc:
                errors.append(f"{fpath}: invalid XSD XML ({exc})")
        elif fname.endswith(".schema.json"):
            try:
                doc = json.loads(fpath.read_text(encoding="utf-8"))
                if not isinstance(doc, dict) or "$schema" not in doc or "properties" not in doc:
                    errors.append(f"{fpath}: JSON Schema missing $schema or properties")
            except (OSError, json.JSONDecodeError) as exc:
                errors.append(f"{fpath}: invalid JSON Schema ({exc})")
    return errors


def validate_probe_snapshot(snapshot: Any) -> List[str]:
    """Validate a probe snapshot dict against probe-snapshot.schema.json."""
    errors: List[str] = []
    if not isinstance(snapshot, dict):
        return ["probe snapshot must be a JSON object"]

    expected_top = {
        "status",
        "collected_at",
        "identity",
        "os_and_image",
        "boot_and_storage",
        "devicetree_and_drivers",
        "controller_nodes",
        "packages",
    }
    missing = expected_top - set(snapshot.keys())
    extra = set(snapshot.keys()) - expected_top
    if missing:
        errors.append(f"probe snapshot missing top-level keys: {sorted(missing)}")
    if extra:
        errors.append(f"probe snapshot has unexpected top-level keys: {sorted(extra)}")

    if snapshot.get("status") not in ("ok", "host_mismatch"):
        errors.append(f"probe snapshot invalid status: {snapshot.get('status')!r}")
    if not isinstance(snapshot.get("collected_at"), str) or not snapshot["collected_at"].strip():
        errors.append("probe snapshot collected_at must be a non-empty string")

    sections = {
        "identity": ("compatible", "model", "eeprom_board_code"),
        "os_and_image": ("kernel_release", "armbian_release", "armbian_image_release"),
        "boot_and_storage": ("cmdline", "root_source", "mounts", "armbian_env"),
        "devicetree_and_drivers": ("fdt_model", "loaded_modules"),
        "controller_nodes": ("i2c", "spi", "gpiochips", "tty", "video_media", "net"),
        "packages": ("versions",),
    }
    for sec_name, fields in sections.items():
        sec = snapshot.get(sec_name)
        if not isinstance(sec, dict):
            errors.append(f"probe snapshot '{sec_name}' must be an object")
            continue
        sec_keys = set(sec.keys())
        req_keys = set(fields)
        if req_keys - sec_keys:
            errors.append(f"probe snapshot '{sec_name}' missing keys: {sorted(req_keys - sec_keys)}")
        if sec_keys - req_keys:
            errors.append(f"probe snapshot '{sec_name}' unexpected keys: {sorted(sec_keys - req_keys)}")
        for fld in fields:
            item = sec.get(fld)
            fctx = f"{sec_name}.{fld}"
            if not isinstance(item, dict):
                errors.append(f"probe snapshot {fctx} must be a field_wrapper object")
                continue
            item_keys = set(item.keys())
            if item_keys != {"value", "state", "source"}:
                errors.append(f"probe snapshot {fctx} must have exact keys value/state/source")
                continue
            if item["state"] not in VALID_PROBE_STATES:
                errors.append(f"probe snapshot {fctx}.state invalid: {item['state']!r}")
            if not isinstance(item["source"], str) or not item["source"].strip():
                errors.append(f"probe snapshot {fctx}.source must be a non-empty string")
    return errors


def _parse_yaml_scalar(raw: str) -> Any:
    s = raw.strip()
    if not s:
        return ""
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        if len(s) >= 2:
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
        else:
            if ch in ("'", '"'):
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
    end_idx = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx is None:
        return None, text, ["missing closing '---' YAML frontmatter delimiter"]

    fm_lines = lines[1:end_idx]
    body = "\n".join(lines[end_idx + 1 :])
    data: Dict[str, Any] = {}
    errors: List[str] = []
    current_key: Optional[str] = None
    block_key: Optional[str] = None
    block_style: str = "|"
    block_lines: List[str] = []
    block_indent: Optional[int] = None

    def _flush_block() -> None:
        nonlocal block_key, block_lines, block_indent
        if block_key is None:
            return
        if block_style.startswith(">"):
            # Fold single newlines into spaces while preserving blank-line paragraph breaks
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
        if not block_style.endswith("+"):
            joined = joined.rstrip("\n")
        data[block_key] = joined
        block_key = None
        block_lines = []
        block_indent = None

    for line_no, raw_line in enumerate(fm_lines, start=2):
        stripped = raw_line.strip()
        indent = len(raw_line) - len(raw_line.lstrip(" "))

        if block_key is not None:
            if not stripped:
                block_lines.append("")
                continue
            if indent > 0:
                if block_indent is None:
                    block_indent = indent
                cut = min(block_indent, indent)
                block_lines.append(raw_line[cut:])
                continue
            _flush_block()

        if not stripped or stripped.startswith("#"):
            continue
        if raw_line.startswith((" ", "\t")) and stripped.startswith("- "):
            if current_key is None:
                errors.append(f"frontmatter line {line_no}: list item without list key")
                continue
            if data.get(current_key) is None:
                data[current_key] = []
            if not isinstance(data.get(current_key), list):
                errors.append(f"frontmatter line {line_no}: list item under non-list key '{current_key}'")
                continue
            data[current_key].append(_parse_yaml_scalar(stripped[2:]))
            continue
        if stripped.startswith("- "):
            if current_key is None:
                errors.append(f"frontmatter line {line_no}: list item without list key")
                continue
            if data.get(current_key) is None:
                data[current_key] = []
            if not isinstance(data.get(current_key), list):
                errors.append(f"frontmatter line {line_no}: list item under non-list key '{current_key}'")
                continue
            data[current_key].append(_parse_yaml_scalar(stripped[2:]))
            continue
        if raw_line.startswith((" ", "\t")) and current_key is not None and ":" in stripped:
            sub_k, sub_v = stripped.split(":", 1)
            sub_k = sub_k.strip()
            sub_v = sub_v.strip()
            if data.get(current_key) is None or data.get(current_key) == []:
                data[current_key] = {}
            if isinstance(data.get(current_key), dict):
                if sub_v.startswith("[") and sub_v.endswith("]"):
                    data[current_key][sub_k] = _parse_yaml_inline_list(sub_v)
                else:
                    data[current_key][sub_k] = _parse_yaml_scalar(sub_v)
                continue
        if ":" not in raw_line:
            errors.append(f"frontmatter line {line_no}: expected 'key: value'")
            continue
        key, val = raw_line.split(":", 1)
        key = key.strip()
        val = val.strip()
        if not key:
            errors.append(f"frontmatter line {line_no}: empty key")
            continue
        if val in ("|", "|-", "|+", ">", ">-", ">+"):
            block_key = key
            block_style = val
            block_lines = []
            block_indent = None
            current_key = None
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


def validate_topic_frontmatter(meta: Any, path_label: str) -> List[str]:
    """Validate topic frontmatter against topic-frontmatter.schema.json."""
    errors: List[str] = []
    if not isinstance(meta, dict):
        return [f"{path_label}: frontmatter must be a mapping"]

    req_keys = (
        "topic_id",
        "skill",
        "title",
        "covers_journeys",
        "peripheral_queries",
        "decision_axes",
    )
    for k in req_keys:
        if k not in meta:
            errors.append(f"{path_label}: missing required frontmatter key '{k}'")

    tid = meta.get("topic_id")
    if not isinstance(tid, str) or not KEBAB_RE.match(tid):
        errors.append(f"{path_label}: topic_id must be kebab-case string, got {tid!r}")

    skill = meta.get("skill")
    if skill not in VALID_SKILLS:
        errors.append(f"{path_label}: skill must be in {sorted(VALID_SKILLS)}, got {skill!r}")

    title = meta.get("title")
    if not isinstance(title, str) or not title.strip():
        errors.append(f"{path_label}: title must be a non-empty string")

    for list_key, min_items in (
        ("covers_journeys", 1),
        ("peripheral_queries", 0),
        ("decision_axes", 1),
    ):
        val = meta.get(list_key)
        if not isinstance(val, list) or len(val) < min_items or any(
            not isinstance(x, str) or not x.strip() for x in val
        ):
            errors.append(
                f"{path_label}: '{list_key}' must be a list of non-empty strings (minItems={min_items})"
            )

    if "interfaces" in meta:
        ifaces = meta["interfaces"]
        if not isinstance(ifaces, list) or len(ifaces) < 1 or any(
            x not in VALID_INTERFACES_SET for x in ifaces
        ):
            errors.append(f"{path_label}: 'interfaces' must be a non-empty list of valid interface enums")

    if "entry_materials" in meta:
        ems = meta["entry_materials"]
        if not isinstance(ems, list) or len(ems) < 1 or any(
            x not in VALID_ENTRY_MATERIALS for x in ems
        ):
            errors.append(
                f"{path_label}: 'entry_materials' must be a non-empty list of {sorted(VALID_ENTRY_MATERIALS)}"
            )

    if skill == "seeed-rk-peripherals":
        if "interfaces" not in meta:
            errors.append(f"{path_label}: 'interfaces' is required when skill == 'seeed-rk-peripherals'")
    elif skill == "seeed-rk-system":
        if "entry_materials" not in meta:
            errors.append(f"{path_label}: 'entry_materials' is required when skill == 'seeed-rk-system'")
        if "interfaces" in meta:
            errors.append(f"{path_label}: 'interfaces' must be omitted when skill == 'seeed-rk-system'")

    return errors


def load_topics(skill_dir: Path) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Load and validate all references/*.md topics (excluding generated SUPPORT.md)."""
    refs_dir = skill_dir / "references"
    topics: List[Dict[str, Any]] = []
    errors: List[str] = []
    if not refs_dir.is_dir():
        return topics, errors
    for md_path in sorted(refs_dir.glob("*.md")):
        if md_path.name == "SUPPORT.md":
            continue
        text = md_path.read_text(encoding="utf-8")
        meta, _body, fm_errors = parse_markdown_frontmatter(text)
        rel = f"references/{md_path.name}"
        if fm_errors:
            errors.extend(f"{rel}: {e}" for e in fm_errors)
            continue
        v_errors = validate_topic_frontmatter(meta, rel)
        errors.extend(v_errors)
        topics.append({"path": rel, "meta": meta or {}, "size_bytes": len(text.encode("utf-8"))})
    return topics, errors


def load_archive(skill_dir: Path) -> Tuple[Dict[str, Any], List[str], List[str]]:
    """Load all XML data files under assets/data/, validate schemas, cross-refs, and digests.

    Returns (archive_dict, errors, warnings).
    """
    data_dir = skill_dir / "assets" / "data"
    errors: List[str] = []
    warnings: List[str] = []

    socs: Dict[str, Dict[str, Any]] = {}
    boards: Dict[str, Dict[str, Any]] = {}
    pins_by_board_rev: Dict[Tuple[str, str], Dict[str, Any]] = {}
    peripherals: Dict[str, Dict[str, Any]] = {}
    stacks: Dict[str, Dict[str, Any]] = {}
    images: Dict[str, Dict[str, Any]] = {}
    verified: Dict[str, Dict[str, Any]] = {}

    # Lookup tables for depends_on resolution (by entity id OR relative path under assets/data/)
    sha_by_ref: Dict[str, str] = {}

    def _register_entity(
        store: Dict[str, Dict[str, Any]],
        rec: Optional[Dict[str, Any]],
        label: str,
    ) -> None:
        if rec is None:
            return
        rid = rec["id"]
        if rid in store:
            errors.append(f"{rec['_file']}: duplicate {label} id '{rid}'")
        store[rid] = rec
        sha_by_ref[rid] = rec["_sha256"]
        sha_by_ref[rec["_file"]] = rec["_sha256"]

    if data_dir.is_dir():
        for p in sorted((data_dir / "socs").glob("*.xml")) if (data_dir / "socs").is_dir() else []:
            rel = p.relative_to(data_dir).as_posix()
            rec, errs = parse_and_validate_soc(p, rel)
            errors.extend(errs)
            _register_entity(socs, rec, "soc")

        boards_root = data_dir / "boards"
        if boards_root.is_dir():
            for p in sorted(boards_root.glob("*/*/board.xml")):
                rel = p.relative_to(data_dir).as_posix()
                rec, errs = parse_and_validate_board(p, rel)
                errors.extend(errs)
                _register_entity(boards, rec, "board")

            seen_pins_ids: Set[str] = set()
            for p in sorted(boards_root.glob("*/*/revisions/*/pins.xml")):
                rel = p.relative_to(data_dir).as_posix()
                rec, errs = parse_and_validate_pins(p, rel)
                errors.extend(errs)
                if rec is not None:
                    key = (rec["board_ref"], rec["revision"])
                    if key in pins_by_board_rev:
                        errors.append(
                            f"{rel}: duplicate pins archive for board='{key[0]}' revision='{key[1]}'"
                        )
                    if rec["id"] in seen_pins_ids:
                        errors.append(f"{rel}: duplicate pins id '{rec['id']}'")
                    seen_pins_ids.add(rec["id"])
                    pins_by_board_rev[key] = rec
                    sha_by_ref[rec["id"]] = rec["_sha256"]
                    sha_by_ref[rel] = rec["_sha256"]

        for p in sorted((data_dir / "peripherals").glob("*.xml")) if (data_dir / "peripherals").is_dir() else []:
            rel = p.relative_to(data_dir).as_posix()
            rec, errs = parse_and_validate_peripheral(p, rel)
            errors.extend(errs)
            _register_entity(peripherals, rec, "peripheral")

        for p in sorted((data_dir / "stacks").glob("*.xml")) if (data_dir / "stacks").is_dir() else []:
            rel = p.relative_to(data_dir).as_posix()
            rec, errs = parse_and_validate_stack(p, rel)
            errors.extend(errs)
            _register_entity(stacks, rec, "stack")

        for p in sorted((data_dir / "images").glob("*.xml")) if (data_dir / "images").is_dir() else []:
            rel = p.relative_to(data_dir).as_posix()
            rec, errs = parse_and_validate_image(p, rel)
            errors.extend(errs)
            _register_entity(images, rec, "image")

        for p in sorted((data_dir / "verified").glob("*.xml")) if (data_dir / "verified").is_dir() else []:
            rel = p.relative_to(data_dir).as_posix()
            rec, errs = parse_and_validate_verified(p, rel)
            errors.extend(errs)
            _register_entity(verified, rec, "verified")

    # Cross-reference validation
    soc_ctrl_ids: Dict[str, Set[str]] = {
        sid: {c["id"] for c in s["controllers"]} for sid, s in socs.items()
    }

    for sid, soc in socs.items():
        ctx = soc["_file"]
        valid_ctrls = soc_ctrl_ids[sid]
        for pad in soc["pads"]:
            for alt in pad.get("alts", []):
                cref = alt.get("controller_ref")
                if cref and cref not in valid_ctrls:
                    errors.append(
                        f"{ctx}: pad '{pad['name']}' alt '{alt['fn']}' references unknown controller '{cref}'"
                    )

    for bid, board in boards.items():
        ctx = board["_file"]
        soc_ref = board["identity"].get("soc_ref", "")
        soc_known = soc_ref in socs
        if not soc_known:
            errors.append(f"{ctx}: board references unknown soc_ref '{soc_ref}'")
            valid_ctrls = set()
        else:
            valid_ctrls = soc_ctrl_ids[soc_ref]

        for occ in board["onboard_occupied"]:
            cref = occ.get("controller_ref")
            if cref and soc_known and cref not in valid_ctrls:
                errors.append(f"{ctx}: onboard_occupied '{occ['id']}' references unknown controller '{cref}'")
        for ctrl in board["onboard_controls"]:
            cref = ctrl.get("controller_ref")
            if cref and soc_known and cref not in valid_ctrls:
                errors.append(f"{ctx}: onboard_controls '{ctrl['id']}' references unknown controller '{cref}'")

    # Sibling board isolation check (INV-5)
    boards_by_soc: Dict[str, List[str]] = {}
    for bid, board in boards.items():
        soc_ref = board["identity"].get("soc_ref", "")
        boards_by_soc.setdefault(soc_ref, []).append(bid)
    for soc_ref, bids in boards_by_soc.items():
        if len(bids) > 1:
            for bid in bids:
                nat_names = {item["board"] for item in boards[bid]["identity"].get("not_applicable_to", [])}
                for sibling in bids:
                    if sibling != bid and sibling not in nat_names:
                        errors.append(
                            f"{boards[bid]['_file']}: sibling board '{sibling}' sharing soc '{soc_ref}' "
                            f"must be listed in <not_applicable_to> (INV-5)"
                        )

    for (bref, rev), prec in pins_by_board_rev.items():
        ctx = prec["_file"]
        soc_known = False
        if bref not in boards:
            errors.append(f"{ctx}: pins references unknown board_ref '{bref}'")
            valid_ctrls = set()
        else:
            soc_ref = boards[bref]["identity"].get("soc_ref", "")
            soc_known = soc_ref in socs
            valid_ctrls = soc_ctrl_ids.get(soc_ref, set())

        conn_ids = {c["id"] for c in prec["connectors"]}
        cg_ids = {cg["id"] for cg in prec["conflict_groups"]}

        for cg in prec["conflict_groups"]:
            for m in cg["members"]:
                if m["connector_ref"] not in conn_ids:
                    errors.append(
                        f"{ctx}: conflict_group '{cg['id']}' references unknown connector '{m['connector_ref']}'"
                    )
        for d in prec["dt_discrepancies"]:
            cref = d.get("connector_ref")
            if cref and cref not in conn_ids:
                errors.append(
                    f"{ctx}: dt_discrepancy '{d['id']}' references unknown connector '{cref}'"
                )

        for conn in prec["connectors"]:
            ac_ids = {ac["id"] for ac in conn.get("active_path_constraints", [])}
            for pin in conn.get("header_pins", []):
                cref = pin.get("controller_ref")
                if cref and soc_known and cref not in valid_ctrls:
                    errors.append(
                        f"{ctx}: connector '{conn['id']}' pin {pin['number']} references unknown controller '{cref}'"
                    )
                for alt in pin.get("iomux_alts", []):
                    acref_ctrl = alt.get("controller_ref")
                    if acref_ctrl and soc_known and acref_ctrl not in valid_ctrls:
                        errors.append(
                            f"{ctx}: connector '{conn['id']}' pin {pin['number']} alt '{alt['fn']}' "
                            f"references unknown controller '{acref_ctrl}'"
                        )
                cgref = pin.get("conflict_group_ref")
                if cgref and cgref not in cg_ids:
                    errors.append(
                        f"{ctx}: connector '{conn['id']}' pin {pin['number']} references unknown conflict_group '{cgref}'"
                    )
                acref = pin.get("active_path_constraint_ref")
                if acref and acref not in ac_ids:
                    errors.append(
                        f"{ctx}: connector '{conn['id']}' pin {pin['number']} references unknown active_path_constraint '{acref}'"
                    )
            fpc = conn.get("fpc_spec")
            if fpc:
                i2c_ref = fpc.get("i2c_controller_ref")
                if i2c_ref and soc_known and i2c_ref not in valid_ctrls:
                    errors.append(
                        f"{ctx}: connector '{conn['id']}' fpc_spec references unknown controller '{i2c_ref}'"
                    )
                for fp in fpc.get("fpc_pins", []):
                    fp_ctrl = fp.get("controller_ref")
                    if fp_ctrl and soc_known and fp_ctrl not in valid_ctrls:
                        errors.append(
                            f"{ctx}: connector '{conn['id']}' fpc_spec pin {fp['number']} "
                            f"references unknown controller '{fp_ctrl}'"
                        )
            slot = conn.get("slot_spec")
            if slot:
                for bus in slot.get("buses", []):
                    cref = bus.get("controller_ref")
                    if cref and soc_known and cref not in valid_ctrls:
                        errors.append(
                            f"{ctx}: connector '{conn['id']}' slot_spec bus references unknown controller '{cref}'"
                        )
            port = conn.get("port_spec")
            if port:
                cref = port.get("controller_ref")
                if cref and soc_known and cref not in valid_ctrls:
                    errors.append(
                        f"{ctx}: connector '{conn['id']}' port_spec references unknown controller '{cref}'"
                    )

    for pid, periph in peripherals.items():
        ctx = periph["_file"]
        sref = periph["software"].get("stack_ref")
        if sref and sref not in stacks:
            errors.append(f"{ctx}: peripheral references unknown stack_ref '{sref}'")
        for ex in periph["exclusions"]:
            eb = ex["board_ref"]
            if eb not in boards:
                errors.append(f"{ctx}: peripheral exclusion references unknown board_ref '{eb}'")
                continue
            erev = ex.get("revision")
            econn = ex.get("connector_ref")
            if erev:
                if (eb, erev) not in pins_by_board_rev:
                    errors.append(
                        f"{ctx}: peripheral exclusion references unknown revision ({eb}, {erev})"
                    )
                elif econn:
                    cids = {c["id"] for c in pins_by_board_rev[(eb, erev)]["connectors"]}
                    if econn not in cids:
                        errors.append(
                            f"{ctx}: peripheral exclusion references unknown connector '{econn}' on ({eb}, {erev})"
                        )
            elif econn:
                board_cids = {
                    c["id"]
                    for (pb, _rv), pr in pins_by_board_rev.items()
                    if pb == eb
                    for c in pr["connectors"]
                }
                if board_cids and econn not in board_cids:
                    errors.append(
                        f"{ctx}: peripheral exclusion references unknown connector '{econn}' on board '{eb}'"
                    )

    for img_id, img in images.items():
        ctx = img["_file"]
        if img["board_ref"] not in boards:
            errors.append(f"{ctx}: image references unknown board_ref '{img['board_ref']}'")

    # Validate <depends_on> references on all non-verified XML entities
    for group in (socs.values(), boards.values(), pins_by_board_rev.values(), peripherals.values(), stacks.values(), images.values()):
        for rec in group:
            for dep in rec.get("depends_on", []):
                if dep["ref"] not in sha_by_ref:
                    errors.append(f"{rec['_file']}: depends_on references unknown ref '{dep['ref']}'")

    # Validate verified bindings & depends_on C14N SHA-256 digests
    for vid, vrec in verified.items():
        ctx = vrec["_file"]
        b = vrec["binding"]
        bref = b.get("board_ref", "")
        rev = b.get("revision", "")
        iref = b.get("image_ref", "")
        cref = b.get("connector_ref", "")
        pref = b.get("peripheral_ref")
        sref = b.get("stack_ref")

        if bref not in boards:
            errors.append(f"{ctx}: verified binding references unknown board_ref '{bref}'")
        if (bref, rev) not in pins_by_board_rev:
            errors.append(f"{ctx}: verified binding references unknown pins ({bref}, {rev})")
        else:
            cids = {c["id"] for c in pins_by_board_rev[(bref, rev)]["connectors"]}
            if cref not in cids:
                errors.append(f"{ctx}: verified binding references unknown connector_ref '{cref}'")
        if iref not in images:
            errors.append(f"{ctx}: verified binding references unknown image_ref '{iref}'")
        elif bref in boards and images[iref]["board_ref"] != bref:
            errors.append(
                f"{ctx}: verified binding image_ref '{iref}' belongs to board '{images[iref]['board_ref']}', not '{bref}'"
            )
        if pref and pref not in peripherals:
            errors.append(f"{ctx}: verified binding references unknown peripheral_ref '{pref}'")
        if sref and sref not in stacks:
            errors.append(f"{ctx}: verified binding references unknown stack_ref '{sref}'")

        stale_deps: List[Dict[str, str]] = []
        for dep in vrec["depends_on"]:
            dref = dep["ref"]
            expected_sha = dep["sha256"]
            actual_sha = sha_by_ref.get(dref)
            if actual_sha is None:
                errors.append(f"{ctx}: depends_on references unknown ref '{dref}'")
            elif actual_sha != expected_sha:
                stale_deps.append(
                    {"ref": dref, "expected_sha256": expected_sha, "actual_sha256": actual_sha}
                )
                warnings.append(
                    f"{ctx}: upstream digest mismatch for '{dref}' -> derived state stale_needs_retest"
                )

        if stale_deps:
            vrec["derived_state"] = "stale_needs_retest"
        elif vrec["observed_external_result"]["physical_io_confirmed"]:
            vrec["derived_state"] = "validated"
        else:
            vrec["derived_state"] = "documented"
        vrec["stale_deps"] = stale_deps

    archive = {
        "socs": socs,
        "boards": boards,
        "pins_by_board_rev": pins_by_board_rev,
        "peripherals": peripherals,
        "stacks": stacks,
        "images": images,
        "verified": verified,
    }
    return archive, errors, warnings


def _strip_internal(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _strip_internal(v) for k, v in obj.items() if not k.startswith("_")}
    if isinstance(obj, list):
        return [_strip_internal(x) for x in obj]
    return obj


def _match_topics_for_interfaces(interfaces: List[str], topics: List[Dict[str, Any]]) -> List[str]:
    iface_set = set(interfaces)
    matched: List[str] = []
    for t in topics:
        meta = t.get("meta", {})
        if meta.get("skill") != "seeed-rk-peripherals":
            continue
        t_ifaces = set(meta.get("interfaces", []))
        if not iface_set or (iface_set & t_ifaces):
            matched.append(t["path"])
    return sorted(set(matched))


def build_catalog_dict(archive: Dict[str, Any], topics: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Build the canonical catalog.json dictionary from a validated archive."""
    topics = topics or []
    socs_out = {sid: _strip_internal(s) for sid, s in sorted(archive["socs"].items())}
    peripherals_out = {pid: _strip_internal(p) for pid, p in sorted(archive["peripherals"].items())}
    stacks_out = {sid: _strip_internal(s) for sid, s in sorted(archive["stacks"].items())}

    boards_out: Dict[str, Any] = {}
    connectors_index: List[Dict[str, Any]] = []
    support_matrix: List[Dict[str, Any]] = []

    # Group images and verified by board
    images_by_board: Dict[str, Dict[str, Any]] = {}
    for iid, img in sorted(archive["images"].items()):
        images_by_board.setdefault(img["board_ref"], {})[iid] = _strip_internal(img)

    verified_by_board: Dict[str, List[Dict[str, Any]]] = {}
    for vid, vrec in sorted(archive["verified"].items()):
        bref = vrec["binding"]["board_ref"]
        verified_by_board.setdefault(bref, []).append(_strip_internal(vrec))

    for bid, board in sorted(archive["boards"].items()):
        soc_ref = board["identity"]["soc_ref"]
        revisions_out: Dict[str, Any] = {}
        b_verified = verified_by_board.get(bid, [])

        for (pb_ref, rev), prec in sorted(archive["pins_by_board_rev"].items()):
            if pb_ref != bid:
                continue
            revisions_out[rev] = _strip_internal(prec)

            for conn in prec["connectors"]:
                cid = conn["id"]
                matching_v = [
                    v
                    for v in b_verified
                    if v["binding"]["revision"] == rev and v["binding"]["connector_ref"] == cid
                ]
                # Determine connector-level derived support state
                if any(v["derived_state"] == "validated" for v in matching_v):
                    conn_state = "validated"
                elif any(v["derived_state"] == "stale_needs_retest" for v in matching_v):
                    conn_state = "stale_needs_retest"
                else:
                    conn_state = "documented"

                connectors_index.append(
                    {
                        "soc": soc_ref,
                        "board": bid,
                        "revision": rev,
                        "connector_id": cid,
                        "connector_class": conn["class"],
                        "label": conn["label"],
                        "interfaces": list(conn.get("interfaces", [])),
                        "voltage_nominal": conn.get("voltage_nominal"),
                        "support_state": conn_state,
                        "related_topics": _match_topics_for_interfaces(conn.get("interfaces", []), topics),
                    }
                )

                # Base connector row in support_matrix
                if not matching_v:
                    support_matrix.append(
                        {
                            "soc": soc_ref,
                            "board": bid,
                            "revision": rev,
                            "connector_id": cid,
                            "connector_class": conn["class"],
                            "image_id": None,
                            "peripheral_id": None,
                            "stack_id": None,
                            "support_state": "documented",
                            "verified_id": None,
                            "stale_deps": [],
                            "sources": _strip_internal(prec["sources"]),
                            "reason": "Schematic and datasheet documented; no physical external I/O record",
                        }
                    )
                else:
                    for v in matching_v:
                        support_matrix.append(
                            {
                                "soc": soc_ref,
                                "board": bid,
                                "revision": rev,
                                "connector_id": cid,
                                "connector_class": conn["class"],
                                "image_id": v["binding"]["image_ref"],
                                "peripheral_id": v["binding"].get("peripheral_ref"),
                                "stack_id": v["binding"].get("stack_ref"),
                                "support_state": v["derived_state"],
                                "verified_id": v["id"],
                                "stale_deps": v.get("stale_deps", []),
                                "sources": v["sources"],
                                "reason": (
                                    "Upstream XML digest changed; re-verification required"
                                    if v["derived_state"] == "stale_needs_retest"
                                    else v["observed_external_result"]["text"]
                                ),
                            }
                        )

        # Add explicit exclusions from peripherals
        for pid, periph in sorted(archive["peripherals"].items()):
            for ex in periph.get("exclusions", []):
                if ex["board_ref"] != bid:
                    continue
                support_matrix.append(
                    {
                        "soc": soc_ref,
                        "board": bid,
                        "revision": ex.get("revision") or "*",
                        "connector_id": ex.get("connector_ref") or "*",
                        "connector_class": None,
                        "image_id": None,
                        "peripheral_id": pid,
                        "stack_id": periph.get("software", {}).get("stack_ref"),
                        "support_state": "excluded",
                        "verified_id": None,
                        "stale_deps": [],
                        "sources": _strip_internal(periph["sources"]),
                        "reason": ex["reason"],
                    }
                )

        b_entry = _strip_internal(board)
        b_entry["revisions"] = revisions_out
        b_entry["images"] = images_by_board.get(bid, {})
        b_entry["verified_records"] = b_verified
        boards_out[bid] = b_entry

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_by": "seeed-rk-peripherals/scripts/maintain.py",
        "socs": socs_out,
        "boards": boards_out,
        "connectors_index": connectors_index,
        "peripherals": peripherals_out,
        "stacks": stacks_out,
        "support_matrix": support_matrix,
    }


def write_catalog(skill_dir: Path, catalog: Dict[str, Any]) -> Path:
    out_path = skill_dir / "assets" / "catalog.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp_path.replace(out_path)
    return out_path


def load_catalog(skill_dir: Path, allow_fallback: bool = False) -> Dict[str, Any]:
    """Shared catalog loader used by cli.py and maintain.py."""
    cat_path = skill_dir / "assets" / "catalog.json"
    if cat_path.is_file():
        data = json.loads(cat_path.read_text(encoding="utf-8"))
        missing = [k for k in CATALOG_TOP_LEVEL_FIELDS if k not in data]
        if missing:
            raise ValueError(f"catalog.json missing required keys: {missing}")
        return data
    if allow_fallback:
        archive, errors, _warnings = load_archive(skill_dir)
        if errors:
            raise ValueError("XML archive validation failed: " + "; ".join(errors[:5]))
        topics, _terrs = load_topics(skill_dir)
        return build_catalog_dict(archive, topics)
    raise FileNotFoundError(f"catalog.json not found at {cat_path}")
