"""The Earth's magnetic field where the antennas are: model, observatory, indices.

Three kinds of "local magnetic field" for the Ham info panel and
`sdrdsp spacewx`:

    declination, inclination, H, Z, F, yearly change      World Magnetic Model
                                                          WMM2025 (offline, built in)
    nearest INTERMAGNET observatory: H now, deviation,    BGS GIN web service
    rate of change, local K estimate per 3 h              (1-minute data)
    Hp30 (30-minute planetary index), Dst (ring current), GFZ Potsdam, NOAA SWPC
    solar wind Bz, Bt, speed, density at L1               (parsed here, fetched by spacewx)

The model is the quiet main field: a compass points along the declination and
a dip needle along the inclination. The observatory shows what the field is
doing now; storms show up there as H dropping and jumping by tens to hundreds
of nT. The local K here is an estimate (3-hour range of X and Y after removing
a straight-line trend, scaled to the observatory's K9 limit), close to but not
the observatory's official K, which uses a quiet-day curve.

WMM2025 coefficients (wmm2025.cof, valid 2025.0-2030.0) are from NOAA NCEI and
the British Geological Survey and are in the public domain. INTERMAGNET data
are free for non-commercial use with acknowledgement: "The results presented
in this paper rely on data collected at magnetic observatories. We thank the
national institutes that support them and INTERMAGNET for promoting high
standards of magnetic observatory practice (www.intermagnet.org)."
"""

from __future__ import annotations

import itertools
import math
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path

COF = Path(__file__).with_name("wmm2025.cof")
A_REF_KM = 6371.2  # geomagnetic reference radius
WGS84_A = 6378.137
WGS84_F = 1 / 298.257223563
# Geomagnetic north pole of the centred dipole (IGRF, epoch 2025).
DIPOLE_POLE = (80.8, -72.8)

GIN = "https://imag-data.bgs.ac.uk/GIN_V1/GINServices"
GFZ = "https://kp.gfz-potsdam.de/app/json/"

# INTERMAGNET observatories: IAGA code -> (name, lat, lon). Positions rounded
# to 0.01 degree; they only choose the nearest one.
OBSERVATORIES: dict[str, tuple[str, float, float]] = {
    "FUR": ("Fürstenfeldbruck", 48.17, 11.28),
    "CLF": ("Chambon-la-Forêt", 48.02, 2.26),
    "WNG": ("Wingst", 53.74, 9.07),
    "NGK": ("Niemegk", 52.07, 12.68),
    "BDV": ("Budkov", 49.08, 14.02),
    "DOU": ("Dourbes", 50.10, 4.59),
    "HAD": ("Hartland", 51.00, -4.48),
    "ESK": ("Eskdalemuir", 55.31, -3.21),
    "LER": ("Lerwick", 60.14, -1.18),
    "EBR": ("Ebro", 40.96, 0.33),
    "SPT": ("San Pablo-Toledo", 39.55, -4.35),
    "AQU": ("L'Aquila", 42.38, 13.32),
    "PAG": ("Panagyurishte", 42.52, 24.18),
    "THY": ("Tihany", 46.90, 17.89),
    "HRB": ("Hurbanovo", 47.87, 18.19),
    "BEL": ("Belsk", 51.84, 20.79),
    "UPS": ("Uppsala", 59.90, 17.35),
    "NUR": ("Nurmijärvi", 60.51, 24.66),
    "ABK": ("Abisko", 68.36, 18.82),
    "SOD": ("Sodankylä", 67.37, 26.63),
    "BOU": ("Boulder", 40.14, -105.24),
    "FRD": ("Fredericksburg", 38.21, -77.37),
    "OTT": ("Ottawa", 45.40, -75.55),
    "HER": ("Hermanus", -34.43, 19.23),
    "KAK": ("Kakioka", 36.23, 140.19),
    "CNB": ("Canberra", -35.32, 149.36),
}
# K scale lower limits (nT) for K9 = 500; other observatories scale linearly.
K_LIMITS_500 = (0, 5, 10, 20, 40, 70, 120, 200, 330, 500)
MISSING = 88888.0  # IAGA-2002: 99999 = missing, 88888 = not recorded


# ------------------------------------------------------------------ WMM


