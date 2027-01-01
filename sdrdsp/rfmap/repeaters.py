"""Receive-only directory layer. A listing is neither an RF measurement nor an ERP estimate.

A listing has name, lat, lon, freq (the output, Hz) and mode, and what its
source knows of these:

    input     the frequency the repeater listens on, Hz
    tone      what opens it: CTCSS "88.5" (Hz), DCS "D023N" or the "1750" Hz burst
    tone_out  the CTCSS or DCS that the repeater itself sends
    cc        DMR colour code, 0 to 15
    kind      "beacon"; a repeater has no kind
"""

from __future__ import annotations

import csv
import io
import math
import re
from pathlib import Path

MAX_BYTES = 2 << 20
MAX_ROWS = 10_000
MAX_MARKERS = 256
MAX_LABEL = 64
MIN_HZ = 9000
MAX_HZ = 6_000_000_000
# Amateur beacons go far above what the radios here can tune.
MAX_BEACON_HZ = 250_000_000_000
COPY_KM = 20.0

_HZ = re.compile(r"([0-9]{2,4}(?:[.,][0-9]{1,3})?) *(?:hz)?", re.I)
_DCS = re.compile(
    r"(?:DTCS|DCS|DPL|D)[ -]?([0-7]{3})[ -]?([NIR]?)|([0-7]{3})[ -]?(?:DPL|DCS)", re.I
)
_NO_TONE = ("-", "0", "0.0", "0.00", "none")
# ukrepeater.net's download says yes or no for each mode, in a column of its own.
_MODE_COLUMNS = {"analog": "FM", "dmr": "DMR", "dstar": "D-STAR", "fusion": "C4FM"}
_NO = ("", "0", "-", "n", "no", "f", "false", "none", "n/a", "off")


def access_tone(value) -> str:
    """CTCSS, DCS or tone burst in one spelling; "" for none or anything unclear."""
    if type(value) in (int, float):
        value = str(value)
    if not isinstance(value, str) or len(value) > 24:
        return ""
    value = value.strip()
    if match := _DCS.fullmatch(value):
        code = match[1] or match[3]
        # R (reversed) is CHIRP's name for I (inverted).
        return f"D{code}{'I' if (match[2] or 'N').upper() in 'IR' else 'N'}"
    if match := _HZ.fullmatch(value):
        hz = float(match[1].replace(",", "."))
        if 60 <= hz <= 260:
            return f"{hz:.1f}"
        if hz == 1750:
            return "1750"
    return ""


def colour_code(value) -> int | None:
    """A DMR colour code from 1, "1" or "CC1"."""
    if isinstance(value, str) and (match := re.fullmatch(r"(?:CC)?[ :]*([0-9]{1,2})", value, re.I)):
        value = int(match[1])
    return value if type(value) is int and 0 <= value <= 15 else None


def details(freq: int, *, shift=None, input=None, tone=None, tone_out=None, cc=None) -> dict:
    """The optional facts that make sense. shift and input are Hz; feeds give either."""
    out = {}
    if type(shift) is int and input is None:
        input = freq + shift
    # No shift is how directories say "unknown" as well as "simplex".
    if type(input) is int and MIN_HZ <= input <= MAX_HZ and input != freq:
        out["input"] = input
    if tone := access_tone(tone):
        out["tone"] = tone
    if tone_out := access_tone(tone_out):
        out["tone_out"] = tone_out
    if (cc := colour_code(cc)) is not None:
        out["cc"] = cc
    return out


def checked(row: dict) -> dict:
    """The optional facts of a stored listing, checked again."""
    out = details(row["freq"], **{k: row.get(k) for k in ("input", "tone", "tone_out", "cc")})
    if row.get("kind") == "beacon":
        out["kind"] = "beacon"
    return out


def read_csv(path: Path) -> str:
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("repeater directory exceeds 2 MiB")
    return data.decode("utf-8-sig")


def _csv_details(fields: dict, freq: int) -> dict:
    """A person wrote these columns: refuse what cannot be read instead of dropping it."""
    kind = fields.get("kind", "").strip().lower()
    if kind not in ("", "repeater", "beacon"):
        raise ValueError

    def hz(name):
        value = fields.get(name, "").strip()
        return round(float(value) * 1e6) if value else None

    listens = hz("input_mhz")
    if listens is None:
        listens = freq + (hz("shift_mhz") or 0)
    given = {k: fields.get(k, "").strip() for k in ("tone", "tone_out", "cc")}
    given = {k: v for k, v in given.items() if v and (k == "cc" or v.lower() not in _NO_TONE)}
    out = details(freq, input=listens, **given)
    if not set(given) <= set(out) or (listens != freq and "input" not in out):
        raise ValueError
    return {**out, "kind": "beacon"} if kind == "beacon" else out


def parse(text: str) -> list[dict]:
    """A small regional CSV with the repeater output (listener frequency) in MHz."""
    return read(text)[0]


