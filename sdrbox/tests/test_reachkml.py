"""The 3D reception map as a file for Google Earth (reachkml.py)."""

import time
import xml.etree.ElementTree as ET

import pytest

from sdrbox import coverage, reachkml

NS = {"k": "http://www.opengis.net/kml/2.2"}
FIELDS = ["lat", "lon", "alt_m", "km", "azimuth", "n", "kind", "device", "path", "against_db"]


def answer(**more):
    sector = {"from_deg": 0, "to_deg": 10, "reach_km": 100.0, "skyline_deg": 1.0, "limit": "even"}
    return {
        "home": {"lat": 46.5, "lon": 7.0},
        "ground_m": 500.0,
        "antenna_m": 10.0,
        "judged": {"ceiling_m": 11_000},
        "days": 30,
        "now": time.time(),
        "demo": False,
        "sectors": [
            sector,
            sector | {"from_deg": 350, "to_deg": 360, "limit": "blocked"},
            sector | {"from_deg": 10, "to_deg": 20, "reach_km": None, "limit": "quiet"},
        ],
        "points": {
            "fields": FIELDS,
            "kinds": ["adsb"],
            "devices": ["roof <1> & co"],
            "paths": ["direct", "edge", "beyond", "unknown"],
            "rows": [
                [46.9, 7.3, 9000.0, 50.0, 27.0, 12, 0, 0, 0, None],
                [46.4, 6.8, -20.0, 19.0, 234.0, 1, 0, 0, 2, 11.6],
            ],
        },
    } | more


def read(got, limits=()):
    root = ET.fromstring(reachkml.document(got, list(limits)))
    return root, {f.find("k:name", NS).text: f for f in root.iterfind(".//k:Folder", NS)}


def test_points_space_and_limits_are_in_folders():
    ring = coverage.polygon((46.5, 7.0), [150.0] * 180, 2)
    root, folders = read(answer(), [{"alt_m": 3000, "polygon": ring}])
    assert list(folders) == [
        "Covered space", "Direct line of sight", "Beyond the terrain",
        "Behind the terrain beyond this line",
    ]  # fmt: skip
    spaces = [
        p.find("k:name", NS).text for p in folders["Covered space"].iterfind("k:Placemark", NS)
    ]
    assert spaces == ["0-10° N: 100 km", "350-360° N: 100 km"]
    assert folders["Behind the terrain beyond this line"].find("k:visibility", NS).text == "0"
    about = folders["Beyond the terrain"].find(".//k:description", NS).text
    assert "roof <1> & co, 19 km toward 234°" in about and "+12 dB against" in about
    # Every style that is used exists.
    known = {s.get("id") for s in root.iterfind(".//k:Style", NS)}
    assert {u.text.lstrip("#") for u in root.iterfind(".//k:styleUrl", NS)} <= known


def test_the_covered_space_is_closed_and_above_the_sea():
    _, folders = read(answer())
    for ring in folders["Covered space"].iterfind(".//k:coordinates", NS):
        at = [tuple(map(float, p.split(","))) for p in ring.text.split()]
        assert at[0] == at[-1] and len(at) >= 4 and all(510 <= p[2] <= 11_000 for p in at)
    # 1 degree over 100 km, plus the curve of the Earth: 510 + 1746 + 589 m.
    floor = folders["Covered space"].find(".//k:coordinates", NS).text.split()
    assert float(floor[1].split(",")[2]) == pytest.approx(2845, abs=5)
    low = folders["Beyond the terrain"].find(".//k:coordinates", NS).text
    assert low == "6.80000,46.40000,0"  # not under the sea


def test_a_demo_says_so_and_nothing_judged_still_works():
    root, _ = read(answer(demo=True, judged=None, days=0))
    about = root.find(".//k:description", NS).text
    assert "everything kept" in about and "made-up" in about
