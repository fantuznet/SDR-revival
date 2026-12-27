"""3D reception map as a file for Google Earth and other globes (KML).

The covered space as a shape in the air, every received point at its true
height and in the colour of its path, and the lines behind which the terrain
hides aircraft. Heights are metres above the sea, as in the panel; the globe
brings its own terrain and the curve of the Earth.

The file holds the exact position of the antenna. It is made only when the
user asks for it.

Pure Python, no I/O.
"""

from __future__ import annotations

import math
import time
from typing import Any
from xml.sax.saxutils import escape

from . import coverage
from .reach3d import LABELS

# Colours as in the panel, written the KML way: alpha, blue, green, red.
PATHS = {
    "direct": ("Direct line of sight", "ffd6782a"),
    "edge": ("Over an edge (bent)", "ff0082d9"),
    "beyond": ("Beyond the terrain", "ff7a28c4"),
    "unknown": ("Height unknown", "ff94857d"),
}
LIMITS = {
    "even": ("As far as an even antenna", "d6782a"),
    "blocked": ("Blocked near the antenna", "1b32c4"),
    "terrain": ("Limited by the terrain", "94847b"),
    "quiet": ("Too little traffic to judge", "d1c8c3"),
}
ICON = "http://maps.google.com/mapfiles/kml/shapes/shaded_dot.png"
SEGMENTS = 5  # of the arc of one direction
# How often aircraft are heard (reachmiss.py), from the outer to the inner surface.
SHARES = {
    "half": ("Heard half of the time", "60d6782a"),
    "most": ("Heard 9 times of 10", "804a1a0a"),
}


def _style(name: str, body: str) -> str:
    return f'<Style id="{name}">{body}</Style>'


def _ring(points: list[tuple[float, float, float]]) -> str:
    text = " ".join(f"{lon:.5f},{lat:.5f},{alt:.0f}" for lat, lon, alt in [*points, points[0]])
    return (
        "<Polygon><altitudeMode>absolute</altitudeMode><outerBoundaryIs><LinearRing>"
        f"<coordinates>{text}</coordinates></LinearRing></outerBoundaryIs></Polygon>"
    )


def _wedge(home: tuple[float, float], base: float, sector: dict, top: float) -> str | None:
    """The space covered in one direction: its floor, which is the lowest line
    of sight over the skyline, and its far end up to the height of the traffic."""
    km = sector["reach_km"]
    if not km:
        return None
    a, b = sector["from_deg"], sector["to_deg"]
    rise = km * 1000 * math.tan(math.radians(sector["skyline_deg"]))
    low = max(0.0, min(top, base + rise + (km * 1000) ** 2 / (2 * coverage.KR_M)))
    arc = [
        coverage.destination(*home, (a + (b - a) * i / SEGMENTS) % 360, km)
        for i in range(SEGMENTS + 1)
    ]
    floor = [(*home, base), *((*p, low) for p in arc)]
    end = [*((*p, low) for p in arc), *((*p, top) for p in reversed(arc))]
    return f"<MultiGeometry>{_ring(floor)}{_ring(end)}</MultiGeometry>"


def _surface(home: tuple[float, float], shape: dict, heights: list[int]) -> str | None:
    """The surface up to which aircraft are heard so often, from slice to slice."""
    n = len(shape["outer"][0])

    def at(j: int, i: int) -> tuple[float, float, float]:
        km = shape["outer"][j][i % n]
        return (*coverage.destination(*home, (i + 0.5) * 360 / n % 360, km), heights[j])

    sides = [
        _ring([at(j, i), at(j + 1, i), at(j + 1, i + 1), at(j, i + 1)])
        for j in range(len(heights) - 1)
        for i in range(n)
        if any(shape["outer"][k][m % n] for k in (j, j + 1) for m in (i, i + 1))
    ]
    return f"<MultiGeometry>{''.join(sides)}</MultiGeometry>" if sides else None


def _point(row: dict, kind: str, device: str, path: str) -> str:
    about = (
        f"{LABELS[kind]} on {device}, {row['km']:.0f} km toward {row['azimuth']:.0f}°, "
        f"{row['alt_m']:,.0f} m above the sea, {row['n']} receptions"
    )
    if row["against_db"] is not None:
        about += f", {row['against_db']:+.0f} dB against the usual level"
    return (
        f"<Placemark><styleUrl>#{path}</styleUrl><description>{escape(about)}</description>"
        "<Point><altitudeMode>absolute</altitudeMode><coordinates>"
        f"{row['lon']:.5f},{row['lat']:.5f},{max(0, row['alt_m']):.0f}"
        "</coordinates></Point></Placemark>"
    )


