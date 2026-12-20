"""Read one clock through two independent readers, in sequence, on explicit request."""

from __future__ import annotations

import json
import os
import re
import sys
from fractions import Fraction
from pathlib import Path

from . import bodnar, processio

TIMEOUT = 4.0
STDOUT_LIMIT = 16 * 1024
STDERR_LIMIT = 4 * 1024
STATUS_FIELDS = ("sat_lock", "pll_lock", "loss_count")


def add_command(sub) -> None:
    p = sub.add_parser("compare", help="compare one clock with a separate lbgpsdo read")
    p.add_argument(
        "--lbgpsdo", required=True, type=Path, help="absolute path to a trusted executable"
    )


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


def _fields(row: dict, outputs: int) -> dict:
    """Normalize the fork's detail JSON. Use exact ratios, never rounded MHz."""
    try:
        values = {key: row["status"][key] for key in STATUS_FIELDS}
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


def cmd_compare(args, out, device: bodnar.DeviceInfo, opener: bodnar.Opener) -> int:
    if sys.platform != "linux" or device.product_id not in (bodnar.CLASSIC, bodnar.MINI):
        raise bodnar.BodnarError("compare requires a Linux LBE-1418 or Mini")
    if not device.serial or not re.fullmatch(r"/dev/hidraw[0-9]+", device.path):
        raise bodnar.BodnarError("compare requires a clock serial and a Linux hidraw path")
    if not args.lbgpsdo.is_absolute():
        raise bodnar.BodnarError("provide an absolute path to a trusted lbgpsdo executable")

    row = bodnar.snapshot([device], opener)[0]
    if row["error"] or not row["status"] or not row["settings"]:
        raise bodnar.BodnarError(row["error"] or "incomplete native GPSDO reading")
    settings = bodnar.Settings(**row["settings"]["raw"])
    native = {key: row["status"][key] for key in STATUS_FIELDS}
    native["drive_ma"] = settings.drive_ma
    native["plan_valid"] = not row["settings"]["problems"]
    native.update(out1=settings.out1, hz1=str(settings.fout1))
    if device.outputs == 2:
        native.update(out2=settings.out2, hz2=str(settings.fout2))

    external = _fields(_detail(device, args.lbgpsdo), device.outputs)
    differences = [key for key in native if native[key] != external[key]]
    if args.json:
        report = {"native": native, "lbgpsdo": external, "differences": differences}
        out.write(json.dumps(report, indent=2) + "\n")
    else:
        out.write(f"{device.model} · two consecutive reads\n")
        out.write(f"{'Field':<15} {'sdrbox':>20} {'lbgpsdo':>20}\n")
        for key, value in native.items():
            mark = "  differs" if key in differences else ""
            out.write(f"{key:<15} {value!s:>20} {external[key]!s:>20}{mark}\n")
    if differences:
        return 4
    return 0 if native["sat_lock"] and native["pll_lock"] else 3
