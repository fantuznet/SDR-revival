"""What each radio can really do, and the dashboard menu built from it.

One table per radio family (CAPS) says what the hardware can do: tuning
range, sample rates, transmit, bias tee, external clock, and how a converter
board widens the range. FEATURES lists every job sdrbox can start on a radio,
each with what it needs (a frequency, a local USB radio, sdrdsp). The two
together give, for every configured radio, the full menu of things it can
do, with the ones it cannot do kept in the list but disabled, with the
reason: a genuine hardware limit (the bladeRF without its XB-200 cannot hear
2 m), never a guess about how the box is used.

Quick starts run as stations that are not in the stations file ("quick
stations", `<feature>@<device>`): same supervisor, same lease, same TX guard.

    GET  /api/features                           the menu of every radio
    POST /api/devices/<device>/features/<id>/start
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from . import biastee, components, oscompat, regions
from .config import Station, xb200_filter
from .extensions import Extension
from .inventory import AIRSPYHF_RANGES, Device, wider_model
from .sdrdsp_jobs import DRIVERS, INVENT_FEED, INVENT_LIVE, INVENT_NO_RADIO
from .units import format_hz


@dataclass(frozen=True)
class Caps:
    label: str
    rx: tuple[float, float]  # Hz, the radio alone
    rates: tuple[float, ...]  # sample rates it does well (S/s)
    bits: int
    tx: bool = False
    bias_tee: str = ""  # "" = none; else where it applies
    ext_clock: bool = False  # 10 MHz reference input
    converters: tuple[str, ...] = ()  # boards that widen the range, in words


CAPS: dict[str, Caps] = {
    "rtlsdr": Caps(
        "RTL-SDR",
        (24e6, 1766e6),
        (1.024e6, 1.4e6, 1.8e6, 2.048e6, 2.4e6),
        8,
        bias_tee="RTL-SDR Blog V3/V4 only (4.5 V, 180 mA); generic sticks have none",
        converters=("Blog V3 direct sampling: 0.5-28.8 MHz (direct_sampling: 2)",),
    ),
    "airspy": Caps(
        "Airspy R2 / Mini",
        (24e6, 1800e6),
        (2.5e6, 3e6, 6e6, 10e6),
        12,
        bias_tee="4.5 V on the antenna port. Check the current limit before powering a load.",
        ext_clock=True,
        converters=("SpyVerter: HF and below, 120 MHz offset (upconverter: spyverter)",),
    ),
    "airspyhf": Caps(
        "Airspy HF+",
        (9e3, 260e6),  # with a gap: ranges() has both parts
        (192e3, 384e3, 768e3),
        16,
    ),
    "sdrplay": Caps(
        "SDRplay RSP",
        (1e3, 2000e6),
        (250e3, 500e3, 1e6, 2e6, 3e6, 4e6, 5e6, 6e6, 8e6, 10e6),
        14,
        bias_tee="models after the RSP1, on one input (4.7 V, 100 mA)",
    ),
    "hackrf": Caps(
        "HackRF One",
        (1e6, 6000e6),
        (2e6, 4e6, 8e6, 10e6, 20e6),
        8,
        tx=True,
        bias_tee="3.0-3.3 V, 50 mA max on the antenna port (antenna port power)",
        ext_clock=True,
    ),
    "bladerf": Caps(
        "bladeRF x115",
        (300e6, 3800e6),
        (2e6, 4e6, 5e6, 10e6, 20e6, 40e6),
        12,
        tx=True,
        bias_tee="none on the bladeRF 1 (x40/x115); only the bladeRF 2.0 micro has one",
        ext_clock=True,
        converters=("XB-200 transverter: 60 kHz-300 MHz (xb200: auto)",),
    ),
}


def ranges(
    driver: str,
    options: dict[str, Any],
    upconverter: int = 0,
    radio: Device | dict[str, str] | None = None,
) -> list[tuple[float, float]]:
    """RF ranges a configured radio reaches, with the converter boards its
    device entry declares (xb200 / direct_samp options, `upconverter:`).
    `radio` tells models apart that share a driver."""
    if driver == "airspyhf":
        return list(AIRSPYHF_RANGES)
    caps = CAPS.get(driver)
    if caps is None:
        return []
    lo, hi = caps.rx
    if model := wider_model(radio):
        lo = float(model[1][0])
    out = [(lo, hi)]
    if driver == "bladerf" and xb200_filter(options) != "disabled":
        out = [(60e3, hi)]
    if driver == "rtlsdr" and str(
        options.get("direct_samp", options.get("direct_sampling", "0"))
    ) in (
        "1",
        "2",
    ):
        out.append((0.5e6, 28.8e6))
    if upconverter > 0:  # an upconverter (SpyVerter) shifts the radio's range down
        out.append((max(1e3, lo - upconverter), max(1e3, hi - upconverter)))
    return out


def reaches(rs: list[tuple[float, float]], freq: float) -> bool:
    return any(lo <= freq <= hi for lo, hi in rs)


@dataclass(frozen=True)
class Feature:
    id: str
    label: str
    group: str
    run: str  # station run type, or "free" (press Free) / "view" (dashboard view) / "info"
    freq: float | None = None
    fields: dict[str, Any] = field(default_factory=dict)
    local_only: bool = False  # opens the USB device itself (no edge-node radios)
    sdrdsp: bool = False  # needs an sdrdsp source for the driver
    drivers: tuple[str, ...] = ()  # only these (empty: any)
    hint: str = ""
    needs: str = ""  # component (components.txt) whose programs it runs; sdrdsp implied
    span: tuple[float, float] | None = None  # an RF range it needs part of (sweeps)
    never: str = ""  # why no radio can do it (listed, always disabled)
    rate: float = 0  # S/s it needs at once

    def component(self) -> str:
        return self.needs or ("sdrdsp" if self.sdrdsp else "")


FEATURES: tuple[Feature, ...] = (
    Feature(
        "explore",
        "Free for SDR++ / GNU Radio (explore)",
        "Use it yourself",
        "free",
        hint="stops its job, the radio waits for you",
    ),
    Feature("spectrum", "Live spectrum and waterfall", "Use it yourself", "view", sdrdsp=True),
    Feature(
        "adsb",
        "Aircraft (ADS-B, readsb)",
        "Decode",
        "decoder",
        1090e6,
        {"decoder": "readsb"},
        local_only=True,
        needs="adsb",
    ),
    Feature(
        "ism",
        "ISM sensors 433 MHz (rtl_433)",
        "Decode",
        "decoder",
        433.92e6,
        {"decoder": "rtl_433"},
        needs="decoders",
    ),
    Feature(
        "ism868",
        "ISM sensors 868 MHz (rtl_433)",
        "Decode",
        "decoder",
        868.3e6,
        {"decoder": "rtl_433"},
        needs="decoders",
    ),
    Feature(
        "aprs",
        "APRS 144.800 MHz (Dire Wolf)",
        "Decode",
        "decoder",
        144.8e6,
        {"decoder": "direwolf"},
        needs="decoders",
    ),
    Feature(
        "cb-packet",
        "CB packet radio, channel 24, 27.235 MHz (Dire Wolf)",
        "Decode",
        "decoder",
        27.235e6,
        {"decoder": "direwolf"},
        needs="decoders",
        hint="needs an antenna for 27 MHz",
    ),
    Feature(
        "ais",
        "Ships (AIS 162 MHz, AIS-catcher)",
        "Decode",
        "decoder",
        162e6,
        {"decoder": "ais-catcher"},
        needs="ais-acars",
    ),
    Feature(
        "acars",
        "Aircraft messages (ACARS 131.5-131.8 MHz, acarsdec)",
        "Decode",
        "decoder",
        131.725e6,
        {"decoder": "acarsdec"},
        needs="ais-acars",
    ),
    Feature(
        "pager",
        "Pagers, DAPNET 439.9875 MHz (multimon-ng)",
        "Decode",
        "decoder",
        439.9875e6,
        {"decoder": "multimon"},
        needs="decoders",
    ),
    Feature(
        "watch-2m",
        "Watch 2 m calling 145.500 MHz (signal events)",
        "Listen",
        "sdrdsp",
        145.5e6,
        {"command": "rx", "mode": "nbfm", "events": "signal"},
        sdrdsp=True,
    ),
    Feature(
        "watch-70cm",
        "Watch 70 cm 433.500 MHz (signal events)",
        "Listen",
        "sdrdsp",
        433.5e6,
        {"command": "rx", "mode": "nbfm", "events": "signal"},
        sdrdsp=True,
    ),
    Feature(
        "airband",
        "Airband guard 121.500 MHz (AM, signal events)",
        "Listen",
        "sdrdsp",
        121.5e6,
        {"command": "rx", "mode": "am", "events": "signal"},
        sdrdsp=True,
    ),
    Feature(
        "watch-cb",
        "Watch CB channel 9, 27.065 MHz FM (signal events)",
        "Listen",
        "sdrdsp",
        27.065e6,
        {"command": "rx", "mode": "nbfm", "events": "signal"},
        sdrdsp=True,
        hint="needs an antenna for 27 MHz",
    ),
    Feature(
        "hunt-433",
        "Burst hunter 433 MHz (gadget hunt)",
        "Listen",
        "sdrdsp",
        433.92e6,
        {"command": "hunt", "band": "433"},
        sdrdsp=True,
    ),
    Feature(
        "hunt-868",
        "Burst hunter 868 MHz (gadget hunt)",
        "Listen",
        "sdrdsp",
        868.3e6,
        {"command": "hunt", "band": "868"},
        sdrdsp=True,
    ),
    Feature(
        "meteor-iq",
        "Record Meteor-M LRPT pass (137.9 MHz, 15 min)",
        "Record",
        "sdrdsp",
        137.9e6,
        {"command": "record", "channel": "200k", "seconds": 900},
        sdrdsp=True,
    ),
    *(
        Feature(
            f"invent-{name}",
            f"Experiment: {name} (live)",
            "Experiments (sdrdsp invent live)",
            "sdrdsp",
            freq,
            {"command": "invent", "name": name},
            sdrdsp=True,
            hint="" if freq else "needs a frequency: add it as a station (command: invent)",
            rate=rate,
        )
        for name, (freq, rate, _secs) in INVENT_LIVE.items()
    ),
    *(
        Feature(
            f"invent-{name}",
            f"Experiment: {name} (live)",
            "Experiments (sdrdsp invent live)",
            "sdrdsp",
            None if lo != hi else lo,
            {"command": "invent", "name": name},
            sdrdsp=True,
            needs=comp,
            span=(lo, hi) if lo != hi else None,
            hint="power sweep" if lo != hi else "",
        )
        for name, (lo, hi, comp) in INVENT_FEED.items()
    ),
    *(
        Feature(
            f"invent-{name}",
            f"Experiment: {name}",
            "Experiments (sdrdsp invent live)",
            "info",
            None,
            {"command": "invent", "name": name},
            never=why,
        )
        for name, why in INVENT_NO_RADIO.items()
    ),
    # Try it: the radio is handed to a desktop or command-line program (the
    # radio is freed, like "explore"), tuned for something worth hearing.
    *(
        Feature(
            fid,
            label,
            "Try it with another program (frees the radio)",
            "free",
            freq,
            needs="more-decoders",
            hint=hint,
            rate=2.048e6 if fid == "try-dab" else 0,
        )
        for fid, label, freq, hint in (
            (
                "try-ft8",
                "FT8 on 20 m, 14.074 MHz USB (WSJT-X)",
                14.074e6,
                "radio freed: tune SDR++ to 14.074 MHz USB, audio into WSJT-X",
            ),
            (
                "try-dab",
                "DAB+ digital radio, Band III (welle.io)",
                202.928e6,
                "radio freed: run welle-io and scan",
            ),
            (
                "try-weather-sat",
                "Weather satellite images, Meteor-M 137.9 MHz (SatDump)",
                137.9e6,
                "radio freed: run satdump-ui during a pass (sdrbox schedule list)",
            ),
            (
                "try-cubesats",
                "Amateur cubesats, 435-438 MHz (gr-satellites)",
                436e6,
                "radio freed: gr_satellites --list_satellites, then record a pass",
            ),
            (
                "try-gnss",
                "GPS L1 1575.42 MHz (gnss-sdr)",
                1575.42e6,
                "radio freed: GPS panel (Measure clock, Get position) does this for you; else gnss-sdr",
            ),
        )
    ),
    Feature("tx", "Transmit", "Transmit", "info"),
)


# A component installs several programs; on some radios a feature needs one
# that may be missing even when the component counts as installed (ADS-B on
# an Airspy needs airspy_adsb, not only readsb).
PROGRAMS: dict[tuple[str, str], tuple[str, ...]] = {
    ("adsb", "rtlsdr"): ("readsb",),
    ("adsb", "airspy"): ("readsb", "airspy_adsb"),
    ("adsb", "hackrf"): ("readsb",),
    ("adsb", "bladerf"): ("readsb", "bladeRF_adsb"),
    ("ais", "rtlsdr"): ("AIS-catcher",),
    ("ais", "airspy"): ("AIS-catcher",),
    ("ais", "hackrf"): ("AIS-catcher",),
    ("ais", "bladerf"): ("AIS-catcher",),
    ("acars", "rtlsdr"): ("acarsdec",),
    ("acars", "airspy"): ("acarsdec",),
    ("acars", "hackrf"): ("acarsdec",),
    ("acars", "bladerf"): ("acarsdec",),
}


# As in sdrdsp/inventions/live.py: an RTL-SDR's 2.4 MS/s will do for 2.5.
NEAR = 0.8


def _why(
    f: Feature,
    driver: str,
    rs: list,
    remote: str,
    present: bool,
    have: Callable[[str], bool] = lambda _c: True,
) -> str | None:
    """Why this radio cannot do the feature, or None when it can."""
    caps = CAPS.get(driver)
    if f.never:
        return f.never
    if f.id == "tx":
        if caps and caps.tx:
            return "TX-capable: use the Transmit page (/tx) or sdrdsp tx-test; menus only receive"
        return f"{caps.label if caps else driver} is receive-only hardware"
    if not present:
        return "radio not connected"
    if f.drivers and driver not in f.drivers:
        return f"needs {' or '.join(f.drivers)}"
    if f.sdrdsp and driver not in DRIVERS:
        return f"sdrdsp has no source for {driver}"
    if f.local_only and remote:
        return f"opens the USB radio itself; this one is on the edge node {remote}"
    if f.freq is not None and rs and not reaches(rs, f.freq):
        span = ", ".join(f"{format_hz(int(lo))}-{format_hz(int(hi))}" for lo, hi in rs)
        board = f" ({'; '.join(caps.converters)})" if caps and caps.converters else ""
        return f"{format_hz(int(f.freq))} is outside this radio's range {span}{board}"
    if caps and max(caps.rates) < NEAR * f.rate:
        most = max(caps.rates)
        return f"looks at {f.rate / 1e6:g} MHz at once, a {caps.label} gives {most / 1e3:g} kS/s"
    if f.span and rs and not any(lo <= f.span[1] and f.span[0] <= hi for lo, hi in rs):
        span = ", ".join(f"{format_hz(int(lo))}-{format_hz(int(hi))}" for lo, hi in rs)
        want = f"{format_hz(int(f.span[0]))}-{format_hz(int(f.span[1]))}"
        return f"{want} is outside this radio's range {span} (a station can set span:)"
    if f.run == "sdrdsp" and f.freq is None and not f.span and f.fields.get("command") == "invent":
        return f.hint
    comp = f.component()
    if comp and not have(comp):
        return f"not installed on this box: {components.add_hint(comp)}"
    alone = oscompat.WINDOWS and f.id == "adsb"  # sdrdsp decodes there, readsb does not run
    for prog in () if alone else PROGRAMS.get((f.id, driver), ()):
        if not have("prog:" + prog):
            hint = components.add_hint(comp) if comp else "install it"
            return f"{prog} is not installed on this box: {hint}"
    return None


def installed_checker(manager: Any) -> Callable[[str], bool]:
    """Whether a component's programs are here; everything is in demo mode."""
    if getattr(getattr(manager, "settings", None), "demo", False):
        return lambda _c: True
    seen: dict[str, bool] = {}

    def have(cid: str) -> bool:
        if cid not in seen:
            if cid.startswith("prog:"):
                seen[cid] = components.program(cid[5:])
            else:
                seen[cid] = components.installed(cid)
        return seen[cid]

    return have


