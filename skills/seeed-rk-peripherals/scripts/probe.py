#!/usr/bin/env python3
"""Standalone, read-only target-board probe collector for seeed-rk-peripherals v2.0.0.

Pure Python >= 3.11 standard library only:
- Zero intra-package imports and zero static catalog reads.
- Zero hardcoded board IDs, SoC names, or I2C EEPROM addresses.
- Supports direct execution, cli.py delegation, and `ssh <board> python3 - < scripts/probe.py`.
- Checks /proc/device-tree/compatible before executing any system command.
- Uses shell=False exclusively over ALLOWED_PROBE_COMMANDS within --timeout.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

SCHEMA_VERSION = "2.0.0"

ALLOWED_PROBE_COMMANDS = frozenset({"uname", "dpkg-query", "findmnt", "lsmod"})

_TARGET_PACKAGES: Tuple[str, ...] = (
    "alsa-utils",
    "armbian-firmware",
    "can-utils",
    "device-tree-compiler",
    "gpiod",
    "i2c-tools",
    "libgpiod2",
    "libgpiod3",
    "python3",
    "v4l-utils",
)

_I2C_BUS_RE = re.compile(r"^i2c-\d+$")
_DRM_ACCEL_RE = re.compile(r"^(card\d+|renderD\d+|accel\d+)$")


class _ProbeArgError(Exception):
    """Raised when CLI argument parsing fails so stdout emits structured JSON."""


class _JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise _ProbeArgError(message)


def _wrap(value: Any, state: str, source: str) -> Dict[str, Any]:
    return {"value": value, "state": state, "source": source}


def _skipped_host_mismatch() -> Dict[str, Any]:
    return _wrap(None, "unknown", "skipped:host_mismatch")


def _root_path(root: Path, rel: str) -> Path:
    return root / rel.lstrip("/")


def _to_target_path(path: Path, root: Path) -> str:
    """Resolve symlinks under root and return a target-rooted POSIX path."""
    try:
        resolved_root = root.resolve()
        resolved_path = path.resolve()
        if resolved_root == Path("/"):
            return resolved_path.as_posix()
        rel = resolved_path.relative_to(resolved_root)
        return "/" + rel.as_posix()
    except (OSError, ValueError):
        try:
            rel = path.relative_to(root)
            return "/" + rel.as_posix()
        except ValueError:
            return path.as_posix()


def _read_text_field(
    root: Path,
    rel: str,
    *,
    strip_nul: bool = True,
) -> Dict[str, Any]:
    source = "/" + rel.lstrip("/")
    p = _root_path(root, rel)
    try:
        raw = p.read_bytes()
    except FileNotFoundError:
        return _wrap(None, "not_present", source)
    except NotADirectoryError:
        return _wrap(None, "not_present", source)
    except PermissionError:
        return _wrap(None, "permission_denied", source)
    except OSError:
        return _wrap(None, "unknown", source)

    text = raw.decode("utf-8", errors="replace")
    if strip_nul:
        text = text.replace("\x00", "")
    return _wrap(text.strip(), "observed", source)


def _read_compatible(root: Path) -> Tuple[Dict[str, Any], bool]:
    source = "/proc/device-tree/compatible"
    p = _root_path(root, "proc/device-tree/compatible")
    try:
        raw = p.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return _wrap(None, "not_present", source), False
    except PermissionError:
        return _wrap(None, "permission_denied", source), False
    except OSError:
        return _wrap(None, "unknown", source), False

    entries = [
        chunk.decode("utf-8", errors="replace").strip()
        for chunk in raw.split(b"\x00")
        if chunk.strip(b"\x00\r\n\t ")
    ]
    if not entries:
        return _wrap([], "unknown", source), False
    return _wrap(entries, "observed", source), True


def _parse_kv_file(root: Path, rel: str) -> Dict[str, Any]:
    source = "/" + rel.lstrip("/")
    p = _root_path(root, rel)
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except (FileNotFoundError, NotADirectoryError):
        return _wrap(None, "not_present", source)
    except PermissionError:
        return _wrap(None, "permission_denied", source)
    except OSError:
        return _wrap(None, "unknown", source)

    parsed: Dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        key = k.strip()
        val = v.strip()
        if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
            val = val[1:-1]
        if key:
            parsed[key] = val
    return _wrap(parsed, "observed", source)


def _run_whitelisted(
    cmd: List[str],
    timeout: int,
    runner: Optional[Callable[..., Any]] = None,
) -> Tuple[Optional[int], str, str, Optional[str]]:
    if not cmd or cmd[0] not in ALLOWED_PROBE_COMMANDS:
        raise ValueError(f"Command {cmd!r} is outside ALLOWED_PROBE_COMMANDS")
    try:
        if runner is not None:
            res = runner(cmd, timeout)
            if isinstance(res, tuple):
                rc, out, err = res
                return int(rc), str(out or ""), str(err or ""), None
            return int(res.returncode), str(res.stdout or ""), str(res.stderr or ""), None
        cp = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
            check=False,
        )
        return cp.returncode, cp.stdout, cp.stderr, None
    except FileNotFoundError:
        return None, "", "", "tool_missing"
    except PermissionError:
        return None, "", "", "permission_denied"
    except subprocess.TimeoutExpired:
        return None, "", "", "unknown"
    except OSError:
        return None, "", "", "unknown"


def _collect_nvmem_devices(root: Path) -> Dict[str, Any]:
    base_source = "/sys/bus/nvmem/devices"
    base_dir = _root_path(root, "sys/bus/nvmem/devices")
    if not base_dir.exists():
        return _wrap([], "not_present", base_source)
    try:
        entries = sorted(base_dir.iterdir(), key=lambda p: p.name)
    except PermissionError:
        return _wrap(None, "permission_denied", base_source)
    except OSError:
        return _wrap(None, "unknown", base_source)

    items: List[Dict[str, Any]] = []
    any_observed = False
    any_denied = False
    first_source = base_source

    for entry in entries:
        nvmem_file = entry / "nvmem"
        if not nvmem_file.exists():
            continue
        sysfs_path = f"{base_source}/{entry.name}/nvmem"
        resolved_path = _to_target_path(nvmem_file, root)
        try:
            with nvmem_file.open("rb") as fh:
                raw = fh.read(64)
            any_observed = True
            if first_source == base_source:
                first_source = sysfs_path
            c_part = raw.split(b"\x00", 1)[0]
            ascii_str = "".join(chr(b) for b in c_part if 32 <= b < 127)
            items.append(
                {
                    "device": entry.name,
                    "sysfs_path": sysfs_path,
                    "resolved_path": resolved_path,
                    "ascii": ascii_str,
                    "hex_prefix": raw[:16].hex(),
                }
            )
        except PermissionError:
            any_denied = True
            items.append(
                {
                    "device": entry.name,
                    "sysfs_path": sysfs_path,
                    "resolved_path": resolved_path,
                    "state": "permission_denied",
                }
            )
        except OSError:
            items.append(
                {
                    "device": entry.name,
                    "sysfs_path": sysfs_path,
                    "resolved_path": resolved_path,
                    "state": "unknown",
                }
            )

    if not items:
        return _wrap([], "observed", base_source)
    if any_observed:
        return _wrap(items, "observed", first_source)
    if any_denied:
        return _wrap(items, "permission_denied", base_source)
    return _wrap(items, "unknown", base_source)


def _check_file_readability(p: Path) -> Tuple[bool, bool, Optional[str]]:
    """Return (present, readable, failure_state) without dumping file contents."""
    if not p.exists():
        return False, False, "not_present"
    try:
        with p.open("rb") as fh:
            fh.read(16)
        return True, True, None
    except PermissionError:
        return True, False, "permission_denied"
    except OSError:
        return True, False, "unknown"


def _collect_kernel_config(root: Path, kernel_release: Optional[str]) -> Dict[str, Any]:
    proc_path = _root_path(root, "proc/config.gz")
    proc_present, proc_readable, proc_err = _check_file_readability(proc_path)

    boot_rel = f"boot/config-{kernel_release}" if kernel_release else None
    boot_path_str = f"/{boot_rel}" if boot_rel else None
    boot_present = False
    boot_readable = False
    boot_err: Optional[str] = None
    if boot_rel:
        boot_present, boot_readable, boot_err = _check_file_readability(_root_path(root, boot_rel))

    payload: Dict[str, Any] = {
        "proc_config_gz_present": proc_present,
        "proc_config_gz_readable": proc_readable,
        "boot_config_path": boot_path_str,
        "boot_config_present": boot_present,
        "boot_config_readable": boot_readable,
        "readable": bool(proc_readable or boot_readable),
    }

    if proc_readable:
        return _wrap(payload, "observed", "/proc/config.gz")
    if boot_readable and boot_path_str:
        return _wrap(payload, "observed", boot_path_str)
    if proc_err == "permission_denied" or boot_err == "permission_denied":
        src = "/proc/config.gz" if proc_err == "permission_denied" else (boot_path_str or "/proc/config.gz")
        return _wrap(payload, "permission_denied", src)
    if not proc_present and not boot_present:
        return _wrap(payload, "not_present", "/proc/config.gz")
    return _wrap(payload, "unknown", "/proc/config.gz")


def _collect_dt_symbols(root: Path) -> Dict[str, Any]:
    source = "/proc/device-tree/__symbols__"
    sym_dir = _root_path(root, "proc/device-tree/__symbols__")
    try:
        if sym_dir.is_dir():
            return _wrap(True, "observed", source)
        if _root_path(root, "proc/device-tree").is_dir():
            return _wrap(False, "not_present", source)
        return _wrap(None, "not_present", source)
    except PermissionError:
        return _wrap(None, "permission_denied", source)
    except OSError:
        return _wrap(None, "unknown", source)


def _collect_user_overlays(root: Path) -> Dict[str, Any]:
    source = "/boot/overlay-user"
    ov_dir = _root_path(root, "boot/overlay-user")
    if not ov_dir.exists():
        return _wrap([], "not_present", source)
    try:
        dtbos = [p.name for p in sorted(ov_dir.iterdir(), key=lambda x: x.name) if p.is_file() and p.suffix == ".dtbo"]
        return _wrap(dtbos, "observed", source)
    except PermissionError:
        return _wrap(None, "permission_denied", source)
    except OSError:
        return _wrap(None, "unknown", source)


def _read_optional_str(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").replace("\x00", "").strip()
    except OSError:
        return None


def _read_optional_int(path: Path) -> Optional[int]:
    raw = _read_optional_str(path)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _collect_i2c_nodes(root: Path) -> Dict[str, Any]:
    source = "/sys/bus/i2c/devices"
    base = _root_path(root, "sys/bus/i2c/devices")
    if not base.exists():
        return _wrap([], "not_present", source)
    try:
        entries = sorted(base.iterdir(), key=lambda p: p.name)
    except PermissionError:
        return _wrap(None, "permission_denied", source)
    except OSError:
        return _wrap(None, "unknown", source)

    items: List[Dict[str, Any]] = []
    for entry in entries:
        if not _I2C_BUS_RE.match(entry.name):
            continue
        item: Dict[str, Any] = {
            "bus": entry.name,
            "sysfs_path": _to_target_path(entry, root),
        }
        name = _read_optional_str(entry / "name")
        if name is not None:
            item["name"] = name
        items.append(item)
    return _wrap(items, "observed", source)


def _collect_spi_nodes(root: Path) -> Dict[str, Any]:
    source = "/sys/class/spi_master"
    base = _root_path(root, "sys/class/spi_master")
    if not base.exists():
        return _wrap([], "not_present", source)
    try:
        entries = sorted(base.iterdir(), key=lambda p: p.name)
    except PermissionError:
        return _wrap(None, "permission_denied", source)
    except OSError:
        return _wrap(None, "unknown", source)

    items = [
        {
            "controller": entry.name,
            "sysfs_path": _to_target_path(entry, root),
        }
        for entry in entries
    ]
    return _wrap(items, "observed", source)


def _collect_gpiochips(root: Path) -> Dict[str, Any]:
    source = "/sys/bus/gpio/devices"
    base = _root_path(root, "sys/bus/gpio/devices")
    if not base.exists():
        return _wrap([], "not_present", source)
    try:
        entries = sorted(base.iterdir(), key=lambda p: p.name)
    except PermissionError:
        return _wrap(None, "permission_denied", source)
    except OSError:
        return _wrap(None, "unknown", source)

    items: List[Dict[str, Any]] = []
    for entry in entries:
        if not entry.name.startswith("gpiochip"):
            continue
        item: Dict[str, Any] = {
            "chip": entry.name,
            "sysfs_path": _to_target_path(entry, root),
        }
        lbl = _read_optional_str(entry / "label")
        if lbl is not None:
            item["label"] = lbl
        ngpio = _read_optional_int(entry / "ngpio")
        if ngpio is not None:
            item["ngpio"] = ngpio
        items.append(item)
    return _wrap(items, "observed", source)


def _collect_tty_nodes(root: Path) -> Dict[str, Any]:
    source = "/sys/class/tty"
    base = _root_path(root, "sys/class/tty")
    if not base.exists():
        return _wrap([], "not_present", source)
    try:
        entries = sorted(base.iterdir(), key=lambda p: p.name)
    except PermissionError:
        return _wrap(None, "permission_denied", source)
    except OSError:
        return _wrap(None, "unknown", source)

    items: List[Dict[str, Any]] = []
    for entry in entries:
        dev_link = entry / "device"
        if not dev_link.exists():
            continue
        items.append(
            {
                "tty": entry.name,
                "device_path": _to_target_path(dev_link, root),
            }
        )
    return _wrap(items, "observed", source)


def _collect_video_media_nodes(root: Path) -> Dict[str, Any]:
    source = "/sys/class/video4linux"
    base = _root_path(root, "sys/class/video4linux")
    if not base.exists():
        return _wrap([], "not_present", source)
    try:
        entries = sorted(base.iterdir(), key=lambda p: p.name)
    except PermissionError:
        return _wrap(None, "permission_denied", source)
    except OSError:
        return _wrap(None, "unknown", source)

    items: List[Dict[str, Any]] = []
    for entry in entries:
        item: Dict[str, Any] = {"node": entry.name}
        name = _read_optional_str(entry / "name")
        if name is not None:
            item["name"] = name
        dev_link = entry / "device"
        if dev_link.exists():
            item["device_path"] = _to_target_path(dev_link, root)
        else:
            item["device_path"] = _to_target_path(entry, root)
        items.append(item)
    return _wrap(items, "observed", source)


def _collect_net_nodes(root: Path) -> Dict[str, Any]:
    source = "/sys/class/net"
    base = _root_path(root, "sys/class/net")
    if not base.exists():
        return _wrap([], "not_present", source)
    try:
        entries = sorted(base.iterdir(), key=lambda p: p.name)
    except PermissionError:
        return _wrap(None, "permission_denied", source)
    except OSError:
        return _wrap(None, "unknown", source)

    items: List[Dict[str, Any]] = []
    for entry in entries:
        dev_link = entry / "device"
        if not dev_link.exists():
            continue
        items.append(
            {
                "iface": entry.name,
                "operstate": _read_optional_str(entry / "operstate") or "unknown",
                "device_path": _to_target_path(dev_link, root),
            }
        )
    return _wrap(items, "observed", source)


def _collect_devfreq(root: Path) -> Dict[str, Any]:
    source = "/sys/class/devfreq"
    base = _root_path(root, "sys/class/devfreq")
    if not base.exists():
        return _wrap([], "not_present", source)
    try:
        entries = sorted(base.iterdir(), key=lambda p: p.name)
    except PermissionError:
        return _wrap(None, "permission_denied", source)
    except OSError:
        return _wrap(None, "unknown", source)

    items: List[Dict[str, Any]] = []
    for entry in entries:
        item: Dict[str, Any] = {
            "device": entry.name,
            "sysfs_path": _to_target_path(entry, root),
        }
        dev_link = entry / "device"
        if dev_link.exists():
            item["device_path"] = _to_target_path(dev_link, root)
        for key, fname in (
            ("cur_freq_hz", "cur_freq"),
            ("min_freq_hz", "min_freq"),
            ("max_freq_hz", "max_freq"),
        ):
            val = _read_optional_int(entry / fname)
            if val is not None:
                item[key] = val
        avail_raw = _read_optional_str(entry / "available_frequencies")
        if avail_raw:
            freqs: List[int] = []
            for tok in avail_raw.split():
                try:
                    freqs.append(int(tok))
                except ValueError:
                    pass
            item["available_frequencies_hz"] = freqs
        gov = _read_optional_str(entry / "governor")
        if gov is not None:
            item["governor"] = gov
        items.append(item)
    return _wrap(items, "observed", source)


def _parse_uevent(path: Path) -> Dict[str, str]:
    raw = _read_optional_str(path)
    if not raw:
        return {}
    out: Dict[str, str] = {}
    for line in raw.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _collect_drm_accel(root: Path) -> Dict[str, Any]:
    subsystems = (("drm", "sys/class/drm"), ("accel", "sys/class/accel"))
    present_sources: List[str] = []
    items: List[Dict[str, Any]] = []
    any_denied = False

    for sub_name, rel in subsystems:
        base = _root_path(root, rel)
        if not base.exists():
            continue
        present_sources.append("/" + rel)
        try:
            entries = sorted(base.iterdir(), key=lambda p: p.name)
        except PermissionError:
            any_denied = True
            continue
        except OSError:
            continue

        for entry in entries:
            if not _DRM_ACCEL_RE.match(entry.name):
                continue
            dev_link = entry / "device"
            if not dev_link.exists():
                continue
            uev = _parse_uevent(dev_link / "uevent")
            item: Dict[str, Any] = {
                "subsystem": sub_name,
                "node": entry.name,
                "device_path": _to_target_path(dev_link, root),
            }
            if uev.get("DRIVER"):
                item["driver"] = uev["DRIVER"]
            if uev.get("OF_COMPATIBLE_0"):
                item["compatible"] = uev["OF_COMPATIBLE_0"]
            items.append(item)

    if not present_sources:
        return _wrap([], "not_present", "/sys/class/drm")
    src = ",".join(present_sources)
    if any_denied and not items:
        return _wrap(None, "permission_denied", src)
    return _wrap(items, "observed", src)


def _collect_regulators(root: Path) -> Dict[str, Any]:
    source = "/sys/class/regulator"
    base = _root_path(root, "sys/class/regulator")
    if not base.exists():
        return _wrap([], "not_present", source)
    try:
        entries = sorted(base.iterdir(), key=lambda p: p.name)
    except PermissionError:
        return _wrap(None, "permission_denied", source)
    except OSError:
        return _wrap(None, "unknown", source)

    items: List[Dict[str, Any]] = []
    for entry in entries:
        if not entry.name.startswith("regulator."):
            continue
        item: Dict[str, Any] = {
            "regulator": entry.name,
            "sysfs_path": _to_target_path(entry, root),
        }
        name = _read_optional_str(entry / "name")
        if name is not None:
            item["name"] = name
        for key, fname in (
            ("microvolts", "microvolts"),
            ("min_microvolts", "min_microvolts"),
            ("max_microvolts", "max_microvolts"),
        ):
            val = _read_optional_int(entry / fname)
            if val is not None:
                item[key] = val
        st = _read_optional_str(entry / "state")
        if st is not None:
            item["state"] = st
        rtype = _read_optional_str(entry / "type")
        if rtype is not None:
            item["type"] = rtype
        items.append(item)
    return _wrap(items, "observed", source)


def _collect_packages(timeout: int, runner: Optional[Callable[..., Any]]) -> Dict[str, Any]:
    source = "dpkg-query -W"
    cmd = ["dpkg-query", "-W", "-f=${Package}\t${Version}\n", *_TARGET_PACKAGES]
    rc, out, _err, fail_state = _run_whitelisted(cmd, timeout, runner=runner)
    if fail_state is not None:
        return _wrap(None, fail_state, source)
    versions: Dict[str, str] = {}
    for line in out.splitlines():
        s = line.strip()
        if not s:
            continue
        if "\t" in s:
            pkg, ver = s.split("\t", 1)
        else:
            parts = s.split(None, 1)
            if len(parts) != 2:
                continue
            pkg, ver = parts
        pkg = pkg.strip()
        ver = ver.strip()
        if pkg and ver:
            versions[pkg] = ver
    if rc != 0 and not versions:
        return _wrap({}, "observed", source)
    return _wrap(versions, "observed", source)


def collect_probe_snapshot(
    timeout: int = 10,
    *,
    _root: Path | str = Path("/"),
    _runner: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Collect a read-only probe snapshot conforming to probe-snapshot.schema.json 2.0.0."""
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        raise ValueError(f"--timeout must be a positive integer, got {timeout!r}")

    root = Path(_root)
    collected_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    compat_wrapped, is_dt_target = _read_compatible(root)

    if not is_dt_target:
        skipped = _skipped_host_mismatch
        return {
            "schema_version": SCHEMA_VERSION,
            "status": "host_mismatch",
            "collected_at": collected_at,
            "identity": {
                "compatible": compat_wrapped,
                "model": skipped(),
                "nvmem_devices": skipped(),
            },
            "os_and_image": {
                "kernel_release": skipped(),
                "armbian_release": skipped(),
                "armbian_image_release": skipped(),
                "kernel_config": skipped(),
            },
            "boot_and_storage": {
                "cmdline": skipped(),
                "root_source": skipped(),
                "mounts": skipped(),
                "armbian_env": skipped(),
            },
            "devicetree_and_drivers": {
                "fdt_model": skipped(),
                "dt_symbols_present": skipped(),
                "user_overlays_installed": skipped(),
                "loaded_modules": skipped(),
            },
            "controller_nodes": {
                "i2c": skipped(),
                "spi": skipped(),
                "gpiochips": skipped(),
                "tty": skipped(),
                "video_media": skipped(),
                "net": skipped(),
            },
            "internal_modules": {
                "devfreq": skipped(),
                "drm_accel": skipped(),
                "regulators": skipped(),
            },
            "packages": {
                "versions": skipped(),
            },
        }

    # Target confirmed via /proc/device-tree/compatible; collect read-only facts
    model_wrapped = _read_text_field(root, "proc/device-tree/model")
    nvmem_wrapped = _collect_nvmem_devices(root)

    rc_uname, out_uname, _err_uname, fail_uname = _run_whitelisted(["uname", "-r"], timeout, runner=_runner)
    if fail_uname is not None:
        krel_wrapped = _wrap(None, fail_uname, "uname -r")
    elif rc_uname == 0:
        krel_wrapped = _wrap(out_uname.strip(), "observed", "uname -r")
    else:
        krel_wrapped = _wrap(None, "unknown", "uname -r")

    krel_val = krel_wrapped["value"] if krel_wrapped["state"] == "observed" and isinstance(krel_wrapped["value"], str) else None
    armbian_rel_wrapped = _parse_kv_file(root, "etc/armbian-release")
    armbian_img_wrapped = _parse_kv_file(root, "etc/armbian-image-release")
    kconfig_wrapped = _collect_kernel_config(root, krel_val)

    cmdline_wrapped = _read_text_field(root, "proc/cmdline", strip_nul=False)

    rc_rs, out_rs, _err_rs, fail_rs = _run_whitelisted(["findmnt", "-n", "-o", "SOURCE", "/"], timeout, runner=_runner)
    if fail_rs is not None:
        root_src_wrapped = _wrap(None, fail_rs, "findmnt -n -o SOURCE /")
    elif rc_rs == 0:
        root_src_wrapped = _wrap(out_rs.strip(), "observed", "findmnt -n -o SOURCE /")
    else:
        root_src_wrapped = _wrap(None, "unknown", "findmnt -n -o SOURCE /")

    rc_mnt, out_mnt, _err_mnt, fail_mnt = _run_whitelisted(
        ["findmnt", "-n", "-l", "-o", "TARGET,SOURCE,FSTYPE"],
        timeout,
        runner=_runner,
    )
    if fail_mnt is not None:
        mounts_wrapped = _wrap(None, fail_mnt, "findmnt -n -l -o TARGET,SOURCE,FSTYPE")
    elif rc_mnt == 0:
        mounts_list: List[Dict[str, str]] = []
        for line in out_mnt.splitlines():
            parts = line.split(None, 2)
            if len(parts) == 3:
                mounts_list.append({"target": parts[0], "source": parts[1], "fstype": parts[2]})
        mounts_wrapped = _wrap(mounts_list, "observed", "findmnt -n -l -o TARGET,SOURCE,FSTYPE")
    else:
        mounts_wrapped = _wrap(None, "unknown", "findmnt -n -l -o TARGET,SOURCE,FSTYPE")

    armbian_env_wrapped = _parse_kv_file(root, "boot/armbianEnv.txt")

    dt_symbols_wrapped = _collect_dt_symbols(root)
    user_ovs_wrapped = _collect_user_overlays(root)

    rc_lsmod, out_lsmod, _err_lsmod, fail_lsmod = _run_whitelisted(["lsmod"], timeout, runner=_runner)
    if fail_lsmod is not None:
        lsmod_wrapped = _wrap(None, fail_lsmod, "lsmod")
    elif rc_lsmod == 0:
        mods: List[str] = []
        for line in out_lsmod.splitlines():
            parts = line.split()
            if not parts or parts[0] == "Module":
                continue
            mods.append(parts[0])
        lsmod_wrapped = _wrap(mods, "observed", "lsmod")
    else:
        lsmod_wrapped = _wrap(None, "unknown", "lsmod")

    return {
        "schema_version": SCHEMA_VERSION,
        "status": "ok",
        "collected_at": collected_at,
        "identity": {
            "compatible": compat_wrapped,
            "model": model_wrapped,
            "nvmem_devices": nvmem_wrapped,
        },
        "os_and_image": {
            "kernel_release": krel_wrapped,
            "armbian_release": armbian_rel_wrapped,
            "armbian_image_release": armbian_img_wrapped,
            "kernel_config": kconfig_wrapped,
        },
        "boot_and_storage": {
            "cmdline": cmdline_wrapped,
            "root_source": root_src_wrapped,
            "mounts": mounts_wrapped,
            "armbian_env": armbian_env_wrapped,
        },
        "devicetree_and_drivers": {
            "fdt_model": model_wrapped,
            "dt_symbols_present": dt_symbols_wrapped,
            "user_overlays_installed": user_ovs_wrapped,
            "loaded_modules": lsmod_wrapped,
        },
        "controller_nodes": {
            "i2c": _collect_i2c_nodes(root),
            "spi": _collect_spi_nodes(root),
            "gpiochips": _collect_gpiochips(root),
            "tty": _collect_tty_nodes(root),
            "video_media": _collect_video_media_nodes(root),
            "net": _collect_net_nodes(root),
        },
        "internal_modules": {
            "devfreq": _collect_devfreq(root),
            "drm_accel": _collect_drm_accel(root),
            "regulators": _collect_regulators(root),
        },
        "packages": {
            "versions": _collect_packages(timeout, _runner),
        },
    }


