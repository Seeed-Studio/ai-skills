"""Read-only target board probe for seeed-rk-peripherals.

Python 3.9+ standard library only (zero third-party imports, shell=False whitelist only).
"""

from __future__ import annotations

import datetime
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import _core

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


def _field(value: Any, state: str, source: str) -> Dict[str, Any]:
    return {"value": value, "state": state, "source": source}


def _read_bytes(path: Path) -> Tuple[Optional[bytes], str]:
    try:
        return path.read_bytes(), "observed"
    except FileNotFoundError:
        return None, "not_present"
    except PermissionError:
        return None, "permission_denied"
    except OSError:
        return None, "unknown"


def _read_null_separated_strings(path: Path) -> Tuple[Optional[List[str]], str]:
    raw, state = _read_bytes(path)
    if raw is None:
        return None, state
    vals = [p for p in (part.decode("utf-8", errors="replace").strip() for part in raw.split(b"\x00")) if p]
    return vals, "observed" if vals else "unknown"


def _read_text_file(path: Path) -> Tuple[Optional[str], str]:
    raw, state = _read_bytes(path)
    if raw is None:
        return None, state
    return raw.replace(b"\x00", b"").decode("utf-8", errors="replace").strip(), "observed"


def _parse_kv_file(path: Path) -> Tuple[Optional[Dict[str, str]], str]:
    text, state = _read_text_file(path)
    if state != "observed" or text is None:
        return None, state
    result: Dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k, v = s.split("=", 1)
            result[k.strip()] = v.strip().strip('"').strip("'")
    return result, "observed"


def _resolve_path(path: Path) -> str:
    try:
        return str(path.resolve())
    except OSError:
        return str(path)


def _iter_dir_safe(path: Path) -> Tuple[Optional[List[Path]], str]:
    if not path.is_dir():
        return None, "not_present"
    try:
        return sorted(path.iterdir()), "observed"
    except PermissionError:
        return None, "permission_denied"
    except OSError:
        return None, "unknown"


def _scan_sysfs_dir(
    root: Path, rel_path: str, item_fn: Callable[[Path], Optional[Dict[str, Any]]]
) -> Dict[str, Any]:
    source = f"/{rel_path}"
    entries, state = _iter_dir_safe(root / rel_path)
    if entries is None:
        return _field(None, state, source)
    nodes = [item for entry in entries if (item := item_fn(entry)) is not None]
    return _field(nodes, "observed", source)


