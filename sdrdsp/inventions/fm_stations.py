"""FM station finder: every station by its own name, and the ones from far away.

FM stations send their name and a country code beside the sound (RDS). This
reads all of them in a band slice at once. With the station's position set it
says how far each one is: from the official transmitter registers where one was
fetched for the RF map, or your own list of transmitters imported there, else at
least how far its country is away. The country whose frequencies count tells which band
to search (from 76 MHz in Japan and Brazil) and what the codes mean: that of the box's
settings (docs/regions.md), of `home` or of `country`, if given.

Left running it is a watch on propagation. FM normally ends at 100 to 200 km. When a
Spanish or a Romanian name shows up in the Alps, the band is open: warm air
over cold carries VHF for hundreds of kilometres, and in early summer the
ionosphere's E layer for 800 to 2200 km. The 2 m and 6 m amateur bands are then
worth a look too.
"""

from __future__ import annotations

import re
from pathlib import Path

from ._common import home_of

META = {
    "name": "fm-stations",
    "title": "FM station finder: names, and distant stations when the band opens",
    "hardware": "Any receiver and an FM antenna; 2-20 MS/s",
    "input": "SigMF recording over part of 87.5-108 MHz, in Japan and Brazil from 76 MHz "
    "(2 to 10 seconds)",
    "inventiveness": 4,
    "usefulness": 4,
    "difficulty": 1,
    "summary": "Names every FM station in the band by its RDS signal and points out those from "
    "far away: a propagation alarm for VHF",
    "references": [
        ("RDS, IEC 62106 (Radio Data System)", "https://en.wikipedia.org/wiki/Radio_Data_System"),
        ("redsea (RDS decoder)", "https://github.com/windytan/redsea"),
        ("FMLIST (stations and distant reception)", "https://www.fmlist.org/"),
    ],
}


def _registers(opts: dict) -> list[dict]:
    from ..context.store import Store
    from ..rfmap import store

    folder = opts.get("registers")
    return store.fm_emitters(Path(folder) if folder else Store(None).dir / "rfmap")


def demo(seed: int = 1) -> dict:
    import tempfile

    from .. import fmscan, rds, sigmf_io

    def bits(code: int, name: str, extended: int):
        text = name.ljust(8)
        groups = [
            [code, 10 << 5 | i, 0xE0E0, ord(text[2 * i]) << 8 | ord(text[2 * i + 1])]
            for i in range(4)
        ]
        groups.append([code, 1 << 12 | 10 << 5, extended, 0])
        return rds.encode(groups * 6)

    rate, centre = 1_024_000, 98_000_000
    sent = [
        fmscan.Sent(97_700_000, bits(0x4001, "SWISS A", 0xE1)),
        fmscan.Sent(98_000_000, bits(0xF201, "FRANCE X", 0xE1), -8),
        fmscan.Sent(98_300_000, bits(0xE201, "RNE 1", 0xE2), -18),
    ]
    with tempfile.TemporaryDirectory(prefix="fm-") as tmp:
        x = fmscan.scene(sent, centre, rate, 2.5, snr_db=42, seed=seed)
        meta = sigmf_io.write_samples(Path(tmp) / "band", x, rate, centre)
        out = fmscan.survey(meta, home=(46.5, 7.0))
    names = {s["name"]: s for s in out["stations"]}
    checks = {
        "every_station_named": set(names) == {"SWISS A", "FRANCE X", "RNE 1"},
        "countries": [s["countries"] for s in out["stations"]] == [["CH"], ["FR"], ["ES"]],
        "only_spain_is_distant": [s["name"] for s in out["distant"]] == ["RNE 1"],
        "stereo": all(s["stereo"] for s in out["stations"]),
    }
    return {"ok": all(checks.values()), "checks": checks, **out}


def run(path: str, opts: dict) -> dict:
    from .. import fmscan, localbands

    try:
        most = int(opts.get("max", fmscan.DEFAULT_STATIONS))
        far = float(opts.get("far", fmscan.FAR_KM))
    except (TypeError, ValueError):
        raise ValueError("max is a number of stations, far a distance in km") from None
    if not 0 < far < 20_000:
        raise ValueError("far must be a distance in km")
    country = str(opts.get("country") or "").upper() or None
    if country and not re.fullmatch("[A-Z]{2}", country):
        raise ValueError("country is a code of two letters, such as JP")
    if not country and opts.get("home") is None:  # the box's own settings say it
        country = localbands.here()
    # The reader refuses links. The folder may be one (a linked /tmp or data disk).
    p = Path(path)
    res = fmscan.survey(
        p.parent.resolve() / p.name, most, home_of(opts), _registers(opts), far, country
    )
    return {"frequency_hz": res.pop("centre_hz"), "count": len(res["stations"]), **res}
