"""Read one clock through two independent readers, in sequence, on explicit request."""

from __future__ import annotations

import json
import os
import re
import sys
from fractions import Fraction
from pathlib import Path

from . import bodnar, bodnar_142x, processio

TIMEOUT = 4.0
STDOUT_LIMIT = 16 * 1024
STDERR_LIMIT = 4 * 1024


def add_command(sub) -> None:
    p = sub.add_parser("compare", help="compare one clock with a separate lbgpsdo read")
    readers = p.add_mutually_exclusive_group(required=True)
    readers.add_argument("--lbgpsdo", type=Path, help="trusted absolute path for LBE-1418 or Mini")
    readers.add_argument("--lbe142x", type=Path, help="trusted absolute path for LBE-1420/21/23")


def _unique(pairs: list) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON key")
    return fields


def _detail(device: bodnar.DeviceInfo, executable: Path) -> dict:
    # Pass both filters. A hot-plug during the two reads must never silently
    # select a different clock. Only project the known, typed fields below.
    argv = [
        str(executable),
        "detail",
        "--json",
        f"--device={device.path}",
        f"--serial={device.serial}",
    ]
    with bodnar._open_lock:
        result = processio.bounded_run(
            argv,
            TIMEOUT,
            stdout_limit=STDOUT_LIMIT,
            stderr_limit=STDERR_LIMIT,
            cwd="/",
            env={
                "PATH": os.defpath,
                "LC_ALL": "C.UTF-8",
                "PYTHONNOUSERSITE": "1",
                "PYTHONSAFEPATH": "1",
            },
        )
    if result.error:
        raise bodnar.BodnarError(f"lbgpsdo: {result.error}")
    if result.returncode:
        # The source scripts import a sibling module from v0.4.7 onward.
        # Keep the clean environment and never echo a traceback or USB identity.
        if "No module named 'lbgpsdo_hid'" in result.stderr:
            raise bodnar.BodnarError(
                "Clock helper cannot load lbgpsdo_hid. Select an installed CLI executable "
                "or the standalone Linux binary instead of a source script."
            )
        raise bodnar.BodnarError(f"lbgpsdo detail exited with code {result.returncode}")
    try:
        rows = json.loads(result.stdout, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise bodnar.BodnarError("invalid lbgpsdo JSON") from None
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise bodnar.BodnarError("expected exactly one lbgpsdo device")
    row = rows[0]
    if (
        row.get("path") != device.path
        or row.get("serial") != device.serial
        or row.get("usb_id") != f"{bodnar.VENDOR}:{device.product_id}"
    ):
        raise bodnar.BodnarError("lbgpsdo returned a different clock")
    return row


def _locks(status: dict) -> dict:
    """A combined flag in helper detail output must agree with both raw flags."""
    gps, pll = status["sat_lock"], status["pll_lock"]
    if type(gps) is not bool or type(pll) is not bool:
        raise ValueError
    if "locked" in status and status["locked"] is not (gps and pll):
        raise ValueError
    return {"sat_lock": gps, "pll_lock": pll}


def _fields(row: dict, outputs: int) -> dict:
    """Normalize the fork's detail JSON. Use exact ratios, never rounded MHz."""
    try:
        values = _locks(row["status"])
        values["loss_count"] = row["status"]["loss_count"]
        values["drive_ma"] = row["config"]["level_ma"]
        values["plan_valid"] = row["valid"]
        for n in range(1, outputs + 1):
            values[f"out{n}"] = row["config"][f"out{n}"]
            exact = row["freq"][f"fout{n}"]["exact"]
            if not re.fullmatch(r"[0-9]{1,20}/[1-9][0-9]{0,19}", exact):
                raise ValueError
            values[f"hz{n}"] = str(Fraction(exact))
        for key, value in values.items():
            if key == "drive_ma":
                if type(value) is not int or value not in bodnar.LEVEL_MA:
                    raise ValueError
            elif key == "loss_count":
                if type(value) is not int or not 0 <= value <= 255:
                    raise ValueError
            elif not key.startswith("hz") and type(value) is not bool:
                raise ValueError
    except (KeyError, TypeError, ValueError):
        raise bodnar.BodnarError("invalid lbgpsdo status or output settings") from None
    return values


def _newer_fields(row: dict, pid: str, *, native: bool) -> dict:
    """Compare only the fields documented for the selected numbered report."""
    try:
        status = row["status"]
        fields = _locks(status)
        fields["antenna_ok"] = status["antenna_ok"]
        if type(fields["antenna_ok"]) is not bool:
            raise ValueError
        if pid == bodnar_142x.DIFFERENTIAL:
            return fields  # 1423 connector configuration is not verified
        if status["mode"] not in ("FLL", "PLL"):
            raise ValueError
        fields["mode"] = status["mode"]
        dual = pid == bodnar_142x.DUAL
        outputs = row["settings"]["outputs"] if native else row["outputs"]
        if not isinstance(outputs, list) or len(outputs) != (2 if dual else 1):
            raise ValueError
        for n, o in enumerate(outputs, 1):
            number = o["n" if native else "output"]
            if type(number) is not int or number != n:
                raise ValueError
            enabled = o["enabled"]
            low = o["power_low" if native else "low_level"]
            if type(low) is not bool or (
                type(enabled) is not bool if dual else enabled is not None
            ):
                raise ValueError
            fields[f"out{n}"] = enabled
            fields[f"low{n}"] = low
            hz = o["hz" if native else "frequency"]
            if hz is None and native and enabled is False:
                hz = 0
            maximum = 1_400_000_000 if dual else 1_600_000_000
            if type(hz) is not int or not 0 <= hz <= maximum:
                raise ValueError
            if n == 1 and dual:
                pps = status["pps_enabled"] if native else o["pps"]
                if type(pps) is not bool:
                    raise ValueError
                fields["pps1"] = pps
                if pps:
                    hz = 1  # stored square-wave setting does not describe a pulse
            if not hz and enabled is not False:
                raise ValueError
            fields[f"hz{n}"] = str(hz) if hz else None
    except (KeyError, TypeError, ValueError):
        raise bodnar.BodnarError("invalid LBE-142x status or output settings") from None
    return fields


def cmd_compare(args, out, device: bodnar.DeviceInfo, opener: bodnar.Opener) -> int:
    if sys.platform != "linux" or not device.readable:
        raise bodnar.BodnarError("compare requires a supported clock on Linux")
    if (
        not bodnar.usable_serial(device.serial)
        or not device.inventory_complete
        or not re.fullmatch(r"/dev/hidraw[0-9]+", device.path)
    ):
        raise bodnar.BodnarError("compare requires a clock serial and a Linux hidraw path")
    reader = "lbgpsdo" if device.supported else "lbe142x"
    executable = getattr(args, reader, None)
    if not executable or not executable.is_absolute():
        raise bodnar.BodnarError(
            f"provide --{reader} with an absolute path to the trusted executable"
        )

    row = bodnar.snapshot([device], opener)[0]
    if row["error"] or not row["status"]:
        raise bodnar.BodnarError(row["error"] or "incomplete native GPSDO reading")
    if device.supported:
        if not row["settings"]:
            raise bodnar.BodnarError("incomplete native GPSDO reading")
        settings = bodnar.Settings(**row["settings"]["raw"])
        native = _locks(row["status"])
        native["loss_count"] = row["status"]["loss_count"]
        native["drive_ma"] = settings.drive_ma
        native["plan_valid"] = not row["settings"]["problems"]
        native.update(out1=settings.out1, hz1=str(settings.fout1))
        if device.outputs == 2:
            native.update(out2=settings.out2, hz2=str(settings.fout2))
        external = _fields(_detail(device, executable), device.outputs)
    else:
        native = _newer_fields(row, device.product_id, native=True)
        external = _newer_fields(_detail(device, executable), device.product_id, native=False)
    differences = [key for key in native if native[key] != external[key]]
    if args.json:
        report = {"native": native, reader: external, "differences": differences}
        out.write(json.dumps(report, indent=2) + "\n")
    else:
        out.write(f"{device.model} · two consecutive reads\n")
        out.write(f"{'Field':<15} {'sdrbox':>20} {reader:>20}\n")
        for key, value in native.items():
            mark = "  differs" if key in differences else ""
            out.write(f"{key:<15} {value!s:>20} {external[key]!s:>20}{mark}\n")
    if differences:
        return 4
    return 0 if native["sat_lock"] and native["pll_lock"] else 3
