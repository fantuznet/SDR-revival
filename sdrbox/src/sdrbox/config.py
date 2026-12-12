"""Load and check the stations file: which device does which job."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from . import sdrdsp_jobs
from .inventory import Device
from .units import parse_hz

RUN_TYPES = ("openwebrx", "decoder", "recorder", "sdrdsp", "free")
DEFAULT_PATH = Path("/etc/sdrbox/stations.yaml")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class DeviceSpec:
    name: str
    match: dict[str, str]
    options: dict[str, str] = field(default_factory=dict)

    def matches(self, device: Device) -> bool:
        return all(device.get(k) == v for k, v in self.match.items())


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


@dataclass(frozen=True)
class Config:
    devices: dict[str, DeviceSpec]
    stations: dict[str, Station]
    # Other top-level sections (openwebrx, schedules, store, ...), parsed by
    # the feature that owns them.
    sections: dict[str, Any] = field(default_factory=dict)

    def stations_for(self, device_name: str) -> list[Station]:
        return [s for s in self.stations.values() if s.device == device_name]

    def autostart_station(self, device_name: str) -> Station | None:
        for s in self.stations_for(device_name):
            if s.autostart:
                return s
        return None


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


def _station(name: str, raw: dict[str, Any], devices: dict[str, DeviceSpec]) -> Station:
    if not isinstance(raw, dict):
        raise ConfigError(f"station {name!r}: expected a mapping")
    device = raw.get("device")
    if device not in devices:
        raise ConfigError(f"station {name!r}: unknown device {device!r}")
    run = raw.get("run")
    if run not in RUN_TYPES:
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
    gain = raw.get("gain")
    return Station(
        name=name,
        device=device,
        run=run,
        freq=freq,
        rate=rate,
        gain=float(gain) if gain is not None else None,
        decoder=raw.get("decoder"),
        profiles=tuple(str(p) for p in raw.get("profiles", ())),
        offset=offset,
        autostart=bool(raw.get("autostart", True)),
        extra={k: v for k, v in raw.items() if k not in _STATION_KEYS},
    )


def parse(data: dict[str, Any]) -> Config:
    if not isinstance(data, dict):
        raise ConfigError("stations file must be a mapping with 'devices' and 'stations'")
    devices: dict[str, DeviceSpec] = {}
    for name, raw in (data.get("devices") or {}).items():
        if not isinstance(raw, dict) or not isinstance(raw.get("match"), dict) or not raw["match"]:
            raise ConfigError(f"device {name!r}: needs a non-empty 'match' mapping")
        devices[name] = DeviceSpec(
            name=name,
            match={str(k): str(v) for k, v in raw["match"].items()},
            options={str(k): str(v) for k, v in (raw.get("options") or {}).items()},
        )
    stations = {
        name: _station(name, raw, devices) for name, raw in (data.get("stations") or {}).items()
    }
    for dev in devices:
        auto = [s.name for s in stations.values() if s.device == dev and s.autostart]
        if len(auto) > 1:
            raise ConfigError(
                f"device {dev!r}: only one station may autostart, found {', '.join(auto)}"
            )
    sections = {k: v for k, v in data.items() if k not in ("devices", "stations")}
    return Config(devices=devices, stations=stations, sections=sections)


def load(path: str | Path = DEFAULT_PATH) -> Config:
    try:
        text = Path(path).read_text()
    except FileNotFoundError:
        raise ConfigError(f"stations file not found: {path}") from None
    return parse(yaml.safe_load(text) or {})


@dataclass(frozen=True)
class Resolved:
    """A configured device name bound to the hardware it matched, if any."""

    spec: DeviceSpec
    device: Device | None
    problem: str | None = None


def resolve(config: Config, found: list[Device]) -> dict[str, Resolved]:
    """Match each configured device to exactly one plugged-in device."""
    out: dict[str, Resolved] = {}
    claimed: dict[str, str] = {}
    for name, spec in config.devices.items():
        hits = [d for d in found if spec.matches(d)]
        if not hits:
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
