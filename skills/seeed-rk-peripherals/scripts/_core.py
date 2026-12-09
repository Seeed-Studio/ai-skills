"""Shared pure-stdlib core for seeed-rk-peripherals maintain.py and cli.py.

Python 3.9+ standard library only (zero third-party imports).
"""

from __future__ import annotations

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCHEMA_VERSION = "1.2.2"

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

PROBE_SECTIONS: Dict[str, Tuple[str, ...]] = {
    "identity": ("compatible", "model", "eeprom_board_code"),
    "os_and_image": ("kernel_release", "armbian_release", "armbian_image_release"),
    "boot_and_storage": ("cmdline", "root_source", "mounts", "armbian_env"),
    "devicetree_and_drivers": ("fdt_model", "dt_symbols_present", "user_overlays_installed", "loaded_modules"),
    "controller_nodes": ("i2c", "spi", "gpiochips", "tty", "video_media", "net"),
    "packages": ("versions",),
}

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
    ("schematic", "datasheet", "armbian_source", "device_tree", "vendor_doc", "board_observation", "other")
)
VALID_CONNECTOR_CLASSES = frozenset(("pin_header", "fpc_ribbon", "expansion_slot", "standard_port"))
VALID_PIN_DEFAULT_STATES = frozenset(("connected", "nc_by_default", "power", "gnd"))
VALID_ENDPOINT_KINDS = frozenset(("soc_pad", "io_expander", "power", "gnd", "nc", "other"))
VALID_CONFLICT_SEVERITIES = frozenset(("hard", "warning"))
VALID_DISCREPANCY_STATUSES = frozenset(("disabled_by_default", "occupied_by_kernel", "mismatch"))
VALID_HW_ID_METHODS = frozenset(("none", "saradc", "gpio_strap"))
VALID_WATCHDOG_TOPOLOGIES = frozenset(
    ("soc_internal", "external_i2c_rtc_wdt", "external_gpio_wdt", "external_i2c_pcf8563t")
)
VALID_INIT_ROLES = frozenset(
    (
        "power_rail",
        "io_expander",
        "bus_buffer_mux",
        "level_shifter",
        "reset_hog",
        "typec_pd_mux",
        "clock_buffer",
        "power_sequence",
        "phy_reset",
        "other",
    )
)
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
VALID_DTB_INIT_STATES = frozenset(
    ("okay_by_default", "disabled_by_default", "absent", "hardware_transparent")
)
VALID_POWER_RAIL_CATEGORIES = frozenset(("dvfs", "peripheral_switched"))
VALID_BOARD_CLOCK_KINDS = frozenset(("clock", "sound", "other"))
VALID_SLOT_STATUSES = frozenset(("occupied", "free", "shared"))
VALID_CONTROL_SIGNAL_ROLES = frozenset(("reset", "pwdn", "enable", "det", "hpd", "irq", "other"))
VALID_CONTROL_ACTIVE_STATES = frozenset(("high", "low", "module_defined"))
VALID_KCONFIG_CATEGORIES = frozenset(
    (
        "core",
        "bus",
        "gpio_pwm",
        "audio",
        "mipi_csi",
        "display",
        "ethernet",
        "pcie",
        "usb",
        "storage",
        "power_dvfs",
    )
)
VALID_CONTROL_KINDS = frozenset(("led", "key", "dip_switch", "fan", "other"))
VALID_STACK_KINDS = frozenset(
    ("c_library", "python_sdk", "cli_tool", "kernel_subsystem", "gstreamer_plugin", "other")
)
VALID_PROBE_STATES = frozenset(("observed", "not_present", "permission_denied", "tool_missing", "unknown"))
VALID_ENTRY_MATERIALS = frozenset(("source_tree", "image_artifact", "live_device"))
VALID_SKILLS = frozenset(("seeed-rk-peripherals", "seeed-rk-system"))
VALID_BOOT_OVERLAY_DELIVERIES = frozenset(("bootscr_extlinux", "signed_fit"))
VALID_KCONFIG_STATES = frozenset(("y", "m", "n"))

KEBAB_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
BOOT_SOC_RE = re.compile(r"^[a-z][a-z0-9]+$")
VOLTAGE_NUM_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*[vV]")
KCONFIG_NAME_RE = re.compile(r"^CONFIG_[A-Z0-9_]+$")
DT_LABEL_OVERRIDE_RE = re.compile(r"^[a-z0-9_-]+:&[A-Za-z0-9_]+$")
DTB_STATE_BRANCH_RE = re.compile(
    r"^[a-z0-9_-]+:(okay_by_default|disabled_by_default|absent|hardware_transparent)$"
)