def _folder(name: str, items: list[str], shown: bool = True) -> str:
    if not items:
        return ""
    hidden = "" if shown else "<visibility>0</visibility>"
    return f"<Folder><name>{escape(name)}</name>{hidden}{''.join(items)}</Folder>"


def document(got: dict[str, Any], limits: list[dict], shapes: dict | None = None,
             heights: list[int] | None = None) -> str:  # fmt: skip
    """The KML text of one answer of reception.Reception.answer(). limits:
    [{"alt_m", "polygon"}, ...] as on the traffic map. shapes and heights: how
    often aircraft are heard, from Reception.space()."""
    home = (got["home"]["lat"], got["home"]["lon"])
    base = got["ground_m"] + (got.get("antenna_m") or 0.0)
    points, judged = got["points"], got["judged"]
    folders: dict[str, list[str]] = {p: [] for p in PATHS}
    highest = base
    for values in points["rows"]:
        row = dict(zip(points["fields"], values, strict=True))
        path = points["paths"][row["path"]]
        folders[path].append(
            _point(row, points["kinds"][row["kind"]], points["devices"][row["device"]], path)
        )
        highest = max(highest, row["alt_m"])
    top = max(base + 100, (judged or {}).get("ceiling_m") or highest)
    space = []
    for s in got["sectors"]:
        shape = _wedge(home, base, s, top)
        if shape:
            space.append(
                f"<Placemark><name>{s['from_deg']}-{s['to_deg']}° "
                f"{coverage.compass((s['from_deg'] + s['to_deg']) / 2 % 360)}: "
                f"{s['reach_km']:.0f} km</name><description>{LIMITS[s['limit']][0]}</description>"
                f"<styleUrl>#space-{s['limit']}</styleUrl>{shape}</Placemark>"
            )
    lines = [
        f"<Placemark><name>Aircraft at {r['alt_m']:,} m</name><styleUrl>#hidden</styleUrl>"
        "<LineString><altitudeMode>absolute</altitudeMode><coordinates>"
        + " ".join(f"{lon:.5f},{lat:.5f},{r['alt_m']}" for lat, lon in r["polygon"])
        + "</coordinates></LineString></Placemark>"
        for r in limits
    ]
    styles = [
        _style(
            p,
            f"<IconStyle><color>{colour}</color><scale>0.4</scale><Icon><href>{ICON}</href>"
            "</Icon></IconStyle><LabelStyle><scale>0</scale></LabelStyle>",
        )
        for p, (_, colour) in PATHS.items()
    ]
    styles += [
        _style(
            f"space-{limit}",
            f"<LineStyle><color>c0{colour}</color></LineStyle>"
            f"<PolyStyle><color>50{colour}</color></PolyStyle>",
        )
        for limit, (_, colour) in LIMITS.items()
    ]
    often = {k: _surface(home, shapes[k], heights or []) for k in SHARES} if shapes else {}
    styles += [
        _style(
            k, f"<LineStyle><color>{c}</color></LineStyle><PolyStyle><color>{c}</color></PolyStyle>"
        )
        for k, (_, c) in SHARES.items()
    ]
    styles.append(
        _style("hidden", "<LineStyle><color>ff95517a</color><width>2</width></LineStyle>")
    )
    days = f"the last {got['days']} days" if got["days"] else "everything kept"
    about = (
        f"Receptions of {days}, made {time.strftime('%Y-%m-%d %H:%M', time.localtime(got['now']))}"
        f"{'. Demo: made-up receptions in a made-up landscape' if got['demo'] else ''}."
    )
    body = [
        f"<Placemark><name>Antenna</name><description>{base:.0f} m above the sea</description>"
        f"<Point><altitudeMode>absolute</altitudeMode><coordinates>{home[1]:.6f},{home[0]:.6f},"
        f"{base:.0f}</coordinates></Point></Placemark>",
        _folder("Covered space", space),
        *(
            _folder(
                SHARES[k][0], [f"<Placemark><styleUrl>#{k}</styleUrl>{shape}</Placemark>"], False
            )
            for k, shape in often.items()
            if shape
        ),
        *(_folder(PATHS[p][0], rows, p != "unknown") for p, rows in folders.items()),
        _folder("Behind the terrain beyond this line", lines, False),
    ]
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
        f"<name>sdrbox reception map</name><description>{escape(about)}</description>"
        f"{''.join(styles)}{''.join(body)}</Document></kml>\n"
    )
