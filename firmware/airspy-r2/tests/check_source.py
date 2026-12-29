# SPDX-License-Identifier: GPL-3.0-or-later
"""Check a staged ARM source tree and exercise its clock choice on the host."""

import re
import subprocess
import sys
import tempfile
from pathlib import Path


def clock_source(core):
    # Exercise the actual branch and correction math, with host stubs for MMIO.
    start = core.index("uint32_t sys_calib_r820t(")
    correction = core[start : core.index("\n}", start) + 2]
    start = core.index("  if((airspy_conf->conf_hw.hardware_type & HW_FEATURE_SI5351C)")
    decision = core[start : core.index("  pt_airspy_sys_conf =", start)]
    return (
        "static volatile uint8_t si5351c_read[4];\n"
        + correction
        + "\nstatic void configure(void) {\n"
        + decision
        + "}\n"
    )


def check(root):
    requests = (root / "airspy_m0/airspy_usb_req.c").read_text()
    registered = re.findall(r"vendor_request_handler\[AIRSPY_(\w+)\] = ", requests)
    if len(registered) != 16 or any(
        re.search("WRITE|GPIO|FLASH|INVALID|MS_VENDOR", cmd) for cmd in registered
    ):
        raise ValueError("unexpected vendor request table")
    flash = (root / "common/w25q80bv.c").read_text()
    if re.search(r"w25q80bv_\w*(erase|program|write)", flash) or "enable_biast_power(" in requests:
        raise ValueError("unexpected flash or bias power operation")
    core = (root / "common/airspy_core.c").read_text()
    if "airspy_calib.correction_ppb = airspy_calib_flash->correction_ppb;" not in core:
        raise ValueError("missing calibration load")
    controls = []
    for name in ("set_rf_bias_command", "set_receiver_mode"):
        start = requests.index("usb_request_status_t usb_vendor_request_" + name + "(")
        controls.append(requests[start : requests.index("\n}", start) + 2])
    usb = (root / "common/usb.c").read_text()
    start = usb.index("void usb0_isr(void)")
    controls.append(usb[start : usb.index("\n}", start) + 2])
    m0 = (root / "airspy_m0/airspy_m0.c").read_text()
    start = m0.index("void usb_configuration_changed(")
    controls.append(m0[start : m0.index("\n}", start) + 2])
    if m0.count("r2_tuner_ready();") != 1 or m0.index("r2_tuner_ready();") < m0.rindex(
        "r820t_set_if_bandwidth("
    ):
        raise ValueError("M0 must acknowledge readiness after tuner configuration")
    for command, mutation in (
        ("set_packing_command", "set_packing_m4("),
        ("set_samplerate", "sample_rate_conf_no ="),
    ):
        start = requests.index("usb_request_status_t usb_vendor_request_" + command + "(")
        if requests.index(
            "get_receiver_mode() != RECEIVER_MODE_OFF || !r2_idle()", start
        ) > requests.index(mutation, start):
            raise ValueError("live mode change before USB idle check")
    with tempfile.TemporaryDirectory() as temp:
        (Path(temp) / "control.inc").write_text("\n".join(controls))
        (Path(temp) / "clock.inc").write_text(clock_source(core))
        for name in ("clock", "control"):
            run_host_test(temp, name)


def run_host_test(temp, name):
    host = Path(temp) / name
    subprocess.run(
        [
            "cc",
            "-std=c11",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-Wpedantic",
            "-I",
            temp,
            Path(__file__).with_name(f"test_{name}.c"),
            "-o",
            host,
        ],
        check=True,
        timeout=30,
    )
    subprocess.run([host], check=True, timeout=10)


if __name__ == "__main__":
    check(Path(sys.argv[1]))