def _run_whitelisted_cmd(
    argv: Sequence[str], timeout: int, runner: Optional[Callable[..., Any]] = None
) -> Tuple[Optional[str], str, int]:
    if not argv or argv[0] not in ALLOWED_PROBE_COMMANDS:
        raise ValueError(f"Command not in probe whitelist: {argv!r}")
    exec_fn = runner if runner is not None else subprocess.run
    try:
        proc = exec_fn(list(argv), shell=False, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError:
        return None, "tool_missing", -1
    except PermissionError:
        return None, "permission_denied", -1
    except (subprocess.TimeoutExpired, OSError):
        return None, "unknown", -1
    return proc.stdout, "observed", proc.returncode


def _cmd_field(
    argv: Sequence[str],
    timeout: int,
    runner: Optional[Callable[..., Any]],
    source: str,
    parse_fn: Callable[[str], Any],
    *,
    require_rc_zero: bool = True,
    fallback_fn: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    out, state, rc = _run_whitelisted_cmd(argv, timeout, runner)
    if state == "observed" and out is not None and (not require_rc_zero or rc == 0):
        val = parse_fn(out)
        if val is not None:
            return _field(val, "observed", source)
    if fallback_fn is not None:
        fb = fallback_fn(state)
        if fb is not None:
            return fb
    return _field(None, state if state != "observed" else "unknown", source)


def _is_target_compatible(compat_list: Optional[List[str]]) -> bool:
    return bool(compat_list) and any("rockchip" in e.lower() or "seeed" in e.lower() for e in compat_list)


def _host_mismatch_snapshot(
    collected_at: str, compat_vals: Optional[List[str]], compat_state: str
) -> Dict[str, Any]:
    skip = _field(None, "not_present", "skipped:host_mismatch")
    snap: Dict[str, Any] = {
        "status": "host_mismatch",
        "collected_at": collected_at,
        **{sec: {fld: skip for fld in fields} for sec, fields in _core.PROBE_SECTIONS.items()},
    }
    snap["identity"]["compatible"] = _field(compat_vals, compat_state, "/proc/device-tree/compatible")
    return snap


def _probe_eeprom_board_code(root: Path) -> Dict[str, Any]:
    candidates: List[Path] = []
    saw_perm_denied = False

    nv_entries, nv_state = _iter_dir_safe(root / "sys/bus/nvmem/devices")
    saw_perm_denied = saw_perm_denied or nv_state == "permission_denied"
    for dev in nv_entries or []:
        if any(tag in dev.name or tag in _resolve_path(dev) for tag in ("-0057", "-0050")):
            candidates.append(dev / "nvmem")

    i2c_entries, i2c_state = _iter_dir_safe(root / "sys/bus/i2c/devices")
    saw_perm_denied = saw_perm_denied or i2c_state == "permission_denied"
    for dev in i2c_entries or []:
        if dev.name.endswith(("-0057", "-0050")):
            candidates.append(dev / "eeprom")

    for path in candidates:
        try:
            if not path.exists():
                continue
            with path.open("rb") as fh:
                data = fh.read(64)
            ascii_str = "".join(chr(b) for b in data if 32 <= b < 127).strip()
            return _field({"ascii": ascii_str, "hex_prefix": data[:16].hex()}, "observed", str(path))
        except PermissionError:
            saw_perm_denied = True
        except OSError:
            continue
    return _field(None, "permission_denied" if saw_perm_denied else "not_present", "/sys/bus/nvmem/devices|i2c/eeprom")


def _scan_sysfs_gpiochips(root: Path) -> Dict[str, Any]:
    # Map resolved parent device path -> (label, ngpio) from /sys/class/gpio/gpiochip*
    # because /sys/class/gpio names chips by base (gpiochip0, gpiochip32, gpiochip493)
    # whereas /sys/bus/gpio/devices names them by chardev index (gpiochip0, gpiochip1, ...).
    class_gpio = root / "sys/class/gpio"
    class_by_dev: Dict[str, Tuple[Optional[str], Optional[int]]] = {}
    class_entries, _ = _iter_dir_safe(class_gpio)
    for centry in class_entries or []:
        if not centry.name.startswith("gpiochip") or not (centry / "device").exists():
            continue
        clabel, _ = _read_text_file(centry / "label")
        cngpio_str, _ = _read_text_file(centry / "ngpio")
        class_by_dev[_resolve_path(centry / "device")] = (
            clabel,
            int(cngpio_str) if (cngpio_str and cngpio_str.isdigit()) else None,
        )

    def _extract(entry: Path) -> Optional[Dict[str, Any]]:
        if not entry.name.startswith("gpiochip"):
            return None
        resolved = _resolve_path(entry)
        parent_resolved = str(Path(resolved).parent)
        label, _ = _read_text_file(entry / "label")
        ngpio: Optional[int] = None
        if parent_resolved in class_by_dev:
            clabel, ngpio = class_by_dev[parent_resolved]
            label = label if label is not None else clabel
        if label is None:
            label, _ = _read_text_file(class_gpio / entry.name / "label")
        info: Dict[str, Any] = {"chip": entry.name, "label": label, "sysfs_path": resolved}
        if ngpio is not None:
            info["ngpio"] = ngpio
        return info

    return _scan_sysfs_dir(root, "sys/bus/gpio/devices", _extract)


def _scan_controller_nodes(root: Path) -> Dict[str, Any]:
    return {
        "i2c": _scan_sysfs_dir(
            root,
            "sys/bus/i2c/devices",
            lambda e: {"bus": e.name, "name": _read_text_file(e / "name")[0], "sysfs_path": _resolve_path(e)}
            if e.name.startswith("i2c-")
            else None,
        ),
        "spi": _scan_sysfs_dir(
            root,
            "sys/class/spi_master",
            lambda e: {"controller": e.name, "sysfs_path": _resolve_path(e)},
        ),
        "gpiochips": _scan_sysfs_gpiochips(root),
        "tty": _scan_sysfs_dir(
            root,
            "sys/class/tty",
            lambda e: {"tty": e.name, "device_path": _resolve_path(e / "device")}
            if e.name.startswith(("ttyS", "ttyFIQ", "ttyGS", "ttyAMA", "ttyUSB", "ttyACM")) and (e / "device").exists()
            else None,
        ),
        "video_media": _scan_sysfs_dir(
            root,
            "sys/class/video4linux",
            lambda e: {"node": e.name, "name": _read_text_file(e / "name")[0]},
        ),
        "net": _scan_sysfs_dir(
            root,
            "sys/class/net",
            lambda e: {
                "iface": e.name,
                "operstate": _read_text_file(e / "operstate")[0],
                "device_path": _resolve_path(e / "device") if (e / "device").exists() else None,
            }
            if e.name != "lo"
            else None,
        ),
    }


def _parse_mounts(out: str) -> List[Dict[str, str]]:
    mounts = []
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3:
            mounts.append({"target": parts[0], "source": parts[1], "fstype": parts[2]})
    return mounts


def _parse_dpkg_versions(out: str) -> Dict[str, str]:
    pkgs: Dict[str, str] = {}
    for line in out.splitlines():
        if "\t" in line:
            name, ver = line.split("\t", 1)
            if name.strip():
                pkgs[name.strip()] = ver.strip()
    return pkgs


def collect_probe_snapshot(
    timeout: int = 10,
    *,
    _root: Path = Path("/"),
    _runner: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Collect a schema-valid read-only snapshot of a Seeed RK target board."""
    collected_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    compat_vals, compat_state = _read_null_separated_strings(_root / "proc/device-tree/compatible")
    if compat_state != "observed" or not _is_target_compatible(compat_vals):
        return _host_mismatch_snapshot(collected_at, compat_vals, compat_state)

    model_val, model_state = _read_text_file(_root / "proc/device-tree/model")

    def _osrelease_fallback(_state: str) -> Dict[str, Any]:
        kval, kstate = _read_text_file(_root / "proc/sys/kernel/osrelease")
        return _field(kval, kstate, "/proc/sys/kernel/osrelease")

    def _proc_modules_fallback(cmd_state: str) -> Dict[str, Any]:
        pmod, pstate = _read_text_file(_root / "proc/modules")
        if pstate == "observed" and pmod is not None:
            return _field([line.split()[0] for line in pmod.splitlines() if line.strip()], "observed", "/proc/modules")
        return _field(None, cmd_state if cmd_state != "observed" else pstate, "lsmod")

    kernel_field = _cmd_field(["uname", "-r"], timeout, _runner, "uname -r", lambda s: s.strip() or None, fallback_fn=_osrelease_fallback)
    root_field = _cmd_field(["findmnt", "-n", "-o", "SOURCE", "/"], timeout, _runner, "findmnt -n -o SOURCE /", lambda s: s.strip() or None)
    mounts_field = _cmd_field(["findmnt", "-n", "-l", "-o", "TARGET,SOURCE,FSTYPE"], timeout, _runner, "findmnt -n -l -o TARGET,SOURCE,FSTYPE", _parse_mounts)
    modules_field = _cmd_field(
        ["lsmod"],
        timeout,
        _runner,
        "lsmod",
        lambda s: [line.split()[0] for line in s.splitlines()[1:] if line.strip()],
        fallback_fn=_proc_modules_fallback,
    )
    packages_field = _cmd_field(
        ["dpkg-query", "-W", "-f=${Package}\t${Version}\n", *PROBE_PACKAGE_NAMES],
        timeout,
        _runner,
        "dpkg-query -W",
        _parse_dpkg_versions,
        require_rc_zero=False,
    )

    armbian_rel, armbian_rel_state = _parse_kv_file(_root / "etc/armbian-release")
    armbian_img_rel, armbian_img_state = _parse_kv_file(_root / "etc/armbian-image-release")
    cmdline_val, cmdline_state = _read_text_file(_root / "proc/cmdline")
    armbian_env, armbian_env_state = _parse_kv_file(_root / "boot/armbianEnv.txt")

    dt_sym_entries, dt_sym_state = _iter_dir_safe(_root / "proc/device-tree/__symbols__")
    if dt_sym_entries is None:
        dt_symbols_field = _field(
            False if dt_sym_state == "not_present" else None, dt_sym_state, "/proc/device-tree/__symbols__"
        )
    else:
        dt_symbols_field = _field(bool(dt_sym_entries), "observed", "/proc/device-tree/__symbols__")

    user_ov_entries, user_ov_state = _iter_dir_safe(_root / "boot/overlay-user")
    if user_ov_entries is None:
        user_overlays_field = _field(
            [] if user_ov_state == "not_present" else None, user_ov_state, "/boot/overlay-user"
        )
    else:
        user_overlays_field = _field(
            [p.name for p in user_ov_entries if p.name.endswith(".dtbo") and not p.is_dir()],
            "observed",
            "/boot/overlay-user",
        )

    return {
        "status": "ok",
        "collected_at": collected_at,
        "identity": {
            "compatible": _field(compat_vals, compat_state, "/proc/device-tree/compatible"),
            "model": _field(model_val, model_state, "/proc/device-tree/model"),
            "eeprom_board_code": _probe_eeprom_board_code(_root),
        },
        "os_and_image": {
            "kernel_release": kernel_field,
            "armbian_release": _field(armbian_rel, armbian_rel_state, "/etc/armbian-release"),
            "armbian_image_release": _field(armbian_img_rel, armbian_img_state, "/etc/armbian-image-release"),
        },
        "boot_and_storage": {
            "cmdline": _field(cmdline_val, cmdline_state, "/proc/cmdline"),
            "root_source": root_field,
            "mounts": mounts_field,
            "armbian_env": _field(armbian_env, armbian_env_state, "/boot/armbianEnv.txt"),
        },
        "devicetree_and_drivers": {
            "fdt_model": _field(model_val, model_state, "/proc/device-tree/model"),
            "dt_symbols_present": dt_symbols_field,
            "user_overlays_installed": user_overlays_field,
            "loaded_modules": modules_field,
        },
        "controller_nodes": _scan_controller_nodes(_root),
        "packages": {"versions": packages_field},
    }
