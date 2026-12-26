"""FM stations a radio hears, by name: who is on the air, how far, what is unusual.

A radio runs the `fm-stations` experiment (`sdrdsp invent live fm-stations`) on
a slice of the FM band. Its results land in the message store, and this panel
folds them into one row per station. Distant stations come first: a station
from a thousand kilometres away is often gone within the hour.

The band is that of the country in `regions:` or `licence:`. sdrdsp asks the box's
position again, which says more exactly where it is.

    GET  /api/fm?hours=24     radios, running finders, stations heard
    POST /api/fm/listen       {"device": "rtl", "freq": "98M"}
"""

from __future__ import annotations

import time
from collections.abc import Iterator

from . import callprefixes, location, monitors, regions
from .units import parse_freq

NAME = "fm-stations"  # the experiment
DEFAULT_HZ = 98_000_000
DEFAULT_IN = {"JP": 82_000_000}  # in the lower part of the band, which ends at 99 MHz
# MHz. The same bands as sdrdsp/broadcastbands.py, which names the sources; a test
# keeps them equal.
BAND_REGION = {1: (87.5, 108.0), 2: (87.5, 108.0), 3: (87.0, 108.0)}
BAND_IN = {"JP": (76.0, 99.0), "BR": (76.0, 108.0)}
ANYWHERE = (76.0, 108.0)
MAX_STATIONS = 500
SAID = ("name", "type", "transmitter", "km", "bearing_deg")  # a later scan may miss them


def _sighting(s: dict, when: float, station: str) -> dict:
    return {
        "frequency_hz": round(s["frequency_hz"]),
        "level_db": s["level_db"],
        "pi": s["pi"],
        "stereo": bool(s["stereo"]),
        "countries": list(s["countries"]),
        "at_least": bool(s["at_least"]),
        "distant": bool(s["distant"]),
        **{k: s[k] for k in SAID},
        "credit": s.get("credit"),  # not in results of older versions
        "station": station,
        "heard": 1,
        "first": when,
        "last": when,
    }


def _sightings(result: dict, when: float, station: str) -> Iterator[dict]:
    return (_sighting(s, when, station) for s in result["stations"])


def _merge(a: dict, b: dict) -> dict:
    old, new = (a, b) if a["last"] <= b["last"] else (b, a)
    kept = {k: old[k] for k in (*SAID, "pi") if new[k] is None}
    return {
        **new,
        **kept,
        "credit": old["credit"] if "transmitter" in kept else new["credit"],
        "at_least": old["at_least"] if "km" in kept else new["at_least"],
        "countries": new["countries"] or old["countries"],
        "distant": old["distant"] or new["distant"],
        "stereo": old["stereo"] or new["stereo"],
        "heard": old["heard"] + new["heard"],
        "first": min(old["first"], new["first"]),
    }


def _add(rows: dict, row: dict) -> bool:
    """One row per station and frequency: when conditions open, two can share one."""
    key = (row["frequency_hz"], row["pi"])
    if key in rows:
        rows[key] = _merge(rows[key], row)
    elif len(rows) >= MAX_STATIONS:
        return False
    else:
        rows[key] = row
    return True


def stations(rows: list[dict]) -> list[dict]:
    """Distant stations first, then up the band. A station heard without its code
    counts for the one with a code on that frequency, if there is only one."""
    coded: dict[int, list[dict]] = {}
    for r in rows:
        if r["pi"]:
            coded.setdefault(r["frequency_hz"], []).append(r)
    out = [r for named in coded.values() for r in named]
    for r in rows:
        if r["pi"]:
            continue
        same = coded.get(r["frequency_hz"], [])
        if not same:
            out.append(r)
        elif len(same) == 1:
            out[next(i for i, o in enumerate(out) if o is same[0])] = _merge(same[0], r)
    return sorted(out, key=lambda r: (not r["distant"], r["frequency_hz"], r["pi"] or ""))


def country_of(config) -> str | None:
    """The country the receive side is set up for, if the stations file says so."""
    try:
        code = regions.plan(config).country
    except ValueError:  # `sdrbox check` says what is wrong
        return None
    return code if code in callprefixes.KNOWN else None


def band(country: str | None) -> tuple[float, float]:
    """The FM band in MHz. Of a country nobody named, all that is FM anywhere."""
    if country is None:
        return ANYWHERE
    return BAND_IN.get(country) or BAND_REGION[callprefixes.itu_region(country) or 1]


def band_text(country: str | None) -> str:
    if country is None:
        return "The FM band runs from 87.5 to 108 MHz, in Japan and Brazil from 76 MHz."
    low, high = band(country)
    return f"The FM band runs from {low:g} to {high:g} MHz here ({country})."


def _told(config, country: str | None) -> dict | None:
    """The position tells sdrdsp the country. Without one it hears it from here."""
    try:
        known = location.standing(config) is not None
    except ValueError:  # a position that cannot be read helps sdrdsp no more than none
        known = False
    return {"country": country} if country and not known else None


def _centre(value, country: str | None = None) -> int:
    if value in ("", None):
        return DEFAULT_IN.get(country, DEFAULT_HZ)
    try:
        if not isinstance(value, (str, int, float)) or len(str(value)) > 32:
            raise ValueError
        hz = parse_freq(value)
    except (ValueError, OverflowError):
        raise ValueError("Use a frequency such as 98M.") from None
    low, high = band(country)
    if not low * 1e6 <= hz <= high * 1e6:
        raise ValueError(band_text(country))
    return hz


def make_extension(args, config, manager):
    from .extensions import Extension

    class FMStations(Extension):
        name = "fmstations"
        script = "fmstations.js"
        page = "spectrum"

        def __init__(self):
            self.heard = monitors.Heard(NAME, _sightings, _add)

        def routes(self, app):
            from fastapi import HTTPException

            @app.get("/api/fm")
            def live(hours: float = 24.0):
                hours = max(0.1, min(hours, monitors.MAX_HOURS))
                store = getattr(manager, "message_store", None)
                found = self.heard.read(store, hours, time.time()) if store is not None else {}
                country = country_of(manager.config)
                return {
                    "default_hz": DEFAULT_IN.get(country, DEFAULT_HZ),
                    "band": band_text(country),
                    "receivers": monitors.receivers(manager, NAME),
                    "running": monitors.running(manager, NAME, DEFAULT_HZ),
                    "hours": hours,
                    "store": store is not None,
                    **{k: v for k, v in found.items() if k != "rows"},
                    "stations": stations(found.get("rows", [])),
                }

            @app.post("/api/fm/listen")
            def listen(body: dict):
                try:
                    country = country_of(manager.config)
                    hz = _centre(body.get("freq"), country)
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from None
                options = _told(manager.config, country)
                return monitors.listen_or_refuse(manager, NAME, body.get("device"), hz, options)

        def status(self):
            return monitors.status(manager, NAME)

    return FMStations()
