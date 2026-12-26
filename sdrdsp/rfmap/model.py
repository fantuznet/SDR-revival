"""Estimate how noisy each spot around the site is, and suggest quiet receive sites.

The map has a cell grid around a centre and four layers, all at one
receive frequency:

    man-made noise   ITU-R P.372 environment categories (city, residential,
                     rural, quiet rural) from OpenStreetMap land use, as dB
                     above thermal noise (Fam)
    lines            power lines, electrified railways, substations, wind turbines
                     and solar plants, each with where its level comes from and
                     how sure it is (linenoise.py), averaged over each cell
                     (cellnoise.py)
    in-band signals  transmitters whose band covers the frequency, received
                     power with terrain shadowing when a DEM is given
    overload         total power of strong transmitters in any band an SDR
                     front end sees (FM, DAB, TV, mobile): what pushes an
                     RTL-SDR or HackRF into intermodulation

and a quietness score from them. WiFi density adds to the 2.4 / 5 GHz
in-band layer: counted where somebody counted, else what such land use
typically has, and nothing at all where neither is known.

These are estimates to choose where to look. A spectrum measurement at the
spot (`sdrdsp noisemap`) is what settles it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from ..propagation.terrain import (
    VISIBILITY_STEP,
    VisibilityBudget,
    VisibilityLimit,
    distance_m,
    grid_around,
    visibility_samples,
    visible_from,
)
from . import cellnoise
from .linenoise import SILENT
from .linenoise import line_noise_db as line_noise_db

# ITU-R P.372-18, table 1: Fam = c - d log10(f / MHz), dB above kT0b (290 K).
# Valid from 0.3 to 250 MHz. Above that the curves are drawn on, down below thermal noise.
P372 = {
    "city": (76.8, 27.7),
    "residential": (72.5, 27.7),
    "rural": (67.2, 27.7),
    "quiet rural": (53.6, 28.6),
}
GALACTIC = (52.0, 23.0)
# Galactic noise does not come through the ionosphere below its critical frequency
# foF2, and falls short of the formula up to three times that (P.372-18, 4.1).
# 7 MHz is an assumption, usual by day at middle latitudes. It goes from 3 to 12.
FOF2_HZ = 7e6
# Thermal noise itself, once: P.372's f = fa + fr - 1 (lossless antenna and cable)
# with a receiver of 3 dB noise figure.
THERMAL = 1.0
CATEGORY_CODE = {"quiet rural": 0, "rural": 1, "residential": 2, "city": 3}
# WiFi networks per km2 that such a place typically has. An order of magnitude,
# not a measurement: about one per household and business in Western Europe.
WIFI_TYPICAL = {"quiet rural": 1.0, "rural": 30.0, "residential": 1000.0, "city": 3000.0}
WIFI_BANDS = ((2.4e9, 2.5e9), (5.15e9, 5.85e9))
CITY_LANDUSE = {"industrial", "commercial", "retail"}
MAX_VISIBILITY_MASKS = 4096
# A transmitter weaker than this everywhere on the map changes nothing: the
# front end starts to suffer at -45 dBm in total, a channel is taken at -85.
FAINT_DBM = -65.0
FAINT_INBAND_DBM = -110.0
# Base stations are built low and tilted down for a cell of a few km. Beyond
# their near surroundings they fade with 35 dB per decade, not 20, the next cells
# take over, and right below the mast the beam passes overhead.
MOBILE_BELOW_M = 100.0
MOBILE_NEAR_M = 300.0
MOBILE_EXTRA_DB = 15.0
MOBILE_REACH_M = 5000.0
SHADOW_DB = 25.0  # rough diffraction loss behind terrain
COARSE_CELLS = 21  # shadows of a transmitter far outside the map
COARSE_STEP_M = 200.0


def _check_mask_capacity(used: int) -> None:
    if used >= MAX_VISIBILITY_MASKS:
        raise VisibilityLimit("Too many terrain paths. Choose a smaller area or turn off terrain.")


class VisibilityCache:
    """Reuse a site's shadow across bands and co-located transmitters in one map request."""

    def __init__(self, dem):
        self.dem = dem
        self.budget = VisibilityBudget()
        # Each boolean cell costs at least eight samples against the shared
        # budget. This bounds array storage to 32 MB, even on very small maps.
        self._masks: dict[tuple, np.ndarray] = {}

    def mask(self, site, grid, rx_agl):
        """1 where the site is in view, 0 in its shadow, on grid (lat, lon, radius, cells)."""
        work = _shadow_grid(site, grid)
        key = (site, work, rx_agl)
        if key not in self._masks:
            _check_mask_capacity(len(self._masks))
            self._masks[key] = visible_from(
                self.dem,
                site,
                *grid_around(*work),
                rx_agl,
                _shadow_step(site, grid),
                budget=self.budget,
            )
        return _resample(self._masks[key], grid[3])


