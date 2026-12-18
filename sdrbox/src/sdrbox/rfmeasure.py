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

import json
import math
import time
from typing import Any

from . import biastee

OWNER = "rf map survey"
TIMEOUT_S = 90.0
SPAN_HZ = 1e6
GPS_FRESH_S = 600.0
SOURCES = ("device", "gps", "picked", "box")


class MeasureError(Exception):
    def __init__(self, msg: str, status: int = 422):
        super().__init__(msg)
        self.status = status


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

    @property
    def demo(self) -> bool:
        return bool(getattr(getattr(self.manager, "settings", None), "demo", False))

    def _stations(self, name: str) -> list[str]:
        try:
            key = self.manager.device_key(name)
            return [j.name for j in self.manager.supervisor.active_on(key)]
        except Exception:
            return []

    def _busy(self, name: str) -> str | None:
        jobs = self._stations(name)
        if jobs:
            return jobs[0]
        try:
            return self.manager.leases.holder(self.manager.device_key(name))
        except Exception:
            return None

    def radios(self, freq: float | None = None) -> list[dict]:
        """Every configured radio: free or not, and whether it reaches freq."""
        from .capabilities import ranges
        from .survey import NOISE_GAIN

        out = []
        for name, r in (getattr(self.manager, "resolved", None) or {}).items():
            driver = r.spec.match.get("driver", "") if r else ""
            reach = ranges(driver, dict(r.spec.options), r.spec.upconverter) if r else []
            ok_freq = freq is None or not reach or any(lo <= freq <= hi for lo, hi in reach)
            why = ""
            if r.device is None and not self.demo:
                why = r.problem or "not plugged in"
            elif r.device is not None and r.device.remote:
                why = "on an edge node: measure there"
            elif not ok_freq:
                why = "does not reach this frequency"
            busy = self._busy(name)
            # A station can pause for a reading; another tool's lease cannot.
            takeable = bool(busy and not why and self._stations(name))
            if busy and not why:
                why = f"busy with {busy}" + ("" if takeable else ": wait for it")
            out.append(
                {
                    "device": name,
                    "driver": driver,
                    "gain": NOISE_GAIN.get(driver, 20.0),
                    "busy": busy,
                    "ok": not why,
                    "take_over": takeable,
                    "why": why,
                }
            )
        return out

    def position(self, body: dict) -> dict:
        """Where the reading is from: given in the request, else the GPS fix, else the box."""
        lat, lon = body.get("lat"), body.get("lon")
        if lat is not None or lon is not None:
            try:
                lat, lon = float(lat), float(lon)
            except (TypeError, ValueError):
                raise MeasureError("lat and lon must be numbers") from None
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise MeasureError("lat -90..90, lon -180..180")
            src = body.get("source") if body.get("source") in SOURCES else "picked"
            out = {"lat": lat, "lon": lon, "source": src}
            try:
                if body.get("acc_m") is not None:
                    out["acc_m"] = round(float(body["acc_m"]), 1)
            except (TypeError, ValueError):
                pass
            return out
        gps = getattr(self.manager, "gps", None)
        fix = getattr(gps, "last_fix", None) if gps else None
        if fix and self.clock() - float(fix.get("time") or 0) < GPS_FRESH_S:
            return {"lat": float(fix["lat"]), "lon": float(fix["lon"]), "source": "gps"}
        here = getattr(getattr(self.manager, "settings", None), "location", None)
        if here:
            return {"lat": float(here[0]), "lon": float(here[1]), "source": "box"}
        raise MeasureError(
            "no position for the reading: allow this device's position, click the map, "
            "or set the box's position"
        )

    def measure(self, device: str, freq: float, body: dict) -> dict:
        """One reading; the point to keep (not saved here)."""
        from .calibration import _prefix

        if not 9e3 <= freq <= 6e9:
            raise MeasureError("frequency must be between 9 kHz and 6 GHz")
        where = self.position(body)
        radios = {r["device"]: r for r in self.radios(freq)}
        rx = radios.get(device)
        if rx is None:
            raise MeasureError(f"unknown radio {device!r}", 404)
        paused: list[str] = []
        if not rx["ok"]:
            if not (rx["take_over"] and body.get("take_over")):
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
        r = self.manager.resolved[device]
        if self.demo:
            target, settings = "simulate", []
        else:
            target = f"{r.device.driver}:serial={r.device.serial}"
            settings = [
                x
                for k, v in biastee.device_settings(r.spec, r.device.driver).items()
                for x in ("--setting", f"{k}={v}")
            ]
        key = None
        for name in paused:
            self.manager.stop_station(name)
        if paused:
            point["paused"] = paused
        try:
            if not self.demo:
                from .leases import DeviceBusy

                key = self.manager.device_key(device)
                # A paused station lets go of its radio within a moment.
                deadline = time.monotonic() + (8.0 if paused else 0.0)
                while True:
                    try:
                        self.manager.leases.acquire(key, OWNER)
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
            code, out = self.runner(argv, TIMEOUT_S)
        finally:
            if key:
                self.manager.leases.release(key, OWNER)
            for name in paused:
                try:
                    self.manager.start_station(name)
                except Exception as exc:  # said in the answer; the station panel shows it too
                    point.setdefault("restart_errors", []).append(f"{name}: {exc}")
        row = None
        for line in out.splitlines():
            if line.startswith('{"event": "noisemap"'):
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
        if row is None:
            tail = (out.strip().splitlines() or [f"exit {code}"])[-1]
            raise MeasureError(f"the reading failed: {tail}", 502)
        point.update(
            floor_db=row["floor_db"],
            peak_db=row.get("peak_db"),
            signals=row.get("signals"),
            clip_pct=row.get("clip_pct"),
        )
        if self.demo:
            point["floor_db"] = demo_floor(point["lat"], point["lon"], freq)
            point["simulated"] = True
        return point
