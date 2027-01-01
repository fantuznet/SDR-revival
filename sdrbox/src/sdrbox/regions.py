"""Regions: what to receive where, and the rules that go with it.

A box near a border listens to more than one country, so several regions
can be active at once (receiving only). Each region brings extra OpenWebRX+
profiles, suggested receive stations ("presets"), links to its regulator
and short notes on what may be received and passed on. Transmitting is not
affected: what may be sent follows your licence and the country the station
stands in (docs/transmit.md), never this list.

    regions: [CH, FR]          # in the stations file; default: none
    licence: {country: CH, callsign: HB9XYZ}   # optional, any ISO country code
                               # class: HB3 for the band advice (docs/propagation.md)

The licence country also decides whether the dashboard says km or miles, unless
`units: km` or `units: miles` stands in the stations file.

The built-in band plan is that of ITU Region 1 (Europe, Africa, the Middle
East, northern Asia). The first region named, else the country the box stands
in, else that of the licence decides which plan the receive side uses (plan();
sdrdsp's site.listening() has the same rule): in the Americas itu2.yaml comes
first, in the rest of Asia and Oceania itu3.yaml (2 m up to 148 MHz, APRS on
144.390 MHz, no PMR446...), and the regions named are laid on top. A running
sdrbox keeps the country of its start when the position changes.

Built-in regions live in sdrbox/regions/<code>.yaml. Add or override one
with a file of the same shape in /etc/sdrbox/regions/ (or the folder in
$SDRBOX_REGIONS_DIR), e.g. be.yaml with `code: BE`.

    sdrbox regions             list the regions known and which are active
    sdrbox regions CH FR       show them in full
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from . import callprefixes
from .config import Config, ConfigError
from .extensions import Extension
from .paths import native
from .units import parse_hz

BUILTIN_DIR = Path(__file__).parent / "regions"
LOCAL_DIR = native("/etc/sdrbox/regions")
APRS_HZ = 144_800_000  # Region 1, and wherever no file says otherwise
DEEMPHASIS = (50, 75)  # microseconds; the first wherever no file says otherwise
# Suggestions from the position: stations this far across a border are heard here.
NEAR_KM = 50.0
MOST_NEAR = 3
WHERE_TIMEOUT_S = 30.0
MOST_PLACES = 64  # positions whose country is remembered


@dataclass(frozen=True)
class Region:
    code: str
    name: str
    itu_region: int
    iaru_region: int
    links: tuple[tuple[str, str, str], ...] = ()
    notes: tuple[str, ...] = ()
    tx: str = ""
    profiles: dict[str, dict[str, Any]] = field(default_factory=dict)
    presets: tuple[dict[str, str], ...] = ()
    # Built-in profiles that make no sense there (PMR446 in America).
    without: tuple[str, ...] = ()
    # `without` and `profiles` for one country of a region (PMR446 in Japan).
    without_in: dict[str, tuple[str, ...]] = field(default_factory=dict)
    profiles_in: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    # APRS frequency by ISO country code, "default" for the others.
    aprs: dict[str, int] = field(default_factory=dict)
    # De-emphasis of broadcast FM in microseconds, by country code in the same way.
    deemphasis: dict[str, int] = field(default_factory=dict)
    # Countries whose stations number the RDS programme types in the American way.
    rbds: tuple[str, ...] = ()
    # Quick starts of the dashboard (capabilities.FEATURES) by id, and what changes;
    # None takes one away.
    features: dict[str, dict[str, Any] | None] = field(default_factory=dict)
    # The same for one country of a region: code -> features.
    countries: dict[str, dict[str, dict[str, Any] | None]] = field(default_factory=dict)
    # Where licence-free sensors are, below 1 GHz: code -> low, high, freq.
    sensors: dict[str, tuple[int, int, int]] = field(default_factory=dict)
    source: str = ""

    def view(self) -> dict:
        return {
            "code": self.code,
            "name": self.name,
            "itu_region": self.itu_region,
            "iaru_region": self.iaru_region,
            "links": [{"name": n, "about": a, "url": u} for n, a, u in self.links],
            "notes": list(self.notes),
            "tx": self.tx,
            "profiles": sorted(self.profiles),
            "presets": list(self.presets),
            "without": list(self.without),
        }


def _feature(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    if unknown := set(raw) - {"id", "label", "freq", "fields", "never"}:
        raise ValueError(f"features: unknown keys {', '.join(sorted(map(str, unknown)))}")
    out = dict(raw)
    if "freq" in raw:
        out["freq"] = parse_hz(raw["freq"])
    if "fields" in raw:
        out["fields"] = dict(raw["fields"])
    return out


def _sensors(raw: dict[str, Any]) -> tuple[int, int, int]:
    if set(raw) != {"low", "high", "freq"}:
        raise ValueError("sensors: each country needs low, high and freq")
    low, high, freq = (parse_hz(raw[key]) for key in ("low", "high", "freq"))
    if not low <= freq <= high:
        raise ValueError(f"sensors: {raw!r} needs low, high and a freq between them")
    return low, high, freq


def _deemphasis(value: Any) -> int:
    if type(value) is not int or value not in DEEMPHASIS:
        raise ValueError(f"deemphasis: {value!r} is not 50 or 75 (microseconds)")
    return value


def _profiles(raw: Any) -> dict[str, dict[str, Any]]:
    return {str(k): dict(v) for k, v in (raw or {}).items()}


def _list(raw: dict[str, Any], key: str) -> tuple[Any, ...]:
    value = raw.pop(key, None)
    if value is not None and not isinstance(value, list):
        raise ValueError(f"{key}: want a list, not {value!r}")
    return tuple(value or ())


def country_code(value: Any) -> str:
    """A country code as written; YAML reads a bare NO (Norway) as false."""
    return "NO" if value is False else str(value or "").strip().upper()


def _region(raw: Any, source: str) -> Region:
    if not isinstance(raw, dict) or not raw.get("code") or not raw.get("name"):
        raise ConfigError(f"{source}: a region needs at least code and name")
    code, raw = str(raw["code"]).upper(), dict(raw)
    try:
        links = tuple((str(a), str(b), str(c)) for a, b, c in raw.get("links") or ())
        # Quick starts by country, beside its `without` and `profiles`.
        countries = {country_code(k): dict(v) for k, v in (raw.get("countries") or {}).items()}
        presets = tuple({str(k): str(v) for k, v in p.items()} for p in raw.get("presets") or ())
        return Region(
            code=code,
            name=str(raw["name"]),
            itu_region=int(raw.get("itu_region", 0)),
            iaru_region=int(raw.get("iaru_region", 0)),
            links=links,
            notes=tuple(str(n) for n in raw.get("notes") or ()),
            tx=str(raw.get("tx", "")),
            without_in={k: tuple(map(str, _list(v, "without"))) for k, v in countries.items()},
            profiles_in={k: _profiles(v.pop("profiles", None)) for k, v in countries.items()},
            profiles=_profiles(raw.get("profiles")),
            presets=presets,
            without=tuple(map(str, _list(raw, "without"))),
            rbds=tuple(map(country_code, _list(raw, "rbds"))),
            aprs={str(k): parse_hz(v) for k, v in (raw.get("aprs") or {}).items()},
            deemphasis={str(k): _deemphasis(v) for k, v in (raw.get("deemphasis") or {}).items()},
            features={str(k): _feature(v) for k, v in (raw.get("features") or {}).items()},
            countries={
                code: {str(k): _feature(v) for k, v in feats.items()}
                for code, feats in countries.items()
            },
            sensors={country_code(k): _sensors(v) for k, v in (raw.get("sensors") or {}).items()},
            source=source,
        )
    except (TypeError, ValueError, AttributeError) as exc:
        raise ConfigError(f"{source}: malformed region: {exc}") from None


def local_dir() -> Path:
    return Path(os.environ.get("SDRBOX_REGIONS_DIR") or LOCAL_DIR)


def known(dirs: list[Path] | None = None) -> dict[str, Region]:
    """Every region: built in, then local files (a local file replaces a built-in one)."""
    dirs = dirs if dirs is not None else [BUILTIN_DIR, local_dir()]
    files = []
    for f in (f for d in dirs if d.is_dir() for f in sorted(d.glob("*.yaml"))):
        try:
            st = f.stat()
        except OSError as exc:
            raise ConfigError(f"{f}: {exc}") from None
        files.append((f, st.st_mtime_ns, st.st_size))
    return dict(_load(tuple(files)))


@lru_cache(maxsize=4)  # the dashboard's status asks every second
def _load(files: tuple[tuple[Path, int, int], ...]) -> dict[str, Region]:
    out: dict[str, Region] = {}
    for f, _mtime, _size in files:
        try:
            raw = yaml.safe_load(f.read_text(encoding="utf-8"))
        except (OSError, ValueError, yaml.YAMLError) as exc:
            raise ConfigError(f"{f}: {exc}") from None
        r = _region(raw, str(f))
        out[r.code] = r
    return out


def active(config: Config, dirs: list[Path] | None = None) -> list[Region]:
    """Regions named in the stations file (`regions: [CH, FR]`), in that order."""
    raw = config.sections.get("regions")
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        raise ConfigError("regions: expected a list of region codes, e.g. [CH, FR]")
    regions = known(dirs)
    out = []
    for code in raw:
        r = regions.get(country_code(code))
        if r is None:
            raise ConfigError(
                f"regions: unknown region {code!r} (known: {', '.join(sorted(regions))}; "
                f"add one in {local_dir()})"
            )
        out.append(r)
    return out


def licence(config: Config) -> dict[str, str] | None:
    raw = config.sections.get("licence")
    if raw is None:
        return None
    if not isinstance(raw, dict) or not country_code(raw.get("country")):
        raise ConfigError("licence: needs at least {country: <code>}")
    out = {str(k): str(v) for k, v in raw.items()}
    out["country"] = country_code(raw["country"])
    return out


Place = tuple[float, float]
_countries: dict[Place, tuple[str | None, str]] = {}  # place -> its country, or why not known
_asking = threading.Lock()


def _ask(place: Place) -> str | None:
    """Whose frequencies count at a place: the country it is in, at sea the nearest within
    300 km. sdrdsp has the outlines, so this starts a process and asks nothing on the
    internet. PanelError when it does not answer."""
    from .invent import PanelError, sdrdsp_json

    argv = ["country", "--where", f"--lat={place[0]}", f"--lon={place[1]}"]
    try:
        code = sdrdsp_json(argv, timeout=WHERE_TIMEOUT_S)["where"]["listening"]
    except (KeyError, TypeError):
        raise PanelError("sdrdsp gave an answer without a country") from None
    return code if code in callprefixes.KNOWN else None


def country_at(place: Place) -> tuple[str | None, str]:
    """(the country whose frequencies count there, why it could not be found out).

    Asked once: a failure stays as well, so that a running box does not change its
    country because sdrdsp answers later.
    """
    from .invent import PanelError

    if (found := _countries.get(place)) is None:
        with _asking:
            if (found := _countries.get(place)) is None:
                try:
                    found = _ask(place), ""
                except (PanelError, OSError) as exc:
                    found = None, str(exc)
                while len(_countries) >= MOST_PLACES:
                    del _countries[next(iter(_countries))]
                _countries[place] = found
    return found


def _place(config: Config, moved: bool = False) -> Place | None:
    """Where the box stood when this sdrbox started (Config.started_at); moved, or with a
    config that no sdrbox runs on: where it stands now."""
    from .commands import location_of

    kept = getattr(config, "started_at", ())
    return kept[0] if kept and not moved else location_of(config.sections)


def settled(config: Config, before: Config | None = None) -> Config:
    """The config for a running sdrbox: its position may change, the country that this makes
    counts from the next start. before: the config that it replaces."""
    return replace(config, started_at=(_place(before or config),))


def units(config: Config) -> str:
    """What the people here read distances in, "km" or "miles": `units:` of the
    stations file, else the custom of the licence country, else km. Only what a
    person reads changes, never data (sdrboxUnits in static/dom.js)."""
    said = config.sections.get("units")
    if said is not None:
        if not isinstance(said, str) or said.lower() not in ("km", "miles"):
            raise ConfigError(f"units: is km or miles, not {said!r}")
        return said.lower()
    lic = config.sections.get("licence")
    country = country_code(lic.get("country")) if isinstance(lic, dict) else ""
    return "miles" if callprefixes.LICENSED_BY.get(country, country) in ("US", "GB") else "km"


@dataclass(frozen=True)
class Plan:
    """Which country's band plan the receive side uses, and the regions that make it up."""

    country: str | None
    itu_region: int
    layers: tuple[Region, ...]
    origin: str | None = None  # "regions", "position" or "licence": who said so
    trouble: str = ""  # why nobody knows which country the position is in