def _off_map(lat, lon, lat0: float, lon0: float, radius: float) -> np.ndarray:
    """Metres from points to the nearest edge of the map, 0 on it."""
    x, y = _local(lat0, lon0)(lat, lon)
    return np.hypot(np.maximum(np.abs(x) - radius, 0), np.maximum(np.abs(y) - radius, 0))


def _far(site, grid) -> bool:
    lat0, lon0, radius, _ = grid
    return bool(_off_map(site[0], site[1], lat0, lon0, radius) > radius / 2)


def _shadow_step(site, grid) -> float:
    """Metres between the terrain heights looked up along a path: an eighth of a cell."""
    if _far(site, grid):
        return COARSE_STEP_M
    return max(VISIBILITY_STEP, 2 * grid[2] / (grid[3] - 1) / 8)


def _shadow_grid(site, grid) -> tuple:
    """A transmitter well outside the map throws shadows much larger than its
    cells: one coarse grid does, for every map and band of the request."""
    lat0, lon0, radius, cells = grid
    if cells > COARSE_CELLS and _far(site, grid):
        return (lat0, lon0, radius, COARSE_CELLS)
    return grid


def _resample(mask: np.ndarray, cells: int) -> np.ndarray:
    n = mask.shape[0]
    if n == cells:
        return mask.astype(float)
    at = np.linspace(0, n - 1, cells)
    low = np.minimum(at.astype(int), n - 2)
    part = at - low
    m = mask.astype(float)
    rows = m[low] * (1 - part)[:, None] + m[low + 1] * part[:, None]
    return rows[:, low] * (1 - part) + rows[:, low + 1] * part


def fam_db(category: str, freq: float) -> float:
    """Man-made noise of such surroundings, dB over thermal noise. Below 0: weaker than it."""
    c, d = P372[category]
    return c - d * math.log10(max(freq, 0.3e6) / 1e6)


def galactic_db(freq: float) -> float:
    """Noise of the sky, dB over thermal noise. SILENT where the ionosphere keeps it out."""
    if freq <= FOF2_HZ:
        return SILENT
    c, d = GALACTIC
    # All of it from three times foF2 on, none at foF2. In between by the part of the
    # sky that is open (1 - foF2 / f), scaled to meet both ends.
    through = min(1.0, 1.5 * (1 - FOF2_HZ / freq))
    return c - d * math.log10(freq / 1e6) + 10 * math.log10(through)


@dataclass
class Scene:
    emitters: list[dict] = field(default_factory=list)
    lines: list[dict] = field(default_factory=list)
    areas: list[dict] = field(default_factory=list)
    # {"lat", "lon", "count"} heard there; with "area_km2" a total over that square.
    wifi: list[dict] = field(default_factory=list)
    # (south, west, north, east) boxes whose land use is known; None: everywhere.
    covered: list[tuple] | None = None

    # Separate from emitters: never assign power or assume activity from a directory.
    repeaters: list[dict] = field(default_factory=list)

    def merge(self, other: dict) -> Scene:
        for k in ("emitters", "lines", "areas", "wifi", "repeaters"):
            getattr(self, k).extend(other.get(k, []))
        return self


def _on_band(emitter: dict, freq: float) -> bool:
    return any(lo <= freq <= hi for lo, hi in emitter.get("bands", []))


