"""Shared pure-stdlib graph validator and DT/power projection engine for seeed-rk-peripherals.

Python 3.9+ standard library only (zero third-party imports).
"""

from __future__ import annotations

import heapq
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import _core

MAX_PREREQ_DEPTH = 4

# Maps interface enums to Kconfig category tags for image_dt_context filtering.
INTERFACE_TO_KCONFIG_CATEGORIES: Dict[str, Tuple[str, ...]] = {
    "gpio": ("gpio_pwm",),
    "pwm": ("gpio_pwm",),
    "adc": ("gpio_pwm",),
    "fan": ("gpio_pwm",),
    "led": ("gpio_pwm",),
    "key": ("gpio_pwm",),
    "rtc": ("gpio_pwm", "bus"),
    "i2c": ("bus",),
    "spi": ("bus",),
    "uart": ("bus",),
    "can": ("bus",),
    "sdio": ("bus", "storage"),
    "i2s": ("audio",),
    "audio": ("audio",),
    "mipi_csi": ("mipi_csi",),
    "mipi_dsi": ("display",),
    "hdmi": ("display",),
    "dp": ("display",),
    "ethernet": ("ethernet",),
    "pcie": ("pcie",),
    "usb": ("usb",),
    "storage": ("storage",),
}


def normalize_dt_labels(
    dt_label: Optional[str] = None,
    dt_label_edge: Optional[str] = None,
    dt_label_overrides: Optional[str] = None,
) -> Dict[str, str]:
    """Normalize default, legacy edge, and branch:&label overrides into dt_label_by_branch."""
    out: Dict[str, str] = {}
    if dt_label:
        out["default"] = dt_label
    if dt_label_edge:
        out["edge"] = dt_label_edge
    if dt_label_overrides:
        for tok in dt_label_overrides.split():
            if ":" in tok:
                branch, lbl = tok.split(":", 1)
                if branch and lbl:
                    out[branch] = lbl
    return out


def effective_not_applicable_to(boards: Dict[str, Any], bid: str) -> List[Dict[str, Any]]:
    """Merge auto-derived same-SoC archived siblings with manual unarchived siblings."""
    board = boards.get(bid)
    if not board:
        return []
    identity = board.get("identity", {})
    soc_ref = identity.get("soc_ref", "")
    merged: List[Dict[str, Any]] = []
    seen: Set[str] = set()

    for obid in sorted(boards.keys()):
        if obid == bid:
            continue
        other = boards[obid]
        oid = other.get("identity", {})
        if oid.get("soc_ref") != soc_ref:
            continue
        reason = oid.get("differentiator") or oid.get("commercial_name") or f"Archived sibling sharing SoC {soc_ref}"
        merged.append({"board": obid, "reason": reason, "archived": True})
        seen.add(obid)

    for entry in identity.get("not_applicable_to", []):
        sbid = entry.get("board")
        if not sbid or sbid == bid or sbid in seen:
            continue
        item: Dict[str, Any] = {"board": sbid, "archived": False}
        if entry.get("reason"):
            item["reason"] = entry["reason"]
        merged.append(item)
        seen.add(sbid)

    return merged


