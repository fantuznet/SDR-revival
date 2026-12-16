"""Trunked-radio traffic statistics: talkgroups, airtime, Erlangs, grade of service.

A trunked system (DMR Tier III, P25, NXDN, MPT1327) shares a few voice
channels among many talkgroups, steered by a control channel. Decoders
such as trunk-recorder, SDRTrunk or DSD-FME log each call's metadata:
system and site, talkgroup, start, end, channel, emergency and encryption
flags. This module works on that metadata only, never on audio:

- activity per talkgroup (calls, airtime, busiest hour);
- offered traffic in Erlangs per hour, and with the number of voice
  channels, the Erlang B blocking probability: how often a caller would
  hear "system busy". Queueing theory on real radio traffic;
- the share of encrypted calls and of emergency calls;
- distinct radio IDs, counted through salted hashes and never listed.

Input: JSON lines, one call per line, in trunk-recorder's call format
(`talkgroup`, `start_time`, `stop_time`, `freq`, `encrypted`, `emergency`,
`srcList`), or the simple form documented in docs/inventions.md.
"""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict
from datetime import UTC, datetime

import numpy as np

from ._common import rng

META = {
    "name": "trunk-stats",
    "title": "Trunked-radio traffic: talkgroups, Erlangs and blocking",
    "hardware": "One wideband radio (Airspy or HackRF) covering the control and voice channels; trunk-recorder, SDRTrunk or DSD-FME",
    "input": "JSON lines of call metadata (trunk-recorder call JSON or the simple form)",
    "inventiveness": 3,
    "usefulness": 4,
    "difficulty": 3,
    "summary": "Who talks how much on a trunked system, offered traffic in Erlangs and the chance of 'system busy'",
    "references": [
        ("trunk-recorder", "https://github.com/robotastic/trunk-recorder"),
        ("SDRTrunk", "https://github.com/DSheirer/sdrtrunk"),
        (
            "Erlang B formula (Wikipedia)",
            "https://en.wikipedia.org/wiki/Erlang_(unit)#Erlang_B_formula",
        ),
    ],
}


def erlang_b(traffic: float, channels: int) -> float:
    """Blocking probability for `traffic` Erlangs on `channels` (stable recursion)."""
    b = 1.0
    for k in range(1, channels + 1):
        b = traffic * b / (k + traffic * b)
    return b


def channels_for(traffic: float, target: float = 0.02) -> int:
    n = 1
    while erlang_b(traffic, n) > target and n < 1000:
        n += 1
    return n


def normalise(rec: dict) -> dict | None:
    try:
        start = float(rec.get("start_time", rec.get("start")))
        stop = float(
            rec.get("stop_time", rec.get("stop", start + float(rec.get("call_length", 0))))
        )
    except (TypeError, ValueError):
        return None
    if not (0 <= start < 1e11 and math.isfinite(stop)):  # a damaged timestamp
        return None
    freq = rec.get("freq")
    srcs = (
        rec.get("srcList")
        or rec.get("sources")
        or ([{"src": rec["source"]}] if "source" in rec else [])
    )
    return {
        "system": str(rec.get("short_name") or rec.get("system") or "system"),
        "site": str(rec.get("site", "")),
        "talkgroup": str(rec.get("talkgroup_tag") or rec.get("talkgroup") or "?"),
        "start": start,
        "stop": max(stop, start),
        "freq": freq
        if isinstance(freq, int | float | str) and not isinstance(freq, bool)
        else None,
        "encrypted": bool(rec.get("encrypted", False)),
        "emergency": bool(rec.get("emergency", False)),
        "sources": [str(s.get("src", s)) if isinstance(s, dict) else str(s) for s in srcs]
        if isinstance(srcs, list)
        else [],
    }