def _strong(emitter: dict) -> bool:
    return (
        any(lo < 1.8e9 and hi > 24e6 for lo, hi in emitter.get("bands", []))
        and emitter["kind"] != "wifi"
    )


def _carrier(e: dict) -> float:
    lo, hi = e["bands"][0]
    return (lo + hi) / 2


def _power(e: dict, dist: np.ndarray) -> np.ndarray:
    """Received power (dBm, isotropic antenna, at the transmitter's own
    frequency) without terrain."""
    d = np.maximum(dist, MOBILE_BELOW_M if e["kind"] == "mobile" else 30.0)
    f = _carrier(e)
    p = e.get("eirp_dbm", 50.0) - 20 * np.log10(4 * math.pi * d * f / 299_792_458.0)
    if e["kind"] == "mobile":
        p = p - MOBILE_EXTRA_DB * np.log10(np.maximum(d / MOBILE_NEAR_M, 1.0))
    return p


def _shaded(e: dict) -> bool:
    """Whether terrain shadows are worth working out. Not for base stations:
    there are thousands, each for its own surroundings."""
    return e["kind"] != "mobile"


def relevant(scene: Scene, lat0: float, lon0: float, radius: float, freq: float) -> list[dict]:
    """The transmitters that can matter on this map at this frequency."""
    out = []
    if not scene.emitters:
        return out
    places = np.array([(e["lat"], e["lon"]) for e in scene.emitters], float)
    aways = _off_map(places[:, 0], places[:, 1], lat0, lon0, radius)
    for e, away in zip(scene.emitters, aways, strict=True):
        if e["kind"] == "mobile" and away > MOBILE_REACH_M:
            continue
        on_band = _on_band(e, freq)
        if not (on_band or _strong(e)):
            continue
        level = float(_power(e, away))
        if on_band:
            level += 20 * math.log10(_carrier(e) / freq)
        if level >= (FAINT_INBAND_DBM if on_band else FAINT_DBM):
            out.append(e)
    return out


def check_visibility(scene: Scene, lat0: float, lon0: float, radius: float, grids) -> int:
    """Price every distinct site/grid before reading a single terrain profile.
    Returns the samples it will take.

    All dashboard bands share a centre, radius and antenna heights. The real
    cache still enforces its own limits independently of this dry run.
    """
    budget = VisibilityBudget()
    seen = set()
    points = {}
    for cells, freqs in grids:
        for e in (e for freq in freqs for e in relevant(scene, lat0, lon0, radius, freq)):
            if not _shaded(e):
                continue
            site = (e["lat"], e["lon"])
            grid = (lat0, lon0, radius, cells)
            work = _shadow_grid(site, grid)
            if (site, work) in seen:
                continue
            _check_mask_capacity(len(seen))
            if work not in points:
                points[work] = grid_around(*work)
            lat, lon = points[work]
            step = _shadow_step(site, grid)
            budget.reserve(visibility_samples(distance_m(*site, lat, lon), step) * lat.size)
            seen.add((site, work))
    return VisibilityBudget().remaining - budget.remaining


@dataclass
class RFMap:
    lat: np.ndarray
    lon: np.ndarray
    freq: float
    category: np.ndarray  # 0 quiet rural .. 3 city
    manmade_db: np.ndarray  # dB above thermal, 0 where it is weaker, like the next two
    lines_db: np.ndarray  # average over the cell
    lines_high_db: np.ndarray  # its loudest spot, at the upper end of what is known
    noise_db: np.ndarray  # power sum of thermal, man-made, lines and galactic
    spot_db: np.ndarray  # the same at the very middle of the cell
    inband_dbm: np.ndarray  # strongest in-band transmitter, isotropic antenna
    overload_dbm: np.ndarray  # total strong-signal power
    wifi_per_km2: np.ndarray  # counted or typical; NaN: not known
    wifi_counted: np.ndarray  # counted only; NaN: nobody counted here
    score: np.ndarray  # 0 (bad) .. 1 (quiet)
    cell_m: float
    centre: tuple[float, float]
    around: np.ndarray  # man-made and galactic noise as a power over thermal: all but the lines