def hardware_lines(driver: str, rs: list, upconverter: int = 0, *, radio: Any = None) -> list[str]:
    caps = CAPS.get(driver)
    if caps is None:
        return [f"{driver}: not a radio sdrbox knows"]
    model = wider_model(radio)
    if model:  # a V4 converts short wave by itself
        caps = replace(caps, label=model[0], converters=())
    span = ", ".join(f"{format_hz(int(lo))}-{format_hz(int(hi))}" for lo, hi in rs or [caps.rx])
    unit, name = (1e3, "kS/s") if max(caps.rates) < 1e6 else (1e6, "MS/s")
    rates = "/".join(f"{r / unit:g}" for r in caps.rates)
    out = [f"{caps.label}: {span}, {caps.bits}-bit, {rates} {name}"]
    out.append("Transmit: yes (half duplex)" if caps.tx else "Transmit: no, receive only")
    out.append(f"Bias tee: {caps.bias_tee or 'none'}")
    reference = "yes" if caps.ext_clock else "no"
    if driver == "airspy":
        reference = "R2 only (Mini has no input)"
    out.append(f"10 MHz reference input: {reference}")
    if model and driver == "rtlsdr":
        out.append("Short wave needs librtlsdr 2.0.0 or later. Leave direct sampling off.")
    if upconverter:
        out.append(f"Upconverter fitted: {format_hz(upconverter)} LO (stations need offset:)")
    out += [f"Possible: {c}" for c in caps.converters]
    return out