def plan(config: Config, dirs: list[Path] | None = None, moved: bool = False) -> Plan:
    """Whose frequencies count: those of the first active region, which is the owner's
    word; else of the country the box stands in; else of the licence's.

    A whole region (ITU2) leaves the country open: then the position or the licence says
    it, if it names one in that region. sdrdsp.site.listening() is the same rule for
    sdrdsp by hand. moved: as after the next start, with the position saved now.
    """
    on = active(config, dirs)
    lic = config.sections.get("licence")
    own = country_code(lic.get("country")) if isinstance(lic, dict) else ""
    country, origin, trouble = None, None, ""
    if on and on[0].code in callprefixes.KNOWN:
        country, origin = on[0].code, "regions"
    else:
        there = None
        if place := _place(config, moved):
            there, trouble = country_at(place)
        within = on[0].itu_region if on else None
        for code, who in ((own, "licence"), (there, "position")):  # the last one wins
            if code and within in (None, callprefixes.itu_region(code)):
                country, origin = code, who
        origin = "regions" if on else origin
    itu = (on[0].itu_region if on else callprefixes.itu_region(country or "")) or 1
    base = known(dirs).get(f"ITU{itu}") if itu != 1 else None
    layers = [base] if base is not None and base not in on else []
    return Plan(country, itu, (*layers, *on), origin, trouble)


