"""Load and check the stations file: which device does which job."""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml

from . import biastee, edgeiq, flowhealth, sdrdsp_jobs, stationlimits
from .inventory import Device, local_drivers
from .paths import native
from .units import parse_hz

RUN_TYPES = ("openwebrx", "decoder", "recorder", "sdrdsp", "free")
DEFAULT_PATH = native("/etc/sdrbox/stations.yaml")


class ConfigError(ValueError):
    pass


# The controller and DSP install independently. Keep this list in sync with
# sdrdsp.devices and SoapyBladeRF's case-sensitive XB-200 filter names.
XB200_FILTERS = ("disabled", "50M", "144M", "222M", "auto1db", "auto3db", "auto", "custom")


def xb200_filter(options: dict) -> str:
    """Return the driver spelling. Absence does not request a hardware change."""
    value = options.get("xb200", "disabled")
    if value == "bypass":
        return "disabled"
    if value not in XB200_FILTERS:
        raise ValueError(f"unknown xb200 filter {value!r}, choose {', '.join(XB200_FILTERS)}")
    return value


@dataclass(frozen=True)
class DeviceSpec:
    name: str
    match: dict[str, str]
    options: dict[str, str] = field(default_factory=dict)
    # Clock correction in ppm (rtl_sdr convention; `sdrbox bench --carrier` measures it).
    ppm: float = 0.0
    # Where uhubctl can switch the radio's power: (hub location, port), e.g. ("1-1", "2").
    power: tuple[str, str] | None = None
    # "external" expects a reference input or an active tamer. Keep ppm at zero.
    clock: str = "internal"
    # LO of an upconverter fitted in front of the radio (Hz), 0 = none. Only
    # what is written here counts: nothing assumes a SpyVerter is fitted.
    upconverter: int = 0
    # Antenna port power for every job on this radio: True, False, or None
    # when the file says nothing (off). A station's own bias_tee: wins
    # (sdrbox/biastee.py, docs/bias-tee.md).
    bias_tee: bool | None = None

    def matches(self, device: Device) -> bool:
        return all(device.get(k) == v for k, v in self.match.items())

    def matches_fallback(self, device: Device) -> bool:
        """Would an older controller have taken an inventory ID for this serial?"""
        return (
            device.get("serial") is None
            and self.match.get("serial") == device.serial
            and all(device.get(k) == v for k, v in self.match.items() if k != "serial")
        )


# Other names people type for decoders; the station gets the real one.
DECODER_ALIASES = {
    "multimon-ng": "multimon",
    "dire-wolf": "direwolf",
    "dire wolf": "direwolf",
    "aprs": "direwolf",
    "ais": "ais-catcher",
    "aiscatcher": "ais-catcher",
    "acars": "acarsdec",
    "dump1090-fa": "dump1090",
    "rtl433": "rtl_433",
    "adsb": "readsb",
}


def decoder_name(name: str | None) -> str:
    """The decoder a station means: 'multimon-ng' and 'ais' work too."""
    key = (name or "").strip()
    return DECODER_ALIASES.get(key.lower(), key)


@dataclass(frozen=True)
class Station:
    name: str
    device: str
    run: str
    freq: int | None = None
    rate: int | None = None
    gain: float | None = None
    decoder: str | None = None
    profiles: tuple[str, ...] = ()
    offset: int = 0
    autostart: bool = True
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def manual_only(self) -> bool:
        """A one-shot IQ offer always needs a fresh Start request."""
        return self.run == "sdrdsp" and edge_iq(self.extra)


@dataclass(frozen=True)
class Config:
    devices: dict[str, DeviceSpec]
    stations: dict[str, Station]
    # Other top-level sections (openwebrx, schedules, store, ...), parsed by
    # the feature that owns them.
    sections: dict[str, Any] = field(default_factory=dict)

    # Dashboard saves and manager reloads run on different request threads.
    # This process-local ordering never goes into the stations file.
    edit_order: int = field(default=0, compare=False, repr=False)

    # The file it was read from, for a look at what stands there now.
    source: Path | None = field(default=None, compare=False, repr=False)

    # Where the box stood when this sdrbox started, as (place or None,); () when it is not
    # running yet. The country follows it, not a position saved later (regions.settled).
    started_at: tuple[tuple[float, float] | None, ...] = field(
        default=(), compare=False, repr=False
    )

    def stations_for(self, device_name: str) -> list[Station]:
        return [s for s in self.stations.values() if s.device == device_name]

    def autostart_station(self, device_name: str) -> Station | None:
        for s in self.stations_for(device_name):
            if s.autostart:
                return s
        return None


