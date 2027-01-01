"""Tracks: follow each emitter over time, across radios and decoders.

Every decode names its sender (aircraft hex, MMSI, callsign, pager address,
sensor id: store.classify). A *track* gathers one sender's decodes: when it
was first and last heard, how often, by which stations (radios), how strong
it was on each, and where it was when it said so. On top of the tracks this
module finds *links*, things that belong together:

    same flight     an ADS-B aircraft and the ACARS messages of that flight
                    (by flight number, tail or ICAO hex)
    same operator   APRS stations that share a callsign base (HB9XYZ-7, -9)
    several radios  one sender heard by two or more stations, with the level
                    on each: which antenna hears it best
    burst decoded   a signal-hunter catch that a decoder understood at the
                    same moment on the same frequency
    together        senders that keep showing up within seconds of each
                    other (a weather station's two sensors, a pager's group
                    call). Tyre-pressure sensors are left out: grouping them
                    would follow other people's cars.

The live Decoded feed gets the same view per message (manager.annotators):
what it is, the signal level, the station's radio and frequency, the n-th
time it is heard, and which other stations heard it in the last minutes.

    GET /api/tracks?window=6h&kind=&q=&limit=200
    GET /api/tracks/one?kind=adsb&ident=4b1805&window=24h
    GET /api/tracks/find, /api/tracks/history       the whole log (senderhistory.py)

Everything is read from the message store; nothing is sent anywhere.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
from collections import OrderedDict, defaultdict, deque
from pathlib import Path
from typing import Any

from . import access, boxconf, positions
from .fileio import FileBoundaryError, read_tail_lines
from .store import KINDS, NO_CALLS, classify

MAX_WINDOW = 7 * 86400
MAX_ROWS = 200_000
LIVE_TRACKS = 5000  # senders kept in memory for the live feed
RECENT_S = 300.0  # "also heard by" in the feed looks this far back
TOGETHER_S = 2.0  # decodes this close in time count as "together"
TOGETHER_MIN = 3  # ... this many times
CATCH_MATCH_S = 1.5  # hunter catch <-> decode
CATCH_MATCH_HZ = 300e3
TPMS_WORDS = ("tpms", "tyre", "tire")
MAX_CATCHES = 500
HUNT_LOG_TAIL_BYTES = 2 * 1024 * 1024
HUNT_LOG_LINE_BYTES = 64 * 1024

# (key in the decoder's JSON, unit) best first. readsb/dump1090 "rssi" is
# dBFS, rtl_433 -M level gives rssi/snr/noise in dB, acarsdec "level" dB,
# AIS-catcher "signalpower" dB, Dire Wolf an audio level on its own scale
# (about 50 is ideal; comparable between packets of one receiver, not in dB),
# sdrdsp's POCSAG bursts "level_db" and live channel snapshots "channel_dbfs".
LEVEL_KEYS = (
    ("rssi", "dBFS"),
    ("signalpower", "dB"),
    ("level", "dB"),
    ("signal_db", "dB"),
    ("power_db", "dB"),
    ("level_db", "dBFS"),
    ("channel_dbfs", "dBFS (channel)"),
    ("audio_level", "audio"),
)
SNR_KEYS = ("snr", "snr_db")


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return x if math.isfinite(x) else None


def level_of(data: dict) -> dict | None:
    """The decoder's reading or live channel snapshot, if available."""
    out: dict[str, Any] = {}
    for key, unit in LEVEL_KEYS:
        x = _num(data.get(key))
        if x is not None:
            out.update(value=round(x, 1), unit=unit)
            break
    for key in SNR_KEYS:
        x = _num(data.get(key))
        if x is not None:
            out["snr"] = round(x, 1)
            break
    return out or None


def freq_of(data: dict) -> float | None:
    """Frequency (Hz) a decode says it came in on: rtl_433 and acarsdec give MHz."""
    for key in ("freq", "freq1", "frequency"):
        x = _num(data.get(key))
        if x is None or x <= 0:
            continue
        return x * 1e6 if x < 1e5 else x
    return None


