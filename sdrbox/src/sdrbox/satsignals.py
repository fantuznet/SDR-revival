"""What amateur satellites sent: a recorded pass is decoded when it is over.

The scheduler tunes a station for each pass (`satellites: amateur`, scheduler.py)
and records it. Afterwards the worker of satpictures.py, on the computer's spare time,

  1. works out the Doppler shift through the recording from the satellite's orbit;
  2. runs `sdrdsp downlink` on it: pictures (SSTV), packets at 1200 and 9600 baud,
     Morse beacons. All of that is part of sdrbox;
  3. runs gr-satellites too, with a catalogue number or local USP profile, for
     telemetry that only it can read;
  4. measures the Doppler shift of everything that moves, and compares it with the
     orbits of all known satellites (satdoppler.py);
  5. leaves everything in SDR_DATA/satellites/<time>_<satellite>/signals/ with a
     pass.json beside it, shown on the Decoders page.

A schedule decides with `decode:`

    decode: false             # only record
    decode: {keep: heard}     # the usual: a recording without any signal is deleted
    decode: {keep: full}      # keep recordings without a signal too
    decode: {keep: none}      # delete every recording once it is decoded

After IQ_RETENTION_DAYS (/etc/sdr-box.conf, 14 days) the others go as well. All by the
rules of the clean-up panel (recordings.py): not in their first 15 minutes, never one
that somebody kept or annotated.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import fileio, satcatalog, satdoppler, satpass, satpictures
from .fileio import read_regular_bytes
from .satpictures import DECODING, DONE, EMPTY, SUFFIX, PictureError

log = logging.getLogger(__name__)

KIND = "signals"  # of a pass.json, and the folder of its files
KEEP = ("heard", "full", "none")
STEP_S = 5.0  # of the Doppler table: the shift changes by less than 1 kHz in it
AFTER_S = 60.0  # of the table beyond the planned end
LONGEST_S = 45 * 60.0  # what `sdrdsp downlink` reads
DECODE_S = 30 * 60
GR_S = 15 * 60
DOPPLER_S = 10 * 60
MAX_RESULT = 2 << 20  # bytes of its answer
MAX_ORBITS_JSON = 4 << 20
MAX_LEVELS = 120  # points of the signal's strength in pass.json
MAX_BEACONS = 40
MAX_TEXTS = 20  # readable packets in pass.json; packets.jsonl has all of them
MAX_PACKETS = 8 << 20  # bytes read of that
MAX_TELEMETRY = 1 << 20  # bytes kept of gr-satellites' words
BYTES = {"ci16_le": 4, "cf32_le": 8, "ci8": 2, "cu8": 2}


def parse(raw: Any) -> str | None:
    """The `decode:` of a schedule that tunes for each pass: what to keep. None: only record."""
    if raw is False:
        return None
    if raw is None or raw is True:
        return KEEP[0]
    if not isinstance(raw, dict):
        raise PictureError("decode: use true, false or a mapping")
    if unknown := set(raw) - {"keep"}:
        raise PictureError(
            f"decode: unknown {', '.join(sorted(map(str, unknown)))} (amateur satellites have keep)"
        )
    keep = raw.get("keep", KEEP[0])
    if keep is False:
        keep = "none"
    if keep not in KEEP:
        raise PictureError(f"decode: keep must be {', '.join(KEEP[:-1])} or {KEEP[-1]}")
    return keep


@dataclass(frozen=True)
class Job:
    """All that is needed to decode one pass, taken when it ends."""

    satellite: satcatalog.Satellite
    downlinks: tuple[satcatalog.Downlink, ...]
    orbit: satpass.Orbit
    location: satpass.Location
    keep: str = KEEP[0]


def job(
    scheduler: Any, schedule: Any, run: Any, *, orbit: satpass.Orbit | None = None
) -> Job | None:
    """For a run of a schedule that tunes for each pass."""
    keep = parse(schedule.decode)
    if keep is None:
        return None
    sat = satcatalog.load(scheduler.config).find(run.satellite)
    tuned = scheduler.tuning(run)
    orbit = orbit or (scheduler._orbits or {}).get(run.satellite)
    if sat is None or tuned is None or orbit is None or schedule.location is None:
        return None
    return Job(sat, tuned.downlinks, orbit, schedule.location, keep)


def by_hand(
    config: Any, meta: Path, name: str | None = None, tle_file: str | None = None
) -> Job | None:
    """For a recording that somebody names. None if it is no amateur satellite's.

    Without a name the file name tells it: it ends with the satellite's."""
    from .scheduler import element_source

    sat = named(satcatalog.load(config), meta, name)
    if sat is None:
        return None
    place = (getattr(config, "sections", None) or {}).get("location")
    if place is None:
        raise PictureError("the Doppler shift needs a `location:` in the stations file")
    middle, rate, at = satpictures.describe(meta)
    near = [
        d for d in sat.downlinks
        if abs(d.freq - middle) + d.freq * satcatalog.DOPPLER < rate / 2
    ]  # fmt: skip
    links = [d for d in near if d.on(at)] or near
    if not links:
        raise PictureError(f"{sat.name} sends nothing at {middle / 1e6:.3f} MHz")
    try:
        source = element_source(config, tle_file)
        orbit = source.orbits([sat.name]).get(sat.name)
    except satpass.SatError as exc:
        raise PictureError(str(exc)) from None
    if orbit is None:
        why = "; ".join(source.errors[:1]) or "none found"
        raise PictureError(f"no orbital elements for {sat.name}: {why}")
    return Job(sat, tuple(links), orbit, satpass.Location.parse(place), "full")


