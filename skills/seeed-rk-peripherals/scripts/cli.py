#!/usr/bin/env python3
"""Read-only runtime CLI for seeed-rk-peripherals: lookup and probe.

Python 3.9+ standard library only (zero third-party imports, zero hardware side effects).
"""

from __future__ import annotations

import argparse
import copy
import datetime
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _core  # noqa: E402

TARGETED_MAX_BYTES = 15360
SUMMARY_MAX_BYTES = 40960
ALLOWED_PROBE_COMMANDS = frozenset(("uname", "dpkg-query", "findmnt", "lsmod"))
PROBE_PACKAGE_NAMES = (
    "python3",
    "gpiod",
    "libgpiod2",
    "libgpiod3",
    "i2c-tools",
    "v4l-utils",
    "alsa-utils",
    "can-utils",
    "armbian-firmware",
)


def _json_bytes(obj: Any) -> int:
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _dedupe_sources(sources: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen: Set[Tuple[str, str, str]] = set()
    out: List[Dict[str, Any]] = []
    for s in sources:
        key = (
            str(s.get("kind", "")),
            str(s.get("path_or_url", "")),
            str(s.get("locator", "")),
        )
        if key not in seen:
            seen.add(key)
            out.append(s)
    return out


def _compact_response(
    envelope: Dict[str, Any],
    max_bytes: int,
    requested_interface: Optional[str],
) -> Dict[str, Any]:
    """Compact response in contract.yaml drop order without ever truncating protected fields.

    Drop order: non_requested_iomux_alts -> bus_hint -> connector_notes
    Never truncate: sources, conflict_groups, active_path_constraints, ambiguous_candidates
    """
    if _json_bytes(envelope) <= max_bytes:
        return envelope

    env = copy.deepcopy(envelope)
    data = env.get("data", {})

    def _iter_connectors(d: Dict[str, Any]) -> List[Dict[str, Any]]:
        conns: List[Dict[str, Any]] = []
        if isinstance(d.get("connectors"), list):
            conns.extend(c for c in d["connectors"] if isinstance(c, dict))
        if isinstance(d.get("pins"), dict) and isinstance(d["pins"].get("connectors"), list):
            conns.extend(c for c in d["pins"]["connectors"] if isinstance(c, dict))
        if isinstance(d.get("summary"), dict) and isinstance(d["summary"].get("connectors"), list):
            conns.extend(c for c in d["summary"]["connectors"] if isinstance(c, dict))
        return conns

    dropped: List[str] = []

    # Pass 1: non_requested_iomux_alts
    for conn in _iter_connectors(data):
        for pin in conn.get("header_pins", []):
            alts = pin.get("iomux_alts")
            if isinstance(alts, list):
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

    # Pass 2: bus_hint
    for conn in _iter_connectors(data):
        for pin in conn.get("header_pins", []):
            pin.pop("bus_hint", None)
        slot = conn.get("slot_spec")
        if isinstance(slot, dict):
            for bus in slot.get("buses", []):
                if isinstance(bus, dict):
                    bus.pop("bus_hint", None)
    dropped.append("bus_hint")
    data["_compacted_fields"] = list(dropped)
    if _json_bytes(env) <= max_bytes:
        return env

    # Pass 3: connector_notes
    for conn in _iter_connectors(data):
        conn.pop("connector_notes", None)
        for pin in conn.get("header_pins", []):
            pin.pop("notes", None)
        fpc = conn.get("fpc_spec")
        if isinstance(fpc, dict):
            for fp in fpc.get("fpc_pins", []):
                if isinstance(fp, dict):
                    fp.pop("notes", None)
        port = conn.get("port_spec")
        if isinstance(port, dict):
            port.pop("notes", None)
    dropped.append("connector_notes")
    data["_compacted_fields"] = dropped
    if _json_bytes(env) > max_bytes:
        data["_budget_notice"] = (
            f"Payload still exceeds {max_bytes} bytes after dropping {dropped}; "
            "narrow query with --connector or --interface. Protected fields were not truncated."
        )
    return env


def _connector_interfaces(conn: Dict[str, Any]) -> Set[str]:
    c_ifaces = set(conn.get("interfaces", []))
    pin_ifaces = {
        a.get("interface")
        for p in conn.get("header_pins", [])
        for a in p.get("iomux_alts", [])
        if a.get("interface")
    }
    bus_ifaces = {
        b.get("interface")
        for b in (conn.get("slot_spec") or {}).get("buses", [])
        if b.get("interface")
    }
    return c_ifaces | pin_ifaces | bus_ifaces


def _connector_signal_voltages(
    conn: Dict[str, Any],
    target_interfaces: Optional[Set[str]] = None,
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
        if target_interfaces:
            alt_ifaces = {a.get("interface") for a in pin.get("iomux_alts", []) if a.get("interface")}
            if alt_ifaces & target_interfaces:
                iface_volts.extend(p_volts)

    fpc = conn.get("fpc_spec")
    if isinstance(fpc, dict):
        for fp in fpc.get("fpc_pins", []):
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
    if conn.get("voltage_nominal"):
        return sorted(set(_core.parse_voltage_values(conn["voltage_nominal"])))
    return []


def _check_voltage_conflict(
    periph: Dict[str, Any],
    connectors: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    elec = periph.get("electrical", {})
    p_nom = _core.parse_voltage_values(elec.get("logic_voltage_nominal"))
    p_min = _core.parse_voltage_values(elec.get("logic_voltage_min"))
    p_max = _core.parse_voltage_values(elec.get("logic_voltage_max"))
    if not p_nom:
        return None
    low = min(p_min) if p_min else min(p_nom) - 0.15
    high = max(p_max) if p_max else max(p_nom) + 0.15
    periph_ifaces = set(periph.get("interfaces", []))

    conflicts: List[Dict[str, Any]] = []
    checked = 0
    for conn in connectors:
        c_volts = _connector_signal_voltages(conn, periph_ifaces or None)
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
        return {
            "reason": "logic_voltage_mismatch",
            "conflicts": conflicts,
        }
    return None


def _filter_connectors(
    connectors: List[Dict[str, Any]],
    connector_id: Optional[str],
    interface: Optional[str],
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for c in connectors:
        if connector_id and c["id"] != connector_id:
            continue
        if interface and interface not in _connector_interfaces(c):
            continue
        out.append(c)
    return out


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
    """Deterministic scoped lookup against catalog.json."""
    boards = catalog.get("boards", {})
    socs = catalog.get("socs", {})
    peripherals = catalog.get("peripherals", {})
    stacks = catalog.get("stacks", {})
    conn_index = catalog.get("connectors_index", [])

    def _envelope(
        *,
        status: str,
        support_state: str,
        scope: Dict[str, Any],
        block_actions: List[str],
        ambiguous_candidates: List[Any],
        minimal_discriminating_check: Optional[str],
        sources: List[Dict[str, Any]],
        related_topics: List[str],
        data: Dict[str, Any],
    ) -> Dict[str, Any]:
        env = {
            "status": status,
            "support_state": support_state,
            "scope": scope,
            "block_actions": block_actions,
            "ambiguous_candidates": ambiguous_candidates,
            "minimal_discriminating_check": minimal_discriminating_check,
            "sources": _dedupe_sources(sources),
            "related_topics": sorted(set(related_topics)),
            "data": data,
        }
        is_targeted = bool(
            interface
            or peripheral
            or stack
            or fields in ("system-traits", "occupied", "verification")
        )
        budget = TARGETED_MAX_BYTES if is_targeted else SUMMARY_MAX_BYTES
        return _compact_response(env, budget, interface)

    # Check if explicit --board is unknown (and whether it's a listed sibling board in not_applicable_to)
    if board and board not in boards:
        sibling_notes: List[Dict[str, Any]] = []
        sources: List[Dict[str, Any]] = []
        for bid, bdata in boards.items():
            for nat in bdata.get("identity", {}).get("not_applicable_to", []):
                if nat.get("board") == board:
                    sibling_notes.append(
                        {
                            "archived_board": bid,
                            "excluded_sibling": board,
                            "reason": nat.get("reason", "Explicitly isolated sibling board (INV-5)"),
                        }
                    )
                    sources.extend(bdata.get("sources", []))
        return _envelope(
            status="not_found",
            support_state="unverified",
            scope={"soc": soc or "", "board": board, "revision": revision or "", "image": image},
            block_actions=["wiring", "power_on", "gpio_drive", "flash_write"] if sibling_notes else [],
            ambiguous_candidates=[],
            minimal_discriminating_check=(
                f"Board '{board}' is not archived and is explicitly isolated from archived sibling boards; "
                "do not extrapolate pinouts or system traits across sibling boards."
                if sibling_notes
                else f"Board '{board}' is not found in catalog. Check exact board id or run 'cli.py probe' on target."
            ),
            sources=sources,
            related_topics=[],
            data={"not_applicable_isolation": sibling_notes} if sibling_notes else {},
        )

    # Filter candidate boards
    candidate_board_ids = sorted(boards.keys())
    if board:
        candidate_board_ids = [board]
    elif soc:
        candidate_board_ids = [
            bid for bid in candidate_board_ids if boards[bid]["identity"].get("soc_ref") == soc
        ]

    # Pure SoC-only lookup (AD-3): when --board is omitted and only --soc is queried at summary level
    if not board:
        is_pure_soc_query = bool(
            soc
            and soc in socs
            and not revision
            and not connector
            and not peripheral
            and not stack
            and not image
            and fields == "summary"
        )
        if is_pure_soc_query:
            srec = socs[soc]
            isolated_siblings = sorted(
                {
                    nat["board"]
                    for bid in candidate_board_ids
                    for nat in boards[bid].get("identity", {}).get("not_applicable_to", [])
                    if nat.get("board")
                }
            )
            return _envelope(
                status="ok",
                support_state="documented",
                scope={"soc": soc, "board": "", "revision": "", "image": None},
                block_actions=[],
                ambiguous_candidates=[],
                minimal_discriminating_check=None,
                sources=list(srec.get("sources", [])),
                related_topics=[],
                data={
                    "soc": srec,
                    "archived_boards": candidate_board_ids,
                    "isolated_siblings": isolated_siblings,
                },
            )

        if not candidate_board_ids:
            return _envelope(
                status="not_found",
                support_state="unverified",
                scope={"soc": soc or "", "board": "", "revision": revision or "", "image": image},
                block_actions=[],
                ambiguous_candidates=[],
                minimal_discriminating_check="Specify a valid --soc or --board from SUPPORT.md.",
                sources=[],
                related_topics=[],
                data={},
            )

        # Omitting --board when multiple boards OR any unarchived sibling boards exist -> hard block (INV-3 / INV-5 / AD-3)
        has_siblings = any(
            boards[bid].get("identity", {}).get("not_applicable_to") for bid in candidate_board_ids
        )
        if len(candidate_board_ids) > 1 or has_siblings:
            candidates = []
            sources = []
            for bid in candidate_board_ids:
                bdata = boards[bid]
                sources.extend(bdata.get("sources", []))
                candidates.append(
                    {
                        "board": bid,
                        "soc": bdata["identity"].get("soc_ref"),
                        "commercial_name": bdata["identity"].get("commercial_name"),
                        "revisions": sorted(bdata.get("revisions", {}).keys()),
                        "not_applicable_to": bdata["identity"].get("not_applicable_to", []),
                    }
                )
            return _envelope(
                status="ambiguous_hard_block",
                support_state="unverified",
                scope={"soc": soc or "", "board": "", "revision": revision or "", "image": image},
                block_actions=["wiring", "power_on", "gpio_drive", "flash_write"],
                ambiguous_candidates=candidates,
                minimal_discriminating_check=(
                    "Board identity is omitted while sibling boards share this SoC or catalog. "
                    "Confirm exact --board from silkscreen or run 'cli.py probe' on target."
                ),
                sources=sources,
                related_topics=[],
                data={},
            )

    bid = candidate_board_ids[0]
    bdata = boards[bid]
    board_soc = bdata["identity"]["soc_ref"]
    if soc and soc != board_soc:
        return _envelope(
            status="not_found",
            support_state="unverified",
            scope={"soc": soc, "board": bid, "revision": revision or "", "image": image},
            block_actions=[],
            ambiguous_candidates=[],
            minimal_discriminating_check=f"Board '{bid}' uses SoC '{board_soc}', not '{soc}'.",
            sources=list(bdata.get("sources", [])),
            related_topics=[],
            data={},
        )

    revisions_map = bdata.get("revisions", {})
    avail_revs = sorted(revisions_map.keys())
    needs_revision = fields in ("summary", "pins", "verification", "all") or bool(
        connector or interface or peripheral
    )

    if revision:
        if revision not in revisions_map:
            return _envelope(
                status="not_found",
                support_state="unverified",
                scope={"soc": board_soc, "board": bid, "revision": revision, "image": image},
                block_actions=["wiring", "power_on", "gpio_drive"],
                ambiguous_candidates=[{"board": bid, "available_revisions": avail_revs}],
                minimal_discriminating_check=(
                    f"Revision '{revision}' not archived for '{bid}'. Available: {', '.join(avail_revs)}."
                ),
                sources=list(bdata.get("sources", [])),
                related_topics=[],
                data={},
            )
        selected_rev = revision
    else:
        if len(avail_revs) > 1 and needs_revision:
            # Ambiguous revision hard block (E02-REQ-05 / INV-3)
            rev_candidates = []
            sources = list(bdata.get("sources", []))
            for rv in avail_revs:
                rrec = revisions_map[rv]
                sources.extend(rrec.get("sources", []))
                conns_in_rev = _filter_connectors(rrec.get("connectors", []), connector, interface)
                rev_candidates.append(
                    {
                        "board": bid,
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
            return _envelope(
                status="ambiguous_hard_block",
                support_state="unverified",
                scope={"soc": board_soc, "board": bid, "revision": "", "image": image},
                block_actions=["wiring", "power_on", "gpio_drive"],
                ambiguous_candidates=rev_candidates,
                minimal_discriminating_check=(
                    f"Multiple PCB revisions exist for '{bid}' ({', '.join(avail_revs)}). "
                    "Read the PCB silkscreen revision label or run 'cli.py probe' on target before wiring."
                ),
                sources=sources,
                related_topics=[],
                data={},
            )
        selected_rev = avail_revs[0] if len(avail_revs) == 1 else "*"

    # Validate image filter if provided
    board_images = bdata.get("images", {})
    if image and image not in board_images:
        return _envelope(
            status="not_found",
            support_state="unverified",
            scope={"soc": board_soc, "board": bid, "revision": selected_rev, "image": image},
            block_actions=[],
            ambiguous_candidates=[{"available_images": sorted(board_images.keys())}],
            minimal_discriminating_check=f"Image '{image}' not archived for '{bid}'.",
            sources=list(bdata.get("sources", [])),
            related_topics=[],
            data={},
        )

    # Resolve peripheral and stack if provided
    periph_obj: Optional[Dict[str, Any]] = None
    peripheral_unknown = False
    if peripheral:
        if peripheral in peripherals:
            periph_obj = peripherals[peripheral]
        else:
            peripheral_unknown = True

    stack_obj: Optional[Dict[str, Any]] = None
    if stack:
        if stack not in stacks:
            return _envelope(
                status="not_found",
                support_state="unverified",
                scope={"soc": board_soc, "board": bid, "revision": selected_rev, "image": image},
                block_actions=[],
                ambiguous_candidates=[],
                minimal_discriminating_check=f"Stack '{stack}' is not archived in catalog.",
                sources=list(bdata.get("sources", [])),
                related_topics=[],
                data={},
            )
        stack_obj = stacks[stack]
    elif periph_obj and periph_obj.get("software", {}).get("stack_ref"):
        sref = periph_obj["software"]["stack_ref"]
        stack_obj = stacks.get(sref)

    rev_data = revisions_map.get(selected_rev, {}) if selected_rev != "*" else {}
    all_conns = rev_data.get("connectors", [])
    matched_conns = _filter_connectors(all_conns, connector, interface)

    if (connector or interface) and not matched_conns and fields not in ("system-traits", "occupied"):
        return _envelope(
            status="not_found",
            support_state="unverified",
            scope={"soc": board_soc, "board": bid, "revision": selected_rev, "image": image},
            block_actions=[],
            ambiguous_candidates=[],
            minimal_discriminating_check=(
                f"No connector matched connector={connector!r} interface={interface!r} on {bid} {selected_rev}."
            ),
            sources=list(bdata.get("sources", [])) + list(rev_data.get("sources", [])),
            related_topics=[],
            data={},
        )

    # Collect sources and related topics
    sources = list(bdata.get("sources", [])) + list(rev_data.get("sources", []))
    if image and image in board_images:
        sources.extend(board_images[image].get("sources", []))
    if periph_obj:
        sources.extend(periph_obj.get("sources", []))
    if stack_obj:
        sources.extend(stack_obj.get("sources", []))

    matched_conn_ids = {c["id"] for c in matched_conns}
    related_topics: List[str] = []
    for ci in conn_index:
        if ci["board"] == bid and (selected_rev == "*" or ci["revision"] == selected_rev):
            if not matched_conn_ids or ci["connector_id"] in matched_conn_ids:
                related_topics.extend(ci.get("related_topics", []))

    # Relevant conflict_groups & dt_discrepancies
    conflict_groups = [
        cg
        for cg in rev_data.get("conflict_groups", [])
        if not matched_conn_ids
        or any(m.get("connector_ref") in matched_conn_ids for m in cg.get("members", []))
    ]
    dt_discrepancies = [
        d
        for d in rev_data.get("dt_discrepancies", [])
        if not matched_conn_ids
        or not d.get("connector_ref")
        or d.get("connector_ref") in matched_conn_ids
    ]

    # Match verified records
    verified_records = []
    for v in bdata.get("verified_records", []):
        vb = v["binding"]
        if selected_rev != "*" and vb["revision"] != selected_rev:
            continue
        if matched_conn_ids and vb["connector_ref"] not in matched_conn_ids:
            continue
        if image and vb["image_ref"] != image:
            continue
        if peripheral and vb.get("peripheral_ref") != peripheral:
            continue
        if stack and vb.get("stack_ref") != stack:
            continue
        if interface:
            vpref = vb.get("peripheral_ref")
            if vpref and vpref in peripherals:
                if interface not in set(peripherals[vpref].get("interfaces", [])):
                    continue
        verified_records.append(v)
        sources.extend(v.get("sources", []))

    # Check peripheral exclusions and interface compatibility
    exclusion_hits = []
    interface_incompatible = False
    compat_conns = matched_conns
    if periph_obj:
        for ex in periph_obj.get("exclusions", []):
            if ex["board_ref"] != bid:
                continue
            if ex.get("revision") and selected_rev != "*" and ex["revision"] != selected_rev:
                continue
            if ex.get("connector_ref") and matched_conn_ids and ex["connector_ref"] not in matched_conn_ids:
                continue
            exclusion_hits.append(ex)

        periph_ifaces = set(periph_obj.get("interfaces", []))
        if matched_conns and periph_ifaces:
            iface_matching = [c for c in matched_conns if _connector_interfaces(c) & periph_ifaces]
            if not iface_matching:
                interface_incompatible = True
                exclusion_hits.append(
                    {
                        "board_ref": bid,
                        "connector_ref": connector or "*",
                        "reason": (
                            f"Peripheral '{periph_obj['id']}' requires interface(s) {sorted(periph_ifaces)}, "
                            "which are not exposed on the queried connector(s)."
                        ),
                    }
                )
            elif not connector:
                compat_conns = iface_matching

    # Check voltage conflict when a known peripheral is queried against interface-compatible connector(s)
    if periph_obj and compat_conns and not interface_incompatible:
        v_conflict = _check_voltage_conflict(periph_obj, compat_conns)
        if v_conflict is not None:
            return _envelope(
                status="ambiguous_hard_block",
                support_state="excluded" if exclusion_hits else "unverified",
                scope={"soc": board_soc, "board": bid, "revision": selected_rev, "image": image},
                block_actions=["wiring", "power_on", "gpio_drive"],
                ambiguous_candidates=v_conflict["conflicts"],
                minimal_discriminating_check=(
                    f"Logic voltage conflict between peripheral '{periph_obj['id']}' "
                    f"({periph_obj['electrical']['logic_voltage_nominal']}) and connector signal level. "
                    "Verify logic voltage tolerance or add a level shifter before wiring/powering on."
                ),
                sources=sources,
                related_topics=related_topics,
                data={
                    "connectors": compat_conns,
                    "conflict_groups": conflict_groups,
                    "peripheral": periph_obj,
                },
            )

    # Determine five-state support_state (INV-1 / INV-2 / AD-4: validated requires exact scope match)
    exact_verified = [
        v
        for v in verified_records
        if connector
        and image
        and v["binding"]["connector_ref"] == connector
        and v["binding"]["image_ref"] == image
        and (
            (peripheral is not None and v["binding"].get("peripheral_ref") == peripheral)
            or (peripheral is None and v["binding"].get("peripheral_ref") is None)
        )
    ]
    if exclusion_hits:
        support_state = "excluded"
    elif peripheral_unknown:
        support_state = "unverified"
    elif any(v.get("derived_state") == "validated" for v in exact_verified):
        support_state = "validated"
    elif any(v.get("derived_state") == "stale_needs_retest" for v in exact_verified):
        support_state = "stale_needs_retest"
    else:
        support_state = "documented"

    # Build requested data shape
    summary_shape = {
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
            for c in matched_conns
        ],
        "onboard_controls": bdata.get("onboard_controls", []),
        "not_applicable_to": bdata.get("identity", {}).get("not_applicable_to", []),
    }
    pins_shape = {
        "connectors": matched_conns,
        "conflict_groups": conflict_groups,
        "dt_discrepancies": dt_discrepancies,
    }
    occupied_shape = {
        "onboard_occupied": bdata.get("onboard_occupied", []),
        "onboard_controls": bdata.get("onboard_controls", []),
    }
    vt_obj = None
    if verified_records:
        vt_obj = verified_records[0].get("verification_transaction")
    elif periph_obj:
        vt_obj = periph_obj.get("verification_transaction")
    verification_shape = {
        "peripheral": periph_obj,
        "stack": stack_obj,
        "verification_transaction": vt_obj,
        "verified_records": verified_records,
    }
    system_traits_shape = bdata.get("system_traits", {})

    if fields == "summary":
        data_out: Dict[str, Any] = summary_shape
    elif fields == "pins":
        data_out = pins_shape
    elif fields == "system-traits":
        data_out = system_traits_shape
    elif fields == "occupied":
        data_out = occupied_shape
    elif fields == "verification":
        data_out = verification_shape
    elif fields == "all":
        data_out = {
            "summary": summary_shape,
            "pins": pins_shape,
            "system_traits": system_traits_shape,
            "occupied": occupied_shape,
            "verification": verification_shape,
        }
    else:
        raise ValueError(f"Unsupported --fields value: {fields}")

    if exclusion_hits:
        data_out = dict(data_out)
        data_out["exclusions"] = exclusion_hits

    return _envelope(
        status="ok",
        support_state=support_state,
        scope={"soc": board_soc, "board": bid, "revision": selected_rev, "image": image},
        block_actions=["wiring", "power_on", "gpio_drive"] if exclusion_hits else [],
        ambiguous_candidates=[],
        minimal_discriminating_check=(
            f"Peripheral '{peripheral}' is not in catalog; compare its datasheet against connector constraints."
            if peripheral_unknown
            else None
        ),
        sources=sources,
        related_topics=related_topics,
        data=data_out,
    )


# ---------------------------------------------------------------------------
# Read-only target board probe (AD-8, E02-REQ-06, E02-REQ-06a, E02-REQ-07)
# ---------------------------------------------------------------------------

def _field(value: Any, state: str, source: str) -> Dict[str, Any]:
    return {"value": value, "state": state, "source": source}


def _read_null_separated_strings(path: Path) -> Tuple[Optional[List[str]], str]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None, "not_present"
    except PermissionError:
        return None, "permission_denied"
    except OSError:
        return None, "unknown"
    parts = [p.decode("utf-8", errors="replace").strip() for p in raw.split(b"\x00")]
    vals = [p for p in parts if p]
    return vals, "observed" if vals else "unknown"


def _read_text_file(path: Path) -> Tuple[Optional[str], str]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None, "not_present"
    except PermissionError:
        return None, "permission_denied"
    except OSError:
        return None, "unknown"
    text = raw.replace(b"\x00", b"").decode("utf-8", errors="replace").strip()
    return text, "observed"


def _parse_kv_file(path: Path) -> Tuple[Optional[Dict[str, str]], str]:
    text, state = _read_text_file(path)
    if state != "observed" or text is None:
        return None, state
    result: Dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        result[k.strip()] = v.strip().strip('"').strip("'")
    return result, "observed"


def _run_whitelisted_cmd(
    argv: Sequence[str],
    timeout: int,
    runner: Optional[Callable[..., Any]] = None,
) -> Tuple[Optional[str], str, int]:
    if not argv or argv[0] not in ALLOWED_PROBE_COMMANDS:
        raise ValueError(f"Command not in probe whitelist: {argv!r}")
    exec_fn = runner if runner is not None else subprocess.run
    try:
        proc = exec_fn(
            list(argv),
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return None, "tool_missing", -1
    except PermissionError:
        return None, "permission_denied", -1
    except subprocess.TimeoutExpired:
        return None, "unknown", -1
    except OSError:
        return None, "unknown", -1
    return proc.stdout, "observed", proc.returncode


def _is_target_compatible(compat_list: Optional[List[str]]) -> bool:
    if not compat_list:
        return False
    for entry in compat_list:
        low = entry.lower()
        if "rockchip" in low or "seeed" in low:
            return True
    return False


def _probe_eeprom_board_code(root: Path) -> Dict[str, Any]:
    eeprom_candidates: List[Path] = []
    saw_perm_denied = False

    nvmem_dir = root / "sys/bus/nvmem/devices"
    if nvmem_dir.is_dir():
        try:
            nv_entries = sorted(nvmem_dir.iterdir())
        except PermissionError:
            saw_perm_denied = True
            nv_entries = []
        except OSError:
            nv_entries = []
        for dev in nv_entries:
            try:
                resolved_str = str(dev.resolve())
            except OSError:
                resolved_str = dev.name
            if any(tag in dev.name or tag in resolved_str for tag in ("-0057", "-0050")):
                eeprom_candidates.append(dev / "nvmem")

    i2c_dir = root / "sys/bus/i2c/devices"
    if i2c_dir.is_dir():
        try:
            i2c_entries = sorted(i2c_dir.iterdir())
        except PermissionError:
            saw_perm_denied = True
            i2c_entries = []
        except OSError:
            i2c_entries = []
        for dev in i2c_entries:
            if dev.name.endswith(("-0057", "-0050")):
                eeprom_candidates.append(dev / "eeprom")

    for path in eeprom_candidates:
        try:
            if not path.exists():
                continue
            with path.open("rb") as fh:
                data = fh.read(64)
            ascii_str = "".join(chr(b) for b in data if 32 <= b < 127).strip()
            return _field(
                {"ascii": ascii_str, "hex_prefix": data[:16].hex()},
                "observed",
                str(path),
            )
        except PermissionError:
            saw_perm_denied = True
        except OSError:
            continue
    if saw_perm_denied:
        return _field(None, "permission_denied", "/sys/bus/nvmem/devices|i2c/eeprom")
    return _field(None, "not_present", "/sys/bus/nvmem/devices|i2c/eeprom")


def _scan_sysfs_i2c(root: Path) -> Dict[str, Any]:
    base = root / "sys/bus/i2c/devices"
    if not base.is_dir():
        return _field(None, "not_present", "/sys/bus/i2c/devices")
    nodes: List[Dict[str, Any]] = []
    try:
        entries = sorted(base.iterdir())
    except PermissionError:
        return _field(None, "permission_denied", "/sys/bus/i2c/devices")
    for entry in entries:
        if not entry.name.startswith("i2c-"):
            continue
        name, _ = _read_text_file(entry / "name")
        try:
            resolved = str(entry.resolve())
        except OSError:
            resolved = str(entry)
        nodes.append({"bus": entry.name, "name": name, "sysfs_path": resolved})
    return _field(nodes, "observed", "/sys/bus/i2c/devices")


def _scan_sysfs_spi(root: Path) -> Dict[str, Any]:
    base = root / "sys/class/spi_master"
    if not base.is_dir():
        return _field(None, "not_present", "/sys/class/spi_master")
    nodes: List[Dict[str, Any]] = []
    try:
        entries = sorted(base.iterdir())
    except PermissionError:
        return _field(None, "permission_denied", "/sys/class/spi_master")
    for entry in entries:
        try:
            resolved = str(entry.resolve())
        except OSError:
            resolved = str(entry)
        nodes.append({"controller": entry.name, "sysfs_path": resolved})
    return _field(nodes, "observed", "/sys/class/spi_master")


def _scan_sysfs_gpiochips(root: Path) -> Dict[str, Any]:
    base = root / "sys/bus/gpio/devices"
    if not base.is_dir():
        return _field(None, "not_present", "/sys/bus/gpio/devices")

    # Map resolved parent device path -> (label, ngpio) from /sys/class/gpio/gpiochip*
    # because /sys/class/gpio names chips by base (gpiochip0, gpiochip32, gpiochip493)
    # whereas /sys/bus/gpio/devices names them by chardev index (gpiochip0, gpiochip1, ...).
    class_by_dev: Dict[str, Tuple[Optional[str], Optional[int]]] = {}
    class_gpio = root / "sys/class/gpio"
    if class_gpio.is_dir():
        try:
            class_entries = sorted(class_gpio.iterdir())
        except PermissionError:
            class_entries = []
        for centry in class_entries:
            if not centry.name.startswith("gpiochip"):
                continue
            cdev = centry / "device"
            if not cdev.exists():
                continue
            try:
                cdev_resolved = str(cdev.resolve())
            except OSError:
                continue
            clabel, _ = _read_text_file(centry / "label")
            cngpio_str, _ = _read_text_file(centry / "ngpio")
            cngpio = int(cngpio_str) if (cngpio_str and cngpio_str.isdigit()) else None
            class_by_dev[cdev_resolved] = (clabel, cngpio)

    chips: List[Dict[str, Any]] = []
    try:
        entries = sorted(base.iterdir())
    except PermissionError:
        return _field(None, "permission_denied", "/sys/bus/gpio/devices")
    for entry in entries:
        if not entry.name.startswith("gpiochip"):
            continue
        try:
            resolved_path = entry.resolve()
            resolved = str(resolved_path)
            parent_resolved = str(resolved_path.parent)
        except OSError:
            resolved = str(entry)
            parent_resolved = ""

        label, _ = _read_text_file(entry / "label")
        ngpio: Optional[int] = None
        if parent_resolved and parent_resolved in class_by_dev:
            clabel, cngpio = class_by_dev[parent_resolved]
            if label is None:
                label = clabel
            ngpio = cngpio
        if label is None:
            label, _ = _read_text_file(class_gpio / entry.name / "label")
        chip_info: Dict[str, Any] = {"chip": entry.name, "label": label, "sysfs_path": resolved}
        if ngpio is not None:
            chip_info["ngpio"] = ngpio
        chips.append(chip_info)
    return _field(chips, "observed", "/sys/bus/gpio/devices")


def _scan_sysfs_tty(root: Path) -> Dict[str, Any]:
    base = root / "sys/class/tty"
    if not base.is_dir():
        return _field(None, "not_present", "/sys/class/tty")
    nodes: List[Dict[str, Any]] = []
    try:
        entries = sorted(base.iterdir())
    except PermissionError:
        return _field(None, "permission_denied", "/sys/class/tty")
    for entry in entries:
        if not entry.name.startswith(("ttyS", "ttyFIQ", "ttyGS", "ttyAMA", "ttyUSB", "ttyACM")):
            continue
        dev_link = entry / "device"
        if not dev_link.exists():
            continue
        try:
            resolved = str(dev_link.resolve())
        except OSError:
            resolved = str(dev_link)
        nodes.append({"tty": entry.name, "device_path": resolved})
    return _field(nodes, "observed", "/sys/class/tty")


def _scan_sysfs_video_media(root: Path) -> Dict[str, Any]:
    base = root / "sys/class/video4linux"
    if not base.is_dir():
        return _field(None, "not_present", "/sys/class/video4linux")
    nodes: List[Dict[str, Any]] = []
    try:
        entries = sorted(base.iterdir())
    except PermissionError:
        return _field(None, "permission_denied", "/sys/class/video4linux")
    for entry in entries:
        name, _ = _read_text_file(entry / "name")
        nodes.append({"node": entry.name, "name": name})
    return _field(nodes, "observed", "/sys/class/video4linux")


def _scan_sysfs_net(root: Path) -> Dict[str, Any]:
    base = root / "sys/class/net"
    if not base.is_dir():
        return _field(None, "not_present", "/sys/class/net")
    nodes: List[Dict[str, Any]] = []
    try:
        entries = sorted(base.iterdir())
    except PermissionError:
        return _field(None, "permission_denied", "/sys/class/net")
    for entry in entries:
        if entry.name == "lo":
            continue
        operstate, _ = _read_text_file(entry / "operstate")
        dev_link = entry / "device"
        dev_path = None
        if dev_link.exists():
            try:
                dev_path = str(dev_link.resolve())
            except OSError:
                dev_path = str(dev_link)
        nodes.append({"iface": entry.name, "operstate": operstate, "device_path": dev_path})
    return _field(nodes, "observed", "/sys/class/net")


def collect_probe_snapshot(
    timeout: int = 10,
    *,
    _root: Path = Path("/"),
    _runner: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Collect a schema-valid read-only snapshot of a Seeed RK target board."""
    collected_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    compat_path = _root / "proc/device-tree/compatible"
    compat_vals, compat_state = _read_null_separated_strings(compat_path)

    # Host guard (E02-REQ-07 / INV-4): abort before scraping any host nodes
    if compat_state != "observed" or not _is_target_compatible(compat_vals):
        skip = _field(None, "not_present", "skipped:host_mismatch")
        return {
            "status": "host_mismatch",
            "collected_at": collected_at,
            "identity": {
                "compatible": _field(compat_vals, compat_state, "/proc/device-tree/compatible"),
                "model": skip,
                "eeprom_board_code": skip,
            },
            "os_and_image": {
                "kernel_release": skip,
                "armbian_release": skip,
                "armbian_image_release": skip,
            },
            "boot_and_storage": {
                "cmdline": skip,
                "root_source": skip,
                "mounts": skip,
                "armbian_env": skip,
            },
            "devicetree_and_drivers": {
                "fdt_model": skip,
                "loaded_modules": skip,
            },
            "controller_nodes": {
                "i2c": skip,
                "spi": skip,
                "gpiochips": skip,
                "tty": skip,
                "video_media": skip,
                "net": skip,
            },
            "packages": {
                "versions": skip,
            },
        }

    # Target board verified -> collect read-only fields
    model_val, model_state = _read_text_file(_root / "proc/device-tree/model")
    eeprom_field = _probe_eeprom_board_code(_root)

    # os_and_image
    uname_out, uname_state, uname_rc = _run_whitelisted_cmd(["uname", "-r"], timeout, _runner)
    if uname_state == "observed" and uname_rc == 0 and uname_out is not None:
        kernel_field = _field(uname_out.strip(), "observed", "uname -r")
    else:
        kval, kstate = _read_text_file(_root / "proc/sys/kernel/osrelease")
        kernel_field = _field(kval, kstate, "/proc/sys/kernel/osrelease")

    armbian_rel, armbian_rel_state = _parse_kv_file(_root / "etc/armbian-release")
    armbian_img_rel, armbian_img_state = _parse_kv_file(_root / "etc/armbian-image-release")

    # boot_and_storage
    cmdline_val, cmdline_state = _read_text_file(_root / "proc/cmdline")
    root_out, root_state, root_rc = _run_whitelisted_cmd(
        ["findmnt", "-n", "-o", "SOURCE", "/"], timeout, _runner
    )
    if root_state == "observed" and root_rc == 0 and root_out and root_out.strip():
        root_field = _field(root_out.strip(), "observed", "findmnt -n -o SOURCE /")
    else:
        root_field = _field(
            None,
            root_state if root_state != "observed" else "unknown",
            "findmnt -n -o SOURCE /",
        )

    mnt_out, mnt_state, mnt_rc = _run_whitelisted_cmd(
        ["findmnt", "-n", "-l", "-o", "TARGET,SOURCE,FSTYPE"], timeout, _runner
    )
    if mnt_state == "observed" and mnt_rc == 0 and mnt_out is not None:
        mounts_list = []
        for line in mnt_out.splitlines():
            parts = line.split(None, 2)
            if len(parts) == 3:
                mounts_list.append({"target": parts[0], "source": parts[1], "fstype": parts[2]})
        mounts_field = _field(mounts_list, "observed", "findmnt -n -l -o TARGET,SOURCE,FSTYPE")
    else:
        mounts_field = _field(None, mnt_state if mnt_state != "observed" else "unknown", "findmnt")

    armbian_env, armbian_env_state = _parse_kv_file(_root / "boot/armbianEnv.txt")

    # devicetree_and_drivers
    lsmod_out, lsmod_state, lsmod_rc = _run_whitelisted_cmd(["lsmod"], timeout, _runner)
    if lsmod_state == "observed" and lsmod_rc == 0 and lsmod_out is not None:
        mods = [
            line.split()[0]
            for line in lsmod_out.splitlines()[1:]
            if line.strip()
        ]
        modules_field = _field(mods, "observed", "lsmod")
    else:
        pmod, pmod_state = _read_text_file(_root / "proc/modules")
        if pmod_state == "observed" and pmod is not None:
            mods = [line.split()[0] for line in pmod.splitlines() if line.strip()]
            modules_field = _field(mods, "observed", "/proc/modules")
        else:
            modules_field = _field(None, lsmod_state if lsmod_state != "observed" else pmod_state, "lsmod")

    # packages
    dpkg_out, dpkg_state, _dpkg_rc = _run_whitelisted_cmd(
        ["dpkg-query", "-W", "-f=${Package}\t${Version}\n", *PROBE_PACKAGE_NAMES],
        timeout,
        _runner,
    )
    if dpkg_state == "observed" and dpkg_out is not None:
        pkgs: Dict[str, str] = {}
        for line in dpkg_out.splitlines():
            if "\t" in line:
                name, ver = line.split("\t", 1)
                if name.strip():
                    pkgs[name.strip()] = ver.strip()
        packages_field = _field(pkgs, "observed", "dpkg-query -W")
    else:
        packages_field = _field(None, dpkg_state, "dpkg-query -W")

    return {
        "status": "ok",
        "collected_at": collected_at,
        "identity": {
            "compatible": _field(compat_vals, compat_state, "/proc/device-tree/compatible"),
            "model": _field(model_val, model_state, "/proc/device-tree/model"),
            "eeprom_board_code": eeprom_field,
        },
        "os_and_image": {
            "kernel_release": kernel_field,
            "armbian_release": _field(armbian_rel, armbian_rel_state, "/etc/armbian-release"),
            "armbian_image_release": _field(
                armbian_img_rel, armbian_img_state, "/etc/armbian-image-release"
            ),
        },
        "boot_and_storage": {
            "cmdline": _field(cmdline_val, cmdline_state, "/proc/cmdline"),
            "root_source": root_field,
            "mounts": mounts_field,
            "armbian_env": _field(armbian_env, armbian_env_state, "/boot/armbianEnv.txt"),
        },
        "devicetree_and_drivers": {
            "fdt_model": _field(model_val, model_state, "/proc/device-tree/model"),
            "loaded_modules": modules_field,
        },
        "controller_nodes": {
            "i2c": _scan_sysfs_i2c(_root),
            "spi": _scan_sysfs_spi(_root),
            "gpiochips": _scan_sysfs_gpiochips(_root),
            "tty": _scan_sysfs_tty(_root),
            "video_media": _scan_sysfs_video_media(_root),
            "net": _scan_sysfs_net(_root),
        },
        "packages": {
            "versions": packages_field,
        },
    }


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
        choices=("summary", "pins", "system-traits", "occupied", "verification", "all"),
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
        skill_dir = Path(args.skill_dir)
        try:
            catalog = _core.load_catalog(skill_dir, allow_fallback=True)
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