def is_tpms(kind: str, label: str | None, data: dict) -> bool:
    if kind != "ism":
        return False
    text = f"{label or ''} {data.get('type', '')}".lower()
    return any(w in text for w in TPMS_WORDS)


def _fmt(v: Any, unit: str = "", nd: int = 0) -> str | None:
    x = _num(v)
    if x is None:
        return None
    return f"{x:.{nd}f}{unit}"


def facts(kind: str, data: dict) -> list[list[str]]:
    """A few labelled facts worth showing for a decode, per kind ([label, value])."""
    out: list[list[str]] = []

    def add(label: str, value: Any) -> None:
        if value is None or value == "":
            return
        out.append([label, str(value).strip()])

    if kind == "adsb":
        add("flight", (data.get("flight") or "").strip())
        alt = data.get("alt_baro", data.get("altitude"))
        add("alt", _fmt(data.get("alt_geom") if alt is None else alt, " ft"))
        add("speed", _fmt(data.get("gs", data.get("speed")), " kt"))
        add("track", _fmt(data.get("track"), "°"))
        add("squawk", data.get("squawk"))
        add("category", data.get("category"))
    elif kind == "ais":
        add("name", data.get("shipname") or data.get("name"))
        add("speed", _fmt(data.get("speed"), " kn", 1))
        add("course", _fmt(data.get("course"), "°"))
        add("status", data.get("status_text") or data.get("status"))
        add("msg type", data.get("type"))
        add("channel", data.get("channel"))
    elif kind == "aprs":
        add("to", data.get("dst") or data.get("to"))
        path = data.get("path") or ""
        add("path", ",".join(map(str, path)) if isinstance(path, list) else str(path).lstrip(","))
        add("comment", data.get("comment"))
    elif kind == "pager":
        add("protocol", data.get("protocol"))
        add("function", data.get("function"))
        add("text", data.get("message"))
    elif kind == "ism":
        add("model", data.get("model"))
        add("channel", data.get("channel"))
        add("temp", _fmt(data.get("temperature_C"), " °C", 1))
        add("humidity", _fmt(data.get("humidity"), " %"))
        add("battery", "ok" if data.get("battery_ok") in (1, True) else data.get("battery_ok"))
        add("pressure", _fmt(data.get("pressure_kPa"), " kPa"))
    elif kind == "acars":
        add("flight", data.get("flight"))
        add("tail", (data.get("tail") or "").lstrip("."))
        add("label", data.get("label"))
        add("mode", data.get("mode"))
        add("text", data.get("text"))
    elif kind == "ham":
        add("mode", data.get("mode"))
        add("locator", data.get("locator"))
        add("power", _fmt(data.get("dbm"), " dBm"))
        add("text", data.get("text"))
    elif data.get("type") == "radiosonde":
        add("height", _fmt(data.get("alt"), " m"))
        add("climb", _fmt(data.get("vel_v"), " m/s", 1))
        wind, to = _fmt(data.get("vel_h"), " m/s", 1), _num(data.get("heading"))
        add("wind", wind and to is not None and f"{wind} from {(to + 180) % 360:.0f}°")
        add("temp", _fmt(data.get("temperature_c"), " °C", 1))
        add("humidity", _fmt(data.get("humidity_pct"), " %"))
    return out[:6]


def _base_call(call: str) -> str:
    return call.split("-")[0].upper()


def _flight(v: Any) -> str | None:
    s = re.sub(r"\s+", "", str(v or "")).upper()
    return s or None


# -- the live side: one record per sender, fed by the manager ---------------