def named(
    catalog: satcatalog.Catalog, meta: Path, name: str | None = None
) -> satcatalog.Satellite | None:
    """The satellite somebody names, else the one whose name the file name ends with."""
    if name:
        return catalog.find(name)
    end = meta.name.removesuffix(SUFFIX).rpartition("_")[2]
    names = [(n, s) for s in catalog.satellites for n in s.names]
    return next((s for n, s in names if satpictures.slug(n) == end), None)


def length(meta: Path) -> float:
    """Seconds of a recording."""
    _, rate, _ = satpictures.describe(meta)
    try:
        kind = json.loads(read_regular_bytes(meta, 1 << 20).data)["global"]["core:datatype"]
        size = meta.with_suffix(".sigmf-data").stat().st_size
    except (OSError, ValueError, KeyError, TypeError):
        raise PictureError(f"{meta.name} is not a readable recording") from None
    return size / BYTES.get(str(kind), 4) / rate


def plan(work: Job, began: datetime, seconds: float) -> dict:
    """What `sdrdsp downlink --plan` reads."""
    steps = int(min(seconds, LONGEST_S) / STEP_S) + 2
    share = [
        round(work.orbit.doppler(work.location, began + timedelta(seconds=k * STEP_S)), 10)
        for k in range(steps)
    ]
    # A transmitter that only gr-satellites reads has no modes here: it is measured only.
    return {
        "doppler": {"step": STEP_S, "share": share},
        "downlinks": [d.to_plan() for d in work.downlinks],
    }


def add(decoder: satpictures.Decoder, meta: Path, work: Job, **more: Any) -> dict:
    """Note a pass that waits for its decoding, with its plan beside it."""
    _, _, began = satpictures.describe(meta)
    doc = plan(work, began, length(meta) + AFTER_S)
    usp = [round(d.freq) for d in work.downlinks if d.usp]
    grs = any("gr" in d.modes or "fsk" in d.modes or "afsk" in d.modes for d in work.downlinks)
    how = {
        "keep": work.keep,
        "norad": work.satellite.norad,
        "gr": grs or bool(usp),
        "usp": usp,
        "only_gr": all(d.modes == ("gr",) for d in work.downlinks),
    }
    return decoder.add(
        meta, how, work.satellite.name, kind=KIND, extra={"plan.json": json.dumps(doc)}, **more
    )


# -- the work ------------------------------------------------------------------------