def collect_board_resources(board: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Index all board resource nodes across the 5 board sections by @id."""
    resources: Dict[str, Dict[str, Any]] = {}

    for item in board.get("onboard_occupied", []):
        rid = item.get("id")
        if not rid:
            continue
        resources[rid] = {
            "id": rid,
            "source_section": "onboard_occupied",
            "init_role": item.get("init_role") or "other",
            "device": item.get("device", rid),
            "dt_label": item.get("dt_label"),
            "dt_label_edge": item.get("dt_label_edge"),
            "dt_label_by_branch": item.get("dt_label_by_branch") or {},
            "controller_ref": item.get("controller_ref"),
            "power_rail_ref": item.get("power_rail_ref"),
            "depends_on_refs": list(item.get("depends_on_refs", [])),
            "required_configs": list(item.get("required_configs", [])),
            "hardware_condition": item.get("hardware_condition"),
            "dtb_state": item.get("dtb_state"),
            "gpio_or_control": item.get("gpio_or_control"),
            "notes": item.get("notes") or item.get("reason"),
        }

    for rail in board.get("power_rails", []):
        rid = rail.get("id")
        if not rid:
            continue
        resources[rid] = {
            "id": rid,
            "source_section": "power_rails",
            "init_role": rail.get("init_role") or "power_rail",
            "device": rail.get("domain") or rail.get("dt_label") or rid,
            "dt_label": rail.get("dt_label"),
            "dt_label_edge": rail.get("dt_label_edge"),
            "dt_label_by_branch": rail.get("dt_label_by_branch") or {},
            "controller_ref": rail.get("controller_ref"),
            "power_rail_ref": rail.get("power_rail_ref"),
            "depends_on_refs": list(rail.get("depends_on_refs", [])),
            "required_configs": list(rail.get("required_configs", [])),
            "hardware_condition": rail.get("hardware_condition"),
            "dtb_state": rail.get("dtb_state"),
            "gpio_or_control": rail.get("gpio_or_control") or rail.get("enable_gpio"),
            "notes": rail.get("notes"),
        }

    for clk in board.get("board_clocks", []):
        rid = clk.get("id")
        if not rid:
            continue
        default_role = "clock_buffer" if clk.get("kind") == "clock" else "other"
        resources[rid] = {
            "id": rid,
            "source_section": "board_clocks",
            "init_role": clk.get("init_role") or default_role,
            "device": clk.get("dt_label") or rid,
            "dt_label": clk.get("dt_label"),
            "dt_label_edge": clk.get("dt_label_edge"),
            "dt_label_by_branch": clk.get("dt_label_by_branch") or {},
            "controller_ref": clk.get("controller_ref"),
            "power_rail_ref": clk.get("power_rail_ref"),
            "depends_on_refs": list(clk.get("depends_on_refs", [])),
            "required_configs": list(clk.get("required_configs", [])),
            "hardware_condition": clk.get("hardware_condition"),
            "dtb_state": clk.get("dtb_state"),
            "gpio_or_control": clk.get("gpio_or_control"),
            "notes": clk.get("notes"),
        }

    for br in board.get("board_bridges", []):
        rid = br.get("id")
        if not rid:
            continue
        resources[rid] = {
            "id": rid,
            "source_section": "board_bridges",
            "init_role": br.get("init_role") or "other",
            "device": br.get("device", rid),
            "dt_label": br.get("dt_label"),
            "dt_label_edge": br.get("dt_label_edge"),
            "dt_label_by_branch": br.get("dt_label_by_branch") or {},
            "controller_ref": br.get("controller_ref"),
            "power_rail_ref": br.get("power_rail_ref"),
            "depends_on_refs": list(br.get("depends_on_refs", [])),
            "required_configs": list(br.get("required_configs", [])),
            "hardware_condition": br.get("hardware_condition"),
            "dtb_state": br.get("dtb_state"),
            "gpio_or_control": br.get("gpio_or_control"),
            "notes": br.get("notes"),
        }

    for ctrl in board.get("onboard_controls", []):
        rid = ctrl.get("id")
        if not rid:
            continue
        resources[rid] = {
            "id": rid,
            "source_section": "onboard_controls",
            "init_role": "other",
            "device": ctrl.get("label", rid),
            "dt_label": ctrl.get("dt_label"),
            "dt_label_edge": ctrl.get("dt_label_edge"),
            "dt_label_by_branch": ctrl.get("dt_label_by_branch") or {},
            "controller_ref": ctrl.get("controller_ref"),
            "power_rail_ref": None,
            "depends_on_refs": [],
            "required_configs": [],
            "hardware_condition": ctrl.get("active_state"),
            "dtb_state": None,
            "gpio_or_control": ctrl.get("gpio_or_node"),
            "notes": ctrl.get("notes"),
        }

    return resources


def _upstream_deps(res: Dict[str, Any]) -> List[str]:
    deps: List[str] = []
    if res.get("power_rail_ref"):
        deps.append(res["power_rail_ref"])
    for d in res.get("depends_on_refs", []):
        if d and d not in deps:
            deps.append(d)
    return deps


def validate_board_resource_graph(
    board: Dict[str, Any],
    valid_ctrls: Set[str],
    soc_known: bool,
    errors: List[str],
) -> None:
    """Validate cross-section resource @id uniqueness, dangling refs, and full-board DAG acyclicity."""
    ctx = board["_file"]
    seen_ids: Dict[str, str] = {}
    section_items = (
        ("onboard_occupied", board.get("onboard_occupied", [])),
        ("power_rails", board.get("power_rails", [])),
        ("board_clocks", board.get("board_clocks", [])),
        ("board_bridges", board.get("board_bridges", [])),
        ("onboard_controls", board.get("onboard_controls", [])),
    )
    for sec_name, items in section_items:
        for item in items:
            rid = item.get("id")
            if not rid:
                continue
            if rid in seen_ids:
                errors.append(
                    f"{ctx}: duplicate board resource id '{rid}' across '{seen_ids[rid]}' and '{sec_name}'"
                )
            else:
                seen_ids[rid] = sec_name

    resources = collect_board_resources(board)
    rail_ids = {r["id"] for r in board.get("power_rails", []) if r.get("id")}

    for rid, res in resources.items():
        cref = res.get("controller_ref")
        if cref and soc_known and cref not in valid_ctrls:
            errors.append(f"{ctx}: {res['source_section']} '{rid}' references unknown controller '{cref}'")
        prail = res.get("power_rail_ref")
        if prail:
            if prail not in rail_ids:
                errors.append(f"{ctx}: {res['source_section']} '{rid}' power_rail_ref '{prail}' does not reference a <power_rails>/<rail>")
            if prail == rid:
                errors.append(f"{ctx}: {res['source_section']} '{rid}' power_rail_ref cannot self-reference")
        for dep in res.get("depends_on_refs", []):
            if dep not in resources:
                errors.append(f"{ctx}: {res['source_section']} '{rid}' depends_on_refs references unknown resource '{dep}'")
            elif dep == rid:
                errors.append(f"{ctx}: {res['source_section']} '{rid}' depends_on_refs cannot self-reference")

    # Full-board Kahn cycle detection over directed edges dep -> rid
    in_degree: Dict[str, int] = {rid: 0 for rid in resources}
    adj: Dict[str, List[str]] = {rid: [] for rid in resources}
    for rid, res in resources.items():
        for dep in _upstream_deps(res):
            if dep in resources and dep != rid:
                adj[dep].append(rid)
                in_degree[rid] += 1

    queue = [rid for rid, deg in in_degree.items() if deg == 0]
    visited = 0
    while queue:
        cur = queue.pop()
        visited += 1
        for nxt in adj[cur]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)

    if visited != len(resources):
        cyclic = sorted(rid for rid, deg in in_degree.items() if deg > 0)
        errors.append(f"{ctx}: cycle detected in board resource dependency DAG involving {cyclic}")


def _kahn_order(subset_ids: Set[str], resources: Dict[str, Dict[str, Any]]) -> List[str]:
    in_degree: Dict[str, int] = {rid: 0 for rid in subset_ids}
    adj: Dict[str, List[str]] = {rid: [] for rid in subset_ids}
    for rid in subset_ids:
        for dep in _upstream_deps(resources[rid]):
            if dep in subset_ids and dep != rid:
                adj[dep].append(rid)
                in_degree[rid] += 1

    heap: List[Tuple[int, str]] = [
        (_core.INIT_ROLE_RANK.get(resources[rid].get("init_role", "other"), 9), rid)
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
                heapq.heappush(heap, (_core.INIT_ROLE_RANK.get(resources[nxt].get("init_role", "other"), 9), nxt))

    # Defensive fallback if an unvalidated synthetic fixture has a cycle
    if len(ordered) < len(subset_ids):
        for rid in sorted(subset_ids - set(ordered)):
            ordered.append(rid)
    return ordered


def _collect_seed_ids(
    filtered_conns_info: List[Tuple[Dict[str, Any], bool]],
    resources: Dict[str, Dict[str, Any]],
) -> Set[str]:
    seeds: Set[str] = set()
    for conn, pin_filtered in filtered_conns_info:
        # 1. connector/@prerequisite_refs
        for rid in conn.get("prerequisite_refs", []):
            if rid in resources:
                seeds.add(rid)

        # 2. connector/power_rails/rail/@rail_ref
        for rail in conn.get("power_rails", []):
            rref = rail.get("rail_ref")
            if rref and rref in resources:
                seeds.add(rref)

        # 3. retained active_path_constraints/constraint/@board_resource_ref
        if pin_filtered and conn.get("header_pins"):
            retained_ac_refs = {
                p["active_path_constraint_ref"]
                for p in conn.get("header_pins", [])
                if p.get("active_path_constraint_ref")
            }
            retained_acs = [
                ac for ac in conn.get("active_path_constraints", []) if ac.get("id") in retained_ac_refs
            ]
        else:
            retained_acs = conn.get("active_path_constraints", [])
        for ac in retained_acs:
            for rid in ac.get("board_resource_ref", []):
                if rid in resources:
                    seeds.add(rid)

        # 4. retained header_pins/fpc_pins/control_signals/@expander_ref matching a board resource @id
        for pin in conn.get("header_pins", []):
            eref = pin.get("expander_ref")
            if eref and eref in resources:
                seeds.add(eref)
        fpc = conn.get("fpc_spec") or {}
        for fp in fpc.get("fpc_pins", []):
            eref = fp.get("expander_ref")
            if eref and eref in resources:
                seeds.add(eref)
        for sig in fpc.get("control_signals", []):
            eref = sig.get("expander_ref")
            if eref and eref in resources:
                seeds.add(eref)
        slot = conn.get("slot_spec") or {}
        for sig in slot.get("control_signals", []):
            eref = sig.get("expander_ref")
            if eref and eref in resources:
                seeds.add(eref)
        port = conn.get("port_spec") or {}
        for sig in port.get("control_signals", []):
            eref = sig.get("expander_ref")
            if eref and eref in resources:
                seeds.add(eref)

        # 5. fpc_spec|slot_spec/buses/bus|port_spec/@clock_ref
        if fpc.get("clock_ref") and fpc["clock_ref"] in resources:
            seeds.add(fpc["clock_ref"])
        for bus in slot.get("buses", []):
            if bus.get("clock_ref") and bus["clock_ref"] in resources:
                seeds.add(bus["clock_ref"])
        if port.get("clock_ref") and port["clock_ref"] in resources:
            seeds.add(port["clock_ref"])

    return seeds


def _format_prereq_item(res: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "id": res["id"],
        "source_section": res["source_section"],
        "init_role": res["init_role"],
        "device": res["device"],
    }
    for key in (
        "dt_label",
        "dt_label_edge",
        "controller_ref",
        "hardware_condition",
        "dtb_state",
        "gpio_or_control",
        "notes",
    ):
        val = res.get(key)
        if val:
            out[key] = val
    if res.get("dt_label_by_branch"):
        out["dt_label_by_branch"] = res["dt_label_by_branch"]
    deps = _upstream_deps(res)
    out["depends_on"] = deps
    if res.get("required_configs"):
        out["required_configs"] = list(res["required_configs"])
    return out


def _format_prereq_summary_item(res: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "id": res["id"],
        "init_role": res["init_role"],
        "device": res["device"],
    }
    for key in ("dt_label", "hardware_condition", "dtb_state", "gpio_or_control"):
        val = res.get(key)
        if val:
            out[key] = val
    if res.get("dt_label_by_branch"):
        out["dt_label_by_branch"] = res["dt_label_by_branch"]
    deps = _upstream_deps(res)
    if deps:
        out["depends_on"] = deps
    return out


def expand_prerequisites(
    board: Dict[str, Any],
    filtered_conns_info: List[Tuple[Dict[str, Any], bool]],
    *,
    max_depth: int = MAX_PREREQ_DEPTH,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Set[str], Set[str]]:
    """Bounded BFS (max_depth=4) + Kahn topological sort for board prerequisites.

    Returns (prerequisites, prerequisite_summary, upstream_ctrl_refs, required_configs).
    """
    resources = collect_board_resources(board)
    seeds = _collect_seed_ids(filtered_conns_info, resources)
    if not seeds:
        return [], [], set(), set()

    visited: Set[str] = set()
    frontier: List[Tuple[str, int]] = [(sid, 0) for sid in sorted(seeds)]
    for sid in seeds:
        visited.add(sid)

    idx = 0
    while idx < len(frontier):
        cur_id, depth = frontier[idx]
        idx += 1
        if depth >= max_depth:
            continue
        for dep in _upstream_deps(resources[cur_id]):
            if dep in resources and dep not in visited:
                visited.add(dep)
                frontier.append((dep, depth + 1))

    ordered_ids = _kahn_order(visited, resources)
    prerequisites = [_format_prereq_item(resources[rid]) for rid in ordered_ids]
    summary = [_format_prereq_summary_item(resources[rid]) for rid in ordered_ids]
    upstream_ctrls = {
        resources[rid]["controller_ref"]
        for rid in ordered_ids
        if resources[rid].get("controller_ref")
    }
    req_configs = {
        cfg
        for rid in ordered_ids
        for cfg in resources[rid].get("required_configs", [])
    }
    return prerequisites, summary, upstream_ctrls, req_configs


def build_prerequisite_summary(
    board: Dict[str, Any],
    filtered_conns_info: List[Tuple[Dict[str, Any], bool]],
) -> List[Dict[str, Any]]:
    """Return lightweight upstream-ordered prerequisite summary for --fields pins."""
    _prereqs, summary, _ctrls, _cfgs = expand_prerequisites(board, filtered_conns_info)
    return summary


def build_power_shape(board: Dict[str, Any]) -> Dict[str, Any]:
    """Project application-relevant DVFS and switched peripheral rails only (AD-11)."""
    dvfs_rails: List[Dict[str, Any]] = []
    switched_rails: List[Dict[str, Any]] = []
    for rail in board.get("power_rails", []):
        cat = rail.get("category")
        if cat == "dvfs":
            fields = ("id", "domain", "dt_label", "dt_label_edge", "dt_label_by_branch", "pmic_ref", "voltage_range_mv", "notes")
            dvfs_rails.append({k: rail[k] for k in fields if rail.get(k) not in (None, {}, [])})
        elif cat == "peripheral_switched":
            fields = (
                "id",
                "dt_label",
                "dt_label_edge",
                "dt_label_by_branch",
                "voltage",
                "enable_gpio",
                "active_state",
                "suspend_policy",
                "shared_connectors",
                "notes",
            )
            switched_rails.append({k: rail[k] for k in fields if rail.get(k) not in (None, {}, [])})
    return {
        "dvfs_rails": dvfs_rails,
        "switched_peripheral_rails": switched_rails,
    }


def _add_pinctrl_entry(
    pinctrl_acc: Dict[Tuple[str, str], Dict[str, Any]],
    *,
    controller_ref: str,
    mux_group: str,
    pin_desc: str,
    phandles: Iterable[str],
) -> None:
    grp = pinctrl_acc.setdefault(
        (controller_ref, mux_group),
        {
            "controller_ref": controller_ref,
            "mux_group": mux_group,
            "pins": [],
            "dt_pinctrl_phandles": [],
            "_seen_pins": set(),
            "_seen_phandles": set(),
        },
    )
    if pin_desc not in grp["_seen_pins"]:
        grp["_seen_pins"].add(pin_desc)
        grp["pins"].append(pin_desc)
    for tok in phandles:
        if tok and tok not in grp["_seen_phandles"]:
            grp["_seen_phandles"].add(tok)
            grp["dt_pinctrl_phandles"].append(tok)


def overlay_matches_query(
    ov: Any,
    connector: Optional[str],
    interface: Optional[str],
    matched_conn_ids: Set[str],
) -> bool:
    """Return True if an available_overlays entry matches the active connector/interface scope."""
    if not connector and not interface:
        return True
    if isinstance(ov, str):
        return True
    if not isinstance(ov, dict):
        return True
    t_conns = ov.get("target_connectors", [])
    t_ifaces = ov.get("interfaces", [])
    if not t_conns and not t_ifaces:
        return True
    conn_ok = True
    if t_conns and "*" not in t_conns and "all" not in t_conns:
        if connector:
            conn_ok = connector in t_conns
        elif matched_conn_ids:
            conn_ok = bool(set(t_conns) & matched_conn_ids)
    iface_ok = True
    if interface and t_ifaces and "all" not in t_ifaces and "*" not in t_ifaces:
        iface_ok = interface in t_ifaces
    return conn_ok and iface_ok


def kernel_config_matches_query(
    cfg: Dict[str, Any],
    allowed_categories: Optional[Set[str]],
    prereq_required_configs: Set[str],
) -> bool:
    """Return True if a kernel_configs entry is core, uncategorized, matched, or required by prerequisites."""
    if cfg.get("name") in prereq_required_configs:
        return True
    if allowed_categories is None:
        return True
    cat = cfg.get("category")
    if not cat or cat == "core":
        return True
    return cat in allowed_categories


def allowed_kconfig_categories(
    interface: Optional[str],
    connector: Optional[str],
    matched_ifaces: Set[str],
) -> Optional[Set[str]]:
    """Compute allowed Kconfig categories (including companion bus/usb categories) for a DT query."""
    if interface:
        cats = set(INTERFACE_TO_KCONFIG_CATEGORIES.get(interface, ()))
        if interface in ("mipi_csi", "mipi_dsi", "pcie", "usb", "ethernet"):
            cats.add("bus")
        if interface == "dp":
            cats.update(("usb", "bus"))
        return cats
    if connector:
        cats = set()
        for iface_name in matched_ifaces:
            cats.update(INTERFACE_TO_KCONFIG_CATEGORIES.get(iface_name, ()))
            if iface_name in ("mipi_csi", "mipi_dsi", "pcie", "usb", "ethernet"):
                cats.add("bus")
            if iface_name == "dp":
                cats.update(("usb", "bus"))
        return cats
    return None


def _connector_interfaces_set(conn: Dict[str, Any]) -> Set[str]:
    c_ifaces = set(conn.get("interfaces", []))
    pin_ifaces = {
        a["interface"]
        for p in conn.get("header_pins", [])
        for a in p.get("iomux_alts", [])
        if a.get("interface")
    }
    bus_ifaces = {b["interface"] for b in (conn.get("slot_spec") or {}).get("buses", []) if b.get("interface")}
    return c_ifaces | pin_ifaces | bus_ifaces


def _project_image_dt_context(
    img_id: str,
    img: Dict[str, Any],
    *,
    connector: Optional[str],
    interface: Optional[str],
    matched_conn_ids: Set[str],
    allowed_categories: Optional[Set[str]],
    prereq_required_configs: Set[str],
    branch_disambiguation_required: bool,
) -> Dict[str, Any]:
    doc = img.get("dt_overlay_contract")
    doc_out: Optional[Dict[str, Any]] = None
    if isinstance(doc, dict):
        doc_out = dict(doc)
        av_ovs = doc.get("available_overlays", [])
        if connector or interface:
            doc_out["available_overlays"] = [
                ov for ov in av_ovs if overlay_matches_query(ov, connector, interface, matched_conn_ids)
            ]

    kcfgs = img.get("kernel_configs", [])
    if connector or interface:
        kcfgs_out = [
            cfg
            for cfg in kcfgs
            if kernel_config_matches_query(cfg, allowed_categories, prereq_required_configs)
        ]
    else:
        kcfgs_out = list(kcfgs)

    out: Dict[str, Any] = {
        "image_id": img_id,
        "branch": img.get("branch"),
        "kernel_version": img.get("kernel_version"),
        "fdt_file": img.get("fdt_file"),
        "overlay_prefix": img.get("overlay_prefix"),
        "dt_overlay_contract": doc_out,
        "kernel_configs": kcfgs_out,
        "branch_disambiguation_required": branch_disambiguation_required,
    }
    scope_note = (img.get("scope") or {}).get("note")
    if scope_note:
        out["scope_note"] = scope_note
    return out


def build_dt_shape(
    *,
    bdata: Dict[str, Any],
    soc_obj: Dict[str, Any],
    filtered_conns_info: List[Tuple[Dict[str, Any], bool]],
    matched_conn_ids: Set[str],
    dt_discrepancies: List[Dict[str, Any]],
    connector: Optional[str],
    interface: Optional[str],
    image: Optional[str],
) -> Dict[str, Any]:
    """Compute the 4-layer joint DT projection (pins + soc + board + image)."""
    soc_pads = {p["name"]: p for p in soc_obj.get("pads", [])}
    soc_ctrls = {c["id"]: c for c in soc_obj.get("controllers", [])}
    soc_pipelines = {p["id"]: p for p in soc_obj.get("pipelines", [])}

    direct_ctrl_ids: Set[str] = set()
    matched_pipeline_ids: Set[str] = set()
    pinctrl_acc: Dict[Tuple[str, str], Dict[str, Any]] = {}
    control_signals_out: List[Dict[str, Any]] = []
    matched_ifaces: Set[str] = set()

    conn_default_pinctrls: List[Tuple[str, str, List[str]]] = []

    def _collect_pad_alts(
        pad_name: Optional[str],
        pin_desc: str,
        *,
        allowed_ctrl: Optional[str] = None,
        allowed_iface: Optional[str] = None,
        fallback_pinctrl: bool = True,
    ) -> None:
        if not pad_name or pad_name not in soc_pads:
            return
        for alt in soc_pads[pad_name].get("alts", []):
            acref = alt.get("controller_ref")
            if not acref:
                continue
            if allowed_ctrl and acref != allowed_ctrl:
                continue
            if allowed_iface and alt.get("interface") != allowed_iface:
                continue
            direct_ctrl_ids.add(acref)
            mgrp = alt.get("mux_group")
            dt_pinctrl = alt.get("dt_pinctrl")
            if mgrp is not None or dt_pinctrl is not None:
                mgrp_key = mgrp or "default"
                phandles = dt_pinctrl.split() if dt_pinctrl else []
                sig_suffix = f"/{alt['signal']}" if alt.get("signal") else ""
                _add_pinctrl_entry(
                    pinctrl_acc,
                    controller_ref=acref,
                    mux_group=mgrp_key,
                    pin_desc=f"{pin_desc}({pad_name}:{alt['fn']}{sig_suffix})",
                    phandles=phandles,
                )
            elif fallback_pinctrl and alt.get("interface") == "gpio":
                # Keep GPIO pads with no mux_group out of pinctrl_groups to preserve clean mux_group output
                pass

    for conn, pin_filtered in filtered_conns_info:
        cid = conn["id"]
        matched_ifaces.update(_connector_interfaces_set(conn))

        for pin in conn.get("header_pins", []):
            cref = pin.get("controller_ref")
            if cref and (not interface or not pin_filtered or (soc_ctrls.get(cref) or {}).get("type") == interface):
                direct_ctrl_ids.add(cref)
            for alt in pin.get("iomux_alts", []):
                acref = alt.get("controller_ref")
                if acref and (not interface or not pin_filtered or alt.get("interface") == interface):
                    direct_ctrl_ids.add(acref)
            _collect_pad_alts(
                pin.get("soc_pad"),
                f"{cid}:{pin['number']}",
                allowed_iface=interface if (interface and pin_filtered) else None,
            )

        fpc = conn.get("fpc_spec")
        if fpc:
            if fpc.get("i2c_controller_ref"):
                direct_ctrl_ids.add(fpc["i2c_controller_ref"])
            for sc in fpc.get("secondary_controller_refs", []):
                direct_ctrl_ids.add(sc)
            for pid in fpc.get("pipeline_ref", []):
                matched_pipeline_ids.add(pid)
            for fp in fpc.get("fpc_pins", []):
                fcref = fp.get("controller_ref")
                if fcref:
                    direct_ctrl_ids.add(fcref)
                _collect_pad_alts(
                    fp.get("soc_pad"),
                    f"{cid}:{fp['number']}",
                    allowed_ctrl=fcref,
                    allowed_iface="gpio" if (not fcref and fp.get("role") == "gpio") else None,
                )
            for sig in fpc.get("control_signals", []):
                control_signals_out.append({"connector_ref": cid, **sig})
                _collect_pad_alts(sig.get("soc_pad"), f"{cid}:{sig['name']}", allowed_iface="gpio")
            if fpc.get("default_pinctrl") and fpc.get("i2c_controller_ref"):
                conn_default_pinctrls.append(
                    (fpc["i2c_controller_ref"], f"{cid}:fpc_default_pinctrl", fpc["default_pinctrl"])
                )

        slot = conn.get("slot_spec")
        if slot:
            buses = slot.get("buses", [])
            matching_buses = [b for b in buses if not interface or b.get("interface") == interface] or buses
            for bus in matching_buses:
                bcref = bus.get("controller_ref")
                if bcref:
                    direct_ctrl_ids.add(bcref)
                for sc in bus.get("secondary_controller_refs", []):
                    direct_ctrl_ids.add(sc)
                for pid in bus.get("pipeline_ref", []):
                    matched_pipeline_ids.add(pid)
                if bus.get("default_pinctrl") and bcref:
                    conn_default_pinctrls.append(
                        (bcref, f"{cid}:slot_default_pinctrl", bus["default_pinctrl"])
                    )
            for sig in slot.get("control_signals", []):
                control_signals_out.append({"connector_ref": cid, **sig})
                _collect_pad_alts(sig.get("soc_pad"), f"{cid}:{sig['name']}", allowed_iface="gpio")

        port = conn.get("port_spec")
        if port:
            pcref = port.get("controller_ref")
            if pcref:
                direct_ctrl_ids.add(pcref)
            for sc in port.get("secondary_controller_refs", []):
                direct_ctrl_ids.add(sc)
            for pid in port.get("pipeline_ref", []):
                matched_pipeline_ids.add(pid)
            if port.get("default_pinctrl") and pcref:
                conn_default_pinctrls.append(
                    (pcref, f"{cid}:port_default_pinctrl", port["default_pinctrl"])
                )
            for sig in port.get("control_signals", []):
                control_signals_out.append({"connector_ref": cid, **sig})
                _collect_pad_alts(sig.get("soc_pad"), f"{cid}:{sig['name']}", allowed_iface="gpio")

    # Insert connector-level default_pinctrl only when no pad-level entry already exists for that controller_ref,
    # then fall back to controller-level default_pinctrl ONLY for directly-matched controllers.
    existing_pinctrl_ctrls = {c for (c, _mg) in pinctrl_acc}
    for cref, pin_desc, phandles in conn_default_pinctrls:
        if cref not in existing_pinctrl_ctrls:
            _add_pinctrl_entry(
                pinctrl_acc,
                controller_ref=cref,
                mux_group="default",
                pin_desc=pin_desc,
                phandles=phandles,
            )
    existing_pinctrl_ctrls = {c for (c, _mg) in pinctrl_acc}
    for cref in sorted(direct_ctrl_ids):
        cobj = soc_ctrls.get(cref)
        if cobj and cobj.get("default_pinctrl") and cref not in existing_pinctrl_ctrls:
            _add_pinctrl_entry(
                pinctrl_acc,
                controller_ref=cref,
                mux_group="default",
                pin_desc=f"{cref}:bus_default",
                phandles=cobj["default_pinctrl"],
            )

    # Expand prerequisites (max_depth=4) and collect side-projections
    prerequisites, _prereq_summary, upstream_ctrl_refs, prereq_required_configs = expand_prerequisites(
        bdata, filtered_conns_info
    )
    all_ctrl_ids = direct_ctrl_ids | upstream_ctrl_refs

    ctrl_fields = (
        "id",
        "type",
        "mmio",
        "compatible",
        "dt_label",
        "dt_label_edge",
        "dt_label_by_branch",
        "dt_binding_notes",
        "default_pinctrl",
        "dma",
        "max_freq_hz",
    )
    dt_controllers = [
        {k: c[k] for k in ctrl_fields if c.get(k) not in (None, {}, [])}
        for c in soc_obj.get("controllers", [])
        if c["id"] in all_ctrl_ids
    ]

    # Pipelines projection
    board_images = bdata.get("images", {})
    selected_branch = board_images[image].get("branch") if (image and image in board_images) else None
    dt_pipelines: List[Dict[str, Any]] = []
    for p in soc_obj.get("pipelines", []):
        if p["id"] in matched_pipeline_ids or (
            not matched_pipeline_ids and p.get("head_controller_ref") in direct_ctrl_ids
        ):
            if selected_branch and p.get("branch") and p["branch"] != selected_branch:
                continue
            p_out: Dict[str, Any] = {
                "id": p["id"],
                "interface": p["interface"],
                "head_controller_ref": p["head_controller_ref"],
                "stages": p.get("stages", []),
            }
            if p.get("branch"):
                p_out["branch"] = p["branch"]
            dt_pipelines.append(p_out)

    # Scarce slot allocations projection
    all_allocs = bdata.get("slot_allocations", [])
    if not connector and not interface:
        dt_slots = list(all_allocs)
    else:
        touched_pools: Set[str] = {
            a["pool"] for a in all_allocs if a.get("owner_connector_ref") in matched_conn_ids
        }
        check_ifaces = {interface} if interface else matched_ifaces
        if check_ifaces & {"mipi_dsi", "hdmi", "dp"}:
            touched_pools.add("vop2_vp")
        if ("pcie" in check_ifaces) or any("combphy" in pid for pid in matched_pipeline_ids):
            touched_pools.add("combphy")
        dt_slots = [a for a in all_allocs if a.get("pool") in touched_pools]

    # pinctrl_groups & mux_group_conflicts
    dt_pinctrl_groups: List[Dict[str, Any]] = []
    groups_by_ctrl: Dict[str, Dict[str, List[str]]] = {}
    for (cref, mgrp_key) in sorted(pinctrl_acc.keys()):
        raw_grp = pinctrl_acc[(cref, mgrp_key)]
        dt_pinctrl_groups.append(
            {
                "controller_ref": raw_grp["controller_ref"],
                "mux_group": raw_grp["mux_group"],
                "pins": raw_grp["pins"],
                "dt_pinctrl_phandles": raw_grp["dt_pinctrl_phandles"],
            }
        )
        groups_by_ctrl.setdefault(cref, {})[mgrp_key] = raw_grp["pins"]

    mux_group_conflicts: List[Dict[str, Any]] = []
    for cref in sorted(groups_by_ctrl.keys()):
        mgrps = sorted(mg for mg in groups_by_ctrl[cref].keys() if mg != "default")
        if len(mgrps) >= 2:
            mux_group_conflicts.append(
                {
                    "controller_ref": cref,
                    "mux_groups": mgrps,
                    "pins_by_group": {mg: groups_by_ctrl[cref][mg] for mg in mgrps},
                    "warning": (
                        f"Controller '{cref}' exposes mutually exclusive mux_groups "
                        f"({', '.join(mgrps)}) across matched pins; do not mix pins from different mux_groups."
                    ),
                }
            )

    # board_resources projection
    prereq_ids = {pr["id"] for pr in prerequisites}
    conn_rail_refs = {
        r["rail_ref"]
        for conn, _ in filtered_conns_info
        for r in conn.get("power_rails", [])
        if r.get("rail_ref")
    }
    conn_clock_refs = set()
    for conn, _ in filtered_conns_info:
        if (conn.get("fpc_spec") or {}).get("clock_ref"):
            conn_clock_refs.add(conn["fpc_spec"]["clock_ref"])
        for b in (conn.get("slot_spec") or {}).get("buses", []):
            if b.get("clock_ref"):
                conn_clock_refs.add(b["clock_ref"])
        if (conn.get("port_spec") or {}).get("clock_ref"):
            conn_clock_refs.add(conn["port_spec"]["clock_ref"])

    occupied_nodes = [
        item
        for item in bdata.get("onboard_occupied", [])
        if item.get("id") in prereq_ids or item.get("controller_ref") in direct_ctrl_ids
    ]
    board_clocks = [
        clk
        for clk in bdata.get("board_clocks", [])
        if clk.get("id") in prereq_ids
        or clk.get("id") in conn_clock_refs
        or clk.get("controller_ref") in direct_ctrl_ids
    ]
    board_power_rails = [
        rail
        for rail in bdata.get("power_rails", [])
        if rail.get("id") in prereq_ids
        or rail.get("id") in conn_rail_refs
        or (
            rail.get("category") == "peripheral_switched"
            and matched_conn_ids
            and bool(set(rail.get("shared_connectors", "").split()) & matched_conn_ids)
        )
    ]
    board_resources = {
        "occupied_nodes": occupied_nodes,
        "board_clocks": board_clocks,
        "power_rails": board_power_rails,
        "control_signals": control_signals_out,
        "prerequisites": prerequisites,
    }

    # image_dt_context projection
    allowed_categories = allowed_kconfig_categories(interface, connector, matched_ifaces)

    branch_disambig = bool(not image and len(board_images) > 1)
    if image:
        image_dt_context: Any = _project_image_dt_context(
            image,
            board_images[image],
            connector=connector,
            interface=interface,
            matched_conn_ids=matched_conn_ids,
            allowed_categories=allowed_categories,
            prereq_required_configs=prereq_required_configs,
            branch_disambiguation_required=False,
        )
    else:
        image_dt_context = {
            iid: _project_image_dt_context(
                iid,
                img,
                connector=connector,
                interface=interface,
                matched_conn_ids=matched_conn_ids,
                allowed_categories=allowed_categories,
                prereq_required_configs=prereq_required_configs,
                branch_disambiguation_required=branch_disambig,
            )
            for iid, img in sorted(board_images.items())
        }

    out: Dict[str, Any] = {
        "controllers": dt_controllers,
        "pipelines": dt_pipelines,
        "slot_allocations": dt_slots,
        "pinctrl_groups": dt_pinctrl_groups,
        "mux_group_conflicts": mux_group_conflicts,
        "board_resources": board_resources,
        "image_dt_context": image_dt_context,
        "dt_discrepancies": dt_discrepancies,
    }
    if branch_disambig:
        out["branch_disambiguation_required"] = True
    return out