def _local(lat0: float, lon0: float):
    kx = 111_320.0 * math.cos(math.radians(lat0))
    ky = 110_574.0

    def xy(lat, lon):
        dl = np.asarray(lon, float) - lon0
        dl = np.where(np.abs(dl) > 180, (dl + 180) % 360 - 180, dl)
        return dl * kx, (np.asarray(lat, float) - lat0) * ky

    return xy


def _inside(px: np.ndarray, py: np.ndarray, ring: np.ndarray) -> np.ndarray:
    """Even-odd point-in-polygon for many points (ring as (n, 2) x/y)."""
    inside = np.zeros(px.shape, bool)
    x, y = ring[:, 0], ring[:, 1]
    j = len(ring) - 1
    for i in range(len(ring)):
        cross = (y[i] > py) != (y[j] > py)
        with np.errstate(divide="ignore", invalid="ignore"):
            xint = (x[j] - x[i]) * (py - y[i]) / (y[j] - y[i]) + x[i]
        inside ^= cross & (px < xint)
        j = i
    return inside


def _blur(a: np.ndarray, cells: int) -> np.ndarray:
    """Box blur of (2 cells + 1) width, edges handled by normalising."""
    # A wider kernel contains the same neighbours and only adds zero padding.
    cells = min(cells, max(a.shape) - 1)
    if cells <= 0:
        return a
    k = 2 * cells + 1
    pad = np.pad(a, cells)
    ones = np.pad(np.ones_like(a), cells)
    cs = np.cumsum(np.cumsum(pad, 0), 1)
    co = np.cumsum(np.cumsum(ones, 0), 1)
    cs = np.pad(cs, ((1, 0), (1, 0)))
    co = np.pad(co, ((1, 0), (1, 0)))
    h, w = a.shape
    s = cs[k : k + h, k : k + w] - cs[:h, k : k + w] - cs[k : k + h, :w] + cs[:h, :w]
    n = co[k : k + h, k : k + w] - co[:h, k : k + w] - co[k : k + h, :w] + co[:h, :w]
    return s / np.maximum(n, 1)


def _total_db(*powers) -> np.ndarray:
    """dB of all noise over thermal noise, which is in it once."""
    return 10 * np.log10(THERMAL + sum(powers))


def _ratio(db):
    return 10 ** (np.asarray(db, float) / 10)


def _above_thermal(power: np.ndarray) -> np.ndarray:
    """dB of a sum of powers over thermal noise, 0 where there is less than 0.5 dB."""
    db = 10 * np.log10(np.maximum(power, 10 ** (SILENT / 10)))
    return np.where(db < 0.5, 0.0, db)


def lines_over(
    scene: Scene, lat0: float, lon0: float, freqs, radius: float, cells: int
) -> list[cellnoise.LineNoise]:
    """The noise of the scene's lines on one grid, for several frequencies in one go:
    the distances, which take the time, are the same for all of them."""
    LA, LO = grid_around(lat0, lon0, radius, cells)
    xy = _local(lat0, lon0)
    x, y = xy(LA, LO)
    return cellnoise.over_cells(scene.lines, xy, x[0], y[:, 0], radius / (cells - 1), freqs)


