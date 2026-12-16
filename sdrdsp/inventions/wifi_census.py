"""WiFi census: how many phones are around, and roughly how far.

Phones looking for networks send probe requests in the clear, several
times a minute. A WiFi card in monitor mode (the Pi's own with nexmon, or
any USB card) hears them; the signal level gives a rough distance with a
log-distance path-loss model. Modern phones randomise their MAC address
(the "locally administered" bit is set) and change it often, so the count
of distinct addresses is an upper bound; counting per short window gives
an honest occupancy curve.

Only the management-frame header is read (sender address, level): no
payloads, no association, no decryption. Addresses are hashed with a daily
salt and never stored. The SDRs are not needed for WiFi decoding; the
HackRF's sweep (see `spectrum` invention) shows channel load instead.

    tshark -i wlan0mon -l -Y 'wlan.fc.type_subtype == 4' -T fields \
      -e frame.time_epoch -e wlan.sa -e radiotap.dbm_antsignal > probes.tsv
"""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict

import numpy as np

from ._common import rng

META = {
    "name": "wifi-census",
    "title": "WiFi client counter with distance rings",
    "hardware": "A WiFi card in monitor mode (Raspberry Pi with nexmon, or a USB card); no SDR needed",
    "input": "tshark fields: epoch, source MAC, signal dBm (tab separated)",
    "inventiveness": 2,
    "usefulness": 3,
    "difficulty": 2,
    "summary": "Occupancy curve of phones nearby in rings (room, house, street), privacy-preserving",
    "references": [
        (
            "MAC address randomization (Wikipedia)",
            "https://en.wikipedia.org/wiki/MAC_address#Randomization",
        ),
    ],
}

RINGS = [(3, "room"), (10, "house"), (30, "garden"), (math.inf, "street")]


def randomised(mac: str) -> bool:
    """Locally administered bit set: a privacy (random) address."""
    try:
        return bool(int(mac.split(":")[0], 16) & 0x02)
    except ValueError:
        return False


def distance_m(dbm: float, at_1m: float = -40.0, exponent: float = 2.7) -> float:
    """Log-distance path loss; 2.4 GHz indoor defaults (expect +-50 %)."""
    return 10 ** ((at_1m - dbm) / (10 * exponent))


def ring(d: float) -> str:
    return next((name for limit, name in RINGS if d <= limit), RINGS[-1][1])


def parse(text: str) -> list[tuple[float, str, float]]:
    out = []
    for line in text.splitlines():
        parts = line.replace(",", "\t").split("\t")
        if len(parts) < 3 or not parts[2].strip():
            continue
        try:
            out.append((float(parts[0]), parts[1].strip().lower(), float(parts[2].split(",")[0])))
        except ValueError:
            continue
    return out


def census(rows, window_s: float = 300.0, salt: str = "sdrbox", at_1m=-40.0, exponent=2.7):
    if not rows:
        return {"windows": [], "devices": 0}
    t0 = min(r[0] for r in rows)
    wins: dict[int, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    rand: dict[str, bool] = {}
    for t, mac, dbm in rows:
        day = int(t // 86400)
        h = hashlib.sha256(f"{mac}|{salt}|{day}".encode()).hexdigest()[:10]
        rand[h] = randomised(mac)
        wins[int((t - t0) // window_s)][h].append(dbm)
    out = []
    for w in sorted(wins):
        rings: dict[str, int] = defaultdict(int)
        for levels in wins[w].values():
            rings[ring(distance_m(float(np.median(levels)), at_1m, exponent))] += 1
        out.append({"t0_s": w * window_s, "addresses": len(wins[w]), "rings": dict(rings)})
    return {
        "devices": len(rand),
        "randomised_share": sum(rand.values()) / len(rand),
        "windows": out,
        "note": "address counts are an upper bound: random MACs rotate",
    }


def simulate(seed=1, minutes=30):
    """Two phones in the room, three in the house, eight passing in the street."""
    r = rng(seed)
    people = [(2, 0, minutes)] * 2 + [(8, 0, minutes)] * 3
    people += [(40, s, s + 2) for s in r.uniform(0, minutes - 2, 8)]
    rows = []
    for k, (dist, start, stop) in enumerate(people):
        mac = None
        for t in np.arange(start * 60, stop * 60, r.uniform(15, 30)):
            if mac is None or r.random() < 0.005:  # rotate the random address now and then
                b = r.integers(0, 256, 6)
                b[0] = (b[0] | 0x02) & 0xFE
                mac = ":".join(f"{x:02x}" for x in b)
            dbm = -40 - 27 * math.log10(dist) + r.normal(0, 2)
            rows.append((1_765_670_400 + t + k * 0.01, mac, dbm))
    rows.sort()
    return rows


def demo(seed: int = 1) -> dict:
    res = census(simulate(seed))
    full = res["windows"][1:-1]
    room = [w["rings"].get("room", 0) for w in full]
    house = [w["rings"].get("house", 0) for w in full]
    res["windows"] = res["windows"][:3]
    res["ok"] = bool(
        2 <= np.median(room) <= 3 and 3 <= np.median(house) <= 5 and res["randomised_share"] == 1.0
    )
    return res


def run(path: str, opts: dict) -> dict:
    from pathlib import Path

    window = float(opts.get("window", 300))
    at_1m, exponent = float(opts.get("at_1m", -40)), float(opts.get("exponent", 2.7))
    if not 1 <= window < 1e7:
        raise ValueError(f"window={window:g} must be a positive number of seconds")
    if not (1 <= exponent <= 6 and -120 <= at_1m <= 20):
        raise ValueError("exponent is 1-6 (2 free space, 3-4 indoors) and at_1m a level in dBm")
    return census(
        parse(Path(path).read_text()), window, str(opts.get("salt", "sdrbox")), at_1m, exponent
    )