class Live:
    """Senders heard since sdrbox started (and the last hour from the store).

    Bounded: the senders heard longest ago are dropped past LIVE_TRACKS.
    """

    def __init__(self, decoder_of=lambda station: None, max_tracks: int = LIVE_TRACKS):
        self.decoder_of = decoder_of
        self.max_tracks = max_tracks
        self._t: OrderedDict[tuple[str, str], dict] = OrderedDict()
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._t)

    def add(self, station: str, received: float, data: dict, decoder: str | None = None) -> dict:
        """Record one decode; returns what the feed shows next to it."""
        if decoder is None:
            decoder = self.decoder_of(station)
        kind, ident, label = classify(data, decoder)
        lvl = level_of(data)
        meta: dict[str, Any] = {"kind": kind}
        if ident:
            meta["ident"] = ident
        if label and label != ident:
            meta["label"] = label[:80]
        if lvl or kind in ("aprs", "pager"):
            meta["level"] = lvl
        f = freq_of(data)
        if f:
            meta["freq"] = f
        pos = positions.position_of(kind, data)
        if pos:
            meta["pos"] = {"lat": round(pos["lat"], 5), "lon": round(pos["lon"], 5)}
            owner = positions.position_ident(pos, ident)
            if owner and owner != ident:
                meta["pos"]["ident"] = owner
        meta["facts"] = facts(kind, data)
        if not ident:
            return meta
        key = (kind, ident)
        with self._lock:
            t = self._t.pop(key, None)
            if t is None:
                t = {"first": received, "last": 0.0, "count": 0, "stations": {}}
            gap = received - t["last"] if t["count"] else None
            t["count"] += 1
            t["last"] = max(t["last"], received)
            st = t["stations"].setdefault(station, {"count": 0, "last": 0.0})
            st["count"] += 1
            if received >= st["last"]:
                st["last"] = received
                st.pop("level", None)
                st.pop("unit", None)
                if lvl and "value" in lvl:
                    st["level"] = lvl["value"]
                    if kind in ("aprs", "pager"):
                        st["unit"] = lvl["unit"]
            self._t[key] = t
            while len(self._t) > self.max_tracks:
                self._t.popitem(last=False)
            others = {
                n: {k: v for k, v in s.items() if k in ("level", "unit", "last")}
                for n, s in t["stations"].items()
                if n != station and received - s["last"] <= RECENT_S
            }
            meta.update(seen=t["count"], first=t["first"])
        if gap is not None and gap > 1800:
            meta["back_after_s"] = round(gap)
        if others:
            meta["also"] = others
        return meta

    def seed(self, rows) -> None:
        """Rows of (ts, station, kind, data dict) oldest first, e.g. the last hour."""
        for ts, station, kind, data in rows:
            self.add(station, ts, data, decoder=_decoder_for(kind))


def _decoder_for(kind: str) -> str | None:
    # classify() takes a decoder name; one per kind gives the same result.
    return {
        "adsb": "readsb",
        "ais": "ais",
        "aprs": "direwolf",
        "pager": "multimon",
        "ism": "rtl_433",
        "acars": "acarsdec",
    }.get(kind)


# -- the analysis side: tracks and links over a window of the store ---------


def _rows(store, kinds, since: float, limit: int) -> list[tuple]:
    out = []
    for k in kinds:
        for ts, station, ident, label, data in store.rows(k, since, limit):
            out.append((ts, station, k, ident, label, data))
    out.sort(key=lambda r: r[0])
    return out[-limit:]


