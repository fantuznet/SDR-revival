"""Pictures from weather satellites: a recorded pass is decoded when it is over.

The scheduler records a pass of a satellite, or a broadcast of one that stands still
(scheduler.py; weathersats.py knows what each of them sends). Afterwards one background
worker, on the computer's spare time,

  1. cuts the recording down to the satellite's channel (`sdrdsp reduce`):
     SatDump found nothing in a real 2.5 MS/s recording and 1680 frames in the
     same one after this (GitHub issue 367). The satellite's signal is moved to
     the middle on the way, where SatDump does not lose it (issue 407). The wide
     signals at 1.7 GHz go to SatDump as they are: with made-up signals it needed
     the same strength either way;
  2. runs SatDump on that, if it is installed;
  3. leaves the pictures in SDR_DATA/satellites/<time>_<satellite>/ with a
     pass.json, and shows them on the Decoders page.

A satellite schedule decides with `decode:`

    decode: false                   # only record
    decode: {keep: reduced}         # then delete the full recording
    decode: {keep: frames}          # delete the recording, keep the frames SatDump got
    decode: {pipeline: meteor_m2-x_lrpt, freq: 137.1M, width: 120k}

The full recording stays unless `keep:` asks for something smaller. Then
it goes after a pass that gave a picture, by the rules of the clean-up panel
(recordings.py): not in its first 15 minutes, never when it is kept or annotated.

    GET  /api/satpictures                  passes, newest first, and what runs now
    GET  /api/satpictures/{id}/{number}    one picture
    GET  /api/satpictures/{id}/doppler     the Doppler curves (satdoppler.py)
    POST /api/satpictures/{id}/decode      once more
    sdrbox satpictures [list]
    sdrbox satpictures decode RECORDING --satellite METEOR-M2-4
    sdrbox satpictures decode SOUND.wav --satellite NOAA-19 --time 2024-06-01T08:15Z
    sdrbox satpictures doppler [PASS or RECORDING]
    sdrbox satpictures orbit SATELLITE [--out FILE]

Passes of amateur satellites go the same way, with other decoders: satsignals.py.
"""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from itertools import islice
from pathlib import Path
from typing import Any

from . import fileio, oscompat, satobservations, weathersats
from .fileio import read_regular_bytes
from .processio import bounded_run
from .recordings import MIN_AGE_S, Recordings, RecordingsError, item_id
from .sdrdsp_jobs import default_python, default_repo_dir, recording_folder
from .units import parse_freq, parse_hz

log = logging.getLogger(__name__)

FOLDER = "satellites"
# The symbol rate of pipelines whose signal `sdrdsp reduce` keeps in the middle.
FOLLOWED = {"meteor_m2-x_lrpt": 72_000, "meteor_m2-x_lrpt_80k": 80_000}
# SatDump's carrier loop may then stay within 1 Hz. Free, it wanders off in a
# fade and often misses the signal afterwards. Only for a signal in the middle:
# one that is a few kHz off gives no frame at all with this.
HOLD = ["--costas_max_offset", "1"]
KEEP = ("full", "reduced", "frames")
# The names of the kinds of samples in SatDump.
FORMATS = {"ci16_le": "cs16", "ci8": "cs8", "cu8": "cu8", "cf32_le": "cf32"}
MIDDLE = 0.02  # a wide signal this near the middle, of the sample rate, needs no cutting
SOUND = "noaa_apt"  # decoded from a sound file too
STAMPS = (  # the time in the name of a sound file
    re.compile(r"(20\d\d)[-_.]?([01]\d)[-_.]?([0-3]\d)[-_T. ]{0,3}([0-2]\d)[-_:.]?([0-5]\d)"
               r"[-_:.]?([0-5]\d)?(?!\d)"),
)  # fmt: skip
ID = re.compile(r"^\d{8}T\d{6}Z_[a-z0-9][a-z0-9-]{0,60}\Z")
STAMP = re.compile(r"^(\d{8}T\d{6}Z)_")
SUFFIX = ".sigmf-meta"
BYTES = {"ci16_le": 4, "ci8": 2, "cu8": 2, "cf32_le": 8}  # of one sample
CADU = 1024  # bytes of one frame in SatDump's .cadu file, unless weathersats.yaml says more
WAITING, REDUCING, DECODING = "waiting", "reducing", "decoding"
DONE, EMPTY, FAILED = "done", "empty", "failed"
RUNNING = (WAITING, REDUCING, DECODING)
REDUCE_S = 30 * 60
DECODE_S = 30 * 60
DECODE_WIDE_S = 3 * 3600  # a pass of MetOp is 30 GB
MAX_WAITING = 20  # passes in the queue; more than a day of them
MAX_PASSES = 100  # shown
MAX_PICTURES = 40  # of one pass
MAX_PICTURE_BYTES = 64 << 20
MAX_SCAN = 2000  # folders looked at
MAX_NOTE = 64 << 10  # bytes read of a pass.json
MAX_DOPPLER = 4 << 20  # and of its curves
LOG_TAIL = 32 << 10
TIDY_S = 60.0
TIDY_ALL_S = 3600.0  # every pass, not only the newest ones
KEEP_DAYS = 14  # recordings of amateur satellites, when /etc/sdr-box.conf says nothing
START_SLACK = timedelta(minutes=2)
PART_S = 60.0  # a second recording of a pass counts from this length: shorter is a failed start
INSTALL = "SatDump is not installed (component more-decoders)"


class PictureError(ValueError):
    pass


@dataclass(frozen=True)
class Decode:
    """How a pass is decoded."""

    pipeline: str
    freq: float | None = None  # the channel, when it is not the recording's centre
    width: float = 120e3
    keep: str = "full"


def pipeline_for(
    satellite: str, freq: float | None = None, at: datetime | None = None
) -> str | None:
    """What SatDump calls the signal of a satellite at this frequency and time."""
    sat = weathersats.find(satellite)
    link = weathersats.downlink(sat, freq, at) if sat and sat.state != "out" else None
    return link.service.pipeline if link else None


def parse(
    raw: Any, satellite: str, freq: float | None = None, at: datetime | None = None
) -> Decode | None:
    """A schedule's `decode:` for one satellite, recorded at `freq` from `at` on. None:
    only record."""
    if raw is False:
        return None
    if raw is not None and raw is not True and not isinstance(raw, dict):
        raise PictureError("decode: use true, false or a mapping")
    options = dict(raw) if isinstance(raw, dict) else {}
    if unknown := set(options) - {"pipeline", "freq", "width", "keep"}:
        raise PictureError(f"decode: unknown {', '.join(sorted(map(str, unknown)))}")
    channel = options.get("freq")
    try:
        channel = None if channel is None else float(parse_freq(channel))
    except (TypeError, ValueError) as exc:
        raise PictureError(f"decode: {exc}") from None
    pipeline = options.get("pipeline") or pipeline_for(satellite, channel or freq, at)
    if not pipeline:
        if raw is None:
            return None
        raise PictureError(f"decode: {satellite} needs a pipeline (a name from SatDump)")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}", str(pipeline)):
        raise PictureError(f"decode: bad pipeline {pipeline!r}")
    keep = options.get("keep", "full")
    if keep not in KEEP:
        raise PictureError(f"decode: keep must be {' or '.join(KEEP)}")
    known = weathersats.service(str(pipeline))
    try:
        width = float(parse_hz(options.get("width", known.width if known else 120e3)))
    except (TypeError, ValueError) as exc:
        raise PictureError(f"decode: {exc}") from None
    if not 1e3 <= width <= 20e6:
        raise PictureError("decode: width must be between 1k and 20M")
    return Decode(str(pipeline), channel, width, keep)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "pass"