def _emit_error(code: str, message: str) -> int:
    err = {
        "status": "error",
        "schema_version": SCHEMA_VERSION,
        "code": code,
        "message": message,
    }
    print(json.dumps(err, ensure_ascii=False, separators=(",", ":")))
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = _JsonArgumentParser(
        prog="probe.py",
        description="Read-only target-board hardware probe collector for seeed-rk-peripherals v2.0.0",
    )
    parser.add_argument("--timeout", type=int, default=10, help="Per-command timeout in seconds (> 0)")
    parser.add_argument("--output", default=None, help="Optional file path to write JSON snapshot")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except _ProbeArgError as exc:
        return _emit_error("INVALID_ARGUMENT", str(exc))

    if args.timeout <= 0:
        return _emit_error("INVALID_ARGUMENT", f"--timeout must be > 0, got {args.timeout}")

    try:
        snapshot = collect_probe_snapshot(timeout=args.timeout)
    except ValueError as exc:
        return _emit_error("INVALID_ARGUMENT", str(exc))

    payload = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
    if args.output:
        try:
            out_path = Path(args.output)
            out_path.write_text(payload + "\n", encoding="utf-8")
        except OSError as exc:
            return _emit_error("OUTPUT_ERROR", f"Failed to write --output '{args.output}': {exc}")

    print(payload)
    return 2 if snapshot.get("status") == "host_mismatch" else 0


if __name__ == "__main__":
    raise SystemExit(main())