@lru_cache(maxsize=1)
def _coefficients(
    path: str = str(COF),
) -> tuple[float, list[tuple[int, int, float, float, float, float]]]:
    lines = Path(path).read_text().splitlines()
    epoch = float(lines[0].split()[0])
    rows = []
    for ln in lines[1:]:
        parts = ln.split()
        if len(parts) < 6 or parts[0].startswith("9999"):
            break
        n, m = int(parts[0]), int(parts[1])
        g, h, gd, hd = (float(x) for x in parts[2:6])
        rows.append((n, m, g, h, gd, hd))
    return epoch, rows


def decimal_year(when: datetime) -> float:
    start = datetime(when.year, 1, 1, tzinfo=UTC)
    end = datetime(when.year + 1, 1, 1, tzinfo=UTC)
    return when.year + (when - start).total_seconds() / (end - start).total_seconds()


def _xyz(lat: float, lon: float, alt_km: float, year: float) -> tuple[float, float, float]:
    """North, east, down field components (nT) in geodetic coordinates."""
    epoch, rows = _coefficients()
    nmax = max(r[0] for r in rows)
    dt = year - epoch
    g = [[0.0] * (nmax + 1) for _ in range(nmax + 1)]
    h = [[0.0] * (nmax + 1) for _ in range(nmax + 1)]
    for n, m, gg, hh, gd, hd in rows:
        g[n][m] = gg + dt * gd
        h[n][m] = hh + dt * hd

    # Geodetic -> geocentric spherical.
    phi = math.radians(lat)
    e2 = WGS84_F * (2 - WGS84_F)
    rc = WGS84_A / math.sqrt(1 - e2 * math.sin(phi) ** 2)
    p = (rc + alt_km) * math.cos(phi)
    z = (rc * (1 - e2) + alt_km) * math.sin(phi)
    r = math.hypot(p, z)
    phi_c = math.asin(z / r)
    theta = math.pi / 2 - phi_c
    ct, st = math.cos(theta), max(math.sin(theta), 1e-10)
    lam = math.radians(lon)

    # Schmidt semi-normalised Legendre functions and their theta derivatives.
    P = [[0.0] * (nmax + 1) for _ in range(nmax + 1)]
    dP = [[0.0] * (nmax + 1) for _ in range(nmax + 1)]
    P[0][0] = 1.0
    for n in range(1, nmax + 1):
        for m in range(n + 1):
            if n == m:
                P[n][m] = st * P[n - 1][m - 1]
                dP[n][m] = st * dP[n - 1][m - 1] + ct * P[n - 1][m - 1]
            elif n == 1:
                P[n][m] = ct * P[n - 1][m]
                dP[n][m] = ct * dP[n - 1][m] - st * P[n - 1][m]
            else:
                k = ((n - 1) ** 2 - m**2) / ((2 * n - 1) * (2 * n - 3))
                P[n][m] = ct * P[n - 1][m] - k * P[n - 2][m]
                dP[n][m] = ct * dP[n - 1][m] - st * P[n - 1][m] - k * dP[n - 2][m]
    # Gauss -> Schmidt normalisation factors.
    S = [[0.0] * (nmax + 1) for _ in range(nmax + 1)]
    S[0][0] = 1.0
    for n in range(1, nmax + 1):
        S[n][0] = S[n - 1][0] * (2 * n - 1) / n
        for m in range(1, n + 1):
            S[n][m] = S[n][m - 1] * math.sqrt((n - m + 1) * (2 if m == 1 else 1) / (n + m))

    br = bt = bp = 0.0
    for n in range(1, nmax + 1):
        ar = (A_REF_KM / r) ** (n + 2)
        for m in range(n + 1):
            cm, sm = math.cos(m * lam), math.sin(m * lam)
            gs, hs = g[n][m] * S[n][m], h[n][m] * S[n][m]
            br += ar * (n + 1) * (gs * cm + hs * sm) * P[n][m]
            bt -= ar * (gs * cm + hs * sm) * dP[n][m]
            bp += ar * m * (gs * sm - hs * cm) * P[n][m]
    bp /= st
    x_c, y, z_c = -bt, bp, -br
    # Rotate back to geodetic north / down.
    psi = phi_c - phi
    x = x_c * math.cos(psi) - z_c * math.sin(psi)
    zz = x_c * math.sin(psi) + z_c * math.cos(psi)
    return x, y, zz