def decode(
    decoder: satpictures.Decoder, note: dict, folder: Path, step: Callable[..., None]
) -> None:
    how = note["how"]
    meta = decoder.recording(note)
    if not meta.is_file():
        raise PictureError("the recording is gone")
    steps = folder / "plan.json"
    if not steps.is_file():
        raise PictureError("plan.json of this pass is gone")
    step(DECODING)
    work = folder / ".signals"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    curve = _doppler(decoder, note, folder, meta, work)
    program = decoder.gr_satellites() if how.get("gr") else None
    argv = [decoder.python, "-m", "sdrdsp", "downlink", str(meta), str(work)]
    argv += ["--plan", str(steps), "--json", *(["--keep-channel"] if program else [])]
    got, words = decoder._run(argv, DECODE_S, stdout_limit=MAX_RESULT)
    try:
        result = json.loads(got.stdout) if got.returncode == 0 else None
    except ValueError:
        result = None
    if not isinstance(result, dict):
        why = words.strip().splitlines()[-1:] or [f"exit code {got.returncode}"]
        raise PictureError(f"could not decode the recording: {why[0]}"[:300])
    heard = any(d["peak_db"] is not None for d in result["downlinks"])
    heard = heard or any(t.get("expected") for t in curve)
    telemetry = None
    if program:
        if heard:
            telemetry = _telemetry(decoder, program, how["norad"], work, result, how.get("usp", []))
        for name in result.get("channels") or []:
            for end in (SUFFIX, ".sigmf-data"):
                (work / Path(str(name)).name).with_suffix(end).unlink(missing_ok=True)
    shown = _shown(work, result)
    beacons = [b for d in result["downlinks"] for b in d["beacons"]]
    senders, texts = _packets(work / "packets.jsonl")
    read = bool(shown or result["packets"] or beacons or telemetry)
    # Only now does an older result of this pass go.
    shutil.rmtree(folder / KIND, ignore_errors=True)
    fileio.replace(work, folder / KIND)
    keep = how.get("keep", KEEP[0])
    step(
        DONE if read else EMPTY,
        seconds=result["seconds"],
        heard=heard or read,
        # The clean-up deletes the recording (satpictures.Decoder.tidy).
        drop=keep == "none" or (keep == "heard" and not heard and not read and not curve),
        pictures=shown,
        packets=result["packets"],
        senders=senders,
        texts=texts,
        beacons=[_beacon(b) for b in beacons[:MAX_BEACONS]],
        telemetry=telemetry or 0,
        # Not every reader is here: say so where only gr-satellites could have read it.
        needs_gr=bool(how.get("only_gr")) and program is None,
        usp=bool(how.get("usp")),
        usp_missing=bool(how.get("usp")) and program is None,
        downlinks=[_downlink(d) for d in result["downlinks"]],
        doppler=curve,
    )


# -- the Doppler shift -----------------------------------------------------------------


def _doppler(
    decoder: satpictures.Decoder, note: dict, folder: Path, meta: Path, work: Path
) -> list[dict]:
    """Measure the curves of a pass: the short form for its note, the long one in
    doppler.json. What goes wrong here must not cost the pass its decoding."""
    try:
        orbits = _orbits(decoder, note, folder, meta)
        doc = measure(decoder, meta, orbits, work / "doppler.png", decoder.transmitters)
        text = satdoppler.dumps(doc)
        (work / "doppler.json").write_text(text, encoding="utf-8")
        return satdoppler.brief(doc)
    except (PictureError, satpass.SatError, OSError, ValueError, KeyError, TypeError) as exc:
        if str(exc) == "stopped":
            raise
        log.warning("%s: no Doppler curve: %s", note["id"], exc)
        return []


def _orbits(decoder: satpictures.Decoder, note: dict, folder: Path, meta: Path) -> dict:
    """What orbits.json of this pass says. It is written once, while the orbits are new."""
    path = folder / "orbits.json"
    if path.is_file():
        return json.loads(read_regular_bytes(path, MAX_ORBITS_JSON).data)
    if decoder.sky is not None:
        doc = decoder.sky(meta, note["how"].get("norad"))
        path.write_text(satdoppler.dumps(doc), encoding="utf-8")
        return doc
    # The plan of the decoding has the curve of the expected satellite at least.
    doc = json.loads((folder / "plan.json").read_text(encoding="utf-8"))
    table, name = doc["doppler"], str(note.get("satellite"))
    share = [round(v / satdoppler.UNIT) for v in table["share"]]
    return {
        "start": 0.0,
        "step": table["step"],
        "own": name,
        "sends": {name: [d["freq"] for d in doc["downlinks"]]},
        "curves": [{"name": name, "share": share}],
    }


