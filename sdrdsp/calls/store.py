"""Recorded calls on the disk: one folder per day, one to three files per call.

    calls/2026-12-26/190233-438.51250-1.json   when, where, how long, how clean, why allowed
    calls/2026-12-26/190233-438.51250-1.dmr    the speech as received, piece by piece of 60 ms
    calls/2026-12-26/190233-438.51250-1.wav    the sound, once a voice decoder has made it

A TETRA call has .tetra in place of .dmr. A text message has only the .json, with the
text in it. Every call says until when it is kept. Past that it is not listed or played any
more. The recorder deletes it with `tidy`, and the oldest calls when the folder grows over
MAX_BYTES. While no recorder runs, `expire` deletes it: for `calls list` and the dashboard.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

from ..boxpaths import native, replace
from . import dmr, tetra
from .permit import Grant
from .texts import Text

FOLDER = "calls"
PIECE_S = 0.06  # of speech, in both systems
FORMATS = {  # by system: how its files begin, and the bytes of a piece
    "dmr": (b"SDRDMR1\n", 27),
    "tetra": (b"SDRTET1\n", tetra.RECORD_BYTES),
}
PARTS = (".wav", *(f".{system}" for system in FORMATS), ".json")
MAX_CALLS = 20_000
MAX_BYTES = 2 * 1024**3
MAX_JSON = 16_384  # a text of the longest length, in the widest characters, fits
MAX_SPEECH = 1024 * 1024  # about 37 minutes, over the longest piece
DAY = re.compile(r"\d{4}-\d\d-\d\d")
NAME = re.compile(r"\d{6}-\d+\.\d{5}-[1-4x](-\d{1,3})?")


class StoreError(ValueError):
    pass


def default_folder() -> Path:
    return Path(os.environ.get("SDR_DATA") or native("/srv/sdr")) / FOLDER


def _write(path: Path, data: bytes) -> None:
    """Whole or not at all, and not for everybody to read."""
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".new-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        with contextlib.suppress(OSError):  # not on every file system
            os.chmod(name, 0o640)
        replace(name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise


def pack(bursts: list[bytes | None], system: str = "dmr") -> bytes:
    """A byte that says whether the piece was heard, and the piece."""
    magic, size = FORMATS[system]
    return magic + b"".join(b"\x01" + b if b else bytes(1 + size) for b in bursts)


def unpack(data: bytes, system: str = "dmr") -> list[bytes | None]:
    magic, size = FORMATS[system]
    body, step = data[len(magic) :], 1 + size
    if not data.startswith(magic) or not body or len(body) % step:
        raise StoreError(f"not a recorded {system.upper()} call")
    return [body[i + 1 : i + step] if body[i] else None for i in range(0, len(body), step)]


def _name(home: Path, stem: str) -> str:
    """A name that is still free on this day."""
    name = stem
    for n in range(2, 1000):
        if not (home / f"{name}.json").exists():
            break
        name = f"{stem}-{n}"
    return name


def keep(
    folder: Path,
    call: dmr.Call | tetra.Call | Text,
    frequency_hz: float,
    began: float,
    grant: Grant,
    *,
    captured: float | None = None,
) -> dict:
    """Write one call or text. `began` is the time of its first burst (Unix time)."""
    day, clock = time.strftime("%Y-%m-%d %H%M%S", time.localtime(began)).split()
    home = Path(folder) / day
    home.mkdir(parents=True, exist_ok=True)
    name = _name(home, f"{clock}-{frequency_hz / 1e6:.5f}-{call.slot or 'x'}")
    about = {
        "version": 1,
        "id": f"{day}/{name}",
        "kind": "text" if isinstance(call, Text) else "speech",
        "system": call.system,
        "frequency_hz": round(frequency_hz),
        "slot": call.slot,
        "colour_code": call.colour_code,
        "start": round(began, 2),
        "allowed": {"kind": grant.kind, "who": grant.who, "reason": grant.reason},
        "until": round(began + grant.keep_s),
    }
    if captured is not None:
        about["capture_start"] = round(captured, 2)
    if isinstance(call, Text):
        about |= {"form": call.form, "text": call.text}
    else:
        about |= {
            "seconds": call.seconds,
            "missed_s": round(call.missed * PIECE_S, 2),
            "error_rate": round(call.error_rate, 4),
            "confirmed_clear": call.confirmed,
            "thrown_away_s": round(call.unconfirmed * PIECE_S, 2),
            "goes_on": call.more,
        }
        _write(home / f"{name}.{call.system}", pack(call.bursts, call.system))
    _write(home / f"{name}.json", json.dumps(about, ensure_ascii=False).encode())
    return about


def find(folder: Path, call_id: str) -> Path:
    """The .json of a call. Only names that `keep` gives, so that no path leaves the folder."""
    day, _, name = str(call_id).partition("/")
    if not DAY.fullmatch(day) or not NAME.fullmatch(name):
        raise StoreError("no such call")
    path = Path(folder) / day / f"{name}.json"
    if path.is_symlink() or not path.is_file():
        raise StoreError("no such call")
    return path


def read(path: Path) -> dict | None:
    """What a call's .json says, or None where it is not one."""
    try:
        with path.open("rb") as fh:
            raw = fh.read(MAX_JSON + 1)
        about = json.loads(raw) if len(raw) <= MAX_JSON else None
        float(about["until"]), float(about["start"]), about["id"], FORMATS[about["system"]]
    except (OSError, ValueError, TypeError, KeyError):
        return None
    return {**about, "sound": path.with_suffix(".wav").is_file()}