def _elements(x: float, y: float, z: float) -> dict:
    hh = math.hypot(x, y)
    return {
        "declination": math.degrees(math.atan2(y, x)),
        "inclination": math.degrees(math.atan2(z, hh)),
        "h_nt": hh,
        "x_nt": x,
        "y_nt": y,
        "z_nt": z,
        "f_nt": math.sqrt(hh * hh + z * z),
    }


def field(lat: float, lon: float, alt_m: float = 0.0, when: datetime | None = None) -> dict:
    """Main-field elements from WMM2025 and their change per year."""
    when = when or datetime.now(UTC)
    year = decimal_year(when)
    epoch, _ = _coefficients()
    now = _elements(*_xyz(lat, lon, alt_m / 1000, year))
    later = _elements(*_xyz(lat, lon, alt_m / 1000, year + 1))
    out = dict(now)
    out["per_year"] = {
        k: later[k] - now[k] for k in ("declination", "inclination", "h_nt", "z_nt", "f_nt")
    }
    out["model"] = f"WMM{int(epoch)}"
    out["valid"] = epoch <= year < epoch + 5
    d = now["declination"]
    out["compass"] = f"{abs(d):.1f}° {'E' if d >= 0 else 'W'}"
    return out


def dipole_latitude(lat: float, lon: float) -> float:
    """Geomagnetic latitude of the centred dipole (good to a degree or two)."""
    p_lat, p_lon = map(math.radians, DIPOLE_POLE)
    la, lo = math.radians(lat), math.radians(lon)
    s = math.sin(la) * math.sin(p_lat) + math.cos(la) * math.cos(p_lat) * math.cos(lo - p_lon)
    return math.degrees(math.asin(max(-1.0, min(1.0, s))))


# ------------------------------------------------------------------ observatory


def _km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    c = math.sin(p1) * math.sin(p2) + math.cos(p1) * math.cos(p2) * math.cos(dl)
    return 6371.0 * math.acos(max(-1.0, min(1.0, c)))


def k9_limit(mlat: float) -> int:
    """K9 lower limit (nT) for a geomagnetic latitude, after Mayaud's scaling."""
    a = abs(mlat)
    for top, k9 in ((30, 300), (45, 450), (55, 500), (59, 750), (62, 1000), (64, 1500), (66, 2000)):
        if a < top:
            return k9
    return 2500


def nearest_observatory(lat: float, lon: float, code: str | None = None) -> dict:
    if code:
        code = code.upper()
        if code not in OBSERVATORIES:
            raise ValueError(f"unknown observatory {code!r} (known: {', '.join(OBSERVATORIES)})")
        pick = code
    else:
        pick = min(OBSERVATORIES, key=lambda c: _km(lat, lon, *OBSERVATORIES[c][1:]))
    name, olat, olon = OBSERVATORIES[pick]
    mlat = dipole_latitude(olat, olon)
    return {
        "code": pick,
        "name": name,
        "lat": olat,
        "lon": olon,
        "distance_km": round(_km(lat, lon, olat, olon)),
        "geomagnetic_lat": round(mlat, 1),
        "k9_nt": k9_limit(mlat),
    }