def _whose(p: Plan) -> str:
    if p.country:
        return f"{callprefixes.NAMES.get(p.country, p.country)} ({p.country})"
    return f"ITU Region {p.itu_region}" + (" (Europe, Africa)" if p.itu_region == 1 else "")


def said(config: Any) -> dict[str, str]:
    """Whose frequencies count, for the dashboard: `now` with who says so, and
    `after_restart` when the position saved meanwhile makes it another country."""
    out = {"now": "", "after_restart": ""}
    try:
        now, then = plan(config), plan(config, moved=True)
    except (AttributeError, ConfigError):  # no config, or `sdrbox check` says what is wrong
        return out
    why = {
        "regions": "`regions:` in the stations file says so",
        "position": "the position is there",
        "licence": "the licence is from there",
        None: "nothing in the settings names a country",
    }
    out["now"] = f"Receiving on the frequencies of {_whose(now)}: {why[now.origin]}."
    if now.trouble:
        out["now"] += f" The country of the position is not known: {now.trouble}."
    if (then.country, then.itu_region) != (now.country, now.itu_region):
        out["after_restart"] = (
            f"The receivers stay on the frequencies of {_whose(now)} until sdrbox restarts. "
            f"Then those of {_whose(then)} count."
        )
    elif then.trouble and then.trouble != now.trouble:
        out["after_restart"] = f"The country of the new position is not known: {then.trouble}."
    return out


