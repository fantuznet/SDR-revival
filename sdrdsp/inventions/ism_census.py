"""ISM census: who transmits on 315/433/868/915 MHz around the house, and roughly where.

rtl_433 already decodes ~250 kinds of weather stations, door bells, tyre
pressure sensors (TPMS), energy meters, smoke detectors and remotes, all
sending unencrypted, broadcast telemetry. This turns its JSON output into a
census: devices by band and category, how often each talks, how loud it is
(a rough distance) and, with two or more receivers (Pi nodes), a rough
position by RSSI-weighted centroid. For metre-level fixes use the GPSDO
TDOA chain (`sdrdsp tdoa`) on the same bursts.

Privacy: identifiers are hashed with a salt that changes every day, and
only aggregates are kept: a census, not a tracker. Tyre IDs belong to cars
passing by, so they only add to a traffic count.

The band depends on the country: 868 MHz in Europe, 915 MHz in the Americas,
others in Asia and the Pacific (`sdrdsp invent show ism-census`).

    rtl_433 -f 433.92M -f 868.3M -H 30 -M level -M time:unix -F json > ism.jsonl
"""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict
from datetime import UTC, datetime

import numpy as np

from ._common import offset_latlon, rng

META = {
    "name": "ism-census",
    "title": "ISM census of 315/433/868 MHz transmitters",
    "hardware": "One RTL stick per band (433 and 868), rtl_433; Pi nodes or the GPSDO for location",
    "input": "rtl_433 -F json lines (-M level for RSSI; add a 'node' field per receiver)",
    "inventiveness": 3,
    "usefulness": 5,
    "difficulty": 2,
    "summary": "Count weather stations, door bells, tyre sensors and meters by band and type; place them roughly",
    "references": [
        ("rtl_433", "https://github.com/merbanan/rtl_433"),
    ],
}

BANDS = [
    ("315", 300e6, 320e6),
    ("433", 433.0e6, 435.0e6),
    ("868", 863e6, 870e6),
    ("915", 902e6, 930e6),  # the Americas, Australia, and Asia's 916-930 MHz
]

CATEGORIES = [
    ("tpms", ("tpms", "tyre", "tire", "schrader", "toyota", "renault", "citroen", "ford")),
    ("weather", ("acurite", "oregon", "lacrosse", "bresser", "nexus", "tfa", "infactory",
                 "fineoffset", "fine-offset", "wh", "ambient", "hideki", "rubicson", "thermo", "ws")),
    ("security", ("smoke", "door", "window", "pir", "motion", "alarm", "contact", "secplus")),
    ("energy", ("efergy", "currentcost", "energy", "meter", "ert", "idm", "wmbus")),
    ("doorbell-remote", ("doorbell", "bell", "remote", "button", "switch", "keyfob", "somfy", "nice", "came")),
]  # fmt: skip


def category(rec: dict) -> str:
    text = f"{rec.get('model', '')} {rec.get('type', '')}".lower()
    for name, keys in CATEGORIES:
        if any(k in text for k in keys):
            return name
    return "other"


def band(rec: dict, default: str = "433") -> str:
    f = rec.get("freq") or rec.get("freq1")
    if f is None:
        return default
    hz = float(f) * (1e6 if float(f) < 10_000 else 1)
    for name, lo, hi in BANDS:
        if lo <= hz <= hi:
            return name
    return "other"


def device_key(rec: dict, salt: str) -> str:
    raw = f"{rec.get('model')}|{rec.get('id')}|{rec.get('channel')}|{salt}"
    return hashlib.sha256(raw.encode()).hexdigest()[:12]


def _day_salt(t: float, secret: str) -> str:
    return secret + datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%d")


def distance_m(rssi_db: float, ref_db: float = -10.0, exponent: float = 2.8) -> float:
    """Very rough distance from rtl_433's RSSI (dBFS) with a log-distance model."""
    return 10 ** ((ref_db - rssi_db) / (10 * exponent))


def census(records: list[dict], nodes: dict | None = None, secret: str = "sdrbox") -> dict:
    """Aggregate rtl_433 records; `nodes` maps node name to (lat, lon) for placement."""
    devs: dict[str, dict] = {}
    for rec in records:
        # rtl_433 prints flat objects: anything nested or unreadable is a damaged line.
        rec = {k: v for k, v in rec.items() if v is None or isinstance(v, str | int | float)}
        try:
            t = float(rec.get("time", 0) or 0)
            key = device_key(rec, _day_salt(t, secret))
            rssi = float(rec["rssi"]) if rec.get("rssi") is not None else None
            band(rec)
        except (ValueError, TypeError, OverflowError, OSError):
            continue
        d = devs.setdefault(
            key,
            {
                "model": rec.get("model", "?"),
                "category": category(rec),
                "band": band(rec),
                "count": 0,
                "first": t,
                "last": t,
                "rssi": defaultdict(list),
            },
        )
        d["count"] += 1
        d["first"], d["last"] = min(d["first"], t), max(d["last"], t)
        if rssi is not None and -200 < rssi < 100:  # dB; anything else is a damaged line
            d["rssi"][rec.get("node", "local")].append(rssi)
    by_band: dict[str, int] = defaultdict(int)
    by_cat: dict[str, int] = defaultdict(int)
    table = []
    for key, d in devs.items():
        by_band[d["band"]] += 1
        by_cat[d["category"]] += 1
        span_h = max((d["last"] - d["first"]) / 3600, 1 / 60)
        level = {n: float(np.median(v)) for n, v in d["rssi"].items()}
        row = {
            "device": key,
            "model": d["model"],
            "category": d["category"],
            "band": d["band"],
            "messages": d["count"],
            "per_hour": d["count"] / span_h if d["count"] > 1 else None,
            "rssi_db": level,
        }
        if level:
            row["rough_distance_m"] = distance_m(max(level.values()))
        if nodes and len([n for n in level if n in nodes]) >= 2:
            row["position"] = centroid(level, nodes)
        table.append(row)
    table.sort(key=lambda r: (r["band"], r["category"], -r["messages"]))
    return {
        "devices": len(devs),
        "by_band": dict(by_band),
        "by_category": dict(by_cat),
        "tyre_sensors_seen": by_cat.get("tpms", 0),
        "cars_estimate": by_cat.get("tpms", 0) // 4,
        "table": table,
    }


