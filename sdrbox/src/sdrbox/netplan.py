"""Which radio watches what: DMR, TETRA and TETRAPOL networks divided between several radios.

A radio hears a slice of a band, a network is spread over many. So with two
radios or more

* some **stay** on control channels, which say what a network has: its cells
  or sites, and the channels it sends its radios to;
* at least one **follows** those: it visits every other channel heard or
  announced, slice after slice, and in between
* **searches** the parts of the chosen bands that nobody listens to yet.

One radio alone does it all in turn. Control channels that were heard handing
out channels come first. Each goes to the radio that hears it best (6 dB steps
count), then to the narrowest one, so that a wide radio is left for the
searching. A radio that has listened to one in vain does not get it, as long as
another radio hears it. Nothing in here touches a radio: `plan` takes facts and
gives slices, and sdrbox.netwatch starts the jobs.

A slice is written like `sdrdsp netwatch` reads it: tetra:420M, dmr:438.8M,
tetrapol:392M, tetra+dmr:460M (sdrdsp/netwatch.py; a test keeps both the same).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from . import dmr_numbers
from .units import parse_hz

SYSTEMS = ("tetra", "dmr", "tetrapol")
LIMITS_HZ = (30e6, 1e9)
MAX_SLICES = 64  # per radio and sort, as in sdrdsp
MAX_TARGETS = 400
DWELL_S = (2.5, 3600.0)
DEFAULT_DWELL_S = 10.0
# The rate `sdrdsp netwatch` picks for each radio, and how much of it counts:
# the filters of these radios fall off towards the edges.
RATES = {
    "rtlsdr": 2.4e6,
    "airspy": 2.5e6,
    "airspyhf": 768e3,
    "hackrf": 4e6,
    "bladerf": 5e6,
    "sdrplay": 2e6,
}
USABLE = 0.8
STEP_HZ = 12_500
CENTRE_CLEAR_HZ = 15_000  # keep a channel off the middle, where radios have a spike
NUDGE_HZ = 37_500
ROUNDING_HZ = 1.0  # a part of a band narrower than this is rounding, not a gap
LEVEL_STEP_DB = 6.0
SHORTER = 0.75  # a round must get this much shorter to be worth a restart


class PlanError(ValueError):
    pass


@dataclass(frozen=True)
class Slice:
    systems: tuple[str, ...]
    hz: float

    def __str__(self) -> str:
        return f"{'+'.join(self.systems)}:{self.hz / 1e6:.10g}M"


def _systems(names: str) -> tuple[str, ...] | None:
    given = names.split("+")
    found = tuple(s for s in SYSTEMS if s in given)
    return found if len(found) == len(given) else None


def parse_slice(text: Any) -> Slice:
    names, sep, freq = str(text).partition(":")
    systems = _systems(names)
    if not sep or not systems:
        raise PlanError(f"bad slice {str(text)[:60]!r}: write tetra:420M or tetra+dmr:460M")
    try:
        hz = float(parse_hz(freq))
    except ValueError:
        raise PlanError(f"bad frequency in slice {str(text)[:60]!r}") from None
    if not LIMITS_HZ[0] <= hz <= LIMITS_HZ[1]:
        raise PlanError(f"slice {text!s}: these networks live between 30 MHz and 1 GHz")
    return Slice(systems, hz)


def parse_slices(what: str, raw: Any) -> list[Slice]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_SLICES:
        raise PlanError(f"{what} is a list of at most {MAX_SLICES} slices such as tetra:420M")
    return [parse_slice(s) for s in raw]


def parse_dwell(raw: Any) -> float:
    try:
        dwell = float(DEFAULT_DWELL_S if raw is None else raw)
    except (TypeError, ValueError):
        raise PlanError("dwell is a number of seconds") from None
    if not DWELL_S[0] <= dwell <= DWELL_S[1]:
        raise PlanError(f"dwell is {DWELL_S[0]:g} to {DWELL_S[1]:g} seconds")
    return dwell


def check_station(raw: Mapping[str, Any]) -> None:
    """`command: netwatch` of a station: slices:, search:, dwell:."""
    slices = parse_slices("slices", raw.get("slices"))
    if not slices + parse_slices("search", raw.get("search")):
        raise PlanError("sdrdsp netwatch needs slices: or search:, e.g. slices: [tetra:420M]")
    parse_dwell(raw.get("dwell"))


def station_slices(extra: Mapping[str, Any]) -> list[Slice]:
    """Every slice of a netwatch station, the ones it only searches last."""
    return parse_slices("slices", extra.get("slices")) + parse_slices("search", extra.get("search"))


# -- bands ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Band:
    id: str
    label: str
    low: float
    high: float
    systems: tuple[str, ...]


# Base stations only: what the radios of a network send back is weak, short and
# on other frequencies. 380-400 MHz is public safety: TETRAPOL in Switzerland and France,
# read like every other network for what it says about itself, and only when it is chosen.
BANDS = (
    Band("tetra-420", "TETRA 420-431 MHz (base stations)", 420e6, 431e6, ("tetra",)),
    Band("tetra-460", "TETRA 460-470 MHz (base stations)", 460e6, 470e6, ("tetra",)),
    Band("tetra-915", "TETRA 915-921 MHz (base stations)", 915e6, 921e6, ("tetra",)),
    Band("tetra-410", "TETRA 410-420 MHz (few base stations)", 410e6, 420e6, ("tetra",)),
    Band("tetrapol-390", "TETRAPOL 390-395 MHz (Polycom, INPT base stations)", 390e6, 395e6,
         ("tetrapol",)),
    Band("dmr-70cm", "DMR amateur repeaters 438.2-439.4 MHz", 438.2e6, 439.425e6, ("dmr",)),
    Band("dmr-446", "DMR446, licence-free 446.0-446.2 MHz", 446e6, 446.2e6, ("dmr",)),
    Band("dmr-uhf", "DMR business 440-470 MHz", 440e6, 470e6, ("dmr",)),
    Band("dmr-uhf-low", "DMR business 406-430 MHz", 406.1e6, 430e6, ("dmr",)),
    Band("dmr-vhf", "DMR business 146-174 MHz", 146e6, 174e6, ("dmr",)),
)  # fmt: skip
DEFAULT_BANDS = ("tetra-420", "dmr-70cm")
MAX_BANDS = 16


def parse_band(text: Any) -> Band:
    """A band by its id, or your own as tetra:423M-428M."""
    text = str(text).strip()
    if band := next((b for b in BANDS if b.id == text), None):
        return band
    names, sep, span = text.partition(":")
    low, dash, high = span.partition("-")
    systems = _systems(names)
    if not (sep and dash and systems):
        known = ", ".join(b.id for b in BANDS)
        raise PlanError(f"unknown band {text[:60]!r}: one of {known}, or tetra:423M-428M")
    try:
        lo, hi = float(parse_hz(low)), float(parse_hz(high))
    except ValueError:
        raise PlanError(f"bad band {text[:60]!r}: write it like tetra:423M-428M") from None
    if not LIMITS_HZ[0] <= lo < hi <= LIMITS_HZ[1]:
        raise PlanError(f"band {text[:60]!r}: from low to high, between 30 MHz and 1 GHz")
    label = f"{'+'.join(systems).upper()} {lo / 1e6:g}-{hi / 1e6:g} MHz"
    return Band(text, label, lo, hi, systems)


def parse_bands(raw: Any) -> tuple[Band, ...]:
    if raw is None:
        raw = DEFAULT_BANDS
    if not isinstance(raw, list | tuple) or len(raw) > MAX_BANDS:
        raise PlanError(f"bands is a list of at most {MAX_BANDS} bands")
    return tuple(parse_band(b) for b in dict.fromkeys(raw))


# -- the plan -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Radio:
    name: str
    ranges: tuple[tuple[float, float], ...]
    rate: float
    set_rate: bool = True  # False: sdrdsp picks it (Airspy, HackRF)

    @property
    def width(self) -> float:
        return USABLE * self.rate

    def reaches(self, low: float, high: float | None = None) -> bool:
        return any(lo <= low and (low if high is None else high) <= hi for lo, hi in self.ranges)

    def end(self, hz: float) -> float:
        """Where the range that holds `hz` ends."""
        return max(hi for lo, hi in self.ranges if lo <= hz <= hi)


@dataclass(frozen=True)
class Target:
    """A channel worth a visit: a control channel, one heard, or one only announced."""

    system: str
    hz: float
    kind: str  # control, channel, announced
    label: str = ""
    levels: Mapping[str, float] = field(default_factory=dict, compare=False)  # radio -> dB
    deaf: frozenset[str] = field(default=frozenset(), compare=False)  # listened in vain
    hands_out: bool = field(default=False, compare=False)  # a control channel seen at work

    @property
    def key(self) -> tuple[str, int]:
        return self.system, round(self.hz / 6250)


@dataclass(frozen=True)
class Look:
    """One slice of one radio, and what it is for."""

    role: str  # stay, follow, search
    systems: tuple[str, ...]
    hz: float
    width: float
    labels: tuple[str, ...] = ()

    @property
    def low(self) -> float:
        return self.hz - self.width / 2

    @property
    def high(self) -> float:
        return self.hz + self.width / 2

    def holds(self, t: Target) -> bool:
        return t.system in self.systems and self.low <= t.hz <= self.high

    def text(self) -> str:
        return str(Slice(self.systems, self.hz))

    def view(self) -> dict:
        return {
            "role": self.role,
            "systems": list(self.systems),
            "freq": self.hz,
            "low_hz": self.low,
            "high_hz": self.high,
            "labels": list(self.labels),
        }


@dataclass(frozen=True)
class Plan:
    looks: dict[str, tuple[Look, ...]]  # by radio
    missed: tuple[Target, ...] = ()  # no radio left that reaches them
    # Parts of the bands, as (low, high) in Hz, that this plan does not search:
    unreached: tuple[tuple[float, float], ...] = ()  # outside the range of every free radio
    later: tuple[tuple[float, float], ...] = ()  # over MAX_SLICES; the next plan begins there

    def of(self, radio: str, *roles: str) -> list[Look]:
        return [x for x in self.looks.get(radio, ()) if x.role in roles]

    def fields(self, radio: str, dwell: float) -> dict[str, Any]:
        """The keys of the station that carries this radio's part."""
        out: dict[str, Any] = {"command": "netwatch"}
        if slices := [x.text() for x in self.of(radio, "stay", "follow")]:
            out["slices"] = slices
        if search := [x.text() for x in self.of(radio, "search")]:
            out["search"] = search
        return {**out, "dwell": dwell}

    def visited(self, t: Target) -> bool:
        return any(x.role != "search" and x.holds(t) for xs in self.looks.values() for x in xs)

    def stayed_with(self, t: Target) -> bool:
        """Whether a radio that can hear it stays with it."""
        return any(
            x.role == "stay" and x.holds(t) and name not in t.deaf
            for name, xs in self.looks.items()
            for x in xs
        )

    def visits(self) -> int:
        """Slices that are not a search: what makes a round long."""
        return sum(len(self.of(r, "stay", "follow")) for r in self.looks)


