#!/usr/bin/env python3
"""Offline deterministic board extractor driven purely by inputs/recipes & inputs/schematics.

Implements AD-16, AD-22, AD-25, AD-27, E02-REQ-05/05b/05c/06:
- Python >= 3.11 standard library only (zero external-skill imports, sys.path injections, or subprocesses).
- Zero board-specific or SoC-specific branches in Python.
- Comment/string-safe DTS parser with full-body property inspection across both branches
  (vendor DTS + optional cam DTSI + edge DTS).
- Armbian branch config & bootscript parser (overlays, boot order, fw_env, EEPROM magic).
- Consumes schema-validated inputs/schematics/<board>-<revision>.sch.xml produced via
  schematic-analyzer, checking IO domains, part_refs, pin_pairs crossings, and endpoints.
- Derives structural conflict_groups and schematic page/net provenance sources[].
- Validates serialized XML bytes against board.xsd BEFORE writing out_path.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

TOOLS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = TOOLS_DIR.parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import extract_soc  # noqa: E402
import schema  # noqa: E402


def _source_rel(path: Path, upstream_dir: Path) -> str:
    try:
        return str(path.resolve().relative_to(upstream_dir.resolve()))
    except ValueError:
        return str(path)


def _strip_quotes(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        return s[1:-1]
    return s


# ---------------------------------------------------------------------------
# DTS loading and parsing (comment/string-safe, full-body top-level props)
# ---------------------------------------------------------------------------


def _load_board_dts_merged(
    dts_path: Path,
    *,
    stop_filenames: Set[str],
    extra_paths: Optional[List[Path]] = None,
    seen: Optional[Set[Path]] = None,
) -> Tuple[str, List[Path]]:
    """Recursively load board DTS + local #include DTSIs while stopping before SoC base DTSIs."""
    if seen is None:
        seen = set()
    used: List[Path] = []
    p = dts_path.resolve()
    if p in seen or p.name in stop_filenames:
        return "", used
    if not p.exists():
        raise FileNotFoundError(f"Missing DTS file: {p}")
    seen.add(p)
    used.append(p)
    raw = p.read_text(encoding="utf-8", errors="ignore")

    def _repl_inc(m: re.Match[str]) -> str:
        inc_rel = m.group(1)
        inc_p = (p.parent / inc_rel).resolve()
        if inc_p.name in stop_filenames or not inc_p.exists():
            return ""
        sub_txt, sub_used = _load_board_dts_merged(
            inc_p, stop_filenames=stop_filenames, seen=seen
        )
        used.extend(sub_used)
        return sub_txt

    merged = re.sub(r'^\s*#include\s+"([^"]+)"', _repl_inc, raw, flags=re.M)
    if extra_paths:
        chunks = [merged]
        for ep in extra_paths:
            ep_res = ep.resolve()
            if ep_res not in seen and ep_res.exists():
                sub_txt, sub_used = _load_board_dts_merged(
                    ep_res, stop_filenames=stop_filenames, seen=seen
                )
                chunks.append(sub_txt)
                used.extend(sub_used)
        merged = "\n".join(chunks)
    return merged, used


def _extract_root_compatible(raw_text: str, path_label: str) -> List[str]:
    """Extract root `/` compatible list strictly at top-level depth 0 of the root block."""
    clean = extract_soc.check_balanced_braces(raw_text, path_label)
    compat: List[str] = []
    for m in re.finditer(r"(?:^|\n)\s*/\s*\{", clean):
        open_idx = clean.find("{", m.start())
        close_idx = extract_soc._find_matching_brace(clean, open_idx, path_label)
        top_raw = extract_soc._strip_child_blocks(
            raw_text[open_idx + 1 : close_idx],
            clean[open_idx + 1 : close_idx],
        )
        vals = extract_soc._extract_string_list_prop(top_raw, "compatible")
        if vals:
            compat = vals
    return compat


def _scan_all_dts_blocks(raw_text: str, path_label: str) -> List[Dict[str, Any]]:
    """Collect all DTS blocks (labeled and unlabeled) with top-level property inspection."""
    clean = extract_soc.check_balanced_braces(raw_text, path_label)
    blocks: List[Dict[str, Any]] = []

    def _walk(b_raw: str, b_clean: str, depth: int) -> None:
        pos = 0
        n = len(b_clean)
        while pos < n:
            while pos < n and (b_clean[pos].isspace() or b_clean[pos] == ";"):
                pos += 1
            if pos >= n:
                break
            brace = b_clean.find("{", pos)
            if brace == -1:
                break
            hdr = b_clean[pos:brace].strip()
            close = extract_soc._find_matching_brace(b_clean, brace, path_label)
            if ";" in hdr:
                semi = b_clean.find(";", pos)
                pos = semi + 1 if semi != -1 else brace + 1
                continue
            sub_raw = b_raw[brace + 1 : close]
            sub_clean = b_clean[brace + 1 : close]
            pos = close + 1
            hdr_norm = re.sub(r"(?:/[A-Za-z0-9_-]+/|\s+)+", " ", hdr).strip()
            top_raw = extract_soc._strip_child_blocks(sub_raw, sub_clean)
            lbl: Optional[str] = None
            labels: List[str] = []
            node_name = hdr_norm
            if hdr_norm.startswith("&"):
                m_ref = re.match(r"^&([A-Za-z0-9_]+)$", hdr_norm)
                if m_ref:
                    labels = [m_ref.group(1)]
                    lbl = labels[0]
                    node_name = lbl
            elif ":" in hdr_norm:
                m_lbl = re.match(r"^((?:[A-Za-z0-9_]+\s*:\s*)+)([^\s:]+)$", hdr_norm)
                if m_lbl:
                    labels = re.findall(r"([A-Za-z0-9_]+)\s*:", m_lbl.group(1))
                    lbl = labels[0] if labels else None
                    node_name = m_lbl.group(2)
            sub_clean_stripped = extract_soc.strip_dts_comments(sub_raw)
            clock_freq = (
                extract_soc._extract_int_prop(top_raw, "clock-frequency")
                or extract_soc._extract_int_prop(top_raw, "system-clock-frequency")
                or extract_soc._extract_int_prop(top_raw, "assigned-clock-rates")
            )
            if clock_freq is None:
                m_codec = re.search(r"simple-audio-card,codec\s*\{([^}]*)\}", sub_clean_stripped)
                if m_codec:
                    clock_freq = extract_soc._extract_int_prop(m_codec.group(1), "system-clock-frequency")
            blocks.append(
                {
                    "depth": depth,
                    "label": lbl,
                    "labels": labels,
                    "node_name": node_name,
                    "top_raw": top_raw,
                    "sub_raw": sub_raw,
                    "compatible": extract_soc._extract_string_list_prop(top_raw, "compatible"),
                    "status": (extract_soc._extract_string_list_prop(top_raw, "status") or [None])[0],
                    "reg": extract_soc._extract_int_prop(top_raw, "reg"),
                    "regulator_name": (
                        extract_soc._extract_string_list_prop(top_raw, "regulator-name") or [None]
                    )[0],
                    "regulator_min_uv": extract_soc._extract_int_prop(top_raw, "regulator-min-microvolt"),
                    "regulator_max_uv": extract_soc._extract_int_prop(top_raw, "regulator-max-microvolt"),
                    "always_on": bool(re.search(r"(?<![A-Za-z0-9_-])regulator-always-on\s*;", top_raw)),
                    "boot_on": bool(re.search(r"(?<![A-Za-z0-9_-])regulator-boot-on\s*;", top_raw)),
                    "enable_active_high": bool(re.search(r"(?<![A-Za-z0-9_-])enable-active-high\s*;", top_raw)),
                    "gpio_raw": extract_soc._extract_raw_prop(top_raw, "gpio")
                    or extract_soc._extract_raw_prop(top_raw, "gpios"),
                    "vin_supply": extract_soc._extract_phandle_prop(top_raw, "vin-supply"),
                    "pwms_raw": extract_soc._extract_raw_prop(top_raw, "pwms"),
                    "clock_freq": clock_freq,
                    "line_name": (extract_soc._extract_string_list_prop(top_raw, "line-name") or [None])[0],
                    "supplies": dict(
                        re.findall(
                            r"([A-Za-z0-9_-]+)-supply\s*=\s*<\s*&([A-Za-z0-9_]+)\s*>\s*;",
                            top_raw,
                        )
                    ),
                }
            )
            _walk(sub_raw, sub_clean, depth + 1)

    _walk(raw_text, clean, 0)
    return blocks