def profiles(config: Config, dirs: list[Path] | None = None) -> dict[str, dict[str, Any] | None]:
    """OpenWebRX+ profiles the plan adds or changes (later regions win on a clash).

    What a region leaves unsaid about a built-in profile stays as it is. None
    stands for a built-in profile that does not exist there.
    """
    p = plan(config, dirs)
    out: dict[str, dict[str, Any] | None] = {}
    for r in p.layers:
        here = p.country or ""
        out.update(dict.fromkeys((*r.without, *r.without_in.get(here, ()))))
        if hz := r.aprs.get(here, r.aprs.get("default")):
            out["aprs"] = {
                "name": f"APRS {hz / 1e6:.3f}",
                "low": hz - 10_000,
                "high": hz + 10_000,
                "start_freq": hz,
            }
        for pid, prof in (*r.profiles.items(), *r.profiles_in.get(here, {}).items()):
            out[pid] = {**(out.get(pid) or {}), **prof}
        if band := r.sensors.get(here):
            low, high, hz = band
            text = f"ISM / LoRa {low / 1e6:g}-{high / 1e6:g} MHz"
            pid = f"ism{_band_id(low)}"
            usual = {"start_mod": "nfm", "tuning_step": 25000, "group": "ism"}
            changed = {"name": text, "low": low, "high": high, "start_freq": hz}
            out[pid] = {**usual, **(out.get(pid) or {}), **changed}
    return out


def aprs_hz(config: Config) -> int:
    """The APRS frequency where this station listens (Region 1's with a mistake
    in `regions:`, which `sdrbox check` and the panels report)."""
    try:
        return parse_hz((profiles(config).get("aprs") or {}).get("start_freq", APRS_HZ))
    except ValueError:  # ConfigError is one
        return APRS_HZ