def features_for(config: Any) -> tuple[Feature, ...]:
    """FEATURES with the quick starts that are different in the station's country
    (regions.py): APRS on 144.390 MHz and 915 MHz sensors in North America."""
    changes = regions.features(config)
    if not changes:
        return FEATURES
    out = []
    for f in FEATURES:
        c = changes.get(f.id, {})
        if c is None:  # not offered there
            continue
        out.append(replace(f, **{**c, "fields": {**f.fields, **c.get("fields", {})}}) if c else f)
    return tuple(out)


def menu(manager: Any) -> dict[str, dict]:
    """Every configured radio: its hardware facts and its full feature list."""
    out: dict[str, dict] = {}
    have = installed_checker(manager)
    offered = features_for(manager.config)
    for name, r in manager.resolved.items():
        dev = r.device
        driver = r.spec.match.get("driver") or (dev.driver if dev else "")
        up = r.spec.upconverter
        radio = dev or r.spec.match
        rs = ranges(driver, dict(r.spec.options), up, radio)
        items = []
        for f in offered:
            why = _why(f, driver, rs, dev.remote if dev else "", dev is not None, have)
            item = {"id": f.id, "label": f.label, "group": f.group, "run": f.run, "ok": why is None}
            if why:
                item["why"] = why
            elif f.hint:
                item["why"] = f.hint
            items.append(item)
        hw = hardware_lines(driver, rs, up, radio=radio)
        on = [s.name for s in manager.config.stations_for(name) if biastee.wanted(s, r.spec)]
        if r.spec.bias_tee:
            hw.append("Bias tee requested by default. A station can override it.")
        elif on:
            hw.append(f"Stations requesting antenna power: {', '.join(on)}")
        elif driver in ("airspy", "hackrf", "rtlsdr"):
            hw.append("Bias tee off by default. Check the port voltage before rewiring.")
        out[name] = {
            "driver": driver,
            "hardware": hw,
            "upconverter": up,
            "features": items,
        }
    return out


