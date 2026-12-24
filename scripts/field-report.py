"""Summarize saved SDR box and lbgpsdo observations offline on Linux."""

import argparse
import json
import math
import os
import re
import stat
import sys
from datetime import datetime

MAX_BYTES = 64 * 1024
MODELS = {
    "GPS Reference Clock (dual output, LBE-1418 family)": "LBE-1418",
    "Mini GPS Reference Clock (single output)": "Mini",
}


def require(condition):
    if not condition:
        raise ValueError("invalid field report input")


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def finite(value):
    number = float(value)
    require(math.isfinite(number))
    return number


def load(path):
    # Reject devices before opening. Pin the file and never wait for a FIFO.
    before = os.lstat(path)
    require(stat.S_ISREG(before.st_mode) and before.st_size <= MAX_BYTES)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and os.path.samestat(before, info))
        data = source.read(MAX_BYTES + 1)
    require(len(data) <= MAX_BYTES)
    doc = json.loads(
        data.decode("utf-8"), object_pairs_hook=unique, parse_float=finite, parse_constant=finite
    )
    require(isinstance(doc, dict))
    return doc


def version(value):
    if isinstance(value, str) and re.fullmatch(r"v?[0-9]{1,4}(?:\.[0-9]{1,4}){1,2}", value):
        return value
    return None


def utc(value):
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").isoformat() + "Z"


def count(value):
    if value is not None:
        require(type(value) is int and 0 <= value < 2**63)
    return value


def flag(value):
    require(type(value) is bool)
    return value


def flags(row, gps, losses):
    return {
        "clock_gps_flag": flag(row[gps]) if row.get(gps) is not None else None,
        "pll_lock": flag(row["pll_lock"]) if row.get("pll_lock") is not None else None,
        "loss_count": count(row.get(losses)),
    }


def receiver(row):
    probe = row["last_idle_probe"]
    job = row["active_job"]
    summary = {
        "driver": row["driver"],
        "present": flag(row["present"]),
        "remote": flag(row["remote"]) if row["remote"] is not None else None,
        "idle_probe": None,
        "active_job": None,
    }
    if probe is not None:
        require(probe["source"] in ("external", "present", "lost", "crystal", "unknown"))
        summary["idle_probe"] = {
            "age_s": count(probe["age_s"]),
            "source": probe["source"],
            "firmware": version(probe["firmware"]),
            "usb_mbps": count(probe["usb_mbps"]),
            "mayhem": flag(probe["mayhem"]) if probe["mayhem"] is not None else None,
        }
    if job is not None:
        summary["active_job"] = {
            key: count(job[key])
            for key in ("age_s", "restarts", "stalls", "station_overflow_lines")
        }
    return summary


def check_schema(doc):
    require(type(doc["schema"]) is int and doc["schema"] == 1)
    flag(doc["truncated"])


def hardware(doc):
    check_schema(doc)
    radios, clocks = doc["radios"], doc["gpsdo"]
    require(isinstance(radios, list) and len(radios) <= 32)
    require(clocks is None or (isinstance(clocks, list) and len(clocks) <= 8))
    models = (*MODELS.values(), "LBE-1420", "LBE-1421", "LBE-1423", None)
    result = {
        "generated_utc": utc(doc["generated_utc"]),
        "sdrbox": version(doc["sdrbox"]),
        "kernel": version(doc["kernel"]),
        "simulated": flag(doc["simulated"]),
        "truncated": doc["truncated"],
        "usb_error_lines": count(doc["usb_error_lines"]),
        "radios": [receiver(r) for r in radios if r["driver"] in ("airspy", "hackrf")],
        "gpsdo_age_s": count(doc["gpsdo_age_s"]),
        "gpsdo": None if clocks is None else [],
    }
    for row in clocks or []:
        require(row["model"] in models)
        result["gpsdo"].append(
            {
                "model": row["model"],
                "firmware": version(row["firmware"]),
                **flags(row, "gps_lock", "signal_losses"),
            }
        )
    return result


def companion(doc):
    if not flag(doc["ok"]):
        return {"observation": "unavailable"}
    require(doc["errors"] == [] and doc["model"] in MODELS)
    simulated = flag(doc["simulated"])
    require(
        doc["backend"] in (("simulator",) if simulated else ("hid", "hidapi", "hidapi (hidraw)"))
    )
    return {
        "utc": utc(doc["utc"]),
        "version": version(doc["version"]),
        "simulated": simulated,
        "model": MODELS[doc["model"]],
        "firmware": version(doc["firmware"]),
        "report_bytes": count(doc["status"]["report_bytes"]),
        **flags(doc["status"], "clock_gps_flag", "loss_count"),
    }


def events(doc):
    check_schema(doc)
    flag(doc["demo"])
    flag(doc["live_removal_configured"])
    require(type(doc["hold_seconds"]) in (int, float) and 0 <= doc["hold_seconds"] < 2**63)
    rows = doc["events"]
    require(isinstance(rows, list) and len(rows) <= 32)
    last = 0
    for n, row in enumerate(rows, 1):
        require(count(row["sequence"]) == (rows[0]["sequence"] + n - 1 if doc["truncated"] else n))
        require(count(row["elapsed_ms"]) >= last)
        last = row["elapsed_ms"]
        require(isinstance(row["event"], str))
        count(row["listeners"])
    return rows


def continuity(before, after):
    """Recognize only the single test sequence described in the field checklist."""
    start, end = events(before), events(after)
    if before["demo"] or after["demo"]:
        return "demo"
    if before["truncated"] or after["truncated"]:
        return "history_truncated"
    if not start or end[: len(start)] != start:
        return "no_shared_baseline"
    if (
        not all(d["live_removal_configured"] and d["hold_seconds"] > 0 for d in (before, after))
        or before["hold_seconds"] != after["hold_seconds"]
    ):
        return "check_bridge_settings"
    new = end[len(start) :]
    names = [e["event"] for e in new]
    if not names:
        return "no_new_events"
    if any(name.startswith("metrics_") for name in names):
        return "check_listener_metrics"
    if (
        len(new) == 4
        and names[:2] == ["live_request_ok", "hold_started"]
        and new[1]["listeners"]
        and names[2] in ("listeners_left", "hold_expired")
        and names[3] in ("restart_requested", "restart_command_ok")
    ):
        return f"observed_{names[2]}_then_{names[3]}"
    return "review_event_sequence"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hardware", help="saved sdrbox-hardware.json")
    parser.add_argument("--clock", help="saved lbgpsdo report --json")
    parser.add_argument(
        "--listeners", nargs=2, metavar=("BEFORE", "AFTER"), help="saved bridge reports"
    )
    args = parser.parse_args(argv)
    if not sys.platform.startswith("linux"):
        parser.error("Use Linux to process local files.")
    section = "hardware"
    try:
        result = {
            "physical_qualification": "not assessed",
            "hardware": hardware(load(args.hardware)),
        }
        if args.clock:
            section = "clock"
            result["companion"] = companion(load(args.clock))
        if args.listeners:
            section = "listener"
            result["bridge_sequence"] = continuity(*(load(path) for path in args.listeners))
    except (
        OSError,
        TypeError,
        ValueError,
        KeyError,
        AttributeError,
        RecursionError,
        OverflowError,
    ):
        parser.error(
            f"Invalid or unreadable {section} input. Use the original JSON export (64 KiB maximum per file)."
        )
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