def _centre(low: float, high: float, radio: Radio, targets: Iterable[Target]) -> float:
    """The middle of what a slice has to hold, on the raster, no channel right on it."""
    hz = round((low + high) / 2 / STEP_HZ) * STEP_HZ
    room = (radio.width - (high - low)) / 2
    if room > NUDGE_HZ + STEP_HZ and any(abs(t.hz - hz) < CENTRE_CLEAR_HZ for t in targets):
        hz += NUDGE_HZ
    return float(hz)


def _window(first: Target, radio: Radio, targets: list[Target]) -> list[Target]:
    """`first` and what fits into one slice above it. `targets` go up in frequency."""
    room = radio.width - 2 * CENTRE_CLEAR_HZ
    return [t for t in targets if 0 <= t.hz - first.hz <= room and radio.reaches(t.hz)]


def _look(role: str, radio: Radio, held: list[Target], everything: list[Target]) -> Look:
    systems = tuple(s for s in SYSTEMS if any(t.system == s for t in held))
    hz = _centre(held[0].hz, held[-1].hz, radio, everything)
    labels = tuple(dict.fromkeys(t.label for t in held if t.label))
    return Look(role, systems, hz, radio.width, labels)


def _stays(radios: list[Radio], controls: list[Target], everything: list[Target]) -> dict:
    """Radio -> its slice on control channels. One radio is always left over."""
    looks: dict[str, Look] = {}
    left, free = list(controls), list(radios)
    while left and len(free) > 1:

        def worth(choice: tuple[Radio, list[Target]]) -> tuple:
            radio, held = choice
            # A radio that has not tried yet may hear it as well as the best one does.
            best = [t.levels.get(radio.name, max(t.levels.values(), default=0)) for t in held]
            level = round(sum(best) / len(best) / LEVEL_STEP_DB)
            working = sum(t.hands_out for t in held)
            return len(held), working, level, -radio.width, -held[0].hz

        choices = []
        for r in free:
            able = [t for t in left if r.name not in t.deaf]
            choices += [(r, held) for t in able if (held := _window(t, r, able))]
        if not choices:
            break
        radio, held = max(choices, key=worth)
        looks[radio.name] = look = _look("stay", radio, held, everything)
        free.remove(radio)
        left = [t for t in left if not look.holds(t) or radio.name in t.deaf]
    return looks


