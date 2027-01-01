"""Amateur satellites the box can receive: what they send, where, and when.

The list is satellites.yaml beside this file. The stations file adds satellites or
leaves some out:

    satellites:
      add:
        - {name: MYSAT, norad: 99999, downlinks: [{freq: 437.1M, modes: [fsk]}]}
      skip: [RS90S]

`tuning` says where to tune the radio for one pass and how much to record: the
signal beside the middle, where some radios have a spike of their own, with room
for the Doppler shift.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from . import satpass
from .units import parse_freq

FILE = Path(__file__).with_name("satellites.yaml")
GROUP = "amateur"  # `satellites: amateur` in a schedule: the whole list
MODES = {
    "sstv": "pictures (SSTV)",
    "afsk": "packets (APRS)",
    "fsk": "packets (telemetry)",
    "cw": "Morse beacon",
    "gr": "telemetry (gr-satellites)",
}
DOPPLER = 2.6e-5  # most that a satellite of the Earth moves its frequency
SIGNAL_HZ = 8e3  # half of the widest signal, and the transmitter's own offset
BESIDE_HZ = 22e3  # a signal is kept at least this far from the middle
PASSBAND = 0.35  # of the channel that sdrdsp records is flat, to each side (6 dB down at 0.4)
CHANNELS = (125e3, 200e3, 250e3, 400e3, 500e3)
MAX_ADDED = 200


class CatalogError(ValueError):
    pass


@dataclass(frozen=True)
class Downlink:
    freq: float
    modes: tuple[str, ...]
    baud: float | None = None
    deviation: float | None = None
    note: str = ""
    begins: datetime | None = None
    ends: datetime | None = None
    source: str = ""
    usp: bool = False

    def on(self, when: datetime) -> bool:
        """Not outside its event. Whether it is on air nobody can know beforehand."""
        return (self.begins is None or self.begins <= when) and (
            self.ends is None or when < self.ends
        )

    @property
    def event(self) -> bool:
        return self.begins is not None

    def to_plan(self) -> dict:
        """For `sdrdsp downlink --plan`. gr-satellites' part is not in it."""
        out: dict[str, Any] = {
            "freq": self.freq,
            "modes": [m for m in self.modes if m != "gr"],
        }
        if self.baud:
            out["baud"] = self.baud
        if self.deviation:
            out["deviation"] = self.deviation
        return out


@dataclass(frozen=True)
class Satellite:
    name: str
    norad: int
    downlinks: tuple[Downlink, ...]
    also: tuple[str, ...] = ()
    heard: tuple[int, int] | None = None
    amsat: str | None = None
    about: str = ""

    def on(self, when: datetime) -> list[Downlink]:
        return [d for d in self.downlinks if d.on(when)]

    @property
    def names(self) -> tuple[str, ...]:
        return (self.name, *self.also)


@dataclass(frozen=True)
class Catalog:
    satellites: tuple[Satellite, ...]
    checked: date | None = None

    def find(self, name: str | int) -> Satellite | None:
        key = satpass._norm(str(name))
        for s in self.satellites:
            if key == str(s.norad) or any(satpass._norm(n) == key for n in s.names):
                return s
        return None


