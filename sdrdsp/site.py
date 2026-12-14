"""Where the antennas are: --lat/--lon, $SDRBOX_LAT/$SDRBOX_LON, or the stations file.

The real position lives only on the box (/etc/sdrbox/stations.yaml,
`location: {lat, lon}`); examples and tests use made-up coordinates.
"""

from __future__ import annotations

import os
from pathlib import Path

STATIONS = Path("/etc/sdrbox/stations.yaml")


def from_stations(path=STATIONS) -> tuple[float, float] | None:
    path = Path(path)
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


def resolve(lat=None, lon=None, stations=STATIONS) -> tuple[float, float]:
    if lat is not None and lon is not None:
        return float(lat), float(lon)
    env_lat, env_lon = os.environ.get("SDRBOX_LAT"), os.environ.get("SDRBOX_LON")
    if env_lat and env_lon:
        return float(env_lat), float(env_lon)
    found = from_stations(stations)
    if found:
        return found
    raise SystemExit(
        "no position: pass --lat and --lon, set SDRBOX_LAT/SDRBOX_LON, "
        f"or add `location: {{lat, lon}}` to {stations}"
    )


def add_arguments(p) -> None:
    p.add_argument("--lat", type=float, help="site latitude (default: stations file)")
    p.add_argument("--lon", type=float, help="site longitude")