# What a feature is called is the same on every radio. The dashboard gets it
# once per status ("feature_names") and only `ok` and `why` per radio.
def names(config: Any) -> dict[str, dict]:
    return {f.id: {"label": f.label, "group": f.group, "run": f.run} for f in features_for(config)}


def why_not(manager: Any, device: str, f: Feature) -> str | None:
    """Why `device` cannot run feature `f` (None when it can); ValueError for
    an unknown device. The same rules as the menus, for a feature changed on
    the fly (a pager channel other than the menu's)."""
    r = manager.resolved.get(device)
    if r is None:
        raise ValueError(f"unknown device {device!r}")
    dev = r.device
    driver = r.spec.match.get("driver") or (dev.driver if dev else "")
    rs = ranges(driver, dict(r.spec.options), r.spec.upconverter, dev or r.spec.match)
    have = installed_checker(manager)
    return _why(f, driver, rs, dev.remote if dev else "", dev is not None, have)


def station_for(
    device: str,
    feature_id: str,
    manager: Any,
    freq: float | None = None,
    fields: dict[str, Any] | None = None,
) -> Station:
    """The quick station a menu choice runs; raises ValueError when it cannot run.

    freq / fields: run the feature on another frequency or with other
    station fields (the Pagers panel's channel and speeds); the radio's
    range is checked as for the menu."""
    f = next((x for x in features_for(manager.config) if x.id == feature_id), None)
    if f is None:
        raise ValueError(f"unknown feature {feature_id!r}")
    if freq is not None or fields:
        f = replace(
            f,
            freq=float(freq) if freq is not None else f.freq,
            fields={**f.fields, **(fields or {})},
        )
        why = why_not(manager, device, f)
        if why:
            raise ValueError(f"{device}: {why}")
    else:
        entry = menu(manager).get(device)
        if entry is None:
            raise ValueError(f"unknown device {device!r}")
        item = next(x for x in entry["features"] if x["id"] == feature_id)
        if not item["ok"]:
            raise ValueError(f"{device}: {item['why']}")
    if f.run not in ("decoder", "sdrdsp", "recorder"):
        raise ValueError(f"{feature_id} is not a job to start ({f.run})")
    extra = {k: v for k, v in f.fields.items() if k != "decoder"}
    # On an Airspy with a SpyVerter only HF needs the offset; these are all VHF and up.
    return Station(
        name=f"{feature_id}@{device}",
        device=device,
        run=f.run,
        # An experiment knows its own frequency, also that of the country (--country).
        freq=int(f.freq) if f.freq is not None and f.fields.get("command") != "invent" else None,
        decoder=f.fields.get("decoder"),
        autostart=False,
        extra=extra,
    )


