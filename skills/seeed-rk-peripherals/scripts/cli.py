#!/usr/bin/env python3
"""Read-only runtime CLI for seeed-rk-peripherals: lookup and probe.

Python 3.9+ standard library only (zero third-party imports, zero hardware side effects).
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _core  # noqa: E402
import _dt_graph  # noqa: E402
from _probe import (  # noqa: E402
    ALLOWED_PROBE_COMMANDS,
    PROBE_PACKAGE_NAMES,
    collect_probe_snapshot,
)

TARGETED_MAX_BYTES = 15360
SUMMARY_MAX_BYTES = 40960


# ---------------------------------------------------------------------------
# Lookup helpers: compaction, interface/voltage matching
# ---------------------------------------------------------------------------


def _json_bytes(obj: Any) -> int:
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _dedupe_sources(sources: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen: Set[Tuple[str, str, str]] = set()
    out: List[Dict[str, Any]] = []
    for s in sources:
        key = (str(s.get("kind", "")), str(s.get("path_or_url", "")), str(s.get("locator", "")))
        if key not in seen:
            seen.add(key)
            out.append(s)
    return out


def _iter_envelope_connectors(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    conns: List[Dict[str, Any]] = []
    for container in (data, data.get("pins"), data.get("summary")):
        if isinstance(container, dict) and isinstance(container.get("connectors"), list):
            conns.extend(c for c in container["connectors"] if isinstance(c, dict))
    return conns


def _compact_response(
    envelope: Dict[str, Any],
    max_bytes: int,
    requested_interface: Optional[str],
    *,
    requested_connector: Optional[str] = None,
    matched_conn_ids: Optional[Set[str]] = None,
    protected_kconfigs: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """Compact response in contract.yaml 7-pass drop order without truncating protected fields.

    Drop order: non_requested_iomux_alts -> non_matching_overlays -> non_matching_kernel_configs
                -> bus_hint -> dt_binding_notes -> connector_notes -> prerequisite_notes
    Never truncate: sources, conflict_groups, active_path_constraints, ambiguous_candidates,
                    dt_label, dt_pinctrl, mux_group, root_compatible, pipeline_stages,
                    slot_allocations, power_rail_dt_label, builtin_env_key, prerequisite_chain
    """
    if _json_bytes(envelope) <= max_bytes:
        return envelope

    env = copy.deepcopy(envelope)
    data = env.get("data", {})
    conns = _iter_envelope_connectors(data)
    dropped: List[str] = []

    def _iter_img_ctxs() -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for container in (data, data.get("dt")):
            if not isinstance(container, dict):
                continue
            idc = container.get("image_dt_context")
            if isinstance(idc, dict):
                if "image_id" in idc:
                    out.append(idc)
                else:
                    for v in idc.values():
                        if isinstance(v, dict):
                            out.append(v)
        return out

    # Pass 1: non_requested_iomux_alts
    for conn in conns:
        for pin in conn.get("header_pins", []):
            alts = pin.get("iomux_alts")
            if not isinstance(alts, list):
                continue
            if requested_interface:
                kept = [a for a in alts if a.get("interface") == requested_interface]
                if len(kept) != len(alts):
                    if kept:
                        pin["iomux_alts"] = kept
                    else:
                        pin.pop("iomux_alts", None)
            else:
                pin.pop("iomux_alts", None)
    dropped.append("non_requested_iomux_alts")
    data["_compacted_fields"] = list(dropped)
    if _json_bytes(env) <= max_bytes:
        return env

    # Pass 2: non_matching_overlays
    ov_changed = False
    m_cids = matched_conn_ids or set()
    for ic in _iter_img_ctxs():
        doc = ic.get("dt_overlay_contract")
        if isinstance(doc, dict) and isinstance(doc.get("available_overlays"), list):
            orig = doc["available_overlays"]
            kept = [
                ov
                for ov in orig
                if _dt_graph.overlay_matches_query(ov, requested_connector, requested_interface, m_cids)
            ]
            if len(kept) != len(orig):
                doc["available_overlays"] = kept
                ov_changed = True
    if ov_changed:
        dropped.append("non_matching_overlays")
        data["_compacted_fields"] = list(dropped)
        if _json_bytes(env) <= max_bytes:
            return env

    # Pass 3: non_matching_kernel_configs
    kc_changed = False
    matched_ifaces: Set[str] = set()
    for c in conns:
        matched_ifaces.update(_connector_interfaces(c))
    allowed_cats = _dt_graph.allowed_kconfig_categories(
        requested_interface, requested_connector, matched_ifaces
    )
    prot_kcfg = protected_kconfigs or set()
    if allowed_cats is not None:
        for ic in _iter_img_ctxs():
            kcfgs = ic.get("kernel_configs")
            if isinstance(kcfgs, list):
                kept = [
                    cfg
                    for cfg in kcfgs
                    if _dt_graph.kernel_config_matches_query(cfg, allowed_cats, prot_kcfg)
                ]
                if len(kept) != len(kcfgs):
                    ic["kernel_configs"] = kept
                    kc_changed = True
    if kc_changed:
        dropped.append("non_matching_kernel_configs")
        data["_compacted_fields"] = list(dropped)
        if _json_bytes(env) <= max_bytes:
            return env

    # Pass 4: bus_hint
    for conn in conns:
        for pin in conn.get("header_pins", []):
            pin.pop("bus_hint", None)
        for bus in (conn.get("slot_spec") or {}).get("buses", []):
            if isinstance(bus, dict):
                bus.pop("bus_hint", None)
    dropped.append("bus_hint")
    data["_compacted_fields"] = list(dropped)
    if _json_bytes(env) <= max_bytes:
        return env

    # Pass 5: dt_binding_notes
    for container in (data, data.get("dt")):
        if isinstance(container, dict) and isinstance(container.get("controllers"), list):
            for ctrl in container["controllers"]:
                if isinstance(ctrl, dict):
                    ctrl.pop("dt_binding_notes", None)
    dropped.append("dt_binding_notes")
    data["_compacted_fields"] = list(dropped)
    if _json_bytes(env) <= max_bytes:
        return env

    # Pass 6: connector_notes
    for conn in conns:
        conn.pop("connector_notes", None)
        for pin in conn.get("header_pins", []):
            pin.pop("notes", None)
        for fp in (conn.get("fpc_spec") or {}).get("fpc_pins", []):
            if isinstance(fp, dict):
                fp.pop("notes", None)
        for bus in (conn.get("slot_spec") or {}).get("buses", []):
            if isinstance(bus, dict):
                bus.pop("notes", None)
        if isinstance(conn.get("port_spec"), dict):
            conn["port_spec"].pop("notes", None)
    dropped.append("connector_notes")
    data["_compacted_fields"] = list(dropped)
    if _json_bytes(env) <= max_bytes:
        return env

    # Pass 7: prerequisite_notes (never drop prerequisites entries themselves)
    prereq_notes_dropped = False
    for container in (data, data.get("dt")):
        if isinstance(container, dict) and isinstance(container.get("board_resources"), dict):
            br = container["board_resources"]
            for sec in ("prerequisites", "occupied_nodes", "board_clocks", "power_rails", "control_signals"):
                for item in br.get(sec, []):
                    if isinstance(item, dict):
                        if "notes" in item:
                            item.pop("notes", None)
                            prereq_notes_dropped = True
                        if sec == "occupied_nodes" and "reason" in item:
                            item.pop("reason", None)
                            prereq_notes_dropped = True
    for ic in _iter_img_ctxs():
        for cfg in ic.get("kernel_configs", []):
            if isinstance(cfg, dict) and "note" in cfg:
                cfg.pop("note", None)
                prereq_notes_dropped = True
    if prereq_notes_dropped:
        dropped.append("prerequisite_notes")
        data["_compacted_fields"] = list(dropped)
        if _json_bytes(env) <= max_bytes:
            return env

    if _json_bytes(env) > max_bytes:
        data["_budget_notice"] = (
            f"Payload still exceeds {max_bytes} bytes after dropping {dropped}; "
            "narrow query with --connector or --interface. Protected fields were not truncated."
        )
    return env


def _connector_interfaces(conn: Dict[str, Any]) -> Set[str]:
    c_ifaces = set(conn.get("interfaces", []))
    pin_ifaces = {
        a["interface"]
        for p in conn.get("header_pins", [])
        for a in p.get("iomux_alts", [])
        if a.get("interface")
    }
    bus_ifaces = {b["interface"] for b in (conn.get("slot_spec") or {}).get("buses", []) if b.get("interface")}
    return c_ifaces | pin_ifaces | bus_ifaces


def _connector_signal_voltages(
    conn: Dict[str, Any], target_interfaces: Optional[Set[str]] = None
) -> List[float]:
    pin_volts: List[float] = []
    iface_volts: List[float] = []
    for pin in conn.get("header_pins", []):
        if pin.get("default_state") in ("power", "gnd", "nc_by_default"):
            continue
        if pin.get("endpoint_kind") in ("power", "gnd", "nc"):
            continue
        p_volts = _core.parse_voltage_values(pin.get("voltage"))
        pin_volts.extend(p_volts)
        if target_interfaces and ({a.get("interface") for a in pin.get("iomux_alts", [])} & target_interfaces):
            iface_volts.extend(p_volts)

    for fp in (conn.get("fpc_spec") or {}).get("fpc_pins", []):
        if fp.get("role") in ("power", "gnd"):
            continue
        fp_volts = _core.parse_voltage_values(fp.get("voltage"))
        pin_volts.extend(fp_volts)
        if target_interfaces and fp.get("role") in target_interfaces:
            iface_volts.extend(fp_volts)

    if iface_volts:
        return sorted(set(iface_volts))
    if pin_volts:
        return sorted(set(pin_volts))
    return sorted(set(_core.parse_voltage_values(conn.get("voltage_nominal"))))


def _check_voltage_conflict(
    periph: Dict[str, Any], connectors: List[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    elec = periph.get("electrical", {})
    p_nom = _core.parse_voltage_values(elec.get("logic_voltage_nominal"))
    if not p_nom:
        return None
    p_min = _core.parse_voltage_values(elec.get("logic_voltage_min"))
    p_max = _core.parse_voltage_values(elec.get("logic_voltage_max"))
    low = min(p_min) if p_min else min(p_nom) - 0.15
    high = max(p_max) if p_max else max(p_nom) + 0.15
    periph_ifaces = set(periph.get("interfaces", [])) or None

    conflicts: List[Dict[str, Any]] = []
    checked = 0
    for conn in connectors:
        c_volts = _connector_signal_voltages(conn, periph_ifaces)
        if not c_volts:
            continue
        checked += 1
        if not any(low <= v <= high for v in c_volts):
            conflicts.append(
                {
                    "connector_id": conn["id"],
                    "connector_logic_voltages_v": c_volts,
                    "peripheral_id": periph["id"],
                    "peripheral_logic_voltage": elec.get("logic_voltage_nominal"),
                    "peripheral_allowed_range_v": [round(low, 2), round(high, 2)],
                }
            )
    if conflicts and checked > 0 and len(conflicts) == checked:
        return {"reason": "logic_voltage_mismatch", "conflicts": conflicts}
    return None


def _pin_matches_interface(
    pin: Dict[str, Any],
    interface: str,
    soc_pads: Dict[str, Dict[str, Any]],
    soc_ctrls: Dict[str, Dict[str, Any]],
) -> bool:
    if any(alt.get("interface") == interface for alt in pin.get("iomux_alts", [])):
        return True
    cref = pin.get("controller_ref")
    if cref and (soc_ctrls.get(cref) or {}).get("type") == interface:
        return True
    pad_name = pin.get("soc_pad")
    if pad_name and pad_name in soc_pads:
        if any(alt.get("interface") == interface for alt in soc_pads[pad_name].get("alts", [])):
            return True
    return False


def _filter_connector_pins(
    conn: Dict[str, Any],
    interface: Optional[str],
    soc_pads: Dict[str, Dict[str, Any]],
    soc_ctrls: Dict[str, Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    """Return a non-mutating copy of conn with header_pins filtered to interface when matched."""
    conn_copy = copy.deepcopy(conn)
    header_pins = conn_copy.get("header_pins")
    if not interface or not header_pins:
        return conn_copy, False

    matched_nums = {
        p["number"] for p in header_pins if _pin_matches_interface(p, interface, soc_pads, soc_ctrls)
    }
    if not matched_nums:
        # Connector matched at connector level only (e.g. j9-fan for 'fan'); keep all pins.
        return conn_copy, False

    shared_cgs = {
        p["conflict_group_ref"]
        for p in header_pins
        if p["number"] in matched_nums and p.get("conflict_group_ref")
    }
    conn_copy["header_pins"] = [
        p
        for p in header_pins
        if (
            p["number"] in matched_nums
            or p.get("default_state") in ("power", "gnd")
            or p.get("endpoint_kind") in ("power", "gnd")
            or p.get("conflict_group_ref") in shared_cgs
        )
    ]
    return conn_copy, True


# DT projection delegated to _dt_graph.py (zero regex controller scraping)


def _filter_connectors(
    connectors: List[Dict[str, Any]], connector_id: Optional[str], interface: Optional[str]
) -> List[Dict[str, Any]]:
    return [
        c
        for c in connectors
        if (not connector_id or c["id"] == connector_id)
        and (not interface or interface in _connector_interfaces(c))
    ]


# ---------------------------------------------------------------------------
# Lookup pipeline: _LookupCtx + 10 module-level stage functions
# ---------------------------------------------------------------------------


@dataclass
class _LookupCtx:
    catalog: Dict[str, Any]
    soc: Optional[str] = None
    board: Optional[str] = None
    revision: Optional[str] = None
    connector: Optional[str] = None
    interface: Optional[str] = None
    peripheral: Optional[str] = None
    stack: Optional[str] = None
    image: Optional[str] = None
    fields: str = "summary"

    # Progressive resolution state populated across stages
    bid: str = ""
    bdata: Dict[str, Any] = field(default_factory=dict)
    board_soc: str = ""
    selected_rev: str = ""
    rev_data: Dict[str, Any] = field(default_factory=dict)
    periph_obj: Optional[Dict[str, Any]] = None
    peripheral_unknown: bool = False
    stack_obj: Optional[Dict[str, Any]] = None
    matched_conns: List[Dict[str, Any]] = field(default_factory=list)
    matched_conn_ids: Set[str] = field(default_factory=set)
    compat_conns: List[Dict[str, Any]] = field(default_factory=list)
    sources: List[Dict[str, Any]] = field(default_factory=list)
    related_topics: List[str] = field(default_factory=list)
    conflict_groups: List[Dict[str, Any]] = field(default_factory=list)
    dt_discrepancies: List[Dict[str, Any]] = field(default_factory=list)
    verified_records: List[Dict[str, Any]] = field(default_factory=list)
    exclusion_hits: List[Dict[str, Any]] = field(default_factory=list)
    interface_incompatible: bool = False
    prereq_required_configs: Set[str] = field(default_factory=set)

    @property
    def boards(self) -> Dict[str, Any]:
        return self.catalog.get("boards", {})

    @property
    def socs(self) -> Dict[str, Any]:
        return self.catalog.get("socs", {})

    @property
    def peripherals(self) -> Dict[str, Any]:
        return self.catalog.get("peripherals", {})

    @property
    def stacks(self) -> Dict[str, Any]:
        return self.catalog.get("stacks", {})

    @property
    def conn_index(self) -> List[Dict[str, Any]]:
        return self.catalog.get("connectors_index", [])

    def envelope(
        self,
        *,
        status: str,
        support_state: str,
        scope: Dict[str, Any],
        block_actions: Optional[List[str]] = None,
        ambiguous_candidates: Optional[List[Any]] = None,
        minimal_discriminating_check: Optional[str] = None,
        sources: Optional[List[Dict[str, Any]]] = None,
        related_topics: Optional[List[str]] = None,
        data: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        env = {
            "status": status,
            "support_state": support_state,
            "scope": scope,
            "block_actions": block_actions or [],
            "ambiguous_candidates": ambiguous_candidates or [],
            "minimal_discriminating_check": minimal_discriminating_check,
            "sources": _dedupe_sources(sources if sources is not None else self.sources),
            "related_topics": sorted(set(related_topics if related_topics is not None else self.related_topics)),
            "data": data if data is not None else {},
        }
        is_targeted = bool(
            self.interface
            or self.peripheral
            or self.stack
            or self.fields in ("power", "system-traits", "occupied", "verification")
        )
        return _compact_response(
            env,
            TARGETED_MAX_BYTES if is_targeted else SUMMARY_MAX_BYTES,
            self.interface,
            requested_connector=self.connector,
            matched_conn_ids=self.matched_conn_ids,
            protected_kconfigs=self.prereq_required_configs,
        )


def _stage_check_unknown_board(ctx: _LookupCtx) -> Optional[Dict[str, Any]]:
    if not ctx.board or ctx.board in ctx.boards:
        return None
    sibling_notes: List[Dict[str, Any]] = []
    sources: List[Dict[str, Any]] = []
    for bid in sorted(ctx.boards.keys()):
        bdata = ctx.boards[bid]
        for nat in _dt_graph.effective_not_applicable_to(ctx.boards, bid):
            if nat.get("board") == ctx.board:
                sibling_notes.append(
                    {
                        "archived_board": bid,
                        "excluded_sibling": ctx.board,
                        "reason": nat.get("reason", "Explicitly isolated sibling board (INV-5)"),
                    }
                )
                sources.extend(bdata.get("sources", []))
    return ctx.envelope(
        status="not_found",
        support_state="unverified",
        scope={"soc": ctx.soc or "", "board": ctx.board, "revision": ctx.revision or "", "image": ctx.image},
        block_actions=["wiring", "power_on", "gpio_drive", "flash_write"] if sibling_notes else [],
        minimal_discriminating_check=(
            f"Board '{ctx.board}' is not archived and is explicitly isolated from archived sibling boards; "
            "do not extrapolate pinouts or system traits across sibling boards."
            if sibling_notes
            else f"Board '{ctx.board}' is not found in catalog. Check exact board id or run 'cli.py probe' on target."
        ),
        sources=sources,
        related_topics=[],
        data={"not_applicable_isolation": sibling_notes} if sibling_notes else {},
    )


def _stage_resolve_board_or_soc(ctx: _LookupCtx) -> Optional[Dict[str, Any]]:
    candidate_ids = (
        [ctx.board]
        if ctx.board
        else [
            bid
            for bid in sorted(ctx.boards.keys())
            if not ctx.soc or ctx.boards[bid]["identity"].get("soc_ref") == ctx.soc
        ]
    )

    if not ctx.board:
        is_pure_soc = bool(
            ctx.soc
            and ctx.soc in ctx.socs
            and not any((ctx.revision, ctx.connector, ctx.peripheral, ctx.stack, ctx.image))
            and ctx.fields == "summary"
        )
        if is_pure_soc:
            srec = ctx.socs[ctx.soc]
            isolated_siblings = sorted(
                {
                    nat["board"]
                    for bid in candidate_ids
                    for nat in _dt_graph.effective_not_applicable_to(ctx.boards, bid)
                    if nat.get("board")
                }
            )
            return ctx.envelope(
                status="ok",
                support_state="documented",
                scope={"soc": ctx.soc, "board": "", "revision": "", "image": None},
                sources=list(srec.get("sources", [])),
                related_topics=[],
                data={"soc": srec, "archived_boards": candidate_ids, "isolated_siblings": isolated_siblings},
            )

        if not candidate_ids:
            return ctx.envelope(
                status="not_found",
                support_state="unverified",
                scope={"soc": ctx.soc or "", "board": "", "revision": ctx.revision or "", "image": ctx.image},
                minimal_discriminating_check="Specify a valid --soc or --board from SUPPORT.md.",
                sources=[],
                related_topics=[],
            )

        has_siblings = any(_dt_graph.effective_not_applicable_to(ctx.boards, bid) for bid in candidate_ids)
        if len(candidate_ids) > 1 or has_siblings:
            candidates, sources = [], []
            for bid in candidate_ids:
                bdata = ctx.boards[bid]
                sources.extend(bdata.get("sources", []))
                candidates.append(
                    {
                        "board": bid,
                        "soc": bdata["identity"].get("soc_ref"),
                        "commercial_name": bdata["identity"].get("commercial_name"),
                        "revisions": sorted(bdata.get("revisions", {}).keys()),
                        "not_applicable_to": _dt_graph.effective_not_applicable_to(ctx.boards, bid),
                    }
                )
            return ctx.envelope(
                status="ambiguous_hard_block",
                support_state="unverified",
                scope={"soc": ctx.soc or "", "board": "", "revision": ctx.revision or "", "image": ctx.image},
                block_actions=["wiring", "power_on", "gpio_drive", "flash_write"],
                ambiguous_candidates=candidates,
                minimal_discriminating_check=(
                    "Board identity is omitted while sibling boards share this SoC or catalog. "
                    "Confirm exact --board from silkscreen or run 'cli.py probe' on target."
                ),
                sources=sources,
                related_topics=[],
            )

    ctx.bid = candidate_ids[0]
    ctx.bdata = ctx.boards[ctx.bid]
    ctx.board_soc = ctx.bdata["identity"]["soc_ref"]
    return None


def _stage_verify_board_soc(ctx: _LookupCtx) -> Optional[Dict[str, Any]]:
    if ctx.soc and ctx.soc != ctx.board_soc:
        return ctx.envelope(
            status="not_found",
            support_state="unverified",
            scope={"soc": ctx.soc, "board": ctx.bid, "revision": ctx.revision or "", "image": ctx.image},
            minimal_discriminating_check=f"Board '{ctx.bid}' uses SoC '{ctx.board_soc}', not '{ctx.soc}'.",
            sources=list(ctx.bdata.get("sources", [])),
            related_topics=[],
        )
    return None


def _stage_resolve_revision(ctx: _LookupCtx) -> Optional[Dict[str, Any]]:
    revisions_map = ctx.bdata.get("revisions", {})
    avail_revs = sorted(revisions_map.keys())
    needs_revision = ctx.fields in ("summary", "pins", "dt", "verification", "all") or bool(
        ctx.connector or ctx.interface or ctx.peripheral
    )

    if ctx.revision:
        if ctx.revision not in revisions_map:
            return ctx.envelope(
                status="not_found",
                support_state="unverified",
                scope={"soc": ctx.board_soc, "board": ctx.bid, "revision": ctx.revision, "image": ctx.image},
                block_actions=["wiring", "power_on", "gpio_drive"],
                ambiguous_candidates=[{"board": ctx.bid, "available_revisions": avail_revs}],
                minimal_discriminating_check=(
                    f"Revision '{ctx.revision}' not archived for '{ctx.bid}'. Available: {', '.join(avail_revs)}."
                ),
                sources=list(ctx.bdata.get("sources", [])),
                related_topics=[],
            )
        ctx.selected_rev = ctx.revision
    elif len(avail_revs) > 1 and needs_revision:
        rev_candidates = []
        sources = list(ctx.bdata.get("sources", []))
        for rv in avail_revs:
            rrec = revisions_map[rv]
            sources.extend(rrec.get("sources", []))
            conns_in_rev = _filter_connectors(rrec.get("connectors", []), ctx.connector, ctx.interface)
            rev_candidates.append(
                {
                    "board": ctx.bid,
                    "revision": rv,
                    "connectors": [
                        {
                            "id": c["id"],
                            "class": c["class"],
                            "voltage_nominal": c.get("voltage_nominal"),
                            "logic_voltages_v": _connector_signal_voltages(c),
                        }
                        for c in conns_in_rev
                    ],
                }
            )
        return ctx.envelope(
            status="ambiguous_hard_block",
            support_state="unverified",
            scope={"soc": ctx.board_soc, "board": ctx.bid, "revision": "", "image": ctx.image},
            block_actions=["wiring", "power_on", "gpio_drive"],
            ambiguous_candidates=rev_candidates,
            minimal_discriminating_check=(
                f"Multiple PCB revisions exist for '{ctx.bid}' ({', '.join(avail_revs)}). "
                "Read the PCB silkscreen revision label or run 'cli.py probe' on target before wiring."
            ),
            sources=sources,
            related_topics=[],
        )
    else:
        ctx.selected_rev = avail_revs[0] if len(avail_revs) == 1 else "*"

    ctx.rev_data = revisions_map.get(ctx.selected_rev, {}) if ctx.selected_rev != "*" else {}
    return None


def _stage_resolve_image_and_stack(ctx: _LookupCtx) -> Optional[Dict[str, Any]]:
    board_images = ctx.bdata.get("images", {})
    if ctx.image and ctx.image not in board_images:
        return ctx.envelope(
            status="not_found",
            support_state="unverified",
            scope={"soc": ctx.board_soc, "board": ctx.bid, "revision": ctx.selected_rev, "image": ctx.image},
            ambiguous_candidates=[{"available_images": sorted(board_images.keys())}],
            minimal_discriminating_check=f"Image '{ctx.image}' not archived for '{ctx.bid}'.",
            sources=list(ctx.bdata.get("sources", [])),
            related_topics=[],
        )

    if ctx.peripheral:
        if ctx.peripheral in ctx.peripherals:
            ctx.periph_obj = ctx.peripherals[ctx.peripheral]
        else:
            ctx.peripheral_unknown = True

    if ctx.stack:
        if ctx.stack not in ctx.stacks:
            return ctx.envelope(
                status="not_found",
                support_state="unverified",
                scope={"soc": ctx.board_soc, "board": ctx.bid, "revision": ctx.selected_rev, "image": ctx.image},
                minimal_discriminating_check=f"Stack '{ctx.stack}' is not archived in catalog.",
                sources=list(ctx.bdata.get("sources", [])),
                related_topics=[],
            )
        ctx.stack_obj = ctx.stacks[ctx.stack]
    elif ctx.periph_obj and ctx.periph_obj.get("software", {}).get("stack_ref"):
        ctx.stack_obj = ctx.stacks.get(ctx.periph_obj["software"]["stack_ref"])
    return None


def _stage_filter_connectors(ctx: _LookupCtx) -> Optional[Dict[str, Any]]:
    ctx.matched_conns = _filter_connectors(ctx.rev_data.get("connectors", []), ctx.connector, ctx.interface)
    ctx.matched_conn_ids = {c["id"] for c in ctx.matched_conns}
    if (ctx.connector or ctx.interface) and not ctx.matched_conns and ctx.fields not in ("power", "system-traits", "occupied"):
        return ctx.envelope(
            status="not_found",
            support_state="unverified",
            scope={"soc": ctx.board_soc, "board": ctx.bid, "revision": ctx.selected_rev, "image": ctx.image},
            minimal_discriminating_check=(
                f"No connector matched connector={ctx.connector!r} interface={ctx.interface!r} "
                f"on {ctx.bid} {ctx.selected_rev}."
            ),
            sources=list(ctx.bdata.get("sources", [])) + list(ctx.rev_data.get("sources", [])),
            related_topics=[],
        )
    return None


def _stage_collect_metadata(ctx: _LookupCtx) -> Optional[Dict[str, Any]]:
    ctx.sources = list(ctx.bdata.get("sources", [])) + list(ctx.rev_data.get("sources", []))
    board_images = ctx.bdata.get("images", {})
    if ctx.image and ctx.image in board_images:
        ctx.sources.extend(board_images[ctx.image].get("sources", []))
    elif ctx.fields in ("dt", "all"):
        for img in board_images.values():
            ctx.sources.extend(img.get("sources", []))
    if ctx.fields in ("dt", "all"):
        ctx.sources.extend(ctx.socs.get(ctx.board_soc, {}).get("sources", []))
    if ctx.periph_obj:
        ctx.sources.extend(ctx.periph_obj.get("sources", []))
    if ctx.stack_obj:
        ctx.sources.extend(ctx.stack_obj.get("sources", []))

    ctx.related_topics = [
        topic
        for ci in ctx.conn_index
        if ci["board"] == ctx.bid
        and (ctx.selected_rev == "*" or ci["revision"] == ctx.selected_rev)
        and (not ctx.matched_conn_ids or ci["connector_id"] in ctx.matched_conn_ids)
        for topic in ci.get("related_topics", [])
    ]
    ctx.conflict_groups = [
        cg
        for cg in ctx.rev_data.get("conflict_groups", [])
        if not ctx.matched_conn_ids or any(m.get("connector_ref") in ctx.matched_conn_ids for m in cg.get("members", []))
    ]
    ctx.dt_discrepancies = [
        d
        for d in ctx.rev_data.get("dt_discrepancies", [])
        if not ctx.matched_conn_ids or not d.get("connector_ref") or d.get("connector_ref") in ctx.matched_conn_ids
    ]
    return None


def _stage_match_verified_and_exclusions(ctx: _LookupCtx) -> Optional[Dict[str, Any]]:
    for v in ctx.bdata.get("verified_records", []):
        vb = v["binding"]
        if ctx.selected_rev != "*" and vb["revision"] != ctx.selected_rev:
            continue
        if ctx.matched_conn_ids and vb["connector_ref"] not in ctx.matched_conn_ids:
            continue
        if ctx.image and vb["image_ref"] != ctx.image:
            continue
        if ctx.peripheral and vb.get("peripheral_ref") != ctx.peripheral:
            continue
        if ctx.stack and vb.get("stack_ref") != ctx.stack:
            continue
        if ctx.interface:
            vpref = vb.get("peripheral_ref")
            if vpref and vpref in ctx.peripherals and ctx.interface not in set(ctx.peripherals[vpref].get("interfaces", [])):
                continue
        ctx.verified_records.append(v)
        ctx.sources.extend(v.get("sources", []))

    ctx.compat_conns = ctx.matched_conns
    if ctx.periph_obj:
        for ex in ctx.periph_obj.get("exclusions", []):
            if ex["board_ref"] != ctx.bid:
                continue
            if ex.get("revision") and ctx.selected_rev != "*" and ex["revision"] != ctx.selected_rev:
                continue
            if ex.get("connector_ref") and ctx.matched_conn_ids and ex["connector_ref"] not in ctx.matched_conn_ids:
                continue
            ctx.exclusion_hits.append(ex)

        periph_ifaces = set(ctx.periph_obj.get("interfaces", []))
        if ctx.matched_conns and periph_ifaces:
            iface_matching = [c for c in ctx.matched_conns if _connector_interfaces(c) & periph_ifaces]
            if not iface_matching:
                ctx.interface_incompatible = True
                ctx.exclusion_hits.append(
                    {
                        "board_ref": ctx.bid,
                        "connector_ref": ctx.connector or "*",
                        "reason": (
                            f"Peripheral '{ctx.periph_obj['id']}' requires interface(s) {sorted(periph_ifaces)}, "
                            "which are not exposed on the queried connector(s)."
                        ),
                    }
                )
            elif not ctx.connector:
                ctx.compat_conns = iface_matching
    return None


def _stage_check_voltage_conflict(ctx: _LookupCtx) -> Optional[Dict[str, Any]]:
    if not (ctx.periph_obj and ctx.compat_conns and not ctx.interface_incompatible):
        return None
    v_conflict = _check_voltage_conflict(ctx.periph_obj, ctx.compat_conns)
    if v_conflict is None:
        return None
    return ctx.envelope(
        status="ambiguous_hard_block",
        support_state="excluded" if ctx.exclusion_hits else "unverified",
        scope={"soc": ctx.board_soc, "board": ctx.bid, "revision": ctx.selected_rev, "image": ctx.image},
        block_actions=["wiring", "power_on", "gpio_drive"],
        ambiguous_candidates=v_conflict["conflicts"],
        minimal_discriminating_check=(
            f"Logic voltage conflict between peripheral '{ctx.periph_obj['id']}' "
            f"({ctx.periph_obj['electrical']['logic_voltage_nominal']}) and connector signal level. "
            "Verify logic voltage tolerance or add a level shifter before wiring/powering on."
        ),
        data={
            "connectors": ctx.compat_conns,
            "conflict_groups": ctx.conflict_groups,
            "peripheral": ctx.periph_obj,
        },
    )


def _stage_build_response(ctx: _LookupCtx) -> Dict[str, Any]:
    exact_verified = [
        v
        for v in ctx.verified_records
        if ctx.connector
        and ctx.image
        and v["binding"]["connector_ref"] == ctx.connector
        and v["binding"]["image_ref"] == ctx.image
        and (
            (ctx.peripheral is not None and v["binding"].get("peripheral_ref") == ctx.peripheral)
            or (ctx.peripheral is None and v["binding"].get("peripheral_ref") is None)
        )
    ]
    if ctx.exclusion_hits:
        support_state = "excluded"
    elif ctx.peripheral_unknown:
        support_state = "unverified"
    elif any(v.get("derived_state") == "validated" for v in exact_verified):
        support_state = "validated"
    elif any(v.get("derived_state") == "stale_needs_retest" for v in exact_verified):
        support_state = "stale_needs_retest"
    else:
        support_state = "documented"

    # Lazy shape computation: only build requested --fields shape(s)
    supported_fields = ("summary", "pins", "dt", "power", "system-traits", "occupied", "verification", "all")
    if ctx.fields not in supported_fields:
        raise ValueError(f"Unsupported --fields value: {ctx.fields}")

    need_all = ctx.fields == "all"
    filtered_conns_info: Optional[List[Tuple[Dict[str, Any], bool]]] = None
    soc_obj: Dict[str, Any] = {}

    def _get_filtered_conns() -> List[Tuple[Dict[str, Any], bool]]:
        nonlocal filtered_conns_info, soc_obj
        if filtered_conns_info is None:
            soc_obj = ctx.socs.get(ctx.board_soc, {})
            soc_pads = {p["name"]: p for p in soc_obj.get("pads", [])}
            soc_ctrls = {c["id"]: c for c in soc_obj.get("controllers", [])}
            filtered_conns_info = [
                _filter_connector_pins(c, ctx.interface, soc_pads, soc_ctrls) for c in ctx.matched_conns
            ]
        return filtered_conns_info

    def _build_summary() -> Dict[str, Any]:
        return {
            "connectors": [
                {
                    "id": c["id"],
                    "class": c["class"],
                    "label": c["label"],
                    "interfaces": c.get("interfaces", []),
                    "voltage_nominal": c.get("voltage_nominal"),
                    "power_rails": c.get("power_rails", []),
                    "active_path_constraints": c.get("active_path_constraints", []),
                    **({"connector_notes": c["connector_notes"]} if "connector_notes" in c else {}),
                }
                for c in ctx.matched_conns
            ],
            "onboard_controls": ctx.bdata.get("onboard_controls", []),
            "not_applicable_to": _dt_graph.effective_not_applicable_to(ctx.boards, ctx.bid),
        }

    def _build_pins() -> Dict[str, Any]:
        finfo = _get_filtered_conns()
        return {
            "connectors": [c for c, _ in finfo],
            "conflict_groups": ctx.conflict_groups,
            "dt_discrepancies": ctx.dt_discrepancies,
            "prerequisite_summary": _dt_graph.build_prerequisite_summary(ctx.bdata, finfo),
        }

    def _build_dt() -> Dict[str, Any]:
        finfo = _get_filtered_conns()
        dt_out = _dt_graph.build_dt_shape(
            bdata=ctx.bdata,
            soc_obj=soc_obj,
            filtered_conns_info=finfo,
            matched_conn_ids=ctx.matched_conn_ids,
            dt_discrepancies=ctx.dt_discrepancies,
            connector=ctx.connector,
            interface=ctx.interface,
            image=ctx.image,
        )
        ctx.prereq_required_configs = {
            cfg
            for pr in dt_out.get("board_resources", {}).get("prerequisites", [])
            for cfg in pr.get("required_configs", [])
        }
        return dt_out

    def _build_power() -> Dict[str, Any]:
        return _dt_graph.build_power_shape(ctx.bdata)

    def _build_occupied() -> Dict[str, Any]:
        return {
            "onboard_occupied": ctx.bdata.get("onboard_occupied", []),
            "onboard_controls": ctx.bdata.get("onboard_controls", []),
            "board_bridges": ctx.bdata.get("board_bridges", []),
        }

    def _build_verification() -> Dict[str, Any]:
        vt_obj = (
            ctx.verified_records[0].get("verification_transaction")
            if ctx.verified_records
            else (ctx.periph_obj.get("verification_transaction") if ctx.periph_obj else None)
        )
        return {
            "peripheral": ctx.periph_obj,
            "stack": ctx.stack_obj,
            "verification_transaction": vt_obj,
            "verified_records": ctx.verified_records,
        }

    if need_all:
        data_out: Dict[str, Any] = {
            "summary": _build_summary(),
            "pins": _build_pins(),
            "dt": _build_dt(),
            "power": _build_power(),
            "system_traits": ctx.bdata.get("system_traits", {}),
            "occupied": _build_occupied(),
            "verification": _build_verification(),
        }
    elif ctx.fields == "summary":
        data_out = _build_summary()
    elif ctx.fields == "pins":
        data_out = _build_pins()
    elif ctx.fields == "dt":
        data_out = _build_dt()
    elif ctx.fields == "power":
        data_out = _build_power()
    elif ctx.fields == "system-traits":
        data_out = dict(ctx.bdata.get("system_traits", {}))
    elif ctx.fields == "occupied":
        data_out = _build_occupied()
    else:
        data_out = _build_verification()

    if ctx.exclusion_hits:
        data_out["exclusions"] = ctx.exclusion_hits

    return ctx.envelope(
        status="ok",
        support_state=support_state,
        scope={"soc": ctx.board_soc, "board": ctx.bid, "revision": ctx.selected_rev, "image": ctx.image},
        block_actions=["wiring", "power_on", "gpio_drive"] if ctx.exclusion_hits else [],
        minimal_discriminating_check=(
            f"Peripheral '{ctx.peripheral}' is not in catalog; compare its datasheet against connector constraints."
            if ctx.peripheral_unknown
            else None
        ),
        data=data_out,
    )


_LOOKUP_STAGES: Tuple[Callable[[_LookupCtx], Optional[Dict[str, Any]]], ...] = (
    _stage_check_unknown_board,
    _stage_resolve_board_or_soc,
    _stage_verify_board_soc,
    _stage_resolve_revision,
    _stage_resolve_image_and_stack,
    _stage_filter_connectors,
    _stage_collect_metadata,
    _stage_match_verified_and_exclusions,
    _stage_check_voltage_conflict,
)


def run_lookup(
    catalog: Dict[str, Any],
    *,
    soc: Optional[str] = None,
    board: Optional[str] = None,
    revision: Optional[str] = None,
    connector: Optional[str] = None,
    interface: Optional[str] = None,
    peripheral: Optional[str] = None,
    stack: Optional[str] = None,
    image: Optional[str] = None,
    fields: str = "summary",
) -> Dict[str, Any]:
    """Deterministic scoped lookup executed as a linear stage pipeline."""
    ctx = _LookupCtx(
        catalog=catalog,
        soc=soc,
        board=board,
        revision=revision,
        connector=connector,
        interface=interface,
        peripheral=peripheral,
        stack=stack,
        image=image,
        fields=fields,
    )
    for stage in _LOOKUP_STAGES:
        result = stage(ctx)
        if result is not None:
            return result
    return _stage_build_response(ctx)


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cli.py",
        description="Read-only runtime hardware lookup and target board probe CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_lookup = sub.add_parser("lookup", help="Query scoped hardware facts from catalog.json")
    p_lookup.add_argument("--soc", default=None)
    p_lookup.add_argument("--board", default=None)
    p_lookup.add_argument("--revision", default=None)
    p_lookup.add_argument("--connector", default=None)
    p_lookup.add_argument("--interface", default=None, choices=_core.VALID_INTERFACES)
    p_lookup.add_argument("--peripheral", default=None)
    p_lookup.add_argument("--stack", default=None)
    p_lookup.add_argument("--image", default=None)
    p_lookup.add_argument(
        "--fields",
        default="summary",
        choices=("summary", "pins", "dt", "power", "system-traits", "occupied", "verification", "all"),
    )
    p_lookup.add_argument(
        "--skill-dir",
        default=str(SCRIPT_DIR.parent),
        help="Path to seeed-rk-peripherals skill root (defaults to parent of scripts/)",
    )

    p_probe = sub.add_parser("probe", help="Collect read-only snapshot on a Seeed RK target board")
    p_probe.add_argument("--timeout", type=int, default=10, help="Per-command timeout in seconds")
    p_probe.add_argument("--output", default=None, help="Optional file path to save JSON snapshot")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "lookup":
        try:
            catalog = _core.load_catalog(Path(args.skill_dir), allow_fallback=True)
        except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 1

        result = run_lookup(
            catalog,
            soc=args.soc,
            board=args.board,
            revision=args.revision,
            connector=args.connector,
            interface=args.interface,
            peripheral=args.peripheral,
            stack=args.stack,
            image=args.image,
            fields=args.fields,
        )
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        return 0

    if args.command == "probe":
        if args.timeout <= 0:
            print(json.dumps({"error": "--timeout must be positive"}, ensure_ascii=False), file=sys.stderr)
            return 2
        snapshot = collect_probe_snapshot(timeout=args.timeout)
        encoded = json.dumps(snapshot, ensure_ascii=False, indent=2)
        if args.output:
            out_path = Path(args.output)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(encoded + "\n", encoding="utf-8")
        print(encoded)
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