def centroid(level: dict[str, float], nodes: dict) -> dict:
    """RSSI-weighted centroid: weights grow with linear received power."""
    pts = [(nodes[n], 10 ** (v / 10)) for n, v in level.items() if n in nodes]
    w = sum(p for _, p in pts)
    lat = sum(ll[0] * p for ll, p in pts) / w
    lon = sum(ll[1] * p for ll, p in pts) / w
    return {"lat": lat, "lon": lon, "method": "rssi-centroid (tens to hundreds of m)"}


HOME = (46.5, 7.0)  # an arbitrary point, not anyone's address


def simulate(seed=1, hours=1.0):
    r = rng(seed)
    nodes = {
        "box": HOME,
        "pi-north": offset_latlon(*HOME, 0, 300),
        "pi-east": offset_latlon(*HOME, 300, 0),
    }
    kinds = [
        ("Bresser-6in1", "433.92", 12),
        ("Nexus-TH", "433.92", 50),
        ("LaCrosse-TX141THBv2", "433.92", 50),
        ("Smoke-GS558", "433.92", 1),
        ("Honeywell-Door", "868.3", 4),
        ("Efergy-e2CT", "433.92", 600),
        ("Somfy-RTS", "433.42", 2),
        ("Fineoffset-WH51", "868.3", 51),
        ("ERT-SCM", "915.0", 0),  # US meter: should not be here
    ]
    recs, truth = [], {}
    t0 = 1_765_670_400.0  # 2025-12-14 00:00 UTC
    for i, (model, f, per_h) in enumerate(kinds):
        e, nn = r.uniform(-250, 550), r.uniform(-250, 550)
        pos = offset_latlon(*HOME, e, nn)
        truth[model] = pos
        n = max(1, int(per_h * hours))
        for t in np.sort(r.uniform(0, hours * 3600, n)):
            for node, ll in nodes.items():
                dx = (pos[1] - ll[1]) * 111_320 * math.cos(math.radians(ll[0]))
                dy = (pos[0] - ll[0]) * 111_320
                dist = max(math.hypot(dx, dy), 5)
                rssi = -10 - 28 * math.log10(dist) + r.normal(0, 2)
                if rssi > -95:
                    recs.append(
                        {"time": t0 + t, "model": model, "id": 100 + i, "freq": float(f),
                         "rssi": round(rssi, 1), "node": node}
                    )  # fmt: skip
    for k in range(25):  # cars passing: four tyres each, once
        t = r.uniform(0, hours * 3600)
        for wheel in range(4):
            recs.append(
                {"time": t0 + t, "model": "Schrader-EG53MA4", "type": "TPMS",
                 "id": f"{k:04x}{wheel}", "freq": 433.92, "rssi": -60.0, "node": "box"}
            )  # fmt: skip
    recs.sort(key=lambda x: x["time"])
    return recs, nodes, truth


def demo(seed: int = 1) -> dict:
    recs, nodes, truth = simulate(seed)
    res = census(recs, nodes)
    errs = []
    for row in res["table"]:
        if "position" in row and row["model"] in truth:
            lat, lon = truth[row["model"]]
            p = row["position"]
            errs.append(math.hypot((p["lat"] - lat) * 111_320, (p["lon"] - lon) * 77_000))
    res["table"] = res["table"][:6]
    res["median_position_error_m"] = float(np.median(errs)) if errs else None
    res["ok"] = bool(
        res["tyre_sensors_seen"] == 100
        and res["by_band"].get("915") == 1
        and res["by_category"].get("weather", 0) >= 3
        and errs
        and np.median(errs) < 400
    )
    return res


def run(path: str, opts: dict) -> dict:
    from ._common import read_jsonl

    nodes = None
    if opts.get("nodes"):  # name=lat:lon;name=lat:lon
        nodes = {}
        for part in str(opts["nodes"]).split(";"):
            name, _, ll = part.partition("=")
            lat, lon = ll.split(":")
            nodes[name.strip()] = (float(lat), float(lon))
    return census(read_jsonl(path), nodes, str(opts.get("secret", "sdrbox")))