def _follow(roamers: list[Radio], targets: list[Target], looks: dict) -> list[Target]:
    """Slices for the channels that nobody stays with; returns what no radio reaches."""
    left, missed = list(targets), []
    while left:
        first = left[0]
        able = [r for r in roamers if r.reaches(first.hz) and len(looks[r.name]) < MAX_SLICES]
        if not able:
            missed.append(left.pop(0))
            continue
        radio = min(able, key=lambda r: (r.name in first.deaf, len(looks[r.name]), -r.width))
        look = _look("follow", radio, _window(first, radio, left), targets)
        looks[radio.name].append(look)
        hearing = {r.name for r in able}
        left = [
            t for t in left[1:] if not look.holds(t) or (radio.name in t.deaf and hearing - t.deaf)
        ]
    return missed


def _without(spans: list[tuple[float, float]], low: float, high: float) -> list:
    out = []
    for lo, hi in spans:
        out += [(lo, min(hi, low)), (max(lo, high), hi)] if low < hi and high > lo else [(lo, hi)]
    return [(lo, hi) for lo, hi in out if hi - lo >= ROUNDING_HZ]


def _union(spans: Iterable[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for lo, hi in sorted(spans):
        if out and lo <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], hi))
        else:
            out.append((lo, hi))
    return out