def satdump() -> str | None:
    return shutil.which("satdump")


def gr_satellites() -> str | None:
    return shutil.which("gr_satellites")


def _keep_days() -> int:
    from .wear import conf_value

    try:
        return max(1, int(conf_value("IQ_RETENTION_DAYS", str(KEEP_DAYS))))
    except (OSError, ValueError):
        return KEEP_DAYS


def _brief(note: dict) -> dict:
    """A note without what no list shows."""
    out = dict(note)
    if links := note.get("downlinks"):
        out["downlinks"] = [{k: v for k, v in d.items() if k != "levels"} for d in links]
    if curves := note.get("doppler"):
        from .satdoppler import sentences

        out["doppler"] = [
            {k: t.get(k) for k in ("satellite", "expected", "freq", "every_s")} for t in curves
        ]
        if note.get("kind") != "signals":  # no page of its own for the curve
            out["curve"] = "; ".join(sentences(curves[0]))
    return out


def _files(note: dict | None) -> str:
    """The folder of a pass with its pictures."""
    return "signals" if (note or {}).get("kind") == "signals" else "satdump"


def _in_turn(fn: Callable) -> Callable:
    """One at a time reads or replaces a pass.json: Windows does not replace an open file."""

    @functools.wraps(fn)
    def turn(*args):
        with NOTES:
            return fn(*args)

    return turn


NOTES = threading.Lock()


@_in_turn
def _read(path: Path) -> dict | None:
    """A pass.json, or None if it is not one of ours."""
    try:
        with open(path, "rb") as f:
            got = json.loads(f.read(MAX_NOTE + 1))
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) and got.get("id") == path.parent.name else None


@_in_turn
def _write(folder: Path, note: dict) -> None:
    tmp = folder / "pass.json.tmp"
    tmp.write_text(json.dumps(note, indent=1) + "\n", encoding="utf-8")
    fileio.replace(tmp, folder / "pass.json")


def png_size(path: Path) -> tuple[int, int] | None:
    try:
        with open(path, "rb") as f:
            head = f.read(24)
    except OSError:
        return None
    if head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        return None
    return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")


def _title(name: str) -> str:
    """'msu_mr_rgb_MCIR_corrected_map.png' as a person would call it."""
    text = Path(name).stem
    text = re.sub(r"^[a-z]+_[a-z]+_(rgb_)?(?=\w)", "", text)
    return " ".join(text.replace("_", " ").split())


def pictures(folder: Path) -> list[dict]:
    """The PNG files SatDump wrote: finished pictures first, single channels last, and
    those of the cameras before those of the other instruments."""
    found = []
    camera = re.compile(r"avhrr|msu[-_]mr|msu[-_]gs", re.IGNORECASE)

    def other(path: Path) -> bool:
        return not camera.search(path.relative_to(folder).as_posix())

    for path in sorted(folder.rglob("*.png"), key=lambda p: (other(p), p))[:500]:
        if path.is_symlink() or not (size := png_size(path)):
            continue
        name = path.relative_to(folder).as_posix()
        stem = path.stem.lower()
        rank = (
            other(path),
            "_rgb_" not in stem,
            "corrected" not in stem,
            not stem.endswith("_map"),
            "false_color" in stem,
            name,
        )
        found.append((rank, {"file": name, "title": _title(name), "width": size[0],
                             "height": size[1], "bytes": path.stat().st_size}))  # fmt: skip
    return [p for _, p in sorted(found, key=lambda x: x[0])[:MAX_PICTURES]]


def frames(folder: Path, size: int = CADU) -> int | None:
    """Frames SatDump recovered. Its text says "Done!" with none as well."""
    files = [p for p in folder.glob("*.cadu") if not p.is_symlink()]
    return sum(p.stat().st_size for p in files) // size if files else None