def build(
    rows: list[tuple],
    now: float | None = None,
    catches: list[dict] | None = None,
    q: str | None = None,
    limit: int = 200,
) -> dict:
    """Tracks and links from store rows (ts, station, kind, ident, label, data JSON)."""
    now = time.time() if now is None else now
    tracks: dict[tuple[str, str], dict] = {}
    by_time: list[tuple[float, tuple[str, str], float | None, dict]] = []
    for ts, station, kind, ident, label, raw in rows:
        if not ident:
            continue
        try:
            data = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
        except ValueError:
            data = {}
        key = (kind, ident)
        t = tracks.get(key)
        if t is None:
            t = tracks[key] = {
                "kind": kind,
                "ident": ident,
                "label": None,
                "first": ts,
                "last": ts,
                "count": 0,
                "stations": {},
                "pos": None,
                "tpms": False,
                "_data": {},
            }
        t["count"] += 1
        t["last"] = ts
        if label:
            t["label"] = label[:80]
        t["tpms"] = t["tpms"] or is_tpms(kind, label, data)
        t["_data"] = data
        s = t["stations"].setdefault(station, {"count": 0, "last": ts, "levels": []})
        s["count"] += 1
        s["last"] = ts
        lvl = level_of(data)
        if lvl and "value" in lvl:
            if s.setdefault("unit", lvl["unit"]) == lvl["unit"]:
                s["levels"].append(lvl["value"])
            else:  # a station changed its measurement scale during this window
                s["unit"] = None
                s["levels"].clear()
        pos = positions.position_of(kind, data)
        if pos and positions.position_ident(pos, ident) == ident:
            t["pos"] = {"lat": round(pos["lat"], 5), "lon": round(pos["lon"], 5), "time": ts}
        by_time.append((ts, key, freq_of(data), data))

    links = _flight_links(tracks) + _operator_links(tracks) + _radio_links(tracks)
    links += _together(by_time, tracks)
    matched = match_catches(catches or [], by_time, tracks)
    if matched:
        links.append(
            {
                "type": "burst decoded",
                "members": sorted(
                    {f"{m['decode']['kind']}:{m['decode']['ident']}" for m in matched}
                ),
                "why": f"{len(matched)} signal-hunter catches were decoded at the same moment",
            }
        )

    out = []
    for t in tracks.values():
        if q and q.lower() not in f"{t['ident']} {t['label'] or ''}".lower():
            continue
        stations = {}
        for n, s in t["stations"].items():
            lv = s["levels"]
            station = {"count": s["count"], "last": s["last"]}
            if lv:
                station.update(
                    level=round(sum(lv) / len(lv), 1),
                    best=round(max(lv), 1),
                    unit=s["unit"],
                )
            elif t["kind"] in ("aprs", "pager"):
                station["level"] = None
            stations[n] = station
        span = max(t["last"] - t["first"], 1.0)
        out.append(
            {
                "kind": t["kind"],
                "ident": t["ident"],
                "label": t["label"],
                "first": t["first"],
                "last": t["last"],
                "count": t["count"],
                # only once heard for a while: 13 decodes in 30 s is not "1560/h"
                "rate_per_h": round(t["count"] / span * 3600, 1) if span >= 600 else None,
                "stations": stations,
                "pos": t["pos"],
                "tpms": t["tpms"],
                "facts": facts(t["kind"], t["_data"]),
                "links": sum(1 for lk in links if f"{t['kind']}:{t['ident']}" in lk["members"]),
            }
        )
    out.sort(key=lambda t: t["last"], reverse=True)
    kinds: dict[str, int] = defaultdict(int)
    for t in out:
        kinds[t["kind"]] += 1
    return {
        "time": now,
        "tracks": out[: max(1, limit)],
        "total": len(out),
        "kinds": dict(kinds),
        "links": links,
        "catches": matched,
    }


def _member(t: dict) -> str:
    return f"{t['kind']}:{t['ident']}"


def _flight_links(tracks: dict) -> list[dict]:
    """ADS-B aircraft <-> ACARS messages of the same flight."""
    by_flight: dict[str, list[dict]] = defaultdict(list)
    by_hex: dict[str, dict] = {}
    for t in tracks.values():
        if t["kind"] == "adsb":
            by_hex[t["ident"].lower()] = t
            f = _flight(t["_data"].get("flight") or t["label"])
            if f:
                by_flight[f].append(t)
    links = []
    for t in tracks.values():
        if t["kind"] != "acars":
            continue
        d = t["_data"]
        hits = list(by_flight.get(_flight(d.get("flight")) or "", []))
        icao = str(d.get("icao") or "").lower().removeprefix("0x")
        if icao and icao in by_hex and by_hex[icao] not in hits:
            hits.append(by_hex[icao])
        for a in hits:
            links.append(
                {
                    "type": "same flight",
                    "members": [_member(a), _member(t)],
                    "why": f"ACARS from {t['ident']} names flight {_flight(d.get('flight')) or icao}",
                }
            )
    return links