# `gain:` words instead of a number (sdrbox/gain.py).
GAIN_MODES = {"tune": "tune", "auto-tune": "tune", "autotune": "tune", "agc": "agc", "auto": "agc"}

_STATION_KEYS = {
    "device",
    "run",
    "freq",
    "rate",
    "gain",
    "decoder",
    "profiles",
    "offset",
    "autostart",
}


def _mapping(what: str, raw: Any) -> dict[str, Any]:
    """A section that must be a mapping (empty when left out)."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{what}: expected a mapping, got {type(raw).__name__}")
    return raw


def edge_iq(fields: dict[str, Any]) -> bool:
    """Match the same command spelling accepted by sdrdsp_jobs.validate."""
    return str(fields.get("command", "")).strip() == "edge-iq"


def _supervision(st: Station, spec: DeviceSpec) -> None:
    flowhealth.validate(st)
    if "limits" in st.extra:
        if st.run in ("openwebrx", "free"):
            raise ValueError("limits need a supervised decoder, recorder or sdrdsp process")
        stationlimits.parse(st.extra["limits"])
    if st.manual_only:
        edgeiq.validate_station(st, spec)


def _station(name: str, raw: dict[str, Any], devices: dict[str, DeviceSpec]) -> Station:
    if not isinstance(raw, dict):
        raise ConfigError(f"station {name!r}: expected a mapping")
    device = raw.get("device")
    if not isinstance(device, str) or device not in devices:
        raise ConfigError(f"station {name!r}: unknown device {device!r}")
    run = raw.get("run")
    if not isinstance(run, str) or run not in RUN_TYPES:
        raise ConfigError(
            f"station {name!r}: run must be one of {', '.join(RUN_TYPES)}, got {run!r}"
        )
    try:
        freq = parse_hz(raw["freq"]) if "freq" in raw else None
        rate = parse_hz(raw["rate"]) if "rate" in raw else None
        offset = parse_hz(raw.get("offset", 0))
    except ValueError as exc:
        raise ConfigError(f"station {name!r}: {exc}") from None
    if run == "decoder" and not raw.get("decoder"):
        raise ConfigError(f"station {name!r}: run 'decoder' needs a 'decoder' name")
    if run in ("decoder", "recorder") and freq is None:
        raise ConfigError(f"station {name!r}: run {run!r} needs 'freq'")
    if run == "openwebrx" and not raw.get("profiles"):
        raise ConfigError(f"station {name!r}: run 'openwebrx' needs at least one profile")
    if run == "sdrdsp":
        try:
            sdrdsp_jobs.validate(raw)
        except ValueError as exc:
            raise ConfigError(f"station {name!r}: {exc}") from None
    try:
        biastee.parse_flag(f"station {name!r}", raw.get("bias_tee"))
    except ValueError as exc:
        raise ConfigError(str(exc)) from None
    gain = raw.get("gain")
    gain_mode = None
    if isinstance(gain, str) and gain.strip().lower() in GAIN_MODES:
        # gain: tune -> auto-tune before every start without a fresh setting;
        # gain: agc -> leave it to the radio / program (never tuned)
        gain_mode = GAIN_MODES[gain.strip().lower()]
        gain = None
    stages = raw.get("gain_stages")
    if stages is not None and (not isinstance(stages, dict) or not stages):
        raise ConfigError(f"station {name!r}: gain_stages is a mapping like {{LNA: 32, VGA: 20}}")
    if stages is not None and gain is not None:
        raise ConfigError(f"station {name!r}: set gain or gain_stages, not both")
    if gain is not None:
        try:
            gain = float(gain)
        except (TypeError, ValueError):
            raise ConfigError(f"station {name!r}: gain must be a number, got {gain!r}") from None
        if not math.isfinite(gain):
            raise ConfigError(f"station {name!r}: gain must be a finite number")
    profiles = raw.get("profiles", ())
    if isinstance(profiles, str):
        profiles = [profiles]
    if not isinstance(profiles, list | tuple) or not all(
        isinstance(p, str | int) for p in profiles
    ):
        raise ConfigError(f"station {name!r}: profiles must be a list of profile names")
    autostart = raw.get("autostart", True)
    if not isinstance(autostart, bool):
        raise ConfigError(f"station {name!r}: autostart must be true or false, got {autostart!r}")
    decoder = raw.get("decoder")
    if decoder is not None and not isinstance(decoder, str):
        raise ConfigError(f"station {name!r}: decoder must be a name, got {decoder!r}")
    if decoder is not None:
        decoder = decoder_name(decoder)
    station = Station(
        name=name,
        device=device,
        run=run,
        freq=freq,
        rate=rate,
        gain=gain,
        decoder=decoder,
        profiles=tuple(str(p) for p in profiles),
        offset=offset,
        autostart=autostart,
        extra={
            **{k: v for k, v in raw.items() if k not in _STATION_KEYS},
            **({"gain_mode": gain_mode} if gain_mode else {}),
        },
    )
    try:
        _supervision(station, devices[device])
    except ValueError as exc:
        raise ConfigError(f"station {name!r}: {exc}") from None
    return station


def _ppm(name: str, raw: Any) -> float:
    try:
        ppm = float(raw)
        if isinstance(raw, bool) or not math.isfinite(ppm):
            raise ValueError
    except (TypeError, ValueError):
        raise ConfigError(f"device {name!r}: ppm must be a number, got {raw!r}") from None
    if not -200 <= ppm <= 200:
        raise ConfigError(f"device {name!r}: ppm {ppm:g} is not a plausible clock error")
    return ppm


def _power(name: str, raw: Any) -> tuple[str, str] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or not raw.get("hub") or raw.get("port") in (None, ""):
        raise ConfigError(f"device {name!r}: power needs {{hub: <location>, port: <n>}}")
    hub, port = str(raw["hub"]), str(raw["port"])
    if not all(c.isdigit() or c in "-." for c in hub) or not port.isdigit():
        raise ConfigError(
            f"device {name!r}: power hub looks like 1-1.4 and port like 2 (see `uhubctl`)"
        )
    return hub, port


# Radios with a reference input, including bladeRF Classic J71 and J62 (docs/bladerf.md).
EXTERNAL_CLOCK_DRIVERS = ("hackrf", "airspy", "bladerf")
CLOCKS = ("internal", "external")


def _clock(name: str, raw: dict[str, Any], ppm: float) -> str:
    clock = str(raw.get("clock", "internal"))
    if clock not in CLOCKS:
        raise ConfigError(f"device {name!r}: clock must be internal or external, got {clock!r}")
    if clock == "external":
        driver = str(raw["match"].get("driver", ""))
        if driver == "airspyhf":
            raise ConfigError(
                f"device {name!r}: airspyhf has no supported external clock probe. "
                "Measure drift against a known RF carrier instead"
            )
        if driver and driver not in EXTERNAL_CLOCK_DRIVERS:
            raise ConfigError(
                f"device {name!r}: {driver} has no 10 MHz reference input "
                f"(only {', '.join(EXTERNAL_CLOCK_DRIVERS)}); measure its ppm instead"
            )
        if ppm:
            raise ConfigError(
                f"device {name!r}: a radio on an external reference needs no ppm "
                f"correction; remove 'ppm: {ppm:g}'"
            )
    return clock


# Upconverters by name (LO in Hz): `upconverter: spyverter` on a device.
UPCONVERTERS = {"spyverter": 120_000_000, "ham-it-up": 125_000_000}


def _upconverter(name: str, raw: Any) -> int:
    if raw in (None, False, 0, "0", "none", "no", ""):
        return 0
    key = str(raw).strip().lower()
    if key in UPCONVERTERS:
        return UPCONVERTERS[key]
    try:
        lo = parse_hz(raw)
    except ValueError:
        lo = -1
    if not 1_000_000 <= lo <= 1_000_000_000:
        raise ConfigError(
            f"device {name!r}: upconverter is none, {', '.join(UPCONVERTERS)} or its LO "
            f"(e.g. 120M), got {raw!r}"
        )
    return lo


def parse(data: dict[str, Any]) -> Config:
    if not isinstance(data, dict):
        raise ConfigError("stations file must be a mapping with 'devices' and 'stations'")
    devices: dict[str, DeviceSpec] = {}
    for name, raw in _mapping("devices", data.get("devices")).items():
        if not isinstance(raw, dict) or not isinstance(raw.get("match"), dict) or not raw["match"]:
            raise ConfigError(f"device {name!r}: needs a non-empty 'match' mapping")
        ppm = _ppm(name, raw.get("ppm", 0))
        options = {
            # SoapySDR's drivers compare a switch with "true"
            str(k): str(v).lower() if isinstance(v, bool) else str(v)
            for k, v in _mapping(f"device {name!r}: options", raw.get("options")).items()
        }
        try:
            if "xb200" in options:
                options["xb200"] = xb200_filter(options)
            # biastee / bias_tx / biastee_rx in options: the old spelling
            options, from_options = biastee.split_options(f"device {name!r}", options)
            bias = biastee.parse_flag(f"device {name!r}", raw.get("bias_tee"))
        except ValueError as exc:
            raise ConfigError(str(exc)) from None
        if bias is None:
            bias = from_options
        devices[name] = DeviceSpec(
            name=name,
            match={str(k): str(v) for k, v in raw["match"].items()},
            options=options,
            ppm=ppm,
            power=_power(name, raw.get("power")),
            clock=_clock(name, raw, ppm),
            upconverter=_upconverter(name, raw.get("upconverter")),
            bias_tee=bias,
        )
    stations = {
        name: _station(name, raw, devices)
        for name, raw in _mapping("stations", data.get("stations")).items()
    }
    for dev in devices:
        auto = [s.name for s in stations.values() if s.device == dev and s.autostart]
        if len(auto) > 1:
            raise ConfigError(
                f"device {dev!r}: only one station may autostart, found {', '.join(auto)}; "
                "set autostart: false (untick Start at boot) on all but one, and start "
                "the others from the dashboard"
            )
    sections = {k: v for k, v in data.items() if k not in ("devices", "stations")}
    from . import (
        alerts,
        autopilot,
        bodnar,
        dirfinder,
        gpsdo,
        mqtt,
        netplan,
        regions,
        remotes,
        report,
    )

    conf = Config(devices=devices, stations=stations, sections=sections)
    try:
        local_drivers(devices.values())
        remotes.parse(sections.get("remotes"))
        alerts.parse(sections.get("alerts"))
        mqtt.parse(sections.get("mqtt"))
        report.parse(sections.get("report"))
        autopilot.check(sections, stations)
        gpsdo.parse(sections.get("gpsd"))
        dirfinder.parse(sections.get(dirfinder.SECTION))
        bodnar.parse_conf(sections.get("gpsdo"), devices)
        netplan.parse_conf(sections.get("netwatch"), devices)
        regions.units(conf)
    except ValueError as exc:
        raise ConfigError(str(exc)) from None
    return conf


def load(path: str | Path = DEFAULT_PATH) -> Config:
    try:
        text = Path(path).read_text()
    except FileNotFoundError:
        raise ConfigError(f"stations file not found: {path}") from None
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{path} is not UTF-8 text: {exc}") from None
    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, RecursionError) as exc:
        raise ConfigError(f"{path} is not valid YAML: {exc}") from None
    return with_location(replace(parse(data or {}), source=Path(path)))


def with_location(conf: Config) -> Config:
    """The config with the position set from the dashboard, if any
    (/var/lib/sdrbox/location.yaml, see sdrbox.location), in `location:`."""
    from . import location

    sections = location.merged(conf.sections)
    return conf if sections is conf.sections else replace(conf, sections=sections)


@dataclass(frozen=True)
class Resolved:
    """A configured device name bound to the hardware it matched, if any."""

    spec: DeviceSpec
    device: Device | None
    problem: str | None = None
    serial_unverified: bool = False


def resolve(config: Config, found: list[Device]) -> dict[str, Resolved]:
    """Match each configured device to exactly one plugged-in device."""
    out: dict[str, Resolved] = {}
    claimed: dict[str, str] = {}
    for name, spec in config.devices.items():
        hits = [d for d in found if spec.matches(d)]
        if not hits and "serial" in spec.match and any(spec.matches_fallback(d) for d in found):
            out[name] = Resolved(
                spec,
                None,
                "The driver did not report the required serial number. Check sdrbox devices "
                "and the serial, device_id or label in match.",
                serial_unverified=True,
            )
        elif not hits:
            out[name] = Resolved(spec, None, "not plugged in")
        elif len(hits) > 1:
            serials = ", ".join(d.serial for d in hits)
            out[name] = Resolved(
                spec, None, f"matches {len(hits)} devices ({serials}); add a serial"
            )
        elif hits[0].key in claimed:
            out[name] = Resolved(spec, None, f"same device as {claimed[hits[0].key]!r}")
        else:
            claimed[hits[0].key] = name
            out[name] = Resolved(spec, hits[0])
    return out


def unconfigured(config: Config, found: list[Device]) -> list[Device]:
    """Plugged-in devices no configured name matches."""
    return [d for d in found if not any(s.matches(d) for s in config.devices.values())]