def xml_c14n_sha256(xml_bytes: bytes) -> str:
    """Compute SHA-256 of W3C C14N canonical XML with strip_text=True."""
    canonical = ET.canonicalize(xml_data=xml_bytes.decode("utf-8"), strip_text=True)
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


def parse_opt_int(value: Optional[str], field_name: str, ctx: str, errors: List[str]) -> Optional[int]:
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


# ---------------------------------------------------------------------------
# Schema & probe snapshot validators
# ---------------------------------------------------------------------------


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

    expected_top = {"status", "collected_at", *PROBE_SECTIONS.keys()}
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

    for sec_name, fields in PROBE_SECTIONS.items():
        sec = snapshot.get(sec_name)
        if not isinstance(sec, dict):
            errors.append(f"probe snapshot '{sec_name}' must be an object")
            continue
        sec_keys, req_keys = set(sec.keys()), set(fields)
        if req_keys - sec_keys:
            errors.append(f"probe snapshot '{sec_name}' missing keys: {sorted(req_keys - sec_keys)}")
        if sec_keys - req_keys:
            errors.append(f"probe snapshot '{sec_name}' unexpected keys: {sorted(sec_keys - req_keys)}")
        for fld in fields:
            item = sec.get(fld)
            fctx = f"{sec_name}.{fld}"
            if not isinstance(item, dict) or set(item.keys()) != {"value", "state", "source"}:
                errors.append(f"probe snapshot {fctx} must be a field_wrapper with keys value/state/source")
                continue
            if item["state"] not in VALID_PROBE_STATES:
                errors.append(f"probe snapshot {fctx}.state invalid: {item['state']!r}")
            if not isinstance(item["source"], str) or not item["source"].strip():
                errors.append(f"probe snapshot {fctx}.source must be a non-empty string")
    return errors


# ---------------------------------------------------------------------------
# Markdown YAML frontmatter parser & topic validator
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
                    _parse_yaml_inline_list(sub_v) if (sub_v.startswith("[") and sub_v.endswith("]")) else _parse_yaml_scalar(sub_v)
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


def validate_topic_frontmatter(meta: Any, path_label: str) -> List[str]:
    """Validate topic frontmatter against topic-frontmatter.schema.json."""
    errors: List[str] = []
    if not isinstance(meta, dict):
        return [f"{path_label}: frontmatter must be a mapping"]

    for k in ("topic_id", "skill", "title", "covers_journeys", "peripheral_queries", "decision_axes"):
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

    for list_key, min_items in (("covers_journeys", 1), ("peripheral_queries", 0), ("decision_axes", 1)):
        val = meta.get(list_key)
        if not isinstance(val, list) or len(val) < min_items or any(not isinstance(x, str) or not x.strip() for x in val):
            errors.append(f"{path_label}: '{list_key}' must be a list of non-empty strings (minItems={min_items})")

    if "interfaces" in meta:
        ifaces = meta["interfaces"]
        if not isinstance(ifaces, list) or len(ifaces) < 1 or any(x not in VALID_INTERFACES_SET for x in ifaces):
            errors.append(f"{path_label}: 'interfaces' must be a non-empty list of valid interface enums")
    if "entry_materials" in meta:
        ems = meta["entry_materials"]
        if not isinstance(ems, list) or len(ems) < 1 or any(x not in VALID_ENTRY_MATERIALS for x in ems):
            errors.append(f"{path_label}: 'entry_materials' must be a non-empty list of {sorted(VALID_ENTRY_MATERIALS)}")

    if skill == "seeed-rk-peripherals" and "interfaces" not in meta:
        errors.append(f"{path_label}: 'interfaces' is required when skill == 'seeed-rk-peripherals'")
    elif skill == "seeed-rk-system":
        if "entry_materials" not in meta:
            errors.append(f"{path_label}: 'entry_materials' is required when skill == 'seeed-rk-system'")
        if "interfaces" in meta:
            errors.append(f"{path_label}: 'interfaces' must be omitted when skill == 'seeed-rk-system'")
    return errors


LOCALIZED_DOC_SUFFIX = ".zh-CN.md"


def is_non_runtime_reference_md(filename: str) -> bool:
    """Return True for generated or localized reference docs excluded from runtime topics."""
    return filename == "SUPPORT.md" or filename.endswith(LOCALIZED_DOC_SUFFIX)