def build(scene: Scene, lat0: float, lon0: float, freq: float, radius: float = 15_000.0,
          cells: int = 61, dem=None, emitter_agl: float = 30.0, rx_agl: float = 5.0,
          *, visibility: VisibilityCache | None = None,
          lines: cellnoise.LineNoise | None = None) -> RFMap:  # fmt: skip
    if radius <= 0:
        raise ValueError("RF map radius must be positive")
    if visibility is not None and visibility.dem is not dem:
        raise ValueError("Visibility cache belongs to a different terrain source")
    if dem is not None and visibility is None:
        visibility = VisibilityCache(dem)
    LA, LO = grid_around(lat0, lon0, radius, cells)
    xy = _local(lat0, lon0)
    px, py = xy(LA, LO)
    cell = 2 * radius / (cells - 1)

    # Land use -> P.372 category.
    city = np.zeros(LA.shape)
    res = np.zeros(LA.shape)
    for a in scene.areas:
        ring = np.array(a["ring"], float)
        if len(ring) < 3:
            continue
        rx, ry = xy(ring[:, 0], ring[:, 1])
        m = _inside(px, py, np.stack([rx, ry], 1))
        if not m.any():
            # Smaller than a cell: mark the cell holding its centre.
            cx, cy = float(np.mean(rx)), float(np.mean(ry))
            i = int(np.argmin(np.abs(py[:, 0] - cy)))
            j = int(np.argmin(np.abs(px[0, :] - cx)))
            if abs(py[i, 0] - cy) <= cell and abs(px[0, j] - cx) <= cell:
                m = np.zeros(LA.shape, bool)
                m[i, j] = True
        if a["kind"] in CITY_LANDUSE:
            city[m] = 1
        else:
            res[m] = 1
    blur = max(1, round(800 / cell))
    cf, rf = _blur(city, blur), _blur(res, blur)
    near_any = _blur(np.maximum(city, res), max(1, round(3000 / cell)))
    cat = np.where(
        cf > 0.25, 3, np.where((rf > 0.2) | (cf > 0.05), 2, np.where(near_any > 0.005, 1, 0))
    )
    names = {v: k for k, v in CATEGORY_CODE.items()}
    manmade = np.vectorize(lambda c: fam_db(names[int(c)], freq))(cat).astype(float)

    if lines is None:
        (lines,) = lines_over(scene, lat0, lon0, [freq], radius, cells)

    # Transmitters: in-band power and front-end overload.
    inband = np.full(LA.shape, -200.0)
    strong_mw = np.full(LA.shape, 1e-20)
    for e in relevant(scene, lat0, lon0, radius, freq):
        ex, ey = xy(e["lat"], e["lon"])
        p = _power(e, np.hypot(px - ex, py - ey))
        if visibility is not None and _shaded(e):
            site = (e["lat"], e["lon"], emitter_agl)
            in_view = visibility.mask(site, (lat0, lon0, radius, cells), rx_agl)
            p = p - SHADOW_DB * (1 - in_view)
        if _on_band(e, freq):
            # Same EIRP at the receive frequency.
            pf = p + 20 * math.log10(_carrier(e) / freq)
            inband = np.maximum(inband, pf)
        if _strong(e):
            strong_mw += 10 ** (p / 10)
    overload = 10 * np.log10(strong_mw)

    wifi, counted = _wifi_density(scene, cat, LA, LO, (px, py), xy, cell)
    if _wifi_band(freq):
        level = -90 + 10 * np.log10(np.maximum(np.nan_to_num(wifi), 1e-3))
        inband = np.maximum(inband, np.where(np.nan_to_num(wifi) > 0, level, -200))

    around = _ratio(manmade) + _ratio(galactic_db(freq))
    noise, spot = (_total_db(around, p) for p in (lines.average, lines.middle))
    score = score_of(noise, overload, inband, freq)
    return RFMap(
        LA, LO, freq, cat, np.maximum(manmade, 0), _above_thermal(lines.average),
        _above_thermal(lines.upper), noise, spot, inband, overload, wifi, counted, score, cell,
        (lat0, lon0), around,
    )  # fmt: skip


def noise_at(m: RFMap, scene: Scene, lat, lon) -> np.ndarray:
    """The estimate at places of the map: as noise_db, but with the lines and plants as
    loud as they are there, not their average over the cell."""
    n = m.lat.shape[0]
    lat, lon = np.atleast_1d(np.asarray(lat, float)), np.atleast_1d(np.asarray(lon, float))
    xy = _local(*m.centre)
    x, y = xy(lat, lon)
    at = lambda v, first: np.clip(np.rint((v - first) / m.cell_m), 0, n - 1).astype(int)  # noqa: E731
    half = (n - 1) / 2 * m.cell_m
    around = m.around[at(-y, -half), at(x, -half)]
    return _total_db(around, cellnoise.at_places(scene.lines, xy, x, y, m.freq))


def _wifi_band(freq: float) -> bool:
    return any(lo <= freq <= hi for lo, hi in WIFI_BANDS)