def fm_band(config: Config | None) -> tuple[float, float]:
    """Where broadcast FM is in the plan, in Hz: the edges of the profile `fm`. The
    built-in ones with a mistake in `regions:`. sdrdsp/broadcastbands.py names the sources."""
    from . import openwebrx

    usual = openwebrx.CATALOGUE["fm"]
    try:
        here = (profiles(config).get("fm") if config is not None else None) or {}
        low, high = (float(parse_hz(here.get(k, getattr(usual, k)))) for k in ("low", "high"))
    except ValueError:  # ConfigError is one
        return float(usual.low), float(usual.high)
    return low, high


def rbds(config: Config) -> bool:
    """Whether RDS programme types are read by the American table (NRSC-4) there."""
    try:
        p = plan(config)
    except ConfigError:
        return False
    return any(p.country in r.rbds for r in p.layers)


def receiving(config: Config) -> dict[str, Any]:
    """What sdrdsp's receivers need to know of the plan (commands.Settings): whose
    frequencies count, None when nobody said, and the treble of broadcast FM."""
    try:
        p = plan(config)
    except ConfigError:
        return {"country": None, "deemphasis_us": DEEMPHASIS[0]}
    us = DEEMPHASIS[0]
    for r in p.layers:
        us = r.deemphasis.get(p.country or "", r.deemphasis.get("default", us))
    country = p.country if p.country in callprefixes.KNOWN else None
    if p.itu_region != (callprefixes.itu_region(country) if country else 1):
        country = f"ITU{p.itu_region}"  # `regions: [ITU2]` with a licence from Europe
    return {"country": country, "deemphasis_us": us}


def features(config: Config) -> dict[str, dict[str, Any] | None]:
    """The dashboard's quick starts that are different here: id -> what changes,
    None for one that is not offered."""
    out: dict[str, dict[str, Any] | None] = {}
    try:
        p = plan(config)
        for r in p.layers:
            out.update(r.features)
            if band := r.sensors.get(p.country or ""):
                out.update(_sensor_features(*band))
            out.update(r.countries.get(p.country or "", {}))
    except ConfigError:
        return {}
    if (hz := aprs_hz(config)) != APRS_HZ:
        out["aprs"] = {"label": f"APRS {hz / 1e6:.3f} MHz (Dire Wolf)", "freq": hz}
        out["invent-aprs"] = {"freq": hz}
    return out


def _band_id(low: int) -> str:
    return "915" if low >= 900_000_000 else "868"


def _sensor_features(low: int, _high: int, hz: int) -> dict[str, dict[str, Any]]:
    """The two quick starts for sensors, on the band of one country."""
    band, mhz = _band_id(low), f"{hz / 1e6:g} MHz"
    return {
        "ism868": {"id": f"ism{band}", "label": f"ISM sensors {mhz} (rtl_433)", "freq": hz},
        "hunt-868": {
            "id": f"hunt-{band}",
            "label": f"Burst hunter {mhz} (gadget hunt)",
            "freq": hz,
            "fields": {"band": band},
        },
    }


def experiment_hz(config: Config, name: str) -> float | None:
    """Where an experiment listens when its station gives no frequency (sdrdsp gets
    the country and does the same); None when it has none or sweeps a range."""
    from .sdrdsp_jobs import INVENT_FEED, INVENT_LIVE

    usual = INVENT_LIVE[name][0] if name in INVENT_LIVE else None
    if name in INVENT_FEED and INVENT_FEED[name][0] == INVENT_FEED[name][1]:
        usual = INVENT_FEED[name][0]
    return (features(config).get(f"invent-{name}") or {}).get("freq", usual)


def bands(config: Config) -> dict[str, tuple[str, str, float, float] | None]:
    """Profile id -> (name, group, low, high) of the bands that are new or have other
    edges in ITU Region 2 or 3, None for a built-in one that does not exist there.
    Empty in Region 1 and with a mistake in `regions:`."""
    from . import openwebrx

    try:
        if plan(config).itu_region == 1:
            return {}
        changed = profiles(config)
        have = openwebrx.parse_section(None, changed).profiles
    except ConfigError:
        return {}
    out: dict[str, tuple[str, str, float, float] | None] = {}
    for pid in changed:
        new, old = have.get(pid), openwebrx.CATALOGUE.get(pid)
        if new is None:
            out[pid] = None
        elif old is None or (new.low, new.high) != (old.low, old.high):
            out[pid] = (new.name, new.group, new.low, new.high)
    return out


