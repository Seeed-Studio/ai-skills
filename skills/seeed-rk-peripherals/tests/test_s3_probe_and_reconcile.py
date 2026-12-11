#!/usr/bin/env python3
"""S3 verification tests for scripts/probe.py, cli.py reconcile/probe, and probe AST isolation."""

from __future__ import annotations

import copy
import gzip
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, Dict, List, Tuple

TESTS_DIR = Path(__file__).resolve().parent
SKILL_DIR = TESTS_DIR.parent
SKILLS_DIR = SKILL_DIR.parent
SCRIPTS_DIR = SKILL_DIR / "scripts"
TOOLS_DIR = SCRIPTS_DIR / "tools"
ASSETS_DIR = SKILL_DIR / "assets"
SCHEMAS_DIR = ASSETS_DIR / "schemas"
SAMPLES_DIR = ASSETS_DIR / "data" / "samples"

if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import cli  # noqa: E402
import maintain  # noqa: E402
import probe  # noqa: E402
import schema  # noqa: E402

RK3576_SAMPLE = SAMPLES_DIR / "recomputer-rk3576-devkit-v1.0-vendor-probe.json"


def _write_file(p: Path, content: bytes | str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        p.write_bytes(content)
    else:
        p.write_text(content, encoding="utf-8")


def _build_mock_target_root(
    root: Path,
    *,
    eeprom_bytes: bytes = b"rk35xx00A0\x00\xff\xff\xff\xff\xff\xff",
    devfreq_cur_hz: int = 500000000,
    gpu_uv: int = 712500,
    fdtfile: str = "rockchip/rk3576-recomputer-rk3576-devkit.dtb",
    dt_symbols: bool = True,
    kconfig_present: bool = True,
) -> None:
    _write_file(root / "proc/device-tree/compatible", b"seeed,recomputer rk3576 devkit\x00rockchip,rk3576\x00")
    _write_file(root / "proc/device-tree/model", b"Seeed Studio ReComputer RK3576 Dev Kit\x00")
    if dt_symbols:
        (root / "proc/device-tree/__symbols__").mkdir(parents=True, exist_ok=True)

    _write_file(
        root / "etc/armbian-release",
        "BOARD=recomputer-rk3576-devkit\nBRANCH=vendor\nBOOT_SOC=rk3576\n",
    )
    _write_file(
        root / "etc/armbian-image-release",
        "BOARD=recomputer-rk3576-devkit\nRELEASE=trixie\n",
    )
    _write_file(root / "proc/cmdline", "rootwait console=ttyFIQ0,1500000n8 pcie_aspm=off\n")
    _write_file(
        root / "boot/armbianEnv.txt",
        f"verbosity=1\noverlay_prefix=recomputer-rk3576-devkit rk3576\nfdtfile={fdtfile}\n",
    )
    _write_file(root / "boot/overlay-user/custom-uart.dtbo", b"\xd0\x0d\xfe\xed")

    if kconfig_present:
        gz_buf = io.BytesIO()
        with gzip.GzipFile(fileobj=gz_buf, mode="wb") as gf:
            gf.write(b"CONFIG_OF_OVERLAY=n\nCONFIG_DRM_PANFROST=m\n")
        _write_file(root / "proc/config.gz", gz_buf.getvalue())

    # NVMEM EEPROM behind i2c4 (2ac70000.i2c) + an unrelated generic nvmem device
    ee_real = root / "sys/devices/platform/2ac70000.i2c/i2c-4/4-0057/4-00572"
    _write_file(ee_real / "nvmem", eeprom_bytes)
    nv_bus = root / "sys/bus/nvmem/devices"
    nv_bus.mkdir(parents=True, exist_ok=True)
    (nv_bus / "4-00572").symlink_to(ee_real)
    _write_file(root / "sys/devices/platform/2a500000.otp/nvmem0/nvmem", b"\x01\x02\x03\x04")
    (nv_bus / "rockchip-otp0").symlink_to(root / "sys/devices/platform/2a500000.otp/nvmem0")

    # I2C / SPI / GPIO / TTY / Video / Net
    i2c4_real = root / "sys/devices/platform/2ac70000.i2c/i2c-4"
    _write_file(i2c4_real / "name", "rk3x-i2c\n")
    (root / "sys/bus/i2c/devices").mkdir(parents=True, exist_ok=True)
    (root / "sys/bus/i2c/devices/i2c-4").symlink_to(i2c4_real)
    _write_file(root / "sys/bus/i2c/devices/4-0057/name", "24c256\n")  # client device, must be ignored

    spi3_real = root / "sys/devices/platform/2ad20000.spi/spi_master/spi3"
    spi3_real.mkdir(parents=True, exist_ok=True)
    (root / "sys/class/spi_master").mkdir(parents=True, exist_ok=True)
    (root / "sys/class/spi_master/spi3").symlink_to(spi3_real)

    gpio0_real = root / "sys/devices/platform/pinctrl/27320000.gpio/gpiochip0"
    _write_file(gpio0_real / "label", "gpio0\n")
    _write_file(gpio0_real / "ngpio", "32\n")
    gpio6_real = root / "sys/devices/platform/2ac70000.i2c/i2c-4/4-0021/gpiochip6"
    _write_file(gpio6_real / "label", "4-0021\n")
    _write_file(gpio6_real / "ngpio", "16\n")
    (root / "sys/bus/gpio/devices").mkdir(parents=True, exist_ok=True)
    (root / "sys/bus/gpio/devices/gpiochip0").symlink_to(gpio0_real)
    (root / "sys/bus/gpio/devices/gpiochip6").symlink_to(gpio6_real)

    uart4_real = root / "sys/devices/platform/2ad70000.serial"
    uart4_real.mkdir(parents=True, exist_ok=True)
    (root / "sys/class/tty/ttyS4").mkdir(parents=True, exist_ok=True)
    (root / "sys/class/tty/ttyS4/device").symlink_to(uart4_real)
    (root / "sys/class/tty/tty0").mkdir(parents=True, exist_ok=True)  # virtual tty without device, skipped

    v4l_real = root / "sys/devices/platform/27d00000.vop/video4linux/video0"
    _write_file(v4l_real / "name", "rk-vop\n")
    (root / "sys/class/video4linux").mkdir(parents=True, exist_ok=True)
    (root / "sys/class/video4linux/video0").symlink_to(v4l_real)

    eth0_real = root / "sys/devices/platform/2a220000.ethernet"
    eth0_real.mkdir(parents=True, exist_ok=True)
    _write_file(root / "sys/class/net/end0/operstate", "up\n")
    (root / "sys/class/net/end0/device").symlink_to(eth0_real)
    _write_file(root / "sys/class/net/lo/operstate", "unknown\n")  # loopback without device, skipped

    # Internal modules: devfreq, drm_accel, regulators
    gpu_real = root / "sys/devices/platform/27800000.gpu"
    df_real = gpu_real / "devfreq/27800000.gpu"
    _write_file(df_real / "cur_freq", f"{devfreq_cur_hz}\n")
    _write_file(df_real / "min_freq", "300000000\n")
    _write_file(df_real / "max_freq", "900000000\n")
    _write_file(df_real / "available_frequencies", "300000000 400000000 500000000 600000000 700000000 800000000 900000000\n")
    _write_file(df_real / "governor", "simple_ondemand\n")
    (df_real / "device").symlink_to(gpu_real)
    (root / "sys/class/devfreq").mkdir(parents=True, exist_ok=True)
    (root / "sys/class/devfreq/27800000.gpu").symlink_to(df_real)

    _write_file(gpu_real / "uevent", "DRIVER=panfrost\nOF_COMPATIBLE_0=arm,mali-valhall-csf\n")
    (root / "sys/class/drm/card0").mkdir(parents=True, exist_ok=True)
    (root / "sys/class/drm/card0/device").symlink_to(gpu_real)
    (root / "sys/class/drm/card0-HDMI-A-1").mkdir(parents=True, exist_ok=True)  # connector without device, skipped

    reg_real = root / "sys/devices/platform/regulator/regulator.1"
    _write_file(reg_real / "name", "vdd_gpu_s0\n")
    _write_file(reg_real / "microvolts", f"{gpu_uv}\n")
    _write_file(reg_real / "min_microvolts", "550000\n")
    _write_file(reg_real / "max_microvolts", "900000\n")
    _write_file(reg_real / "state", "enabled\n")
    _write_file(reg_real / "type", "voltage\n")
    (root / "sys/class/regulator").mkdir(parents=True, exist_ok=True)
    (root / "sys/class/regulator/regulator.1").symlink_to(reg_real)


def _make_mock_runner(calls: List[Tuple[List[str], int]]):
    def _runner(cmd: List[str], timeout: int) -> Tuple[int, str, str]:
        calls.append((list(cmd), timeout))
        if cmd[0] == "uname":
            return 0, "6.1.172-vendor-rk35xx\n", ""
        if cmd[0] == "findmnt":
            if "-l" in cmd:
                return 0, "/ /dev/mmcblk1p2 ext4\n/boot /dev/mmcblk1p1 ext4\n", ""
            return 0, "/dev/mmcblk1p2\n", ""
        if cmd[0] == "lsmod":
            return 0, "Module                  Size  Used by\npanfrost               81920  0\npwm_fan                20480  0\n", ""
        if cmd[0] == "dpkg-query":
            return 0, "gpiod\t2.2.1-2+deb13u1\ni2c-tools\t4.4-2\nlibgpiod3\t2.2.1-2+deb13u1\npython3\t3.13.5-1\n", ""
        raise AssertionError(f"Unexpected command outside whitelist: {cmd}")

    return _runner


class TestS3ProbeAndReconcile(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = json.loads((ASSETS_DIR / "catalog.json").read_text(encoding="utf-8"))
        cls.probe_validator = schema.compile_json_schema(SCHEMAS_DIR / "probe-snapshot.schema.json")

    def test_probe_mock_target_schema_whitelist_and_cli_errors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _build_mock_target_root(root)
            calls: List[Tuple[List[str], int]] = []
            snap = probe.collect_probe_snapshot(timeout=7, _root=root, _runner=_make_mock_runner(calls))

        # Schema 2.0.0 validation
        self.assertEqual(self.probe_validator.validate(snap), [])
        self.assertEqual(snap["status"], "ok")
        self.assertEqual(snap["schema_version"], "2.0.0")

        # Whitelist + timeout enforcement
        self.assertTrue(calls)
        for cmd, tmo in calls:
            self.assertIn(cmd[0], probe.ALLOWED_PROBE_COMMANDS)
            self.assertEqual(tmo, 7)

        # Generic nvmem_devices includes both entries + resolved_path
        nv_devs = snap["identity"]["nvmem_devices"]["value"]
        self.assertEqual(len(nv_devs), 2)
        ee_entry = next(d for d in nv_devs if d["device"] == "4-00572")
        self.assertEqual(ee_entry["ascii"], "rk35xx00A0")
        self.assertIn("2ac70000.i2c", ee_entry["resolved_path"])

        # kernel_config checks readability without dumping file contents
        kc = snap["os_and_image"]["kernel_config"]
        self.assertEqual(kc["state"], "observed")
        self.assertTrue(kc["value"]["readable"])
        self.assertNotIn("CONFIG_DRM_PANFROST", json.dumps(snap))

        # Internal modules and controller nodes filtered properly
        self.assertEqual([n["iface"] for n in snap["controller_nodes"]["net"]["value"]], ["end0"])
        self.assertEqual([t["tty"] for t in snap["controller_nodes"]["tty"]["value"]], ["ttyS4"])
        self.assertEqual(snap["internal_modules"]["devfreq"]["value"][0]["cur_freq_hz"], 500000000)
        self.assertEqual(snap["internal_modules"]["drm_accel"]["value"][0]["driver"], "panfrost")
        self.assertEqual(snap["internal_modules"]["regulators"]["value"][0]["microvolts"], 712500)

        # Invalid --timeout <= 0 and unwritable --output emit structured error JSON & exit 1
        for bad_args in (["--timeout", "0"], ["--timeout", "-3"], ["--output", "/nonexistent_dir_xyz/out.json"]):
            proc = subprocess.run(
                [sys.executable, "-I", "-S", str(SCRIPTS_DIR / "probe.py")] + bad_args,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(proc.stderr, "")
            err = json.loads(proc.stdout)
            self.assertEqual(err["status"], "error")

    def test_probe_host_mismatch_zero_commands_and_stdin_pipe(self) -> None:
        # 1. Missing /proc/device-tree/compatible -> host_mismatch, 0 commands
        with tempfile.TemporaryDirectory() as td:
            calls: List[Tuple[List[str], int]] = []
            snap_missing = probe.collect_probe_snapshot(timeout=10, _root=Path(td), _runner=_make_mock_runner(calls))
            self.assertEqual(calls, [])
            self.assertEqual(snap_missing["status"], "host_mismatch")
            self.assertEqual(snap_missing["identity"]["compatible"]["state"], "not_present")
            self.assertEqual(snap_missing["os_and_image"]["kernel_release"]["source"], "skipped:host_mismatch")
            self.assertEqual(self.probe_validator.validate(snap_missing), [])

            # 2. Empty/NUL-only compatible -> host_mismatch, 0 commands
            _write_file(Path(td) / "proc/device-tree/compatible", b"\x00\x00")
            snap_empty = probe.collect_probe_snapshot(timeout=10, _root=Path(td), _runner=_make_mock_runner(calls))
            self.assertEqual(calls, [])
            self.assertEqual(snap_empty["status"], "host_mismatch")
            self.assertEqual(self.probe_validator.validate(snap_empty), [])

        # 3. Real stdin pipe execution: python3 -I -S - < scripts/probe.py (works without __file__)
        probe_src = (SCRIPTS_DIR / "probe.py").read_text(encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, "-I", "-S", "-"],
            input=probe_src,
            capture_output=True,
            text=True,
            check=False,
        )
        expected_rc = 0 if Path("/proc/device-tree/compatible").exists() else 2
        self.assertEqual(proc.returncode, expected_rc)
        self.assertEqual(proc.stderr, "")
        lines = proc.stdout.strip().splitlines()
        self.assertEqual(len(lines), 1)
        parsed = json.loads(lines[0])
        self.assertEqual(self.probe_validator.validate(parsed), [])
        if expected_rc == 2:
            self.assertEqual(parsed["status"], "host_mismatch")

    def test_reconcile_rk3576_sample_file_and_stdin(self) -> None:
        sample_text = RK3576_SAMPLE.read_text(encoding="utf-8")

        for mode_args, stdin_data in (
            (["--probe", str(RK3576_SAMPLE)], None),
            (["--probe", "-"], sample_text),
        ):
            proc = subprocess.run(
                [sys.executable, "-I", "-S", str(SCRIPTS_DIR / "cli.py"), "reconcile"] + mode_args,
                input=stdin_data,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(proc.stderr, "")
            resp = json.loads(proc.stdout)
            self.assertEqual(resp["status"], "ok")
            self.assertEqual(resp["scope"]["board"], "recomputer-rk3576-devkit")
            self.assertEqual(resp["scope"]["revision"], "v1.0")
            self.assertEqual(resp["scope"]["branch"], "vendor")

            data = resp["data"]
            self.assertEqual(data["detected_branch"], "vendor")
            self.assertTrue(data["revision_disambiguation_required"])
            self.assertEqual(data["mismatches"], [])

            # Blank all-FF EEPROM -> gap rather than mismatch
            self.assertEqual(data["controller_bindings"]["eeprom"]["status"], "blank_or_unprogrammed")
            gap_kinds = {g["kind"] for g in resp["gaps"]}
            self.assertIn("blank_or_unprogrammed_eeprom", gap_kinds)
            self.assertIn("revision_disambiguation", gap_kinds)
            self.assertIn("unobserved_probe_field", gap_kinds)
            self.assertIn("unobserved_kernel_config", gap_kinds)

            # MMIO controllers & I2C expander matched
            ctrl_refs = {c["controller_ref"] for c in data["controller_bindings"]["matched_controllers"]}
            self.assertTrue({"i2c1", "i2c4", "spi3", "fspi0", "gpio0", "uart4", "gmac0", "gmac1"}.issubset(ctrl_refs))
            exp_ids = {e["occupied_id"] for e in data["controller_bindings"]["matched_expanders"]}
            self.assertIn("occ-ioexp-pca9535", exp_ids)
            self.assertIn("occ-pmic-rk806", exp_ids)

    def test_reconcile_synthetic_full_snapshot_matching_and_mismatches(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root_ok = Path(td) / "ok"
            _build_mock_target_root(root_ok)
            snap_ok = probe.collect_probe_snapshot(timeout=10, _root=root_ok, _runner=_make_mock_runner([]))

            resp_ok, rc_ok = cli.run_reconcile(self.catalog, snap_ok, skill_dir=SKILL_DIR)
            self.assertEqual(rc_ok, 0)
            d_ok = resp_ok["data"]
            self.assertEqual(d_ok["mismatches"], [])
            self.assertEqual(d_ok["controller_bindings"]["eeprom"]["status"], "matched")
            self.assertTrue(d_ok["internal_module_runtime"]["devfreq"]["entries"][0]["freq_in_opp_table"])
            self.assertEqual(d_ok["internal_module_runtime"]["drm_accel"]["entries"][0]["module_id"], "gpu")
            self.assertTrue(d_ok["internal_module_runtime"]["regulators"]["entries"][0]["in_bounds"])
            self.assertTrue(d_ok["kernel_config_access"]["readable"])

            # Mutated snapshot: wrong EEPROM magic, out-of-range OPP freq, out-of-range regulator mV, wrong fdtfile
            root_bad = Path(td) / "bad"
            _build_mock_target_root(
                root_bad,
                eeprom_bytes=b"rk35xx00B0\x00\xff\xff\xff\xff\xff\xff",
                devfreq_cur_hz=999000000,
                gpu_uv=1500000,
                fdtfile="rockchip/wrong-board.dtb",
            )
            snap_bad = probe.collect_probe_snapshot(timeout=10, _root=root_bad, _runner=_make_mock_runner([]))
            resp_bad, rc_bad = cli.run_reconcile(
                self.catalog,
                snap_bad,
                skill_dir=SKILL_DIR,
                board="recomputer-rk3588-devkit",
                branch="edge",
            )
            self.assertEqual(rc_bad, 0)
            mm_ids = {m["id"] for m in resp_bad["data"]["mismatches"]}
            self.assertIn("mismatch-cli-board", mm_ids)
            self.assertIn("mismatch-cli-branch", mm_ids)
            self.assertIn("mismatch-fdtfile", mm_ids)

            # Check OPP + regulator + EEPROM mismatches against matched RK3576
            resp_mm, rc_mm = cli.run_reconcile(self.catalog, snap_bad, skill_dir=SKILL_DIR)
            self.assertEqual(rc_mm, 0)
            mm_ids2 = {m["id"] for m in resp_mm["data"]["mismatches"]}
            self.assertIn("mismatch-identity-eeprom", mm_ids2)
            self.assertIn("mismatch-devfreq-opp-gpu", mm_ids2)
            self.assertIn("mismatch-regulator-mv-vdd-gpu-s0", mm_ids2)
            self.assertIn("mismatch-fdtfile", mm_ids2)

        # Unknown --board / --revision (with and without --board) in reconcile blocked with exit 2 (INV-5)
        sample_snap = json.loads(RK3576_SAMPLE.read_text(encoding="utf-8"))
        _, rc_ub = cli.run_reconcile(self.catalog, sample_snap, skill_dir=SKILL_DIR, board="no-such-board")
        self.assertEqual(rc_ub, 2)
        _, rc_ur = cli.run_reconcile(self.catalog, sample_snap, skill_dir=SKILL_DIR, board="recomputer-rk3576-devkit", revision="v9.9")
        self.assertEqual(rc_ur, 2)
        resp_ur_nobrd, rc_ur_nobrd = cli.run_reconcile(self.catalog, sample_snap, skill_dir=SKILL_DIR, revision="v9.9")
        self.assertEqual(rc_ur_nobrd, 2)
        self.assertEqual(resp_ur_nobrd["status"], "blocked")
        self.assertEqual(resp_ur_nobrd["code"], "UNKNOWN_REVISION")
        self.assertEqual(resp_ur_nobrd["candidates"][0]["available_revisions"], ["v1.0"])

        # nvmem_devices state="unknown" appends unobserved_eeprom gap
        snap_nv_unk = copy.deepcopy(sample_snap)
        snap_nv_unk["identity"]["nvmem_devices"]["value"][0] = {
            "device": "4-00572",
            "sysfs_path": "/sys/bus/nvmem/devices/4-00572/nvmem",
            "state": "unknown",
        }
        resp_nv_unk, rc_nv_unk = cli.run_reconcile(self.catalog, snap_nv_unk, skill_dir=SKILL_DIR)
        self.assertEqual(rc_nv_unk, 0)
        self.assertIn("unobserved_eeprom", {g["kind"] for g in resp_nv_unk["gaps"]})

        # user_overlays_installed state="permission_denied" + configured user_overlays -> gap, no false mismatch
        snap_ov_den = copy.deepcopy(sample_snap)
        snap_ov_den["boot_and_storage"]["armbian_env"]["value"]["user_overlays"] = "custom-uart"
        snap_ov_den["devicetree_and_drivers"]["user_overlays_installed"] = {
            "value": None,
            "state": "permission_denied",
            "source": "/boot/overlay-user",
        }
        resp_ov_den, rc_ov_den = cli.run_reconcile(self.catalog, snap_ov_den, skill_dir=SKILL_DIR)
        self.assertEqual(rc_ov_den, 0)
        self.assertIn("gap-user-overlays-unobserved", {g["id"] for g in resp_ov_den["gaps"]})
        self.assertNotIn("mismatch-missing-user-overlay-dtbo", {m["id"] for m in resp_ov_den["data"]["mismatches"]})

    def test_reconcile_rejects_host_mismatch_invalid_json_and_schema_violations(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            hm_snap = probe.collect_probe_snapshot(timeout=10, _root=Path(td), _runner=_make_mock_runner([]))
            hm_file = Path(td) / "host_mismatch.json"
            hm_file.write_text(json.dumps(hm_snap), encoding="utf-8")

            proc_hm = subprocess.run(
                [sys.executable, "-I", "-S", str(SCRIPTS_DIR / "cli.py"), "reconcile", "--probe", str(hm_file)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_hm.returncode, 2)
            hm_resp = json.loads(proc_hm.stdout)
            self.assertEqual(hm_resp["status"], "blocked")
            self.assertEqual(hm_resp["code"], "HOST_MISMATCH")
            self.assertEqual(hm_resp["block_actions"], ["wiring", "power_on", "gpio_drive", "flash_write"])

            # Invalid JSON file & missing file
            bad_json = Path(td) / "bad.json"
            bad_json.write_text("{not valid json", encoding="utf-8")
            for p_arg in (str(bad_json), str(Path(td) / "missing.json")):
                proc_inv = subprocess.run(
                    [sys.executable, "-I", "-S", str(SCRIPTS_DIR / "cli.py"), "reconcile", "--probe", p_arg],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc_inv.returncode, 1)
                inv_resp = json.loads(proc_inv.stdout)
                self.assertEqual(inv_resp["status"], "error")
                self.assertEqual(inv_resp["code"], "INVALID_PROBE_SNAPSHOT")

        # Schema violations (wrong schema_version, missing top-level field, extra field, invalid wrapper state)
        base_snap = json.loads(RK3576_SAMPLE.read_text(encoding="utf-8"))
        bad_ver = copy.deepcopy(base_snap)
        bad_ver["schema_version"] = "1.0.0"
        bad_missing = copy.deepcopy(base_snap)
        del bad_missing["internal_modules"]
        bad_extra = copy.deepcopy(base_snap)
        bad_extra["extra_unexpected"] = True
        bad_state = copy.deepcopy(base_snap)
        bad_state["identity"]["compatible"]["state"] = "bogus_state"

        for bad_obj in (bad_ver, bad_missing, bad_extra, bad_state):
            resp, rc = cli.run_reconcile(self.catalog, bad_obj, skill_dir=SKILL_DIR)
            self.assertEqual(rc, 1)
            self.assertEqual(resp["status"], "error")
            self.assertEqual(resp["code"], "INVALID_PROBE_SNAPSHOT")

    def test_cli_probe_delegation_and_skill_md_sync(self) -> None:
        # 1. Subprocess cli.py probe & cli.py probe --reconcile under python3 -I -S
        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "snap.json"
            proc = subprocess.run(
                [sys.executable, "-I", "-S", str(SCRIPTS_DIR / "cli.py"), "probe", "--output", str(out_file)],
                capture_output=True,
                text=True,
                check=False,
            )
            expected_rc = 0 if Path("/proc/device-tree/compatible").exists() else 2
            self.assertEqual(proc.returncode, expected_rc)
            self.assertEqual(proc.stderr, "")
            self.assertTrue(out_file.is_file())
            self.assertEqual(self.probe_validator.validate(json.loads(out_file.read_text(encoding="utf-8"))), [])

            proc_rec = subprocess.run(
                [sys.executable, "-I", "-S", str(SCRIPTS_DIR / "cli.py"), "probe", "--reconcile"],
                capture_output=True,
                text=True,
                check=False,
            )
            if not Path("/proc/device-tree/compatible").exists():
                self.assertEqual(proc_rec.returncode, 2)
                self.assertEqual(json.loads(proc_rec.stdout)["code"], "HOST_MISMATCH")

        # 2. Mocked cli.main(["probe", "--reconcile"]) end-to-end ok path
        sample_snap = json.loads(RK3576_SAMPLE.read_text(encoding="utf-8"))
        orig_collect = probe.collect_probe_snapshot
        try:
            probe.collect_probe_snapshot = lambda timeout=10: sample_snap  # type: ignore[assignment]
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.main(["probe", "--reconcile", "--skill-dir", str(SKILL_DIR)])
            self.assertEqual(rc, 0)
            rec_out = json.loads(buf.getvalue())
            self.assertEqual(rec_out["status"], "ok")
            self.assertEqual(rec_out["scope"]["board"], "recomputer-rk3576-devkit")
        finally:
            probe.collect_probe_snapshot = orig_collect  # type: ignore[assignment]

        # 3. SKILL.md v2 probe/reconcile syntax sync
        skill_text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertLessEqual(len(skill_text.splitlines()), 250)
        for req_tok in ("scripts/probe.py", "cli.py reconcile --probe", "cli.py probe", "nvmem_devices", "internal_modules", "kernel_config"):
            self.assertIn(req_tok, skill_text)
        self.assertNotIn("eeprom_board_code", skill_text)

    def test_probe_ast_isolation_gate_and_negative_mutations(self) -> None:
        self.assertEqual(schema.check_probe_isolation(SKILL_DIR), [])
        self.assertEqual(schema.check_cli_isolation(SKILL_DIR), [])

        with tempfile.TemporaryDirectory() as td:
            tmp_skills = Path(td) / "skills"
            tmp_skill = tmp_skills / "seeed-rk-peripherals"
            shutil.copytree(SKILL_DIR, tmp_skill)
            probe_p = tmp_skill / "scripts" / "probe.py"
            orig = probe_p.read_text(encoding="utf-8")

            bad_tok_board = "rk" + "3576"
            bad_tok_addr = "-00" + "57"
            bad_cmd = "i2c" + "detect"
            mutations = [
                ("intra-package import", "import cli\n" + orig),
                ("tools import", "from tools import schema\n" + orig),
                ("relative import", "from . import cli\n" + orig),
                ("catalog.json read", orig + '\n_X = Path("catalog.json").read_text()\n'),
                ("hardcoded board token", orig + f'\n_B = "{bad_tok_board}"\n'),
                ("hardcoded eeprom token", orig + f'\n_E = "{bad_tok_addr}"\n'),
                ("shell=True call", orig + '\ndef _bad(): subprocess.run(["uname"], shell=True)\n'),
                ("forbidden probe command", orig + f'\ndef _bad(): subprocess.run(["{bad_cmd}", "-y", "4"])\n'),
                ("subprocess.getoutput call", orig + '\ndef _bad(): subprocess.getoutput("id")\n'),
                ("from subprocess getstatusoutput", "from subprocess import getstatusoutput\n" + orig + '\ndef _bad(): getstatusoutput("id")\n'),
                ("os.execvp call", orig + '\ndef _bad(): os.execvp("sh", ["sh"])\n'),
                ("from os posix_spawn", "from os import posix_spawn\n" + orig + '\ndef _bad(): posix_spawn("sh", ["sh"], {})\n'),
                ("sys.path mutation", orig + '\nsys.path.insert(0, "/tmp")\n'),
            ]
            for label, mutated in mutations:
                probe_p.write_text(mutated, encoding="utf-8")
                iso_errs = schema.check_probe_isolation(tmp_skill)
                self.assertTrue(iso_errs, f"check_probe_isolation missed {label}")
                self.assertTrue(any("scripts/probe.py:" in e for e in iso_errs), f"Missing file:line in {iso_errs}")
                ok, _payload, m_errs, _warns, _infos = maintain.run_check(tmp_skills)
                self.assertFalse(ok, f"maintain.run_check should fail on {label}")
                self.assertTrue(m_errs)

            probe_p.write_text(orig, encoding="utf-8")
            ok_clean, _p, clean_errs, _w, _i = maintain.run_check(tmp_skills)
            self.assertTrue(ok_clean, f"Clean temp maintain check failed: {clean_errs}")


if __name__ == "__main__":
    unittest.main()