def converter_check(manager: Any) -> list:
    """Health: a station tuned through an upconverter its device does not declare."""
    from .health import Result

    out = []
    for st in manager.config.stations.values():
        spec = manager.config.devices.get(st.device)
        if spec is None or not st.offset:
            continue
        if not spec.upconverter:
            out.append(
                Result(
                    st.device,
                    "upconverter",
                    "WARN",
                    f"station {st.name} tunes through a {format_hz(st.offset)} upconverter "
                    f"(offset:), but device {st.device} declares none: add "
                    "'upconverter: spyverter' to the device if one is fitted, else remove "
                    "the station's offset",
                )
            )
        elif st.offset != spec.upconverter:
            out.append(
                Result(
                    st.device,
                    "upconverter",
                    "WARN",
                    f"station {st.name} offset {format_hz(st.offset)} differs from the "
                    f"device's upconverter LO {format_hz(spec.upconverter)}",
                )
            )
    return out


class FeaturesExtension(Extension):
    name = "features"
    script = "features.js"

    def __init__(self, manager: Any):
        self.manager = manager

    def attach(self, manager: Any) -> None:
        manager.health_checks.append(lambda: converter_check(manager))

    def status(self) -> dict:
        own = ("id", "ok", "why")
        return {
            device: entry
            | {"features": [{k: f[k] for k in own if k in f} for f in entry["features"]]}
            for device, entry in menu(self.manager).items()
        }

    def routes(self, app: Any) -> None:
        from fastapi import HTTPException

        from .leases import DeviceBusy
        from .manager import StationError

        @app.get("/api/features")
        def features():
            return menu(self.manager)

        @app.post("/api/devices/{device:path}/features/{feature}/start")
        def start_feature(device: str, feature: str):
            f = next((x for x in features_for(self.manager.config) if x.id == feature), None)
            if f is not None and f.run == "free" and feature != "explore":
                entry = menu(self.manager).get(device)
                item = entry and next(x for x in entry["features"] if x["id"] == feature)
                if not item:
                    raise HTTPException(404, f"unknown device {device!r}")
                if not item["ok"]:
                    raise HTTPException(409, f"{device}: {item['why']}")
            if f is not None and f.run == "free":
                try:
                    return {"stopped": self.manager.free_device(device)}
                except StationError as exc:
                    raise HTTPException(404, str(exc)) from None
            try:
                st = station_for(device, feature, self.manager)
            except ValueError as exc:
                raise HTTPException(
                    404 if str(exc).startswith("unknown") else 409, str(exc)
                ) from None
            try:
                return self.manager.start_quick(st).summary()
            except (StationError, DeviceBusy) as exc:
                raise HTTPException(409, str(exc)) from None