def _mhz(hz: int | None) -> str:
    return f"{(hz or APRS_HZ) / 1e6:.3f} MHz"


def region_of(iso: str, itu: bool = False) -> str | None:
    """The region file that goes with a country: its own, or that of its ITU region."""
    iso = callprefixes.LICENSED_BY.get(iso, iso)
    code = f"ITU{callprefixes.itu_region(iso)}" if itu else iso
    return code if code in known() else None


def near(lat: float, lon: float) -> list[tuple[str, str]]:
    """Regions to receive in at a position: [(code, why)], that of the country first,
    then those behind the next borders.

    The outlines are sdrdsp's (`sdrdsp country`), so this starts a process and
    asks nothing on the internet. PanelError when it does not answer.
    """
    from .invent import PanelError, sdrdsp_json

    argv = ["country", f"--lat={lat}", f"--lon={lon}"]
    where = sdrdsp_json(argv, timeout=WHERE_TIMEOUT_S).get("where")
    try:
        here = str(where["country"] or "")
        out = {}
        if code := region_of(here):
            out[code] = f"{where['name']}, where the position is"
        elif code := region_of(here, itu=True):
            out[code] = f"{where['name']}, where the position is, has no file of its own"
        across = [(str(b["country"]), str(b["name"]), float(b["km"])) for b in where["borders"]]
    except (KeyError, TypeError, ValueError):
        raise PanelError("sdrdsp gave an answer without a country") from None
    beyond = 0
    for iso, name, km in sorted(across, key=lambda b: b[2]):
        code = region_of(iso)
        if km <= NEAR_KM and beyond < MOST_NEAR and code and code not in out:
            out[code] = f"{name}, {km:.0f} km away" if km >= 1 else f"{name}, at the border"
            beyond += 1
    return list(out.items())


def suggest(callsign: str = "", country: str = "") -> dict[str, Any]:
    """The `licence:` and `regions:` lines for one operator, for `sdrbox setup`.

    The country of the licence follows from the call unless it is given, and
    the region from the place the call names (F/HB9XYZ listens in France).
    """
    from . import callsigns

    call = callsign.strip().upper()
    if call and not callsigns.is_ham(call):
        raise ConfigError(callsigns.not_amateur(callsign))
    own = country.strip().upper() or callsigns.licence_country(call) or ""
    if own not in callprefixes.KNOWN:
        raise ConfigError(
            f"unknown country {country!r}: use an ISO code such as CH or US"
            if country
            else f"no country gives out calls like {call}: name yours with --country"
        )
    home, where = callsigns.split_call(call)
    place = (callsigns.station_in(call) if where != home else None) or own
    code = region_of(place) or region_of(place, itu=True)
    lic = {"country": own, "callsign": home} if home else {"country": own}
    return {"regions": [code], "licence": lic} if code else {"licence": lic}


def names_a_place(callsign: str) -> bool:
    """Whether a call says that its station is abroad: F/HB9XYZ, HB9XYZ/VE3."""
    from . import callsigns

    home, place = callsigns.split_call(callsign.strip())
    return place not in (None, home)


def licence_notes(config: Config) -> list[str]:
    """What looks wrong in `licence:`, in words; an unusual call is no error."""
    from . import callsigns

    lic = licence(config)
    if lic is None:
        return []
    code, call = lic["country"], lic.get("callsign", "")
    abroad = str(lic.get("abroad_as", "")).strip().upper()
    if abroad and not (abroad.isascii() and abroad.isalnum() and len(abroad) <= 4):
        return [f"licence: abroad_as is a prefix such as W6, without the slash (got {abroad!r})"]
    cls = str(lic.get("class", "")).strip().removeprefix(f"{code}-")
    if cls and not (cls.isascii() and cls.isalnum() and len(cls) <= 16):
        return [f"licence: class is a short name such as HB3 or HAREC (got {cls!r})"]
    if code not in callprefixes.KNOWN:
        return [
            f"licence: {code!r} is not an ISO country code (CH, FR, US...), so the bands "
            "of that country cannot be found"
        ]
    if callsigns.is_cb_data(call):
        return [f"licence: callsign: {callsigns.not_amateur(call)}"]
    own = callsigns.licence_country(call) if callsigns.is_ham(call) else None
    if own and own != callprefixes.LICENSED_BY.get(code, code):
        return [f"licence: {call} is a call from {own}, but country says {code}"]
    return []