def find_recordings(
    data: Path, station: str, label: str, start: datetime, end: datetime, *, recovery: bool = False
) -> list[Path]:
    """The .sigmf-meta files that began during a pass, the longest first."""
    start, end = start.astimezone(UTC), end.astimezone(UTC)
    days = {f"{t:%Y-%m-%d}" for t in (start - START_SLACK, start, end)}
    # record-iq.sh sorts by day; `sdrdsp record` by the name the run was given.
    folders = [data / "iq" / d for d in sorted(days)]
    names = (recording_folder(label),) if recovery else (recording_folder(label), station)
    folders += [data / "recordings" / name for name in dict.fromkeys(names)]
    found: list[tuple[int, Path]] = []
    for folder in folders:
        if recovery and any(fileio.is_link_or_junction(p) for p in (folder.parent, folder)):
            continue
        try:
            with os.scandir(folder) as entries:
                paths = [
                    Path(e.path)
                    for e in islice(entries, MAX_SCAN if recovery else None)
                    if e.name.endswith(f"_{label}{SUFFIX}") and e.is_file(follow_symlinks=False)
                ]
            for path in paths:
                stamp = STAMP.match(path.name)
                if not stamp:
                    continue
                try:
                    at = datetime.strptime(stamp[1], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
                except ValueError:
                    continue
                if not start - START_SLACK <= at < end:
                    continue
                try:
                    size = path.with_suffix(".sigmf-data").lstat().st_size
                except PermissionError:
                    if recovery:
                        raise
                    continue
                except OSError:
                    continue
                if size:
                    found.append((size, path))
                    if recovery and len(found) >= MAX_WAITING:
                        return [m for _, m in found]
        except PermissionError:
            if recovery:
                raise  # an inaccessible folder is not an empty one
        except OSError:
            continue
    return [path for _, path in sorted(found, key=lambda one: -one[0])]


def _sound(path: Path) -> tuple[float, float]:
    """(sample rate, seconds) of a .wav file."""
    try:
        with wave.open(str(path), "rb") as w:
            return float(w.getframerate()), w.getnframes() / w.getframerate()
    except (OSError, EOFError, wave.Error, ZeroDivisionError) as exc:
        raise PictureError(f"{path.name} is not a readable sound file: {exc}") from None


def _sound_began(path: Path, seconds: float) -> datetime:
    """The time in the file's name (UTC), else its date less its length."""
    for pattern in STAMPS:
        if m := pattern.search(path.stem):
            with contextlib.suppress(ValueError):
                return datetime(*(int(v or 0) for v in m.groups()), tzinfo=UTC)
    return datetime.fromtimestamp(path.stat().st_mtime - seconds, UTC)


def _kind(meta: Path) -> str:
    """How the samples of a recording are written."""
    try:
        with open(meta, "rb") as f:
            return str(json.loads(f.read((1 << 20) + 1))["global"]["core:datatype"])
    except (OSError, ValueError, KeyError, TypeError):
        raise PictureError(f"{meta.name} is not a readable recording") from None


def describe(meta: Path) -> tuple[float, float, datetime]:
    """(centre, sample rate, start) of a recording. A sound file has no centre: 0."""
    if meta.suffix.lower() == ".wav":
        rate, seconds = _sound(meta)
        return 0.0, rate, _sound_began(meta, seconds)
    try:
        with open(meta, "rb") as f:
            doc = json.loads(f.read((1 << 20) + 1))
        capture = doc["captures"][0]
        centre, rate = float(capture["core:frequency"]), float(doc["global"]["core:sample_rate"])
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        raise PictureError(f"{meta.name} is not a readable recording") from None
    try:
        at = datetime.fromisoformat(str(capture["core:datetime"]).replace("Z", "+00:00"))
        at = at if at.tzinfo else at.replace(tzinfo=UTC)
    except (KeyError, ValueError):
        at = datetime.fromtimestamp(meta.stat().st_mtime, UTC)
    return centre, rate, at.astimezone(UTC)


class Decoder:
    """Decodes one pass at a time; the dashboard's worker and the command share it."""

    def __init__(
        self,
        data: Path,
        python: str | None = None,
        sdrdsp_dir: str | os.PathLike | None = None,
        program: Callable[[], str | None] = satdump,
        gr_satellites: Callable[[], str | None] = gr_satellites,
    ):
        self.data = Path(data)
        self.root = self.data / FOLDER
        self.python = python or default_python()
        self.sdrdsp_dir = str(sdrdsp_dir or default_repo_dir())
        self.program = program
        self.gr_satellites = gr_satellites
        # For the Doppler curves (satdoppler.py): which satellites were up during a
        # recording, and who sends on which frequency. Both ask the internet.
        self.sky: Callable[[Path, int | None], dict] | None = None
        self.transmitters: Callable[[int], list[dict]] | None = None
        # For the wide signal of a weather satellite: its middle against its orbit.
        self.carrier: Callable[[str, dict, datetime, float], dict | None] | None = None
        self._proc: subprocess.Popen | None = None
        self._stopped = threading.Event()
        self._lock = threading.Lock()
        self._told: set[str] = set()  # passes whose full recording could not go
        self._tidied = 0.0  # when every pass was looked at

    # -- what is there -----------------------------------------------------
    def folder(self, rid: str) -> Path:
        if not ID.fullmatch(rid):
            raise PictureError("no such pass")
        return self.root / rid

    def note(self, rid: str) -> dict | None:
        self.folder(rid)  # an error if no pass can have this name
        name = self._there(rid)
        return _read(self.root / name / "pass.json") if name else None

    def _names(self) -> list[str]:
        try:
            with os.scandir(self.root) as it:
                return [e.name for e in it if ID.match(e.name) and e.is_dir(follow_symlinks=False)]
        except OSError:
            return []

    def passes(self, limit: int = MAX_PASSES) -> list[dict]:
        """Newest first. The names begin with the time."""
        out = []
        for name in sorted(self._names(), reverse=True)[:MAX_SCAN]:
            if note := _read(self.root / name / "pass.json"):
                out.append(note)
                if len(out) >= limit:
                    break
        return out

    def _there(self, rid: str) -> str | None:
        # Of the names that are there, not the one that was asked for.
        return next((n for n in self._names() if n == rid), None)

    def _name(self, rid: str) -> str:
        name = self._there(rid)
        if name is None:
            raise PictureError("no such pass")
        return name

    def doppler(self, rid: str) -> dict:
        """The Doppler curves of a pass."""
        path = self.root / self._name(rid) / "signals" / "doppler.json"
        try:
            return json.loads(read_regular_bytes(path, MAX_DOPPLER).data)
        except (OSError, ValueError):
            raise PictureError("this pass has no Doppler curve") from None

    def waterfall(self, rid: str) -> bytes:
        """The whole pass as a grey PNG, for the Doppler view."""
        path = self.root / self._name(rid) / "signals" / "doppler.png"
        try:
            return read_regular_bytes(path, MAX_DOPPLER).data
        except (OSError, ValueError):
            raise PictureError("this pass has no waterfall") from None

    def picture(self, rid: str, number: int) -> Path:
        """The path of a picture, from the pass's own list only."""
        name = self._name(rid)
        note = _read(self.root / name / "pass.json")
        listed = (note or {}).get("pictures") or []
        if not 0 <= number < len(listed):
            raise PictureError("no such picture")
        base = (self.root / name / _files(note)).resolve()
        path = (base / str(listed[number]["file"])).resolve()
        if not path.is_relative_to(base) or path.suffix != ".png" or not path.is_file():
            raise PictureError("no such picture")
        if path.stat().st_size > MAX_PICTURE_BYTES:
            raise PictureError("the picture is too large")
        return path

    # -- a new pass ----------------------------------------------------------
    def add(
        self,
        meta: Path,
        how: Decode | dict,
        satellite: str | None = None,
        extra: dict[str, str] | None = None,
        *,
        at: datetime | None = None,
        new_only: bool = False,
        **more: Any,
    ) -> dict:
        """Note a pass that waits for its decoding, and return the note. `extra` are
        files the decoding needs."""
        meta = Path(os.path.abspath(meta))
        at = at or describe(meta)[2]
        how = how if isinstance(how, dict) else asdict(how)
        rid = f"{at:%Y%m%dT%H%M%SZ}_{slug(satellite or how['pipeline'])}"
        folder = self.folder(rid)
        with contextlib.suppress(ValueError):
            meta = meta.relative_to(self.data.absolute())
        note = {
            "id": rid,
            "satellite": satellite,
            "time": at.isoformat(timespec="seconds"),
            **more,
            "recording": meta.as_posix(),
            "how": how,
            "state": WAITING,
            "frames": None,
            "pictures": [],
        }

        def save(target: Path) -> None:
            for name, text in (extra or {}).items():
                (target / name).write_text(text + "\n", encoding="utf-8")
            _write(target, note)

        if not new_only and folder.exists():
            save(folder)  # explicit re-decode
        else:
            # Publish the whole new pass together. A crash between plan.json
            # and pass.json must not leave a folder that blocks recovery.
            self.root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.root, prefix=".pass-") as tmp:
                staged = Path(tmp) / rid
                staged.mkdir()
                save(staged)
                staged.rename(folder)
        return note

    def recording(self, note: dict) -> Path:
        path = Path(str(note.get("recording") or ""))
        return path if path.is_absolute() else self.data / path

    # -- the work --------------------------------------------------------------
    def stop(self) -> None:
        self._stopped.set()
        with self._lock:
            proc = self._proc
        if proc is not None and proc.poll() is None:
            oscompat.signal_group(proc.pid, oscompat.SIGKILL, fallback=proc.kill)

    def _run(self, argv: list[str], timeout: float, stdout_limit: int = LOG_TAIL):
        """Run a helper after everything else on this computer. (result, last words)"""
        tail = bytearray()

        def words(_name: str, chunk: bytes) -> None:
            tail.extend(chunk[-LOG_TAIL:])
            del tail[:-LOG_TAIL]

        def start(cmd, **options):
            cmd, options = oscompat.low_priority(cmd, options)
            with self._lock:
                if self._stopped.is_set():
                    raise PictureError("stopped")
                self._proc = subprocess.Popen(cmd, **options)
                return self._proc

        env = dict(os.environ)
        if argv[0] == self.python:
            path = env.get("PYTHONPATH")
            env["PYTHONPATH"] = self.sdrdsp_dir + (os.pathsep + path if path else "")
        if not os.access(os.path.expanduser("~"), os.W_OK):
            env["HOME"] = str(self.root / ".home")  # SatDump keeps settings and orbits there
        try:
            got = bounded_run(
                argv,
                timeout,
                popen=start,
                cwd=str(self.root),
                env=env,
                stdout_limit=stdout_limit,
                stderr_limit=LOG_TAIL,
                stderr_tail=True,
                finish_on_overflow=True,
                overflow_error=False,
                on_output=words,
            )
        except FileNotFoundError:
            raise PictureError(f"{Path(argv[0]).name} not found") from None
        finally:
            with self._lock:
                self._proc = None
        if self._stopped.is_set():
            raise PictureError("stopped")
        text = re.sub(r"\x1b\[[0-9;]*m", "", tail.decode("utf-8", "replace"))
        if got.timed_out:
            raise PictureError(f"{Path(argv[0]).name} took longer than {timeout / 60:g} minutes")
        return got, text

    def decode(self, note: dict) -> dict:
        """Decode the pass and keep its note up to date. Errors end up in the note."""
        folder = self.folder(note["id"])
        note = {k: v for k, v in note.items() if k not in ("error", "saved")}
        began = time.monotonic()

        def step(state: str, **more: Any) -> None:
            note.update(state=state, since=round(time.time()), **more)
            _write(folder, note)

        try:
            if note.get("kind") == "signals":
                from . import satsignals

                satsignals.decode(self, note, folder, step)
            else:
                self._decode(note, folder, step)
        except (PictureError, OSError, KeyError, TypeError) as exc:
            if self._stopped.is_set():  # starts again with the service
                step(WAITING)
                return note
            step(FAILED, error=str(exc))
        finally:
            for name in (".reduced.sigmf-data", ".reduced.sigmf-meta", ".reduced.sigmf-data.part"):
                (folder / name).unlink(missing_ok=True)
            for name in (".satdump", ".signals"):
                shutil.rmtree(folder / name, ignore_errors=True)
        note["took_s"] = round(time.monotonic() - began)
        _write(folder, note)
        return note

    def _decode(self, note: dict, folder: Path, step: Callable[..., None]) -> None:
        program = self.program()
        if program is None:
            raise PictureError(INSTALL)
        how = Decode(**note["how"])
        meta = self.recording(note)
        if not meta.is_file():
            raise PictureError("the recording is gone")
        centre, rate, began = describe(meta)
        known = weathersats.service(how.pipeline)
        small = folder / ".reduced"
        work = folder / ".satdump"
        if meta.suffix.lower() == ".wav":
            argv = self._from_sound(note, meta, how)
            step(DECODING, seconds=round(_sound(meta)[1], 1))
        elif known and known.direct:
            argv = self._as_it_is(meta, how, known, centre, rate, small, step)
        else:
            reduced = self._reduce(meta, how, centre, small, step)
            doppler = self._carrier(note, reduced, began, how)
            step(DECODING, seconds=reduced["seconds"], doppler=doppler)
            argv = ["baseband", f"{small}.sigmf-data", "", "--samplerate"]
            argv += [f"{reduced['rate']:.0f}", "--baseband_format", "cs16"]
            if reduced.get("followed"):
                argv += HOLD
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir()
        argv[2] = str(work)
        limit = DECODE_WIDE_S if known and known.direct else DECODE_S
        got, words = self._run([program, how.pipeline, *argv], limit)
        (folder / "satdump.log").write_text(words, encoding="utf-8")
        shown, count = pictures(work), frames(work, known.frame if known else CADU)
        note.pop("warning", None)
        tuned = how.freq or centre
        hint = weathersats.elsewhere(str(note.get("satellite") or ""), how.pipeline, tuned or 0)
        if not shown and got.returncode:
            last = next((w for w in reversed(words.splitlines()) if w.strip()), "")
            why = f"SatDump ended with exit code {got.returncode}: {last}"[:300]
            if not count:
                raise PictureError(f"{why}. {hint}" if hint else why)
            note["warning"] = why  # it received something, and could not draw it
        elif not shown and not count and hint:
            note["warning"] = hint
        # Only now does an older result of this pass go.
        shutil.rmtree(folder / "satdump", ignore_errors=True)
        work.rename(folder / "satdump")
        cut = Path(f"{small}{SUFFIX}").is_file() and not meta.name.endswith(f"_reduced{SUFFIX}")
        if shown and how.keep == "frames" and count and meta.name.endswith(SUFFIX):
            note["full"] = note["recording"]
        elif shown and how.keep == "reduced" and cut:
            note["full"] = note["recording"]
            note["recording"] = self._keep_reduced(meta, small)
        step(DONE if shown else EMPTY, frames=count, pictures=shown)

    def _reduce(self, meta: Path, how: Decode, centre: float, small: Path, step) -> dict:
        """Cut the satellite's channel out of a recording. What sdrdsp says about it."""
        step(REDUCING)
        for old in (small.with_name(small.name + ".sigmf-data"), Path(f"{small}{SUFFIX}")):
            old.unlink(missing_ok=True)
        argv = [self.python, "-m", "sdrdsp", "reduce", str(meta), str(small), "--json"]
        argv += ["--width", f"{how.width:.0f}", "--offset", f"{(how.freq or centre) - centre:.0f}"]
        if baud := FOLLOWED.get(how.pipeline):
            argv += ["--follow", str(baud)]
        elif known := weathersats.service(how.pipeline):
            argv += ["--rate", f"{max(known.rate, 1.25 * how.width):.0f}"]
        got, words = self._run(argv, REDUCE_S)
        try:
            reduced = json.loads(got.stdout) if got.returncode == 0 else None
        except ValueError:
            reduced = None
        if reduced is None:
            why = words.strip().splitlines()[-1:] or [f"exit code {got.returncode}"]
            raise PictureError(f"could not reduce the recording: {why[0].removeprefix('error: ')}")
        return reduced

    def _as_it_is(self, meta, how, known, centre, rate, small, step) -> list[str]:
        """SatDump's arguments for a wide signal, which it reads straight from the recording."""
        if rate < known.rate:
            raise PictureError(
                f"{known.name} is {known.width / 1e6:.2g} MHz wide, and this recording has "
                f"{rate / 1e6:.3g} MS/s: record at {known.rate / 1e6:g} MS/s or more"
            )
        if abs((how.freq or centre) - centre) > MIDDLE * rate:
            reduced = self._reduce(meta, how, centre, small, step)
            data, rate, kind = f"{small}.sigmf-data", reduced["rate"], "ci16_le"
            step(DECODING, seconds=reduced["seconds"])
        else:
            kind = _kind(meta)
            if kind not in FORMATS:
                raise PictureError(f"SatDump does not read {kind} samples")
            data = str(meta.with_suffix(".sigmf-data"))
            size = Path(data).stat().st_size / BYTES[kind]
            step(DECODING, seconds=round(size / rate, 1))
        argv = ["baseband", data, "", "--samplerate", f"{rate:.0f}"]
        argv += ["--baseband_format", FORMATS[kind]]
        # The radios' own spike in the middle; an Airspy has none.
        return [*argv, "--dc_block"] if known.dc_block else argv

    @staticmethod
    def _from_sound(note: dict, path: Path, how: Decode) -> list[str]:
        """SatDump's arguments for a pass that was kept as sound, as NOAA's were."""
        if how.pipeline != SOUND:
            raise PictureError("only NOAA's APT can be decoded from sound: name the satellite")
        number = re.search(r"NOAA\D?(15|18|19)$", str(note.get("satellite") or ""))
        if not number:
            raise PictureError("which satellite was it? --satellite NOAA-15, NOAA-18 or NOAA-19")
        began = datetime.fromisoformat(note["time"])
        argv = ["audio_wav", str(path), "", "--satellite_number", number[1]]
        return [*argv, "--start_timestamp", f"{began.timestamp():.0f}"]

    def _carrier(self, note: dict, reduced: dict, began: datetime, how: Decode) -> list[dict]:
        """The curve of a weather satellite: how far off the radio's clock is. A pass that
        was followed before keeps what it had."""
        followed = reduced.get("followed") or {}
        if not followed.get("track") or self.carrier is None or not note.get("satellite"):
            return note.get("doppler") or []
        try:
            freq = how.freq or round(followed["centre"], -5)  # LRPT stays on whole 100 kHz
            got = self.carrier(str(note["satellite"]), followed, began, freq)
        except Exception as exc:  # no orbit, no internet: the picture is what counts
            log.warning("%s: no Doppler curve: %s", note["id"], exc)
            return note.get("doppler") or []
        return [got] if got else []

    def _keep_reduced(self, meta: Path, small: Path) -> str:
        """Put the small recording beside the full one, which may go later."""
        base = meta.name.removesuffix(SUFFIX) + "_reduced"
        for suffix in (".sigmf-data", SUFFIX):  # the description last: then the pair is complete
            shutil.move(f"{small}{suffix}", meta.with_name(base + suffix))
        new = meta.with_name(base + SUFFIX)
        with contextlib.suppress(ValueError):
            new = new.relative_to(self.data)
        return new.as_posix()

    def tidy(self, now: float | None = None) -> None:
        """Delete what the passes do not need any more: the full recording of one with
        `keep: reduced`, and that of an amateur satellite where nothing was heard or
        that is older than IQ_RETENTION_DAYS (a dozen a day would fill the disk)."""
        now = time.time() if now is None else now
        everything = time.monotonic() - self._tidied >= TIDY_ALL_S or not self._tidied
        if everything:
            self._tidied = time.monotonic()
        oldest = f"{datetime.fromtimestamp(now, UTC) - timedelta(days=_keep_days()):%Y%m%dT%H%M%SZ}"
        for note in self.passes(MAX_SCAN if everything else MAX_PASSES):
            drop = note.get("kind") == "signals"
            full = note.get("recording" if drop else "full")
            if not full or note.get("state") not in ((DONE, EMPTY, FAILED) if drop else (DONE,)):
                continue
            old = note.get("schedule") and note["id"] < oldest
            if drop and not (note.get("drop") or (old and not note.get("stays"))):
                continue
            path = self.data / full
            parts = Path(full).parts
            if not path.is_file() or parts[0] not in ("iq", "recordings"):
                continue
            data = path.with_suffix(".sigmf-data")
            with contextlib.suppress(OSError):
                if now - max(path.stat().st_mtime, data.stat().st_mtime) < MIN_AGE_S:
                    continue
            frames_only = full == note.get("recording")
            if not drop and not frames_only and not self.recording(note).is_file():
                continue  # the small one is gone: this is the only copy
            if (
                not drop
                and frames_only
                and not any((self.root / note["id"] / "satdump").glob("*.cadu"))
            ):
                continue  # and so it is here
            rel = "/".join(parts[1:]).removesuffix(SUFFIX)
            store = Recordings(self.data)
            choice = {"folders": [parts[0]], "ids": [item_id(parts[0], rel)]}
            try:
                plan = store.plan(**choice)
                if plan["count"] == 1:
                    got = store.delete(plan["token"], **choice)
                    if got["deleted"]:
                        note["saved"] = got["freed_bytes"]
                        note["drop"] = False
                elif plan["skipped"]["protected"]:
                    note["full"] = None  # kept or annotated by somebody
                    if drop:
                        note.update(drop=False, stays=True)
            except (OSError, RecordingsError) as exc:
                if note["id"] not in self._told:  # once, not every minute
                    self._told.add(note["id"])
                    log.warning("%s: the full recording stays: %s", note["id"], exc)
                continue
            _write(self.folder(note["id"]), note)