def analyse(records: list[dict], channels: int | None = None, secret: str = "sdrbox") -> dict:
    calls = [c for c in map(normalise, records) if c]
    if not calls:
        return {"calls": 0}
    tg: dict[str, dict] = defaultdict(
        lambda: {"calls": 0, "airtime_s": 0.0, "hours": defaultdict(float)}
    )
    hourly: dict[str, float] = defaultdict(float)
    radios: set[str] = set()
    freqs: set = set()
    enc = emer = 0
    for c in calls:
        dur = c["stop"] - c["start"]
        t = tg[c["talkgroup"]]
        t["calls"] += 1
        t["airtime_s"] += dur
        hour = datetime.fromtimestamp(c["start"], UTC).strftime("%Y-%m-%d %H")
        t["hours"][hour] += dur
        hourly[hour] += dur
        enc += c["encrypted"]
        emer += c["emergency"]
        if c["freq"]:
            freqs.add(c["freq"])
        for s in c["sources"]:
            radios.add(hashlib.sha256(f"{c['system']}|{s}|{secret}".encode()).hexdigest()[:10])
    n_ch = channels or max(1, len(freqs))
    busiest = max(hourly, key=hourly.get)
    a_busy = hourly[busiest] / 3600
    table = sorted(
        (
            {
                "talkgroup": k,
                "calls": v["calls"],
                "airtime_min": v["airtime_s"] / 60,
                "mean_call_s": v["airtime_s"] / v["calls"],
                "busiest_hour": max(v["hours"], key=v["hours"].get),
            }
            for k, v in tg.items()
        ),
        key=lambda r: -r["airtime_min"],
    )
    return {
        "calls": len(calls),
        "systems": sorted({c["system"] for c in calls}),
        "talkgroups": len(tg),
        "radios_seen": len(radios),
        "encrypted_share": enc / len(calls),
        "emergency_calls": emer,
        "voice_channels": n_ch,
        "erlangs_by_hour": {h: v / 3600 for h, v in sorted(hourly.items())},
        "busy_hour": busiest,
        "busy_hour_erlangs": a_busy,
        "blocking_at_busy_hour": erlang_b(a_busy, n_ch),
        "channels_for_2pct_blocking": channels_for(a_busy),
        "table": table[:25],
    }


def simulate(seed=1, hours=3, talkgroups=12, rate_per_hour=180.0, t0=1_765_670_400.0):
    """Poisson calls, exponential holding times (mean 12 s), Zipf-like talkgroup popularity."""
    r = rng(seed)
    out = []
    weights = 1 / (1 + np.arange(talkgroups))
    weights = weights / weights.sum()
    t = 0.0
    freqs = [851.0125e6 + 25e3 * k for k in range(4)]
    while t < hours * 3600:
        t += r.exponential(3600 / rate_per_hour)
        dur = r.exponential(12.0)
        g = int(r.choice(talkgroups, p=weights))
        out.append(
            {
                "short_name": "sim", "talkgroup": 1000 + g, "start_time": t0 + t,
                "stop_time": t0 + t + dur, "freq": freqs[int(r.integers(0, 4))],
                "encrypted": bool(g % 4 == 3), "emergency": bool(r.random() < 0.005),
                "srcList": [{"src": int(r.integers(1, 80)) + 100 * g}],
            }
        )  # fmt: skip
    return out


def demo(seed: int = 1) -> dict:
    recs = simulate(seed)
    res = analyse(recs, channels=4)
    expected = 180 * 12 / 3600  # offered traffic: calls per second x mean holding time
    full = list(res["erlangs_by_hour"].values())[:3]  # the last hour only holds spill-over
    mean_e = sum(full) / len(full)
    res["truth"] = {"erlangs": expected, "erlang_b_0_6E_4ch": erlang_b(0.6, 4)}
    res["table"] = res["table"][:5]
    res["ok"] = bool(
        abs(mean_e - expected) < 0.1
        and res["talkgroups"] == 12
        and res["table"][0]["talkgroup"] == "1000"
        and abs(erlang_b(1.0, 1) - 0.5) < 1e-12
        and channels_for(2.0) == 6
    )
    return res


def run(path: str, opts: dict) -> dict:
    from ._common import read_jsonl

    ch = int(float(opts["channels"])) if opts.get("channels") else None
    if ch is not None and not 1 <= ch <= 1000:
        raise ValueError(f"channels={ch}: a trunked site has 1 to 1000 voice channels")
    return analyse(read_jsonl(path), ch, str(opts.get("secret", "sdrbox")))