def _typical_wifi(scene: Scene, cat: np.ndarray, lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    """Networks per km2 by land use, NaN where the land use is not known."""
    names = {v: k for k, v in CATEGORY_CODE.items()}
    typical = np.array([WIFI_TYPICAL[names[c]] for c in range(len(names))])[cat]
    if scene.covered is None:
        known = np.full(cat.shape, bool(scene.areas))
    else:
        known = np.zeros(cat.shape, bool)
        for south, west, north, east in scene.covered:
            known |= (lat >= south) & (lat <= north) & (lon >= west) & (lon <= east)
    return np.where(known, typical, np.nan)


def _wifi_density(scene: Scene, cat, LA, LO, at, xy, cell) -> tuple[np.ndarray, np.ndarray]:
    """(networks per km2 as far as known, the counted part of it).

    A total over a square (WiGLE) stands for that square: it is spread over
    the cells like the typical density, so the houses get it and not the
    fields. What was heard while passing by is at least that many: it can
    raise the density of its cell, never lower it.
    """
    px, py = at
    km2 = (cell / 1000) ** 2
    typical = _typical_wifi(scene, cat, LA, LO)
    tiles = np.full(cat.shape, np.nan)
    heard = np.zeros(cat.shape)
    for w in scene.wifi:
        count = float(w.get("count", 1))
        if not count > 0:
            continue  # nobody was there, or nothing was heard: no knowledge
        wx, wy = (float(v) for v in xy(w["lat"], w["lon"]))
        if w.get("area_km2"):
            half = 500 * math.sqrt(w["area_km2"])
            inside = (np.abs(px - wx) <= half) & (np.abs(py - wy) <= half)
            if inside.any():
                weight = typical[inside]
                weight = weight if np.isfinite(weight).all() else np.ones(weight.shape)
                share = count / w["area_km2"] * weight / weight.mean()
                tiles[inside] = np.fmax(tiles[inside], share)
                continue
        i = round((float(py[0, 0]) - wy) / cell)
        j = round((wx - float(px[0, 0])) / cell)
        if 0 <= i < cat.shape[0] and 0 <= j < cat.shape[1]:
            heard[i, j] += count
    heard = np.where(heard > 0, heard / km2, np.nan)
    known = np.where(np.isfinite(tiles), tiles, typical)
    return np.fmax(known, heard), np.fmax(tiles, heard)


def score_of(noise, overload, inband, freq: float) -> np.ndarray:
    """0 (bad) .. 1 (quiet): noise against the quietest place possible at this
    frequency, front-end overload and in-band occupancy."""
    floor = float(_total_db(_ratio(fam_db("quiet rural", freq)), _ratio(galactic_db(freq))))
    # One transmitter takes one channel. WiFi fills its whole band, the more so
    # the more networks there are: from a lone farm to a town centre.
    occupied = (
        np.clip((inband + 90) / 30, 0, 1) if _wifi_band(freq) else np.where(inband > -85, 0.3, 0.0)
    )
    penalty = np.clip((noise - floor) / 20, 0, 1.5) + np.clip((overload + 45) / 30, 0, 1) + occupied
    return np.clip(1 - penalty / 2, 0, 1)


def at_middle(m: RFMap) -> tuple[np.ndarray, np.ndarray]:
    """(score, noise) at the very middle of each cell, for a spot that is named by its position."""
    return score_of(m.spot_db, m.overload_dbm, m.inband_dbm, m.freq), m.spot_db


def suggest(
    m: RFMap, n: int = 5, min_spacing_m: float = 2000.0, mask: np.ndarray | None = None
) -> list[dict]:
    """The n quietest cells, at least min_spacing_m apart, with why they score as they do.

    Each is named by its middle, where a line may pass: the louder of that spot and
    the average over the cell counts. Among equal scores, as in quiet country, the one
    with the least noise right beside a line comes first, then the nearest.
    """
    xy = _local(*m.centre)
    px, py = xy(m.lat, m.lon)
    if mask is None:
        # Inside the circle, not the square's corners.
        mask = np.hypot(px, py) <= m.cell_m * (m.lat.shape[0] - 1) / 2
    total = np.minimum(m.score, at_middle(m)[0])
    noise = np.maximum(m.noise_db, m.spot_db)
    score = np.where(mask, total, -1)
    # Scores are shown with two digits: smaller differences do not count.
    keys = (np.hypot(px, py), np.round(m.lines_high_db), -np.round(score, 2))
    order = np.lexsort([k.ravel() for k in keys])
    picked: list[tuple[int, int]] = []
    names = {v: k for k, v in CATEGORY_CODE.items()}
    out = []
    for flat in order:
        i, j = np.unravel_index(flat, score.shape)
        if score[i, j] < 0:
            break
        if all(
            math.hypot(px[i, j] - px[a, b], py[i, j] - py[a, b]) >= min_spacing_m for a, b in picked
        ):
            picked.append((i, j))
            out.append(
                {
                    "lat": float(m.lat[i, j]), "lon": float(m.lon[i, j]), "score": float(score[i, j]),
                    "environment": names[int(m.category[i, j])], "noise_db": float(noise[i, j]),
                    "lines_db": float(m.lines_db[i, j]), "lines_high_db": float(m.lines_high_db[i, j]),
                    "overload_dbm": float(m.overload_dbm[i, j]),
                    "inband_dbm": float(m.inband_dbm[i, j]) if m.inband_dbm[i, j] > -199 else None,
                }
            )  # fmt: skip
            if len(out) >= n:
                break
    return out


def tdoa_layout(m: RFMap, nodes: int = 3, min_sep_m: float = 2000.0, sigma_ns: float = 30.0,
                candidates: int = 25, area_m: float | None = None, mask: np.ndarray | None = None) -> dict:  # fmt: skip
    """Pick TDOA node sites: quiet cells that also give a good position geometry.

    Greedy: start at the quietest cell, then add the candidate that most
    lowers the median position error over the area (sdrdsp.tdoa
    expected_error), with a penalty for noise. Returns the sites and the
    predicted median error.
    """
    from .. import geo, tdoa

    cand = suggest(m, candidates, min_sep_m, mask)
    if len(cand) < nodes:
        raise ValueError(
            f"only {len(cand)} candidate sites {min_sep_m:.0f} m apart; lower --min-sep"
        )
    frame = geo.Frame(m.centre[0], m.centre[1], 0.0)
    enu = np.array([frame.enu(c["lat"], c["lon"], 0.0) for c in cand])
    area = area_m or (m.cell_m * (m.lat.shape[0] - 1) / 2) * 0.7
    g = np.linspace(-area, area, 13)
    gx, gy = np.meshgrid(g, g)
    pts = np.stack([gx.ravel(), gy.ravel(), np.zeros(gx.size)], 1)
    sigma_m = sigma_ns * 1e-9 * geo.C

    def cost(idx):
        if len(idx) < 3:
            return math.inf
        err = tdoa.expected_error(enu[list(idx)], pts, sigma_m)
        med = float(np.median(err[np.isfinite(err)])) if np.isfinite(err).any() else math.inf
        noise = float(np.mean([1 - cand[i]["score"] for i in idx]))
        return med * (1 + noise)

    chosen = [0]
    while len(chosen) < nodes:
        best, best_c = None, math.inf
        for i in range(len(cand)):
            if i in chosen:
                continue
            trial = [*chosen, i]
            if len(trial) < 3:
                # Two nodes say nothing yet: prefer spread.
                c = -float(np.linalg.norm(enu[i] - enu[chosen[0]])) * cand[i]["score"]
            else:
                c = cost(trial)
            if c < best_c:
                best, best_c = i, c
        chosen.append(best)
    err = tdoa.expected_error(enu[chosen], pts, sigma_m)
    fin = err[np.isfinite(err)]
    return {
        "nodes": [cand[i] for i in chosen],
        "median_error_m": float(np.median(fin)) if fin.size else None,
        "p90_error_m": float(np.percentile(fin, 90)) if fin.size else None,
        "sigma_ns": sigma_ns,
        "area_half_width_m": area,
    }
