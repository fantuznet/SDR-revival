"""Measured points for the RF map: one noise-floor reading with a radio, here.

The RF map panel's **Measure here** (and its walking survey, which repeats
it as the browser moves) asks for one reading on a free radio at the map's
frequency: `sdrdsp noisemap` over 1 MHz around it, at the radio's survey gain
(the Antenna survey's noise check uses the same), receive only. The reading
is tagged with where it was taken:

    device   the browser's own position (a phone or laptop carried around;
             browsers give it only over https or on localhost)
    gps      this box's last GPS fix (GPS panel), when it is recent
    picked   a place clicked on the map
    box      the box's own position, when nothing better is known

A radio busy with a station can still be used: with take_over the station
is stopped for the reading (a couple of seconds) and started again, as the
Antenna survey does. Busy radios say so in the list.

The reading is kept in the RF map store (sdrdsp.rfmap.measured), which bends the
estimate towards it.
"""

from __future__ import annotations

import hmac
import json
import math
import secrets
import time
from typing import Any

from . import biastee, sdrdsp_jobs
from .gainmodel import stored_stages

OWNER = "rf map survey"
TIMEOUT_S = 90.0
SPAN_HZ = 1e6
GPS_FRESH_S = 600.0
MAX_ANTENNA = 48
MAX_ROW = 4096
MAX_DETAIL = 400


class MeasureError(Exception):
    def __init__(self, msg: str, status: int = 422):
        super().__init__(msg)
        self.status = status


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def _coordinates(lat, lon) -> tuple[float, float] | None:
    lat, lon = _number(lat), _number(lon)
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return lat, lon


def _result(code: int, output: str) -> dict:
    """A failed process, malformed row or partial sweep must never become a reading."""
    if code:
        tail = output[-MAX_DETAIL:].strip().splitlines()
        detail = f": {tail[-1]}" if tail else ""
        raise MeasureError(f"the reading failed (exit {code}){detail}", 502)
    row = None
    for line in output.splitlines():
        if not line.lstrip().startswith("{") or len(line) > MAX_ROW:
            continue
        try:
            candidate = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if candidate.get("event") == "noisemap":
            if row is not None:
                raise MeasureError("the reading failed: multiple noise readings", 502)
            row = candidate
    if row is None:
        raise MeasureError("the reading failed: no noise reading returned", 502)
    fields = {}
    for key, low, high in (
        ("floor_db", -250, 50),
        ("peak_db", -300, 50),
        ("clip_pct", 0, 100),
        ("signals", 0, 1_000_000),
    ):
        if key != "floor_db" and key not in row:
            continue
        number = _number(row[key]) if type(row.get(key)) in (int, float) else None
        if (
            number is None
            or not low <= number <= high
            or (key == "signals" and not number.is_integer())
        ):
            raise MeasureError(f"the reading failed: invalid {key}", 502)
        fields[key] = int(number) if key == "signals" else number
    if stages := stored_stages(row.get("gain_stages")):
        fields["gain_stages"] = stages
    return fields


def demo_floor(lat: float, lon: float, freq: float) -> float:
    """--simulate: a made-up but steady noise field, so a walk in demo mode
    draws something (a noisy patch north-west of 46.5, 7.0, like the demo town)."""
    town = 9 * math.exp(-(((lat - 46.53) / 0.02) ** 2 + ((lon - 6.97) / 0.03) ** 2))
    ripple = 2.5 * math.sin(lat * 700) + 2 * math.cos(lon * 520)
    del freq  # the same field on every band
    return round(-82 + town + ripple, 1)


