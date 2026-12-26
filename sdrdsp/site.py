"""Where the antennas are: --lat/--lon or --locator, $SDRBOX_LAT/$SDRBOX_LON, or the box's settings.

The real position lives only on the box: set from the sdrbox dashboard in
/var/lib/sdrbox/location.yaml ($SDRBOX_LOCATION_FILE), which wins, or in the
stations file (/etc/sdrbox/stations.yaml, `location: {lat, lon}`). A sdrbox that runs
with another stations file (`--config`) names it to its jobs in $SDRBOX_STATIONS.
Examples and tests use made-up coordinates.
"""

from __future__ import annotations

import argparse
import math
import os
from pathlib import Path

from .boxpaths import native

STATIONS = native("/etc/sdrbox/stations.yaml")
UNITS = ("km", "miles")
DASHBOARD = native("/var/lib/sdrbox/location.yaml")


def stations_file() -> Path:
    return Path(os.environ.get("SDRBOX_STATIONS") or STATIONS)


def dashboard_file() -> Path:
    return Path(os.environ.get("SDRBOX_LOCATION_FILE") or DASHBOARD)


def _latlon(raw) -> tuple[float, float] | None:
    try:
        lat, lon = float(raw["lat"]), float(raw["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 360 else None


def from_dashboard(path=None) -> tuple[float, float] | None:
    """The position set from the sdrbox dashboard, if any."""
    path = Path(path) if path else dashboard_file()
    try:
        import yaml

        return _latlon(yaml.safe_load(path.read_text()) or {})
    except Exception:  # missing file, no PyYAML, broken YAML: not set
        return None


def from_stations(path=None) -> tuple[float, float] | None:
    path = Path(path or stations_file())
    if not path.is_file():
        return None
    try:
        import yaml
    except ImportError:
        return None
    try:
        loc = (yaml.safe_load(path.read_text()) or {}).get("location") or {}
        return float(loc["lat"]), float(loc["lon"])
    except (KeyError, TypeError, ValueError, yaml.YAMLError):
        return None


def country(path=None) -> str | None:
    """The `licence: country` of the stations file, which sdrbox checks."""
    path = Path(path or stations_file())
    try:
        import yaml

        lic = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("licence")
        code = lic.get("country")
    except Exception:  # missing file, no PyYAML, broken YAML, no licence: not set
        return None
    return "NO" if code is False else str(code or "").strip().upper() or None  # NO is YAML's false


def licence(path=None) -> str | None:
    """The licence of the stations file, such as CH-HB3: the country, with the class
    under `licence: class:` or the one that the call sign shows. "CH" without either."""
    from .propagation import countrybands

    try:
        import yaml

        path = Path(path or stations_file())
        lic = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("licence")
        return countrybands.licence(country(path), lic.get("class"), lic.get("callsign"))
    except Exception:  # missing file, no PyYAML, broken YAML, no licence: not set
        return None


def listening(path=None) -> str | None:
    """Whose frequencies count for receiving, as a code such as US or ITU2.

    The first of `regions:` in the stations file, where the owner says what is
    listened to; else the country the box stands in (country_there); else that of
    the licence. None when nothing is known. The dashboard has the same rule
    (sdrbox/regions.py, plan) and asks `sdrdsp country` for the place.
    """
    from .countries import region_of

    path = Path(path or stations_file())
    try:
        import yaml

        first = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("regions")
        first = first[0] if isinstance(first, list) and first else first
    except Exception:  # missing file, no PyYAML, broken YAML: not set
        first = None
    code = "NO" if first is False else str(first or "").strip().upper()
    if len(code) == 2 and code.isascii() and code.isalpha():
        return code
    known = [c for c in (_standing(path), country(path)) if c]
    if code in ("ITU1", "ITU2", "ITU3"):  # a whole region: a country in it says more
        return next((c for c in known if region_of(c) == int(code[3])), code)
    return known[0] if known else None


# Places in the outlines with a code that ISO 3166 only reserves, and the country they
# belong to: the Canary Islands, Ceuta and Melilla, Ascension, Tristan da Cunha, Diego Garcia,
# Clipperton.
_RESERVED = {"IC": "ES", "EA": "ES", "AC": "SH", "TA": "SH", "DG": "IO", "CP": "FR"}


def country_there(where) -> str | None:
    """Whose frequencies count at a place (countries.where.locate): the country it is in,
    at sea the nearest one within 300 km. None farther out and in Antarctica."""
    code = where.code or (where.borders[0].code if where.borders else None)
    return None if code == "AQ" else _RESERVED.get(code, code)


def _standing(stations: Path) -> str | None:
    """The country whose frequencies count at the saved position."""
    from .countries.where import locate

    env = _latlon({"lat": os.environ.get("SDRBOX_LAT"), "lon": os.environ.get("SDRBOX_LON")})
    place = env or from_dashboard() or from_stations(stations)
    try:
        return country_there(locate(*place)) if place else None
    except ValueError:
        return None


def units(path=None) -> str:
    """What the people here read distances in, "km" or "miles": `units:` of the
    stations file, else the licence country. sdrbox decides the same way
    (sdrbox.regions.units)."""
    path = Path(path or stations_file())
    try:
        import yaml

        said = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("units")
    except Exception:  # missing file, no PyYAML, broken YAML: not set
        said = None
    if (said := str(said or "").lower()) in UNITS:
        return said
    from .countries import covering

    where = covering(country(path) or "")
    return "miles" if where and where.code in ("US", "GB") else "km"


_NAMES = ("location", "position", "lat", "latitude", "lon", "lng", "longitude")


def strict(raw, where) -> tuple[float, float] | None:
    """A position as somebody wrote it: None when there is none, ValueError
    when something is there that is not `lat` and `lon`."""
    if raw is None or raw == {}:
        return None
    if isinstance(raw, dict):
        if not set(raw) - {"alt", "set"}:
            return None
        if {"lat", "lon"} <= set(raw) and raw["lat"] is None and raw["lon"] is None:
            return None
    found = _latlon(raw) if isinstance(raw, dict) else None
    if found is None or not all(map(math.isfinite, found)):
        raise ValueError(f"the position in {where} is not `lat` and `lon` in degrees")
    return found


def saved(stations=None) -> tuple[float, float] | None:
    """The position the box is set to, or None when none is set.

    For the transmit check, which must not take a broken file for "not set":
    ValueError when a position is there and cannot be read.
    """
    env = os.environ.get("SDRBOX_LAT"), os.environ.get("SDRBOX_LON")
    if any(env):
        found = _latlon({"lat": env[0], "lon": env[1]})
        if found is None:
            raise ValueError("$SDRBOX_LAT and $SDRBOX_LON are not a position")
        return found
    for path, key in ((dashboard_file(), None), (Path(stations or stations_file()), "location")):
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        except (OSError, UnicodeError) as exc:
            raise ValueError(f"cannot read the position in {path}: {exc}") from None
        if not key and not text.strip():  # cut off by a power failure: a position was there
            raise ValueError(f"the position file {path} is empty: save the position again")
        try:
            import yaml

            raw = yaml.safe_load(text)
        except Exception as exc:  # no PyYAML, broken YAML
            raise ValueError(f"cannot read the position in {path}: {str(exc)[:120]}") from None
        if key and isinstance(raw, dict):
            if odd := [k for k in raw if k != key and str(k).lower() in _NAMES]:
                raise ValueError(
                    f"{path}: {odd[0]!r} must be written `{key}: {{lat: .., lon: ..}}`"
                )
            raw = raw.get(key)
        elif key and raw is not None:
            raise ValueError(f"cannot read the position in {path}: no mapping")
        if found := strict(raw, path):
            return found
    return None


def resolve(lat=None, lon=None, stations=None) -> tuple[float, float]:
    if lat is not None and lon is not None:
        return float(lat), float(lon)
    env_lat, env_lon = os.environ.get("SDRBOX_LAT"), os.environ.get("SDRBOX_LON")
    if env_lat and env_lon:
        return float(env_lat), float(env_lon)
    found = from_dashboard() or from_stations(stations)
    if found:
        return found
    raise SystemExit(
        "no position: pass --lat and --lon or --locator, set SDRBOX_LAT/SDRBOX_LON, set it in the "
        f"sdrbox dashboard, or add `location: {{lat, lon}}` to {stations or stations_file()}"
    )


class _Place(argparse.Action):
    """--locator fills in --lat and --lon, and a place given both ways is refused."""

    def __call__(self, parser, ns, value, option_string=None):
        square = self.dest == "locator"
        if ns.locator or (square and not (ns.lat is None and ns.lon is None)):
            parser.error("give --lat and --lon, or --locator, not both")
        setattr(ns, self.dest, value)
        if square:
            from .inventions.geo_radio import locator_to_latlon

            try:
                ns.lat, ns.lon = locator_to_latlon(value)
            except ValueError as exc:
                parser.error(str(exc))


def add_arguments(p) -> None:
    p.add_argument(
        "--lat", type=float, action=_Place, help="latitude (default: the saved position)"
    )
    p.add_argument("--lon", type=float, action=_Place, help="longitude")
    p.add_argument(
        "--locator", action=_Place, help="instead: the middle of a square, e.g. JN37 or JN36be"
    )


def add_units(p) -> None:
    p.add_argument(
        "--units",
        choices=UNITS,
        help="distances in the text (default: units: in the stations file, else as in the "
        "country of the licence); JSON stays in km",
    )


COUNTRY_HELP = (
    "ISO code whose amateur bands count, with a licence class (CH-HB3) or without, "
    "or CH,FR for what both allow (default: licence: in the stations file, "
    "else IARU Region 1)"
)
