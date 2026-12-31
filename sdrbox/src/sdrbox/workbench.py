"""Capture workbench: "Wireshark for radio" on top of the stations.

    capture   a SigMF recording (sdrdsp record, record-iq.sh, any SigMF tool)
              with its metadata: radio, serial, gain, ppm, machine, versions
    run       one session of a station, with what it decoded:
              live    a station started on its radio (every start is a run)
              replay  the same station fed from a capture instead of the radio
    compare   two runs side by side: what both decoded, what only one did,
              how fast and how strong; two radios on the same band, or the
              same capture through two settings

    sdrbox captures list                    recordings under the data directory
    sdrbox captures show <capture>          metadata and annotations
    sdrbox replay <capture> --station aprs  run a station's decoder on it
    sdrbox runs list                        live and replay runs
    sdrbox runs compare 12 15               side by side
    sdrbox captures annotate <capture> --run 15
                                            write a run's decodes into the
                                            recording as SigMF annotations

Replays work for `run: sdrdsp` rx stations (signal and Morse events),
decoder stations that listen to FM audio (direwolf, multimon: sdrdsp
demodulates the recording at the station's frequency and pipes the audio
into the same decoder) and rtl_433 (it reads the samples itself). The
station's frequency must lie inside the recording. A replay never opens a
radio, so it runs next to live stations, as fast as the CPU allows unless
asked for real time. Decodes of a replay are stored under "<station>@replay"
so they never mix with live traffic.

The dashboard's Captures panel shows the same: a waterfall per capture
(computed by `sdrdsp waterfall`), decodes on top of it, replay buttons and
the run comparison.
"""

from __future__ import annotations

import contextlib
import hashlib
import heapq
import json
import math
import os
import secrets
import shlex
import sqlite3
import stat
import statistics
import subprocess
import threading
import time
from collections import Counter, OrderedDict, deque
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime
from functools import wraps
from pathlib import Path
from typing import Any, NamedTuple

import yaml

from . import __version__, boxconf, oscompat
from .extensions import Extension
from .processio import bounded_run
from .store import TEXT_PARSERS, Store, classify, line_parser