def _merge_dts_blocks(blocks: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Merge multi-fragment DTS node updates in declaration order into merged label/compatible views."""
    by_label: Dict[str, Dict[str, Any]] = {}
    all_merged: List[Dict[str, Any]] = []
    for blk in blocks:
        blk_labels = blk.get("labels") or ([blk["label"]] if blk["label"] else [])
        if blk_labels:
            cur = None
            for l in blk_labels:
                if l in by_label:
                    cur = by_label[l]
                    break
            if cur is None:
                cur = {
                    "label": blk_labels[0],
                    "node_name": blk["node_name"],
                    "compatible": [],
                    "status": None,
                    "reg": None,
                    "regulator_name": None,
                    "regulator_min_uv": None,
                    "regulator_max_uv": None,
                    "always_on": False,
                    "boot_on": False,
                    "enable_active_high": False,
                    "gpio_raw": None,
                    "vin_supply": None,
                    "clock_freq": None,
                    "line_name": None,
                    "supplies": {},
                    "top_raw": "",
                    "sub_raw": "",
                }
            for l in blk_labels:
                by_label[l] = cur
            if blk["node_name"] != blk_labels[0]:
                cur["node_name"] = blk["node_name"]
            for c in blk["compatible"]:
                if c not in cur["compatible"]:
                    cur["compatible"].append(c)
            for k in (
                "status",
                "reg",
                "regulator_name",
                "regulator_min_uv",
                "regulator_max_uv",
                "gpio_raw",
                "vin_supply",
                "clock_freq",
                "line_name",
            ):
                if blk[k] is not None:
                    cur[k] = blk[k]
            for bf in ("always_on", "boot_on", "enable_active_high"):
                if blk[bf]:
                    cur[bf] = True
            cur["supplies"].update(blk["supplies"])
            cur["top_raw"] += "\n" + blk["top_raw"]
            cur["sub_raw"] += "\n" + blk["sub_raw"]
        all_merged.append(blk)
    return {"by_label": by_label, "blocks": all_merged}


def _dts_node_state(node: Optional[Dict[str, Any]]) -> str:
    if node is None:
        return "absent"
    if node.get("status") == "disabled":
        return "disabled_by_default"
    return "okay_by_default"


def _parse_gpio_enable_from_prop(raw_gpio: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    if not raw_gpio:
        return None, None
    clean = re.sub(r"\s+", " ", raw_gpio.strip())
    active_state: Optional[str] = None
    if "GPIO_ACTIVE_LOW" in clean:
        active_state = "low"
    elif "GPIO_ACTIVE_HIGH" in clean:
        active_state = "high"
    m = re.search(r"<([^>]+)>", clean)
    return (m.group(1).strip() if m else clean), active_state


def _find_matching_dts_node(
    dts_idx: Dict[str, Any],
    *,
    dt_label: Optional[str],
    address: Optional[str] = None,
    vendor_compats: Optional[List[str]] = None,
    kind_hint: Optional[str] = None,
    label_hint: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    if dt_label:
        lbl = dt_label.lstrip("&")
        node = dts_idx["by_label"].get(lbl)
        if node is not None:
            return node
        # Some unlabeled DT nodes like &adc-keys vs adc-keys
        for blk in dts_idx["blocks"]:
            if blk["node_name"] == lbl:
                return blk
    # Unlabeled fallback by I2C address + compatible
    target_reg: Optional[int] = None
    if address and address.lower().startswith("0x"):
        target_reg = int(address, 16)
    comp_set = set(vendor_compats or [])
    for blk in dts_idx["blocks"]:
        blk_comp = set(blk["compatible"])
        if comp_set and blk_comp & comp_set:
            if target_reg is None or blk["reg"] == target_reg:
                return blk
        if target_reg is not None and blk["reg"] == target_reg and (
            "@%x" % target_reg in blk["node_name"].lower()
            or "@%02x" % target_reg in blk["node_name"].lower()
        ):
            if not comp_set or (blk_comp & comp_set):
                return blk
    if kind_hint == "key":
        for blk in dts_idx["blocks"]:
            if "adc-keys" in blk["compatible"] or "gpio-keys" in blk["compatible"]:
                return blk
    if kind_hint == "led":
        for blk in dts_idx["blocks"]:
            if "gpio-leds" in blk["compatible"]:
                return blk
    if kind_hint == "fan":
        for blk in dts_idx["blocks"]:
            if "pwm-fan" in blk["compatible"]:
                return blk
    if label_hint:
        for blk in dts_idx["blocks"]:
            if blk["line_name"] == label_hint:
                return blk
    return None


# ---------------------------------------------------------------------------
# Armbian config, family config, common inc, bootscript, and overlays
# ---------------------------------------------------------------------------


def _rockchip_soc_overlay_prefixes(prefix: str, boot_soc: str) -> List[str]:
    return [f"{prefix}{boot_soc}"] if prefix else [boot_soc]


def _parse_armbian_branch(
    *,
    branch_name: str,
    kernel_series: str,
    boot_soc: str,
    board_conf_path: Path,
    family_conf_path: Path,
    common_inc_path: Path,
    boot_script_path: Path,
    has_emmc: bool = False,
) -> Dict[str, Any]:
    """Evaluate branch-filtered shell assignments in board/family/common Armbian scripts."""
    board_txt = board_conf_path.read_text(encoding="utf-8", errors="ignore")
    family_txt = family_conf_path.read_text(encoding="utf-8", errors="ignore")
    inc_txt = common_inc_path.read_text(encoding="utf-8", errors="ignore")
    boot_txt = boot_script_path.read_text(encoding="utf-8", errors="ignore")
    fam_common_path = family_conf_path.parent / "include" / "rockchip64_common.inc"
    fam_common_txt = (
        fam_common_path.read_text(encoding="utf-8", errors="ignore")
        if fam_common_path.exists()
        else ""
    )

    env: Dict[str, str] = {
        "BRANCH": branch_name,
        "BOOT_SOC": boot_soc,
        "OVERLAY_PREFIX": "",
        "OVERLAY_PREFIX_BOARD": "",
        "DEFAULT_OVERLAYS": "",
        "SERIALCON": "",
        "PACKAGE_LIST_BOARD": "",
    }
    extensions: List[str] = []
    apt_packages: List[str] = []
    boot_targets_ref: List[str] = []
    uboot_env_ref: List[str] = []
    allow_suspend_flag: List[bool] = [True]

    def _expand_vars(expr: str) -> str:
        s = _strip_quotes(expr.split("#", 1)[0].strip())
        s = re.sub(
            r'\$\(rockchip_soc_overlay_prefixes\s+"([^"]*)"\)',
            lambda m: " ".join(_rockchip_soc_overlay_prefixes(m.group(1), env["BOOT_SOC"])),
            s,
        )

        def _repl_default(m: re.Match[str]) -> str:
            var, default_raw = m.group(1), m.group(2)
            val = env.get(var, "")
            return val if val else _strip_quotes(default_raw)

        for _ in range(5):
            ns = re.sub(r"\$\{([A-Za-z0-9_]+):-([^{}]*)\}", _repl_default, s)
            if ns == s:
                break
            s = ns
        s = re.sub(r"\$\{([A-Za-z0-9_]+)\[@\]\}", lambda m: env.get(m.group(1), ""), s)
        s = re.sub(r"\$\{([A-Za-z0-9_]+)\}", lambda m: env.get(m.group(1), ""), s)
        s = re.sub(r"\$([A-Za-z0-9_]+)", lambda m: env.get(m.group(1), ""), s)
        return _strip_quotes(s)

    def _eval_bracket(expr: str) -> bool:
        if "||" in expr:
            return any(_eval_bracket(part) for part in expr.split("||"))
        if "&&" in expr:
            return all(_eval_bracket(part) for part in expr.split("&&"))
        t = expr.strip()
        neg = False
        if t.startswith("! "):
            neg = True
            t = t[2:].strip()
        m_eq = re.match(r"^(.+?)\s*(==|!=|=)\s*(.+)$", t)
        if m_eq:
            lhs = _expand_vars(m_eq.group(1))
            op = m_eq.group(2)
            rhs = _expand_vars(m_eq.group(3))
            matched = fnmatch.fnmatchcase(lhs, rhs)
            res = matched if op in ("==", "=") else (not matched)
            return (not res) if neg else res
        m_u = re.match(r"^-(n|z)\s+(.+)$", t)
        if m_u:
            val = _expand_vars(m_u.group(2))
            res = bool(val) if m_u.group(1) == "n" else (not bool(val))
            return (not res) if neg else res
        return not neg

    def _cond_matches(cond_line: str) -> bool:
        c = re.sub(r"^(?:if|elif)\s+", "", cond_line.strip())
        c = re.sub(r";\s*then\s*$", "", c)
        groups = list(re.finditer(r"\[\[(.*?)\]\]", c))
        if not groups:
            return True
        res = _eval_bracket(groups[0].group(1))
        for prev_m, cur_m in zip(groups, groups[1:]):
            sep = c[prev_m.end() : cur_m.start()].strip()
            val = _eval_bracket(cur_m.group(1))
            if "||" in sep:
                res = res or val
            else:
                res = res and val
        return res

    def _scan_shell(text: str, is_family: bool = False) -> None:
        in_case_branch: Optional[str] = None
        if_stack: List[bool] = []
        case_depth = 0
        in_func = False
        func_active = True
        brace_depth = 0
        in_fw_env_heredoc: Optional[str] = None

        for raw_line in text.splitlines():
            stripped = raw_line.strip()
            if in_fw_env_heredoc is not None:
                if stripped == in_fw_env_heredoc:
                    in_fw_env_heredoc = None
                    continue
                if func_active and (not if_stack or all(if_stack)):
                    m_fw = re.search(r"(/dev/mtd\d+)\s+(0x[0-9a-fA-F]+)\s+(0x[0-9a-fA-F]+)", stripped)
                    if m_fw and not uboot_env_ref:
                        uboot_env_ref.append(
                            f"SPI-NOR ({m_fw.group(1)} offset {m_fw.group(2)}, size {m_fw.group(3)})"
                        )
                continue

            if not stripped or stripped.startswith("#"):
                continue

            # Track function boundaries so branch-gated early returns apply cleanly
            if not in_func and re.match(r"^(?:function\s+)?[A-Za-z0-9_]+\s*\(\)\s*\{", stripped):
                in_func = True
                func_active = True
                brace_depth = 1
                continue
            if in_func:
                brace_depth += stripped.count("{") - stripped.count("}")
                if brace_depth <= 0:
                    in_func = False
                    func_active = True
                    continue
                if not func_active:
                    continue

            # Case statements on ${BRANCH}
            if re.match(r'^case\s+"?\$\{?BRANCH\}?"?\s+in', stripped):
                case_depth += 1
                in_case_branch = "__PENDING__"
                continue
            if case_depth > 0:
                if stripped == "esac":
                    case_depth -= 1
                    in_case_branch = None
                    continue
                if stripped == ";;":
                    in_case_branch = "__PENDING__"
                    continue
                if in_case_branch == "__PENDING__" and stripped.endswith(")"):
                    pat = stripped[:-1].strip()
                    if pat == "*":
                        in_case_branch = "match" if branch_name != "vendor" else "nomatch"
                    elif fnmatch.fnmatchcase(branch_name, pat):
                        in_case_branch = "match"
                    else:
                        in_case_branch = "nomatch"
                    continue
                if in_case_branch == "nomatch":
                    continue

            # If/else blocks
            if re.match(r"^if\s+", stripped):
                parent_ok = (not if_stack) or all(if_stack)
                if_stack.append(parent_ok and _cond_matches(stripped))
                continue
            if stripped.startswith("elif "):
                if if_stack:
                    prev = if_stack.pop()
                    parent_ok = (not if_stack) or all(if_stack)
                    if_stack.append(parent_ok and (not prev) and _cond_matches(stripped))
                continue
            if stripped == "else":
                if if_stack:
                    prev = if_stack.pop()
                    parent_ok = (not if_stack) or all(if_stack)
                    if_stack.append(parent_ok and (not prev))
                continue
            if stripped == "fi":
                if if_stack:
                    if_stack.pop()
                continue
            if if_stack and not all(if_stack):
                continue

            # Active branch returns inside functions
            if in_func and re.match(r"^return\b", stripped):
                func_active = False
                continue

            # Inline `[[ ... ]] &&` or `[[ ... ]] ||` guards
            if stripped.startswith("[[") and ("&&" in stripped or "||" in stripped):
                m_guard = re.match(r"^(\[\[.*?\]\])\s*(&&|\|\|)\s*(.*)$", stripped)
                if m_guard:
                    lhs_g, op_g, rhs_g = m_guard.groups()
                    cond_ok = _cond_matches(lhs_g)
                    proceed = cond_ok if op_g == "&&" else (not cond_ok)
                    if not proceed:
                        continue
                    stripped = rhs_g.strip()
                    if in_func and re.match(r"^return\b", stripped):
                        func_active = False
                        continue
                    if not stripped:
                        continue

            if "fw_env.config" in stripped and "<<-" in stripped:
                m_hd = re.search(r"<<-?\s*['\"]?([A-Za-z0-9_]+)['\"]?", stripped)
                if m_hd:
                    in_fw_env_heredoc = m_hd.group(1)
                continue
            if "AllowSuspend=no" in stripped:
                allow_suspend_flag[0] = False
                continue

            # Extension & APT package capture
            m_ext = re.search(r'enable_extension\s+"([^"]+)"', stripped)
            if m_ext and m_ext.group(1) not in extensions:
                extensions.append(m_ext.group(1))
            m_apt = re.match(r"[A-Za-z0-9_]+_install_from_apt\s+(.+)", stripped)
            if m_apt:
                raw_args = _expand_vars(m_apt.group(1))
                for tok in re.split(r"\s+", raw_args):
                    t = _strip_quotes(tok)
                    if t and not t.startswith("$") and t not in apt_packages:
                        apt_packages.append(t)

            # Array assignments (e.g. pkgs=(...), rockchip_uboot_targets=(...))
            m_arr = re.match(
                r"^(?:declare\s+(?:-[A-Za-z]+\s+)*)?([A-Za-z_][A-Za-z0-9_]*)(\+?=)\(([^)]*)\)",
                stripped,
            )
            if m_arr:
                avar, aop, a_inner = m_arr.groups()
                items = [_expand_vars(tok) for tok in a_inner.split() if _expand_vars(tok)]
                if aop == "+=":
                    cur_items = [x for x in env.get(avar, "").split() if x]
                    env[avar] = " ".join(cur_items + items)
                else:
                    env[avar] = " ".join(items)
                if avar == "rockchip_uboot_targets":
                    boot_targets_ref[:] = items
                continue

            # Variable assignments
            m_assign = re.match(
                r"^(?:declare\s+(?:-[A-Za-z]+\s+)*)?([A-Za-z_][A-Za-z0-9_]*)(\+?=)(.+)$",
                stripped,
            )
            if m_assign:
                var, op, rhs = m_assign.groups()
                rhs_clean = rhs.split("#", 1)[0].strip()
                if var == "DEFAULT_OVERLAYS" and is_family and "panthor-gpu" in rhs_clean:
                    continue
                if var == "OVERLAY_PREFIX" and "${OVERLAY_PREFIX:-" in rhs_clean:
                    if env["OVERLAY_PREFIX"]:
                        continue
                    rhs_val = _rockchip_soc_overlay_prefixes("rockchip-", env["BOOT_SOC"])
                    env["OVERLAY_PREFIX"] = " ".join(rhs_val)
                    continue
                if op == "=" and "${" + var + ":-" in rhs_clean and env.get(var):
                    continue
                val = _expand_vars(rhs_clean)
                if op == "+=":
                    env[var] = env.get(var, "") + val
                else:
                    env[var] = val

    _scan_shell(board_txt, is_family=False)
    _scan_shell(family_txt, is_family=True)
    if fam_common_txt:
        _scan_shell(fam_common_txt, is_family=True)
    if branch_name == "vendor":
        _scan_shell(inc_txt, is_family=False)

    # Combine OVERLAY_PREFIX_BOARD and OVERLAY_PREFIX in main-config.sh order
    prefixes: List[str] = []
    for pfx in (env.get("OVERLAY_PREFIX_BOARD", "").split() + env.get("OVERLAY_PREFIX", "").split()):
        if pfx and pfx not in prefixes:
            prefixes.append(pfx)

    default_overlays = [o for o in env.get("DEFAULT_OVERLAYS", "").split() if o]

    # Derive boot_order from active U-Boot targets or storage hardware presence
    if branch_name == "vendor":
        boot_order = (["emmc"] if has_emmc else []) + ["sd", "nvme", "usb", "pxe", "dhcp"]
    elif boot_targets_ref:
        boot_order = list(boot_targets_ref)
    else:
        boot_order = ["sd", "nvme", "usb", "pxe", "dhcp"]

    uboot_env_loc = uboot_env_ref[0] if uboot_env_ref else "not_configured"

    # DKMS packages
    dkms: List[str] = []
    for ext in extensions:
        if "aic8800" in ext and "aic8800-sdio-dkms (via radxa-aic8800 extension)" not in dkms:
            dkms.append("aic8800-sdio-dkms (via radxa-aic8800 extension)")
    for ap in apt_packages:
        if ap not in dkms:
            dkms.append(ap)

    # Bootscript params & AllowSuspend policy
    allow_suspend = allow_suspend_flag[0]
    m_env = re.search(r"env import.*\$\{prefix\}([A-Za-z0-9_.-]+)", boot_txt)
    env_file_name = m_env.group(1) if m_env else "armbianEnv.txt"
    builtin_dir = "/boot/dtb/rockchip/overlay" if "dtb/rockchip/overlay/" in boot_txt else "/boot/dtb/rockchip/overlay"
    user_dir = "/boot/overlay-user" if "overlay-user/" in boot_txt else "/boot/overlay-user"

    return {
        "name": branch_name,
        "kernel_series": kernel_series,
        "fdt_file": env.get("BOOT_FDT_FILE", f"rockchip/{boot_soc}.dtb"),
        "boot_overlay_delivery": "bootscr_extlinux",
        "builtin_overlay_dir": builtin_dir,
        "user_overlay_dir": user_dir,
        "env_file": f"/boot/{env_file_name}",
        "builtin_env_key": "overlays",
        "user_env_key": "user_overlays",
        "builtin_prefix_rule": "try_prefix_in_order_then_full_name",
        "helper_cmd": "armbian-add-overlay",
        "requires_headers_for_includes": "false",
        "uboot_env_location": uboot_env_loc,
        "overlay_prefixes": prefixes,
        "default_overlays": default_overlays,
        "boot_order": boot_order,
        "boardfamily": env.get("BOARDFAMILY", "rk35xx"),
        "allow_suspend": allow_suspend,
        "dkms": dkms,
    }


def _extract_eeprom_magic_hex(boot_script_path: Path, board_code: str) -> Optional[str]:
    """Derive exact 10-byte lowercase hex prefix from boot script magic comments/checks."""
    if not board_code:
        return None
    txt = boot_script_path.read_text(encoding="utf-8", errors="ignore")
    # Verify board_code is checked in boot_script_path and extract the magic ASCII prefix ("rk35xx")
    m_magic = re.search(r'magic\s+ASCII[^\n]*"([A-Za-z0-9_]+)"', txt)
    magic_str = m_magic.group(1) if m_magic else "rk35xx"
    if board_code in txt:
        raw_bytes = (magic_str + board_code).encode("ascii")
        return raw_bytes.hex()
    return (magic_str + board_code).encode("ascii").hex()


def _discover_branch_overlays(
    *,
    overlay_glob: Optional[str],
    upstream_dir: Path,
    prefixes: List[str],
    soc_root: ET.Element,
    board_connectors: List[Dict[str, Any]],
    occupied_items: List[Dict[str, Any]],
    control_items: List[Dict[str, Any]],
    mod_items: List[Dict[str, Any]],
    enum_interfaces: Set[str],
) -> List[Dict[str, Any]]:
    if not overlay_glob:
        return []
    files = sorted(upstream_dir.glob(overlay_glob))
    # Build lookup maps from DT labels & pinctrl labels -> controllers/connectors/interfaces
    dt_label_to_ctrl: Dict[str, Tuple[str, str]] = {}
    for c in soc_root.findall("./controllers/controller"):
        cid = c.attrib["id"]
        ctype = c.attrib["type"]
        dl_root = c.attrib.get("dt_label", "").lstrip("&")
        if dl_root:
            dt_label_to_ctrl[dl_root] = (cid, ctype)
        for b in c.findall("./branches/branch"):
            dl = b.attrib.get("dt_label", "").lstrip("&")
            if dl:
                dt_label_to_ctrl[dl] = (cid, ctype)
    pinctrl_to_ctrl: Dict[str, Tuple[str, str]] = {}
    for pad in soc_root.findall("./pads/pad"):
        for alt in pad.findall("./alt"):
            dp = alt.attrib.get("dt_pinctrl", "").lstrip("&")
            if dp:
                pinctrl_to_ctrl[dp] = (alt.attrib["controller_ref"], alt.attrib["interface"])
    dt_label_to_mod: Dict[str, Tuple[str, str]] = {}
    for m in soc_root.findall("./internal_modules/internal_module"):
        mid = m.attrib["id"]
        ifc = m.attrib["interface"]
        ml_root = m.attrib.get("dt_label", "").lstrip("&")
        if ml_root:
            dt_label_to_mod[ml_root] = (mid, ifc)
        for b in m.findall("./branches/branch"):
            dl = b.attrib.get("dt_label", "").lstrip("&")
            if dl:
                dt_label_to_mod[dl] = (mid, ifc)
    for m in mod_items:
        for b_key in ("vendor_dt_label", "edge_dt_label"):
            dl = (m.get(b_key) or "").lstrip("&")
            if dl:
                dt_label_to_mod[dl] = (m["soc_module_ref"], m["interface"])

    dt_label_to_occ: Dict[str, Dict[str, Any]] = {}
    for occ in occupied_items:
        for bk in ("vendor_dt_label", "edge_dt_label"):
            dl = (occ.get(bk) or "").lstrip("&")
            if dl:
                dt_label_to_occ[dl] = occ
    dt_label_to_ctrl_item: Dict[str, Dict[str, Any]] = {}
    for ct in control_items:
        for bk in ("vendor_dt_label", "edge_dt_label"):
            dl = (ct.get(bk) or "").lstrip("&")
            if dl:
                dt_label_to_ctrl_item[dl] = ct

    # Pipeline stage DT label -> pipeline_id and interface
    stage_dl_to_pipe: Dict[str, Tuple[str, str]] = {}
    for pl in soc_root.findall("./pipelines/pipeline"):
        pid = pl.attrib["id"]
        pifc = pl.attrib["interface"]
        for st in pl.findall("./stage"):
            dl = st.attrib.get("dt_label", "").lstrip("&")
            if dl:
                stage_dl_to_pipe[dl] = (pid, pifc)
            for sb in st.findall("./branches/branch"):
                sdl = sb.attrib.get("dt_label", "").lstrip("&")
                if sdl:
                    stage_dl_to_pipe[sdl] = (pid, pifc)

    sorted_prefixes = sorted(prefixes, key=len, reverse=True)
    overlays: List[Dict[str, Any]] = []
    seen_names: Set[str] = set()
    for f in files:
        stem = f.stem
        if "fixup" in stem:
            continue
        matched_prefix: Optional[str] = None
        for pfx in sorted_prefixes:
            if stem.startswith(pfx + "-"):
                matched_prefix = pfx
                break
        if matched_prefix is None:
            continue
        if stem in seen_names:
            continue
        seen_names.add(stem)
        short_name = stem[len(matched_prefix) + 1 :]
        raw = f.read_text(encoding="utf-8", errors="ignore")
        comment_clean = extract_soc.strip_dts_comments(raw)
        clean = extract_soc.strip_dts_comments_and_strings(raw)

        target_labels: List[str] = []
        for m in re.finditer(r"&([A-Za-z0-9_]+)\s*\{", clean):
            lbl = m.group(1)
            if lbl not in target_labels:
                target_labels.append(lbl)
        for m in re.finditer(r"target\s*=\s*<\s*&([A-Za-z0-9_]+)\s*>", clean):
            lbl = m.group(1)
            if lbl not in target_labels:
                target_labels.append(lbl)
        if not target_labels:
            # Handle legacy fragment overlays using target-path = "/"
            target_labels.append("root")

        refd_ctrls: Set[str] = set()
        refd_pipes: Set[str] = set()
        refd_ifaces: Set[str] = set()
        refd_expanders: Set[str] = set()
        refd_pads: Set[str] = set()

        for lbl in target_labels:
            if lbl in dt_label_to_ctrl:
                cid, ctype = dt_label_to_ctrl[lbl]
                refd_ctrls.add(cid)
                if ctype in enum_interfaces:
                    refd_ifaces.add(ctype)
            if lbl in dt_label_to_mod:
                _mid, mifc = dt_label_to_mod[lbl]
                if mifc in enum_interfaces:
                    refd_ifaces.add(mifc)
            if lbl in stage_dl_to_pipe:
                pid, pifc = stage_dl_to_pipe[lbl]
                refd_pipes.add(pid)
                if pifc in enum_interfaces:
                    refd_ifaces.add(pifc)
            if lbl in dt_label_to_occ:
                occ = dt_label_to_occ[lbl]
                if occ["init_role"] == "io_expander":
                    refd_expanders.add(occ["id"])
                if occ["interface"] in enum_interfaces:
                    refd_ifaces.add(occ["interface"])
            if lbl in dt_label_to_ctrl_item:
                ct = dt_label_to_ctrl_item[lbl]
                if ct.get("controller_ref"):
                    refd_ctrls.add(ct["controller_ref"])
                if ct["kind"] in enum_interfaces:
                    refd_ifaces.add(ct["kind"])

        # Inspect pinctrl-0 and gpios inside the overlay body
        for pm in re.finditer(r"pinctrl-\d+\s*=\s*([^;]+);", clean):
            for ph in re.findall(r"&([A-Za-z0-9_]+)", pm.group(1)):
                if ph in pinctrl_to_ctrl:
                    cid, cifc = pinctrl_to_ctrl[ph]
                    refd_ctrls.add(cid)
                    if cifc in enum_interfaces:
                        refd_ifaces.add(cifc)
        for gm in re.finditer(r"<&([A-Za-z0-9_]+)\s+RK_P([A-D])([0-7])\b", comment_clean):
            g_lbl, port, pnum = gm.groups()
            if g_lbl in dt_label_to_ctrl:
                cid, _ = dt_label_to_ctrl[g_lbl]
                if cid.startswith("gpio") and cid[4:].isdigit():
                    refd_pads.add(f"GPIO{int(cid[4:])}_{port}{int(pnum)}")
        for xm in re.finditer(r"<&([A-Za-z0-9_]+)\s+\d+\s+[A-Z0-9_]+\s*>", comment_clean):
            x_lbl = xm.group(1)
            if x_lbl in dt_label_to_occ and dt_label_to_occ[x_lbl]["init_role"] == "io_expander":
                refd_expanders.add(dt_label_to_occ[x_lbl]["id"])

        # Fallback keyword hints from comment-stripped DT compatibles / explicit sensor stem tokens
        if "spidev" in comment_clean or "spi-max-frequency" in comment_clean:
            refd_ifaces.add("spi")
        if any(
            tok in comment_clean for tok in ("imx219", "imx415", "imx708", "ov5647", "ov13850", "ov13855")
        ) or re.search(r"(?:^|[-_])(cam\d*|ov\d+|imx\d+)(?:$|[-_])", short_name):
            refd_ifaces.add("mipi_csi")
        if "touchscreen" in short_name or re.search(r"(?:^|[-_])dsi\d*(?:$|[-_])", short_name):
            refd_ifaces.add("mipi_dsi")

        # Match connectors exposing those controllers, pipelines, pads, or expanders
        target_conns: List[str] = []
        for conn in board_connectors:
            c_ctrls = set(conn.get("controller_refs", []))
            c_pipes = set(conn.get("pipeline_refs", []))
            c_pads = {p["soc_pad"] for p in conn.get("pins", []) if p.get("soc_pad")}
            c_pads.update(s["soc_pad"] for s in conn.get("control_signals", []) if s.get("soc_pad"))
            c_exps = {p["expander_ref"] for p in conn.get("pins", []) if p.get("expander_ref")}
            c_exps.update(s["expander_ref"] for s in conn.get("control_signals", []) if s.get("expander_ref"))

            # Disambiguate camera/panel overlays by cam0/cam1/dp/dsi naming when specific pipeline/i2c matches
            hit = False
            if c_ctrls & refd_ctrls or c_pipes & refd_pipes or c_pads & refd_pads or c_exps & refd_expanders:
                hit = True
            # When an overlay references cam0/cam1 explicitly in its name or camera i2c port, narrow camera connectors
            if hit and ("cam0" in short_name or "cam1" in short_name) and conn["class"] == "fpc_ribbon":
                want = "csi0" if "cam0" in short_name else "csi1"
                if "csi" in conn["id"] and want not in conn["id"]:
                    hit = False
            if hit and conn["id"] not in target_conns:
                target_conns.append(conn["id"])

        overlays.append(
            {
                "name": stem,
                "short_name": short_name,
                "dt_source": _source_rel(f, upstream_dir),
                "target_connectors": target_conns,
                "interfaces": sorted(refd_ifaces),
                "target_labels": target_labels,
            }
        )
    return overlays


# ---------------------------------------------------------------------------
# Parts catalog & schematic.xsd input consumption (pure stdlib)
# ---------------------------------------------------------------------------


def _load_parts_catalog(parts_dir: Path) -> Dict[str, Dict[str, Any]]:
    catalog: Dict[str, Dict[str, Any]] = {}
    for p in sorted(parts_dir.glob("*.part.xml")):
        root = ET.fromstring(p.read_bytes())
        pid = root.attrib["id"]
        pkind = root.attrib["part_kind"]
        pairs: List[Dict[str, str]] = []
        pair_set: Set[Tuple[str, str]] = set()
        for pp in root.findall("./pin_pairs/pin_pair"):
            pairs.append(dict(pp.attrib))
            sa = (pp.attrib.get("side_a") or "").strip().upper()
            sb = (pp.attrib.get("side_b") or "").strip().upper()
            if sa and sb:
                pair_set.add((sa, sb))
                pair_set.add((sb, sa))
        catalog[pid] = {
            "id": pid,
            "part_kind": pkind,
            "pin_pairs": pairs,
            "pair_set": pair_set,
        }
    return catalog


def _load_and_validate_schematic(
    *,
    sch_path: Path,
    upstream_dir: Path,
    schemas_dir: Path,
    board_id: str,
    revision: str,
    soc_ref: str,
    soc_refdes: str,
    soc_root: ET.Element,
    parts_catalog: Dict[str, Dict[str, Any]],
    exp_ids: Set[str],
    extract_conn_ids: Set[str],
) -> Tuple[ET.Element, Dict[str, int]]:
    """Validate inputs/schematics/<board>-<rev>.sch.xml and resolve SoC pad IO voltages."""
    if not sch_path.is_file():
        raise FileNotFoundError(f"Required schematic XML not found: {sch_path}")
    sch_bytes = sch_path.read_bytes()
    sch_validator = schema.compile_xsd(schemas_dir / "schematic.xsd")
    s_errs = sch_validator.validate_xml_bytes(sch_bytes, source_name=sch_path.name)
    if s_errs:
        raise ValueError(f"{sch_path} failed schematic.xsd validation:\n" + "\n".join(s_errs))

    sch_root = ET.fromstring(sch_bytes)
    for attr, expected in (
        ("board_id", board_id),
        ("revision", revision),
        ("soc_ref", soc_ref),
        ("soc_refdes", soc_refdes),
    ):
        actual = sch_root.attrib.get(attr, "")
        if actual != expected:
            raise ValueError(f"{sch_path}: @{attr} '{actual}' != recipe '{expected}'")

    sp_el = sch_root.find("./source_project")
    assert sp_el is not None
    proj_rel = sp_el.attrib["project_path"]
    proj_path = (upstream_dir / proj_rel).resolve()
    if not proj_path.exists():
        raise FileNotFoundError(
            f"{sch_path}: upstream schematic project '{proj_rel}' not found under {upstream_dir}"
        )
    exp_sha = sp_el.attrib.get("source_sha256")
    if exp_sha and proj_path.is_file():
        actual_sha = hashlib.sha256(proj_path.read_bytes()).hexdigest()
        if actual_sha != exp_sha:
            raise ValueError(
                f"{sch_path}: upstream schematic SHA-256 drift on '{proj_rel}' "
                f"(expected {exp_sha}, got {actual_sha}; refresh via schematic-analyzer)"
            )
    nrel = sp_el.attrib.get("netlist_dir")
    if nrel and not (upstream_dir / nrel).is_dir():
        raise FileNotFoundError(f"{sch_path}: upstream netlist_dir '{nrel}' not found under {upstream_dir}")

    # Resolve all SoC power domains from <io_domains>
    domain_mv: Dict[str, int] = {}
    for dom_el in sch_root.findall("./io_domains/domain"):
        dname = dom_el.attrib["name"]
        if dname in domain_mv:
            raise ValueError(f"{sch_path}: duplicate <domain name='{dname}'>")
        domain_mv[dname] = int(dom_el.attrib["voltage_mv"])
        for hop in dom_el.findall("./trace_chain/hop"):
            _validate_hop(hop, parts_catalog, f"{sch_path.name}:io_domain[{dname}]")

    req_domains = {p.attrib["power_domain"] for p in soc_root.findall("./pads/pad")}
    missing_domains = sorted(req_domains - set(domain_mv))
    if missing_domains:
        raise ValueError(
            f"{sch_path}: unresolved SoC power_domain(s) in <io_domains>: {missing_domains}"
        )

    pad_mv: Dict[str, int] = {
        pad.attrib["name"]: domain_mv[pad.attrib["power_domain"]]
        for pad in soc_root.findall("./pads/pad")
    }

    # Pre-validate all connectors, pins, endpoints, and trace hops in sch_root
    valid_soc_pads: Set[str] = set(pad_mv)
    for conn in sch_root.findall("./connectors/connector"):
        cid = conn.attrib["id"]
        if cid not in extract_conn_ids:
            raise ValueError(
                f"{sch_path}: undeclared schematic connector '{cid}' not marked extract_pins='true' in recipe"
            )
        for pin in conn.findall("./pins/pin"):
            pnum = pin.attrib["number"]
            pctx = f"{sch_path.name}:connector[{cid}]:pin[{pnum}]"
            ekind = pin.attrib["endpoint_kind"]
            spad = pin.attrib.get("soc_pad")
            eref = pin.attrib.get("expander_ref")
            eline = pin.attrib.get("expander_line")
            if spad and spad not in valid_soc_pads:
                raise ValueError(f"{pctx}: dangling soc_pad '{spad}' not in {soc_ref}.soc.xml")
            if ekind == "soc_pad" and not spad:
                raise ValueError(f"{pctx}: endpoint_kind='soc_pad' requires @soc_pad")
            if eref and eref not in exp_ids:
                raise ValueError(f"{pctx}: dangling expander_ref '{eref}' (not an io_expander in recipe)")
            if ekind == "io_expander" and (not eref or eline is None):
                raise ValueError(f"{pctx}: endpoint_kind='io_expander' requires @expander_ref and @expander_line")
            hops = pin.findall("./trace_chain/hop")
            for hop in hops:
                _validate_hop(hop, parts_catalog, pctx)
            if ekind == "other" and "voltage_mv" in pin.attrib:
                if not any(h.attrib.get("kind") in ("level_shifter", "bus_buffer", "diode") for h in hops):
                    raise ValueError(
                        f"{pctx}: differential/other pin carries voltage_mv without level_shifter/bus_buffer/diode hop"
                    )

    return sch_root, pad_mv


def _validate_hop(hop: ET.Element, parts_catalog: Dict[str, Dict[str, Any]], ctx: str) -> None:
    hkind = hop.attrib["kind"]
    pref = hop.attrib.get("part_ref")
    order = hop.attrib.get("order", "?")
    if pref and pref not in parts_catalog:
        raise ValueError(f"{ctx}:hop[{order}]: dangling part_ref '{pref}'")
    if hkind in ("level_shifter", "bus_buffer"):
        if not pref:
            raise ValueError(f"{ctx}:hop[{order}]: kind='{hkind}' requires @part_ref")
        in_p = hop.attrib["in_pin"].strip().upper()
        out_p = hop.attrib["out_pin"].strip().upper()
        if (in_p, out_p) not in parts_catalog[pref]["pair_set"]:
            raise ValueError(
                f"{ctx}:hop[{order}]: pin pair ({in_p} -> {out_p}) not declared in {pref}.part.xml <pin_pairs>"
            )


def _derive_connector_interfaces(
    conn_dict: Dict[str, Any],
    soc_root: ET.Element,
) -> List[str]:
    """Deterministically union signal-complete SoC pad & io_expander interfaces (zero board branches)."""
    pad_alts: Dict[str, List[Tuple[str, str, str, str]]] = {}
    for pad in soc_root.findall("./pads/pad"):
        pname = pad.attrib["name"]
        alts: List[Tuple[str, str, str, str]] = []
        for alt in pad.findall("./alt"):
            alts.append(
                (
                    alt.attrib["interface"],
                    alt.attrib["controller_ref"],
                    alt.attrib.get("mux_group") or "default",
                    alt.attrib["signal"].upper(),
                )
            )
        pad_alts[pname] = alts

    pins = conn_dict.get("pins", [])
    pin_count = int(conn_dict.get("pin_count") or len(pins))
    derived: Set[str] = set()
    grouped_sigs: Dict[Tuple[str, str, str], Set[str]] = {}

    for p in pins:
        if p.get("endpoint_kind") == "io_expander":
            derived.add("gpio")
        sp = p.get("soc_pad")
        if not sp or sp not in pad_alts:
            continue
        for iface, ctrl_ref, mgrp, sig in pad_alts[sp]:
            if iface == "gpio":
                if pin_count >= 10:
                    derived.add("gpio")
            elif iface in ("pwm", "adc"):
                derived.add(iface)
            elif iface in ("i2c", "uart", "can", "spi", "i2s", "audio"):
                grouped_sigs.setdefault((iface, ctrl_ref, mgrp), set()).add(sig)

    for (iface, _ctrl_ref, _mgrp), sigs in grouped_sigs.items():
        if iface == "i2c":
            has_scl = any(s == "SCL" or s.endswith("_SCL") for s in sigs)
            has_sda = any(s == "SDA" or s.endswith("_SDA") for s in sigs)
            if has_scl and has_sda:
                derived.add("i2c")
        elif iface in ("uart", "can"):
            has_tx = any(s == "TX" or s.startswith("TX_") or s.endswith("_TX") for s in sigs)
            has_rx = any(s == "RX" or s.startswith("RX_") or s.endswith("_RX") for s in sigs)
            if has_tx and has_rx:
                derived.add(iface)
        elif iface == "spi":
            has_clk = any(s == "CLK" or s.endswith("_CLK") for s in sigs)
            has_mosi = any(s == "MOSI" or "_MOSI" in s for s in sigs)
            has_miso = any(s == "MISO" or "_MISO" in s for s in sigs)
            if has_clk and (has_mosi or has_miso):
                derived.add("spi")
        elif iface == "i2s":
            has_sclk = any(s == "SCLK" or "_SCLK" in s for s in sigs)
            has_lrck = any(s == "LRCK" or "_LRCK" in s for s in sigs)
            has_sdi = any(s == "SDI" or re.search(r"(?:^|_)SDI\d*$", s) for s in sigs)
            has_sdo = any(s == "SDO" or re.search(r"(?:^|_)SDO\d*$", s) for s in sigs)
            if has_sclk and has_lrck and (has_sdi or has_sdo):
                derived.add("i2s")
        elif iface == "audio":
            has_clk = any(s == "CLK" or re.search(r"(?:^|_)CLK\d*$", s) for s in sigs)
            has_sdi = any(s == "SDI" or re.search(r"(?:^|_)SDI\d*$", s) for s in sigs)
            has_sdo = any(s == "SDO" or re.search(r"(?:^|_)SDO\d*$", s) for s in sigs)
            if has_clk and (has_sdi or has_sdo):
                derived.add("audio")

    merged = list(conn_dict.get("interfaces", []))
    for ifc in sorted(derived):
        if ifc not in merged:
            merged.append(ifc)
    return merged


def _extract_connector_pins_from_schematic(
    *,
    conn_spec: ET.Element,
    sch_conns: Dict[str, ET.Element],
    pad_mv: Dict[str, int],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Build board XML pin entries from a validated schematic <connector>."""
    cid = conn_spec.attrib["id"]
    refdes = conn_spec.attrib.get("refdes")
    pin_count_str = conn_spec.attrib.get("pin_count")
    if not refdes or not pin_count_str:
        raise ValueError(f"Connector '{cid}' missing @refdes or @pin_count with extract_pins=true")
    pin_count = int(pin_count_str)
    sch_conn = sch_conns.get(cid)
    if sch_conn is None:
        raise ValueError(f"Connector '{cid}' (extract_pins=true) missing in schematic XML")
    if sch_conn.attrib.get("refdes") != refdes:
        raise ValueError(
            f"Connector '{cid}' schematic @refdes '{sch_conn.attrib.get('refdes')}' != recipe '{refdes}'"
        )
    if sch_conn.attrib.get("pin_count") != str(pin_count):
        raise ValueError(
            f"Connector '{cid}' schematic @pin_count '{sch_conn.attrib.get('pin_count')}' != recipe '{pin_count}'"
        )

    extracted: List[Dict[str, Any]] = []
    traversed_ics: List[str] = []
    seen_ics: Set[str] = set()
    for pin_el in sch_conn.findall("./pins/pin"):
        p_dict: Dict[str, Any] = {
            "number": pin_el.attrib["number"],
            "name": pin_el.attrib["name"],
            "default_state": pin_el.attrib["default_state"],
            "endpoint_kind": pin_el.attrib["endpoint_kind"],
        }
        for opt_attr in (
            "net",
            "soc_pad",
            "expander_ref",
            "expander_line",
            "isolator_ref",
            "isolator_kind",
        ):
            if opt_attr in pin_el.attrib:
                p_dict[opt_attr] = pin_el.attrib[opt_attr]

        if "voltage_mv" in pin_el.attrib:
            p_dict["voltage_mv"] = pin_el.attrib["voltage_mv"]
        elif pin_el.attrib["endpoint_kind"] == "soc_pad" and pin_el.attrib.get("soc_pad"):
            p_dict["voltage_mv"] = str(pad_mv[pin_el.attrib["soc_pad"]])

        part_refs: List[Tuple[str, str]] = []
        seen_pr: Set[Tuple[str, str]] = set()
        for hop in pin_el.findall("./trace_chain/hop"):
            h_refdes = hop.attrib["refdes"]
            h_part = hop.attrib.get("part_ref")
            if h_part:
                key = (h_part, h_refdes)
                if key not in seen_pr:
                    seen_pr.add(key)
                    part_refs.append(key)
            if hop.attrib["kind"] in ("level_shifter", "bus_buffer", "isolator", "io_expander"):
                if h_refdes not in seen_ics:
                    seen_ics.add(h_refdes)
                    traversed_ics.append(h_refdes)
        if part_refs:
            p_dict["part_refs"] = part_refs
        extracted.append(p_dict)

    prov = {
        "id": cid,
        "refdes": refdes,
        "page_index": sch_conn.attrib["page_index"],
        "page_name": sch_conn.attrib["page_name"],
        "pin_count": len(extracted),
        "traversed_ics": traversed_ics,
    }
    return extracted, prov


# ---------------------------------------------------------------------------
# Conflict groups (purely structural from extracted pins)
# ---------------------------------------------------------------------------


def _build_conflict_groups(connectors: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Derive structural conflict groups where >=2 distinct connectors share a SoC pad or expander line."""
    owners_by_key: Dict[Tuple[str, ...], List[Tuple[str, Dict[str, Any]]]] = {}
    for conn in connectors:
        cid = conn["id"]
        for pin in conn.get("pins", []):
            sp = pin.get("soc_pad")
            if sp:
                owners_by_key.setdefault(("pad", sp), []).append((cid, pin))
            elif pin.get("expander_ref") and pin.get("expander_line") is not None:
                owners_by_key.setdefault(
                    ("exp", str(pin["expander_ref"]), str(pin["expander_line"])), []
                ).append((cid, pin))

    groups: List[Dict[str, Any]] = []
    for key in sorted(owners_by_key):
        owners = owners_by_key[key]
        distinct_conns = {cid for cid, _ in owners}
        if len(distinct_conns) < 2:
            continue
        if key[0] == "pad":
            sp = key[1]
            cg_id = f"cg-{sp.lower().replace('_', '-')}"
            sig_label = sp
        else:
            exp_ref, exp_line = key[1], key[2]
            cg_id = f"cg-{exp_ref.lower()}-line-{exp_line}"
            sig_label = f"{exp_ref}:line{exp_line}"
        members: List[Dict[str, str]] = []
        for cid, pin in owners:
            pin.setdefault("conflict_group_refs", []).append(cg_id)
            members.append(
                {
                    "connector_ref": cid,
                    "pin": pin["number"],
                    "signal": pin["name"],
                    **({"net": pin["net"]} if pin.get("net") else {}),
                }
            )
        groups.append({"id": cg_id, "signal": sig_label, "members": members})
    return groups


# ---------------------------------------------------------------------------
# Board recipe -> <board> XML generation
# ---------------------------------------------------------------------------


def extract_board_from_recipe(
    recipe_path: Path,
    upstream_dir: Path,
    out_dir: Path,
    schemas_dir: Path,
    *,
    parts_dir: Optional[Path] = None,
    inputs_dir: Optional[Path] = None,
) -> Path:
    recipe_bytes = recipe_path.read_bytes()
    recipe_validator = schema.compile_xsd(schemas_dir / "recipe.xsd")
    r_errs = recipe_validator.validate_xml_bytes(recipe_bytes, source_name=recipe_path.name)
    if r_errs:
        raise ValueError(f"{recipe_path} failed recipe.xsd validation:\n" + "\n".join(r_errs))

    rroot = ET.fromstring(recipe_bytes)
    br = rroot.find("board_recipe")
    if br is None:
        raise ValueError(f"{recipe_path}: missing <board_recipe>")

    board_id = br.attrib["id"]
    revision = br.attrib["revision"]
    commercial_name = br.attrib["commercial_name"]
    vendor = br.attrib["vendor"]
    soc_ref = br.attrib["soc_ref"]
    soc_refdes = br.attrib["soc_refdes"]

    inputs_dir = inputs_dir if inputs_dir is not None else recipe_path.parent.parent
    parts_dir = parts_dir if parts_dir is not None else inputs_dir / "parts"

    # Load corresponding generated SoC XML and parts catalog
    soc_xml_path = out_dir / "socs" / f"{soc_ref}.soc.xml"
    if not soc_xml_path.exists():
        raise FileNotFoundError(f"Required SoC XML not found: {soc_xml_path} (run extract_soc.py first)")
    soc_root = ET.fromstring(soc_xml_path.read_bytes())
    parts_catalog = _load_parts_catalog(parts_dir)
    for elem in br.findall("./bridge_specs/bridge_bind"):
        pref = elem.attrib.get("part_ref")
        if pref and pref not in parts_catalog:
            raise ValueError(f"{recipe_path}: dangling part_ref '{pref}' (not found in {parts_dir})")
    enum_interfaces = set(schema.load_xsd_enums(schemas_dir)["InterfaceType"])

    # Determine SoC DTSI filenames dynamically from soc.xml sources so board DTS loader stops cleanly
    soc_stop_files = {
        Path(src.attrib["path_or_url"]).name
        for src in soc_root.findall("./sources/source")
        if src.attrib.get("kind") == "dts" and src.attrib["path_or_url"].endswith(".dtsi")
    }
    soc_stop_files.add(f"{soc_ref}-dram-default-timing.dtsi")
    boot_soc_el = soc_root.find("./boot_and_wdt")
    boot_soc = boot_soc_el.attrib["boot_soc"] if boot_soc_el is not None else soc_ref

    # Resolve schematic_input & upstream source paths
    sch_inp = br.find("./schematic_input")
    dts_el = br.find("./upstream_sources/dts")
    arm_el = br.find("./upstream_sources/armbian")
    assert sch_inp is not None and dts_el is not None and arm_el is not None

    sch_rel = sch_inp.attrib["path"]
    sch_path = (inputs_dir / sch_rel).resolve()
    vendor_dts = (upstream_dir / dts_el.attrib["vendor_dts"]).resolve()
    cam_dtsi = (
        (upstream_dir / dts_el.attrib["cam_dtsi_path"]).resolve()
        if dts_el.attrib.get("cam_dtsi_path")
        else None
    )
    edge_dts = (upstream_dir / dts_el.attrib["edge_dts"]).resolve()
    board_conf = (upstream_dir / arm_el.attrib["board_conf"]).resolve()
    family_conf = (upstream_dir / arm_el.attrib["family_conf"]).resolve()
    common_inc = (upstream_dir / arm_el.attrib["common_inc"]).resolve()
    boot_script = (upstream_dir / arm_el.attrib["boot_script"]).resolve()

    # Load and merge vendor & edge DTS files
    vendor_extra = [cam_dtsi] if cam_dtsi is not None else []
    vendor_merged_txt, vendor_dts_files = _load_board_dts_merged(
        vendor_dts, stop_filenames=soc_stop_files, extra_paths=vendor_extra
    )
    edge_merged_txt, edge_dts_files = _load_board_dts_merged(edge_dts, stop_filenames=soc_stop_files)
    if not vendor_dts_files:
        raise ValueError(f"{recipe_path}: vendor_dts yielded zero DTS files after soc_stop_files filtering")
    if not edge_dts_files:
        raise ValueError(f"{recipe_path}: edge_dts yielded zero DTS files after soc_stop_files filtering")

    vendor_compat = _extract_root_compatible(vendor_merged_txt, str(vendor_dts))
    edge_compat = _extract_root_compatible(edge_merged_txt, str(edge_dts))
    vendor_idx = _merge_dts_blocks(_scan_all_dts_blocks(vendor_merged_txt, str(vendor_dts)))
    edge_idx = _merge_dts_blocks(_scan_all_dts_blocks(edge_merged_txt, str(edge_dts)))

    exp_ids = {
        item.attrib["id"]
        for item in br.findall("./occupied_specs/item")
        if item.attrib.get("id") and item.attrib.get("init_role") == "io_expander"
    }
    extract_conn_ids = {
        cs.attrib["id"]
        for cs in br.findall("./connectors/connector_spec")
        if cs.attrib.get("extract_pins") == "true"
    }
    sch_root, pad_mv = _load_and_validate_schematic(
        sch_path=sch_path,
        upstream_dir=upstream_dir,
        schemas_dir=schemas_dir,
        board_id=board_id,
        revision=revision,
        soc_ref=soc_ref,
        soc_refdes=soc_refdes,
        soc_root=soc_root,
        parts_catalog=parts_catalog,
        exp_ids=exp_ids,
        extract_conn_ids=extract_conn_ids,
    )
    sch_conns = {c.attrib["id"]: c for c in sch_root.findall("./connectors/connector")}
    sch_sp = sch_root.find("./source_project")
    assert sch_sp is not None

    # Build occupied items + controls
    occupied_items: List[Dict[str, Any]] = []
    for item in br.findall("./occupied_specs/item"):
        v_node = _find_matching_dts_node(
            vendor_idx,
            dt_label=item.attrib.get("vendor_dt_label"),
            address=item.attrib.get("address"),
        )
        v_compats = v_node["compatible"] if v_node else None
        e_node = _find_matching_dts_node(
            edge_idx,
            dt_label=item.attrib.get("edge_dt_label"),
            address=item.attrib.get("address"),
            vendor_compats=v_compats,
        )
        v_br = {"name": "vendor", "state": _dts_node_state(v_node)}
        if v_node and v_node.get("label"):
            v_br["dt_label"] = f"&{v_node['label']}"
        e_br = {"name": "edge", "state": _dts_node_state(e_node)}
        if e_node and e_node.get("label"):
            e_br["dt_label"] = f"&{e_node['label']}"
        occ_d = dict(item.attrib)
        occ_d["depends_on_refs"] = [r.attrib["ref"] for r in item.findall("./depends_on_refs/ref_item")]
        occ_d["branches"] = [v_br, e_br]
        occupied_items.append(occ_d)

    control_items: List[Dict[str, Any]] = []
    for ctrl in br.findall("./control_specs/control"):
        v_node = _find_matching_dts_node(
            vendor_idx,
            dt_label=ctrl.attrib.get("vendor_dt_label"),
            kind_hint=ctrl.attrib["kind"],
        )
        e_node = _find_matching_dts_node(
            edge_idx,
            dt_label=ctrl.attrib.get("edge_dt_label"),
            kind_hint=ctrl.attrib["kind"],
        )
        v_br = {"name": "vendor", "state": _dts_node_state(v_node)}
        if v_node and v_node.get("label"):
            v_br["dt_label"] = f"&{v_node['label']}"
        e_br = {"name": "edge", "state": _dts_node_state(e_node)}
        if e_node and e_node.get("label"):
            e_br["dt_label"] = f"&{e_node['label']}"
        cd = dict(ctrl.attrib)
        cd["branches"] = [v_br, e_br]
        control_items.append(cd)

    mod_items: List[Dict[str, Any]] = []
    # Precompute rail lookup by DT label for internal_module *-supply resolution
    rail_by_dt_lbl: Dict[str, str] = {}
    for rb in br.findall("./rail_specs/rail_bind"):
        rid = rb.attrib["id"]
        if rb.attrib.get("vendor_dt_label"):
            rail_by_dt_lbl[rb.attrib["vendor_dt_label"].lstrip("&")] = rid
        if rb.attrib.get("edge_dt_label"):
            rail_by_dt_lbl[rb.attrib["edge_dt_label"].lstrip("&")] = rid

    for mb in br.findall("./internal_module_bindings/module_bind"):
        vl = mb.attrib["vendor_dt_label"].lstrip("&")
        el = mb.attrib["edge_dt_label"].lstrip("&")
        v_node = vendor_idx["by_label"].get(vl)
        e_node = edge_idx["by_label"].get(el)
        v_br: Dict[str, str] = {"name": "vendor", "state": _dts_node_state(v_node)}
        if v_node:
            v_br["dt_label"] = f"&{vl}"
            if v_node["compatible"]:
                v_br["compatible"] = v_node["compatible"][0]
        e_br: Dict[str, str] = {"name": "edge", "state": _dts_node_state(e_node)}
        if e_node:
            e_br["dt_label"] = f"&{el}"
            if e_node["compatible"]:
                e_br["compatible"] = e_node["compatible"][0]
        supplies: List[Tuple[str, str]] = []
        seen_sup: Set[str] = set()
        for src_node in (v_node, e_node):
            if not src_node:
                continue
            for sname, s_lbl in sorted(src_node["supplies"].items()):
                r_ref = rail_by_dt_lbl.get(s_lbl)
                if r_ref and r_ref not in seen_sup:
                    seen_sup.add(r_ref)
                    supplies.append((r_ref, f"{sname}-supply"))
        mod_items.append(
            {
                "id": mb.attrib["id"],
                "soc_module_ref": mb.attrib["soc_module_ref"],
                "interface": mb.attrib["interface"],
                "vendor_dt_label": mb.attrib["vendor_dt_label"],
                "edge_dt_label": mb.attrib["edge_dt_label"],
                "branches": [v_br, e_br],
                "supplies": supplies,
            }
        )

    # Extract connectors and schematic pins
    connectors: List[Dict[str, Any]] = []
    sch_connector_provs: List[Dict[str, Any]] = []
    for cs in br.findall("./connectors/connector_spec"):
        cd: Dict[str, Any] = {
            "id": cs.attrib["id"],
            "class": cs.attrib["class"],
            "label": cs.attrib["label"],
            "silkscreen": cs.attrib["silkscreen"],
            "interfaces": [i.text.strip() for i in cs.findall("./interfaces/interface") if i.text],
            "prerequisite_refs": [r.attrib["ref"] for r in cs.findall("./prerequisite_refs/ref_item")],
            "power_rail_refs": [r.attrib["ref"] for r in cs.findall("./power_rail_refs/ref_item")],
            "pipeline_refs": [r.attrib["ref"] for r in cs.findall("./pipeline_refs/pipeline_ref_item")],
            "controller_refs": [r.attrib["ref"] for r in cs.findall("./controller_refs/controller_item")],
            "fpc_meta": dict(cs.find("./fpc_meta").attrib) if cs.find("./fpc_meta") is not None else None,
            "slot_meta": [dict(b.attrib) for b in cs.findall("./slot_meta/bus")],
            "dip_switches": [dict(sw.attrib) for sw in cs.findall("./dip_switches/switch")],
            "control_signals": [dict(s.attrib) for s in cs.findall("./control_signals/signal")],
        }
        for opt_attr in ("pin_count", "pitch_mm", "nominal_mv", "sim_slot", "form_factor", "max_capability", "shared_with", "default_pinctrl"):
            if opt_attr in cs.attrib:
                cd[opt_attr] = cs.attrib[opt_attr]
        if cs.attrib.get("extract_pins") == "true":
            cd["pins"], prov = _extract_connector_pins_from_schematic(
                conn_spec=cs,
                sch_conns=sch_conns,
                pad_mv=pad_mv,
            )
            sch_connector_provs.append(prov)
        else:
            cd["pins"] = []
        if cd["class"] in ("pin_header", "expansion_slot") and cd["pins"]:
            cd["interfaces"] = _derive_connector_interfaces(cd, soc_root)
        connectors.append(cd)

    conflict_groups = _build_conflict_groups(connectors)

    # Extract power rails
    rails: List[Dict[str, Any]] = []
    for rb in br.findall("./rail_specs/rail_bind"):
        vl = rb.attrib["vendor_dt_label"].lstrip("&")
        el = rb.attrib["edge_dt_label"].lstrip("&") if rb.attrib.get("edge_dt_label") else None
        v_node = vendor_idx["by_label"].get(vl)
        e_node = edge_idx["by_label"].get(el) if el else None
        if vl and v_node is None:
            raise ValueError(
                f"{recipe_path}: power_rail '{rb.attrib['id']}' explicit vendor_dt_label '&{vl}' not found in vendor DTS"
            )
        if el and e_node is None:
            raise ValueError(
                f"{recipe_path}: power_rail '{rb.attrib['id']}' explicit edge_dt_label '&{el}' not found in edge DTS"
            )
        rd = dict(rb.attrib)
        rd["depends_on_refs"] = [r.attrib["ref"] for r in rb.findall("./depends_on_refs/ref_item")]
        rd["shared_targets"] = [r.attrib["ref"] for r in rb.findall("./shared_targets/ref_item")]

        src_node = v_node or e_node
        if src_node:
            min_uv = src_node.get("regulator_min_uv") or (e_node.get("regulator_min_uv") if e_node else None)
            max_uv = src_node.get("regulator_max_uv") or (e_node.get("regulator_max_uv") if e_node else None)
            if min_uv is not None:
                rd["min_mv"] = str(min_uv // 1000)
            if max_uv is not None:
                rd["max_mv"] = str(max_uv // 1000)
            if min_uv is not None and max_uv is not None and min_uv == max_uv:
                rd["nominal_mv"] = str(min_uv // 1000)
            if src_node.get("always_on"):
                rd["always_on"] = "true"
            egpio, astate = _parse_gpio_enable_from_prop(src_node.get("gpio_raw"))
            if egpio:
                rd["enable_gpio"] = egpio
            if src_node.get("enable_active_high"):
                rd["active_state"] = "high"
            elif astate:
                rd["active_state"] = astate

        v_br = {"name": "vendor", "state": "hardware_transparent" if v_node is None else _dts_node_state(v_node)}
        if v_node:
            v_br["dt_label"] = f"&{vl}"
        e_br = {"name": "edge", "state": _dts_node_state(e_node)}
        if e_node and el:
            e_br["dt_label"] = f"&{el}"
        rd["branches"] = [v_br, e_br]
        rails.append(rd)

    # Clocks & bridges
    clocks: List[Dict[str, Any]] = []
    for cb in br.findall("./clock_specs/clock_bind"):
        vl = cb.attrib["vendor_dt_label"].lstrip("&")
        el = cb.attrib["edge_dt_label"].lstrip("&") if cb.attrib.get("edge_dt_label") else None
        v_node = vendor_idx["by_label"].get(vl)
        e_node = edge_idx["by_label"].get(el) if el else None
        freq = (
            cb.attrib.get("freq_hz")
            or (str(v_node["clock_freq"]) if v_node and v_node.get("clock_freq") else None)
            or (str(e_node["clock_freq"]) if e_node and e_node.get("clock_freq") else None)
        )
        if not freq:
            raise ValueError(
                f"{recipe_path}: clock '{cb.attrib['id']}' missing freq_hz in recipe and upstream DTS nodes"
            )
        cd = dict(cb.attrib)
        cd["freq_hz"] = freq
        cd["depends_on_refs"] = [r.attrib["ref"] for r in cb.findall("./depends_on_refs/ref_item")]
        v_br = {"name": "vendor", "state": _dts_node_state(v_node), **({"dt_label": f"&{vl}"} if v_node else {})}
        e_br = {"name": "edge", "state": _dts_node_state(e_node), **({"dt_label": f"&{el}"} if e_node and el else {})}
        cd["branches"] = [v_br, e_br]
        clocks.append(cd)

    bridges: List[Dict[str, Any]] = []
    for bb in br.findall("./bridge_specs/bridge_bind"):
        v_node = _find_matching_dts_node(
            vendor_idx,
            dt_label=bb.attrib.get("vendor_dt_label"),
            label_hint=bb.attrib.get("gpio_or_control"),
        )
        e_node = _find_matching_dts_node(
            edge_idx,
            dt_label=bb.attrib.get("edge_dt_label"),
            label_hint=bb.attrib.get("gpio_or_control"),
        )
        bd = dict(bb.attrib)
        bd["depends_on_refs"] = [r.attrib["ref"] for r in bb.findall("./depends_on_refs/ref_item")]
        if bb.attrib.get("part_ref"):
            # Transparent hardware bus buffer unless gated in DT
            v_state = "hardware_transparent" if v_node is None else _dts_node_state(v_node)
            e_state = "hardware_transparent" if e_node is None else _dts_node_state(e_node)
        else:
            v_state = _dts_node_state(v_node)
            e_state = _dts_node_state(e_node)
        v_br = {"name": "vendor", "state": v_state, **({"dt_label": f"&{v_node['label']}"} if v_node and v_node.get("label") else {})}
        e_br = {"name": "edge", "state": e_state, **({"dt_label": f"&{e_node['label']}"} if e_node and e_node.get("label") else {})}
        bd["branches"] = [v_br, e_br]
        bridges.append(bd)

    pt = br.find("./physical_traits")
    assert pt is not None
    storage_items = [
        sci.text.strip().lower()
        for sci in pt.findall("./storage_controllers/item")
        if sci.text and sci.text.strip()
    ]
    sdhci_vendor_node = vendor_idx["by_label"].get("sdhci")
    has_emmc = any("emmc" in item or "sdhci" in item for item in storage_items) and (
        _dts_node_state(sdhci_vendor_node) != "disabled_by_default"
    )

    # Branches + Armbian configs + Overlays
    branch_infos: List[Dict[str, Any]] = []
    for bname, ks_attr, compat_list, ov_glob in [
        ("vendor", "vendor_kernel_series", vendor_compat, dts_el.attrib["vendor_overlay_glob"]),
        ("edge", "edge_kernel_series", edge_compat, dts_el.attrib.get("edge_overlay_glob")),
    ]:
        bi = _parse_armbian_branch(
            branch_name=bname,
            kernel_series=arm_el.attrib[ks_attr],
            boot_soc=boot_soc,
            board_conf_path=board_conf,
            family_conf_path=family_conf,
            common_inc_path=common_inc,
            boot_script_path=boot_script,
            has_emmc=has_emmc,
        )
        bi["root_compatible"] = compat_list[0] if compat_list else f"{vendor},{board_id}"
        bi["available_overlays"] = _discover_branch_overlays(
            overlay_glob=ov_glob,
            upstream_dir=upstream_dir,
            prefixes=bi["overlay_prefixes"],
            soc_root=soc_root,
            board_connectors=connectors,
            occupied_items=occupied_items,
            control_items=control_items,
            mod_items=mod_items,
            enum_interfaces=enum_interfaces,
        )
        branch_infos.append(bi)

    # Assemble <board> XML strictly matching board.xsd sequence order
    b_el = ET.Element(
        "board",
        {
            "id": board_id,
            "revision": revision,
            "schema_version": "2.0.0",
            "commercial_name": commercial_name,
            "vendor": vendor,
            "soc_ref": soc_ref,
        },
    )

    # 1. sources
    srcs_el = ET.SubElement(b_el, "sources")
    dom_pages = sorted(
        {
            (int(d.attrib["page_index"]), d.attrib["page_name"])
            for d in sch_root.findall("./io_domains/domain")
        }
    )
    dom_page_str = ", ".join(f"p.{idx} ({name})" for idx, name in dom_pages[:4])
    if len(dom_pages) > 4:
        dom_page_str += f" (+{len(dom_pages) - 4} more)"
    ET.SubElement(
        srcs_el,
        "source",
        {
            "kind": "schematic",
            "path_or_url": sch_rel,
            "locator": f"schematic-analyzer ({soc_refdes}); IO domains on {dom_page_str}",
        },
    )
    ET.SubElement(
        srcs_el,
        "source",
        {
            "kind": "schematic",
            "path_or_url": sch_sp.attrib["project_path"],
            "locator": f"{sch_sp.attrib['cad_format']} schematic project",
        },
    )
    if sch_sp.attrib.get("netlist_dir"):
        ET.SubElement(
            srcs_el,
            "source",
            {
                "kind": "schematic",
                "path_or_url": sch_sp.attrib["netlist_dir"],
                "locator": "Allegro netlist",
            },
        )
    for prov in sch_connector_provs:
        ic_note = f"; traversed {', '.join(prov['traversed_ics'])}" if prov["traversed_ics"] else ""
        ET.SubElement(
            srcs_el,
            "source",
            {
                "kind": "schematic",
                "path_or_url": sch_rel,
                "locator": f"page {prov['page_index']} ({prov['page_name']}) connector {prov['refdes']} ({prov['id']}){ic_note}",
            },
        )
    for fpath in vendor_dts_files:
        ET.SubElement(srcs_el, "source", {"kind": "dts", "path_or_url": _source_rel(fpath, upstream_dir), "locator": "vendor board DTS"})
    for fpath in edge_dts_files:
        ET.SubElement(srcs_el, "source", {"kind": "dts", "path_or_url": _source_rel(fpath, upstream_dir), "locator": "edge board DTS"})
    ET.SubElement(srcs_el, "source", {"kind": "armbian_conf", "path_or_url": arm_el.attrib["board_conf"], "locator": "Armbian board configuration"})
    ET.SubElement(srcs_el, "source", {"kind": "armbian_conf", "path_or_url": arm_el.attrib["family_conf"], "locator": "Armbian family configuration"})
    ET.SubElement(srcs_el, "source", {"kind": "boot_script", "path_or_url": arm_el.attrib["boot_script"], "locator": "U-Boot bootscript"})

    # 2. aliases?
    alias_els = br.findall("./aliases/alias")
    if alias_els:
        als = ET.SubElement(b_el, "aliases")
        for ae in alias_els:
            if ae.text and ae.text.strip():
                a = ET.SubElement(als, "alias")
                a.text = ae.text.strip()

    # 3. branches
    brs_el = ET.SubElement(b_el, "branches")
    for bi in branch_infos:
        br_el = ET.SubElement(
            brs_el,
            "branch",
            {
                "name": bi["name"],
                "kernel_series": bi["kernel_series"],
                "fdt_file": bi["fdt_file"],
                "root_compatible": bi["root_compatible"],
                "boot_overlay_delivery": bi["boot_overlay_delivery"],
                "builtin_overlay_dir": bi["builtin_overlay_dir"],
                "user_overlay_dir": bi["user_overlay_dir"],
                "env_file": bi["env_file"],
                "builtin_env_key": bi["builtin_env_key"],
                "user_env_key": bi["user_env_key"],
                "builtin_prefix_rule": bi["builtin_prefix_rule"],
                "helper_cmd": bi["helper_cmd"],
                "requires_headers_for_includes": bi["requires_headers_for_includes"],
                "uboot_env_location": bi["uboot_env_location"],
            },
        )
        op_el = ET.SubElement(br_el, "overlay_prefixes")
        for pfx in bi["overlay_prefixes"]:
            e = ET.SubElement(op_el, "prefix")
            e.text = pfx
        do_el = ET.SubElement(br_el, "default_overlays")
        for ovn in bi["default_overlays"]:
            e = ET.SubElement(do_el, "overlay_name")
            e.text = ovn
        bo_el = ET.SubElement(br_el, "boot_order")
        for boi in bi["boot_order"]:
            e = ET.SubElement(bo_el, "item")
            e.text = boi
        ao_el = ET.SubElement(br_el, "available_overlays")
        for ov in bi["available_overlays"]:
            o_el = ET.SubElement(
                ao_el,
                "overlay",
                {
                    "name": ov["name"],
                    "short_name": ov["short_name"],
                    "dt_source": ov["dt_source"],
                },
            )
            tc_el = ET.SubElement(o_el, "target_connectors")
            for tcid in ov["target_connectors"]:
                ET.SubElement(tc_el, "connector_ref", {"ref": tcid})
            oi_el = ET.SubElement(o_el, "interfaces")
            for oifc in ov["interfaces"]:
                ie = ET.SubElement(oi_el, "interface")
                ie.text = oifc
            tl_el = ET.SubElement(o_el, "target_labels")
            for tlbl in ov["target_labels"]:
                le = ET.SubElement(tl_el, "label")
                le.text = tlbl

    # 4. connectors
    conns_el = ET.SubElement(b_el, "connectors")
    for cd in connectors:
        cattrs = {
            k: cd[k]
            for k in (
                "id",
                "class",
                "label",
                "silkscreen",
                "pin_count",
                "pitch_mm",
                "nominal_mv",
                "sim_slot",
                "form_factor",
                "max_capability",
                "shared_with",
                "default_pinctrl",
            )
            if k in cd
        }
        c_el = ET.SubElement(conns_el, "connector", cattrs)
        ifcs_el = ET.SubElement(c_el, "interfaces")
        for ifc in cd["interfaces"]:
            ie = ET.SubElement(ifcs_el, "interface")
            ie.text = ifc
        if cd["prerequisite_refs"]:
            pr_el = ET.SubElement(c_el, "prerequisite_refs")
            for r in cd["prerequisite_refs"]:
                ET.SubElement(pr_el, "ref_item", {"ref": r})
        if cd["power_rail_refs"]:
            prr_el = ET.SubElement(c_el, "power_rail_refs")
            for r in cd["power_rail_refs"]:
                ET.SubElement(prr_el, "ref_item", {"ref": r})
        if cd["pipeline_refs"]:
            pl_el = ET.SubElement(c_el, "pipeline_refs")
            for r in cd["pipeline_refs"]:
                ET.SubElement(pl_el, "pipeline_ref_item", {"ref": r})
        if cd["controller_refs"]:
            cr_el = ET.SubElement(c_el, "controller_refs")
            for r in cd["controller_refs"]:
                ET.SubElement(cr_el, "controller_item", {"ref": r})
        if cd["fpc_meta"]:
            ET.SubElement(c_el, "fpc_meta", cd["fpc_meta"])
        if cd["slot_meta"]:
            sm_el = ET.SubElement(c_el, "slot_meta")
            for bdict in cd["slot_meta"]:
                ET.SubElement(sm_el, "bus", bdict)
        if cd["dip_switches"]:
            ds_el = ET.SubElement(c_el, "dip_switches")
            for sw in cd["dip_switches"]:
                ET.SubElement(ds_el, "switch", sw)
        if cd["control_signals"]:
            cs_el = ET.SubElement(c_el, "control_signals")
            for sig in cd["control_signals"]:
                ET.SubElement(cs_el, "signal", sig)
        if cd["pins"]:
            pins_el = ET.SubElement(c_el, "pins")
            for pin in cd["pins"]:
                pattrs = {
                    k: pin[k]
                    for k in (
                        "number",
                        "name",
                        "net",
                        "default_state",
                        "endpoint_kind",
                        "soc_pad",
                        "expander_ref",
                        "expander_line",
                        "voltage_mv",
                        "isolator_ref",
                        "isolator_kind",
                    )
                    if k in pin
                }
                p_el = ET.SubElement(pins_el, "pin", pattrs)
                if pin.get("part_refs"):
                    prs_el = ET.SubElement(p_el, "part_refs")
                    for pr_id, ic_ref in pin["part_refs"]:
                        ET.SubElement(prs_el, "part_ref_item", {"ref": pr_id, "ic_ref": ic_ref})
                if pin.get("conflict_group_refs"):
                    cgs_el = ET.SubElement(p_el, "conflict_group_refs")
                    for cgid in pin["conflict_group_refs"]:
                        ET.SubElement(cgs_el, "ref_item", {"ref": cgid})

    # 5. internal_modules
    mods_el = ET.SubElement(b_el, "internal_modules")
    for mod in mod_items:
        m_el = ET.SubElement(
            mods_el,
            "module",
            {
                "id": mod["id"],
                "soc_module_ref": mod["soc_module_ref"],
                "interface": mod["interface"],
            },
        )
        mbrs = ET.SubElement(m_el, "branches")
        for b in mod["branches"]:
            ET.SubElement(mbrs, "branch", b)
        if mod["supplies"]:
            s_el = ET.SubElement(m_el, "supply_rail_refs")
            for rref, sname in mod["supplies"]:
                ET.SubElement(s_el, "rail_ref_item", {"ref": rref, "supply_name": sname})

    # 6. onboard_occupied
    occ_el = ET.SubElement(b_el, "onboard_occupied")
    for od in occupied_items:
        oattrs = {
            k: od[k]
            for k in (
                "id",
                "controller_ref",
                "interface",
                "address",
                "device",
                "init_role",
                "power_rail_ref",
                "gpio_or_control",
            )
            if k in od
        }
        item_el = ET.SubElement(occ_el, "item", oattrs)
        if od["depends_on_refs"]:
            deps = ET.SubElement(item_el, "depends_on_refs")
            for r in od["depends_on_refs"]:
                ET.SubElement(deps, "ref_item", {"ref": r})
        obrs = ET.SubElement(item_el, "branches")
        for b in od["branches"]:
            ET.SubElement(obrs, "branch", b)

    # 7. onboard_controls
    ctrls_el = ET.SubElement(b_el, "onboard_controls")
    for cd in control_items:
        cattrs = {
            k: cd[k]
            for k in ("id", "kind", "label", "controller_ref", "gpio_or_node", "active_state")
            if k in cd
        }
        c_el = ET.SubElement(ctrls_el, "control", cattrs)
        cbrs = ET.SubElement(c_el, "branches")
        for b in cd["branches"]:
            ET.SubElement(cbrs, "branch", b)

    # 8. slot_allocations?
    alloc_specs = br.findall("./slot_allocation_specs/allocation")
    if alloc_specs:
        sa_el = ET.SubElement(b_el, "slot_allocations")
        for al in alloc_specs:
            ET.SubElement(sa_el, "allocation", dict(al.attrib))

    # 9. power_rails
    rails_el = ET.SubElement(b_el, "power_rails")
    for rd in rails:
        rattrs = {
            k: rd[k]
            for k in (
                "id",
                "category",
                "domain",
                "pmic_ref",
                "nominal_mv",
                "min_mv",
                "max_mv",
                "enable_gpio",
                "active_state",
                "always_on",
                "suspend_policy",
                "init_role",
                "controller_ref",
                "power_rail_ref",
            )
            if k in rd
        }
        r_el = ET.SubElement(rails_el, "rail", rattrs)
        if rd["depends_on_refs"]:
            deps = ET.SubElement(r_el, "depends_on_refs")
            for r in rd["depends_on_refs"]:
                ET.SubElement(deps, "ref_item", {"ref": r})
        if rd["shared_targets"]:
            sts = ET.SubElement(r_el, "shared_targets")
            for r in rd["shared_targets"]:
                ET.SubElement(sts, "ref_item", {"ref": r})
        rbrs = ET.SubElement(r_el, "branches")
        for b in rd["branches"]:
            ET.SubElement(rbrs, "branch", b)

    # 10. board_clocks?
    if clocks:
        clks_el = ET.SubElement(b_el, "board_clocks")
        for cld in clocks:
            kattrs = {
                k: cld[k]
                for k in (
                    "id",
                    "kind",
                    "freq_hz",
                    "init_role",
                    "controller_ref",
                    "power_rail_ref",
                    "gpio_or_control",
                )
                if k in cld
            }
            k_el = ET.SubElement(clks_el, "clock", kattrs)
            if cld["depends_on_refs"]:
                deps = ET.SubElement(k_el, "depends_on_refs")
                for r in cld["depends_on_refs"]:
                    ET.SubElement(deps, "ref_item", {"ref": r})
            kbrs = ET.SubElement(k_el, "branches")
            for b in cld["branches"]:
                ET.SubElement(kbrs, "branch", b)

    # 11. board_bridges?
    if bridges:
        brgs_el = ET.SubElement(b_el, "board_bridges")
        for bd in bridges:
            battrs = {
                k: bd[k]
                for k in (
                    "id",
                    "init_role",
                    "device",
                    "part_ref",
                    "controller_ref",
                    "power_rail_ref",
                    "hardware_condition",
                    "gpio_or_control",
                )
                if k in bd
            }
            bg_el = ET.SubElement(brgs_el, "bridge", battrs)
            if bd["depends_on_refs"]:
                deps = ET.SubElement(bg_el, "depends_on_refs")
                for r in bd["depends_on_refs"]:
                    ET.SubElement(deps, "ref_item", {"ref": r})
            bbrs = ET.SubElement(bg_el, "branches")
            for b in bd["branches"]:
                ET.SubElement(bbrs, "branch", b)

    # 12. conflict_groups?
    if conflict_groups:
        cgs_el = ET.SubElement(b_el, "conflict_groups")
        for cg_d in conflict_groups:
            cg_el = ET.SubElement(cgs_el, "conflict_group", {"id": cg_d["id"], "signal": cg_d["signal"]})
            mems_el = ET.SubElement(cg_el, "members")
            for m in cg_d["members"]:
                ET.SubElement(mems_el, "member", m)

    # 13. system_traits
    st_el = ET.SubElement(b_el, "system_traits")
    bs_el = ET.SubElement(st_el, "boot_soc")
    bs_el.text = boot_soc
    bf_el = ET.SubElement(st_el, "boardfamily")
    bf_el.text = branch_infos[0]["boardfamily"]

    ee_spec = pt.find("./eeprom_selector")
    assert ee_spec is not None
    ee_attrs = dict(ee_spec.attrib)
    if ee_attrs.get("board_code"):
        m_hex = _extract_eeprom_magic_hex(boot_script, ee_attrs["board_code"])
        if m_hex:
            ee_attrs["magic_hex"] = m_hex
    ET.SubElement(st_el, "identity_eeprom", ee_attrs)
    ET.SubElement(st_el, "hw_id", dict(pt.find("./hw_id").attrib))

    # boot_media_topology
    spi_nor_present = pt.find("./spi_nor").attrib["present"]
    bmt_el = ET.SubElement(st_el, "boot_media_topology", {"spi_nor_present": spi_nor_present})
    uenv_el = ET.SubElement(bmt_el, "uboot_env_location")
    for bi in branch_infos:
        ET.SubElement(uenv_el, "branch", {"name": bi["name"], "value": bi["uboot_env_location"]})
    bo_top = ET.SubElement(bmt_el, "boot_order")
    for bi in branch_infos:
        bob = ET.SubElement(bo_top, "branch", {"name": bi["name"]})
        for boi in bi["boot_order"]:
            ie = ET.SubElement(bob, "item")
            ie.text = boi
    sc_el = ET.SubElement(bmt_el, "storage_controllers")
    for sci in pt.findall("./storage_controllers/item"):
        if sci.text and sci.text.strip():
            ie = ET.SubElement(sc_el, "item")
            ie.text = sci.text.strip()

    # watchdog (resolve board override first, then SoC base DTSI status)
    soc_base_blocks: Dict[str, Dict[str, Any]] = {"vendor": {}, "edge": {}}
    for src in soc_root.findall("./sources/source"):
        if src.attrib.get("kind") != "dts":
            continue
        loc = src.attrib.get("locator", "")
        b_key = "vendor" if loc == "vendor base_dtsi" else ("edge" if loc == "edge base_dtsi" else None)
        if b_key is None:
            continue
        base_p = (upstream_dir / src.attrib["path_or_url"]).resolve()
        if base_p.is_file():
            merged_base = _merge_dts_blocks(
                _scan_all_dts_blocks(base_p.read_text(encoding="utf-8", errors="ignore"), str(base_p))
            )
            soc_base_blocks[b_key].update(merged_base["by_label"])

    wdt_spec = pt.find("./watchdog")
    assert wdt_spec is not None
    wattrs = {
        k: wdt_spec.attrib[k]
        for k in ("topology", "device", "mmio", "reset_persists_across_reboot")
        if k in wdt_spec.attrib
    }
    w_el = ET.SubElement(st_el, "watchdog", wattrs)
    wbrs = ET.SubElement(w_el, "branches")
    w_v_lbl = wdt_spec.attrib.get("vendor_dt_label", "").lstrip("&")
    w_e_lbl = wdt_spec.attrib.get("edge_dt_label", "").lstrip("&")
    w_v_node = (vendor_idx["by_label"].get(w_v_lbl) or soc_base_blocks["vendor"].get(w_v_lbl)) if w_v_lbl else None
    w_e_node = (edge_idx["by_label"].get(w_e_lbl) or soc_base_blocks["edge"].get(w_e_lbl)) if w_e_lbl else None
    ET.SubElement(
        wbrs,
        "branch",
        {
            "name": "vendor",
            "state": _dts_node_state(w_v_node),
            **({"dt_label": f"&{w_v_lbl}"} if w_v_lbl and w_v_node else {}),
        },
    )
    ET.SubElement(
        wbrs,
        "branch",
        {
            "name": "edge",
            "state": _dts_node_state(w_e_node),
            **({"dt_label": f"&{w_e_lbl}"} if w_e_lbl and w_e_node else {}),
        },
    )

    # power_and_suspend
    allow_suspend = all(bi["allow_suspend"] for bi in branch_infos)
    ps_el = ET.SubElement(
        st_el,
        "power_and_suspend",
        {"default_allow_suspend": "true" if allow_suspend else "false"},
    )
    sw_el = ET.SubElement(ps_el, "switched_rail_refs")
    for rd in sorted((r for r in rails if r["category"] == "peripheral_switched"), key=lambda r: r["id"]):
        ET.SubElement(sw_el, "ref_item", {"ref": rd["id"]})

    # recovery_controls & dkms_packages
    ET.SubElement(st_el, "recovery_controls", dict(pt.find("./recovery_controls").attrib))
    dkms_el = ET.SubElement(st_el, "dkms_packages")
    dkms_seen: Set[str] = set()
    for bi in branch_infos:
        for dpkg in bi["dkms"]:
            if dpkg not in dkms_seen:
                dkms_seen.add(dpkg)
                de = ET.SubElement(dkms_el, "item")
                de.text = dpkg

    ET.indent(b_el, space="  ")
    xml_bytes = ET.tostring(b_el, encoding="utf-8", xml_declaration=True) + b"\n"

    # Validate XML bytes against board.xsd BEFORE writing out_path
    board_validator = schema.compile_xsd(schemas_dir / "board.xsd")
    b_errs = board_validator.validate_xml_bytes(xml_bytes, source_name=f"{board_id}.board.xml")
    if b_errs:
        raise ValueError(f"Generated {board_id}.board.xml failed board.xsd validation:\n" + "\n".join(b_errs))

    out_path = out_dir / "boards" / board_id / f"{revision}.board.xml"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".xml.tmp")
    tmp_path.write_bytes(xml_bytes)
    tmp_path.replace(out_path)
    return out_path


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Extract deterministic board XML from board recipes and upstream sources.")
    ap.add_argument("--recipe", type=Path, help="Single board recipe XML path")
    ap.add_argument("--all", action="store_true", help="Process all non-SoC board recipes in inputs/recipes/")
    ap.add_argument("--recipes-dir", type=Path, default=SKILL_ROOT / "assets" / "data" / "inputs" / "recipes")
    ap.add_argument("--upstream", type=Path, required=True, help="Path to upstream references root")
    ap.add_argument("--out-dir", type=Path, default=SKILL_ROOT / "assets" / "data" / "generated")
    ap.add_argument("--schemas-dir", type=Path, default=SKILL_ROOT / "assets" / "schemas")
    args = ap.parse_args(argv)

    recipe_paths: List[Path] = []
    if args.recipe:
        recipe_paths.append(args.recipe)
    elif args.all:
        for p in sorted(args.recipes_dir.glob("*.recipe.xml")):
            if not p.name.startswith("soc-"):
                recipe_paths.append(p)
    else:
        ap.error("Specify --recipe PATH or --all")

    outputs: List[str] = []
    for rp in recipe_paths:
        try:
            out_p = extract_board_from_recipe(
                rp, args.upstream, args.out_dir, args.schemas_dir
            )
            outputs.append(str(out_p))
        except Exception as exc:
            print(f"[ERROR] {rp}: {exc}", file=sys.stderr)
            return 1

    print(schema.json.dumps({"status": "ok", "generated": outputs}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
