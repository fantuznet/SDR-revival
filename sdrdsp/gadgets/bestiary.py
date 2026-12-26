"""Sensor bestiary: every kind of device rtl_433 heard, as a collection.

A species is an rtl_433 model ("Acurite-Tower", "Schrader-EG53MA4", ...).
Each one gets a class (weather, tyre, doorbell and buttons, meters,
security, other), a rarity from how often it was heard, and how many
different individuals were seen. Individuals are counted by a salted hash
of (model, id, channel): the list never shows a device ID, so it can be
shared without telling anyone which tyre or doorbell is whose.

Achievements make it a game. Input: rtl_433 JSON lines (`-F json`), or
sdrbox's message store (kind "ism").
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
import time
from collections.abc import Iterable
from pathlib import Path

CLASSES = [  # (class, words in the model name, fields that give it away)
    (
        "tyre",
        (
            "tpms",
            "schrader",
            "toyota",
            "citroen",
            "renault",
            "pmv",
            "jansite",
            "elantra",
            "abarth",
        ),
        ("pressure_kPa", "pressure_PSI"),
    ),
    (
        "doorbell",
        ("doorbell", "bell", "chime", "button", "remote", "switch", "keyfob", "key", "smart-plug"),
        ("button", "cmd"),
    ),
    (
        "meter",
        ("meter", "ert", "scm", "idm", "energy", "power", "gas", "water"),
        ("consumption_data", "power_W", "energy_kWh"),
    ),
    (
        "security",
        ("door", "window", "smoke", "motion", "pir", "alarm", "security", "contact", "leak"),
        ("alarm", "tamper", "opened"),
    ),
    (
        "weather",
        (
            "weather",
            "temp",
            "thermo",
            "hygro",
            "rain",
            "wind",
            "tower",
            "pool",
            "lacrosse",
            "oregon",
            "nexus",
            "bresser",
        ),
        ("temperature_C", "temperature_F", "humidity", "rain_mm", "wind_avg_km_h"),
    ),
]
ICONS = {"weather": "☂", "tyre": "◎", "doorbell": "♪", "meter": "▤", "security": "⚑", "other": "?"}


def species_class(model: str, msg: dict | None = None) -> str:
    low = model.lower()
    if msg and str(msg.get("type")).upper() == "TPMS":  # rtl_433 says it of every tyre sensor
        return "tyre"
    for name, words, _ in CLASSES:
        if any(w in low for w in words):
            return name
    for name, _, keys in CLASSES:
        if msg and any(k in msg for k in keys):
            return name
    return "other"


def rarity(count: int, days: float) -> str:
    per_day = count / max(days, 1 / 24)
    if count == 1:
        return "shiny"  # heard once: one lucky catch
    if per_day < 2:
        return "rare"
    if per_day < 50:
        return "uncommon"
    return "common"


def _individual(msg: dict, salt: str) -> str:
    ident = (
        f"{msg.get('model')}|{msg.get('id', '')}|{msg.get('channel', '')}|{msg.get('subtype', '')}"
    )
    return hashlib.sha256((salt + ident).encode()).hexdigest()[:12]


def _ts(msg: dict) -> float | None:
    t = msg.get("time")
    if isinstance(t, (int, float)):
        return float(t)
    if isinstance(t, str):
        from datetime import datetime

        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
            try:
                return datetime.strptime(t[:26], fmt).timestamp()
            except ValueError:
                continue
    return None


def build(messages: Iterable[dict], salt: str = "sdrbox", now: float | None = None) -> dict:
    now = now or time.time()
    sp: dict[str, dict] = {}
    first = last = None
    freqs = set()
    hours = set()
    for m in messages:
        model = m.get("model")
        if not model:
            continue
        t = _ts(m) or now
        first = t if first is None else min(first, t)
        last = t if last is None else max(last, t)
        if "freq" in m:
            with contextlib.suppress(TypeError, ValueError):
                freqs.add(round(float(m["freq"])))
        hours.add(time.localtime(t).tm_hour)
        s = sp.setdefault(
            model,
            {
                "model": model,
                "class": species_class(model, m),
                "count": 0,
                "individuals": set(),
                "first": t,
                "last": t,
            },
        )
        s["count"] += 1
        s["individuals"].add(_individual(m, salt))
        s["first"], s["last"] = min(s["first"], t), max(s["last"], t)
    days = ((last - first) / 86400) if first is not None else 0.0
    table = []
    for s in sp.values():
        table.append(
            {**s, "individuals": len(s["individuals"]), "rarity": rarity(s["count"], days)}
        )
    table.sort(key=lambda s: (s["class"], -s["count"]))
    return {
        "species": len(table),
        "messages": sum(s["count"] for s in table),
        "days": round(days, 2),
        "table": table,
        "achievements": achievements(table, freqs, hours),
    }


def achievements(table: list[dict], freqs: set, hours: set) -> list[dict]:
    by_class: dict[str, int] = {}
    for s in table:
        by_class[s["class"]] = by_class.get(s["class"], 0) + 1
    n = len(table)
    bands = {f // 100 for f in freqs if f > 100}  # MHz-ish buckets from rtl_433's MHz floats
    rules = [
        ("First catch", "hear any device", n >= 1),
        ("Collector", "10 different species", n >= 10),
        ("Naturalist", "25 different species", n >= 25),
        ("Weather watcher", "3 kinds of weather station", by_class.get("weather", 0) >= 3),
        ("Tyre whisperer", "a tyre pressure sensor", by_class.get("tyre", 0) >= 1),
        ("Ding dong", "a doorbell or remote button", by_class.get("doorbell", 0) >= 1),
        ("Meter reader", "a utility meter", by_class.get("meter", 0) >= 1),
        ("Shiny hunter", "a species heard only once", any(s["rarity"] == "shiny" for s in table)),
        ("Crowd", "one species with 10+ individuals", any(s["individuals"] >= 10 for s in table)),
        ("Night owl", "a catch between 01:00 and 05:00", bool(hours & {1, 2, 3, 4})),
        ("Two bands", "catches on two ISM bands", len(bands) >= 2),
    ]
    return [{"name": a, "how": h, "done": bool(ok)} for a, h, ok in rules]


def read_jsonl(lines: Iterable[str]) -> list[dict]:
    out = []
    for ln in lines:
        ln = ln.strip()
        if not ln.startswith("{"):
            continue
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


def from_store(db: Path, days: float = 30.0) -> list[dict]:
    """rtl_433 messages from sdrbox's message store (read-only)."""
    since = time.time() - days * 86400
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "SELECT ts, data FROM messages WHERE kind = 'ism' AND ts >= ?", (since,)
        ).fetchall()
    finally:
        con.close()
    out = []
    for ts, data in rows:
        try:
            m = json.loads(data)
        except ValueError:
            continue
        if isinstance(m, dict):
            m.setdefault("time", ts)
            if not isinstance(m["time"], (int, float)):
                m["time"] = ts
            out.append(m)
    return out


def render(res: dict) -> list[str]:
    lines = [
        f"Bestiary: {res['species']} species, {res['messages']} catches over {res['days']:g} days",
        "",
    ]
    lines.append(f"  {'':2}{'species':32} {'class':9} {'seen':>6} {'indiv':>5}  rarity")
    for s in res["table"]:
        lines.append(
            f"  {ICONS[s['class']]:2}{s['model'][:32]:32} {s['class']:9} {s['count']:>6} "
            f"{s['individuals']:>5}  {s['rarity']}"
        )
    lines += ["", "Achievements:"]
    for a in res["achievements"]:
        lines.append(f"  [{'x' if a['done'] else ' '}] {a['name']:16} {a['how']}")
    return lines
