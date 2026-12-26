"""Austria's repeaters and beacons from the ÖVSV repeater database, whole.

The Austrian society publishes its database over an open interface that its
own page (https://repeater.oevsv.at/) uses, documented in
https://github.com/oevsv/repeater-db: /api/trx has a row per transmitter and
/api/site a row per place, joined on site_name. The lists are under
CC BY 4.0: name "ÖVSV repeater database" wherever they are shown.

Both files are fetched whole, so the server learns nothing about the box but
its network address. The keepers' callsigns and comments in them are not kept.
"""

from __future__ import annotations

import json
import math

from . import hearham, repeaters

TRX = "https://repeater.oevsv.at/api/trx"
SITES = "https://repeater.oevsv.at/api/site"
MAX_BYTES = 6 << 20
MAX_ROWS = 10_000
# fm is not in every row: a beacon says what it sends in other_mode_name.
MODES = {"fm": "FM", "dmr": "DMR", "dstar": "D-STAR", "c4fm": "C4FM", "tetra": "TETRA"}


def _rows(stream, length=None) -> list[dict]:
    data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES or (length is not None and len(data) != length):
        raise ValueError("incomplete or oversized ÖVSV list")
    try:
        rows = json.loads(data.decode("utf-8"))
    except RecursionError:
        raise ValueError("invalid ÖVSV list") from None
    if (
        not isinstance(rows, list)
        or not 0 < len(rows) <= MAX_ROWS
        or not all(isinstance(row, dict) for row in rows)
    ):
        raise ValueError("invalid ÖVSV list")
    return rows


def _hz(mhz) -> int | None:
    ok = type(mhz) in (int, float) and math.isfinite(mhz) and 0 < mhz < 1e6
    return round(mhz * 1e6) if ok else None


def parse(trx: list[dict], places: list[dict]) -> list[dict]:
    """Active voice repeaters and beacons that have a place."""
    where: dict[str, tuple] = {}
    for place in places:
        if isinstance(name := place.get("site_name"), str):
            where.setdefault(name, (place.get("latitude"), place.get("longitude")))
    found = {}
    for row in trx:
        beacon = row.get("type_of_station") == "beacon"
        if row.get("status") != "active" or not (
            beacon or row.get("type_of_station") == "repeater_voice"
        ):
            continue
        name = row.get("site_name")
        lat, lon = where.get(name, (None, None)) if isinstance(name, str) else (None, None)
        mode = "/".join(label for key, label in MODES.items() if row.get(key) is True)
        if not mode and isinstance(row.get("other_mode_name"), str):
            mode = row["other_mode_name"][:24]
        freq = _hz(row.get("frequency_tx"))
        site = hearham._channel(row.get("callsign"), mode, lat, lon, freq, beacon)
        if not site:
            continue
        # The columns are named from the repeater's side: ctcss_rx opens it.
        site.update(
            repeaters.details(
                freq,
                input=_hz(row.get("frequency_rx")),
                tone=row.get("ctcss_rx"),
                tone_out=row.get("ctcss_tx"),
                cc=row.get("cc") if row.get("dmr") is True else None,
            )
        )
        if beacon:
            site = {**site, "kind": "beacon"}
        found.setdefault(repeaters.key(site), site)
    if not found:
        raise ValueError("no usable ÖVSV listings")
    return list(found.values())


def download() -> list[dict]:
    places = hearham.fetch(SITES, _rows, "ÖVSV", MAX_BYTES)
    return parse(hearham.fetch(TRX, _rows, "ÖVSV", MAX_BYTES), places)
