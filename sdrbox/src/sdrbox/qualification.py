"""Portable hardware evidence from in-memory observations only.

Build the report from an allowlist. Device names, serials, addresses, logs,
coordinates, configuration snippets and raw command output never belong here.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import time
from itertools import islice

from . import __version__, biastee, bodnar
from .inventory import LOCAL_DRIVERS, SimulatedBackend

MAX_RADIOS = 32
MAX_STATIONS = 256
MAX_BYTES = 64 * 1024
DOWNLOAD_SLOTS = 2
CLOCK_MODELS = {bodnar.CLASSIC: "LBE-1418", bodnar.MINI: "Mini", **bodnar.NEWER}
BOARDS = (
    "Airspy R0/R2",
    "HackRF One",
    "Jawbreaker",
    "rad1o",
    "bladeRF 1 x40",
    "bladeRF 1 x115",
    "bladeRF 2.0 micro xA4",
    "bladeRF 2.0 micro xA5",
    "bladeRF 2.0 micro xA9",
)


def _version(value):
    # USB descriptors and vendor tools sometimes append the board serial.
    if isinstance(value, str) and re.fullmatch(r"v?[0-9]{1,4}(?:\.[0-9]{1,4}){1,2}", value):
        return value
    return None


def _number(value, maximum, minimum=0):
    return value if type(value) in (int, float) and minimum <= value <= maximum else None


def _flag(value):
    return value if isinstance(value, bool) else None


def _age(now, when):
    if _number(when, now) is not None:
        return int(now - when)
    return None


def observation(radio, usb, reading) -> dict:
    """Keep only short, validated fields from an explicit idle clock probe."""
    from .clockref import STATES

    usb = usb or {}
    speed = usb.get("speed")
    return {
        "source": reading.state if reading.state in STATES else "unknown",
        "board": radio.board if radio.board in BOARDS else None,
        "firmware": _version(radio.firmware),
        "host_library": _version(radio.tools),
        "fpga": _version(radio.fpga),
        "mayhem": _flag(radio.mayhem),
        "usb_hubs": _number(usb.get("hubs"), 6),
        "usb_mbps": int(speed) if speed in ("12", "480", "5000", "10000", "20000") else None,
    }


def remember_calibration(manager, resolved, reading):
    """Save one validated dashboard measurement per receiver, excluding the RF target."""
    recent = getattr(manager, "ppm_evidence", {})
    name = resolved.spec.name
    if name not in recent and len(recent) >= MAX_RADIOS:
        recent.pop(next(iter(recent)))
    recent[name] = (
        resolved.device,
        time.time(),
        {
            "ppm": _number(reading["ppm"], 200, -200),
            "method": reading["method"] if reading["method"] in ("dab", "carrier") else None,
            "capture_rate_sps": _number(reading["detail"].get("capture_rate"), 1_000_000_000, 1),
        },
    )
    manager.ppm_evidence = recent


def _clock(device):
    status = device.get("status") or {}
    settings = device.get("settings") or {}
    return {
        "model": CLOCK_MODELS.get(device.get("product_id")),
        "firmware": _version(device.get("firmware")),
        "gps_lock": _flag(status.get("sat_lock")),
        "pll_lock": _flag(status.get("pll_lock")),
        "signal_losses": _number(status.get("loss_count"), 255),
        "antenna_ok": _flag(status.get("antenna_ok")),
        "mode": status.get("mode") if status.get("mode") in ("PLL", "FLL") else None,
        "pps_enabled": _flag(status.get("pps_enabled")),
        "drive_ma": _number(settings.get("drive_ma"), 32),
        "outputs": [
            {
                "output": _number(out.get("n"), 2, 1),
                "enabled": _flag(out.get("enabled")),
                "hz": _number(out.get("hz"), 1_600_000_000),
            }
            for out in islice(settings.get("outputs", ()), 2)
        ],
    }


def _job(manager, dev, spec, now, metrics, owner):
    # Look up just the lease holder. Listing every historical job can copy
    # unrelated command lines and unbounded log text.
    job = manager.supervisor.get(owner) if owner else None
    if (
        not job
        or job.device != dev.key
        or job.state not in ("starting", "running", "restarting", "held", "stopping")
    ):
        return None
    station = manager.station(owner)
    bias, rate = None, None
    if station and station.device == spec.name:
        rate = _number(station.rate, 1_000_000_000, 1)
        with contextlib.suppress(ValueError):
            bias = biastee.wanted(station, spec)
    return {
        "state": job.state,
        "configured_rate_sps": rate,
        "bias_tee_requested": bias,
        "age_s": _age(now, job.started_at),
        "restarts": job.restarts,
        "progress_watch": job.flow_watch is not None,
        "stalls": job.stalls if job.flow_watch else None,
        "station_overflow_lines": metrics.overflows.get(owner, 0) if metrics else None,
    }


def _receiver(manager, resolved, now, last, measured, metrics, owner):
    spec, dev = resolved.spec, resolved.device
    driver = dev.driver if dev else spec.match.get("driver")
    driver = driver if driver in LOCAL_DRIVERS else None
    remote = bool(dev.remote or dev.get("node")) if dev else None

    def cached(row):
        if row and dev and not remote and not dev.serial_fallback and dev == row[0]:
            return {**row[2], "age_s": _age(now, row[1])}
        return None

    return {
        "driver": driver,
        "present": dev is not None,
        "remote": remote,
        "configured_ppm": _number(spec.ppm, 200, -200),
        "expected_clock": spec.clock if spec.clock in ("internal", "external") else None,
        "last_idle_probe": cached(last),
        "last_calibration": cached(measured),
        "bias_tee_support": biastee.support(driver or "").can,
        "bias_tee_default": _flag(spec.bias_tee),
        "active_job": _job(manager, dev, spec, now, metrics, owner) if dev else None,
    }


def _snapshot(manager, simulate: bool):
    """Capture one inventory and lease view. The private index stays off the wire."""
    now = time.time()
    simulated = simulate or isinstance(manager.backend, SimulatedBackend)
    source = getattr(manager, "clock_evidence", None)
    probes, gnss = source() if source and not simulated else ({}, None)
    metrics = getattr(manager, "metrics", None)
    ppm = {} if simulated else getattr(manager, "ppm_evidence", {})
    radios = manager.resolved
    index = [
        (name, r, manager.leases.holder(r.device.key) if r.device else None)
        for name, r in islice(radios.items(), MAX_RADIOS)
    ]
    clocks = gnss[1].get("bodnar", []) if gnss else []
    release = re.split("[+-]", os.uname().release, maxsplit=1)[0] if hasattr(os, "uname") else None
    payload = {
        "schema": 1,
        "sdrbox": __version__,
        "platform": sys.platform,
        "kernel": _version(release),
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "simulated": simulated,
        "evidence": "Cached observations only. Null means unavailable. Review before sharing.",
        "truncated": len(radios) > MAX_RADIOS or len(clocks) > bodnar.MAX_DEVICES,
        "radios": [
            _receiver(manager, r, now, probes.get(name), ppm.get(name), metrics, owner)
            for name, r, owner in index
        ],
        "gpsdo_age_s": _age(now, gnss[0]) if gnss else None,
        "gpsdo": [_clock(row) for row in islice(clocks, bodnar.MAX_DEVICES)] if gnss else None,
        "usb_error_lines": metrics.monitored_usb_errors if metrics and not simulated else None,
    }
    return payload, index


def _encode(payload: dict, *, indent=None) -> bytes:
    data = json.dumps(payload, indent=indent, allow_nan=False).encode()
    if len(data) > MAX_BYTES:
        raise ValueError("Hardware snapshot exceeds the download limit.")
    return data


def report(manager, simulate: bool) -> bytes:
    """Portable allowlist only. Never include names from the dashboard view."""
    payload, _ = _snapshot(manager, simulate)
    return _encode(payload, indent=2)


def _failures(manager):
    # One last unsuccessful launch per configured receiver, no job history or logs.
    failed = {}
    for station in islice(manager.config.stations.values(), MAX_STATIONS):
        job = manager.supervisor.get(station.name)
        if job and job.state == "failed":
            prior = failed.get(station.device)
            if not prior or prior.started_at < job.started_at:
                failed[station.device] = job
    return failed


def diagnostics(manager, simulate: bool) -> bytes:
    """Named local view. No commands, kernel lines, device keys or message bodies."""
    payload, index = _snapshot(manager, simulate)
    metrics = getattr(manager, "metrics", None)
    failed = _failures(manager)
    payload["truncated"] |= len(manager.config.stations) > MAX_STATIONS
    for row, (name, resolved, owner) in zip(payload["radios"], index, strict=True):
        dev = resolved.device
        job = row["active_job"]
        row["name"] = name[:64]
        if not dev:
            row["availability"] = "unavailable"
        elif name in manager.silent:
            row["availability"] = "unresponsive"
        elif job:
            row["availability"] = job["state"]
        elif owner or dev.get("in_use") or name in manager.holders:
            row["availability"] = "busy"
        else:
            row["availability"] = "idle"
        if job:
            st = manager.station(owner)
            if st and st.device == name:
                job["station"] = st.name[:64]
                job["decoder"] = (st.decoder or st.run)[:48]
                job["messages"] = metrics.messages.get(owner, 0) if metrics else None
        elif dev and (prior := failed.get(name)) and prior.device == dev.key:
            row["failed_station"] = prior.name[:64]
            if prior.missing:
                row["failure"] = "missing program"
            elif prior.stall_error:
                row["failure"] = "progress timeout"
            elif prior.limit_error:
                row["failure"] = "resource limit"
            else:
                row["failure"] = "station failed"
    return _encode(payload)
