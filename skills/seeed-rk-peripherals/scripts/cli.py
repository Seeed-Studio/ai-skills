#!/usr/bin/env python3
"""Read-only runtime CLI for seeed-rk-peripherals v2.0.0: lookup.

Python >= 3.11 standard library only:
- Zero imports from maintainer tools, xml.*, or markdown/yaml parsers.
- Zero XML fallback parsing (reads pre-compiled assets/catalog.json v2 only).
- Zero board/SoC/EEPROM-specific branches.
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
SCHEMA_VERSION = "2.0.0"

TARGETED_MAX_BYTES = 15360
BROAD_MAX_BYTES = 40960

ALL_BLOCK_ACTIONS: List[str] = ["wiring", "power_on", "gpio_drive", "flash_write"]
CATALOG_REQUIRED_KEYS: Tuple[str, ...] = ("schema_version", "generated_by", "socs", "boards", "support_index")
SUPPORTED_FIELDS: Tuple[str, ...] = (
    "summary",
    "pins",
    "dt",
    "power",
    "system-traits",
    "occupied",
    "modules",
    "all",
)
SUPPORTED_BRANCHES: Tuple[str, ...] = ("vendor", "edge")
SUPPORTED_TARGET_KINDS: Tuple[str, ...] = ("connector", "internal_module")


class _CliArgError(Exception):
    """Raised when CLI argument parsing fails so stdout still emits structured JSON."""


class _JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise _CliArgError(message)


def _json_bytes(obj: Any) -> int:
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _dedupe_sources(sources: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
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
            out.append(s)
    return out


def _resolve_branch_field(val: Any, branch: Optional[str]) -> Any:
    if branch and isinstance(val, dict) and val and set(val.keys()).issubset({"vendor", "edge"}):
        return val.get(branch)
    return val


def _filter_branch_dict(val: Any, branch: Optional[str]) -> Any:
    if branch and isinstance(val, dict) and set(val.keys()).issubset({"vendor", "edge"}):
        return {branch: val[branch]} if branch in val else {}
    return val


def load_catalog(skill_dir: Path | str) -> Dict[str, Any]:
    """Load pre-compiled assets/catalog.json v2 strictly (zero XML fallback)."""
    cat_path = Path(skill_dir) / "assets" / "catalog.json"
    if not cat_path.is_file():
        raise FileNotFoundError(f"catalog.json not found at {cat_path}")
    data = json.loads(cat_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("catalog.json root must be a JSON object")
    missing = [k for k in CATALOG_REQUIRED_KEYS if k not in data]
    if missing:
        raise ValueError(f"catalog.json missing required keys: {missing}")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(
            f"catalog.json schema_version {data.get('schema_version')!r} != expected {SCHEMA_VERSION!r}"
        )
    return data


def _error_envelope(
    *,
    status: str,
    code: str,
    message: str,
    candidates: Optional[List[Any]] = None,
    disambiguation_check: Optional[str] = None,
    block_actions: Optional[List[str]] = None,
) -> Dict[str, Any]:
    env: Dict[str, Any] = {
        "status": status,
        "schema_version": SCHEMA_VERSION,
        "code": code,
        "message": message,
        "candidates": candidates if candidates is not None else [],
        "disambiguation_check": disambiguation_check,
    }
    if status == "blocked":
        env["block_actions"] = list(block_actions if block_actions else ALL_BLOCK_ACTIONS)
    return env


# ---------------------------------------------------------------------------
# Stage 4: Declarative 5-pass whole-section budget & honest compaction
# ---------------------------------------------------------------------------


def _iter_branch_ctx_dicts(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for container in (data, data.get("dt")):
        if not isinstance(container, dict):
            continue
        bc = container.get("branch_context")
        if isinstance(bc, dict):
            if "branch" in bc and "available_overlays" in bc:
                out.append(bc)
            else:
                for v in bc.values():
                    if isinstance(v, dict):
                        out.append(v)
    return out


def _iter_connectors_in_data(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    conns: List[Dict[str, Any]] = []
    for container in (data, data.get("pins")):
        if isinstance(container, dict) and isinstance(container.get("connectors"), list):
            conns.extend(c for c in container["connectors"] if isinstance(c, dict))
    return conns


def _iter_modules_in_data(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    mods: List[Dict[str, Any]] = []
    for container in (data, data.get("modules"), data.get("dt")):
        if isinstance(container, dict) and isinstance(container.get("internal_modules"), list):
            mods.extend(m for m in container["internal_modules"] if isinstance(m, dict))
    return mods


def _overlay_matches(
    ov: Any,
    matched_conn_ids: Set[str],
    requested_interface: Optional[str],
    matched_mod_labels: Set[str],
) -> bool:
    if not isinstance(ov, dict):
        return False
    t_conns = ov.get("target_connectors", [])
    t_ifaces = ov.get("interfaces", [])
    t_labels = ov.get("target_labels", [])
    conn_ok = True
    if matched_conn_ids or matched_mod_labels:
        conn_ok = bool(set(t_conns) & matched_conn_ids) or bool(set(t_labels) & matched_mod_labels)
    iface_ok = True
    if requested_interface:
        iface_ok = requested_interface in t_ifaces
    return conn_ok and iface_ok


def _pass_non_matching_overlays(
    env: Dict[str, Any],
    *,
    matched_conn_ids: Set[str],
    requested_interface: Optional[str],
    matched_mod_labels: Set[str],
    has_target_or_iface_scope: bool,
) -> None:
    if not has_target_or_iface_scope:
        return
    data = env.get("data", {})
    for bc in _iter_branch_ctx_dicts(data):
        avs = bc.get("available_overlays")
        if isinstance(avs, list):
            bc["available_overlays"] = [
                ov
                for ov in avs
                if _overlay_matches(ov, matched_conn_ids, requested_interface, matched_mod_labels)
            ]
    for mod in _iter_modules_in_data(data):
        ao = mod.get("available_overlays")
        if isinstance(ao, list):
            mod["available_overlays"] = [
                ov for ov in ao if not requested_interface or requested_interface in ov.get("interfaces", [])
            ]
        elif isinstance(ao, dict):
            for bk, blist in ao.items():
                if isinstance(blist, list):
                    ao[bk] = [
                        ov
                        for ov in blist
                        if not requested_interface or requested_interface in ov.get("interfaces", [])
                    ]


def _pass_non_requested_target_functions(
    env: Dict[str, Any],
    *,
    requested_interface: Optional[str],
) -> None:
    if not requested_interface:
        return
    data = env.get("data", {})
    for conn in _iter_connectors_in_data(data):
        for pin in conn.get("pins", []):
            fns = pin.get("functions")
            if not isinstance(fns, list):
                continue
            kept = [f for f in fns if f.get("interface") == requested_interface]
            if kept:
                pin["functions"] = kept


def _pass_secondary_opp_metadata(env: Dict[str, Any]) -> None:
    data = env.get("data", {})

    def _trim_opp_table(ot: Any) -> None:
        if not isinstance(ot, dict):
            return
        ot.pop("compatible", None)
        entries = ot.get("entries")
        if isinstance(entries, list):
            for oe in entries:
                if isinstance(oe, dict):
                    oe.pop("volt_min_uv", None)
                    oe.pop("volt_max_uv", None)
                    oe.pop("suspend", None)

    for mod in _iter_modules_in_data(data):
        mod.pop("normal_rates_hz", None)
        ot = mod.get("opp_table")
        if isinstance(ot, dict):
            if "entries" in ot:
                _trim_opp_table(ot)
            else:
                for sub_ot in ot.values():
                    _trim_opp_table(sub_ot)


def _pass_observation_hints(env: Dict[str, Any]) -> None:
    data = env.get("data", {})
    for container in (data, data.get("dt")):
        if isinstance(container, dict) and isinstance(container.get("controllers"), list):
            for ctrl in container["controllers"]:
                if isinstance(ctrl, dict):
                    ctrl.pop("bus_hint", None)
                    ctrl.pop("chardev_hint", None)
                    ctrl.pop("observation_hints", None)


def _pass_auxiliary_stage_metadata(env: Dict[str, Any]) -> None:
    data = env.get("data", {})
    for container in (data, data.get("dt")):
        if isinstance(container, dict) and isinstance(container.get("pipelines"), list):
            for pl in container["pipelines"]:
                if isinstance(pl, dict):
                    for st in pl.get("stages", []):
                        if isinstance(st, dict):
                            st.pop("ports_hint", None)


def compact_response(
    envelope: Dict[str, Any],
    max_bytes: int,
    *,
    matched_conn_ids: Set[str],
    requested_interface: Optional[str],
    matched_mod_labels: Set[str],
    has_target_or_iface_scope: bool,
) -> Dict[str, Any]:
    """Enforce tiered byte caps with honest _compacted_fields tracking (E02-REQ-12, F-5)."""
    if _json_bytes(envelope) <= max_bytes:
        return envelope

    env = copy.deepcopy(envelope)
    data = env.setdefault("data", {})
    compacted: List[str] = []

    passes = (
        (
            "non_matching_overlays",
            lambda e: _pass_non_matching_overlays(
                e,
                matched_conn_ids=matched_conn_ids,
                requested_interface=requested_interface,
                matched_mod_labels=matched_mod_labels,
                has_target_or_iface_scope=has_target_or_iface_scope,
            ),
        ),
        (
            "non_requested_target_functions",
            lambda e: _pass_non_requested_target_functions(e, requested_interface=requested_interface),
        ),
        ("secondary_opp_metadata", _pass_secondary_opp_metadata),
        ("observation_hints", _pass_observation_hints),
        ("auxiliary_stage_metadata", _pass_auxiliary_stage_metadata),
    )

    for pass_id, pass_fn in passes:
        before_bytes = _json_bytes(env)
        pass_fn(env)
        after_bytes = _json_bytes(env)
        if after_bytes < before_bytes:
            compacted.append(pass_id)
            data["_compacted_fields"] = list(compacted)
        if _json_bytes(env) <= max_bytes:
            return env

    if _json_bytes(env) > max_bytes:
        data["_budget_notice"] = (
            f"Payload still exceeds {max_bytes} bytes after compaction ({compacted}); "
            "narrow query with --target, --interface, or --branch. Protected fields were not truncated."
        )
    return env


# ---------------------------------------------------------------------------
# 4-Stage Pipeline: Resolve -> Select -> Project -> Budget
# ---------------------------------------------------------------------------


@dataclass
class _LookupState:
    catalog: Dict[str, Any]
    soc: Optional[str] = None
    board: Optional[str] = None
    revision: Optional[str] = None
    branch: Optional[str] = None
    target: Optional[str] = None
    target_kind: Optional[str] = None
    interface: Optional[str] = None
    fields: str = "summary"

    bid: str = ""
    bdata: Dict[str, Any] = field(default_factory=dict)
    board_soc: str = ""
    selected_rev: str = ""
    rev_data: Dict[str, Any] = field(default_factory=dict)
    soc_obj: Dict[str, Any] = field(default_factory=dict)

    selected_targets: List[Dict[str, Any]] = field(default_factory=list)
    selected_conns: List[Dict[str, Any]] = field(default_factory=list)
    selected_mods: List[Dict[str, Any]] = field(default_factory=list)
    selected_conn_ids: Set[str] = field(default_factory=set)
    selected_mod_labels: Set[str] = field(default_factory=set)
    related_topics: List[str] = field(default_factory=list)


def _board_candidates(catalog: Dict[str, Any], soc_filter: Optional[str] = None) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for bid, bdata in sorted(catalog.get("boards", {}).items()):
        if soc_filter and bdata.get("soc_ref") != soc_filter:
            continue
        out.append(
            {
                "board": bid,
                "soc": bdata.get("soc_ref"),
                "commercial_name": bdata.get("commercial_name"),
                "revisions": sorted(bdata.get("revisions", {}).keys()),
            }
        )
    return out


def _stage_resolve(state: _LookupState) -> Optional[Dict[str, Any]]:
    boards = state.catalog.get("boards", {})
    socs = state.catalog.get("socs", {})
    valid_ifaces = set(state.catalog.get("support_index", {}).get("valid_interfaces", []))

    if state.fields not in SUPPORTED_FIELDS:
        return _error_envelope(
            status="error",
            code="INVALID_ARGUMENT",
            message=f"Unsupported --fields '{state.fields}'. Expected one of {SUPPORTED_FIELDS}.",
        )
    if state.branch and state.branch not in SUPPORTED_BRANCHES:
        return _error_envelope(
            status="error",
            code="INVALID_ARGUMENT",
            message=f"Unsupported --branch '{state.branch}'. Expected one of {SUPPORTED_BRANCHES}.",
        )
    if state.target_kind and state.target_kind not in SUPPORTED_TARGET_KINDS:
        return _error_envelope(
            status="error",
            code="INVALID_ARGUMENT",
            message=f"Unsupported --target-kind '{state.target_kind}'. Expected one of {SUPPORTED_TARGET_KINDS}.",
        )
    if state.interface and valid_ifaces and state.interface not in valid_ifaces:
        return _error_envelope(
            status="error",
            code="INVALID_ARGUMENT",
            message=f"Unsupported --interface '{state.interface}'.",
            candidates=sorted(valid_ifaces),
        )

    # Unconditional INV-5 guard when --board is omitted
    if not state.board:
        is_pure_soc_summary = bool(
            state.soc
            and state.fields == "summary"
            and not any((state.revision, state.branch, state.target, state.target_kind, state.interface))
        )
        if is_pure_soc_summary:
            assert state.soc is not None
            if state.soc not in socs:
                return _error_envelope(
                    status="error",
                    code="TARGET_NOT_FOUND",
                    message=f"SoC '{state.soc}' not found in catalog.",
                    candidates=sorted(socs.keys()),
                )
            soc_rec = socs[state.soc]
            archived_boards = [
                bid for bid, bd in sorted(boards.items()) if bd.get("soc_ref") == state.soc
            ]
            env: Dict[str, Any] = {
                "status": "ok",
                "schema_version": SCHEMA_VERSION,
                "scope": {"soc": state.soc, "board": None, "revision": None, "branch": None},
                "sources": _dedupe_sources(list(soc_rec.get("sources", []))),
                "related_topics": [],
                "gaps": [],
                "conflicts": [],
                "data": {
                    "soc": {
                        "id": soc_rec["id"],
                        "name": soc_rec["name"],
                        "boot_soc": soc_rec["boot_soc"],
                        "controller_count": len(soc_rec.get("controllers", {})),
                        "pad_count": len(soc_rec.get("pads", {})),
                        "internal_modules": [
                            {
                                "id": mid,
                                "interface": m["interface"],
                                "mmio": m["mmio"],
                                "dt_label": m["dt_label"],
                            }
                            for mid, m in soc_rec.get("internal_modules", {}).items()
                        ],
                        "boot_and_wdt": soc_rec.get("boot_and_wdt", {}),
                    },
                    "archived_boards": archived_boards,
                    "sibling_boards": _board_candidates(state.catalog, state.soc),
                },
            }
            return compact_response(
                env,
                BROAD_MAX_BYTES,
                matched_conn_ids=set(),
                requested_interface=None,
                matched_mod_labels=set(),
                has_target_or_iface_scope=False,
            )

        return _error_envelope(
            status="blocked",
            code="BOARD_REQUIRED",
            message=(
                "Board identity (--board) is mandatory for all queries except '--soc <soc> --fields summary' (INV-5)."
            ),
            candidates=_board_candidates(state.catalog, state.soc),
            disambiguation_check=(
                "Confirm exact --board from PCB silkscreen or run 'scripts/probe.py' on target before wiring or querying pin/DT/power facts."
            ),
        )

    if state.board not in boards:
        return _error_envelope(
            status="blocked",
            code="UNKNOWN_BOARD",
            message=f"Board '{state.board}' is not archived in catalog.json.",
            candidates=_board_candidates(state.catalog, state.soc),
            disambiguation_check=(
                "Verify exact --board ID against references/SUPPORT.md or run 'scripts/probe.py' on target."
            ),
        )

    state.bid = state.board
    state.bdata = boards[state.bid]
    state.board_soc = state.bdata["soc_ref"]
    state.soc_obj = socs.get(state.board_soc, {})

    if state.soc and state.soc != state.board_soc:
        return _error_envelope(
            status="blocked",
            code="BOARD_SOC_MISMATCH",
            message=f"Board '{state.bid}' uses SoC '{state.board_soc}', not '{state.soc}'.",
            candidates=[{"board": state.bid, "soc": state.board_soc}],
            disambiguation_check=f"Verify board model vs SoC ('{state.board_soc}').",
        )

    revs_map = state.bdata.get("revisions", {})
    avail_revs = sorted(revs_map.keys())
    if state.revision:
        if state.revision not in revs_map:
            return _error_envelope(
                status="blocked",
                code="UNKNOWN_REVISION",
                message=f"Revision '{state.revision}' is not archived for '{state.bid}'.",
                candidates=[{"board": state.bid, "available_revisions": avail_revs}],
                disambiguation_check=f"Check PCB silkscreen revision against available revisions: {', '.join(avail_revs)}.",
            )
        state.selected_rev = state.revision
    elif len(avail_revs) != 1:
        return _error_envelope(
            status="blocked",
            code="REVISION_REQUIRED",
            message=f"Board '{state.bid}' has multiple revisions ({', '.join(avail_revs)}); pass --revision.",
            candidates=[{"board": state.bid, "available_revisions": avail_revs}],
            disambiguation_check="Read PCB revision label on silkscreen and pass --revision <rev>.",
        )
    else:
        state.selected_rev = avail_revs[0]

    state.rev_data = revs_map[state.selected_rev]
    if state.branch and state.branch not in state.rev_data.get("branches", {}):
        return _error_envelope(
            status="error",
            code="INVALID_ARGUMENT",
            message=f"Branch '{state.branch}' not found for '{state.bid}' '{state.selected_rev}'.",
            candidates=sorted(state.rev_data.get("branches", {}).keys()),
        )
    return None


def _stage_select(state: _LookupState) -> Optional[Dict[str, Any]]:
    targets_map = state.rev_data.get("targets", {})
    selected = list(targets_map.values())

    if state.target:
        if state.target not in targets_map:
            return _error_envelope(
                status="error",
                code="TARGET_NOT_FOUND",
                message=f"Target '{state.target}' not found on '{state.bid}' '{state.selected_rev}'.",
                candidates=list(targets_map.keys()),
            )
        selected = [targets_map[state.target]]

    if state.target_kind:
        selected = [t for t in selected if t.get("target_kind") == state.target_kind]

    if state.interface:
        selected = [t for t in selected if state.interface in t.get("interfaces", [])]

    if not selected and any((state.target, state.target_kind, state.interface)):
        return _error_envelope(
            status="error",
            code="TARGET_NOT_FOUND",
            message=(
                f"No target matched target={state.target!r}, target_kind={state.target_kind!r}, "
                f"interface={state.interface!r} on '{state.bid}' '{state.selected_rev}'."
            ),
            candidates=list(targets_map.keys()),
        )

    state.selected_targets = selected
    state.selected_conns = [t for t in selected if t.get("target_kind") == "connector"]
    state.selected_mods = [t for t in selected if t.get("target_kind") == "internal_module"]
    state.selected_conn_ids = {t["id"] for t in state.selected_conns}

    for m in state.selected_mods:
        dl = m.get("dt_label")
        if isinstance(dl, dict):
            for v in dl.values():
                if v:
                    state.selected_mod_labels.add(str(v).lstrip("&"))
        elif isinstance(dl, str):
            state.selected_mod_labels.add(dl.lstrip("&"))
        for cp in m.get("companion_nodes", []):
            if cp.get("dt_label"):
                state.selected_mod_labels.add(cp["dt_label"].lstrip("&"))

    topic_iface_idx = state.catalog.get("support_index", {}).get("topic_interfaces", {})
    target_ifaces = {ifc for t in selected for ifc in t.get("interfaces", [])}
    active_ifaces = ({state.interface} & target_ifaces) if state.interface else target_ifaces
    if not active_ifaces:
        state.related_topics = []
    else:
        state.related_topics = sorted(
            {tp for ifc in active_ifaces for tp in topic_iface_idx.get(ifc, [])}
        )
    return None


# ---------------------------------------------------------------------------
# Stage 3: Lazy Field Projections
# ---------------------------------------------------------------------------


def _filter_pins_for_interface(conn: Dict[str, Any], interface: Optional[str]) -> Tuple[Dict[str, Any], bool]:
    conn_copy = copy.deepcopy(conn)
    pins = conn_copy.get("pins", [])
    if not interface or not pins:
        return conn_copy, False

    iface_upper = interface.upper()
    matched_nums = {
        p["number"]
        for p in pins
        if any(fn.get("interface") == interface for fn in p.get("functions", []))
        or (interface == "gpio" and p.get("endpoint_kind") == "io_expander")
        or (
            not p.get("functions")
            and p.get("endpoint_kind") not in ("power", "gnd", "nc")
            and (
                iface_upper in (p.get("name") or "").upper()
                or iface_upper in (p.get("net_name") or "").upper()
            )
        )
    }
    if not matched_nums:
        return conn_copy, False

    shared_cgs = {
        cg
        for p in pins
        if p["number"] in matched_nums
        for cg in p.get("conflict_group_refs", [])
    }
    conn_copy["pins"] = [
        p
        for p in pins
        if (
            p["number"] in matched_nums
            or p.get("default_state") in ("power", "gnd")
            or p.get("endpoint_kind") in ("power", "gnd")
            or bool(set(p.get("conflict_group_refs", [])) & shared_cgs)
        )
    ]
    return conn_copy, True


def _project_pin_public(pin: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "number": pin["number"],
    }
    if pin.get("net_name") is None or pin.get("name") != pin.get("net_name"):
        out["name"] = pin["name"]
    out["endpoint_kind"] = pin["endpoint_kind"]
    out["default_state"] = pin["default_state"]
    for opt in ("net_name", "soc_pad", "expander_ref", "expander_line", "voltage_mv", "isolator_ref", "isolator_kind"):
        if pin.get(opt) is not None:
            out[opt] = pin[opt]
    for list_k in ("part_limits", "functions", "conflict_group_refs"):
        if pin.get(list_k):
            out[list_k] = pin[list_k]
    return out


def _slim_overlays(ovs: Any) -> Any:
    if not isinstance(ovs, list):
        return ovs
    return [
        {k: v for k, v in ov.items() if k not in ("dt_source", "short_name")}
        if isinstance(ov, dict)
        else ov
        for ov in ovs
    ]


def _project_module(mod: Dict[str, Any], branch: Optional[str]) -> Dict[str, Any]:
    raw_avs = copy.deepcopy(_resolve_branch_field(mod.get("available_overlays"), branch))
    if isinstance(raw_avs, list):
        avs: Any = _slim_overlays(raw_avs)
    elif isinstance(raw_avs, dict):
        avs = {bk: _slim_overlays(bv) for bk, bv in raw_avs.items()}
    else:
        avs = raw_avs
    out: Dict[str, Any] = {
        "id": mod["id"],
        "interface": mod["interface"],
        "mmio": mod["mmio"],
        "compatible": _resolve_branch_field(mod.get("compatible"), branch),
        "dt_label": _resolve_branch_field(mod.get("dt_label"), branch),
        "default_status": _resolve_branch_field(mod.get("default_status"), branch),
        "opp_table": _resolve_branch_field(mod.get("opp_table"), branch),
        "normal_rates_hz": _resolve_branch_field(mod.get("normal_rates_hz"), branch),
        "supply_rail_refs": mod.get("supply_rail_refs", []),
        "supply_rails": [
            {
                **sr,
                "dt_label": _resolve_branch_field(sr.get("dt_label"), branch),
            }
            for sr in mod.get("supply_rails", [])
        ],
        "companion_nodes": mod.get("companion_nodes", []),
        "available_overlays": avs,
        "sources": mod.get("sources", []),
    }
    return out


def _explicit_connector_prereq_refs(
    conns: List[Dict[str, Any]],
    retained_pins: Optional[List[Dict[str, Any]]] = None,
) -> Set[str]:
    refs: Set[str] = set()
    for c in conns:
        refs.update(c.get("prerequisite_refs", []))
        fpc = c.get("fpc_meta")
        if isinstance(fpc, dict) and fpc.get("clock_ref"):
            refs.add(fpc["clock_ref"])
        for bus in c.get("slot_meta", []):
            if isinstance(bus, dict) and bus.get("clock_ref"):
                refs.add(bus["clock_ref"])
        for csig in c.get("control_signals", []):
            if isinstance(csig, dict) and csig.get("expander_ref"):
                refs.add(csig["expander_ref"])
        if retained_pins is None:
            for p in c.get("pins", []):
                if p.get("expander_ref"):
                    refs.add(p["expander_ref"])
    if retained_pins is not None:
        for p in retained_pins:
            if p.get("expander_ref"):
                refs.add(p["expander_ref"])
    return refs


def _scoped_prerequisites(
    state: _LookupState,
    direct_ctrl_ids: Optional[Set[str]] = None,
    explicit_refs: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    all_prereqs = state.rev_data.get("board_resources", {}).get("prerequisites", [])
    if not any((state.target, state.target_kind, state.interface)):
        out = copy.deepcopy(all_prereqs)
    else:
        wanted_ids: Set[str] = set(explicit_refs or ())
        for t in state.selected_targets:
            wanted_ids.update(t.get("prerequisite_ids", []))
        candidates = [pr for pr in all_prereqs if pr["id"] in wanted_ids]
        if state.interface and direct_ctrl_ids is not None:
            # Keep power_rails, explicit connector refs, resources without controller_ref, or matching direct_ctrl_ids, plus ancestors
            exp_set = explicit_refs or set()
            keep_ids: Set[str] = {
                pr["id"]
                for pr in candidates
                if pr.get("source_section") == "power_rails"
                or pr["id"] in exp_set
                or not pr.get("controller_ref")
                or pr.get("controller_ref") in direct_ctrl_ids
            }
            by_id = {pr["id"]: pr for pr in candidates}
            changed = True
            while changed:
                changed = False
                for pid in list(keep_ids):
                    for dep in by_id.get(pid, {}).get("depends_on", []):
                        if dep in by_id and dep not in keep_ids:
                            keep_ids.add(dep)
                            changed = True
            candidates = [pr for pr in candidates if pr["id"] in keep_ids]
        out = copy.deepcopy(candidates)
    for pr in out:
        pr["dt_label"] = _resolve_branch_field(pr.get("dt_label"), state.branch)
        pr["dtb_state"] = _resolve_branch_field(pr.get("dtb_state"), state.branch)
    return out


def _project_summary(state: _LookupState) -> Dict[str, Any]:
    targets_out: List[Dict[str, Any]] = []
    for t in state.selected_targets:
        if t.get("target_kind") == "connector":
            item: Dict[str, Any] = {
                "id": t["id"],
                "target_kind": "connector",
                "class": t["class"],
                "label": t["label"],
                "silkscreen": t["silkscreen"],
                "interfaces": t.get("interfaces", []),
                "power_rail_refs": t.get("power_rail_refs", []),
            }
            if "pin_count" in t:
                item["pin_count"] = t["pin_count"]
            if "nominal_mv" in t:
                item["nominal_mv"] = t["nominal_mv"]
            if t.get("wiring_svg"):
                item["wiring_svg"] = t["wiring_svg"]
            targets_out.append(item)
        else:
            targets_out.append(
                {
                    "id": t["id"],
                    "target_kind": "internal_module",
                    "interface": t["interface"],
                    "mmio": t["mmio"],
                    "dt_label": _resolve_branch_field(t.get("dt_label"), state.branch),
                    "default_status": _resolve_branch_field(t.get("default_status"), state.branch),
                }
            )

    controls_out = []
    for c in state.rev_data.get("board_resources", {}).get("onboard_controls", []):
        cc = dict(c)
        cc["dt_label"] = _resolve_branch_field(cc.get("dt_label"), state.branch)
        cc["default_status"] = _resolve_branch_field(cc.get("default_status"), state.branch)
        controls_out.append(cc)

    siblings = [
        {"board": obid, "soc": obdata["soc_ref"], "commercial_name": obdata.get("commercial_name")}
        for obid, obdata in sorted(state.catalog.get("boards", {}).items())
        if obid != state.bid and obdata.get("soc_ref") == state.board_soc
    ]
    branches = [state.branch] if state.branch else sorted(state.rev_data.get("branches", {}).keys())
    return {
        "targets": targets_out,
        "onboard_controls": controls_out,
        "branches": branches,
        "sibling_boards": siblings,
    }


def _project_pins(state: _LookupState) -> Dict[str, Any]:
    conns_out: List[Dict[str, Any]] = []
    referenced_cgs: Set[str] = set()
    direct_ctrl_ids: Optional[Set[str]] = set() if state.interface else None
    retained_pins: List[Dict[str, Any]] = []
    for c in state.selected_conns:
        fc, _ = _filter_pins_for_interface(c, state.interface)
        for p in fc.get("pins", []):
            retained_pins.append(p)
            referenced_cgs.update(p.get("conflict_group_refs", []))
            if direct_ctrl_ids is not None:
                for fn in p.get("functions", []):
                    if fn.get("interface") == state.interface and fn.get("controller_ref"):
                        direct_ctrl_ids.add(fn["controller_ref"])
        c_pub: Dict[str, Any] = {
            "id": fc["id"],
            "class": fc["class"],
            "label": fc["label"],
            "silkscreen": fc["silkscreen"],
            "interfaces": fc.get("interfaces", []),
            "pins": [_project_pin_public(p) for p in fc.get("pins", [])],
        }
        for opt in ("pin_count", "nominal_mv", "pitch_mm", "form_factor", "max_capability", "wiring_svg", "dip_switches", "control_signals"):
            if opt in fc:
                c_pub[opt] = fc[opt]
        conns_out.append(c_pub)

    if state.interface:
        cgs = [
            cg
            for cg in state.rev_data.get("conflict_groups", [])
            if cg.get("id") in referenced_cgs
        ]
    elif any((state.target, state.target_kind, state.interface)):
        cgs = [
            cg
            for cg in state.rev_data.get("conflict_groups", [])
            if any(m.get("connector_ref") in state.selected_conn_ids for m in cg.get("members", []))
        ]
    else:
        cgs = list(state.rev_data.get("conflict_groups", []))
    sel_tids = {t["id"] for t in state.selected_targets}
    discs = [
        d
        for d in state.rev_data.get("dt_discrepancies", [])
        if (not sel_tids or d.get("target_ref") in sel_tids)
        and (not state.branch or d.get("branch") == state.branch)
    ]
    explicit_refs = _explicit_connector_prereq_refs(state.selected_conns, retained_pins=retained_pins)
    prereq_sum = [
        {
            k: pr[k]
            for k in ("id", "init_role", "device", "dt_label", "hardware_condition", "dtb_state", "gpio_or_control", "depends_on")
            if pr.get(k) not in (None, [], {})
        }
        for pr in _scoped_prerequisites(state, direct_ctrl_ids=direct_ctrl_ids, explicit_refs=explicit_refs)
    ]
    return {
        "connectors": conns_out,
        "conflict_groups": cgs,
        "dt_discrepancies": discs,
        "prerequisite_summary": prereq_sum,
    }


def _project_modules(state: _LookupState) -> Dict[str, Any]:
    return {
        "internal_modules": [_project_module(m, state.branch) for m in state.selected_mods]
    }


def _project_dt(state: _LookupState) -> Dict[str, Any]:
    soc_ctrls = state.soc_obj.get("controllers", {})
    soc_pipes = state.soc_obj.get("pipelines", {})
    soc_sources = state.soc_obj.get("sources", [])

    direct_ctrl_ids: Set[str] = set()
    matched_pipe_ids: Set[str] = set()
    matched_ifaces: Set[str] = set()
    pinctrl_acc: Dict[Tuple[str, str], Dict[str, Any]] = {}
    control_signals_out: List[Dict[str, Any]] = []
    conn_rail_refs: Set[str] = set()
    conn_clock_refs: Set[str] = set()
    retained_dt_pins: List[Dict[str, Any]] = []

    for c in state.selected_conns:
        cid = c["id"]
        matched_ifaces.update(c.get("interfaces", []))
        conn_rail_refs.update(c.get("power_rail_refs", []))
        fc, _pin_filtered = _filter_pins_for_interface(c, state.interface)
        retained_dt_pins.extend(fc.get("pins", []))

        for cref in c.get("controller_refs", []):
            if not state.interface or (soc_ctrls.get(cref) or {}).get("type") == state.interface:
                direct_ctrl_ids.add(cref)

        for pid in c.get("pipeline_refs", []):
            pl = soc_pipes.get(pid)
            if pl and (not state.interface or pl.get("interface") == state.interface):
                matched_pipe_ids.add(pid)
                if pl.get("head_controller_ref"):
                    direct_ctrl_ids.add(pl["head_controller_ref"])

        fpc = c.get("fpc_meta")
        if fpc:
            if fpc.get("i2c_controller_ref") and (not state.interface or state.interface in ("i2c", "mipi_csi", "mipi_dsi")):
                direct_ctrl_ids.add(fpc["i2c_controller_ref"])
            if fpc.get("clock_ref"):
                conn_clock_refs.add(fpc["clock_ref"])

        for bus in c.get("slot_meta", []):
            if not state.interface or bus.get("interface") == state.interface:
                if bus.get("controller_ref"):
                    direct_ctrl_ids.add(bus["controller_ref"])
                if bus.get("clock_ref"):
                    conn_clock_refs.add(bus["clock_ref"])

        for sig in c.get("control_signals", []):
            control_signals_out.append({"connector_ref": cid, **sig})

        for pin in fc.get("pins", []):
            sp = pin.get("soc_pad")
            for fn in pin.get("functions", []):
                if state.interface and fn.get("interface") != state.interface:
                    continue
                cref = fn.get("controller_ref")
                if cref:
                    direct_ctrl_ids.add(cref)
                mgrp = fn.get("mux_group")
                dt_pc = fn.get("dt_pinctrl")
                if cref and (mgrp is not None or dt_pc is not None):
                    mgrp_key = mgrp or "default"
                    grp = pinctrl_acc.setdefault(
                        (cref, mgrp_key),
                        {
                            "controller_ref": cref,
                            "mux_group": mgrp_key,
                            "pins": [],
                            "dt_pinctrl_phandles": [],
                        },
                    )
                    sig_suf = f"/{fn['signal']}" if fn.get("signal") else ""
                    pdesc = f"{cid}:{pin['number']}({sp}:{fn['fn']}{sig_suf})"
                    if pdesc not in grp["pins"]:
                        grp["pins"].append(pdesc)
                    if dt_pc:
                        for tok in dt_pc.split():
                            if tok not in grp["dt_pinctrl_phandles"]:
                                grp["dt_pinctrl_phandles"].append(tok)

    explicit_refs = _explicit_connector_prereq_refs(state.selected_conns, retained_pins=retained_dt_pins)
    prereqs = _scoped_prerequisites(state, direct_ctrl_ids=direct_ctrl_ids, explicit_refs=explicit_refs)
    prereq_ids = {pr["id"] for pr in prereqs}

    # Controller default_pinctrl fallback when no pad-level group exists
    existing_ctrls = {c for (c, _m) in pinctrl_acc}
    for cref in sorted(direct_ctrl_ids):
        cobj = soc_ctrls.get(cref)
        if cobj and cobj.get("default_pinctrl") and cref not in existing_ctrls:
            pinctrl_acc[(cref, "default")] = {
                "controller_ref": cref,
                "mux_group": "default",
                "pins": [f"{cref}:bus_default"],
                "dt_pinctrl_phandles": cobj["default_pinctrl"].split(),
            }

    upstream_ctrls = {pr["controller_ref"] for pr in prereqs if pr.get("controller_ref")}
    all_ctrl_ids = direct_ctrl_ids | upstream_ctrls

    obs_bindings_map = state.rev_data.get("observation_status", {}).get("controller_bindings", {})

    controllers_out: List[Dict[str, Any]] = []
    primary_soc_src = soc_sources[:1]
    for cid in sorted(all_ctrl_ids):
        sc = soc_ctrls.get(cid)
        if not sc:
            continue
        dt_lbl: Any = sc["dt_label"]
        if sc.get("dt_label_by_branch"):
            dt_lbl = _resolve_branch_field(sc["dt_label_by_branch"], state.branch)
        c_entry: Dict[str, Any] = {
            "id": cid,
            "type": sc["type"],
            "mmio": sc["mmio"],
            "dt_label": dt_lbl,
            "sources": primary_soc_src,
        }
        for opt in ("compatible", "default_pinctrl", "dma", "max_freq_hz", "bus_hint"):
            if sc.get(opt) is not None:
                c_entry[opt] = sc[opt]
        if state.branch:
            ob = obs_bindings_map.get(state.branch, {}).get(cid)
            if ob:
                c_entry["observation_hints"] = ob
                if ob.get("bus_hint"):
                    c_entry["bus_hint"] = ob["bus_hint"]
                if ob.get("chardev_hint"):
                    c_entry["chardev_hint"] = ob["chardev_hint"]
        else:
            per_br_obs = {
                bn: obs_bindings_map[bn][cid]
                for bn in SUPPORTED_BRANCHES
                if cid in obs_bindings_map.get(bn, {})
            }
            if per_br_obs:
                c_entry["observation_hints"] = per_br_obs
        controllers_out.append(c_entry)

    pipelines_out: List[Dict[str, Any]] = []
    for pid in sorted(matched_pipe_ids):
        pl = soc_pipes.get(pid)
        if not pl:
            continue
        if state.branch and pl.get("branch") and pl["branch"] != state.branch:
            continue
        stages_out = []
        for st in pl.get("stages", []):
            sd: Dict[str, Any] = {
                "role": st["role"],
                "dt_label": st["dt_label"],
                "default_pinctrl": st.get("default_pinctrl"),
            }
            if st.get("ports_hint"):
                sd["ports_hint"] = st["ports_hint"]
            st_branches = st.get("branches")
            if state.branch:
                if isinstance(st_branches, dict) and state.branch in st_branches:
                    sbr = st_branches[state.branch]
                    sd["dt_label"] = sbr.get("dt_label", sd["dt_label"])
                    if sbr.get("default_pinctrl"):
                        sd["default_pinctrl"] = sbr["default_pinctrl"]
            elif isinstance(st_branches, dict) and st_branches:
                dt_by_br = {
                    bn: (st_branches[bn].get("dt_label") if bn in st_branches else st["dt_label"])
                    for bn in SUPPORTED_BRANCHES
                }
                if len(set(dt_by_br.values())) > 1:
                    sd["dt_label"] = dt_by_br
                pc_by_br = {
                    bn: (
                        st_branches[bn].get("default_pinctrl", st.get("default_pinctrl"))
                        if bn in st_branches
                        else st.get("default_pinctrl")
                    )
                    for bn in SUPPORTED_BRANCHES
                }
                if len(set(pc_by_br.values())) > 1:
                    sd["default_pinctrl"] = pc_by_br
            stages_out.append(sd)
        pipelines_out.append(
            {
                "id": pl["id"],
                "interface": pl["interface"],
                "head_controller_ref": pl["head_controller_ref"],
                "branch": pl.get("branch"),
                "stages": stages_out,
            }
        )

    all_slots = state.rev_data.get("slot_allocations", [])
    if not any((state.target, state.target_kind, state.interface)):
        slots_out = list(all_slots)
    else:
        sel_tids = {t["id"] for t in state.selected_targets}
        touched_pools = {a["pool"] for a in all_slots if a.get("owner_target_ref") in sel_tids}
        slots_out = [a for a in all_slots if a.get("pool") in touched_pools or a.get("owner_target_ref") in sel_tids]

    pinctrl_groups = [pinctrl_acc[k] for k in sorted(pinctrl_acc)]
    groups_by_ctrl: Dict[str, Dict[str, List[str]]] = {}
    for pg in pinctrl_groups:
        groups_by_ctrl.setdefault(pg["controller_ref"], {})[pg["mux_group"]] = pg["pins"]
    mux_conflicts: List[Dict[str, Any]] = []
    for cref in sorted(groups_by_ctrl):
        mgrps = sorted(m for m in groups_by_ctrl[cref] if m != "default")
        if len(mgrps) >= 2:
            mux_conflicts.append(
                {
                    "controller_ref": cref,
                    "mux_groups": mgrps,
                }
            )

    br_src = state.rev_data.get("board_resources", {})
    occ_nodes = [
        {
            **item,
            "dt_label": _resolve_branch_field(item.get("dt_label"), state.branch),
            "default_status": _resolve_branch_field(item.get("default_status"), state.branch),
        }
        for item in br_src.get("occupied_nodes", [])
        if not any((state.target, state.target_kind, state.interface))
        or item["id"] in prereq_ids
        or item.get("controller_ref") in direct_ctrl_ids
    ]
    brd_clocks = [
        {
            **clk,
            "dt_label": _resolve_branch_field(clk.get("dt_label"), state.branch),
            "default_status": _resolve_branch_field(clk.get("default_status"), state.branch),
        }
        for clk in br_src.get("board_clocks", [])
        if not any((state.target, state.target_kind, state.interface))
        or clk["id"] in prereq_ids
        or clk["id"] in conn_clock_refs
        or clk.get("controller_ref") in direct_ctrl_ids
    ]
    brd_rails = [
        {
            **r,
            "dt_label": _resolve_branch_field(r.get("dt_label"), state.branch),
            "default_status": _resolve_branch_field(r.get("default_status"), state.branch),
        }
        for r in br_src.get("power_rails", [])
        if not any((state.target, state.target_kind, state.interface))
        or r["id"] in prereq_ids
        or r["id"] in conn_rail_refs
    ]
    board_resources_out = {
        "occupied_nodes": occ_nodes,
        "board_clocks": brd_clocks,
        "power_rails": brd_rails,
        "control_signals": control_signals_out,
        "prerequisites": prereqs,
    }

    raw_branches = state.rev_data.get("branches", {})
    if state.branch:
        b_copy = {
            k: v
            for k, v in copy.deepcopy(raw_branches[state.branch]).items()
            if k not in ("uboot_env_location", "boot_order")
        }
        b_copy["available_overlays"] = _slim_overlays(b_copy.get("available_overlays", []))
        b_copy["branch_disambiguation_required"] = False
        branch_ctx: Any = b_copy
    else:
        branch_ctx = {}
        for bn, bv in sorted(raw_branches.items()):
            bc = {
                k: v
                for k, v in copy.deepcopy(bv).items()
                if k not in ("uboot_env_location", "boot_order")
            }
            bc["available_overlays"] = _slim_overlays(bc.get("available_overlays", []))
            bc["branch_disambiguation_required"] = True
            branch_ctx[bn] = bc

    return_dt_prereq_ids = prereq_ids
    _ = return_dt_prereq_ids

    sel_tids = {t["id"] for t in state.selected_targets}
    discs = [
        d
        for d in state.rev_data.get("dt_discrepancies", [])
        if (not sel_tids or d.get("target_ref") in sel_tids)
        and (not state.branch or d.get("branch") == state.branch)
    ]

    dt_out: Dict[str, Any] = {
        "controllers": controllers_out,
        "pipelines": pipelines_out,
        "slot_allocations": slots_out,
        "pinctrl_groups": pinctrl_groups,
        "mux_group_conflicts": mux_conflicts,
        "board_resources": board_resources_out,
        "branch_context": branch_ctx,
        "dt_discrepancies": discs,
    }
    if state.selected_mods:
        dt_out["internal_modules"] = [_project_module(m, state.branch) for m in state.selected_mods]
    return dt_out


def _project_power(state: _LookupState) -> Dict[str, Any]:
    all_rails = state.rev_data.get("power_rails", [])
    rail_by_id = {r["id"]: r for r in all_rails}
    if any((state.target, state.target_kind, state.interface)):
        sel_tids = {t["id"] for t in state.selected_targets}
        keep_rail_ids: Set[str] = set()
        for t in state.selected_targets:
            for rref in t.get("power_rail_refs", []):
                if rref in rail_by_id:
                    keep_rail_ids.add(rref)
            for sref in t.get("supply_rail_refs", []):
                sr_id = sref.get("rail_ref") if isinstance(sref, dict) else sref
                if sr_id and sr_id in rail_by_id:
                    keep_rail_ids.add(sr_id)
            for pid in t.get("prerequisite_ids", []):
                if pid in rail_by_id:
                    keep_rail_ids.add(pid)
        for r in all_rails:
            if set(r.get("shared_targets", [])) & sel_tids:
                keep_rail_ids.add(r["id"])
        changed = True
        while changed:
            changed = False
            for rid in list(keep_rail_ids):
                r_obj = rail_by_id.get(rid, {})
                deps = list(r_obj.get("depends_on_refs", []))
                if r_obj.get("power_rail_ref"):
                    deps.append(r_obj["power_rail_ref"])
                for dep in deps:
                    if dep in rail_by_id and dep not in keep_rail_ids:
                        keep_rail_ids.add(dep)
                        changed = True
        scoped_rails = [r for r in all_rails if r["id"] in keep_rail_ids]
    else:
        scoped_rails = all_rails

    dvfs_rails: List[Dict[str, Any]] = []
    switched_rails: List[Dict[str, Any]] = []
    for rail in scoped_rails:
        cat = rail.get("category")
        if cat == "dvfs":
            item: Dict[str, Any] = {
                "id": rail["id"],
                "domain": rail.get("domain"),
                "dt_label": _resolve_branch_field(rail.get("dt_label"), state.branch),
                "pmic_ref": rail.get("pmic_ref"),
                "suspend_policy": rail.get("suspend_policy"),
                "sources": rail.get("sources", []),
            }
            for mv_k in ("nominal_mv", "min_mv", "max_mv"):
                if mv_k in rail:
                    item[mv_k] = rail[mv_k]
            dvfs_rails.append(item)
        elif cat == "peripheral_switched":
            item = {
                "id": rail["id"],
                "domain": rail.get("domain"),
                "dt_label": _resolve_branch_field(rail.get("dt_label"), state.branch),
                "pmic_ref": rail.get("pmic_ref"),
                "enable_gpio": rail.get("enable_gpio"),
                "active_state": rail.get("active_state"),
                "suspend_policy": rail.get("suspend_policy"),
                "shared_targets": rail.get("shared_targets", []),
                "sources": rail.get("sources", []),
            }
            for mv_k in ("nominal_mv", "min_mv", "max_mv"):
                if mv_k in rail:
                    item[mv_k] = rail[mv_k]
            switched_rails.append(item)
    return {
        "dvfs_rails": dvfs_rails,
        "switched_peripheral_rails": switched_rails,
    }


def _project_system_traits(state: _LookupState) -> Dict[str, Any]:
    st = copy.deepcopy(state.rev_data.get("system_traits", {}))
    if state.branch:
        bmt = st.get("boot_media_topology", {})
        bmt["uboot_env_location"] = _filter_branch_dict(bmt.get("uboot_env_location"), state.branch)
        bmt["boot_order"] = _filter_branch_dict(bmt.get("boot_order"), state.branch)
        dao = st.get("dtb_and_overlays", {})
        for k in ("fdt_file", "overlay_prefix", "default_overlays", "boot_overlay_delivery"):
            dao[k] = _filter_branch_dict(dao.get(k), state.branch)
        wdt = st.get("watchdog", {})
        if isinstance(wdt.get("dt_label"), dict):
            wdt["dt_label"] = _filter_branch_dict(wdt["dt_label"], state.branch)
        if isinstance(wdt.get("default_status"), dict):
            wdt["default_status"] = _filter_branch_dict(wdt["default_status"], state.branch)
        obs_by_br = state.rev_data.get("observation_status", {}).get("by_branch", {})
        if state.branch in obs_by_br:
            st["observation_status"] = dict(obs_by_br[state.branch])
    return st


def _project_occupied(state: _LookupState) -> Dict[str, Any]:
    br = state.rev_data.get("board_resources", {})
    out: Dict[str, Any] = {}
    for key, src_key in (
        ("onboard_occupied", "occupied_nodes"),
        ("onboard_controls", "onboard_controls"),
        ("board_bridges", "board_bridges"),
    ):
        items = []
        for item in br.get(src_key, []):
            ic = copy.deepcopy(item)
            ic["dt_label"] = _resolve_branch_field(ic.get("dt_label"), state.branch)
            ic["default_status"] = _resolve_branch_field(ic.get("default_status"), state.branch)
            items.append(ic)
        out[key] = items
    return out


def _collect_scoped_sources(
    state: _LookupState,
    *,
    scoped_prereq_ids: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    raw_sources = state.rev_data.get("sources", [])
    sources: List[Dict[str, Any]] = []
    sel_conn_ids = state.selected_conn_ids
    has_target_scope = any((state.target, state.target_kind, state.interface))
    sel_tids = {t["id"] for t in state.selected_targets}
    has_dt_discrepancy = any(
        (not sel_tids or d.get("target_ref") in sel_tids)
        and (not state.branch or d.get("branch") == state.branch)
        for d in state.rev_data.get("dt_discrepancies", [])
    )

    for s in raw_sources:
        kind = s.get("kind", "")
        loc = s.get("locator", "")
        path_u = s.get("path_or_url", "")
        if state.branch and kind == "dts":
            if loc == "vendor board DTS" and state.branch != "vendor":
                continue
            if loc == "edge board DTS" and state.branch != "edge":
                continue
        if state.fields == "power":
            if kind == "dts":
                sources.append(s)
            continue
        if state.fields == "modules":
            if kind == "dts" and loc in ("vendor board DTS", "edge board DTS") and not path_u.endswith(".dtsi"):
                sources.append(s)
            continue
        if state.fields == "system-traits":
            if kind in ("dts", "armbian_conf", "boot_script", "board_observation"):
                sources.append(s)
            continue
        if state.fields == "occupied":
            if kind in ("dts", "board_observation") or (kind == "schematic" and "IO domains" in loc):
                sources.append(s)
            continue
        if state.fields == "pins":
            if kind == "schematic":
                if " connector " in loc and has_target_scope:
                    if any(f"({cid})" in loc for cid in sel_conn_ids):
                        sources.append(s)
                else:
                    sources.append(s)
            elif kind == "dts" and not path_u.endswith(".dtsi") and has_dt_discrepancy:
                sources.append(s)
            continue
        # summary, dt, all
        if kind == "schematic" and " connector " in loc and has_target_scope:
            if any(f"({cid})" in loc for cid in sel_conn_ids):
                sources.append(s)
            continue
        if (
            state.fields in ("dt", "all")
            and path_u.endswith("-cam.dtsi")
            and state.interface != "mipi_csi"
            and (
                bool(state.interface)
                or (
                    has_target_scope
                    and not any("mipi_csi" in t.get("interfaces", []) for t in state.selected_targets)
                )
            )
        ):
            continue
        sources.append(s)

    if state.fields in ("summary", "dt", "system-traits", "occupied", "all"):
        obs_srcs_by_br = state.rev_data.get("observation_sources_by_branch", {})
        if state.branch:
            sources.extend(obs_srcs_by_br.get(state.branch, []))
        else:
            for bn in SUPPORTED_BRANCHES:
                sources.extend(obs_srcs_by_br.get(bn, []))

    if state.fields in ("dt", "modules", "all"):
        soc_srcs = state.soc_obj.get("sources", [])
        if state.fields == "dt" and state.interface:
            soc_srcs = [s for s in soc_srcs if s.get("kind") == "dts" and "base_dtsi" in s.get("locator", "")]
        sources.extend(soc_srcs)

    part_sources = state.bdata.get("part_sources", {})
    used_parts: Set[str] = set()
    if state.fields in ("pins", "dt", "occupied", "all"):
        if state.fields in ("pins", "all") or (state.fields == "dt" and not state.interface):
            for c in state.selected_conns:
                fc, _ = _filter_pins_for_interface(c, state.interface)
                for p in fc.get("pins", []):
                    for plim in p.get("part_limits", []):
                        if plim.get("part_id"):
                            used_parts.add(plim["part_id"])
        if state.fields in ("occupied", "all"):
            for br in state.rev_data.get("board_resources", {}).get("board_bridges", []):
                if br.get("part_ref"):
                    used_parts.add(br["part_ref"])
        elif state.fields == "dt":
            for br in state.rev_data.get("board_resources", {}).get("board_bridges", []):
                if br.get("part_ref") and (scoped_prereq_ids is None or br["id"] in scoped_prereq_ids):
                    used_parts.add(br["part_ref"])
    for pid in sorted(used_parts):
        sources.extend(part_sources.get(pid, []))
    if state.fields in ("modules", "dt", "all"):
        for m in state.selected_mods:
            sources.extend(m.get("sources", []))
    return _dedupe_sources(sources)


def _stage_project_and_budget(state: _LookupState) -> Dict[str, Any]:
    scoped_prereq_ids: Optional[Set[str]] = None
    if state.fields == "summary":
        data_out = _project_summary(state)
    elif state.fields == "pins":
        data_out = _project_pins(state)
    elif state.fields == "modules":
        data_out = _project_modules(state)
    elif state.fields == "dt":
        data_out = _project_dt(state)
        scoped_prereq_ids = {
            pr["id"] for pr in data_out.get("board_resources", {}).get("prerequisites", [])
        }
    elif state.fields == "power":
        data_out = _project_power(state)
    elif state.fields == "system-traits":
        data_out = _project_system_traits(state)
    elif state.fields == "occupied":
        data_out = _project_occupied(state)
    else:
        dt_part = _project_dt(state)
        scoped_prereq_ids = {
            pr["id"] for pr in dt_part.get("board_resources", {}).get("prerequisites", [])
        }
        data_out = {
            "summary": _project_summary(state),
            "pins": _project_pins(state),
            "modules": _project_modules(state),
            "dt": dt_part,
            "power": _project_power(state),
            "system_traits": _project_system_traits(state),
            "occupied": _project_occupied(state),
        }

    gaps = [
        g
        for g in state.rev_data.get("gaps", [])
        if not state.branch or g.get("branch") in (None, state.branch)
    ]
    conflicts = [
        c
        for c in state.rev_data.get("conflicts", [])
        if not state.branch or c.get("branch") in (None, state.branch)
    ]

    envelope: Dict[str, Any] = {
        "status": "ok",
        "schema_version": SCHEMA_VERSION,
        "scope": {
            "soc": state.board_soc,
            "board": state.bid,
            "revision": state.selected_rev,
            "branch": state.branch,
        },
        "sources": _collect_scoped_sources(state, scoped_prereq_ids=scoped_prereq_ids),
        "related_topics": state.related_topics,
        "gaps": gaps,
        "conflicts": conflicts,
        "data": data_out,
    }

    is_single_mod = len(state.selected_targets) == 1 and state.selected_targets[0].get("target_kind") == "internal_module"
    is_targeted = bool(
        state.fields != "all"
        and (
            (state.target and state.interface)
            or is_single_mod
            or state.fields in ("power", "system-traits", "occupied", "modules")
        )
    )
    max_bytes = TARGETED_MAX_BYTES if is_targeted else BROAD_MAX_BYTES
    return compact_response(
        envelope,
        max_bytes,
        matched_conn_ids=state.selected_conn_ids,
        requested_interface=state.interface,
        matched_mod_labels=state.selected_mod_labels,
        has_target_or_iface_scope=bool(state.target or state.target_kind or state.interface),
    )


def run_lookup(
    catalog: Dict[str, Any],
    *,
    soc: Optional[str] = None,
    board: Optional[str] = None,
    revision: Optional[str] = None,
    branch: Optional[str] = None,
    target: Optional[str] = None,
    target_kind: Optional[str] = None,
    interface: Optional[str] = None,
    fields: str = "summary",
) -> Tuple[Dict[str, Any], int]:
    """Execute 4-stage read-only lookup: Resolve -> Select -> Project -> Budget."""
    state = _LookupState(
        catalog=catalog,
        soc=soc,
        board=board,
        revision=revision,
        branch=branch,
        target=target,
        target_kind=target_kind,
        interface=interface,
        fields=fields,
    )
    blocked_or_err = _stage_resolve(state)
    if blocked_or_err is not None:
        if blocked_or_err["status"] == "ok":
            return blocked_or_err, 0
        exit_code = 2 if blocked_or_err["status"] == "blocked" else 1
        return blocked_or_err, exit_code

    sel_err = _stage_select(state)
    if sel_err is not None:
        return sel_err, 1

    return _stage_project_and_budget(state), 0


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = _JsonArgumentParser(
        prog="cli.py",
        description="Read-only runtime hardware lookup CLI for seeed-rk-peripherals v2.0.0",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_lookup = sub.add_parser("lookup", help="Query scoped hardware facts from catalog.json v2")
    p_lookup.add_argument("--soc", default=None)
    p_lookup.add_argument("--board", default=None)
    p_lookup.add_argument("--revision", default=None)
    p_lookup.add_argument("--branch", default=None, choices=SUPPORTED_BRANCHES)
    p_lookup.add_argument("--target", default=None)
    p_lookup.add_argument("--target-kind", default=None, choices=SUPPORTED_TARGET_KINDS)
    p_lookup.add_argument("--interface", default=None)
    p_lookup.add_argument("--fields", default="summary", choices=SUPPORTED_FIELDS)
    p_lookup.add_argument(
        "--skill-dir",
        default=str(SCRIPT_DIR.parent),
        help="Path to seeed-rk-peripherals skill root (defaults to parent of scripts/)",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except _CliArgError as exc:
        err = _error_envelope(
            status="error",
            code="INVALID_ARGUMENT",
            message=str(exc),
        )
        print(json.dumps(err, ensure_ascii=False, separators=(",", ":")))
        return 1

    if args.command == "lookup":
        try:
            catalog = load_catalog(Path(args.skill_dir))
        except (FileNotFoundError, ValueError, json.JSONDecodeError, OSError) as exc:
            err = _error_envelope(
                status="error",
                code="CATALOG_ERROR",
                message=str(exc),
            )
            print(json.dumps(err, ensure_ascii=False, separators=(",", ":")))
            return 1

        result, exit_code = run_lookup(
            catalog,
            soc=args.soc,
            board=args.board,
            revision=args.revision,
            branch=args.branch,
            target=args.target,
            target_kind=args.target_kind,
            interface=args.interface,
            fields=args.fields,
        )
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        return exit_code

    err = _error_envelope(status="error", code="INVALID_ARGUMENT", message="Unknown subcommand")
    print(json.dumps(err, ensure_ascii=False, separators=(",", ":")))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