def _operator_links(tracks: dict) -> list[dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for t in tracks.values():
        if t["kind"] == "aprs":
            groups[_base_call(t["ident"])].append(t)
    return [
        {
            "type": "same operator",
            "members": sorted(_member(t) for t in g),
            "why": f"{len(g)} APRS stations of {base}",
        }
        for base, g in groups.items()
        if len(g) > 1
    ]


def _radio_links(tracks: dict) -> list[dict]:
    links = []
    for t in tracks.values():
        if len(t["stations"]) < 2:
            continue
        ranked = []
        for n, s in t["stations"].items():
            lv = s["levels"]
            ranked.append((sum(lv) / len(lv) if lv else None, n, s["count"]))
        # Dire Wolf's audio scale and periodic channel measurements do not
        # establish which receiver heard a particular packet best.
        # A ranking covers every listed receiver, including those without a level.
        units = {s.get("unit") for s in t["stations"].values()}
        comparable = len(units) == 1 and units.isdisjoint({None, "audio", "dBFS (channel)"})
        if comparable:
            ranked.sort(reverse=True)
        why = ", ".join(
            f"{n} {c}x" + (f" {lv:.1f} {t['stations'][n]['unit']}" if lv is not None else "")
            for lv, n, c in ranked
        )
        links.append(
            {
                "type": "several radios",
                "members": [_member(t)],
                "stations": [n for _, n, _ in ranked],
                "best": ranked[0][1] if comparable else None,
                "why": why,
            }
        )
    return links


def _together(by_time: list, tracks: dict) -> list[dict]:
    """Senders that keep turning up within TOGETHER_S of each other."""
    pairs: dict[tuple, int] = defaultdict(int)
    recent: deque = deque()
    last_pair: dict[tuple, float] = {}
    for ts, key, _f, _d in by_time:
        t = tracks[key]
        if t["tpms"]:
            continue
        while recent and ts - recent[0][0] > TOGETHER_S:
            recent.popleft()
        for _ts0, k0 in recent:
            if k0 == key:
                continue
            p = tuple(sorted((k0, key)))
            # one co-occurrence per burst: a sensor repeats its frame 3-6 times
            if ts - last_pair.get(p, -1e18) > 10 * TOGETHER_S:
                pairs[p] += 1
            last_pair[p] = ts
        recent.append((ts, key))
    links = []
    for (a, b), n in pairs.items():
        ta, tb = tracks[a], tracks[b]
        rarer = min(_bursts(ta), _bursts(tb))
        if n >= TOGETHER_MIN and n >= 0.6 * rarer:
            links.append(
                {
                    "type": "together",
                    "members": [_member(ta), _member(tb)],
                    "why": f"heard within {TOGETHER_S:g} s of each other {n} times",
                    "times": n,
                }
            )
    links.sort(key=lambda lk: -lk["times"])
    return links[:50]


def _bursts(t: dict) -> int:
    # a sender heard n times in bursts: never fewer than 1
    return max(1, min(t["count"], int((t["last"] - t["first"]) / (10 * TOGETHER_S)) + 1))


def match_catches(catches: list[dict], by_time: list, tracks: dict) -> list[dict]:
    """Signal-hunter catches that a decoder understood at the same moment."""
    if not catches or not by_time:
        return []
    times = [r[0] for r in by_time]
    import bisect

    out = []
    for c in catches:
        ct, cf = _num(c.get("time")), _num(c.get("freq"))
        if ct is None:
            continue
        i = bisect.bisect_left(times, ct - CATCH_MATCH_S)
        best = None
        while i < len(by_time) and by_time[i][0] <= ct + CATCH_MATCH_S:
            ts, key, f, _d = by_time[i]
            i += 1
            if f is not None and cf is not None and abs(f - cf) > CATCH_MATCH_HZ:
                continue
            if f is None and key[0] not in ("ism", "pager"):
                continue  # no frequency to compare: only the burst-type decoders
            dt = abs(ts - ct)
            if best is None or dt < best[0]:
                best = (dt, key)
        if best:
            t = tracks[best[1]]
            out.append(
                {
                    "time": ct,
                    "freq": cf,
                    "file": c.get("file"),
                    "summary": c.get("summary"),
                    "dt_s": round(best[0], 2),
                    "decode": {"kind": t["kind"], "ident": t["ident"], "label": t["label"]},
                }
            )
    return out


def one(rows: list[tuple], kind: str, ident: str, now: float, window: float) -> dict:
    """Timeline of one sender: per-bucket counts, levels per station, positions."""
    buckets = 48
    step = max(60.0, window / buckets)
    start = now - window
    counts = [0] * buckets
    levels: dict[str, deque] = defaultdict(lambda: deque(maxlen=300))
    level_units: dict[str, str | None] = {}
    path = []
    latest = None
    for ts, station, k, idn, label, raw in rows:
        if k != kind or idn != ident:
            continue
        try:
            data = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
        except ValueError:
            data = {}
        i = min(buckets - 1, max(0, int((ts - start) / step)))
        counts[i] += 1
        lvl = level_of(data)
        if lvl and "value" in lvl:
            if level_units.setdefault(station, lvl["unit"]) == lvl["unit"]:
                levels[station].append([round(ts, 1), lvl["value"]])
            else:
                level_units[station] = None
                levels.pop(station, None)
        pos = positions.position_of(kind, data)
        if pos and positions.position_ident(pos, ident) == ident:
            path.append([round(ts, 1), round(pos["lat"], 5), round(pos["lon"], 5)])
        latest = {"time": ts, "station": station, "label": label, "data": data}
    return {
        "kind": kind,
        "ident": ident,
        "start": start,
        "step": step,
        "counts": counts,
        "levels": {k: list(v) for k, v in levels.items()},
        "level_units": level_units,
        "path": path[-500:],
        "latest": latest,
        "facts": facts(kind, latest["data"]) if latest else [],
    }


def read_catches(hunt_dir: Path, limit: int = MAX_CATCHES) -> list[dict]:
    """Read the newest bounded hunter records without trusting the log file."""

    limit = min(max(0, int(limit)), MAX_CATCHES)
    if not limit:
        return []
    path = Path(hunt_dir) / "hunt.jsonl"
    try:
        lines = read_tail_lines(path, HUNT_LOG_TAIL_BYTES, limit)
    except (FileBoundaryError, OSError):
        return []
    out = []
    for ln in lines:
        if len(ln) > HUNT_LOG_LINE_BYTES:
            continue
        try:
            row = json.loads(ln)
        except (UnicodeDecodeError, ValueError):
            continue
        if not isinstance(row, dict):
            continue
        if ("time" in row and _num(row["time"]) is None) or (
            "freq" in row and _num(row["freq"]) is None
        ):
            continue
        out.append(row)
    return out[::-1]


def window_s(text: str | None, default: float = 6 * 3600) -> float:
    from .store import parse_time

    if not text:
        return default
    since = parse_time(text, now=0.0)
    if since is None or since >= 0:
        raise ValueError(f"bad window {text!r}: use 1h, 6h, 24h, 7d")
    return min(-since, MAX_WINDOW)


def make_extension(args, config, manager):
    from . import senderhistory
    from .extensions import Extension

    class Tracks(Extension):
        name = "tracks"
        script = "tracks.js"
        page = "track"

        def __init__(self):
            self.manager = manager
            self.live = Live(self._decoder)

        def _decoder(self, station: str) -> str | None:
            st = self._station(station)
            if st is None:
                return None
            from .config import decoder_name

            return decoder_name(st.decoder) if st.decoder else None

        def _station(self, name: str):
            m = self.manager
            if m is None:
                return None
            find = getattr(m, "station", None)
            return find(name) if callable(find) else m.config.stations.get(name)

        def _station_info(self, station: str) -> dict:
            st = self._station(station)
            if st is None:
                return {}
            out = {"device": st.device}
            if st.freq:
                try:
                    from .units import parse_freq

                    out["tuned"] = parse_freq(st.freq)
                except (ValueError, TypeError):
                    pass
            if st.decoder:
                out["decoder"] = st.decoder
            return out

        def annotate(self, station: str, received: float, data: dict) -> dict:
            meta = self.live.add(station, received, data)
            meta.update(self._station_info(station))
            return meta

        def attach(self, m):
            self.manager = m
            hooks = getattr(m, "annotators", None)
            if hooks is not None:
                hooks.append(self.annotate)
            threading.Thread(target=self._seed, name="tracks-seed", daemon=True).start()

        def _seed(self) -> None:
            time.sleep(1.0)  # the store attaches in the same loop
            store = self._store()
            if store is None:
                return
            try:
                rows = _rows(store, KINDS, time.time() - 3600, 20_000)
            except Exception:
                return
            self.live.seed((ts, st, k, json.loads(d)) for ts, st, k, _i, _l, d in rows)

        def _store(self):
            return getattr(self.manager, "message_store", None)

        def _hunt_dir(self) -> Path:
            if getattr(args, "hunt_dir", None):
                return Path(args.hunt_dir)
            settings = getattr(self.manager, "settings", None)
            return Path(settings.data_dir) / "hunt" if settings else boxconf.data_dir() / "hunt"

        def routes(self, app):
            from fastapi import HTTPException

            @app.get("/api/tracks")
            def get_tracks(
                window: str = "6h", kind: str | None = None, q: str | None = None, limit: int = 200
            ):
                store = self._store()
                if store is None:
                    return {"available": False, "why": "the message store is off (--no-store)"}
                try:
                    w = window_s(window)
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from None
                if kind and kind not in KINDS:
                    raise HTTPException(400, f"kind must be one of {', '.join(KINDS)}")
                now = time.time()
                kinds = [kind] if kind else list(KINDS)
                if not access.sees_private():  # a pager's track carries its last text
                    kinds = [k for k in kinds if k != "pager"]
                rows = _rows(store, kinds, now - w, MAX_ROWS)
                catches = [c for c in read_catches(self._hunt_dir()) if c.get("time", 0) >= now - w]
                res = build(rows, now, catches, q, min(max(1, limit), 1000))
                res.update(available=True, window_s=w, rows=len(rows), capped=len(rows) >= MAX_ROWS)
                return res

            @app.get("/api/tracks/one")
            def get_one(kind: str, ident: str, window: str = "24h"):
                store = self._store()
                if store is None:
                    raise HTTPException(404, "the message store is off")
                if kind not in KINDS:
                    raise HTTPException(400, f"kind must be one of {', '.join(KINDS)}")
                if kind == "pager" and not access.sees_private():
                    raise HTTPException(403, access.NEEDS[access.OPERATE])
                try:
                    w = window_s(window, 86400)
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from None
                now = time.time()
                rows = _rows(store, [kind], now - w, MAX_ROWS)
                res = one(rows, kind, ident, now, w)
                if res["latest"] is None:
                    raise HTTPException(404, f"{kind} {ident} not heard in that window")
                res["stations"] = {
                    n: self._station_info(n) for n in {r[1] for r in rows if r[3] == ident}
                }
                return res

            @app.get("/api/tracks/find")
            def find_senders(q: str, kind: str | None = None):
                store = self._store()
                if store is None:
                    raise HTTPException(404, "the message store is off")
                if kind and kind not in KINDS:
                    raise HTTPException(400, f"kind must be one of {', '.join(KINDS)}")
                if not access.sees_private():  # the words of a page or a call lead to it, too
                    asked = [kind] if kind else KINDS
                    kind = ",".join([*(k for k in asked if k != "pager"), NO_CALLS])
                return senderhistory.find(store, q, kind or None)

            @app.get("/api/tracks/history")
            def get_history(kind: str, ident: str):
                store = self._store()
                if store is None:
                    raise HTTPException(404, "the message store is off")
                if kind not in KINDS:
                    raise HTTPException(400, f"kind must be one of {', '.join(KINDS)}")
                if kind == "pager" and not access.sees_private():
                    raise HTTPException(403, access.NEEDS[access.OPERATE])
                here = getattr(getattr(self.manager, "settings", None), "location", None)
                res = senderhistory.history(store, kind, ident, here)
                if res is None:
                    raise HTTPException(404, f"{kind} {ident} is not in the message log")
                return res

    return Tracks()