def make_extension(args, config, manager) -> FeaturesExtension:
    return FeaturesExtension(manager)


# --- the tables in docs/platforms.md (tools/make_platform_matrix.py) --------

_BOARDS = {  # the converter option that widens each radio, for the table
    "rtlsdr": ({"direct_samp": "2"}, 0, "direct sampling"),
    "airspy": ({}, 120_000_000, "SpyVerter"),
    "airspyhf": ({}, 0, ""),
    "sdrplay": ({}, 0, ""),
    "hackrf": ({}, 0, ""),
    "bladerf": ({"xb200": "auto"}, 0, "XB-200"),
}


def radio_matrix() -> list[list[str]]:
    """Feature x radio: yes / with <board> / no, from the same rules as the menus."""
    drivers = list(CAPS)
    head = ["Feature", *(CAPS[d].label for d in drivers)]
    rows = [head]
    for f in FEATURES:
        if f.run == "info" and f.id != "tx":
            continue
        cells = [f.label]
        for d in drivers:
            plain = _why(f, d, ranges(d, {}), "", True)
            if plain is None or (f.id != "tx" and plain == f.hint and f.hint):
                cells.append("yes")
                continue
            if f.id == "tx":
                cells.append("yes (TX guard)" if CAPS[d].tx else "no, receive only")
                continue
            opts, up, board = _BOARDS[d]
            widened = _why(f, d, ranges(d, opts, up), "", True) if board else plain
            cells.append(f"with {board}" if widened is None else "no")
        rows.append(cells)
    return rows