class Measurer:
    def __init__(self, manager: Any, runner=None, clock=time.time):
        from . import bench

        self.manager = manager
        self.runner = runner or bench.run
        self.clock = clock
        self._identity_key = secrets.token_bytes(32)

    def _receiver_id(self, name, resolved, stations) -> str:
        # The same dashboard name can resolve to a new USB radio on hotplug.
        # Consent to pause a station also expires if the radio changes jobs.
        key = repr((name, resolved.device.key, resolved.spec, tuple(sorted(stations))))
        return hmac.digest(self._identity_key, key.encode(), "sha256").hex()

    @property
    def demo(self) -> bool:
        return bool(getattr(getattr(self.manager, "settings", None), "demo", False))

    def _stations(self, name: str) -> list[str]:
        try:
            key = self.manager.device_key(name)
            return [j.name for j in self.manager.supervisor.active_on(key)]
        except Exception:
            return []

    def _busy(self, name: str, jobs: list[str]) -> str | None:
        if jobs:
            return ", ".join(jobs)
        try:
            return self.manager.leases.holder(self.manager.device_key(name))
        except Exception:
            return None

    def radios(self, freq: float | None = None) -> list[dict]:
        """Every configured radio: free or not, and whether it reaches freq."""
        from .capabilities import ranges
        from .survey import NOISE_GAIN, noise_gain

        out = []
        for name, r in (getattr(self.manager, "resolved", None) or {}).items():
            dev = r.device
            driver = dev.driver if dev is not None else r.spec.match.get("driver", "")
            # noisemap tunes the full span on the radio. It does not apply a
            # separate upconverter LO, even when a station can use one.
            reach = ranges(driver, dict(r.spec.options))
            stations = self._stations(name)
            busy = self._busy(name, stations)
            why = ""
            if dev is None:
                why = r.problem or "not plugged in"
            elif dev.remote:
                why = "on an edge node: measure there"
            elif dev.get("in_use") and not stations:
                busy = busy or "another program"
                why = f"busy with {busy}: release the radio first"
            elif driver not in NOISE_GAIN:
                why = "noise readings are unavailable on this driver"
            elif not self.demo and not dev.selectable_by_serial:
                why = "choose a radio with a unique serial number"
            elif freq is not None and not any(
                lo <= freq - SPAN_HZ / 2 and freq + SPAN_HZ / 2 <= hi for lo, hi in reach
            ):
                why = "does not reach the full 1 MHz survey band at this frequency"
            can_switch = (
                dev is not None
                and not dev.remote
                and biastee.controllable(driver, dev, r.spec, getattr(self.manager, "config", None))
            )
            # A station can pause for a reading; another tool's lease cannot.
            kept = self.manager.kept(name)
            takeable = bool(stations and not why and not kept)
            if kept and not why:  # a recording is not cut in two for a reading
                why = f"it {kept}, wait for that"
            elif busy and not why:
                why = f"busy with {busy}" + ("" if takeable else ": wait for it")
            out.append(
                {
                    "device": name,
                    "driver": driver,
                    "gain": noise_gain(
                        driver, *((freq - SPAN_HZ / 2, freq + SPAN_HZ / 2) if freq else ())
                    ),
                    "bias_control": can_switch,
                    "bias": bool(r.spec.bias_tee),
                    "receiver_id": self._receiver_id(name, r, stations) if dev else None,
                    "volts": biastee.support(driver).volts,
                    "busy": busy,
                    "ok": not why,
                    "take_over": takeable,
                    "why": why,
                }
            )
        return out

    def auto_position(self) -> dict | None:
        """Use the same fallback order for the survey controls and the capture."""
        fix = getattr(getattr(self.manager, "gps", None), "last_fix", None)
        if isinstance(fix, dict) and (self.demo or not fix.get("simulated")):
            when = _number(fix.get("time"))
            coords = _coordinates(fix.get("lat"), fix.get("lon"))
            if coords and when is not None and when > 0 and 0 <= self.clock() - when < GPS_FRESH_S:
                return {"lat": coords[0], "lon": coords[1], "source": "gps"}
        here = getattr(getattr(self.manager, "settings", None), "location", None)
        if (
            isinstance(here, (tuple, list))
            and len(here) >= 2
            and (coords := _coordinates(here[0], here[1]))
        ):
            return {"lat": coords[0], "lon": coords[1], "source": "box"}
        return None

    def position(self, body: dict) -> dict:
        """Where the reading is from: given in the request, else the GPS fix, else the box."""
        if "lat" in body or "lon" in body:
            coords = _coordinates(body.get("lat"), body.get("lon"))
            if not coords:
                raise MeasureError("lat -90..90, lon -180..180")
            src = "device" if body.get("source") == "device" else "picked"
            out = {"lat": coords[0], "lon": coords[1], "source": src}
            if body.get("acc_m") is not None:
                accuracy = _number(body["acc_m"])
                if accuracy is None or accuracy < 0:
                    raise MeasureError("position accuracy must be a finite distance in metres")
                out["acc_m"] = round(accuracy, 1)
            return out
        if where := self.auto_position():
            return where
        raise MeasureError(
            "no position for the reading: allow this device's position, click the map, "
            "or set the box's position"
        )

    def measure(self, device: str, freq: float, body: dict) -> dict:
        """One reading; the point to keep (not saved here)."""
        from .calibration import _prefix

        if not 9e3 <= freq <= 6e9:
            raise MeasureError("frequency must be between 9 kHz and 6 GHz")
        if not isinstance(body.get("take_over", False), bool):
            raise MeasureError("take_over must be a boolean")
        antenna = body.get("antenna", "")
        if not isinstance(antenna, str) or len(antenna) > MAX_ANTENNA or not antenna.isprintable():
            raise MeasureError(f"antenna needs up to {MAX_ANTENNA} printable characters")
        antenna = antenna.strip()
        where = self.position(body)
        resolved = self.manager.resolved.get(device)
        radios = {r["device"]: r for r in self.radios(freq)}
        rx = radios.get(device)
        if rx is None:
            raise MeasureError(f"unknown radio {device!r}", 404)
        if "bias_tee" in body and (body["bias_tee"] is not False or not rx["bias_control"]):
            raise MeasureError("Only bias_tee: false is allowed, on a switchable radio.")
        paused: list[str] = []
        if not rx["ok"]:
            if not (rx["take_over"] and body.get("take_over") is True):
                hint = " (tick 'pause its station' to use it)" if rx["take_over"] else ""
                raise MeasureError(f"{device}: {rx['why']}{hint}", 409 if rx["busy"] else 422)
            paused = self._stations(device)
        point = {
            **where,
            "freq": freq,
            "device": device,
            "driver": rx["driver"],
            "gain": rx["gain"],
            "time": self.clock(),
        }
        r = self.manager.resolved.get(device)
        if r is None or r != resolved or r.device is None:
            raise MeasureError("receiver changed, refresh the radio list", 409)
        powered = body.get("bias_tee", rx["bias"])
        if self._receiver_id(device, r, paused) != rx["receiver_id"] or (
            (powered or "receiver_id" in body) and body.get("receiver_id") != rx["receiver_id"]
        ):
            raise MeasureError(
                "Radio or station changed. Refresh the panel and check antenna power.", 409
            )
        if powered and body.get("confirm_dc") is not True:
            raise MeasureError("Confirm that the connected equipment accepts DC power.")
        if antenna:
            point["antenna"] = antenna
        if rx["bias_control"] or powered:
            point["bias_tee"] = powered
        if self.demo:
            target, settings = "simulate", []
        else:
            target = sdrdsp_jobs.target(r.device, r.spec.options)
            options = biastee.device_settings(r.spec, r.device.driver)
            if rx["bias_control"]:
                # A previous station may have left DC on. Explicitly request
                # off even when the radio has no configured power preference.
                options.update(biastee.soapy_setting(r.device.driver, point["bias_tee"]))
            settings = [x for k, v in options.items() for x in ("--setting", f"{k}={v}")]
        key = lease = None
        stopped = []
        try:
            for name in paused:
                self.manager.stop_station(name)
                stopped.append(name)
            if stopped:
                point["paused"] = stopped
            if not self.demo:
                from .leases import DeviceBusy

                key = self.manager.device_key(device)
                # A paused station lets go of its radio within a moment.
                deadline = time.monotonic() + (8.0 if paused else 0.0)
                while True:
                    try:
                        lease = self.manager.leases.acquire(key, OWNER)
                        break
                    except DeviceBusy as exc:
                        if time.monotonic() >= deadline:
                            key = None
                            raise MeasureError(f"{device} is busy: {exc}", 409) from None
                        time.sleep(0.2)
            argv = [
                *_prefix(None, None),
                "noisemap",
                target,
                "--bands",
                f"{freq - SPAN_HZ / 2:.0f}:{freq + SPAN_HZ / 2:.0f}",
                "--gains",
                f"{rx['gain']:g}",
                "--dwell",
                "0.2",
                "--antenna",
                "rf map survey",
                *settings,
            ]
            # The paused jobs have stopped. Recheck the receiver with the original
            # list, without giving permission to interrupt any new jobs.
            if (
                self.manager.resolved.get(device) != r
                or self._receiver_id(device, r, paused) != rx["receiver_id"]
            ):
                raise MeasureError("receiver changed, refresh the radio list", 409)
            code, out = self.runner(argv, TIMEOUT_S)
        finally:
            if key and lease is not None:
                self.manager.leases.release(key, OWNER, lease)
            for name in stopped:
                try:
                    self.manager.put_back(name, "a noise measurement")
                except Exception as exc:  # said in the answer; the station panel shows it too
                    point.setdefault("restart_errors", []).append(f"{name}: {exc}")
        point.update(_result(code, out))
        if self.demo:
            point["floor_db"] = demo_floor(point["lat"], point["lon"], freq)
            point["simulated"] = True
        return point
