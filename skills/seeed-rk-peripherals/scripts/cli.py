#!/usr/bin/env python3
"""Read-only runtime CLI for seeed-rk-peripherals v2.0.0: lookup, reconcile, and probe.

Python >= 3.11 standard library only:
- Zero imports from maintainer tools, xml.*, or markdown/yaml parsers.
- Zero XML fallback parsing (reads pre-compiled assets/catalog.json v2 only).
- Zero board/SoC/EEPROM-specific branches.
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import probe  # noqa: E402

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
# Host-side probe snapshot validation & static reconcile (E02-REQ-16, 17)
# ---------------------------------------------------------------------------

_MMIO_TOKEN_RE = re.compile(r"([0-9a-fA-F]{8}\.[A-Za-z0-9_-]+)")


def _matches_json_type(val: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(val, dict)
    if expected == "array":
        return isinstance(val, list)
    if expected == "string":
        return isinstance(val, str)
    if expected == "integer":
        return isinstance(val, int) and not isinstance(val, bool)
    if expected == "number":
        return isinstance(val, (int, float)) and not isinstance(val, bool)
    if expected == "boolean":
        return isinstance(val, bool)
    if expected == "null":
        return val is None
    return False


def _validate_json_node(
    val: Any,
    node: Dict[str, Any],
    defs: Dict[str, Any],
    ctx: str,
    errors: List[str],
) -> None:
    if "$ref" in node:
        ref = node["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/$defs/"):
            errors.append(f"{ctx}: unsupported schema $ref {ref!r}")
            return
        key = ref[len("#/$defs/") :]
        target = defs.get(key)
        if not isinstance(target, dict):
            errors.append(f"{ctx}: missing schema $defs/{key}")
            return
        _validate_json_node(val, target, defs, ctx, errors)

    if "const" in node and val != node["const"]:
        errors.append(f"{ctx}: expected const {node['const']!r}, got {val!r}")

    if "enum" in node and val not in node["enum"]:
        errors.append(f"{ctx}: value {val!r} not in enum {node['enum']}")

    if "type" in node:
        tval = node["type"]
        allowed = [tval] if isinstance(tval, str) else list(tval)
        if not any(_matches_json_type(val, t) for t in allowed):
            errors.append(f"{ctx}: expected type {tval}, got {type(val).__name__}")
            return

    if isinstance(val, str):
        if "minLength" in node and len(val) < int(node["minLength"]):
            errors.append(f"{ctx}: string length {len(val)} < minLength {node['minLength']}")
        if "pattern" in node and re.search(node["pattern"], val) is None:
            errors.append(f"{ctx}: string {val!r} does not match pattern {node['pattern']!r}")

    if isinstance(val, list):
        if "minItems" in node and len(val) < int(node["minItems"]):
            errors.append(f"{ctx}: array length {len(val)} < minItems {node['minItems']}")
        if isinstance(node.get("items"), dict):
            for idx, item in enumerate(val):
                _validate_json_node(item, node["items"], defs, f"{ctx}[{idx}]", errors)

    if isinstance(val, dict):
        for req in node.get("required", []):
            if req not in val:
                errors.append(f"{ctx}: missing required key '{req}'")
        props = node.get("properties", {})
        addl = node.get("additionalProperties", True)
        for k, v in val.items():
            if k in props:
                _validate_json_node(v, props[k], defs, f"{ctx}.{k}", errors)
            elif addl is False:
                errors.append(f"{ctx}: undeclared property '{k}' (additionalProperties=false)")
            elif isinstance(addl, dict):
                _validate_json_node(v, addl, defs, f"{ctx}.{k}", errors)


def validate_probe_snapshot(snapshot: Any, skill_dir: Path | str) -> List[str]:
    """Validate probe snapshot against assets/schemas/probe-snapshot.schema.json via stdlib json."""
    schema_path = Path(skill_dir) / "assets" / "schemas" / "probe-snapshot.schema.json"
    if not schema_path.is_file():
        return [f"probe-snapshot.schema.json not found at {schema_path}"]
    try:
        schema_doc = json.loads(schema_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"failed to load {schema_path}: {exc}"]
    errors: List[str] = []
    defs = schema_doc.get("$defs", {}) if isinstance(schema_doc, dict) else {}
    _validate_json_node(snapshot, schema_doc, defs, "$", errors)
    return errors


def _format_i2c_addr_hex4(addr: Optional[str]) -> Optional[str]:
    if not addr:
        return None
    try:
        return f"{int(addr, 16):04x}"
    except ValueError:
        return None


def _evaluate_nvmem_against_eeprom(
    nvmem_wrap: Dict[str, Any],
    ee: Dict[str, Any],
    soc_ctrls: Dict[str, Any],
) -> Dict[str, Any]:
    if not ee.get("present"):
        return {"status": "not_applicable", "matched_device": None}

    addr_hex4 = _format_i2c_addr_hex4(ee.get("address"))
    ctrl_ref = ee.get("i2c_controller_ref")
    ctrl_mmio = (soc_ctrls.get(ctrl_ref) or {}).get("mmio") if ctrl_ref else None
    nv_state = nvmem_wrap.get("state")
    nv_val = nvmem_wrap.get("value")

    if not isinstance(nv_val, list):
        return {
            "status": "permission_denied" if nv_state == "permission_denied" else "not_present",
            "matched_device": None,
            "expected_controller": ctrl_ref,
            "expected_address": ee.get("address"),
        }

    candidates: List[Dict[str, Any]] = []
    for entry in nv_val:
        if not isinstance(entry, dict):
            continue
        dev = str(entry.get("device") or "").lower()
        sp = str(entry.get("sysfs_path") or "").lower()
        rp = str(entry.get("resolved_path") or "").lower()
        addr_match = bool(addr_hex4 and (f"-{addr_hex4}" in dev or f"-{addr_hex4}" in sp or f"-{addr_hex4}" in rp))
        if not addr_match:
            continue
        if ctrl_mmio and rp and ctrl_mmio.lower() not in rp:
            continue
        candidates.append(entry)

    if not candidates:
        return {
            "status": "permission_denied" if nv_state == "permission_denied" else "not_present",
            "matched_device": None,
            "expected_controller": ctrl_ref,
            "expected_address": ee.get("address"),
        }

    entry = candidates[0]
    if entry.get("state") == "permission_denied":
        return {
            "status": "permission_denied",
            "matched_device": entry,
            "expected_controller": ctrl_ref,
            "expected_address": ee.get("address"),
        }
    if entry.get("state") == "unknown":
        return {
            "status": "unknown",
            "matched_device": entry,
            "expected_controller": ctrl_ref,
            "expected_address": ee.get("address"),
        }

    hex_prefix = str(entry.get("hex_prefix") or "").lower()
    ascii_val = str(entry.get("ascii") or "")
    is_blank = (not hex_prefix) or set(hex_prefix) <= {"f"} or set(hex_prefix) <= {"0"}
    if is_blank:
        return {
            "status": "blank_or_unprogrammed",
            "matched_device": entry,
            "expected_controller": ctrl_ref,
            "expected_address": ee.get("address"),
            "expected_magic_hex": ee.get("magic_hex"),
            "expected_board_code": ee.get("board_code"),
        }

    magic_hex = str(ee.get("magic_hex") or "").lower()
    board_code = str(ee.get("board_code") or "")
    magic_match = bool(magic_hex and (hex_prefix.startswith(magic_hex) or magic_hex.startswith(hex_prefix)))
    code_match = bool(not magic_hex and board_code and board_code in ascii_val)
    return {
        "status": "matched" if (magic_match or code_match) else "mismatch",
        "matched_device": entry,
        "expected_controller": ctrl_ref,
        "expected_address": ee.get("address"),
        "expected_magic_hex": ee.get("magic_hex"),
        "expected_board_code": ee.get("board_code"),
    }


def run_reconcile(
    catalog: Dict[str, Any],
    snapshot: Any,
    *,
    skill_dir: Path | str = SCRIPT_DIR.parent,
    board: Optional[str] = None,
    revision: Optional[str] = None,
    branch: Optional[str] = None,
) -> Tuple[Dict[str, Any], int]:
    """Statically reconcile a probe snapshot 2.0.0 against catalog.json v2."""
    val_errs = validate_probe_snapshot(snapshot, skill_dir)
    if val_errs:
        return (
            _error_envelope(
                status="error",
                code="INVALID_PROBE_SNAPSHOT",
                message="; ".join(val_errs[:5]),
            ),
            1,
        )

    if snapshot.get("status") == "host_mismatch":
        return (
            _error_envelope(
                status="blocked",
                code="HOST_MISMATCH",
                message=(
                    "Probe snapshot has status='host_mismatch'; target hardware DT compatible was not observed."
                ),
                candidates=_board_candidates(catalog),
                disambiguation_check=(
                    "Run 'scripts/probe.py' directly on the target board or via 'ssh <board> python3 - < scripts/probe.py'."
                ),
            ),
            2,
        )

    if branch and branch not in SUPPORTED_BRANCHES:
        return (
            _error_envelope(
                status="error",
                code="INVALID_ARGUMENT",
                message=f"Unsupported --branch '{branch}'. Expected one of {SUPPORTED_BRANCHES}.",
            ),
            1,
        )

    boards = catalog.get("boards", {})
    socs = catalog.get("socs", {})

    if board and board not in boards:
        return (
            _error_envelope(
                status="blocked",
                code="UNKNOWN_BOARD",
                message=f"Board '{board}' is not archived in catalog.json.",
                candidates=_board_candidates(catalog),
                disambiguation_check="Verify --board ID against references/SUPPORT.md.",
            ),
            2,
        )
    if board and revision and revision not in boards[board].get("revisions", {}):
        avail = sorted(boards[board].get("revisions", {}).keys())
        return (
            _error_envelope(
                status="blocked",
                code="UNKNOWN_REVISION",
                message=f"Revision '{revision}' is not archived for '{board}'.",
                candidates=[{"board": board, "available_revisions": avail}],
                disambiguation_check=f"Check PCB silkscreen revision against: {', '.join(avail)}.",
            ),
            2,
        )

    ident = snapshot["identity"]
    os_img = snapshot["os_and_image"]
    boot_st = snapshot["boot_and_storage"]
    dt_drv = snapshot["devicetree_and_drivers"]
    ctrl_nodes = snapshot["controller_nodes"]
    int_mods_snap = snapshot["internal_modules"]

    compat_list: List[str] = (
        ident["compatible"]["value"]
        if ident["compatible"]["state"] == "observed" and isinstance(ident["compatible"]["value"], list)
        else []
    )
    armbian_rel: Dict[str, Any] = (
        os_img["armbian_release"]["value"]
        if os_img["armbian_release"]["state"] == "observed" and isinstance(os_img["armbian_release"]["value"], dict)
        else {}
    )
    armbian_img_rel: Dict[str, Any] = (
        os_img["armbian_image_release"]["value"]
        if os_img["armbian_image_release"]["state"] == "observed"
        and isinstance(os_img["armbian_image_release"]["value"], dict)
        else {}
    )
    armbian_board = armbian_rel.get("BOARD") or armbian_img_rel.get("BOARD")
    nvmem_wrap = ident["nvmem_devices"]

    matched_boards: List[Dict[str, Any]] = []
    match_details: Dict[str, Dict[str, Any]] = {}

    for bid, bdata in sorted(boards.items()):
        soc_ref = bdata["soc_ref"]
        soc_obj = socs.get(soc_ref, {})
        soc_ctrls = soc_obj.get("controllers", {})
        revs_map = bdata.get("revisions", {})
        avail_revs = sorted(revs_map.keys())
        rep_rev = revision if (revision and revision in revs_map) else avail_revs[0]
        rep_rdata = revs_map[rep_rev]

        compat_branch_hits: List[str] = []
        for rev_k, rdata in sorted(revs_map.items()):
            _ = rev_k
            for bn, bv in sorted(rdata.get("branches", {}).items()):
                rc = bv.get("root_compatible")
                if rc and rc in compat_list and bn not in compat_branch_hits:
                    compat_branch_hits.append(bn)

        board_name_hit = bool(
            armbian_board and (armbian_board == bid or armbian_board in bdata.get("aliases", []))
        )
        ee = rep_rdata.get("system_traits", {}).get("identity_eeprom", {})
        ee_eval = _evaluate_nvmem_against_eeprom(nvmem_wrap, ee, soc_ctrls)

        signals: List[str] = []
        if compat_branch_hits:
            signals.append("compatible")
        if board_name_hit:
            signals.append("armbian_release.BOARD")
        if ee_eval["status"] == "matched":
            signals.append("nvmem_devices")

        if signals:
            matched_boards.append(
                {
                    "board": bid,
                    "soc": soc_ref,
                    "commercial_name": bdata.get("commercial_name"),
                    "matched_signals": signals,
                    "compatible_branch_hits": compat_branch_hits,
                    "eeprom_status": ee_eval["status"],
                    "available_revisions": avail_revs,
                }
            )
        match_details[bid] = {
            "compat_branch_hits": compat_branch_hits,
            "board_name_hit": board_name_hit,
            "eeprom_eval": ee_eval,
        }

    mismatches: List[Dict[str, Any]] = []
    gaps: List[Dict[str, Any]] = []

    if board:
        selected_bid = board
        matched_ids = [m["board"] for m in matched_boards]
        if matched_ids and selected_bid not in matched_ids:
            mismatches.append(
                {
                    "id": "mismatch-cli-board",
                    "subject": "board_identity",
                    "attribute": "board",
                    "expected": selected_bid,
                    "observed": matched_ids,
                }
            )
    else:
        if not matched_boards:
            return (
                _error_envelope(
                    status="blocked",
                    code="UNKNOWN_BOARD",
                    message="Probe snapshot did not match any archived board in catalog.json.",
                    candidates=_board_candidates(catalog),
                    disambiguation_check=(
                        "Verify /proc/device-tree/compatible and /etc/armbian-release against references/SUPPORT.md."
                    ),
                ),
                2,
            )
        if len(matched_boards) > 1:
            return (
                _error_envelope(
                    status="blocked",
                    code="BOARD_REQUIRED",
                    message="Probe snapshot matched multiple archived boards; pass --board.",
                    candidates=matched_boards,
                    disambiguation_check="Confirm exact board model from PCB silkscreen and pass --board.",
                ),
                2,
            )
        selected_bid = matched_boards[0]["board"]

    bdata = boards[selected_bid]
    board_soc = bdata["soc_ref"]
    soc_obj = socs.get(board_soc, {})
    revs_map = bdata.get("revisions", {})
    avail_revs = sorted(revs_map.keys())
    if revision:
        if revision not in revs_map:
            return (
                _error_envelope(
                    status="blocked",
                    code="UNKNOWN_REVISION",
                    message=f"Revision '{revision}' is not archived for '{selected_bid}'.",
                    candidates=[{"board": selected_bid, "available_revisions": avail_revs}],
                    disambiguation_check=f"Check PCB silkscreen revision against: {', '.join(avail_revs)}.",
                ),
                2,
            )
        selected_rev = revision
    elif len(avail_revs) == 1:
        selected_rev = avail_revs[0]
    else:
        return (
            _error_envelope(
                status="blocked",
                code="REVISION_REQUIRED",
                message=f"Board '{selected_bid}' has multiple revisions ({', '.join(avail_revs)}); pass --revision.",
                candidates=[{"board": selected_bid, "available_revisions": avail_revs}],
                disambiguation_check="Read PCB revision label on silkscreen and pass --revision <rev>.",
            ),
            2,
        )

    rev_data = revs_map[selected_rev]
    sel_detail = match_details[selected_bid]
    ee_eval = _evaluate_nvmem_against_eeprom(
        nvmem_wrap,
        rev_data.get("system_traits", {}).get("identity_eeprom", {}),
        soc_obj.get("controllers", {}),
    )
    if ee_eval["status"] == "blank_or_unprogrammed":
        gaps.append(
            {
                "id": "gap-eeprom-unprogrammed",
                "kind": "blank_or_unprogrammed_eeprom",
                "missing_fields": ["identity.nvmem_devices.magic_hex"],
                "minimal_check": (
                    f"EEPROM at {ee_eval.get('expected_controller')}:{ee_eval.get('expected_address')} "
                    "is blank/unprogrammed (all-FF/00); confirm board identity via PCB silkscreen."
                ),
            }
        )
    elif ee_eval["status"] == "mismatch":
        dev = ee_eval.get("matched_device") or {}
        mismatches.append(
            {
                "id": "mismatch-identity-eeprom",
                "subject": "identity_eeprom",
                "attribute": "magic_hex",
                "expected": ee_eval.get("expected_magic_hex"),
                "observed": dev.get("hex_prefix"),
                "ascii": dev.get("ascii"),
            }
        )
    elif ee_eval["status"] in ("not_present", "permission_denied", "unknown"):
        gaps.append(
            {
                "id": f"gap-eeprom-{ee_eval['status']}",
                "kind": "unobserved_eeprom",
                "missing_fields": ["identity.nvmem_devices"],
                "minimal_check": "Inspect /sys/bus/nvmem/devices/*/nvmem with read permission on target.",
            }
        )

    # Silkscreen revision disambiguation (probe cannot verify PCB silkscreen revision)
    revision_disambiguation_required = True
    gaps.append(
        {
            "id": "gap-revision-disambiguation",
            "kind": "revision_disambiguation",
            "missing_fields": ["pcb_revision_hardware_id"],
            "minimal_check": "Confirm PCB silkscreen revision label on the board before wiring or flashing.",
        }
    )

    # Branch detection
    armbian_env: Dict[str, Any] = (
        boot_st["armbian_env"]["value"]
        if boot_st["armbian_env"]["state"] == "observed" and isinstance(boot_st["armbian_env"]["value"], dict)
        else {}
    )
    krel_str = (
        str(os_img["kernel_release"]["value"])
        if os_img["kernel_release"]["state"] == "observed" and isinstance(os_img["kernel_release"]["value"], str)
        else ""
    )

    branch_votes: Dict[str, str] = {}
    if armbian_rel.get("BRANCH") in SUPPORTED_BRANCHES:
        branch_votes["armbian_release.BRANCH"] = armbian_rel["BRANCH"]
    if "-vendor-" in krel_str:
        branch_votes["kernel_release"] = "vendor"
    elif "-edge-" in krel_str:
        branch_votes["kernel_release"] = "edge"
    if len(sel_detail["compat_branch_hits"]) == 1:
        branch_votes["compatible"] = sel_detail["compat_branch_hits"][0]

    branches_map = rev_data.get("branches", {})
    obs_fdtfile = armbian_env.get("fdtfile")
    if obs_fdtfile:
        fdt_hits = [bn for bn, bv in branches_map.items() if bv.get("fdt_file") == obs_fdtfile]
        if len(fdt_hits) == 1:
            branch_votes["armbian_env.fdtfile"] = fdt_hits[0]

    unique_branches = sorted(set(branch_votes.values()))
    if len(unique_branches) == 1:
        detected_branch: Optional[str] = unique_branches[0]
    elif len(unique_branches) > 1:
        detected_branch = (
            branch_votes.get("armbian_release.BRANCH")
            or branch_votes.get("compatible")
            or unique_branches[0]
        )
        mismatches.append(
            {
                "id": "mismatch-branch-signals",
                "subject": "branch",
                "attribute": "detected_branch",
                "expected": detected_branch,
                "observed": branch_votes,
            }
        )
    else:
        detected_branch = None

    if branch and detected_branch and branch != detected_branch:
        mismatches.append(
            {
                "id": "mismatch-cli-branch",
                "subject": "branch",
                "attribute": "cli_branch",
                "expected": branch,
                "observed": detected_branch,
            }
        )
    active_branch = branch or detected_branch

    # Overlay readiness
    dt_sym_wrap = dt_drv["dt_symbols_present"]
    dt_sym_val = dt_sym_wrap["value"] if dt_sym_wrap["state"] == "observed" else (False if dt_sym_wrap["state"] == "not_present" else None)
    user_ovs_wrap = dt_drv["user_overlays_installed"]
    installed_user_ovs = user_ovs_wrap["value"] if isinstance(user_ovs_wrap["value"], list) else []
    cfg_overlays = str(armbian_env.get("overlays") or "").split()
    cfg_user_overlays = str(armbian_env.get("user_overlays") or "").split()
    obs_prefix_tokens = str(armbian_env.get("overlay_prefix") or "").split()

    br_ctx = branches_map.get(active_branch) if active_branch else None
    expected_fdt = br_ctx.get("fdt_file") if br_ctx else None
    expected_delivery = br_ctx.get("boot_overlay_delivery") if br_ctx else None
    expected_prefix = br_ctx.get("overlay_prefix") if br_ctx else None

    if expected_fdt and obs_fdtfile and obs_fdtfile != expected_fdt:
        mismatches.append(
            {
                "id": "mismatch-fdtfile",
                "subject": "boot_and_storage.armbian_env",
                "attribute": "fdtfile",
                "expected": expected_fdt,
                "observed": obs_fdtfile,
            }
        )

    if dt_sym_val is False or expected_delivery == "signed_fit":
        runtime_ov_supported: Optional[bool] = False
        if cfg_user_overlays:
            mismatches.append(
                {
                    "id": "mismatch-runtime-overlays-blocked",
                    "subject": "overlay_readiness",
                    "attribute": "user_overlays",
                    "expected": "empty (runtime overlays unsupported without __symbols__ or on signed_fit)",
                    "observed": cfg_user_overlays,
                }
            )
    elif dt_sym_val is True:
        runtime_ov_supported = True
    else:
        runtime_ov_supported = None

    user_ovs_state = user_ovs_wrap.get("state")
    if user_ovs_state in ("observed", "not_present"):
        installed_stems = {Path(name).stem for name in installed_user_ovs}
        missing_user_dtbos = [ov for ov in cfg_user_overlays if ov not in installed_stems and ov not in installed_user_ovs]
        if missing_user_dtbos:
            mismatches.append(
                {
                    "id": "mismatch-missing-user-overlay-dtbo",
                    "subject": "devicetree_and_drivers.user_overlays_installed",
                    "attribute": "user_overlays",
                    "expected": cfg_user_overlays,
                    "observed": installed_user_ovs,
                }
            )
    elif user_ovs_state in ("permission_denied", "unknown"):
        gaps.append(
            {
                "id": "gap-user-overlays-unobserved",
                "kind": "unobserved_user_overlays",
                "missing_fields": ["devicetree_and_drivers.user_overlays_installed"],
                "minimal_check": "List /boot/overlay-user/*.dtbo with read permission on target.",
            }
        )

    overlay_readiness: Dict[str, Any] = {
        "branch": active_branch,
        "dt_symbols_present": {"value": dt_sym_val, "state": dt_sym_wrap["state"]},
        "boot_overlay_delivery": expected_delivery,
        "runtime_overlays_supported": runtime_ov_supported,
        "fdtfile": {
            "observed": obs_fdtfile,
            "expected": expected_fdt,
            "matches": (obs_fdtfile == expected_fdt) if (obs_fdtfile and expected_fdt) else None,
        },
        "overlay_prefix": {
            "observed": obs_prefix_tokens,
            "expected": expected_prefix,
            "matches": (
                any(tok in expected_prefix for tok in obs_prefix_tokens)
                if (obs_prefix_tokens and expected_prefix)
                else None
            ),
        },
        "configured_overlays": cfg_overlays,
        "configured_user_overlays": cfg_user_overlays,
        "user_overlays_installed": installed_user_ovs,
    }

    # Controller bindings: MMIO + I2C expander matching
    soc_ctrls = soc_obj.get("controllers", {})
    mmio_to_ctrl: Dict[str, Dict[str, Any]] = {
        str(c["mmio"]).lower(): c for c in soc_ctrls.values() if c.get("mmio")
    }
    occ_nodes = rev_data.get("board_resources", {}).get("occupied_nodes", [])
    occ_with_addr: List[Tuple[str, str, Dict[str, Any]]] = []
    for occ in occ_nodes:
        ah4 = _format_i2c_addr_hex4(occ.get("address"))
        c_mmio = (soc_ctrls.get(occ.get("controller_ref", "")) or {}).get("mmio")
        if ah4 and c_mmio:
            occ_with_addr.append((c_mmio.lower(), f"-{ah4}", occ))

    matched_controllers: List[Dict[str, Any]] = []
    matched_expanders: List[Dict[str, Any]] = []
    unmatched_nodes: List[Dict[str, Any]] = []
    observed_ctrl_mmios: Dict[str, str] = {}

    def _match_mmio_in_path(path_str: str) -> Optional[Dict[str, Any]]:
        for tok in _MMIO_TOKEN_RE.findall(path_str):
            ctrl = mmio_to_ctrl.get(tok.lower())
            if ctrl is not None:
                return ctrl
        return None

    for cat_key, name_key, path_key in (
        ("i2c", "bus", "sysfs_path"),
        ("spi", "controller", "sysfs_path"),
        ("gpiochips", "chip", "sysfs_path"),
        ("tty", "tty", "device_path"),
        ("video_media", "node", "device_path"),
        ("net", "iface", "device_path"),
    ):
        wrap = ctrl_nodes.get(cat_key, {})
        entries = wrap.get("value") if wrap.get("state") == "observed" and isinstance(wrap.get("value"), list) else []
        for item in entries:
            if not isinstance(item, dict):
                continue
            os_name = item.get(name_key)
            pstr = str(item.get(path_key) or "")

            matched_occ = False
            if cat_key == "gpiochips" and pstr:
                p_low = pstr.lower()
                for c_mmio_low, addr_tok, occ in occ_with_addr:
                    if c_mmio_low in p_low and addr_tok in p_low:
                        matched_expanders.append(
                            {
                                "occupied_id": occ["id"],
                                "device": occ.get("device"),
                                "init_role": occ.get("init_role"),
                                "controller_ref": occ.get("controller_ref"),
                                "address": occ.get("address"),
                                "os_chip": os_name,
                                "label": item.get("label"),
                                "ngpio": item.get("ngpio"),
                                "sysfs_path": pstr,
                            }
                        )
                        matched_occ = True
                        break
            if matched_occ:
                continue

            ctrl = _match_mmio_in_path(pstr)
            if ctrl is not None:
                cid = ctrl["id"]
                observed_ctrl_mmios[cid] = ctrl["mmio"]
                rec: Dict[str, Any] = {
                    "category": cat_key,
                    "controller_ref": cid,
                    "type": ctrl.get("type"),
                    "mmio": ctrl["mmio"],
                    "os_name": os_name,
                    "sysfs_path": pstr,
                }
                if cat_key == "gpiochips" and "ngpio" in item:
                    rec["ngpio"] = item["ngpio"]
                matched_controllers.append(rec)
                continue

            unmatched_nodes.append({"category": cat_key, "os_name": os_name, "path": pstr})

    if active_branch:
        expected_obs_ctrls = (
            rev_data.get("observation_status", {}).get("controller_bindings", {}).get(active_branch, {})
        )
        for cref, binding in sorted(expected_obs_ctrls.items()):
            exp_path = str(binding.get("sysfs_path") or "")
            exp_mmios = [m.lower() for m in _MMIO_TOKEN_RE.findall(exp_path)]
            if cref in observed_ctrl_mmios and exp_mmios and observed_ctrl_mmios[cref].lower() not in exp_mmios:
                mismatches.append(
                    {
                        "id": f"mismatch-controller-mmio-{cref}",
                        "subject": f"controller:{cref}",
                        "attribute": "mmio",
                        "expected": exp_mmios,
                        "observed": observed_ctrl_mmios[cref],
                    }
                )

    controller_bindings: Dict[str, Any] = {
        "matched_controllers": matched_controllers,
        "matched_expanders": matched_expanders,
        "unmatched_nodes": unmatched_nodes,
        "eeprom": ee_eval,
    }

    # Internal module runtime: devfreq, drm_accel, regulators
    rev_mods = {
        tid: tobj
        for tid, tobj in rev_data.get("targets", {}).items()
        if tobj.get("target_kind") == "internal_module"
    }
    mmio_to_mod: Dict[str, Dict[str, Any]] = {
        str(m["mmio"]).lower(): m for m in rev_mods.values() if m.get("mmio")
    }

    missing_int_fields: List[str] = []
    for k in ("devfreq", "drm_accel", "regulators"):
        if int_mods_snap[k]["state"] != "observed":
            missing_int_fields.append(f"internal_modules.{k}")
    if missing_int_fields:
        gaps.append(
            {
                "id": "gap-internal-modules-unobserved",
                "kind": "unobserved_probe_field",
                "missing_fields": missing_int_fields,
                "minimal_check": (
                    "Run scripts/probe.py on target to inspect /sys/class/devfreq, /sys/class/drm, and /sys/class/regulator."
                ),
            }
        )

    devfreq_results: List[Dict[str, Any]] = []
    df_wrap = int_mods_snap["devfreq"]
    if df_wrap["state"] == "observed" and isinstance(df_wrap["value"], list):
        for df in df_wrap["value"]:
            if not isinstance(df, dict):
                continue
            search_str = " ".join(
                str(df.get(k) or "") for k in ("device", "sysfs_path", "device_path")
            ).lower()
            matched_mod = None
            for mmio_low, mod in mmio_to_mod.items():
                if mmio_low in search_str:
                    matched_mod = mod
                    break
            opp_freqs: List[int] = []
            if matched_mod and active_branch:
                ot = (matched_mod.get("opp_table") or {}).get(active_branch)
                if isinstance(ot, dict):
                    opp_freqs = [
                        int(e["freq_hz"])
                        for e in ot.get("entries", [])
                        if isinstance(e, dict) and isinstance(e.get("freq_hz"), int)
                    ]
            cur_hz = df.get("cur_freq_hz")
            in_opp = None
            if opp_freqs and isinstance(cur_hz, int):
                in_opp = cur_hz in opp_freqs
                if not in_opp:
                    mismatches.append(
                        {
                            "id": f"mismatch-devfreq-opp-{matched_mod['id']}",
                            "subject": f"internal_module:{matched_mod['id']}",
                            "attribute": "cur_freq_hz",
                            "expected": opp_freqs,
                            "observed": cur_hz,
                        }
                    )
            devfreq_results.append(
                {
                    "device": df.get("device"),
                    "module_id": matched_mod["id"] if matched_mod else None,
                    "mmio": matched_mod["mmio"] if matched_mod else None,
                    "cur_freq_hz": cur_hz,
                    "opp_freqs_hz": opp_freqs,
                    "freq_in_opp_table": in_opp,
                    "governor": df.get("governor"),
                }
            )

    drm_results: List[Dict[str, Any]] = []
    drm_wrap = int_mods_snap["drm_accel"]
    if drm_wrap["state"] == "observed" and isinstance(drm_wrap["value"], list):
        for de in drm_wrap["value"]:
            if not isinstance(de, dict):
                continue
            dpath = str(de.get("device_path") or "").lower()
            matched_mod = None
            for mmio_low, mod in mmio_to_mod.items():
                if mmio_low in dpath:
                    matched_mod = mod
                    break
            drm_results.append(
                {
                    "subsystem": de.get("subsystem"),
                    "node": de.get("node"),
                    "driver": de.get("driver"),
                    "compatible": de.get("compatible"),
                    "module_id": matched_mod["id"] if matched_mod else None,
                    "mmio": matched_mod["mmio"] if matched_mod else None,
                    "device_path": de.get("device_path"),
                }
            )

    def _norm_reg_name(s: str) -> str:
        return s.strip().lstrip("&").lower().replace("_", "-")

    rail_lookup: Dict[str, Dict[str, Any]] = {}
    for rail in rev_data.get("power_rails", []):
        rail_lookup[_norm_reg_name(rail["id"])] = rail
        if rail.get("domain"):
            rail_lookup[_norm_reg_name(rail["domain"])] = rail
        dl_map = rail.get("dt_label")
        if isinstance(dl_map, dict):
            for v in dl_map.values():
                if v:
                    rail_lookup[_norm_reg_name(str(v))] = rail

    reg_results: List[Dict[str, Any]] = []
    reg_wrap = int_mods_snap["regulators"]
    if reg_wrap["state"] == "observed" and isinstance(reg_wrap["value"], list):
        for reg in reg_wrap["value"]:
            if not isinstance(reg, dict):
                continue
            rname = str(reg.get("name") or "")
            rail = rail_lookup.get(_norm_reg_name(rname)) if rname else None
            uv = reg.get("microvolts")
            mv = round(uv / 1000.0, 3) if isinstance(uv, int) else None
            in_bounds: Optional[bool] = None
            if rail is not None and mv is not None:
                min_mv = rail.get("min_mv")
                max_mv = rail.get("max_mv")
                nom_mv = rail.get("nominal_mv")
                if isinstance(min_mv, int) and isinstance(max_mv, int):
                    in_bounds = (min_mv <= mv <= max_mv)
                    exp_bounds: Any = {"min_mv": min_mv, "max_mv": max_mv}
                elif isinstance(nom_mv, int):
                    tol = max(150, int(nom_mv * 0.10))
                    in_bounds = abs(mv - nom_mv) <= tol
                    exp_bounds = {"nominal_mv": nom_mv, "tolerance_mv": tol}
                else:
                    exp_bounds = None
                if in_bounds is False:
                    mismatches.append(
                        {
                            "id": f"mismatch-regulator-mv-{rail['id']}",
                            "subject": f"power_rail:{rail['id']}",
                            "attribute": "voltage_mv",
                            "expected": exp_bounds,
                            "observed": mv,
                        }
                    )
            reg_results.append(
                {
                    "regulator": reg.get("regulator"),
                    "name": rname,
                    "rail_id": rail["id"] if rail else None,
                    "voltage_mv": mv,
                    "state": reg.get("state"),
                    "in_bounds": in_bounds,
                }
            )

    internal_module_runtime: Dict[str, Any] = {
        "devfreq": {"state": df_wrap["state"], "entries": devfreq_results},
        "drm_accel": {"state": drm_wrap["state"], "entries": drm_results},
        "regulators": {"state": reg_wrap["state"], "entries": reg_results},
    }

    # Kernel config readability
    kc_wrap = os_img["kernel_config"]
    kc_val = kc_wrap.get("value")
    kc_readable = bool(kc_val.get("readable")) if (kc_wrap["state"] == "observed" and isinstance(kc_val, dict)) else False
    if kc_wrap["state"] != "observed" or not kc_readable:
        gaps.append(
            {
                "id": "gap-kernel-config-access",
                "kind": "unobserved_kernel_config",
                "missing_fields": ["os_and_image.kernel_config"],
                "minimal_check": "zcat /proc/config.gz | grep <CONFIG_SYMBOL> (or check /boot/config-$(uname -r))",
            }
        )
    kernel_config_access: Dict[str, Any] = {
        "state": kc_wrap["state"],
        "source": kc_wrap["source"],
        "readable": kc_readable,
        "details": kc_val if isinstance(kc_val, dict) else None,
    }

    sources = _dedupe_sources(
        list(rev_data.get("sources", []))
        + [
            {
                "kind": "board_observation",
                "path_or_url": ident["compatible"]["source"],
                "locator": f"probe collected_at={snapshot['collected_at']}",
            }
        ]
    )

    return (
        {
            "status": "ok",
            "schema_version": SCHEMA_VERSION,
            "scope": {
                "soc": board_soc,
                "board": selected_bid,
                "revision": selected_rev,
                "branch": active_branch,
            },
            "sources": sources,
            "related_topics": ["references/diagnostics-and-handoff.md"],
            "gaps": gaps,
            "conflicts": [
                c
                for c in rev_data.get("conflicts", [])
                if not active_branch or c.get("branch") in (None, active_branch)
            ],
            "data": {
                "matched_boards": matched_boards,
                "detected_branch": detected_branch,
                "revision_disambiguation_required": revision_disambiguation_required,
                "overlay_readiness": overlay_readiness,
                "controller_bindings": controller_bindings,
                "internal_module_runtime": internal_module_runtime,
                "kernel_config_access": kernel_config_access,
                "mismatches": mismatches,
            },
        },
        0,
    )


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

    p_reconcile = sub.add_parser("reconcile", help="Reconcile a probe snapshot 2.0.0 against catalog.json v2")
    p_reconcile.add_argument("--probe", required=True, help="Path to probe snapshot JSON file, or '-' for stdin")
    p_reconcile.add_argument("--board", default=None)
    p_reconcile.add_argument("--revision", default=None)
    p_reconcile.add_argument("--branch", default=None, choices=SUPPORTED_BRANCHES)
    p_reconcile.add_argument(
        "--skill-dir",
        default=str(SCRIPT_DIR.parent),
        help="Path to seeed-rk-peripherals skill root (defaults to parent of scripts/)",
    )

    p_probe = sub.add_parser("probe", help="Collect read-only probe snapshot via scripts/probe.py")
    p_probe.add_argument("--timeout", type=int, default=10, help="Per-command timeout in seconds (> 0)")
    p_probe.add_argument("--output", default=None, help="Optional output file path for snapshot JSON")
    p_probe.add_argument("--reconcile", action="store_true", help="Reconcile collected snapshot against catalog.json v2")
    p_probe.add_argument(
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

    if args.command == "reconcile":
        try:
            raw_text = sys.stdin.read() if args.probe == "-" else Path(args.probe).read_text(encoding="utf-8")
            snapshot = json.loads(raw_text)
        except (OSError, json.JSONDecodeError) as exc:
            err = _error_envelope(
                status="error",
                code="INVALID_PROBE_SNAPSHOT",
                message=f"Failed to read probe snapshot from {args.probe!r}: {exc}",
            )
            print(json.dumps(err, ensure_ascii=False, separators=(",", ":")))
            return 1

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

        result, exit_code = run_reconcile(
            catalog,
            snapshot,
            skill_dir=Path(args.skill_dir),
            board=args.board,
            revision=args.revision,
            branch=args.branch,
        )
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        return exit_code

    if args.command == "probe":
        if args.timeout <= 0:
            err = _error_envelope(
                status="error",
                code="INVALID_ARGUMENT",
                message=f"--timeout must be > 0, got {args.timeout}",
            )
            print(json.dumps(err, ensure_ascii=False, separators=(",", ":")))
            return 1

        snapshot = probe.collect_probe_snapshot(timeout=args.timeout)
        snap_payload = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
        if args.output:
            try:
                Path(args.output).write_text(snap_payload + "\n", encoding="utf-8")
            except OSError as exc:
                err = _error_envelope(
                    status="error",
                    code="INVALID_ARGUMENT",
                    message=f"Failed to write --output '{args.output}': {exc}",
                )
                print(json.dumps(err, ensure_ascii=False, separators=(",", ":")))
                return 1

        if args.reconcile:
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
            result, exit_code = run_reconcile(
                catalog,
                snapshot,
                skill_dir=Path(args.skill_dir),
            )
            print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
            return exit_code

        print(snap_payload)
        return 2 if snapshot.get("status") == "host_mismatch" else 0

    err = _error_envelope(status="error", code="INVALID_ARGUMENT", message="Unknown subcommand")
    print(json.dumps(err, ensure_ascii=False, separators=(",", ":")))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