class Worker:
    """One thread that decodes what the scheduler recorded, one pass after another."""

    def __init__(self, decoder: Decoder):
        self.decoder = decoder
        self.pending = None
        self.history = satobservations.History()
        self.queue: deque[tuple[str, Any]] = deque()
        self._reserved: set[str] = set()
        self.changed = 0  # the panel reads the list again when this moves
        self.active: str | None = None
        self._wake = threading.Condition()
        self._stop = False
        self._thread: threading.Thread | None = None

    def put(self, kind: str, what: Any) -> None:
        with self._wake:
            if len(self.queue) + len(self._reserved) >= MAX_WAITING:
                # A queued decode already has a waiting note on disk. Drop
                # only a pass whose recording has yet to be indexed.
                for i, (queued, job) in enumerate(self.queue):
                    if queued == "pass":
                        del self.queue[i]
                        self.history.record(job[0], "queue_full")
                        break
                else:
                    if kind == "pass":
                        self.history.record(what[0], "queue_full")
                    return
            self.queue.append((kind, what))
            self._wake.notify()

    def retry(self, note: dict) -> bool:
        """Reserve space before writing WAITING, without blocking the scheduler on disk."""
        rid = note["id"]
        with self._wake:
            if (
                self._stop
                or rid == self.active
                or rid in self._reserved
                or ("decode", rid) in self.queue
                or len(self.queue) + len(self._reserved) >= MAX_WAITING
            ):
                return False
            self._reserved.add(rid)
        saved = False
        try:
            _write(self.decoder.folder(rid), {**note, "state": WAITING})
            saved = True
        finally:
            with self._wake:
                self._reserved.remove(rid)
                if saved:
                    self.queue.append(("decode", rid))
                    self.changed += 1
                    self._wake.notify()
        return True

    def start(self) -> None:
        # What a restart interrupted.
        for note in reversed(self.decoder.passes(MAX_WAITING)):
            if note.get("state") in RUNNING:
                self.put("decode", note["id"])
        self._thread = threading.Thread(target=self._loop, name="satellite pictures", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        with self._wake:
            self._stop = True
            self._wake.notify()
        self.decoder.stop()
        if self._thread:
            self._thread.join(5)

    def _recover(self) -> None:
        if self.pending is None:
            return
        for token in self.pending.previous:
            if self._stop:
                return
            try:
                if unfinished := self.pending.resume(token):
                    self.do("recover", unfinished)
                else:
                    self.pending.forget(token)
            except Exception:
                log.exception("cannot resume satellite recording %s", token)

    def _loop(self) -> None:
        self._recover()
        tidied = 0.0
        while True:
            with self._wake:
                if not self.queue and not self._stop:
                    self._wake.wait(TIDY_S)
                if self._stop:
                    return
                job = self.queue.popleft() if self.queue else None
            try:
                if job:
                    self.do(*job)
                if time.monotonic() - tidied >= TIDY_S:
                    tidied = time.monotonic()
                    self.decoder.tidy()
            except Exception:  # the next pass must still be decoded
                log.exception("satellite pictures")

    def do(self, kind: str, what: Any) -> None:
        if kind in ("pass", "recover"):
            run, how = what
            recover = kind == "recover"
            blocked = False
            found = find_recordings(
                self.decoder.data, run.station, run.label, run.start, run.end, recovery=recover
            )
            if recover:
                from . import satrecovery

                # A crash can occur between writing pass.json and retiring the
                # ticket. Never replace an existing pass, including a manual one.
                notes = []
                eligible = False
                for m in found:
                    seconds = satrecovery.eligible_seconds(self.decoder.data, m, run)
                    if seconds is None:
                        continue
                    eligible = True
                    _, _, at = describe(m)
                    satellite = run.satellite if isinstance(how, Decode) else how.satellite.name
                    folder = self.decoder.folder(f"{at:%Y%m%dT%H%M%SZ}_{slug(satellite)}")
                    if fileio.is_link_or_junction(folder) or (
                        folder.exists() and not (folder / "pass.json").is_file()
                    ):
                        log.warning("cannot recover %s over an unrecognized folder", folder)
                        blocked = True
                    elif not folder.exists():
                        notes.append(self._noted(m, run, how, recovered_s=seconds))
                if blocked:
                    self.history.record(run, "blocked")
                elif not eligible:
                    self.history.record(run, "not_recovered")
            elif found:
                notes = [self._noted(m, run, how) for m in (found[0], *self._parts(found[1:]))]
            else:
                log.warning("%s: no recording of %s found", run.schedule, run.satellite)
                self.history.record(run, "no_recording")
                notes = []
            # All waiting notes survive another restart before decoding.
            if self.pending is not None and not blocked:
                self.pending.forget(run.label)
        else:
            note = self.decoder.note(what)
            notes = [note] if note else []
        for note in notes:
            self.active = note["id"]
            self.changed += 1
            try:
                self.decoder.decode(note)
            finally:
                self.active = None
                self.changed += 1

    def _noted(self, meta: Path, run: Any, how: Any, *, recovered_s: float | None = None) -> dict:
        more = {
            "schedule": run.schedule,
            "max_elevation": run.max_elevation,
            "new_only": recovered_s is not None,
        }
        if capture := satobservations.capture(run, recovered_s=recovered_s):
            more["capture"] = capture
        if isinstance(how, Decode):
            north = run.northbound
            return self.decoder.add(meta, how, run.satellite, northbound=north, **more)
        from . import satsignals

        return satsignals.add(self.decoder, meta, how, **more)

    def _parts(self, metas: list[Path]) -> list[Path]:
        """Of the shorter recordings of a pass, those that are long enough and not noted yet."""
        from . import satsignals

        have = set()
        for note in self.decoder.passes():
            have.add(self.decoder.recording(note))
            have.add(self.decoder.data / str(note.get("full") or ""))
        out = []
        for meta in metas:
            with contextlib.suppress(PictureError):
                if meta not in have and satsignals.length(meta) >= PART_S:
                    out.append(meta)
        return out


def station_freq(manager: Any, run: Any) -> float | None:
    """Where the station of a run listens. It tells one signal of a satellite from another."""
    stations = getattr(getattr(manager, "config", None), "stations", None) or {}
    st = stations.get(run.station) if isinstance(stations, dict) else None
    freq = getattr(st, "freq", None)
    return float(freq) if freq else None


def carrier_of(config: Any, tle_file: str | None = None) -> Callable:
    """For Decoder.carrier: compares a wide signal's middle with the satellite's orbit."""

    def look(name: str, followed: dict, began: datetime, freq: float) -> dict | None:
        from . import satorbit, satpass
        from .scheduler import element_source

        place = (getattr(config, "sections", None) or {}).get("location")
        orbit = element_source(config, tle_file).orbits([name]).get(name) if place else None
        if orbit is None:
            return None
        got = satorbit.carrier(followed, orbit, satpass.Location.parse(place), began, freq)
        return {**got, "satellite": name} if got else None

    return look


def make_extension(args, config, manager):
    from .extensions import Extension

    class SatellitePictures(Extension):
        name = "satpictures"
        script = "satpictures.js"
        page = "decode"

        def __init__(self):
            settings = getattr(manager, "settings", None)
            data = Path(settings.data_dir) if settings else Path(".")
            self.demo = bool(getattr(settings, "demo", False))
            self.decoder = Decoder(
                data,
                getattr(settings, "sdrdsp_python", None),
                getattr(settings, "sdrdsp_dir", None),
            )
            self.worker = Worker(self.decoder)
            self._follow(config)

        def attach(self, m):
            if not self.demo:
                from .satrecovery import Pending

                self.worker.pending = Pending(self.decoder.data, m)
                m.subscribe("run_recording", self.worker.pending.started)
                m.subscribe("run_unstarted", self.worker.history.unstarted)
            m.subscribe("run_finished", self.finished)
            m.subscribe("reloaded", self._follow)
            m.subscribe("moved", self._follow)

        def _follow(self, config):
            """The place and the list of satellites, for the Doppler curves."""
            from . import satdoppler, satsignals
            from .scheduler import element_source

            if self.demo:
                return

            def sky(meta, norad):
                source = element_source(config, getattr(args, "tle_file", None))
                return satsignals.sky(config, source)(meta, norad)

            self.decoder.sky = sky
            self.decoder.transmitters = satdoppler.transmitters()
            self.decoder.carrier = carrier_of(config, getattr(args, "tle_file", None))

        def finished(self, run):
            """The scheduler ended a run (it holds its lock: only take a note)."""
            sch = getattr(manager, "scheduler", None)
            s = sch.by_name.get(run.schedule) if sch else None
            if s is None or not run.satellite or not run.label:
                return
            if s.tune:
                from . import satsignals

                how = satsignals.job(sch, s, run)
            else:
                how = parse(s.decode, run.satellite, station_freq(manager, run), run.start)
            if how:
                self.worker.put("pass", (run, how))
            elif not self.demo:
                self.worker.history.record(
                    run, "record_only" if s.decode is False else "no_decoder"
                )

        def start(self):
            if not self.demo:
                self.worker.start()

        def stop(self):
            self.worker.stop()

        def status(self):
            return {
                "active": self.worker.active,
                "changed": self.worker.changed + self.worker.history.changed,
            }

        def _schedules(self) -> list[str]:
            sch = getattr(manager, "scheduler", None)
            return [
                s.name
                for s in (sch.schedules if sch else [])
                if s.enabled
                and s.decode is not False
                and (s.tune or any(parse(s.decode, sat) for sat in s.satellites))
            ]

        def routes(self, app):
            from fastapi import HTTPException
            from fastapi.responses import FileResponse, Response

            @app.get("/api/satpictures")
            def overview():
                from . import satdoppler, satorbit

                notes = self.decoder.passes()
                return {
                    "satdump": self.decoder.program() is not None,
                    "schedules": self._schedules(),
                    "active": self.worker.active,
                    "passes": [_brief(n) for n in notes],
                    "observations": self.worker.history.recent(notes),
                    "radios": [satdoppler.radio_words(r) for r in satdoppler.across(notes)],
                    "weeks": satorbit.weeks(notes),
                }

            @app.get("/api/satpictures/{rid}/doppler")
            def doppler(rid: str):
                try:
                    return self.decoder.doppler(rid)
                except PictureError as exc:
                    raise HTTPException(404, str(exc)) from None

            @app.get("/api/satpictures/{rid}/doppler.png")
            def waterfall(rid: str):
                try:
                    return Response(self.decoder.waterfall(rid), media_type="image/png")
                except PictureError as exc:
                    raise HTTPException(404, str(exc)) from None

            @app.get("/api/satpictures/{rid}/{number}")
            def picture(rid: str, number: int):
                try:
                    path = self.decoder.picture(rid, number)
                except (PictureError, OSError):
                    raise HTTPException(404, "no such picture") from None
                return FileResponse(path, media_type="image/png")

            @app.post("/api/satpictures/{rid}/decode")
            def again(rid: str):
                try:
                    note = self.decoder.note(rid)
                except PictureError:
                    note = None
                if note is None:
                    raise HTTPException(404, "no such pass")
                if note.get("state") in RUNNING:
                    raise HTTPException(409, "this pass is being decoded")
                if not self.decoder.recording(note).is_file():
                    raise HTTPException(409, "the recording is gone")
                if note.get("kind") != "signals" and self.decoder.program() is None:
                    raise HTTPException(409, INSTALL)
                if not self.worker.retry(note):
                    raise HTTPException(409, "decoder busy or queue full; try again later")
                return {"ok": True}

    return SatellitePictures()


# -- command line --------------------------------------------------------------
def add_commands(sub) -> None:
    p = sub.add_parser(
        "satpictures", help="pictures, packets and beacons from recorded satellite passes"
    )
    ssub = p.add_subparsers(dest="satpictures_command")
    ls = ssub.add_parser("list", help="decoded passes, newest first")
    d = ssub.add_parser("decode", help="decode a recording of a satellite")
    d.add_argument("recording", help="the .sigmf-meta file, or the sound of a NOAA pass (.wav)")
    d.add_argument("--satellite", help="name of the satellite (else from the file name)")
    d.add_argument("--pipeline", help="SatDump pipeline (known for weather satellites)")
    d.add_argument("--freq", help="the channel, if it is not the recording's centre")
    d.add_argument("--width", help="width of the channel (default: that of the signal)")
    d.add_argument("--time", help="when a sound file began, e.g. 2024-06-01T08:15Z (else its name)")
    d.add_argument("--tle-file", help="amateur satellites: orbital elements instead of CelesTrak")
    c = ssub.add_parser(
        "doppler", help="which satellites a pass holds, how far off and how near they were"
    )
    c.add_argument("what", nargs="?", help="a pass of the list, or a recording's .sigmf-meta file")
    c.add_argument("--satellite", help="the satellite you expect in the recording")
    c.add_argument("--tle-file", help="orbital elements instead of CelesTrak")
    c.add_argument("--offline", action="store_true", help="do not ask SatNOGS who sends where")
    c.add_argument("--json", action="store_true")
    c.set_defaults(func=cmd_doppler)
    o = ssub.add_parser(
        "orbit", help="a better orbit of a satellite, from the Doppler curves of its passes"
    )
    o.add_argument("satellite", help="as the list of passes has it")
    o.add_argument("--out", metavar="FILE", help="write the corrected elements (TLE)")
    o.add_argument("--tle-file", help="the published elements, instead of CelesTrak")
    o.set_defaults(func=cmd_orbit)
    for q in (p, ls, d, c, o):
        q.add_argument("--data", help="data folder (default: SDR_DATA)")
    p.set_defaults(func=cmd_list)
    ls.set_defaults(func=cmd_list)
    d.set_defaults(func=cmd_decode)


def _data(args) -> Path:
    from .boxconf import data_dir

    return Path(args.data).absolute() if args.data else data_dir()


def summary(note: dict) -> str:
    if note.get("kind") == "signals":
        from . import satsignals

        return satsignals.summary(note)
    n = note.get("frames")
    seen = "" if n is None else f"{n} frame{'' if n == 1 else 's'}"
    if note["state"] == DONE:
        text = f"{len(note['pictures'])} pictures"
        return f"{text}, {seen}" if seen else text
    if note["state"] == EMPTY:
        text = "no picture" + (f", {seen}" if seen else "")
        return f"{text}. {note['warning']}" if note.get("warning") else text
    return note.get("error") or note["state"]


def cmd_list(args, out) -> int:
    from .cli import _table

    notes = Decoder(_data(args)).passes()
    if not notes:
        out.write("No pass decoded yet.\n")
        return 0
    rows = [["PASS", "SATELLITE", "MAX", "RESULT"]]
    for n in notes:
        up = n.get("max_elevation")
        rows.append([n["id"], n.get("satellite") or "", f"{up}°" if up else "", summary(n)])
    _table(rows, out)
    return 0


def _signals(args, decoder: Decoder, meta: Path, satellite: str | None) -> dict | None:
    """The note of a recording of an amateur satellite, None if it is none."""
    from . import config as cfg
    from . import satcatalog, satdoppler, satsignals
    from .scheduler import element_source

    try:
        path = Path(getattr(args, "config", None) or cfg.DEFAULT_PATH)
        # A PC without stations still gets to know which satellite is meant.
        conf = cfg.load(path) if path.exists() else cfg.parse({})
        work = satsignals.by_hand(conf, meta, satellite, args.tle_file)
        decoder.sky = satsignals.sky(conf, element_source(conf, args.tle_file))
        decoder.transmitters = satdoppler.transmitters()
    except (cfg.ConfigError, satcatalog.CatalogError) as exc:
        raise PictureError(str(exc)) from None
    return satsignals.add(decoder, meta, work) if work else None


def _carrier_by_hand(args) -> Callable | None:
    from . import config as cfg

    path = Path(getattr(args, "config", None) or cfg.DEFAULT_PATH)
    with contextlib.suppress(cfg.ConfigError, OSError):
        return carrier_of(cfg.load(path), args.tle_file) if path.exists() else None
    return None


def _time(text: str) -> datetime:
    try:
        at = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise PictureError(f"--time {text}: use e.g. 2024-06-01T08:15Z") from None
    return (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(UTC)


def _hz(text: str | None) -> float | None:
    try:
        return float(parse_freq(text)) if text else None
    except ValueError as exc:
        raise PictureError(f"--freq: {exc}") from None


def cmd_decode(args, out) -> int:
    meta = Path(args.recording)
    if meta.name.endswith(".sigmf-data"):
        meta = meta.with_suffix(SUFFIX)
    satellite = args.satellite
    found = weathersats.find(satellite) if satellite else weathersats.in_text(meta.name)
    satellite = found.name if found else satellite
    options = {"pipeline": args.pipeline, "freq": args.freq, "width": args.width}
    decoder = Decoder(_data(args))
    try:
        note, sound = None, meta.suffix.lower() == ".wav"
        centre, _, began = describe(meta)
        centre = centre or None  # the sound of a pass does not say its frequency
        if args.time:
            began = _time(args.time)
        pipeline = args.pipeline or (
            pipeline_for(satellite, _hz(args.freq) or centre, began) if satellite else None
        )
        if not pipeline and not sound:
            note = _signals(args, decoder, meta, satellite)
        if note is None:
            if not satellite and not args.pipeline:
                raise PictureError("name the satellite (--satellite) or a SatDump pipeline")
            how = parse({k: v for k, v in options.items() if v}, satellite or "", centre, began)
            note = decoder.add(meta, how, satellite, at=began)
        decoder.carrier = _carrier_by_hand(args)
        note = decoder.decode(note)
    except KeyboardInterrupt:
        decoder.stop()
        return 130
    except (PictureError, OSError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    out.write(f"{summary(note)}\n{decoder.folder(note['id'])}\n")
    return 0 if note["state"] == DONE else 1


def cmd_doppler(args, out) -> int:
    from . import satdoppler

    decoder = Decoder(_data(args))
    try:
        if not args.what:
            return _doppler_list(decoder, out)
        if ID.fullmatch(args.what):
            note = decoder.note(args.what)
            doc, began = decoder.doppler(args.what), str((note or {}).get("time"))
        else:
            doc, began = _doppler_of(args, decoder)
    except KeyboardInterrupt:
        decoder.stop()
        return 130
    except (PictureError, OSError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    if args.json:
        out.write(satdoppler.dumps(doc) + "\n")
        return 0
    start = datetime.fromisoformat(began).astimezone()

    def clock(s: float) -> str:
        return f"{start + timedelta(seconds=s):%H:%M:%S}"

    out.write(
        f"{doc['seconds']:.0f} s from {clock(0)}, compared with {doc['compared']} satellites "
        f"above the horizon (of {doc.get('known') or doc['compared']} known)\n"
    )
    for t in doc["tracks"]:
        first, *more = satdoppler.sentences(t, clock)
        out.write(f"\n{first}\n")
        for line in more:
            out.write(f"    {line}\n")
        seen = f"{t['moments']} times, {clock(t['first_s'])} to {clock(t['last_s'])}"
        out.write(f"    seen {seen}, the shift changed by {t['moved_hz'] / 1000:.1f} kHz\n")
        if others := t.get("others"):
            text = ", ".join(f"{name} {hz} Hz" for name, hz in others)
            out.write(f"    next best curves: {text} of scatter\n")
    if not doc["tracks"]:
        out.write("No signal that moves like a satellite.\n")
    return 0 if doc["tracks"] else 1


def _doppler_list(decoder: Decoder, out) -> int:
    from . import satdoppler, satorbit

    notes = decoder.passes()
    for n in notes:
        for t in n.get("doppler") or []:
            out.write(f"{n['id']}  {'; '.join(satdoppler.sentences(t))}\n")
    for radio in satdoppler.across(notes):
        out.write(f"{satdoppler.radio_words(radio)}\n")
    for row in satorbit.weeks(notes):
        if len(row["points"]) > 1:
            out.write(f"{row['satellite']}: {row['said']}\n")
    if not any(n.get("doppler") for n in notes):
        out.write("No pass with a Doppler curve yet.\n")
    return 0


def cmd_orbit(args, out) -> int:
    from . import config as cfg
    from . import satcatalog, satorbit, satpass
    from .scheduler import element_source

    decoder = Decoder(_data(args))
    try:
        path = Path(getattr(args, "config", None) or cfg.DEFAULT_PATH)
        conf = cfg.load(path) if path.exists() else cfg.parse({})
        sat = satcatalog.load(conf).find(args.satellite)
        name = sat.name if sat else args.satellite
        source = element_source(conf, args.tle_file)
        orbit = source.orbits([name]).get(name)
        if orbit is None:
            raise PictureError("; ".join(source.errors[:1]) or f"no orbital elements for {name}")
        place = satpass.Location.parse(conf.sections.get("location"))
        got = satorbit.correct(orbit, place, _seen(decoder, name, place))
    except (cfg.ConfigError, satcatalog.CatalogError, satpass.SatError, ValueError, OSError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    for line in satorbit.words(got):
        out.write(f"{line}\n")
    text = satorbit.tle(got.orbit)
    if args.out:
        Path(args.out).write_text(text, encoding="ascii")
        out.write(f"{args.out}: use it with --tle-file\n")
    else:
        out.write(f"\n{text}")
    return 0 if got.better else 1


def _seen(decoder: Decoder, name: str, place: Any) -> list:
    """The passes of a satellite with a curve, of the last two weeks and from this place."""
    from . import satorbit, satpass
    from .coverage import distance_km

    out = []
    oldest = datetime.now(UTC) - timedelta(days=satorbit.DAYS)
    for note in decoder.passes(MAX_SCAN):
        began = datetime.fromisoformat(str(note["time"]))
        if began < oldest or not any(t.get("satellite") == name for t in note.get("doppler") or []):
            continue
        with contextlib.suppress(PictureError, OSError, ValueError, KeyError, TypeError):
            doc = decoder.doppler(note["id"])
            orbits = decoder.folder(note["id"]) / "orbits.json"
            at = json.loads(orbits.read_text(encoding="utf-8")).get("place")
            if at and distance_km(at[0], at[1], place.lat, place.lon) > satpass.NEARBY_KM:
                continue
            if got := satorbit.seen(doc, name, began):
                out.append(got)
    return out


def _doppler_of(args, decoder: Decoder) -> tuple[dict, str]:
    """Measure and compare a recording; nothing is kept."""
    import tempfile

    from . import config as cfg
    from . import satcatalog, satdoppler, satpass, satsignals
    from .scheduler import element_source

    meta = Path(args.what)
    if meta.name.endswith(".sigmf-data"):
        meta = meta.with_suffix(SUFFIX)
    _, _, began = describe(meta)
    try:
        path = Path(getattr(args, "config", None) or cfg.DEFAULT_PATH)
        conf = cfg.load(path) if path.exists() else cfg.parse({})
        sat = satsignals.named(satcatalog.load(conf), meta, args.satellite)
        source = element_source(conf, args.tle_file)
        orbits = satsignals.sky(conf, source)(meta, sat.norad if sat else None)
    except (cfg.ConfigError, satcatalog.CatalogError, satpass.SatError) as exc:
        raise PictureError(str(exc)) from None
    if not orbits["curves"]:
        raise PictureError("; ".join(source.errors[:2]) or "no satellite was above the horizon")
    lookup = None if args.offline else satdoppler.transmitters()
    with tempfile.TemporaryDirectory() as folder:
        decoder.root = Path(folder)
        doc = satsignals.measure(decoder, meta, orbits, Path(folder) / "doppler.png", lookup)
    return doc, began.isoformat()