def read(text: str) -> tuple[list[dict], int]:
    """parse(), and how many rows were left out.

    A row without any position is left out. A file with ukrepeater.net's mode columns is
    a download, which nobody can be asked to correct: its unclear rows are left out too.
    """
    if len(text.encode()) > MAX_BYTES:
        raise ValueError("repeater directory exceeds 2 MiB")
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff")), strict=True)
    aliases = {
        "call": "callsign",
        "name": "callsign",
        "latitude": "lat",
        "longitude": "lon",
        "long": "lon",
        "output_mhz": "freq_mhz",
        "frequency": "freq_mhz",
        "tx_mhz": "freq_mhz",
        "txmhz": "freq_mhz",
        "rx_mhz": "input_mhz",
        "rxmhz": "input_mhz",
        "offset_mhz": "shift_mhz",
        "ctcss": "tone",
        "color_code": "cc",
        "colour_code": "cc",
    }
    rows, left_out = [], 0
    try:
        head = [s.strip().lower() for s in next(reader, [])]
        # Prefer canonical columns, e.g. "name" may be a town in a callsign list.
        for alias, field in aliases.items():
            if alias in head and field not in head:
                head[head.index(alias)] = field
        if not all(head.count(k) == 1 for k in ("callsign", "lat", "lon", "freq_mhz")):
            raise ValueError("expected CSV columns callsign,lat,lon,freq_mhz[,mode]")
        flags = _MODE_COLUMNS if "mode" not in head and set(_MODE_COLUMNS) <= set(head) else {}
        for row in reader:
            if not row:
                continue
            if len(rows) >= MAX_ROWS:
                raise ValueError(f"at most {MAX_ROWS} repeaters per directory")
            try:
                fields = dict(zip(head, row, strict=True))
                if not fields["lat"].strip() and not fields["lon"].strip():
                    left_out += 1
                    continue
                name = fields["callsign"].strip()
                mode = fields.get("mode", "").strip()
                if flags:
                    on = [m for k, m in flags.items() if fields[k].strip().lower() not in _NO]
                    mode = "/".join(on)
                    fields["tone"] = access_tone(fields.get("tone", ""))
                lat, lon = float(fields["lat"]), float(fields["lon"])
                freq = float(fields["freq_mhz"])
                beacon = fields.get("kind", "").strip().lower() == "beacon"
                if (
                    not name
                    or len(name) > MAX_LABEL
                    or len(mode) > 24
                    or not (name + mode).isprintable()
                    or not (-90 <= lat <= 90 and -180 <= lon <= 180)
                    or not MIN_HZ <= freq * 1e6 <= (MAX_BEACON_HZ if beacon else MAX_HZ)
                ):
                    raise ValueError
                hz = round(freq * 1e6)
                extra = _csv_details(fields, hz)
            except (ValueError, OverflowError):
                if flags:
                    left_out += 1
                    continue
                raise ValueError(
                    f"invalid repeater on line {reader.line_num}. Check columns, callsign, "
                    "coordinates, output frequency in MHz, shift and tone"
                ) from None
            rows.append(dict(name=name, lat=lat, lon=lon, freq=hz, mode=mode, **extra))
    except csv.Error as exc:
        raise ValueError(f"invalid repeater CSV on line {reader.line_num}") from exc
    if not rows:
        raise ValueError("no repeaters with a position in this file")
    return rows, left_out


def key(row: dict) -> tuple:
    return (row["name"].casefold(), row["freq"], round(row["lat"], 5), round(row["lon"], 5))


def without_copies(rows, national: list[dict]) -> list[dict]:
    """rows less what a national list has too, under its own, better position."""
    known: dict[tuple, list] = {}
    for r in national:
        known.setdefault((r["name"].casefold(), r["freq"]), []).append(r)
    return [
        r
        for r in rows
        if not any(_km(r, k) < COPY_KM for k in known.get((r["name"].casefold(), r["freq"]), ()))
    ]


def _km(a: dict, b: dict) -> float:
    """Flat distance, good enough for a map square."""
    scale = math.cos(math.radians(a["lat"]))
    return math.hypot((a["lat"] - b["lat"]) * 110.574, (a["lon"] - b["lon"]) * 111.32 * scale)


def nearby(
    records: list[dict], bounds: dict, lat: float, lon: float, freq: float | None = None
) -> dict:
    """Keep close listings in the map rectangle, reserving space for the selected output."""
    here = {"lat": lat, "lon": lon}
    local = []
    for r in records:
        if (
            bounds["south"] <= r["lat"] <= bounds["north"]
            and bounds["west"] <= r["lon"] <= bounds["east"]
        ):
            local.append({**r, "km": round(_km(here, r), 2)})
    local.sort(key=lambda r: (r["km"], r.get("freq", 0), r["name"]))
    if freq is not None and len(local) > MAX_MARKERS:
        # Stable sort keeps the nearest sites within each group.
        local.sort(key=lambda r: r.get("freq") != freq)
    return {"total": len(local), "sites": local[:MAX_MARKERS]}