def measure(
    decoder: satpictures.Decoder,
    meta: Path,
    orbits: dict,
    picture: Path,
    lookup: satdoppler.Lookup | None = None,
) -> dict:
    argv = [decoder.python, "-m", "sdrdsp", "doppler", str(meta), "--json"]
    got, words = decoder._run(
        [*argv, "--picture", str(picture)], DOPPLER_S, stdout_limit=MAX_RESULT
    )
    try:
        looks = json.loads(got.stdout) if got.returncode == 0 else None
    except ValueError:
        looks = None
    if not isinstance(looks, dict):
        why = words.strip().splitlines()[-1:] or [f"exit code {got.returncode}"]
        raise PictureError(f"could not measure the recording: {why[0]}"[:300])
    return satdoppler.report(looks, orbits, lookup)


def sky(config: Any, source: satpass.ElementSource) -> Callable[[Path, int | None], dict]:
    """For Decoder.sky: which satellites were up during a recording."""

    def look(meta: Path, norad: int | None = None) -> dict:
        place = (getattr(config, "sections", None) or {}).get("location")
        if place is None:
            raise PictureError("the Doppler curves need a `location:` in the stations file")
        catalog = satcatalog.load(config)
        own = catalog.find(norad) if norad else None
        _, _, began = satpictures.describe(meta)
        where = satpass.Location.parse(place)
        return satdoppler.gather(source, catalog, where, began, length(meta), own)

    return look


def _shown(work: Path, result: dict) -> list[dict]:
    """The pictures, for the panel: whole ones first."""
    out = []
    for link in result["downlinks"]:
        for p in link["pictures"]:
            path = work / Path(str(p["file"])).name
            if not (size := satpictures.png_size(path)):
                continue
            at = str(p.get("at") or "")[11:19]
            part = "" if p["rows"] >= p["height"] else f", {p['rows']} of {p['height']} lines"
            out.append(
                {
                    "file": path.name,
                    "title": f"{p['mode']}{f' at {at} UTC' if at else ''}{part}",
                    "width": size[0],
                    "height": size[1],
                    "bytes": path.stat().st_size,
                    "share": round(p["rows"] / p["height"], 2),
                }
            )
    out.sort(key=lambda p: -p["share"])
    return out[: satpictures.MAX_PICTURES]


def _packets(path: Path) -> tuple[list[list], list[dict]]:
    """Who sent how many packets, and the first readable ones."""
    try:
        with open(path, "rb") as f:
            lines = f.read(MAX_PACKETS).decode("utf-8", "replace").splitlines()
    except OSError:
        return [], []
    count: Counter[str] = Counter()
    texts: list[dict] = []
    for line in lines:
        try:
            row = json.loads(line)
            count[str(row["src"])[:12]] += 1
            text = str(row["text"])[:160]
        except (ValueError, KeyError, TypeError):
            continue  # the last line, cut short
        if text and len(texts) < MAX_TEXTS and all(t["text"] != text for t in texts):
            texts.append({"at": row.get("at"), "src": str(row["src"])[:12], "text": text})
    return [list(c) for c in count.most_common(10)], texts


def _beacon(b: dict) -> dict:
    return {"at": b.get("at"), "wpm": b["wpm"], "db": b["db"], "text": str(b["text"])[:300]}