def speech(path: Path, system: str = "dmr") -> list[bytes | None]:
    with path.with_suffix(f".{system}").open("rb") as fh:
        data = fh.read(MAX_SPEECH + 1)
    if len(data) > MAX_SPEECH:
        raise StoreError("this call is too long")
    return unpack(data, system)


def paths(folder: Path) -> list[Path]:
    """The .json of every call, the newest first."""
    out: list[Path] = []
    with contextlib.suppress(OSError):
        days = sorted((d for d in Path(folder).iterdir() if DAY.fullmatch(d.name)), reverse=True)
        for day in days:
            if day.is_symlink() or not day.is_dir():
                continue
            out += sorted((p for p in day.glob("*.json") if NAME.fullmatch(p.stem)), reverse=True)
            if len(out) > 2 * MAX_CALLS:
                break
    return out


def past(about: dict, now: float | None = None) -> bool:
    """Whether the time is over for which a call may be kept."""
    return about["until"] <= (time.time() if now is None else now)


def listing(folder: Path, limit: int = 200, now: float | None = None) -> list[dict]:
    """The newest calls, without those past their time that nobody has deleted yet."""
    found = []
    for path in paths(folder):
        if len(found) >= limit:
            break
        if (about := read(path)) and not past(about, now):
            found.append(about)
    return found


def totals(folder: Path) -> dict:
    """How many calls there are, and how much room they take."""
    found = paths(folder)
    return {"total": len(found), "bytes": sum(map(_size, found)), "most_bytes": MAX_BYTES}


def delete(path: Path) -> None:
    """The .json goes last: while it is there, the call can be deleted again."""
    for suffix in PARTS:
        path.with_suffix(suffix).unlink(missing_ok=True)


def _size(path: Path) -> int:
    total = 0
    for suffix in PARTS:
        with contextlib.suppress(OSError):
            total += path.with_suffix(suffix).stat().st_size
    return total


def expire(folder: Path, now: float | None = None) -> int:
    """Delete the calls that are past their time, and nothing else, so that it can run beside
    the recorder. Returns how many. One that may not be deleted here stays (`listing`)."""
    gone = 0
    for path in paths(folder):
        if (about := read(path)) and past(about, now):
            with contextlib.suppress(OSError):
                delete(path)
                gone += 1
                path.parent.rmdir()  # its day, unless another call is in it
    return gone


def tidy(folder: Path, now: float | None = None, most: int = MAX_BYTES) -> int:
    """Delete what is past its time, and the oldest over the limits. Returns how many."""
    now = time.time() if now is None else now
    gone = total = kept = 0
    for path in paths(folder):
        about = read(path)
        size = _size(path)
        if about is None or past(about, now) or total + size > most or kept >= MAX_CALLS:
            delete(path)
            gone += 1
        else:
            total, kept = total + size, kept + 1
    with contextlib.suppress(OSError):
        for day in Path(folder).iterdir():
            if DAY.fullmatch(day.name) and not day.is_symlink():
                with contextlib.suppress(OSError):  # not empty
                    day.rmdir()
    return gone