def load_topics(skill_dir: Path) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Load and validate all references/*.md topics (excluding SUPPORT.md and *.zh-CN.md)."""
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
        errors.extend(validate_topic_frontmatter(meta, rel))
        topics.append({"path": rel, "meta": meta or {}, "size_bytes": len(text.encode("utf-8"))})
    return topics, errors


# ---------------------------------------------------------------------------
# Catalog builder & shared I/O (single loader for maintain.py and cli.py)
# ---------------------------------------------------------------------------


def _strip_internal(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _strip_internal(v) for k, v in obj.items() if not k.startswith("_")}
    if isinstance(obj, list):
        return [_strip_internal(x) for x in obj]
    return obj


def _match_topics_for_interfaces(interfaces: List[str], topics: List[Dict[str, Any]]) -> List[str]:
    iface_set = set(interfaces)
    return sorted(
        {
            t["path"]
            for t in topics
            if t.get("meta", {}).get("skill") == "seeed-rk-peripherals"
            and (not iface_set or (iface_set & set(t.get("meta", {}).get("interfaces", []))))
        }
    )


def merge_image_with_profile(
    img: Dict[str, Any], kernel_profiles: Dict[str, Dict[str, Any]]
) -> Dict[str, Any]:
    """Merge optional kernel_profile baseline kernel_configs and sources into an image copy."""
    img_out = _strip_internal(img)
    pref = img.get("kernel_profile_ref")
    if not pref or pref not in kernel_profiles:
        return img_out
    prof = _strip_internal(kernel_profiles[pref])

    merged_cfgs: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for cfg in prof.get("kernel_configs", []):
        name = cfg.get("name")
        if name:
            if name not in merged_cfgs:
                order.append(name)
            merged_cfgs[name] = dict(cfg)
    for cfg in img_out.get("kernel_configs", []):
        name = cfg.get("name")
        if name:
            if name not in merged_cfgs:
                order.append(name)
            else:
                base = dict(merged_cfgs[name])
                base.update(cfg)
                merged_cfgs[name] = base
                continue
            merged_cfgs[name] = dict(cfg)
    img_out["kernel_configs"] = [merged_cfgs[n] for n in order]

    seen_src = {
        (str(s.get("kind", "")), str(s.get("path_or_url", "")), str(s.get("locator", "")))
        for s in img_out.get("sources", [])
    }
    merged_sources = list(img_out.get("sources", []))
    for src in prof.get("sources", []):
        key = (str(src.get("kind", "")), str(src.get("path_or_url", "")), str(src.get("locator", "")))
        if key not in seen_src:
            seen_src.add(key)
            merged_sources.append(src)
    img_out["sources"] = merged_sources
    return img_out


def build_catalog_dict(archive: Dict[str, Any], topics: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Build the canonical catalog.json dictionary from a validated archive."""
    import _dt_graph

    topics = topics or []
    socs_out = {sid: _strip_internal(s) for sid, s in sorted(archive["socs"].items())}
    peripherals_out = {pid: _strip_internal(p) for pid, p in sorted(archive["peripherals"].items())}
    stacks_out = {sid: _strip_internal(s) for sid, s in sorted(archive["stacks"].items())}
    kernel_profiles = archive.get("kernel_profiles", {})

    images_by_board: Dict[str, Dict[str, Any]] = {}
    for iid, img in sorted(archive["images"].items()):
        images_by_board.setdefault(img["board_ref"], {})[iid] = merge_image_with_profile(img, kernel_profiles)

    verified_by_board: Dict[str, List[Dict[str, Any]]] = {}
    for _vid, vrec in sorted(archive["verified"].items()):
        verified_by_board.setdefault(vrec["binding"]["board_ref"], []).append(_strip_internal(vrec))

    boards_out: Dict[str, Any] = {}
    connectors_index: List[Dict[str, Any]] = []
    support_matrix: List[Dict[str, Any]] = []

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
                    v for v in b_verified if v["binding"]["revision"] == rev and v["binding"]["connector_ref"] == cid
                ]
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
        b_entry["identity"]["not_applicable_to"] = _dt_graph.effective_not_applicable_to(
            archive["boards"], bid
        )
        b_entry.update(
            {"revisions": revisions_out, "images": images_by_board.get(bid, {}), "verified_records": b_verified}
        )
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


def load_archive(skill_dir: Path) -> Tuple[Dict[str, Any], List[str], List[str]]:
    """Delegate XML archive loading and validation to _xml_archive."""
    import _xml_archive

    return _xml_archive.load_archive(skill_dir)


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