# SigMF datatype -> bytes per complex sample
BYTES_PER_SAMPLE = {
    "cf32_le": 8,
    "ci32_le": 8,
    "ci16_le": 4,
    "cu16_le": 4,
    "ci8": 2,
    "cu8": 2,
}
# The controller runs without GNU Radio. These are the one-sided channel
# filter cutoffs in sdrdsp.chains.MODES.
MODE_CUTOFF_HZ = {"wbfm": 100_000, "nbfm": 6500, "am": 4500, "iq": 20_000}
# rtl_433 -r <format>:<file>
RTL433_FORMATS = {"cu8": "cu8", "ci8": "cs8", "ci16_le": "cs16", "cf32_le": "cf32"}
REPLAY_DECODERS = ("direwolf", "multimon", "rtl_433")
MAX_REPLAYS = 2
STORE_PATIENCE_S = 60.0  # a replay can wait while another program writes to the message log
REPLAY_LINE_MAX = 64 << 10
REPLAY_READ_CHUNK = 4096
CAPTURE_META_MAX = 4 << 20
CATALOG_MAX_FILES = 1000
CATALOG_MAX_ENTRIES = 20_000
CATALOG_MAX_DIRS = 2048
CATALOG_MAX_DEPTH = 8
CATALOG_MAX_META_BYTES = 32 << 20
CATALOG_SCAN_SECONDS = 2.0
MAX_ANNOTATIONS = 20_000
MAX_COMPARE_MESSAGES = 20_000
MAX_COMPARE_TOLERANCE_S = 3600.0
COMPARE_JOBS = 2
MAX_RUN_VIEW_MESSAGES = 10_000
WATERFALL_MAX_ROWS = 2000
WATERFALL_MAX_BINS = 4096
WATERFALL_MAX_CELLS = 2_097_152
WATERFALL_JOBS = 2
WATERFALL_CACHE_ENTRIES = 16
WATERFALL_CACHE_BYTES = 16 << 20
WATERFALL_STDOUT_MAX = ((WATERFALL_MAX_CELLS + 2) // 3) * 4 + (64 << 10)
WATERFALL_STDERR_MAX = 64 << 10
# /api/status is built about once a second; it reuses the last catalogue
# count for this long instead of walking the capture folders every time.
STATUS_SCAN_S = 30.0
VOLATILE = {
    "t",
    "time",
    "level_db",
    "peak_db",
    "duration_s",
    "rssi",
    "snr",
    "noise",
    "freq_offset",
    "freq1",
    "freq2",
    "mod",
    "received",
}


class WorkbenchError(ValueError):
    pass


class _CatalogBusy(WorkbenchError):
    pass


class _MetadataBudgetExceeded(WorkbenchError):
    pass


class _MetadataReadBudget:
    """Conservative aggregate charge made after opening each metadata file."""

    def __init__(self, limit: int):
        self.limit = limit
        self.used = 0

    def reserve(self, size: int) -> None:
        if size > self.limit - self.used:
            raise _MetadataBudgetExceeded("capture catalogue metadata byte limit reached")
        self.used += size


# -- captures ------------------------------------------------------------------


def capture_id(meta_path: Path) -> str:
    return hashlib.sha1(str(meta_path.resolve()).encode()).hexdigest()[:12]


def _annotation_dirfd_available() -> bool:
    """Whether atomic annotation publication can stay relative to a held directory."""
    supported = getattr(os, "supports_dir_fd", set())
    needed = (os.open, os.stat, os.rename, os.unlink)
    return (
        os.name == "posix"
        and hasattr(os, "O_DIRECTORY")
        and hasattr(os, "O_NOFOLLOW")
        and all(fn in supported for fn in needed)
    )


def _same_annotation_file(before: os.stat_result, current: os.stat_result) -> bool:
    return (
        stat.S_ISREG(current.st_mode)
        and before.st_dev == current.st_dev
        and before.st_ino == current.st_ino
        and before.st_size == current.st_size
        and before.st_mtime_ns == current.st_mtime_ns
        and before.st_ctime_ns == current.st_ctime_ns
        and before.st_nlink == current.st_nlink == 1
    )


def _same_inode(before: os.stat_result, current: os.stat_result) -> bool:
    return (
        stat.S_ISREG(current.st_mode)
        and before.st_dev == current.st_dev
        and before.st_ino == current.st_ino
        and before.st_nlink == current.st_nlink == 1
    )


def _json_object_sized(
    path: Path, limit: int | None = None, budget: _MetadataReadBudget | None = None
) -> tuple[dict, int]:
    """Read one regular JSON object and report its actual bounded byte charge."""
    limit = CAPTURE_META_MAX if limit is None else limit
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        before = path.stat(follow_symlinks=False)
        if stat.S_ISLNK(before.st_mode):
            raise WorkbenchError(f"metadata {path} may not be a symbolic link")
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise WorkbenchError(f"metadata {path} must be a single-link regular file")
        fd = os.open(path, flags)
    except WorkbenchError:
        raise
    except OSError as exc:
        raise WorkbenchError(f"cannot read metadata {path}: {exc}") from None
    try:
        info = os.fstat(fd)
        if not _same_inode(before, info):
            raise WorkbenchError(f"metadata {path} changed while it was opened")
        if info.st_size > limit:
            raise WorkbenchError(f"metadata {path} exceeds the {limit}-byte limit")
        if budget is not None:
            budget.reserve(info.st_size)
        # With a catalogue budget, the fstat size is the reservation. Read at
        # most one byte beyond it so an in-place grow is detected without
        # allocating beyond the reserved amount.
        read_limit = limit if budget is None else min(limit, info.st_size)
        with os.fdopen(fd, "rb", closefd=False) as fh:
            raw = fh.read(read_limit + 1)
        if len(raw) > limit:
            raise WorkbenchError(f"metadata {path} exceeds the {limit}-byte limit")
        if budget is not None and len(raw) > info.st_size:
            raise _MetadataBudgetExceeded("capture catalogue metadata changed while reading")
        after = os.fstat(fd)
        if not _same_annotation_file(info, after):
            raise WorkbenchError(f"metadata {path} changed while it was read")
        value = json.loads(raw)
    except WorkbenchError:
        raise
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise WorkbenchError(f"invalid metadata {path}: {exc}") from None
    finally:
        os.close(fd)
    if not isinstance(value, dict):
        raise WorkbenchError(f"metadata {path} must contain a JSON object")
    return value, len(raw)


def _json_object(path: Path, limit: int | None = None) -> dict:
    """Read one regular, non-symlink JSON file through an explicit byte cap."""
    return _json_object_sized(path, limit)[0]


def describe(meta_path: Path) -> dict:
    """Catalogue entry of one recording, from its .sigmf-meta (never the samples)."""
    return _describe_sized(meta_path)[0]


def capture_seconds(size: int | None, datatype: str, rate: float | None) -> float | None:
    """Duration of complete complex samples in the data file alone."""
    bps = BYTES_PER_SAMPLE.get(datatype) if isinstance(datatype, str) else None
    if size is None or not bps or rate is None or rate <= 0:
        return None
    seconds = (size // bps) / rate
    return seconds if math.isfinite(seconds) else None


def _describe_sized(meta_path: Path, budget: _MetadataReadBudget | None = None) -> tuple[dict, int]:
    """Describe one capture and return its actual metadata bytes read."""
    raw, metadata_bytes = _json_object_sized(meta_path, budget=budget)
    g = raw.get("global", {})
    caps = raw.get("captures") or [{}]
    if (
        not isinstance(g, dict)
        or not isinstance(caps, list)
        or not caps
        or not isinstance(caps[0], dict)
    ):
        raise WorkbenchError(f"invalid SigMF structure in {meta_path}")
    data = meta_path.with_suffix(".sigmf-data")
    datatype = g.get("core:datatype", "")
    if not isinstance(datatype, str):
        raise WorkbenchError(f"invalid datatype in {meta_path}")
    try:
        rate = float(g.get("core:sample_rate") or 0)
        freq = float(caps[0].get("core:frequency") or 0)
    except (TypeError, ValueError, OverflowError):
        raise WorkbenchError(f"invalid numeric SigMF fields in {meta_path}") from None
    if isinstance(g.get("core:sample_rate"), bool) or not math.isfinite(rate) or rate <= 0:
        raise WorkbenchError(f"invalid sample rate in {meta_path}")
    if isinstance(caps[0].get("core:frequency"), bool) or not math.isfinite(freq):
        raise WorkbenchError(f"invalid frequency in {meta_path}")
    try:
        data_info = data.stat(follow_symlinks=False)
        size = data_info.st_size if stat.S_ISREG(data_info.st_mode) else 0
    except OSError:
        size = 0
    seconds = capture_seconds(size, datatype, rate)
    start = caps[0].get("core:datetime")
    if start is not None and not isinstance(start, str):
        raise WorkbenchError(f"invalid start time in {meta_path}")
    extra = {k.split(":", 1)[1]: v for k, v in g.items() if k.startswith("sdrbox:")}
    anns = raw.get("annotations") or []
    if not isinstance(anns, list):
        raise WorkbenchError(f"invalid SigMF annotations in {meta_path}")
    return {
        "id": capture_id(meta_path),
        "path": str(meta_path),
        "name": meta_path.name[: -len(".sigmf-meta")],
        "datatype": datatype,
        "sample_rate": rate,
        "frequency": freq,
        "low": freq - rate / 2,
        "high": freq + rate / 2,
        "start": start,
        "seconds": seconds,
        "bytes": size,
        "hw": g.get("core:hw", ""),
        "description": g.get("core:description", ""),
        "recorder": g.get("core:recorder", ""),
        "author": g.get("core:author", ""),
        "station": extra.get("station"),
        "sdrbox": extra,
        "segments": len(caps),
        "annotations": len(anns),
        "modified": meta_path.stat().st_mtime,
    }, metadata_bytes


class _FileIdentity(NamedTuple):
    device: int
    inode: int
    size: int
    modified: int
    changed: int


def _identity(info: os.stat_result) -> _FileIdentity:
    """Recognise replacement and in-place edits, including same-size writes."""
    return _FileIdentity(info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _sample_identity(meta: Path) -> _FileIdentity | None:
    try:
        info = meta.with_suffix(".sigmf-data").stat(follow_symlinks=False)
    except OSError:
        return None
    return _identity(info) if stat.S_ISREG(info.st_mode) else None


class Catalog:
    """Every .sigmf-meta under the capture folders, re-read only when it changes."""

    def __init__(self, dirs: Sequence[Path]):
        self.dirs = [Path(d) for d in dirs]
        self._cache: OrderedDict[Path, tuple[_FileIdentity, dict]] = OrderedDict()
        self._cache_bytes = 0
        self._by_id: dict[str, Path] = {}
        self._last_scan: float | None = None
        self._scan_lock = threading.Lock()
        self._lock = threading.Lock()
        self.partial = False
        self.reason: str | None = None
        self.stats: dict[str, int] = {
            "entries": 0,
            "dirs": 0,
            "invalid": 0,
            "metadata_bytes": 0,
        }

    def _candidates(
        self, deadline: float
    ) -> tuple[list[tuple[os.stat_result, Path]], set[str], int, int]:
        heap: list[tuple[int, str, os.stat_result, Path]] = []
        reasons: set[str] = set()
        entries = dirs = queued = 0
        stack = [(d, 0) for d in self.dirs if d.is_dir()]
        queued = len(stack)
        stop = False
        while stack and not stop:
            if time.monotonic() >= deadline:
                reasons.add(f"scan time limit {CATALOG_SCAN_SECONDS:g} s reached")
                break
            folder, depth = stack.pop()
            dirs += 1
            try:
                iterator = os.scandir(folder)
            except OSError:
                continue
            with iterator:
                for entry in iterator:
                    if time.monotonic() >= deadline:
                        reasons.add(f"scan time limit {CATALOG_SCAN_SECONDS:g} s reached")
                        stop = True
                        break
                    entries += 1
                    if entries > CATALOG_MAX_ENTRIES:
                        reasons.add(f"entry limit {CATALOG_MAX_ENTRIES} reached")
                        stop = True
                        break
                    if entry.name.startswith("."):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if depth >= CATALOG_MAX_DEPTH:
                                reasons.add(f"depth limit {CATALOG_MAX_DEPTH} reached")
                            elif queued >= CATALOG_MAX_DIRS:
                                reasons.add(f"directory limit {CATALOG_MAX_DIRS} reached")
                            else:
                                stack.append((Path(entry.path), depth + 1))
                                queued += 1
                            continue
                        if not entry.name.endswith(".sigmf-meta") or not entry.is_file(
                            follow_symlinks=False
                        ):
                            continue
                        # Windows DirEntry.stat() returns zero for st_nlink,
                        # st_dev and st_ino. Check the file itself so cached
                        # identities and the single-link guard both work.
                        path = Path(entry.path)
                        info = path.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    candidate = (info.st_mtime_ns, str(path), info, path)
                    if len(heap) < CATALOG_MAX_FILES:
                        heapq.heappush(heap, candidate)
                    else:
                        reasons.add(f"file limit {CATALOG_MAX_FILES} reached")
                        if candidate > heap[0]:
                            heapq.heapreplace(heap, candidate)
        return (
            [(info, path) for _, _, info, path in sorted(heap, reverse=True)],
            reasons,
            min(entries, CATALOG_MAX_ENTRIES),
            dirs,
        )

    def _discard(self, meta: Path) -> None:
        previous = self._cache.pop(meta, None)
        if previous is not None:
            self._cache_bytes -= previous[0].size

    def metadata_current(self, item: dict) -> bool:
        """Only cache a render if its metadata snapshot still identifies the file."""
        meta = Path(item["path"])
        with self._lock:
            hit = self._cache.get(meta)
        if hit is None or hit[1] is not item:
            return False
        try:
            st = meta.stat(follow_symlinks=False)
        except OSError:
            return False
        return stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and _identity(st) == hit[0]

    def _entry(
        self, meta: Path, st: os.stat_result, budget: _MetadataReadBudget | None = None
    ) -> dict:
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > CAPTURE_META_MAX:
            raise WorkbenchError("invalid capture metadata file")
        key = _identity(st)
        with self._lock:
            hit = self._cache.get(meta)
            if hit is not None:
                self._cache.move_to_end(meta)
        if hit and hit[0] == key:
            # A recorder can append samples without touching its metadata.
            samples = _sample_identity(meta)
            if hit[1]["bytes"] == (samples.size if samples else 0):
                # Charge the published view, even when no read was needed.
                if budget is not None:
                    budget.reserve(key.size)
                return hit[1]
        info, used = _describe_sized(meta, budget)
        if used != key.size or used > CATALOG_MAX_META_BYTES:
            return info
        with self._lock:
            self._discard(meta)
            while self._cache and (
                len(self._cache) >= CATALOG_MAX_FILES
                or self._cache_bytes + used > CATALOG_MAX_META_BYTES
            ):
                self._discard(next(iter(self._cache)))
            self._cache[meta] = (key, info)
            self._cache_bytes += used
        return info

    @contextlib.contextmanager
    def _reserve_scan(self):
        if not self._scan_lock.acquire(blocking=False):
            raise _CatalogBusy("capture catalogue scan in progress, retry shortly")
        try:
            yield
        finally:
            self._scan_lock.release()

    def scan(self) -> list[dict]:
        with self._reserve_scan():
            return self._scan()

    def indexed_paths(self) -> dict[Path, str]:
        """Join recording rows to the last bounded scan without reopening any files."""
        with self._lock:
            return {path.absolute(): cid for cid, path in self._by_id.items()}

    def _scan(self) -> list[dict]:
        out = []
        deadline = time.monotonic() + CATALOG_SCAN_SECONDS
        candidates, reasons, entries, dirs = self._candidates(deadline)
        invalid = 0
        budget = _MetadataReadBudget(CATALOG_MAX_META_BYTES)
        for st, meta in candidates:
            if time.monotonic() >= deadline:
                reasons.add(f"scan time limit {CATALOG_SCAN_SECONDS:g} s reached")
                break
            try:
                out.append(self._entry(meta, st, budget))
            except _MetadataBudgetExceeded:
                reasons.add(f"metadata byte limit {CATALOG_MAX_META_BYTES} reached")
                break
            except (OSError, WorkbenchError, ValueError, KeyError, TypeError):
                invalid += 1
                continue
        with self._lock:
            self._by_id = {item["id"]: Path(item["path"]) for item in out}
            self._last_scan = time.monotonic()
            for gone in set(self._cache).difference(self._by_id.values()):
                self._discard(gone)
            self.partial = bool(reasons)
            self.reason = "; ".join(sorted(reasons)) or None
            self.stats = {
                "entries": entries,
                "dirs": dirs,
                "invalid": invalid,
                "metadata_bytes": budget.used,
            }
        out.sort(key=lambda c: (c.get("start") or "", c["modified"]), reverse=True)
        return out

    def get(self, cid: str) -> dict | None:
        with self._lock:
            path = self._by_id.get(cid)
        if path is None:
            # Discover direct links on cold start. Repeated misses share a
            # bounded scan, refreshed by listing the catalogue or by status.
            with self._reserve_scan():
                if self._last_scan is None or time.monotonic() - self._last_scan >= STATUS_SCAN_S:
                    self._scan()
                path = self._by_id.get(cid)
            if path is None:
                return None
        try:
            # A renamed folder replaced by a symlink changes the resolved ID.
            if capture_id(path) != cid:
                return None
            item = self._entry(path, path.stat(follow_symlinks=False))
            return item if item["id"] == cid else None
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            return None

    def resolve(self, ref: str) -> dict:
        """A capture id, or a path to x.sigmf-meta / x.sigmf-data / x."""
        hit = self.get(ref)
        if hit:
            return hit
        if self.partial and not any(sep in ref for sep in ("/", "\\")):
            raise WorkbenchError(
                f"capture catalogue is partial ({self.reason}); refusing an unresolved id"
            )
        p = Path(ref).expanduser()
        for cand in (p, Path(str(p) + ".sigmf-meta"), p.with_suffix(".sigmf-meta")):
            if not cand.name.endswith(".sigmf-meta"):
                continue
            try:
                info = cand.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                return describe(cand)
        raise WorkbenchError(f"no capture {ref!r} (an id from `sdrbox captures list`, or a path)")


def full_meta(capture: dict) -> dict:
    return _json_object(Path(capture["path"]))


# -- run metadata --------------------------------------------------------------

_HOST: dict | None = None


def host() -> dict:
    global _HOST
    if _HOST is None:
        from .perf import host_info

        h = host_info()
        _HOST = {k: h.get(k) for k in ("os", "kernel", "arch", "cpu", "cores", "board", "commit")}
        _HOST["sdrbox"] = __version__
    return _HOST


def run_meta(manager: Any, station: str) -> dict:
    """What a run was made with: station settings, radio and machine."""
    st = manager.config.stations.get(station)
    meta: dict[str, Any] = {"host": host()}
    if st is None:
        return meta
    meta["station"] = {
        "run": st.run,
        "decoder": st.decoder,
        "freq": st.freq,
        "rate": st.rate,
        "gain": st.gain,
        "offset": st.offset,
        "extra": st.extra,
    }
    r = manager.resolved.get(st.device)
    if r is not None:
        dev = r.device
        meta["device"] = {
            "name": st.device,
            "driver": dev.driver if dev else r.spec.match.get("driver"),
            "serial": dev.serial if dev else r.spec.match.get("serial"),
            "label": dev.label if dev else "",
            "remote": dev.remote if dev else "",
            "ppm": r.spec.ppm,
            "clock": r.spec.clock,
            "options": r.spec.options,
        }
    return meta


def _device_source(meta: dict) -> str:
    dev = meta.get("device") or {}
    if not dev:
        return "?"
    return f"{dev.get('name')} ({dev.get('driver')}:{dev.get('serial') or '-'})"


# -- replay commands -------------------------------------------------------------


def _inside(st, capture: dict) -> None:
    if st.freq is None:
        raise WorkbenchError(f"station {st.name!r} has no frequency to pick out of the recording")
    margin = 6.25e3
    if not (capture["low"] + margin <= st.freq <= capture["high"] - margin):
        raise WorkbenchError(
            f"station {st.name!r} listens on {st.freq / 1e6:.4f} MHz, outside the recording "
            f"({capture['low'] / 1e6:.4f}-{capture['high'] / 1e6:.4f} MHz)"
        )


def replay_plan(st, capture: dict, settings: Any, realtime: bool = False) -> tuple[list[str], str]:
    """(argv, decoder) that runs station `st` on `capture` instead of its radio."""
    from . import commands, sdrdsp_jobs

    sdrdsp_rx = st.run == "sdrdsp" and st.extra.get("command") == "rx"
    if st.run == "sdrdsp" and not sdrdsp_rx:
        raise WorkbenchError(
            f"station {st.name!r}: only sdrdsp rx stations replay (this one is "
            f"{st.extra.get('command')})"
        )
    if not sdrdsp_rx and (st.run != "decoder" or st.decoder not in REPLAY_DECODERS):
        raise WorkbenchError(
            f"station {st.name!r} ({st.run} {st.decoder or ''}) cannot replay; replays work for "
            f"sdrdsp rx stations and the decoders {', '.join(REPLAY_DECODERS)}"
        )
    _inside(st, capture)
    path = capture["path"]
    prefix = ["env", f"PYTHONPATH={settings.sdrdsp_dir}", settings.sdrdsp_python, "-m", "sdrdsp"]
    if sdrdsp_rx:
        extra = {**st.extra, "source": f"file:{path}", "out": "null"}
        extra.pop("seconds", None)
        argv = sdrdsp_jobs.build(replace(st, extra=extra), None, None, settings)  # type: ignore[arg-type]
        if realtime:
            argv.append("--realtime")
        return argv, "sdrdsp"
    if st.decoder == "rtl_433":
        fmt = RTL433_FORMATS.get(capture["datatype"])
        if fmt is None:
            raise WorkbenchError(f"rtl_433 cannot read {capture['datatype']} samples")
        data = path[: -len(".sigmf-meta")] + ".sigmf-data"
        argv = [
            "rtl_433",
            "-r",
            f"{fmt}:{data}",
            "-s",
            str(int(capture["sample_rate"])),
            "-f",
            str(int(capture["frequency"])),
            *commands.RTL433_LEVEL,
            "-M",
            "time:off",
            "-M",
            "level",
            "-F",
            "json",
        ]
        return argv, "rtl_433"
    # FM audio decoders: sdrdsp demodulates, the decoder reads the audio as from rtl_fm.
    if st.decoder == "direwolf":
        out, consumer = oscompat.sample_out(), commands.direwolf_cmd(settings, 48000)
        volume = commands.DIREWOLF_VOLUME
    else:
        modes = st.extra.get("modes", ["POCSAG512", "POCSAG1200", "POCSAG2400"])
        flags = " ".join(f"-a {shlex.quote(m)}" for m in modes)
        out, consumer = oscompat.sample_out(22050), f"multimon-ng -t raw {flags} -"
        volume = ()
    rx = [*prefix, "rx", f"file:{path}", str(st.freq), "nbfm", *volume, "--out", out]
    if realtime:
        rx.append("--realtime")
    sdrdsp_jobs.assert_receive_only(rx)
    # fd 3 carries the audio; GNU Radio's own chatter on stdout goes to stderr.
    # dd regroups the audio into whole blocks: multimon-ng loses sync on odd reads.
    pipe = (
        f"{shlex.join(rx)}{oscompat.SAMPLE_REDIRECT} | dd bs=4096 iflag=fullblock status=none | "
        f"{consumer}"
    )
    return oscompat.shell_argv(pipe), st.decoder


def parse_output(line: str, decoder: str, parser=None) -> dict | None:
    """One decoder line to a message; parser: a store.line_parser() kept for the run."""
    line = line.strip()
    if not line:
        return None
    if line.startswith("{"):
        try:
            msg = json.loads(line)
        except ValueError:
            return None
        return msg if isinstance(msg, dict) else None
    parser = parser or TEXT_PARSERS.get(decoder)
    return parser(line) if parser else None


# -- replay runner -----------------------------------------------------------------

Popen = Callable[..., subprocess.Popen]


class _ReplayOutputOverflow(RuntimeError):
    pass


def _bounded_binary_lines(stream: Any, limit: int | None = None):
    """Yield decoded lines without ever asking the pipe for an unbounded line."""
    limit = REPLAY_LINE_MAX if limit is None else limit
    pending = bytearray()
    read = getattr(stream, "read1", stream.read)
    while True:
        chunk = read(REPLAY_READ_CHUNK)
        if isinstance(chunk, str):
            chunk = chunk.encode()
        if not chunk:
            if pending:
                if len(pending) > limit:
                    raise _ReplayOutputOverflow(f"child output line exceeds {limit} bytes")
                yield pending.decode(errors="replace")
            return
        pending.extend(chunk)
        while True:
            newline = pending.find(b"\n")
            if newline < 0:
                break
            if newline > limit:
                raise _ReplayOutputOverflow(f"child output line exceeds {limit} bytes")
            raw = bytes(pending[:newline])
            del pending[: newline + 1]
            yield raw.decode(errors="replace")
        if len(pending) > limit:
            raise _ReplayOutputOverflow(f"child output line exceeds {limit} bytes")


class Replays:
    """Runs replays in the background; at most MAX_REPLAYS at once."""

    def __init__(self, store: Store, settings: Any, popen: Popen = subprocess.Popen):
        self.store = store
        self.settings = settings
        self.popen = popen
        self._procs: dict[int, subprocess.Popen] = {}
        self._stopping: set[int] = set()  # stop() asked: any exit code means "stopped"
        self._threads: dict[int, threading.Thread] = {}
        self._starting = 0
        self._lock = threading.Lock()

    def active(self) -> list[int]:
        with self._lock:
            return [i for i, t in self._threads.items() if t.is_alive()]

    def start(
        self, manager: Any, station: str, capture: dict, realtime: bool = False, wait: bool = False
    ) -> int:
        st = manager.config.stations.get(station)
        if st is None:
            raise WorkbenchError(f"unknown station {station!r}")
        with self._lock:
            active = sum(t.is_alive() for t in self._threads.values()) + self._starting
            if active >= MAX_REPLAYS:
                raise WorkbenchError(f"{MAX_REPLAYS} replays are already running; wait or stop one")
            # Reserve capacity while the plan and run record are built, without
            # exposing a pseudo run ID through active()/the status API.
            self._starting += 1
        reserved = True
        try:
            if self.settings.demo:
                from .commands import demo_command

                argv, decoder = demo_command(st, self.settings), st.decoder or "sdrdsp"
                argv = [*argv[:2], argv[2].replace("while True:", "for _ in range(3):")]
            else:
                argv, decoder = replay_plan(st, capture, self.settings, realtime)
            meta = run_meta(manager, station)
            meta.update(
                {
                    "capture": {
                        k: capture.get(k)
                        for k in (
                            "id",
                            "name",
                            "path",
                            "frequency",
                            "sample_rate",
                            "seconds",
                            "hw",
                            "sdrbox",
                        )
                    },
                    "realtime": realtime,
                    "command": argv,
                }
            )
            run_id = self.store.start_run("replay", station, capture["path"], meta)
            t = threading.Thread(
                target=self._run,
                args=(run_id, station, argv, decoder, capture),
                name=f"replay-{run_id}",
                daemon=True,
            )
            with self._lock:
                self._threads[run_id] = t
                try:
                    t.start()
                except BaseException:
                    self._threads.pop(run_id, None)
                    raise
                self._starting -= 1
                reserved = False
        except BaseException:
            with self._lock:
                if reserved:
                    self._starting -= 1
            raise
        if wait:
            t.join()
        return run_id

    def stop(self, run_id: int) -> bool:
        with self._lock:
            proc = self._procs.get(run_id)
        if proc is None or proc.poll() is not None:
            return False
        with self._lock:
            self._stopping.add(run_id)
        oscompat.signal_group(proc.pid, oscompat.SIGTERM)
        return True

    def _run(self, run_id: int, station: str, argv, decoder: str, capture: dict) -> None:
        label = f"{station}@replay"
        t0 = time.monotonic()
        errors: deque = deque(maxlen=30)
        kinds: Counter = Counter()
        batch: list = []
        state, code = "failed", None
        command, env = oscompat.direct(argv)
        try:
            proc = self.popen(
                command,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                **oscompat.GROUP,
            )
        except OSError as exc:
            self.store.end_run(run_id, "failed", {"error": str(exc)})
            with self._lock:
                self._threads.pop(run_id, None)
            return
        with self._lock:
            self._procs[run_id] = proc

        overflow: list[str] = []

        def fail_output(exc: Exception) -> None:
            message = str(exc)
            overflow.append(message)
            errors.append(message)
            oscompat.signal_group(proc.pid, oscompat.SIGKILL)

        def drain_err() -> None:
            try:
                for line in _bounded_binary_lines(proc.stderr):
                    errors.append(line.rstrip()[:300])
            except _ReplayOutputOverflow as exc:
                fail_output(exc)

        err_t = threading.Thread(target=drain_err, name=f"replay-stderr-{run_id}", daemon=True)
        err_t.start()
        lines = line_parser(decoder)  # Dire Wolf: the audio level before each frame
        try:
            try:
                for line in _bounded_binary_lines(proc.stdout):
                    msg = parse_output(line, decoder, lines)
                    if msg is None:
                        continue
                    kinds[classify(msg, None if decoder == "sdrdsp" else decoder)[0]] += 1
                    batch.append(
                        (label, msg, time.time(), None if decoder == "sdrdsp" else decoder)
                    )
                    if len(batch) >= 200:
                        self.store.add_many(batch, run_id=run_id, patience=STORE_PATIENCE_S)
                        batch = []
            except _ReplayOutputOverflow as exc:
                fail_output(exc)
            except sqlite3.Error as exc:
                batch = []  # tried for long enough
                fail_output(RuntimeError(f"cannot store the messages: {exc}"))
            code = proc.wait()
            err_t.join(5)
            with self._lock:
                asked = run_id in self._stopping
                self._stopping.discard(run_id)
            # Killed by stop(): SIGTERM on Linux (-15, or 143 through sh); on
            # Windows Ctrl-Break leaves 0xC000013A, so stop() itself is the record.
            if overflow:
                state = "failed"
            elif code == 0:
                state = "done"
            elif asked or code in (-15, 143):
                state = "stopped"
            else:
                state = "failed"
        finally:
            try:
                if batch:
                    self.store.add_many(batch, run_id=run_id, patience=STORE_PATIENCE_S)
            except sqlite3.Error as exc:
                state = "failed"
                errors.append(f"cannot store the last messages: {exc}")
            wall = time.monotonic() - t0
            seconds = capture.get("seconds") or 0
            stats = {
                "exit_code": code,
                "wall_s": round(wall, 3),
                "capture_s": seconds,
                "realtime_x": round(seconds / wall, 2) if seconds and wall else None,
                "kinds": dict(kinds),
                "log_tail": list(errors)[-10:],
            }
            try:
                self.store.end_run(run_id, state, stats, patience=STORE_PATIENCE_S)
            finally:
                with self._lock:
                    self._procs.pop(run_id, None)
                    self._threads.pop(run_id, None)


# -- comparing runs ------------------------------------------------------------------


def message_key(m: dict) -> str:
    """What makes two decodes 'the same packet', whatever the levels or timing."""
    data = m.get("data", {})
    if data.get("event") == "signal":
        return f"signal:{data.get('state')}"
    clean = {k: v for k, v in data.items() if k not in VOLATILE}
    return f"{m.get('kind')}:" + json.dumps(clean, sort_keys=True, default=str)


def _when(m: dict, run: dict, use_stream_time: bool) -> float:
    if use_stream_time and isinstance(m["data"].get("t"), int | float):
        return float(m["data"]["t"])
    if run["kind"] == "replay":
        return m["time"] - run["started"]
    return m["time"]


def _level(m: dict) -> float | None:
    d = m["data"]
    for k in ("peak_db", "level_db", "rssi", "snr"):
        if isinstance(d.get(k), int | float):
            return float(d[k])
    return None


def _summary(run: dict, msgs: list[dict], shared_s: float | None = None) -> dict:
    """shared_s: msgs are only those of that long, the time that another run ran too."""
    end = run["ended"] or time.time()
    dur = max(end - max(run["started"], run.get("deleted_to") or 0), 1e-9)
    if run["kind"] == "replay" and (run.get("stats") or {}).get("capture_s"):
        dur = float(run["stats"]["capture_s"])  # decodes per minute of signal, not of CPU time
    levels = [v for v in (_level(m) for m in msgs) if v is not None]
    return {
        "id": run["id"],
        "kind": run["kind"],
        "station": run["station"],
        "source": run["source"] if run["kind"] == "replay" else _device_source(run.get("meta", {})),
        "device": run.get("meta", {}).get("device"),
        "host": run.get("meta", {}).get("host"),
        "started": run["started"],
        "deleted_to": run.get("deleted_to"),  # decodes from before then are gone
        "seconds": round(dur, 1),
        "state": run["state"],
        "messages": len(msgs),
        "per_minute": round(len(msgs) / (shared_s or dur) * 60, 2),
        "kinds": dict(Counter(m["kind"] for m in msgs)),
        "median_level": round(statistics.median(levels), 1) if levels else None,
        "stats": run.get("stats", {}),
    }


def compare_runs(
    a: dict, a_msgs: list[dict], b: dict, b_msgs: list[dict], tolerance: float | None = None
) -> dict:
    """Match decodes of two runs; same content within `tolerance` seconds counts as common.

    Two replays: times are stream seconds ("t") when the decoder reports them,
    else ignored (the same recording, so order is enough). Two live runs:
    wall-clock times, 2 s apart at most, and only the time both ran counts, as far
    back as the message log still has the decodes of both.
    """
    if len(a_msgs) > MAX_COMPARE_MESSAGES or len(b_msgs) > MAX_COMPARE_MESSAGES:
        raise WorkbenchError(
            f"run comparison is limited to {MAX_COMPARE_MESSAGES} messages per run"
        )
    replays = a["kind"] == "replay" and b["kind"] == "replay"
    tolerance = (0.25 if replays else 2.0) if tolerance is None else float(tolerance)
    if not math.isfinite(tolerance) or not 0 <= tolerance <= MAX_COMPARE_TOLERANCE_S:
        raise WorkbenchError(
            f"tolerance must be finite and between 0 and {MAX_COMPARE_TOLERANCE_S:g} seconds"
        )
    if not replays and a["kind"] == "live" and b["kind"] == "live":
        gone = [run.get("deleted_to") or 0 for run in (a, b)]
        lo = max(a["started"], b["started"], *gone)
        hi = min(a["ended"] or time.time(), b["ended"] or time.time())
        a_msgs = [m for m in a_msgs if lo <= m["time"] <= hi]
        b_msgs = [m for m in b_msgs if lo <= m["time"] <= hi]
        overlap = max(0.0, hi - lo)
    else:
        overlap = None
    use_t = replays
    groups_a: dict[str, list[tuple[int, float | None]]] = {}
    groups_b: dict[str, list[tuple[int, float | None]]] = {}

    def group(messages, run, target):
        for i, message in enumerate(messages):
            stream_t = message["data"].get("t")
            when = (
                None
                if use_t and not isinstance(stream_t, int | float)
                else _when(message, run, use_t)
            )
            target.setdefault(message_key(message), []).append((i, when))

    group(a_msgs, a, groups_a)
    group(b_msgs, b, groups_b)
    matches: dict[int, int] = {}
    for key in groups_a.keys() | groups_b.keys():
        ga, gb = groups_a.get(key, []), groups_b.get(key, [])
        timed_a = sorted((t, i) for i, t in ga if t is not None)
        timed_b = sorted((t, i) for i, t in gb if t is not None)
        remaining_a = {i for _t, i in timed_a}
        remaining_b = {i for _t, i in timed_b}
        ia = ib = 0
        while ia < len(timed_a) and ib < len(timed_b):
            ta, ai = timed_a[ia]
            tb, bi = timed_b[ib]
            if ta < tb - tolerance:
                ia += 1
            elif tb < ta - tolerance:
                ib += 1
            else:
                matches[ai] = bi
                remaining_a.discard(ai)
                remaining_b.discard(bi)
                ia += 1
                ib += 1

        # A replay decode without stream time is an order-only wildcard. Pair
        # wildcards together first, then use them for otherwise-unmatched timed
        # decodes. Each message is still consumed at most once.
        wild_a = [i for i, t in ga if t is None]
        wild_b = [i for i, t in gb if t is None]
        paired_wild = min(len(wild_a), len(wild_b))
        for ai, bi in zip(wild_a[:paired_wild], wild_b[:paired_wild], strict=True):
            matches[ai] = bi
        left_a = wild_a[paired_wild:]
        left_b = wild_b[paired_wild:]
        for ai, bi in zip(left_a, sorted(remaining_b), strict=False):
            matches[ai] = bi
            remaining_b.discard(bi)
        for ai, bi in zip(sorted(remaining_a), left_b, strict=False):
            matches[ai] = bi
            remaining_a.discard(ai)

    matched_b = set(matches.values())
    common = [(a_msgs[i], b_msgs[matches[i]]) for i in sorted(matches)]
    only_a = [m for i, m in enumerate(a_msgs) if i not in matches]
    only_b = [m for i, m in enumerate(b_msgs) if i not in matched_b]
    kinds = sorted({m["kind"] for m in a_msgs} | {m["kind"] for m in b_msgs})
    by_kind = {
        k: {
            "a": sum(1 for m in a_msgs if m["kind"] == k),
            "b": sum(1 for m in b_msgs if m["kind"] == k),
            "common": sum(1 for x, _ in common if x["kind"] == k),
        }
        for k in kinds
    }
    deltas = [
        la - lb
        for x, y in common
        if (la := _level(x)) is not None and (lb := _level(y)) is not None
    ]

    def brief(m: dict) -> dict:
        return {
            "time": m["time"],
            "kind": m["kind"],
            "ident": m["ident"],
            "label": m["label"],
            "data": m["data"],
        }

    return {
        "a": _summary(a, a_msgs, overlap),
        "b": _summary(b, b_msgs, overlap),
        "overlap_s": round(overlap, 1) if overlap is not None else None,
        "tolerance_s": tolerance,
        "common": len(common),
        "only_a": len(only_a),
        "only_b": len(only_b),
        "by_kind": by_kind,
        "level_delta_db": round(statistics.median(deltas), 1) if deltas else None,
        "only_a_items": [brief(m) for m in only_a[:100]],
        "only_b_items": [brief(m) for m in only_b[:100]],
    }


def compare_text(res: dict) -> str:
    a, b = res["a"], res["b"]

    def row(label, va, vb):
        return f"| {label} | {va} | {vb} |"

    lines = [
        f"| | run {a['id']} | run {b['id']} |",
        "|---|---|---|",
        row("kind", a["kind"], b["kind"]),
        row("station", a["station"], b["station"]),
        row("source", a["source"], b["source"]),
        row("machine", (a.get("host") or {}).get("os", "-"), (b.get("host") or {}).get("os", "-")),
        row("seconds", a["seconds"], b["seconds"]),
        row("decodes", a["messages"], b["messages"]),
        row("per minute", a["per_minute"], b["per_minute"]),
        row("median level (dB)", a["median_level"] or "-", b["median_level"] or "-"),
        row("decoded only here", res["only_a"], res["only_b"]),
        row(
            "replay speed",
            f"{a['stats'].get('realtime_x') or '-'}x",
            f"{b['stats'].get('realtime_x') or '-'}x",
        ),
    ]
    for k, v in res["by_kind"].items():
        lines.append(row(f"{k} (common {v['common']})", v["a"], v["b"]))
    lines.append("")
    lines.append(
        f"Common decodes: {res['common']}"
        + (f", over {res['overlap_s']} s both were running" if res["overlap_s"] is not None else "")
    )
    for run in (a, b):
        if run["deleted_to"]:
            lines.append(
                f"Run {run['id']}: its decodes up to {_fmt_ts(run['deleted_to'])} are no longer "
                "in the message log, only later ones are compared"
            )
    if res["level_delta_db"] is not None:
        lines.append(
            f"Run {a['id']} hears common signals {res['level_delta_db']:+} dB vs run {b['id']}"
        )
    return "\n".join(lines) + "\n"


# -- annotations ------------------------------------------------------------------------


def _finite_number(value: Any) -> bool:
    try:
        return (
            isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)
        )
    except OverflowError:
        return False


def _frequency_edges(run: dict, data: dict) -> tuple[float, float] | None:
    """Keep the replay overlay and exported SigMF frequency edges identical."""
    freq = data.get("freq_hz", data.get("freq"))
    if not _finite_number(freq):
        return None
    for key in ("bandwidth_hz", "width_hz", "bw_hz"):
        width = data.get(key)
        if _finite_number(width) and width > 0:
            half = width / 2
            break
    else:
        station = run.get("meta", {}).get("station") or {}
        extra = station.get("extra", {})
        # replay_plan feeds both audio decoders from the NBFM receiver.
        audio = "nbfm" if station.get("decoder") in ("direwolf", "multimon") else None
        for mode in (data.get("mode"), extra.get("mode"), audio):
            if isinstance(mode, str) and mode.lower() in MODE_CUTOFF_HZ:
                half = MODE_CUTOFF_HZ[mode.lower()]
                break
        else:
            return None
    low, high = freq - half, freq + half
    if not (math.isfinite(low) and math.isfinite(high) and low < high):
        return None
    return low, high


def annotations_for(run: dict, msgs: list[dict], capture: dict) -> tuple[list[dict], int]:
    """SigMF annotations from a run's decodes that carry stream time ("t")."""
    rate = capture["sample_rate"]
    out, skipped = [], 0
    for m in msgs:
        d = m["data"]
        t = d.get("t")
        if not _finite_number(t):
            skipped += 1
            continue
        if d.get("event") == "signal" and d.get("state") == "open":
            continue  # the close event carries the duration
        duration = d.get("duration_s")
        if not _finite_number(duration) or duration < 0:
            duration = None  # decoder output is data: a bad field must not stop the write
        start = t - (duration or 0) if d.get("state") == "close" else t
        if not _finite_number(start * rate):
            skipped += 1
            continue
        ann = {
            "core:sample_start": max(0, round(start * rate)),
            "core:label": str(m.get("label") or d.get("text") or m.get("ident") or m["kind"])[:60],
            "core:comment": json.dumps(d, default=str)[:500],
            "core:generator": f"sdrbox {__version__}",
            "sdrbox:source": f"run:{run['id']}",
            "sdrbox:station": run["station"],
            "sdrbox:kind": m["kind"],
        }
        if duration is not None and _finite_number(duration * rate):
            ann["core:sample_count"] = round(duration * rate)
        edges = _frequency_edges(run, d)
        if edges is not None:
            ann["core:freq_lower_edge"], ann["core:freq_upper_edge"] = edges
        out.append(ann)
    return out, skipped


def write_annotations(capture: dict, anns: list[dict], source: str) -> int:
    path = Path(capture["path"])
    if len(anns) > MAX_ANNOTATIONS:
        raise WorkbenchError(f"at most {MAX_ANNOTATIONS} annotations may be written at once")
    try:
        before = path.stat(follow_symlinks=False)
        parent_before = path.parent.stat(follow_symlinks=False)
    except OSError as exc:
        raise WorkbenchError(f"cannot inspect metadata {path}: {exc}") from None
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise WorkbenchError(f"metadata {path} must be a single-link regular file")
    if not stat.S_ISDIR(parent_before.st_mode):
        raise WorkbenchError(f"metadata parent {path.parent} is not a directory")
    raw = _json_object(path)
    existing = raw.get("annotations") or []
    if not isinstance(existing, list) or not all(isinstance(a, dict) for a in existing):
        raise WorkbenchError("metadata annotations must be a list of objects")
    keep = [a for a in existing if a.get("sdrbox:source") != source]
    if len(keep) + len(anns) > MAX_ANNOTATIONS:
        raise WorkbenchError(f"metadata may contain at most {MAX_ANNOTATIONS} annotations")
    raw["annotations"] = sorted(keep + anns, key=lambda a: a.get("core:sample_start", 0))
    global_meta = raw.setdefault("global", {})
    if not isinstance(global_meta, dict):
        raise WorkbenchError("metadata global section must be an object")
    exts = global_meta.setdefault("core:extensions", [])
    if not isinstance(exts, list) or not all(isinstance(e, dict) for e in exts):
        raise WorkbenchError("metadata extensions must be a list of objects")
    if not any(e.get("name") == "sdrbox" for e in exts):
        exts.append({"name": "sdrbox", "version": "1.0.0", "optional": True})
    encoded = (json.dumps(raw, indent=2) + "\n").encode()
    if len(encoded) > CAPTURE_META_MAX:
        raise WorkbenchError(f"updated metadata exceeds the {CAPTURE_META_MAX}-byte limit")
    parent_fd = -1
    if _annotation_dirfd_available():
        parent_flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0) | os.O_NOFOLLOW
        try:
            parent_fd = os.open(path.parent, parent_flags)
        except OSError as exc:
            raise WorkbenchError(
                f"cannot safely open metadata parent {path.parent}: {exc}"
            ) from None
        parent_open = os.fstat(parent_fd)
        if (parent_open.st_dev, parent_open.st_ino) != (
            parent_before.st_dev,
            parent_before.st_ino,
        ):
            os.close(parent_fd)
            raise WorkbenchError(f"metadata parent {path.parent} changed while opening")

    def portable_parent() -> Path:
        try:
            current_parent = path.parent.stat(follow_symlinks=False)
        except OSError as exc:
            raise WorkbenchError(f"metadata parent {path.parent} changed: {exc}") from None
        if (
            path.parent.is_symlink()
            or not stat.S_ISDIR(current_parent.st_mode)
            or (current_parent.st_dev, current_parent.st_ino)
            != (parent_before.st_dev, parent_before.st_ino)
        ):
            raise WorkbenchError(f"metadata parent {path.parent} changed")
        return path.parent

    def entry_path(name: str) -> Path:
        return portable_parent() / name

    def entry_stat(name: str) -> os.stat_result:
        if parent_fd >= 0:
            return os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        return entry_path(name).stat(follow_symlinks=False)

    def entry_open(name: str, flags: int, mode: int) -> int:
        if parent_fd >= 0:
            return os.open(name, flags, mode, dir_fd=parent_fd)
        return os.open(entry_path(name), flags, mode)

    def entry_replace(source_name: str, destination_name: str) -> None:
        if parent_fd >= 0:
            os.replace(
                source_name,
                destination_name,
                src_dir_fd=parent_fd,
                dst_dir_fd=parent_fd,
            )
        else:
            os.replace(entry_path(source_name), entry_path(destination_name))

    def entry_unlink(name: str) -> None:
        if parent_fd >= 0:
            os.unlink(name, dir_fd=parent_fd)
        else:
            entry_path(name).unlink()

    tmp_name: str | None = None
    tmp_fd: int | None = None
    temporary: os.stat_result | None = None
    try:
        current = entry_stat(path.name)
        if not _same_annotation_file(before, current):
            raise WorkbenchError(f"metadata {path} changed while reading")
        for _ in range(32):
            candidate = f".sdrbox-ann-{secrets.token_hex(12)}.tmp"
            try:
                tmp_fd = entry_open(
                    candidate,
                    os.O_WRONLY
                    | os.O_CREAT
                    | os.O_EXCL
                    | getattr(os, "O_CLOEXEC", 0)
                    | getattr(os, "O_NOFOLLOW", 0),
                    stat.S_IMODE(before.st_mode),
                )
                tmp_name = candidate
                break
            except FileExistsError:
                continue
        if tmp_fd is None or tmp_name is None:
            raise WorkbenchError("cannot allocate a private annotation staging file")
        current_owner = os.fstat(tmp_fd)
        if (
            hasattr(os, "fchown")
            and hasattr(current_owner, "st_uid")
            and hasattr(before, "st_uid")
            and (current_owner.st_uid, current_owner.st_gid) != (before.st_uid, before.st_gid)
        ):
            os.fchown(tmp_fd, before.st_uid, before.st_gid)
        mode = stat.S_IMODE(before.st_mode)
        if hasattr(os, "fchmod"):
            os.fchmod(tmp_fd, mode)
        else:
            named = entry_stat(tmp_name)
            if not _same_inode(current_owner, named):
                raise WorkbenchError("annotation staging file was replaced")
            os.chmod(entry_path(tmp_name), mode)
        view = memoryview(encoded)
        while view:
            written = os.write(tmp_fd, view)
            if written <= 0:
                raise OSError("short write to annotation staging file")
            view = view[written:]
        os.fsync(tmp_fd)
        temporary = os.fstat(tmp_fd)
        named = entry_stat(tmp_name)
        if not _same_inode(temporary, named):
            raise WorkbenchError("annotation staging file was replaced")
        os.close(tmp_fd)
        tmp_fd = None
        current = entry_stat(path.name)
        if not _same_annotation_file(before, current):
            raise WorkbenchError(f"metadata {path} changed before publication")
        entry_replace(tmp_name, path.name)
        tmp_name = None
        installed = entry_stat(path.name)
        if not _same_inode(temporary, installed):
            raise WorkbenchError("published annotation metadata was replaced")
        if parent_fd >= 0:
            os.fsync(parent_fd)
    except WorkbenchError:
        raise
    except OSError as exc:
        raise WorkbenchError(f"cannot safely update metadata {path}: {exc}") from None
    finally:
        if tmp_fd is not None:
            temporary = os.fstat(tmp_fd)
            os.close(tmp_fd)
        if tmp_name is not None and temporary is not None:
            with contextlib.suppress(OSError, WorkbenchError):
                named = entry_stat(tmp_name)
                if _same_inode(temporary, named):
                    entry_unlink(tmp_name)
        if parent_fd >= 0:
            os.close(parent_fd)
    return len(raw["annotations"])


# -- waterfall ---------------------------------------------------------------------------

Runner = Callable[[Sequence[str], float], tuple[int, str, str]]


def annotate_from_run(capture: dict, store: Store, run_id: int) -> dict:
    """Write one run's decodes into the capture's SigMF annotations.

    Re-annotating the same run replaces its annotations. Answers how many were
    written, how many decodes had no stream time, and the file's new total."""
    run = store.run(run_id)
    if run is None:
        raise WorkbenchError(f"no run {run_id}")
    messages = store.run_messages(run_id, MAX_ANNOTATIONS + 1)
    if len(messages) > MAX_ANNOTATIONS:
        raise WorkbenchError(f"run has more than the {MAX_ANNOTATIONS} annotation limit")
    if run["deleted_to"]:
        # Writing what is left would take away the annotations of the rest.
        raise WorkbenchError(
            f"decodes of run {run_id} are no longer in the message log (too old, or deleted for "
            "room): replay the recording again. Annotations in the file stay as they are"
        )
    anns, skipped = annotations_for(run, messages, capture)
    total = write_annotations(capture, anns, f"run:{run_id}")
    return {"run": run_id, "written": len(anns), "skipped": skipped, "total": total}


def remove_run_annotations(capture: dict, run_id: int) -> dict:
    """Take one run's annotations out of the capture again (others stay)."""
    total = write_annotations(capture, [], f"run:{run_id}")
    return {"run": run_id, "written": 0, "skipped": 0, "total": total}


def _run(argv: Sequence[str], timeout: float) -> tuple[int, str, str]:
    """Share the control runner's group shutdown and bounded pipe readers."""
    try:
        result = bounded_run(
            argv,
            timeout,
            stdout_limit=WATERFALL_STDOUT_MAX,
            stderr_limit=WATERFALL_STDERR_MAX,
            stderr_tail=True,
        )
    except OSError as exc:
        return 1, "", str(exc)
    if result.error:
        detail = f"; stderr tail: {result.stderr}" if result.stderr.strip() else ""
        return 1, "", f"waterfall {result.error}{detail}"
    return result.returncode, result.stdout, result.stderr


def waterfall(
    capture: dict, settings: Any, rows=256, bins=512, start=0.0, seconds=None, runner: Runner = _run
) -> dict:
    argv = [
        "env",
        f"PYTHONPATH={settings.sdrdsp_dir}",
        settings.sdrdsp_python,
        "-m",
        "sdrdsp",
        "waterfall",
        capture["path"],
        "--rows",
        str(int(rows)),
        "--bins",
        str(int(bins)),
        "--start",
        str(float(start)),
    ]
    if seconds:
        argv += ["--seconds", str(float(seconds))]
    code, out, err = runner(argv, 120)
    if code != 0:
        raise WorkbenchError((err.strip().splitlines() or ["waterfall failed"])[-1][:300])
    return json.loads(out)


def waterfall_request(rows: int, bins: int, start: float, seconds: float | None) -> tuple:
    """Validate and normalise the public waterfall computation budget."""
    rows, bins = int(rows), int(bins)
    start = float(start)
    seconds = None if seconds is None else float(seconds)
    if not 1 <= rows <= WATERFALL_MAX_ROWS:
        raise WorkbenchError(f"rows must be between 1 and {WATERFALL_MAX_ROWS}")
    if not 16 <= bins <= WATERFALL_MAX_BINS:
        raise WorkbenchError(f"bins must be between 16 and {WATERFALL_MAX_BINS}")
    if rows * bins > WATERFALL_MAX_CELLS:
        raise WorkbenchError(f"rows * bins must not exceed {WATERFALL_MAX_CELLS}")
    if not math.isfinite(start) or start < 0:
        raise WorkbenchError("start must be a finite non-negative number")
    if seconds is not None and (not math.isfinite(seconds) or seconds <= 0):
        raise WorkbenchError("seconds must be a finite positive number")
    return rows, bins, start, seconds


# -- the extension -------------------------------------------------------------------------


def capture_dirs(manager: Any, config: Any = None) -> list[Path]:
    data = Path(manager.settings.data_dir)
    dirs = [data / "recordings"]
    conf = (getattr(config or manager.config, "sections", {}) or {}).get("workbench") or {}
    for d in conf.get("captures", []) or []:
        dirs.append(Path(str(d)).expanduser())
    return dirs


class WorkbenchExtension(Extension):
    name = "workbench"
    script = "workbench.js"
    page = "lab"

    def __init__(
        self,
        manager: Any,
        dirs: Sequence[Path],
        popen: Popen = subprocess.Popen,
        runner: Runner = _run,
    ):
        self.manager = manager
        self.catalog = Catalog(dirs)
        self.popen = popen
        self.runner = runner
        self._replays: Replays | None = None
        self._wf_cache: OrderedDict[tuple, tuple[dict, int]] = OrderedDict()
        self._wf_cache_bytes = 0
        self._wf_slots = threading.BoundedSemaphore(WATERFALL_JOBS)
        self._compare_slots = threading.BoundedSemaphore(COMPARE_JOBS)
        self._annotate_lock = threading.Lock()
        self._scanned: tuple[float, int] | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def store(self) -> Store | None:
        return getattr(self.manager, "message_store", None)

    @property
    def replays(self) -> Replays:
        if self._replays is None:
            if self.store is None:
                raise WorkbenchError("the message store is off (--no-store): runs need it")
            self._replays = Replays(self.store, self.manager.settings, self.popen)
        return self._replays

    # live runs
    def attach(self, manager: Any) -> None:
        self.manager = manager
        manager.capture_catalog = self.catalog
        if not hasattr(manager, "run_ids"):
            manager.run_ids = {}
        manager.subscribe("started", self.on_started)
        manager.subscribe("stopped", self.on_stopped)
        manager.subscribe("new_log", self.on_new_log)

    def on_new_log(self) -> None:
        """The message log began anew: so do the runs of what is on the air."""
        with self._lock:
            names = list(self.manager.run_ids)
            self.manager.run_ids.clear()
        jobs = self.manager.supervisor.jobs()
        for name in names:
            self.on_started(name, jobs.get(name))

    def on_started(self, station: str, job: Any = None) -> None:
        store = self.store
        if store is None:
            return
        self.on_stopped(station, state="restarted")
        meta = run_meta(self.manager, station)
        if job is not None:
            meta["command"] = job.argv
        run_id = store.start_run("live", station, _device_source(meta), meta)
        with self._lock:
            self.manager.run_ids[station] = run_id

    def on_stopped(self, station: str, state: str = "stopped") -> None:
        with self._lock:
            run_id = self.manager.run_ids.pop(station, None)
        if run_id is not None and self.store is not None:
            job = self.manager.supervisor.jobs().get(station)
            stats = {"restarts": job.restarts, "exit_code": job.exit_code} if job else {}
            self.store.end_run(run_id, state, stats)

    def tick(self) -> None:
        """Close live runs whose job ended on its own (a recording, a crash)."""
        jobs = self.manager.supervisor.jobs()
        with self._lock:
            names = list(self.manager.run_ids)
        for name in names:
            job = jobs.get(name)
            if job is None or job.state in ("finished", "failed", "stopped"):
                self.on_stopped(
                    name, state={"finished": "done"}.get(job.state, job.state) if job else "stopped"
                )

    def _loop(self) -> None:
        while not self._stop.wait(10):
            with contextlib.suppress(Exception):
                self.tick()

    def start(self) -> None:
        if self.store is not None:
            # Stations may autostart before the extensions do: keep their fresh runs.
            with self._lock:
                live = list(getattr(self.manager, "run_ids", {}).values())
            self.store.close_dangling_runs(keep=live)
        self._thread = threading.Thread(target=self._loop, name="workbench", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            names = list(self.manager.run_ids)
        for name in names:
            self.on_stopped(name)
        if self._replays:
            for run_id in self._replays.active():
                self._replays.stop(run_id)

    def scan(self) -> list[dict]:
        items = self.catalog.scan()
        with self._lock:
            self._scanned = (time.monotonic(), len(items))
        return items

    def status(self) -> dict:
        with self._lock:
            scanned = self._scanned
        busy = False
        count = scanned[1] if scanned is not None else 0
        if scanned is None or time.monotonic() - scanned[0] > STATUS_SCAN_S:
            try:
                count = len(self.scan())
            except _CatalogBusy:
                busy = True
        return {
            "captures": count,
            "capture_catalog_partial": busy or self.catalog.partial,
            "live_runs": dict(self.manager.run_ids),
            "replays": self._replays.active() if self._replays else [],
        }

    def replayable(self, capture: dict | None) -> list[dict]:
        out = []
        for st in self.manager.config.stations.values():
            try:
                if capture is not None:
                    replay_plan(st, capture, self.manager.settings)
                elif not (
                    (st.run == "sdrdsp" and st.extra.get("command") == "rx")
                    or (st.run == "decoder" and st.decoder in REPLAY_DECODERS)
                ):
                    raise WorkbenchError("cannot replay")
                out.append({"name": st.name, "ok": True, "freq": st.freq})
            except (WorkbenchError, ValueError) as exc:
                out.append({"name": st.name, "ok": False, "why": str(exc), "freq": st.freq})
        return out

    def routes(self, app: Any) -> None:
        from fastapi import Body, HTTPException

        def need_store() -> Store:
            if self.store is None:
                raise HTTPException(409, "the message store is off (--no-store)")
            return self.store

        def capture(cid: str) -> dict:
            try:
                c = self.catalog.get(cid)
            except _CatalogBusy as exc:
                raise HTTPException(429, str(exc), headers={"Retry-After": "1"}) from None
            if c is None:
                if self.catalog.partial:
                    raise HTTPException(
                        503,
                        f"capture catalogue is partial ({self.catalog.reason}); retry by path or "
                        "reduce the capture tree",
                    )
                raise HTTPException(404, f"no capture {cid}")
            return c

        @app.get("/api/captures")
        def list_captures():
            try:
                items = self.scan()
            except _CatalogBusy as exc:
                raise HTTPException(429, str(exc), headers={"Retry-After": "1"}) from None
            return {
                "dirs": [str(d) for d in self.catalog.dirs],
                "items": items,
                "partial": self.catalog.partial,
                "reason": self.catalog.reason,
                "scanned": self.catalog.stats,
            }

        @app.get("/api/captures/{cid}")
        def get_capture(cid: str):
            c = capture(cid)
            try:
                raw = full_meta(c)
            except WorkbenchError as exc:
                raise HTTPException(422, str(exc)) from None
            runs = []
            if self.store is not None:
                runs = [
                    r for r in self.store.runs(kind="replay", limit=500) if r["source"] == c["path"]
                ]
            return {**c, "meta": raw, "runs": runs, "stations": self.replayable(c)}

        @app.get("/api/captures/{cid}/waterfall")
        def get_waterfall(
            cid: str,
            rows: int = 256,
            bins: int = 512,
            start: float = 0.0,
            seconds: float | None = None,
        ):
            c = capture(cid)
            try:
                rows, bins, start, seconds = waterfall_request(rows, bins, start, seconds)
            except WorkbenchError as exc:
                raise HTTPException(422, str(exc)) from None
            # Annotations and Keep are metadata-only edits. The renderer reads
            # the samples plus just these three fields from SigMF metadata.
            identity = _sample_identity(Path(c["path"]))
            if identity is None:
                raise HTTPException(422, "capture has no regular sample file")
            key = (
                cid,
                identity,
                c["datatype"],
                c["sample_rate"],
                c["frequency"],
                rows,
                bins,
                start,
                seconds,
            )
            with self._lock:
                hit = self._wf_cache.get(key)
                if hit is not None:
                    self._wf_cache.move_to_end(key)
                    return hit[0]
            if not self._wf_slots.acquire(blocking=False):
                raise HTTPException(429, "waterfall computation budget is busy; retry shortly")
            try:
                # A request for the same key may have finished while this one
                # waited for a computation slot.
                with self._lock:
                    hit = self._wf_cache.get(key)
                    if hit is not None:
                        self._wf_cache.move_to_end(key)
                        return hit[0]
                try:
                    res = waterfall(
                        c, self.manager.settings, rows, bins, start, seconds, self.runner
                    )
                except (WorkbenchError, ValueError) as exc:
                    raise HTTPException(500, str(exc)) from None
                if _sample_identity(
                    Path(c["path"])
                ) != identity or not self.catalog.metadata_current(c):
                    # The renderer reopens both files. Never cache a moving target.
                    return res
                size = len(json.dumps(res, separators=(",", ":"), default=str).encode())
                with self._lock:
                    previous = self._wf_cache.pop(key, None)
                    if previous is not None:
                        self._wf_cache_bytes -= previous[1]
                    self._wf_cache[key] = (res, size)
                    self._wf_cache_bytes += size
                    while self._wf_cache and (
                        len(self._wf_cache) > WATERFALL_CACHE_ENTRIES
                        or self._wf_cache_bytes > WATERFALL_CACHE_BYTES
                    ):
                        _, (_, old_size) = self._wf_cache.popitem(last=False)
                        self._wf_cache_bytes -= old_size
                return res
            finally:
                self._wf_slots.release()

        @app.post("/api/captures/{cid}/replay")
        def post_replay(cid: str, body: dict = Body(default_factory=dict)):  # noqa: B008
            need_store()
            c = capture(cid)
            station = str(body.get("station") or "")
            try:
                run_id = self.replays.start(self.manager, station, c, bool(body.get("realtime")))
            except (WorkbenchError, ValueError) as exc:
                raise HTTPException(400, str(exc)) from None
            return {"run": run_id}

        @app.post("/api/captures/{cid}/annotate")
        def post_annotate(cid: str, body: dict = Body(default_factory=dict)):  # noqa: B008
            """Write (or with "remove": true take out) a replay run's decodes
            as the capture's SigMF annotations, as `captures annotate` does."""
            store = need_store()
            c = capture(cid)
            try:
                run_id = int(body.get("run"))
            except (TypeError, ValueError):
                raise HTTPException(422, "run must be a run number") from None
            run = store.run(run_id)
            if run is None:
                raise HTTPException(404, f"no run {run_id}")
            # Only a replay of this very recording has decode times that
            # line up with its samples; a live run's clock does not.
            if run["kind"] != "replay" or run["source"] != c["path"]:
                raise HTTPException(409, f"run {run_id} is not a replay of this recording")
            if run["state"] == "running":
                raise HTTPException(409, f"run {run_id} is still running")
            # One metadata rewrite at a time: two overlapping read-modify-
            # write cycles would lose one of them.
            if not self._annotate_lock.acquire(blocking=False):
                raise HTTPException(429, "another annotation write is in progress; retry shortly")
            try:
                if body.get("remove"):
                    return remove_run_annotations(c, run_id)
                return annotate_from_run(c, store, run_id)
            except WorkbenchError as exc:
                raise HTTPException(422, str(exc)) from None
            finally:
                self._annotate_lock.release()

        @app.get("/api/runs")
        def list_runs(station: str | None = None, kind: str | None = None, limit: int = 100):
            return {"items": need_store().runs(station, kind, limit)}

        @app.get("/api/runs/compare")
        def runs_compare(a: int, b: int, tolerance: float | None = None):
            store = need_store()
            ra, rb = store.run(a), store.run(b)
            if ra is None or rb is None:
                raise HTTPException(404, "no such run")
            if not self._compare_slots.acquire(blocking=False):
                raise HTTPException(429, "run comparison budget is busy; retry shortly")
            try:
                res = compare_runs(
                    ra,
                    store.run_messages(a, MAX_COMPARE_MESSAGES + 1),
                    rb,
                    store.run_messages(b, MAX_COMPARE_MESSAGES + 1),
                    tolerance,
                )
                return {**res, "text": compare_text(res)}
            except WorkbenchError as exc:
                raise HTTPException(422, str(exc)) from None
            finally:
                self._compare_slots.release()

        @app.get("/api/runs/{run_id}")
        def get_run(run_id: int, limit: int = 500):
            store = need_store()
            r = store.run(run_id)
            if r is None:
                raise HTTPException(404, f"no run {run_id}")
            items = store.run_messages(run_id, max(1, min(limit, MAX_RUN_VIEW_MESSAGES)))
            for item in items:
                if "t" in item["data"]:
                    item["freq_edges_hz"] = _frequency_edges(r, item["data"])
            return {**r, "items": items}

        @app.post("/api/runs/{run_id}/stop")
        def stop_run(run_id: int):
            if self._replays is None or not self._replays.stop(run_id):
                raise HTTPException(409, f"run {run_id} is not a running replay")
            return {"stopped": run_id}


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--no-workbench", action="store_true", help="no capture browser, replays or run history"
    )


def make_extension(args, config, manager) -> WorkbenchExtension | None:
    if getattr(args, "no_workbench", False):
        return None
    return WorkbenchExtension(manager, capture_dirs(manager, config))


# -- CLI ------------------------------------------------------------------------------------


def _context(args, reading: bool = False):
    """(config, settings, store) for the CLI, from the stations file. reading: the command
    only looks at the store, which on an installed box belongs to another user."""
    from . import config as cfg
    from .commands import Settings
    from .store import default_path, open_to_read

    try:
        conf = cfg.load(args.config)
        settings = (
            Settings(data_dir=Path(args.data_dir))
            if getattr(args, "data_dir", None)
            else Settings()
        )
        path = default_path(conf, getattr(args, "db", None))
        # Looking makes no database: one made with sudo would be closed to the box.
        store = (open_to_read(path) or Store(":memory:")) if reading else Store(path)
    except (OSError, ValueError, sqlite3.Error, yaml.YAMLError) as exc:
        raise WorkbenchError(str(exc)) from None
    return conf, settings, store


class _CliManager:
    """Enough of a Manager for run_meta and Replays outside `sdrbox serve`."""

    def __init__(self, conf, settings):
        from .config import resolve

        self.config = conf
        self.settings = settings
        self.resolved = resolve(conf, [])


def _fmt_ts(ts: float | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else "-"


def _fmt_bytes(n: int) -> str:
    for unit in ("B", "kB", "MB", "GB", "TB"):
        if n < 1000:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.1f} PB"


def _cli_dirs(args, explicit: Sequence[str] = ()) -> list[Path]:
    """Capture folders for the CLI: --dir, or the data folder's recordings/,
    plus `workbench: captures:` from the stations file (as `sdrbox serve`)."""
    from . import config as cfg

    data = Path(args.data_dir) if getattr(args, "data_dir", None) else boxconf.data_dir()
    dirs = [Path(d) for d in explicit] or [data / "recordings"]
    with contextlib.suppress(Exception):
        conf = cfg.load(args.config)
        dirs += [Path(str(d)) for d in (conf.sections.get("workbench") or {}).get("captures", [])]
    return dirs


def _cli_capture(args) -> dict:
    """A capture named by path, or by the id `sdrbox captures list` prints.

    A path is resolved directly (no folder walk). Anything else is looked up
    in the same bounded catalogue the list uses, so an id from the list works
    in `show`, `annotate` and `replay` too."""
    ref = str(args.capture)
    looks_like_path = any(sep in ref for sep in ("/", "\\")) or ".sigmf" in ref
    if looks_like_path or Path(ref).expanduser().exists():
        return Catalog([]).resolve(ref)
    return Catalog(_cli_dirs(args)).resolve(ref)


def cmd_captures_list(args, out) -> int:
    dirs = _cli_dirs(args, args.dir)
    catalog = Catalog(dirs)
    items = catalog.scan()
    if args.json:
        for c in items:
            out.write(json.dumps(c) + "\n")
        return 0
    if not items:
        out.write(f"no recordings under {', '.join(map(str, dirs))}\n")
        return 0
    out.write(
        f"{'ID':12}  {'START':20} {'FREQ MHz':>11} {'RATE':>9} {'SECONDS':>8} {'SIZE':>9}  NAME\n"
    )
    for c in items:
        out.write(
            f"{c['id']:12}  {(c['start'] or '-')[:19]:20} {c['frequency'] / 1e6:11.4f} "
            f"{c['sample_rate'] / 1e3:8.0f}k {c['seconds'] or 0:8.1f} {_fmt_bytes(c['bytes']):>9}  "
            f"{c['name']}\n"
        )
    if catalog.partial:
        out.write(f"warning: capture catalogue is partial: {catalog.reason}\n")
    return 0


def cmd_captures_show(args, out) -> int:
    try:
        c = _cli_capture(args)
        meta = full_meta(c)
    except WorkbenchError as exc:
        out.write(f"error: {exc}\n")
        return 2
    out.write(json.dumps({**c, "meta": meta}, indent=2) + "\n")
    return 0


def cmd_captures_annotate(args, out) -> int:
    try:
        c = _cli_capture(args)
        _, _, store = _context(args, reading=True)
    except (WorkbenchError, ValueError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    try:
        res = annotate_from_run(c, store, args.run)
    except WorkbenchError as exc:
        out.write(f"error: {exc}\n")
        return 2
    out.write(
        f"{res['written']} annotations from run {args.run} written to {c['path']} "
        f"({res['total']} in the file)"
        + (
            f"; {res['skipped']} decodes had no stream time and were left out"
            if res["skipped"]
            else ""
        )
        + "\n"
    )
    return 0


def cmd_replay(args, out) -> int:
    try:
        c = _cli_capture(args)
        conf, settings, store = _context(args)
        manager = _CliManager(conf, settings)
        replays = Replays(store, settings)
        run_id = replays.start(manager, args.station, c, args.realtime, wait=True)
    except (WorkbenchError, ValueError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    run = store.run(run_id)
    msgs = store.run_messages(run_id)
    if args.json:
        out.write(json.dumps({**run, "items": msgs}, indent=2, default=str) + "\n")
    else:
        for m in msgs:
            out.write(
                f"{m['kind']:7} {m['ident'] or '':12} {m['label'] or json.dumps(m['data'])}\n"
            )
        st = run["stats"]
        out.write(
            f"run {run_id}: {run['state']}, {len(msgs)} decodes from {c['seconds']} s of recording "
            f"in {st.get('wall_s')} s ({st.get('realtime_x')}x real time)\n"
        )
        if run["state"] != "done" and st.get("log_tail"):
            out.write("\n".join(st["log_tail"]) + "\n")
    return 0 if run["state"] == "done" else 1


def _with_run_store(command):
    """Share CLI setup, error status and connection lifetime across runs commands."""

    @wraps(command)
    def run(args, out) -> int:
        try:
            _, _, store = _context(args, reading=True)
            with contextlib.closing(store):
                return command(args, out, store)
        except (WorkbenchError, sqlite3.Error) as exc:
            out.write(f"error: {exc}\n")
            return 2

    return run


@_with_run_store
def cmd_runs_list(args, out, store: Store) -> int:
    runs = store.runs(args.station, args.kind, args.limit)
    if args.json:
        for r in runs:
            out.write(json.dumps(r, default=str) + "\n")
        return 0
    out.write(
        f"{'ID':>5} {'KIND':6} {'STATION':16} {'STARTED':20} {'SECONDS':>8} {'DECODES':>7} STATE  SOURCE\n"
    )
    for r in runs:
        secs = (r["ended"] or time.time()) - r["started"]
        out.write(
            f"{r['id']:5} {r['kind']:6} {r['station']:16} {_fmt_ts(r['started']):20} "
            f"{secs:8.0f} {r['messages']:7} {r['state']:6} {r['source']}\n"
        )
    return 0


@_with_run_store
def cmd_runs_show(args, out, store: Store) -> int:
    r = store.run(args.run)
    if r is None:
        out.write(f"error: no run {args.run}\n")
        return 2
    out.write(
        json.dumps({**r, "items": store.run_messages(args.run, args.limit)}, indent=2, default=str)
        + "\n"
    )
    return 0


@_with_run_store
def cmd_runs_compare(args, out, store: Store) -> int:
    a, b = store.run(args.a), store.run(args.b)
    if a is None or b is None:
        out.write("error: no such run\n")
        return 2
    res = compare_runs(
        a,
        store.run_messages(args.a, MAX_COMPARE_MESSAGES + 1),
        b,
        store.run_messages(args.b, MAX_COMPARE_MESSAGES + 1),
        args.tolerance,
    )
    out.write(json.dumps(res, indent=2, default=str) + "\n" if args.json else compare_text(res))
    return 0


def add_commands(sub) -> None:
    def db(p):
        p.add_argument("--db", help="message database (default from the stations file)")
        p.add_argument(
            "--data-dir", help="data directory (default SDR_DATA from /etc/sdr-box.conf, /srv/sdr)"
        )

    p = sub.add_parser("captures", help="recordings (SigMF) for the workbench")
    csub = p.add_subparsers(dest="captures_command", required=True)
    c = csub.add_parser("list", help="recordings under the data directory")
    c.add_argument("--dir", action="append", default=[], help="look here instead (repeatable)")
    c.add_argument("--data-dir")
    c.add_argument("--json", action="store_true")
    c.set_defaults(func=cmd_captures_list)
    c = csub.add_parser("show", help="metadata and annotations of one recording")
    c.add_argument("capture", help="path to x.sigmf-meta, or an id from `captures list`")
    c.add_argument("--data-dir", help="data directory (default SDR_DATA or /srv/sdr)")
    c.set_defaults(func=cmd_captures_show)
    c = csub.add_parser("annotate", help="write a run's decodes into the recording (SigMF)")
    c.add_argument("capture", help="path to x.sigmf-meta, or an id from `captures list`")
    c.add_argument("--run", type=int, required=True)
    db(c)
    c.set_defaults(func=cmd_captures_annotate)

    r = sub.add_parser("replay", help="run a station's decoder on a recording")
    r.add_argument("capture", help="path to x.sigmf-meta, or an id from `captures list`")
    r.add_argument("--station", required=True, help="station whose settings and decoder to use")
    r.add_argument("--realtime", action="store_true", help="at the recording's own speed")
    r.add_argument("--json", action="store_true")
    db(r)
    r.set_defaults(func=cmd_replay)

    p = sub.add_parser("runs", help="live and replay runs, and their comparison")
    rsub = p.add_subparsers(dest="runs_command", required=True)
    r = rsub.add_parser("list", help="recent runs, newest first")
    r.add_argument("--station")
    r.add_argument("--kind", choices=["live", "replay"])
    r.add_argument("--limit", type=int, default=50)
    r.add_argument("--json", action="store_true")
    db(r)
    r.set_defaults(func=cmd_runs_list)
    r = rsub.add_parser("show", help="one run: settings, radio, counts and its messages")
    r.add_argument("run", type=int)
    r.add_argument("--limit", type=int, default=500)
    db(r)
    r.set_defaults(func=cmd_runs_show)
    r = rsub.add_parser("compare", help="two runs side by side")
    r.add_argument("a", type=int)
    r.add_argument("b", type=int)
    r.add_argument("--tolerance", type=float, help="seconds two copies of a decode may differ")
    r.add_argument("--json", action="store_true")
    db(r)
    r.set_defaults(func=cmd_runs_compare)