def _search(
    roamers: list[Radio], bands: Iterable[Band], looks: dict, last_seen: Mapping[tuple, float]
) -> tuple[list, list]:
    """Tile what is left of the bands, the parts looked at longest ago first.

    Returns the parts that no radio reaches, and those beyond MAX_SLICES of a radio."""
    taken = [x for xs in looks.values() for x in xs]
    wanted = {}
    for system in SYSTEMS:
        spans = _union((b.low, b.high) for b in bands if system in b.systems)
        for x in taken:
            if system in x.systems:
                spans = _without(spans, x.low, x.high)
        wanted[system] = spans
    tiles: dict[str, list[tuple[Look, float, float]]] = {r.name: [] for r in roamers}
    unreached, later = [], []
    for lo, hi in _union(s for spans in wanted.values() for s in spans):
        at = lo
        while hi - at >= ROUNDING_HZ:
            able = [r for r in roamers if r.reaches(at) and r.end(at) - at >= ROUNDING_HZ]
            if not able:
                starts = [lo for r in roamers for lo, _ in r.ranges if at < lo < hi]
                unreached.append((at, end := min(starts, default=hi)))
                at = end
                continue
            radio = min(able, key=lambda r: (len(tiles[r.name]), -r.width))
            end = min(hi, at + radio.width, radio.end(at))
            here = [s for s in SYSTEMS if any(a < end and b > at for a, b in wanted[s])]
            # Off the raster: a slice moved onto it would leave a gap to the next one.
            hz = float(round((at + end) / 2))
            tiles[radio.name].append((Look("search", tuple(here), hz, radio.width), at, end))
            at = end
    for name, found in tiles.items():
        found.sort(key=lambda t: (last_seen.get((t[0].systems, round(t[0].hz)), 0.0), t[0].hz))
        looks[name] += [look for look, _, _ in found[:MAX_SLICES]]
        later += [(low, high) for _, low, high in found[MAX_SLICES:]]
    return _union(unreached), _union(later)