def url_observatory(code: str, now: datetime, days: int = 2) -> str:
    start = (now - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    return (
        f"{GIN}?Request=GetData&format=iaga2002&observatoryIagaCode={code}"
        f"&samplesPerDay=minute&dataStartDate={start}&dataDuration={days}"
        "&publicationState=best-avail&orientation=XYZF&recordTermination=UNIX"
    )


def url_hp30(now: datetime, hours: int = 48) -> str:
    start = (now - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:00:00Z")
    end = (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:00:00Z")
    return f"{GFZ}?start={start}&end={end}&index=Hp30"


def parse_iaga2002(text: str) -> dict:
    """{"code", "times": [datetime], "<component>": [float | None]} from IAGA-2002 text."""
    cols: list[str] = []
    code = ""
    out: dict = {"times": []}
    for ln in text.splitlines():
        if not cols:
            s = ln.strip()
            if s.startswith("IAGA Code") or s.startswith("IAGA CODE"):
                code = s.split()[2] if len(s.split()) > 2 else ""
            if s.startswith("DATE") and "TIME" in s:
                cols = s.rstrip("|").split()
                for c in cols[3:]:
                    out[c[-1].upper()] = []
            continue
        parts = ln.split()
        if len(parts) < len(cols):
            continue
        try:
            t = datetime.fromisoformat(f"{parts[0]}T{parts[1]}").replace(tzinfo=UTC)
        except ValueError:
            continue
        out["times"].append(t)
        for c, v in zip(cols[3:], parts[3 : len(cols)], strict=False):
            try:
                x = float(v)
            except ValueError:
                x = None
            out[c[-1].upper()].append(None if x is None or x >= MISSING else x)
    out["code"] = code or (cols[3][:3] if len(cols) > 3 else "")
    return out


def k_from_range(range_nt: float, k9: float) -> int:
    limits = [x * k9 / 500 for x in K_LIMITS_500]
    k = 0
    for i, lim in enumerate(limits):
        if range_nt >= lim:
            k = i
    return k


def _detrended_range(ts: list[float], vs: list[float]) -> float:
    n = len(vs)
    mt, mv = sum(ts) / n, sum(vs) / n
    var = sum((t - mt) ** 2 for t in ts)
    slope = sum((t - mt) * (v - mv) for t, v in zip(ts, vs, strict=True)) / var if var else 0.0
    res = [v - (mv + slope * (t - mt)) for t, v in zip(ts, vs, strict=True)]
    return max(res) - min(res)


def observatory_summary(data: dict, obs: dict, now: datetime) -> dict:
    """H now, its deviation from the 2-day median, the fastest change in the last
    hour and a local K estimate for each 3-hour UTC block."""
    times = data.get("times") or []
    xs, ys = data.get("X") or [], data.get("Y") or []
    hs = data.get("H") or []
    rows = []
    for i, t in enumerate(times):
        x = xs[i] if i < len(xs) else None
        y = ys[i] if i < len(ys) else None
        if x is not None and y is not None:
            rows.append((t, x, y, math.hypot(x, y)))
        elif i < len(hs) and hs[i] is not None:
            rows.append((t, hs[i], 0.0, hs[i]))
    rows = [r for r in rows if r[0] <= now + timedelta(minutes=5)]
    out = dict(obs)
    if not rows:
        out["error"] = "no data in the observatory's reply (late or embargoed?)"
        return out
    hs_all = sorted(r[3] for r in rows)
    median = hs_all[len(hs_all) // 2]
    last = rows[-1]
    hour = [r for r in rows if last[0] - r[0] <= timedelta(hours=1)]
    rate = max(
        (
            abs(b[3] - a[3]) / max((b[0] - a[0]).total_seconds() / 60, 1)
            for a, b in itertools.pairwise(hour)
        ),
        default=None,
    )
    blocks = []
    start = rows[0][0].replace(hour=rows[0][0].hour // 3 * 3, minute=0, second=0, microsecond=0)
    while start <= last[0]:
        end = start + timedelta(hours=3)
        part = [r for r in rows if start <= r[0] < end]
        if len(part) >= 30:
            ts = [(r[0] - start).total_seconds() / 60 for r in part]
            rng = max(
                _detrended_range(ts, [r[1] for r in part]),
                _detrended_range(ts, [r[2] for r in part]),
            )
            blocks.append(
                {
                    "t": start.isoformat(),
                    "k": k_from_range(rng, obs["k9_nt"]),
                    "range_nt": rng,
                    "complete": len(part) >= 150 and end <= last[0] + timedelta(minutes=2),
                }
            )
        start = end
    out.update(
        {
            "time": last[0].isoformat(),
            "age_min": round((now - last[0]).total_seconds() / 60),
            "h_nt": last[3],
            "h_dev_nt": last[3] - median,
            "rate_nt_min": rate,
            "k_blocks": blocks[-16:],
            "k_now": blocks[-1]["k"] if blocks else None,
            "k_max_24h": max((b["k"] for b in blocks[-8:]), default=None),
            "h_series": [[r[0].isoformat(), round(r[3] - median, 1)] for r in rows[-24 * 60 :: 10]],
        }
    )
    return out


# ------------------------------------------------------------------ indices


def _records(data) -> list[dict]:
    """SWPC JSON as dicts: objects stay, header-row arrays become objects."""
    if isinstance(data, dict):
        data = data.get("data") or []
    if not isinstance(data, list) or not data:
        return []
    if isinstance(data[0], list):
        head = [str(h) for h in data[0]]
        return [dict(zip(head, row, strict=False)) for row in data[1:] if isinstance(row, list)]
    return [r for r in data if isinstance(r, dict)]


def _f(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) and abs(x) < 9e4 else None


def _when(v) -> datetime | None:
    if not v:
        return None
    s = str(v).replace(" ", "T").replace("Z", "")
    try:
        t = datetime.fromisoformat(s.split(".")[0])
    except ValueError:
        return None
    return t.replace(tzinfo=UTC) if t.tzinfo is None else t


def parse_dst(data, now: datetime) -> dict:
    pts = []
    for r in _records(data):
        t, v = _when(r.get("time_tag")), _f(r.get("dst"))
        if t and v is not None and t <= now + timedelta(hours=1):
            pts.append((t, v))
    pts.sort()
    if not pts:
        return {}
    day = [v for t, v in pts if now - t <= timedelta(hours=24)]
    v = pts[-1][1]
    level = (
        "intense storm"
        if v <= -100
        else "moderate storm"
        if v <= -50
        else "weak storm"
        if v <= -30
        else "quiet"
    )
    return {
        "dst": v,
        "time": pts[-1][0].isoformat(),
        "min_24h": min(day) if day else None,
        "level": level,
        "series": [[t.isoformat(), v] for t, v in pts if now - t <= timedelta(hours=72)],
    }


def parse_hp30(data, now: datetime) -> dict:
    if not isinstance(data, dict):
        return {}
    times, vals = data.get("datetime") or [], data.get("Hp30") or []
    pts = []
    for t, v in zip(times, vals, strict=False):
        tt, vv = _when(t), _f(v)
        if tt and vv is not None and vv >= 0:
            pts.append((tt, vv))
    pts.sort()
    if not pts:
        return {}
    day = [v for t, v in pts if now - t <= timedelta(hours=24)]
    return {
        "hp30": pts[-1][1],
        "time": pts[-1][0].isoformat(),
        "max_24h": max(day) if day else None,
        "series": [[t.isoformat(), v] for t, v in pts if now - t <= timedelta(hours=48)],
    }


def _active(rows: list[dict]) -> list[dict]:
    if any("active" in r for r in rows):
        return [r for r in rows if r.get("active") in (True, 1, "true", "True")]
    return rows


def parse_solar_wind(mag, plasma, now: datetime) -> dict:
    """Latest interplanetary field (Bt, Bz GSM) and wind (speed, density) at L1."""
    out: dict = {}
    m = []
    for r in _active(_records(mag)):
        t, bz, bt = _when(r.get("time_tag")), _f(r.get("bz_gsm")), _f(r.get("bt"))
        if t and bz is not None:
            m.append((t, bz, bt))
    m.sort()
    if m:
        last3 = [x for x in m if now - x[0] <= timedelta(hours=3)]
        south = [x for x in m if now - x[0] <= timedelta(hours=1)]
        out.update(
            bz=m[-1][1],
            bt=m[-1][2],
            mag_time=m[-1][0].isoformat(),
            bz_min_3h=min((x[1] for x in last3), default=None),
            bz_mean_1h=sum(x[1] for x in south) / len(south) if south else None,
            bz_series=[[x[0].isoformat(), x[1]] for x in m if now - x[0] <= timedelta(hours=6)][
                ::5
            ],
        )
    p = []
    for r in _active(_records(plasma)):
        t = _when(r.get("time_tag"))
        v = _f(r.get("proton_speed", r.get("speed")))
        n = _f(r.get("proton_density", r.get("density")))
        if t and v is not None:
            p.append((t, v, n))
    p.sort()
    if p:
        out.update(
            speed=p[-1][1],
            density=p[-1][2],
            plasma_time=p[-1][0].isoformat(),
            speed_max_3h=max((x[1] for x in p if now - x[0] <= timedelta(hours=3)), default=None),
        )
    if out:
        out["outlook"] = solar_wind_outlook(out)
    return out


def solar_wind_outlook(sw: dict) -> str:
    bz = sw.get("bz_mean_1h")
    if bz is None:
        bz = sw.get("bz")
    v = sw.get("speed") or 400.0
    if bz is None:
        return "no magnetic field data"
    if bz <= -10 and v >= 500:
        return "strong southward Bz and fast wind: storm conditions likely within an hour or two"
    if bz <= -10 or (bz <= -5 and v >= 600):
        return "southward Bz: geomagnetic activity likely to rise (aurora, noisy HF)"
    if bz <= -5:
        return "Bz moderately south: unsettled to active possible"
    if v >= 600:
        return "fast wind but Bz north: mostly unsettled"
    return "quiet: Bz north or weak, normal wind"