def _downlink(d: dict) -> dict:
    levels = d["levels"]
    every = -(-len(levels) // MAX_LEVELS) or 1
    return {
        "freq": d["freq"],
        "modes": d["modes"],
        "signal_s": d["signal_s"],
        "peak_db": d["peak_db"],
        "offset_hz": d["offset_hz"],
        "levels": [max(levels[k : k + every]) for k in range(0, len(levels), every)],
        "levels_step": d["levels_step"] * every,
    }


# -- gr-satellites ---------------------------------------------------------------------


def _usp_profile(norad: int, frequency: int) -> str:
    """SatYAML with fixed decoders only. Local telemetry, no upload destinations."""
    import yaml

    return yaml.safe_dump(
        {
            "name": f"USP {norad}",
            "norad": norad,
            "data": {"Telemetry": {"telemetry": "ax25"}},
            "transmitters": {
                f"USP {baud}": {
                    "frequency": frequency,
                    "modulation": "FSK",
                    "baudrate": baud,
                    "framing": "USP",
                    "data": ["Telemetry"],
                }
                for baud in (2400, 4800, 9600)
            },
        }
    )


def _telemetry(
    decoder: satpictures.Decoder,
    program: str,
    norad: int,
    work: Path,
    result: dict,
    usp: tuple[int, ...] | list[int] = (),
) -> int:
    """Read the corrected channels under a shared deadline and output budgets."""
    frames, said = 0, []
    remaining, text_left = MAX_PACKETS, MAX_TELEMETRY
    deadline = time.monotonic() + GR_S
    for k, name in enumerate((result.get("channels") or [])[:8]):
        seconds = deadline - time.monotonic()
        if seconds <= 0 or not remaining or not text_left:
            break
        meta = work / Path(str(name)).name
        data = meta.with_suffix(".sigmf-data")
        freq, rate, _ = satpictures.describe(meta)
        kss = work / f".gr{k}.kss"
        profile = work / f".gr{k}.yml"
        target = str(norad)
        try:
            if round(freq) in usp:
                profile.write_text(_usp_profile(norad, round(freq)), encoding="utf-8")
                target = str(profile)
            argv = [program, target, "--rawint16", str(data), "--samp_rate", f"{rate:.0f}"]
            argv += ["--iq", "--kiss_out", str(kss)]
            got, words = decoder._run(argv, seconds, stdout_limit=text_left)
            blob = (
                read_regular_bytes(kss, remaining).data
                if got.returncode == 0 and kss.is_file()
                else b""
            )
            remaining -= len(blob)
            if found := kiss_frames(blob):
                frames += found
                with open(work / "telemetry.kss", "ab") as f:
                    f.write(blob)
            message = (got.stdout or words) if found else words
        except (PictureError, OSError, fileio.FileBoundaryError) as exc:
            if str(exc) == "stopped":
                raise
            message = str(exc)
        finally:
            kss.unlink(missing_ok=True)
            profile.unlink(missing_ok=True)
        if message.strip():
            chunk = message.encode("utf-8")[:text_left]
            said.append(chunk.decode("utf-8", errors="ignore"))
            text_left = max(0, text_left - len(chunk) - 1)
    text = re.sub(r"\x1b\[[0-9;]*m", "", "\n".join(said))
    if text.strip():
        (work / "telemetry.txt").write_text(text, encoding="utf-8", newline="\n")
    return frames


def kiss_frames(blob: bytes) -> int:
    """Data frames in a KISS file. gr-satellites puts the time in frames of type 9."""
    # The delimiter ending a frame can also start the next. Ignore any
    # leading garbage and incomplete tail, without copying the packet log.
    count = 0
    start = blob.find(b"\xc0")
    while start >= 0:
        end = blob.find(b"\xc0", start + 1)
        if end - start > 2 and blob[start + 1] & 0x0F == 0:
            count += 1
        start = end
    return count


# -- words -----------------------------------------------------------------------------


def summary(note: dict) -> str:
    """One line about a pass, for the command line and the panel."""
    if note["state"] not in (DONE, EMPTY):
        return note.get("error") or note["state"]

    def some(n: int, one: str) -> str:
        return f"{n} {one}{'' if n == 1 else 's'}"

    also = [t.get("satellite") for t in note.get("doppler") or [] if not t.get("expected")]
    more = f"; also {' and '.join(n or 'an unknown satellite' for n in also[:3])}" if also else ""
    period = next(
        (t["every_s"] for t in note.get("doppler") or [] if t.get("expected") and t.get("every_s")),
        None,
    )
    if period:
        more += f"; bursts about every {period:g} s"
    if note.get("usp") and note.get("heard"):
        more += "; USP telemetry expected"
        if note.get("usp_missing"):
            more += " (gr-satellites unavailable)"
    parts = []
    if n := len(note.get("pictures") or []):
        parts.append(some(n, "picture"))
    if n := note.get("packets") or 0:
        parts.append(some(n, "packet"))
    if n := len(note.get("beacons") or []):
        parts.append(some(n, "Morse text"))
    if n := note.get("telemetry") or 0:
        parts.append(f"{some(n, 'frame')} from gr-satellites")
    if parts:
        return ", ".join(parts) + more
    if note.get("heard"):
        most = max(note.get("downlinks") or [{}], key=lambda d: d.get("signal_s") or 0)
        seconds = most.get("signal_s") or 0
        text = f"signal for {seconds:.0f} s" if seconds else "bursts along its Doppler curve"
        text += ", nothing decoded"
        return text + (": only gr-satellites reads it" if note.get("needs_gr") else "") + more
    return "no signal" + more