def _second_ears(radios: list[Radio], looks: dict) -> None:
    """A radio with nothing left to do listens to what the others do: antennas differ."""
    done = [x for xs in looks.values() for x in xs]
    for radio in radios:
        if not looks[radio.name]:
            looks[radio.name] = [
                replace(x, role="follow", width=radio.width) for x in done if radio.reaches(x.hz)
            ][:MAX_SLICES]


def plan(
    radios: list[Radio],
    targets: Iterable[Target],
    bands: Iterable[Band],
    last_seen: Mapping[tuple, float] | None = None,
) -> Plan:
    """Divide the work. `last_seen` maps (systems, Hz) of a search slice to its last visit."""
    if not radios:
        raise PlanError("no radio to plan with")
    unique = {t.key: t for t in reversed(list(targets)[:MAX_TARGETS])}
    everything = sorted(unique.values(), key=lambda t: t.hz)
    stays = _stays(radios, [t for t in everything if t.kind == "control"], everything)
    roamers = [r for r in radios if r.name not in stays]
    looks = {r.name: [stays[r.name]] if r.name in stays else [] for r in radios}
    rest = [
        t
        for t in everything
        if not any(x.holds(t) and name not in t.deaf for name, x in stays.items())
    ]
    missed = _follow(roamers, rest, looks)
    unreached, later = _search(roamers, bands, looks, last_seen or {})
    _second_ears(radios, looks)
    done = {name: tuple(xs) for name, xs in looks.items()}
    return Plan(done, tuple(missed), tuple(unreached), tuple(later))


def better(old: Plan | None, new: Plan, targets: Iterable[Target]) -> bool:
    """Whether the new plan is worth restarting the jobs for."""
    if old is None or old.looks.keys() != new.looks.keys():
        return True
    if new.visits() <= SHORTER * old.visits():
        return True
    return any(
        (new.visited(t) and not old.visited(t)) or (new.stayed_with(t) and not old.stayed_with(t))
        for t in targets
    )


# -- the stations file ----------------------------------------------------------------------


@dataclass(frozen=True)
class Conf:
    """The optional `netwatch:` section."""

    radios: tuple[str, ...] = ()
    bands: tuple[Band, ...] = ()
    dwell: float = DEFAULT_DWELL_S
    autostart: bool = False
    follow: bool = True  # a network that starts in the bands is followed out of them
    plans: Mapping[tuple, Mapping[int, int]] = field(default_factory=dict)  # DMR, your own list


def given_plans(config: Any) -> Mapping[tuple, Mapping[int, int]]:
    """The channel lists of the stations file. A bad section was reported when it was read."""
    try:
        section = getattr(config, "sections", {}).get("netwatch") or {}
        return dmr_numbers.parse_plans(section.get("plans"))
    except (ValueError, AttributeError):
        return {}


def parse_conf(raw: Any, devices: Iterable[str]) -> Conf:
    if raw is None:
        return Conf(bands=parse_bands(None))
    if not isinstance(raw, dict):
        raise PlanError("netwatch: expected a mapping")
    if extra := raw.keys() - {"radios", "bands", "dwell", "autostart", "follow", "plans"}:
        raise PlanError(f"netwatch: unknown key {', '.join(sorted(map(str, extra)))}")
    radios = raw.get("radios") or []
    known = set(devices)
    if not isinstance(radios, list) or not all(isinstance(r, str) for r in radios):
        raise PlanError("netwatch: radios is a list of device names")
    if missing := [r for r in radios if r not in known]:
        raise PlanError(f"netwatch: unknown device {missing[0]!r}")
    auto, follow = raw.get("autostart", False), raw.get("follow", True)
    for name, value in (("autostart", auto), ("follow", follow)):
        if not isinstance(value, bool):
            raise PlanError(f"netwatch: {name} is true or false")
    if auto and not radios:
        raise PlanError("netwatch: autostart needs radios")
    try:
        bands, dwell = parse_bands(raw.get("bands")), parse_dwell(raw.get("dwell"))
        plans = dmr_numbers.parse_plans(raw.get("plans"))
    except (PlanError, dmr_numbers.NumbersError) as exc:
        raise PlanError(f"netwatch: {exc}") from None
    return Conf(tuple(dict.fromkeys(radios)), bands, dwell, auto, follow, plans)