def describe(r: Region) -> str:
    lines = [f"{r.code}  {r.name} (ITU region {r.itu_region}, IARU region {r.iaru_region})"]
    for name, about, url in r.links:
        lines.append(f"  {name}: {about}, {url}")
    if r.notes:
        lines.append("  Receiving:")
        lines += [f"    - {n}" for n in r.notes]
    if r.tx:
        lines.append(f"  Transmitting: {r.tx}")
    if r.aprs:
        places = (f"{hz / 1e6:.3f} MHz in {c}" for c, hz in r.aprs.items() if c != "default")
        lines.append(f"  APRS: {', '.join([_mhz(r.aprs.get('default')), *places])}")
    if r.deemphasis:
        others = (f"{us} in {c}" for c, us in r.deemphasis.items() if c != "default")
        usual = r.deemphasis.get("default", DEEMPHASIS[0])
        lines.append(f"  Broadcast FM de-emphasis: {', '.join([f'{usual} us', *others])}")
    if r.sensors:
        bands = (f"{lo / 1e6:g}-{hi / 1e6:g} MHz in {c}" for c, (lo, hi, _) in r.sensors.items())
        lines.append(f"  Sensors below 1 GHz: {', '.join(bands)}")
    if r.profiles:
        lines.append(f"  OpenWebRX+ profiles: {', '.join(sorted(r.profiles))}")
    if r.without:
        lines.append(f"  Left out there: {', '.join(r.without)}")
    for code in sorted({*r.without_in, *r.profiles_in}):
        if gone := r.without_in.get(code):
            lines.append(f"  Left out in {code}: {', '.join(gone)}")
        if other := r.profiles_in.get(code):
            lines.append(f"  Other profiles in {code}: {', '.join(sorted(other))}")
    if r.presets:
        lines.append("  Suggested stations:")
        for p in r.presets:
            note = f" ({p['note']})" if p.get("note") else ""
            lines.append(f"    - {p.get('name')}: {p.get('freq')}, {p.get('how')}{note}")
    return "\n".join(lines)


class RegionsExtension(Extension):
    name = "regions"

    def __init__(self, config: Config, manager: Any = None):
        self.manager = manager
        self.config = config
        self.regions = active(config)
        self.lic = licence(config)
        plan(config)  # a mistake in the files is said at the start

    def routes(self, app) -> None:
        @app.get("/api/regions")
        def get_regions():
            config = getattr(self.manager, "config", None) or self.config
            p = plan(config)
            return {
                "active": [r.view() for r in active(config)],
                "licence": licence(config),
                "plan": {
                    "country": p.country,
                    "itu_region": p.itu_region,
                    "origin": p.origin,
                    **said(config),
                },
                "known": sorted(known()),
            }

    def status(self) -> dict:
        return {"active": [r.code for r in self.regions], "licence": self.lic}


def make_extension(args, config: Config, manager) -> RegionsExtension | None:
    if not {"regions", "licence", "location"} & config.sections.keys():
        return None
    return RegionsExtension(config, manager)


def cmd_regions(args, out) -> int:
    from . import config as cfg

    try:
        all_regions = known()
    except ConfigError as exc:
        out.write(f"error: {exc}\n")
        return 2
    conf = None
    try:
        conf = cfg.load(args.config)
        on = [r.code for r in active(conf)]
        lic = licence(conf)
    except ConfigError as exc:
        on, lic = [], None
        if args.codes == []:
            out.write(f"note: {exc}\n")
    if not args.codes:
        for code, r in sorted(all_regions.items()):
            mark = "*" if code in on else " "
            out.write(f"{mark} {code}  {r.name}\n")
        out.write("* active in the stations file (regions: [...])\n")
        if lic:
            out.write(f"Licence: {lic.get('callsign', '')} {lic['country']}".rstrip() + "\n")
        if conf is not None and (now := said(conf)["now"]):
            out.write(now + "\n")
        return 0
    missing = [c for c in args.codes if c.upper() not in all_regions]
    if missing:
        out.write(f"error: unknown region {', '.join(missing)}\n")
        return 2
    out.write("\n\n".join(describe(all_regions[c.upper()]) for c in args.codes) + "\n")
    return 0


def add_commands(sub) -> None:
    p = sub.add_parser("regions", help="band plans, presets and receive rules per country")
    p.add_argument("codes", nargs="*", help="show these regions in full, e.g. CH FR")
    p.set_defaults(func=cmd_regions)
