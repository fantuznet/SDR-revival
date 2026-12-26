"""Path loss over terrain: free space, diffraction, ground reflection, troposcatter.

What it models, and from which recommendation:

    free space                 Friis
    knife-edge diffraction     ITU-R P.526 J(v); several edges by Deygout (up to 3)
    ground reflection          two-ray over a flat reflector (lakes, plains)
    troposcatter               ITU-R P.452 section 4.3 (time percentage p)
    bistatic terrain echoes    radar equation with a facing factor (passive radar, multipath)

It is not the full Longley-Rice (ITM) model: no clutter, no statistics over
locations. For a point-to-point estimate within a few dB on clear-air paths
it is the same physics; docs/propagation.md says where it is weakest.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .terrain import R_EARTH, C, Profile, distance_m, grid_around, visible_from


def fspl_db(d_m, freq: float) -> np.ndarray:
    """Free-space path loss between isotropic antennas."""
    d = np.maximum(np.asarray(d_m, float), 1e-3)
    return 20 * np.log10(4 * math.pi * d * freq / C)


def knife_edge_db(v) -> np.ndarray:
    """ITU-R P.526 eq. 31: loss of one knife edge for Fresnel-Kirchhoff parameter v."""
    v = np.asarray(v, float)
    j = 6.9 + 20 * np.log10(np.sqrt((v - 0.1) ** 2 + 1) + v - 0.1)
    return np.where(v > -0.78, j, 0.0)


def fresnel_v(h, d1, d2, freq: float) -> np.ndarray:
    lam = C / freq
    d1, d2 = np.maximum(np.asarray(d1, float), 1e-3), np.maximum(np.asarray(d2, float), 1e-3)
    return np.asarray(h, float) * np.sqrt(2 / lam * (1 / d1 + 1 / d2))


@dataclass
class Edge:
    at_m: float
    v: float
    loss_db: float


def deygout(p: Profile, freq: float, k: float = 4 / 3, depth: int = 2) -> tuple[float, list[Edge]]:
    """Diffraction loss of a terrain profile by the Deygout method.

    The edge with the largest v between the two ends is the main edge; if it
    blocks the ray (v > 0) the two halves on either side are treated the
    same way, to `depth` levels (depth 2 = up to three edges, the usual
    limit). Deygout slightly overestimates closely spaced edges; it is the
    usual choice for mountain paths.
    """
    obst = p.obstacles(k)
    edges: list[Edge] = []

    def seg(i0: int, i1: int, h0: float, h1: float, level: int) -> float:
        if i1 - i0 < 2 or level > depth:
            return 0.0
        idx = np.arange(i0 + 1, i1)
        d0, d1 = p.d[i0], p.d[i1]
        line = h0 + (h1 - h0) * (p.d[idx] - d0) / max(d1 - d0, 1e-9)
        v = fresnel_v(obst[idx] - line, p.d[idx] - d0, d1 - p.d[idx], freq)
        j = int(np.argmax(v))
        if v[j] <= -0.78:
            return 0.0
        m = int(idx[j])
        loss = float(knife_edge_db(v[j]))
        edges.append(Edge(float(p.d[m]), float(v[j]), loss))
        if v[j] <= 0:
            return loss  # grazing but clear: no sub-edges
        return loss + seg(i0, m, h0, obst[m], level + 1) + seg(m, i1, obst[m], h1, level + 1)

    total = seg(0, len(p.d) - 1, p.ha, p.hb, 1)
    edges.sort(key=lambda e: e.at_m)
    return total, edges


def two_ray_db(d_m: float, ht: float, hr: float, freq: float, gamma: complex = -1.0) -> float:
    """Extra loss (dB, negative = gain) from a flat-ground reflection.

    Direct and reflected rays differ by 2 ht hr / d; with gamma = -1 (grazing
    on water or flat ground) they cancel at short paths and low heights and
    add up to +6 dB at the lobes. Heights are above the reflecting surface.
    """
    delta = 2 * ht * hr / max(d_m, 1e-3)
    k = 2 * math.pi * freq / C
    field = abs(1 + gamma * complex(math.cos(k * delta), -math.sin(k * delta)))
    return -20 * math.log10(max(field, 1e-6))


def troposcatter_db(d_m: float, freq: float, theta_t: float = 0.0, theta_r: float = 0.0,
                    n0: float = 320.0, p: float = 50.0, gains_dbi: float = 0.0) -> float:  # fmt: skip
    """Basic troposcatter loss, ITU-R P.452 eq. 45 (no gaseous absorption).

    theta_t / theta_r are the horizon elevation angles at each end in
    radians (over the level there: a little negative on a flat Earth), n0 the
    sea-level surface refractivity (about 320 in central Europe), p the
    percentage of time the loss is not exceeded.
    """
    theta = d_m / (4 / 3 * R_EARTH) + theta_t + theta_r
    return float(scatter_db(d_m, freq, theta, n0, p, gains_dbi))


def scatter_db(d_m, freq: float, theta, n0: float = 320.0, p: float = 50.0,
               gains_dbi: float = 0.0) -> np.ndarray:  # fmt: skip
    """The same for arrays, from the whole scatter angle (radians): the angle
    between the two rays that just clear the terrain at each end."""
    f = freq / 1e9
    lf = 25 * math.log10(f) - 2.5 * math.log10(f / 2) ** 2
    lc = 0.051 * math.exp(0.055 * gains_dbi)
    tp = 10.1 * (-math.log10(p / 50)) ** 0.7 if p < 50 else 0.0
    d = np.maximum(np.asarray(d_m, float) / 1000, 1e-3)
    theta = np.asarray(theta, float)
    return 190 + lf + 20 * np.log10(d) + 573 * theta - 0.15 * n0 + lc - tp


def _horizon_angle(p: Profile, k: float, from_a: bool) -> float:
    """How high the terrain stands for one end, over the straight line at sea
    level to the other end (which itself points d / 2kR below level)."""
    obst = p.obstacles(k)
    if from_a:
        d = p.d[1:]
        return float(np.max(np.arctan2(obst[1:] - p.ha, d))) if len(d) else 0.0
    d = p.length - p.d[:-1]
    return float(np.max(np.arctan2(obst[:-1] - p.hb, np.maximum(d, 1e-3)))) if len(d) else 0.0


@dataclass
class Loss:
    total_db: float
    free_space_db: float
    diffraction_db: float
    troposcatter_db: float
    mode: str  # "line of sight", "diffraction" or "troposcatter"
    edges: list[Edge]
    line_of_sight: bool


def path_loss(p: Profile, freq: float, k: float = 4 / 3, time_pct: float = 50.0,
              n0: float = 320.0) -> Loss:  # fmt: skip
    """Basic transmission loss (isotropic antennas) along a terrain profile."""
    fs = float(fspl_db(p.length, freq))
    diff, edges = deygout(p, freq, k)
    los = bool(np.all(p.ray()[1:-1] > p.obstacles(k)[1:-1])) if len(p.d) > 2 else True
    # The two angles over the same line add up to the scatter angle: the
    # curve of the Earth is in them already.
    theta = max(_horizon_angle(p, k, True) + _horizon_angle(p, k, False), 0.0)
    ts = float(scatter_db(p.length, freq, theta, n0, time_pct))
    via_diff = fs + diff
    total = -10 * math.log10(10 ** (-via_diff / 10) + 10 ** (-ts / 10))
    if ts < via_diff - 3:
        mode = "troposcatter"
    else:
        mode = "line of sight" if los and diff < 6.0 else "diffraction"
    return Loss(total, fs, diff, ts, mode, edges, los)


def plane_earth_db(d_m, product_m2, freq: float) -> np.ndarray:
    """What the reflection from the ground in front of low antennas costs over
    free space: 40 log d - 20 log (h1 h2) instead of 20 log d. 0 where the
    antennas stand high enough. product_m2: h1 times h2."""
    d = np.maximum(np.asarray(d_m, float), 1.0)
    return np.maximum(0.0, 40 * np.log10(d) - 20 * np.log10(product_m2) - fspl_db(d, freq))


def effective_heights(p: Profile, k: float = 4 / 3) -> tuple[float, float]:
    """Both antennas above the straight line through the land between them
    (least squares), at least their height above the ground at their feet."""
    slope, level = np.polyfit(p.d, p.obstacles(k), 1)
    return (
        max(p.ha - float(p.ground[0]), p.ha - float(level), 0.5),
        max(p.hb - float(p.ground[-1]), p.hb - float(level + slope * p.length), 0.5),
    )


def ground_path(p: Profile, freqs, k: float = 4 / 3) -> list[dict]:
    """What a path between two stations on the ground costs in several bands,
    over free space: along the terrain, and scattered in the troposphere.

    Bending and the loss of low antennas are joined as Blomquist and Ladell
    (1974) found it: the root of the sum of squares."""
    ha, hb = effective_heights(p, k)
    out = []
    for freq in freqs:
        res = path_loss(p, freq, k)
        plane = float(plane_earth_db(p.length, ha * hb, freq))
        out.append(
            {
                "freq": freq,
                "free_db": res.free_space_db,
                "bent_db": math.hypot(res.diffraction_db, plane),
                "ground_db": plane,
                "scatter_db": res.troposcatter_db - res.free_space_db,
            }
        )
    return out


@dataclass
class Reflector:
    lat: float
    lon: float
    height_m: float
    excess_delay_us: float  # extra path compared with the direct ray
    relative_db: float  # echo power relative to the direct path (before antennas)


def reflectors(dem, a, b, freq: float, radius: float = 15_000.0, cells: int = 61,
               sigma0: float = 0.05, top: int = 10,
               centre: tuple[float, float] | None = None) -> list[Reflector]:  # fmt: skip
    """Terrain cells both ends can see, ranked by echo strength.

    The cells searched lie within `radius` of the middle of the path, or of
    `centre` (a long path: the faces near one end matter, not the middle).

    Mountain faces seen by the transmitter and the receiver reflect and
    scatter; they produce the multipath echoes a passive radar sees as fixed
    clutter and that smear digital signals. Strength follows the bistatic
    radar equation with sigma = cell area x sigma0 x facing, where facing is
    how squarely the slope points between the two ends.
    """
    mlat, mlon = centre or ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    LA, LO = grid_around(mlat, mlon, radius, cells)
    va = visible_from(dem, a, LA, LO, 0.5)
    vb = visible_from(dem, b, LA, LO, 0.5)
    both = va & vb
    h = np.asarray(dem.height(LA, LO), float).reshape(LA.shape)
    cell = 2 * radius / (cells - 1)
    # Slope normal from the height gradient (rows go south, columns east).
    dz_dn = -np.gradient(h, axis=0) / cell
    dz_de = np.gradient(h, axis=1) / cell
    normal = np.stack([-dz_de, -dz_dn, np.ones_like(h)], -1)
    normal /= np.linalg.norm(normal, axis=-1, keepdims=True)
    lat_m = 111_200.0
    lon_m = 111_200.0 * math.cos(math.radians(mlat))

    def vec_to(site):
        ha = float(np.asarray(dem.height(site[0], site[1])).reshape(-1)[0]) + (
            site[2] if len(site) > 2 else 10.0
        )
        return np.stack([(site[1] - LO) * lon_m, (site[0] - LA) * lat_m, ha - h], -1)

    ua, ub = vec_to(a), vec_to(b)
    r1 = np.linalg.norm(ua, axis=-1)
    r2 = np.linalg.norm(ub, axis=-1)
    bis = ua / r1[..., None] + ub / r2[..., None]
    bis /= np.maximum(np.linalg.norm(bis, axis=-1, keepdims=True), 1e-9)
    facing = np.clip(np.sum(normal * bis, -1), 0, 1) ** 2
    direct = float(distance_m(a[0], a[1], b[0], b[1]))
    sigma = cell * cell * sigma0 * facing
    rel = 10 * np.log10(np.maximum(sigma * direct**2 / (4 * math.pi * r1**2 * r2**2), 1e-30))
    excess = r1 + r2 - direct
    # Cells within ~300 m of extra path are the ground along the path itself
    # (the two-ray reflection), not a separate echo.
    rel = np.where(both & (facing > 0) & (excess > 300.0), rel, -np.inf)
    order = np.argsort(rel, axis=None)[::-1]
    out = []
    for flat in order[:top]:
        i, j = np.unravel_index(flat, rel.shape)
        if not np.isfinite(rel[i, j]):
            break
        out.append(
            Reflector(
                float(LA[i, j]), float(LO[i, j]), float(h[i, j]),
                float(excess[i, j] / C * 1e6), float(rel[i, j]),
            )
        )  # fmt: skip
    return out