def _when(value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        got = value if isinstance(value, date) else datetime.fromisoformat(str(value))
    except ValueError:
        raise CatalogError(f"not a time: {value!r}") from None
    if not isinstance(got, datetime):
        got = datetime(got.year, got.month, got.day)
    return got if got.tzinfo else got.replace(tzinfo=UTC)


def _downlink(raw: Any) -> Downlink:
    if not isinstance(raw, dict) or not raw.get("freq"):
        raise CatalogError("a downlink needs freq and modes")
    if unknown := set(raw) - {
        "freq", "modes", "mode", "baud", "deviation", "note", "from", "until", "source", "usp"
    }:  # fmt: skip
        raise CatalogError(f"downlink: unknown {', '.join(sorted(map(str, unknown)))}")
    modes = raw.get("modes", raw.get("mode"))
    modes = [modes] if isinstance(modes, str) else list(modes or [])
    if not modes or (wrong := [str(m) for m in modes if m not in MODES]):
        what = ", ".join(wrong) if modes else "none"
        raise CatalogError(f"downlink: modes are {', '.join(MODES)}; got {what}")
    try:
        freq = float(parse_freq(raw["freq"]))
        baud = float(raw["baud"]) if raw.get("baud") else None
        deviation = float(raw["deviation"]) if raw.get("deviation") else None
    except (TypeError, ValueError) as exc:
        raise CatalogError(f"downlink: {exc}") from None
    if not 1e6 <= freq <= 6e9:
        raise CatalogError(f"downlink: {raw['freq']} is no frequency of a satellite")
    if baud is not None and not 1200 <= baud <= 9600:
        raise CatalogError("downlink: baud is 1200 to 9600")
    if deviation is not None and not 100 <= deviation <= 10_000:
        raise CatalogError("downlink: deviation is 100 to 10000 (Hz)")
    if not isinstance(raw.get("usp", False), bool):
        raise CatalogError("downlink: usp must be true or false")
    begins, ends = _when(raw.get("from")), _when(raw.get("until"))
    if ends is not None and begins is not None and ends <= begins:
        raise CatalogError("downlink: until lies before from")
    return Downlink(
        freq,
        tuple(modes),
        baud,
        deviation,
        str(raw.get("note") or "")[:200],
        begins,
        ends,
        str(raw.get("source") or "")[:200],
        raw.get("usp", False),
    )


def _satellite(raw: Any) -> Satellite:
    if not isinstance(raw, dict):
        raise CatalogError("expected a satellite: {name, norad, downlinks}")
    name = str(raw.get("name") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._+&/()'-]{0,40}", name):
        raise CatalogError(f"bad satellite name {name!r}")
    try:
        norad = int(raw["norad"])
        if not 0 < norad < 1_000_000_000:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise CatalogError(f"{name}: norad must be its catalogue number") from None
    links = raw.get("downlinks")
    if not isinstance(links, list) or not 1 <= len(links) <= 8:
        raise CatalogError(f"{name}: needs one to eight downlinks")
    heard = raw.get("heard")
    try:
        downlinks = tuple(_downlink(d) for d in links)
    except CatalogError as exc:
        raise CatalogError(f"{name}: {exc}") from None
    return Satellite(
        name,
        norad,
        downlinks,
        tuple(str(n) for n in raw.get("also") or ()),
        (int(heard[0]), int(heard[1])) if heard else None,
        str(raw["amsat"]) if raw.get("amsat") else None,
        str(raw.get("about") or ""),
    )


@lru_cache(maxsize=1)
def builtin() -> Catalog:
    doc = yaml.safe_load(FILE.read_text(encoding="utf-8"))
    return Catalog(tuple(_satellite(s) for s in doc["satellites"]), doc["checked"])


def load(config: Any = None) -> Catalog:
    """The built-in list with the changes of the stations file."""
    base = builtin()
    raw = (getattr(config, "sections", None) or {}).get("satellites") or {}
    if not isinstance(raw, dict):
        raise CatalogError("satellites: expected a mapping")
    add, skip = raw.get("add") or [], raw.get("skip") or []
    if not isinstance(add, list) or len(add) > MAX_ADDED:
        raise CatalogError(f"satellites: add is a list of at most {MAX_ADDED}")
    if isinstance(skip, str):
        skip = [skip]
    if not add and not skip:
        return base
    own = [_satellite(s) for s in add]
    out = {s.norad: s for s in base.satellites}
    out.update({s.norad: s for s in own})
    for name in skip:
        gone = base.find(name)
        if gone is None:
            raise CatalogError(f"satellites: skip names {name!r}, which is not in the list")
        if not any(s.norad == gone.norad for s in own):
            out.pop(gone.norad, None)
    return Catalog(tuple(out.values()), base.checked)


def names(wanted: Iterable[str], catalog: Catalog) -> tuple[str, ...]:
    """A schedule's `satellites:` with `amateur` written out."""
    out: list[str] = []
    for w in wanted:
        for name in [s.name for s in catalog.satellites] if str(w).lower() == GROUP else [str(w)]:
            if name not in out:
                out.append(name)
    return tuple(out)


@dataclass(frozen=True)
class Tuning:
    freq: float  # where the radio is tuned, the middle of the recording
    channel: float  # width of the recording (its sample rate)
    downlinks: tuple[Downlink, ...]

    @property
    def bytes_per_second(self) -> float:
        return 4 * self.channel


def tuning(
    satellite: Satellite,
    when: datetime,
    span: tuple[float, float] | None = None,
    widest: float = CHANNELS[-1],
) -> Tuning | None:
    """Where to tune for a pass, or None when nothing is on in `span` (lowest and
    highest frequency the antenna is for). One recording holds as many of the
    transmitters as fit, the first one of the list always."""
    links = [
        d
        for d in satellite.on(when)
        if span is None or span[0] <= d.freq <= span[1]
    ]  # fmt: skip
    if not links:
        return None
    # An event is why one listens now; else the order of the list counts.
    links.sort(key=lambda d: not d.event)
    taken = [links[0]]
    for d in links[1:]:
        if _channel([*taken, d]) <= widest:
            taken.append(d)
    freq = _middle(taken)
    return Tuning(freq, _channel(taken), tuple(sorted(taken, key=lambda d: d.freq)))


def _middle(links: list[Downlink]) -> float:
    lo, hi = min(d.freq for d in links), max(d.freq for d in links)
    middle = (lo + hi) / 2
    # Beside every signal: the nearest free place around the middle.
    places = [middle] + [d.freq + side * BESIDE_HZ for d in links for side in (-1, 1)]
    free = [p for p in places if all(abs(p - d.freq) >= BESIDE_HZ - 1 for d in links)]
    return min(free or places, key=lambda p: abs(p - middle))


def _channel(links: list[Downlink]) -> float:
    middle = _middle(links)
    need = max(abs(d.freq - middle) + d.freq * DOPPLER + SIGNAL_HZ for d in links) / PASSBAND
    return next((c for c in CHANNELS if c >= need), need)
