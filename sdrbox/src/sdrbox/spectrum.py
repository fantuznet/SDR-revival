"""Live spectrum and waterfall in the dashboard (docs/dashboard.md).

A viewer picks a source: a radio that no station is using, or a recording
from the capture workbench. sdrbox runs `sdrdsp spectrum` for it and sends
its rows to every open page as server-sent events:

    GET /api/spectrum/sources                    radios and recordings to show
    GET /api/spectrum/stream?source=device:rtl&freq=144.8M&rate=2.4M
    GET /api/spectrum/stream?source=device:rtl&freq=145.75M&near=145.5M:100k
    GET /api/spectrum/stream?source=capture:<id>
    GET /api/spectrum                            what runs now

One `sdrdsp spectrum` per source, however many pages watch it; it stops a
few seconds after the last page closes. A radio's view takes the device's
lease ("spectrum view"), so nothing else opens it meanwhile, and gives way
at once when a station starts on that radio (or `Free` is pressed): the
station always wins and the page says why the view stopped.

With near=FREQ:SPAN the rows are those of a signal meter (`sdrdsp spectrum
--near`): the levels around one frequency, from every sample the radio sends,
and no picture. The Fox hunt panel and the Point page use it.

A row of a radio carries what the radio lost so far (sdrdsp's streamloss.py):
`overflows`, and after a loss `lost_s`, `lost_first_t` and `lost_last_t`. The
status has the same for each feed, with the time of day in `lost_since` and
`lost_last`, and the overflows count in the metrics under "spectrum view".

With simulated radios (`--simulate demo`) the view shows a made-up busy band
at the tuned frequency, also on radios whose (stand-in) station runs, so the
dashboard and the touch kiosk can be tried without hardware. Recordings play
at their own speed, in a loop.

While a station records, a signal meter (`near`) reads the end of the file it
writes: the radio stays with the recording, and whoever turns a dish by hand
sees the level of the satellite.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import json
import os
import queue
import re
import subprocess
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from itertools import islice
from pathlib import Path
from typing import Any

from . import biastee, oscompat
from .extensions import Extension
from .inventory import SimulatedBackend
from .leases import DeviceBusy, Lease
from .processio import MAX_LINE_BYTES, OutputLineTooLong, bounded_output_lines
from .sdrdsp_jobs import DRIVERS, recording_folder
from .sdrdsp_jobs import target as radio_target
from .units import parse_freq, parse_hz

OWNER = "spectrum view"
# How long the list of sources waits for another look through the recordings, the first time.
CAPTURES_WAIT_S = 2.5
# Tuning range without converters (Hz) and a sample rate that suits a view.
RANGE = {
    "rtlsdr": (24e6, 1766e6),
    "airspy": (24e6, 1800e6),
    "airspyhf": (9e3, 260e6),
    "hackrf": (1e6, 6000e6),
    "sdrplay": (1e3, 2000e6),
    "bladerf": (300e6, 3800e6),
}
DEFAULT_RATE = {
    "rtlsdr": 2.4e6,
    "airspy": 2.5e6,
    "airspyhf": 768e3,
    "hackrf": 8e6,
    "bladerf": 5e6,
    "sdrplay": 2e6,
}
DEFAULT_FREQ = {
    "rtlsdr": 100e6,
    "airspy": 100e6,
    "airspyhf": 7.1e6,
    "sdrplay": 100e6,
    "hackrf": 100e6,
    "bladerf": 433.92e6,
}
MAX_RATE = 20e6
MAX_OUTPUT_LINE_BYTES = MAX_LINE_BYTES
BINS = (256, 512, 1024, 2048, 4096, 8192, 16384)  # the last is a 22 kB line a row
# Bands the panel can tune to besides the noise survey's (region 1).
SHORTWAVE = {
    "80m": ("80 m 3.5-3.8 MHz", 3.5e6, 3.8e6),
    "40m": ("40 m 7.0-7.2 MHz", 7.0e6, 7.2e6),
    "30m": ("30 m 10.1-10.15 MHz", 10.1e6, 10.15e6),
    "20m": ("20 m 14.0-14.35 MHz", 14.0e6, 14.35e6),
    "17m": ("17 m 18.068-18.168 MHz", 18.068e6, 18.168e6),
    "15m": ("15 m 21.0-21.45 MHz", 21.0e6, 21.45e6),
    "10m": ("10 m 28.0-29.7 MHz", 28.0e6, 29.7e6),
}
AVERAGE = (1, 32)  # FFTs averaged per row. A radio needs average * bins / rate seconds.
DEFAULT_AVERAGE = 4
WIDE = 0.7  # of the sample rate a signal meter may look at: the rest shows the noise
NEAR_SPAN = (10e3, 4e6)  # Hz a signal meter may look at around its frequency
GAIN_DB = (-20.0, 130.0)  # covers every driver's overall gain; NaN and inf refused
MAX_FEEDS = 4  # a Pi 3 copes with this many at 10 rows/s
MAX_VIEWERS = 16  # bound per-page queues even when every page shares one feed
LINGER_S = 5.0  # keep a source running this long after its last page left
MAX_LOOKED_AT = 5000  # files of a day, for the one that grows
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,120}")  # of a recording's label
QUEUE_ROWS = 40  # rows a slow page may fall behind before it loses old ones
STDERR_LINES = 5
STDERR_LINE_CHARS = 2048

Popen = Callable[..., Any]


def growing(data: Path, argv: list[str], since: float) -> Path | None:
    """The .sigmf-meta of what a recording job writes right now. Its file ends with the
    label that the job was given, so another radio's file is never taken for it."""
    labels = {a.replace("/", "-") for a in argv if a and len(a) < 200}
    today = datetime.now(UTC)
    folders = [data / "iq" / f"{t:%Y-%m-%d}" for t in (today, today - timedelta(days=1))]
    folders += [data / "recordings" / recording_folder(a) for a in labels if NAME.fullmatch(a)]
    best: tuple[float, Path] | None = None
    for folder in folders:
        try:
            with os.scandir(folder) as entries:
                for e in islice(entries, MAX_LOOKED_AT):
                    if not e.name.endswith(".sigmf-data") or not e.is_file(follow_symlinks=False):
                        continue
                    stem = e.name.removesuffix(".sigmf-data")
                    if not any(stem.endswith(f"_{a}") for a in labels):
                        continue
                    changed = e.stat().st_mtime
                    if changed >= since - 1 and (best is None or changed > best[0]):
                        best = changed, Path(folder) / f"{stem}.sigmf-meta"
        except OSError:
            continue
    return best[1] if best and best[1].is_file() else None


async def _run_with_finalizer(response, scope, receive, send, finalize) -> None:
    """Run an ASGI response and always release its already-acquired lease.

    A generator-level ``finally`` is too late when sending response headers
    itself fails: in that case Starlette never starts iterating the generator.
    """
    try:
        await response(scope, receive, send)
    finally:
        finalize()


def view_rates(driver: str) -> list[float]:
    """Sample rates the view offers for a radio: ones its driver takes.
    Others are refused, and libairspy or the RTL refuse silently, keeping
    their old rate under a mislabelled axis."""
    from .capabilities import CAPS

    caps = CAPS.get(driver)
    if caps is None:
        return [DEFAULT_RATE.get(driver, 2.4e6)]
    return sorted(
        {r for r in caps.rates if r <= MAX_RATE} | {DEFAULT_RATE.get(driver, caps.rates[0])}
    )


class SpectrumError(ValueError):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


def bands(config: Any) -> list[dict]:
    """What the band picker offers, by group, for the station's country."""
    from .survey import local_bands

    shortwave = {i: ("Shortwave", *b) for i, b in SHORTWAVE.items()}
    rows = [(i, "Shortwave", *b[1:]) for i, b in local_bands(config, shortwave).items()]
    rows += [(i, *b) for i, b in local_bands(config).items()]
    return [
        {"id": i, "group": group, "label": label, "start": start, "stop": stop}
        for i, group, label, start, stop in rows
    ]


class Viewer:
    """One open page: a bounded queue; a slow page loses its oldest rows."""

    def __init__(self) -> None:
        self.q: queue.Queue = queue.Queue(maxsize=QUEUE_ROWS)

    def put(self, event: str, data: str) -> None:
        while True:
            try:
                self.q.put_nowait((event, data))
                return
            except queue.Full:
                with contextlib.suppress(queue.Empty):
                    self.q.get_nowait()

    def get(self, timeout: float) -> tuple[str, str] | None:
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            return None


class Feed:
    """One running `sdrdsp spectrum` and the pages that watch it."""

    def __init__(
        self,
        key: str,
        argv: list[str],
        params: dict,
        popen: Popen,
        on_exit,
        on_lost: Callable[[int], None] = lambda count: None,
    ):
        self.key = key
        self.argv = argv
        self.params = params
        self.on_exit = on_exit
        self.on_lost = on_lost  # so many more overflows
        self.lost: dict = {}
        self.header: str | None = None
        self.rows = 0
        self.started = time.time()
        self.viewers: set[Viewer] = set()
        self.done: tuple[str, str] | None = None
        self.stopping: str | None = None
        self.linger: threading.Timer | None = None
        self._lock = threading.Lock()
        self._err: collections.deque = collections.deque(maxlen=STDERR_LINES)
        self._pipe_error: str | None = None
        command, env = oscompat.direct(argv)
        self.proc = popen(
            command,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            # Bounded binary parsing below avoids TextIOWrapper.readline()
            # retaining an unlimited unterminated child line.
            bufsize=0,
        )
        self._err_reader = threading.Thread(
            target=self._read_err, name=f"spectrum-err {key}", daemon=True
        )
        self._err_reader.start()
        self._reader = threading.Thread(target=self._read, name=f"spectrum {key}", daemon=True)
        self._reader.start()

    def _read_err(self) -> None:
        try:
            for line in bounded_output_lines(self.proc.stderr):
                if line.strip():
                    self._err.append(line.strip()[:STDERR_LINE_CHARS])
        except OutputLineTooLong:
            self._fail_pipe(f"sdrdsp stderr line exceeded {MAX_OUTPUT_LINE_BYTES} bytes")
        except OSError as exc:
            self._fail_pipe(f"cannot read sdrdsp stderr: {exc}")

    def _fail_pipe(self, reason: str) -> None:
        with self._lock:
            if self._pipe_error is None:
                self._pipe_error = reason
        with contextlib.suppress(OSError):
            self.proc.kill()

    def _send(self, event: str, data: str) -> None:
        with self._lock:
            viewers = list(self.viewers)
        for v in viewers:
            v.put(event, data)

    def _count_lost(self, row: dict) -> None:
        """What the radio lost so far, as the row says it: the pages read the
        row itself, the status gets it with the time of day."""
        count = row.get("overflows")
        if type(count) is not int or count < 0:
            return  # a recording or a made-up band loses nothing
        new = count - self.lost.get("overflows", 0)
        self.lost = {"overflows": count}
        with contextlib.suppress(KeyError, TypeError, ValueError):
            began = time.time() - float(row["t"])
            self.lost = {
                "overflows": count,
                "lost_since": round(began + float(row["lost_first_t"]), 1),
                "lost_last": round(began + float(row["lost_last_t"]), 1),
                "lost_s": round(float(row.get("lost_s", 0)), 2),
            }
        if new > 0:
            self.on_lost(new)

    def _read(self) -> None:
        last: tuple[str, str] | None = None
        try:
            for line in bounded_output_lines(self.proc.stdout):
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                    kind = msg.get("type")
                except (ValueError, AttributeError):
                    continue
                if kind == "start":
                    self.header = json.dumps({**msg, **self.params})
                    self._send("start", self.header)
                elif kind == "row":
                    self.rows += 1
                    self._count_lost(msg)
                    self._send("row", line)
                elif kind in ("end", "error"):
                    last = (kind, line)
        except OutputLineTooLong:
            self._fail_pipe(f"sdrdsp stdout line exceeded {MAX_OUTPUT_LINE_BYTES} bytes")
        except OSError as exc:
            self._fail_pipe(f"cannot read sdrdsp stdout: {exc}")
        with contextlib.suppress(Exception):
            self.proc.wait(timeout=5)
        # The reason is on stderr, which may still be on its way in.
        self._err_reader.join(timeout=2)
        if self._pipe_error:
            last = ("error", json.dumps({"type": "error", "error": self._pipe_error}))
        elif self.stopping:
            last = ("end", json.dumps({"type": "end", "reason": self.stopping}))
        elif last is None or (last[0] != "error" and self.proc.returncode not in (0, None)):
            why = self._err[-1] if self._err else f"sdrdsp exited with {self.proc.returncode}"
            last = ("error", json.dumps({"type": "error", "error": why[:300]}))
        self.done = last
        self._send(*last)
        self.on_exit(self)

    def add(self) -> Viewer:
        v = Viewer()
        with self._lock:
            if self.linger:
                self.linger.cancel()
                self.linger = None
            self.viewers.add(v)
            if self.header:
                v.put("start", self.header)
            if self.done:
                v.put(*self.done)
        return v

    def remove(self, v: Viewer, linger: float, stop: Callable[[], None]) -> None:
        with self._lock:
            self.viewers.discard(v)
            if self.viewers or self.done:
                return
            if self.linger:
                self.linger.cancel()
            self.linger = threading.Timer(linger, stop)
            self.linger.daemon = True
            self.linger.start()

    def stop(self, reason: str = "closed") -> None:
        if self.stopping or self.done:
            return
        self.stopping = reason
        if self.linger:
            self.linger.cancel()
        with contextlib.suppress(OSError):
            self.proc.terminate()
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            with contextlib.suppress(Exception):
                self.proc.wait(timeout=3)
        self._reader.join(timeout=3)

    def summary(self) -> dict:
        return {
            "source": self.key,
            "viewers": len(self.viewers),
            "rows": self.rows,
            "since": self.started,
            **self.lost,
            **self.params,
        }


class SpectrumExtension(Extension):
    name = "spectrum"
    script = "spectrum.js"
    page = "spectrum"

    def __init__(
        self,
        manager: Any,
        popen: Popen = subprocess.Popen,
        max_feeds: int = MAX_FEEDS,
        max_viewers: int = MAX_VIEWERS,
        linger: float = LINGER_S,
        catalog: Any = None,
        simulate: bool | None = None,
    ):
        """simulate: show made-up bands instead of opening radios (default:
        when the radios are simulated, `--simulate` or `--demo-jobs`)."""
        self.manager = manager
        self._simulate = simulate
        self.popen = popen
        self.max_feeds = max_feeds
        self.max_viewers = max(0, max_viewers)
        self.linger = linger
        self._catalog = catalog
        self._captures: list[dict] | None = None  # as last listed
        self.feeds: dict[str, Feed] = {}
        self._viewers: set[Viewer] = set()
        self._lock = threading.RLock()

    # -- wiring ------------------------------------------------------------
    def attach(self, manager: Any) -> None:
        self.manager = manager
        preempt = getattr(manager, "preempt", None)
        if preempt is not None:
            preempt.append(self.give_way)

    def stop(self) -> None:
        with self._lock:
            feeds = list(self.feeds.values())
        for f in feeds:
            f.stop("sdrbox stopped")

    def status(self) -> dict:
        with self._lock:
            return {"feeds": [f.summary() for f in self.feeds.values()]}

    @property
    def simulated(self) -> bool:
        if self._simulate is not None:
            return self._simulate
        return bool(self.manager.settings.demo) or isinstance(
            self.manager.backend, SimulatedBackend
        )

    @property
    def catalog(self):
        if self._catalog is None:
            from .workbench import Catalog, capture_dirs

            self._catalog = Catalog(capture_dirs(self.manager))
        return self._catalog

    def give_way(self, device_key: str, why: str = "") -> None:
        """A station is about to start on this radio (or Free was pressed)."""
        with self._lock:
            feeds = [f for f in self.feeds.values() if f.params.get("device_key") == device_key]
        for f in feeds:
            if not f.params.get("simulated"):
                f.stop(why or "a station started on this radio")

    def _lost(self, count: int, radio: str | None = None) -> None:
        metrics = getattr(self.manager, "metrics", None)  # none with --no-metrics
        if metrics is not None:
            metrics.lost(OWNER, count, radio)

    def _exited(self, feed: Feed, lease: Lease | None = None) -> None:
        with self._lock:
            if self.feeds.get(feed.key) is feed:
                del self.feeds[feed.key]
        dk = feed.params.get("device_key")
        if dk and lease is not None and not feed.params.get("simulated"):
            # Only this feed's hold: after a retune the new feed holds the radio
            # under the same owner while the old one is still exiting.
            self.manager.leases.release(dk, OWNER, lease)

    def _add_viewer_locked(self, feed: Feed) -> Viewer:
        """Attach one bounded viewer while ``self._lock`` is held."""
        if len(self._viewers) >= self.max_viewers:
            raise SpectrumError(
                f"{self.max_viewers} spectrum viewers already open; close one first", 429
            )
        viewer = feed.add()
        self._viewers.add(viewer)
        return viewer

    # -- sources -----------------------------------------------------------
    @staticmethod
    def _ranges(r, with_up: bool = True) -> list[tuple[float, float]]:
        """RF ranges the radio reaches with the boards its device entry
        declares (XB-200, RTL direct sampling, SpyVerter `upconverter:`)."""
        from .capabilities import ranges

        driver = r.spec.match.get("driver") or (r.device.driver if r.device else "")
        up = int(getattr(r.spec, "upconverter", 0) or 0) if with_up else 0
        rs = ranges(driver, dict(getattr(r.spec, "options", {}) or {}), up, r.device)
        return rs or [RANGE.get(driver, (1e6, 6000e6))]

    def _span(self, r) -> tuple[float, float]:
        rs = self._ranges(r)
        return min(x[0] for x in rs), max(x[1] for x in rs)

    def _device_defaults(self, name: str, driver: str) -> tuple[float, float]:
        active = None
        stations = self.manager.config.stations_for(name)
        key = self.manager.resolved[name].device.key if self.manager.resolved[name].device else None
        if key:
            jobs = self.manager.supervisor.active_on(key)
            active = next((s for s in stations if jobs and s.name == jobs[0].name), None)
        pick = active if active and active.freq else next((s for s in stations if s.freq), None)
        freq = float(pick.freq) if pick and pick.freq else DEFAULT_FREQ.get(driver, 100e6)
        rate = float(pick.rate) if pick and pick.rate else DEFAULT_RATE.get(driver, 2.4e6)
        return freq, rate

    def sources(self) -> dict:
        sim = self.simulated
        devices = []
        for name, r in self.manager.resolved.items():
            dev = r.device
            driver = r.spec.match.get("driver") or (dev.driver if dev else "")
            item: dict[str, Any] = {"name": name, "driver": driver, "present": dev is not None}
            jobs = self.manager.supervisor.active_on(dev.key) if dev else []
            item["station"] = jobs[0].name if jobs else None
            holder = self.manager.leases.holder(dev.key) if dev else None
            if dev is None:
                item["why"] = r.problem or "not connected"
            elif driver not in DRIVERS and not sim:
                item["why"] = f"sdrdsp has no source for {driver}"
            elif jobs and not sim:
                item["why"] = f"in use by station {jobs[0].name}; stop it, or use OpenWebRX+"
            elif holder and holder != OWNER and not sim:
                item["why"] = f"held by {holder}"
            item["ok"] = "why" not in item
            # A signal meter can read along while a station records (`near`).
            rec = self._recorded(jobs[0]) if jobs and not sim else None
            item["recording"] = {k: rec[k] for k in ("station", "freq", "rate")} if rec else None
            freq, rate = self._device_defaults(name, driver)
            lo, hi = self._span(r)
            item.update(freq=freq, rate=rate, min_freq=lo, max_freq=hi, rates=view_rates(driver))
            item["stations"] = [
                {"name": s.name, "freq": s.freq}
                for s in self.manager.config.stations_for(name)
                if s.freq
            ]
            devices.append(item)
        return {
            "simulated": sim,
            "devices": devices,
            "captures": self._recordings(),
            "bins": list(BINS),
            "bands": bands(self.manager.config),
        }

    def _recordings(self) -> list[dict]:
        """The recordings to choose from. Only one request at a time may walk through them: two
        panels of a page ask together, and the second one gets the last list instead."""
        from .workbench import CatalogBusy

        end = time.monotonic() + CAPTURES_WAIT_S
        while True:
            try:
                found = self.catalog.scan()
                break
            except CatalogBusy:
                if self._captures is not None or time.monotonic() >= end:
                    return self._captures or []
                time.sleep(0.05)
            except OSError:
                return []
        self._captures = [
            {
                "id": c["id"],
                "name": c["name"],
                "frequency": c.get("frequency"),
                "sample_rate": c.get("sample_rate"),
                "seconds": c.get("seconds"),
            }
            for c in found
            if c.get("sample_rate")
        ]
        return self._captures

    def _recorded(self, job: Any) -> dict | None:
        """Frequency and rate of what a station records right now, None if it does not."""
        from .scheduler import _records

        st = self.manager.config.stations.get(job.name)
        if not _records(st) or job.state != "running":
            return None
        path = growing(self.manager.settings.data_dir, job.argv or [], job.started_at)
        if path is None:
            return None
        try:
            from .satpictures import describe

            centre, rate, _ = describe(path)
        except (OSError, ValueError):
            return None
        return {"path": str(path), "station": job.name, "freq": centre, "rate": rate}

    # -- feeds -------------------------------------------------------------
    def _base(self) -> list[str]:
        s = self.manager.settings
        return ["env", f"PYTHONPATH={s.sdrdsp_dir}", s.sdrdsp_python, "-m", "sdrdsp", "spectrum"]

    def plan(self, source: str, q: dict) -> tuple[str, list[str], dict]:
        """(feed key, argv, params) for a request; raises SpectrumError."""
        try:
            bins = int(q.get("bins") or 1024)
        except ValueError:
            bins = 0
        if bins not in BINS:
            raise SpectrumError(f"bins must be one of {', '.join(map(str, BINS))}")
        try:
            fps = float(q.get("fps") or 10)
        except ValueError:
            fps = float("nan")
        if not 0.5 <= fps <= 25:
            raise SpectrumError("fps must be 0.5..25")
        try:
            average = int(q.get("average") or DEFAULT_AVERAGE)
        except ValueError:
            average = 0
        if not AVERAGE[0] <= average <= AVERAGE[1]:
            raise SpectrumError(f"average must be {AVERAGE[0]}..{AVERAGE[1]} FFTs per row")
        common = ["--bins", str(bins), "--fps", f"{fps:g}"]
        if average != DEFAULT_AVERAGE:
            common += ["--average", str(average)]
        if q.get("near"):  # a signal meter's rows: one channel, from every sample
            at, _, span = str(q["near"]).partition(":")
            try:
                around, wide = float(parse_freq(at)), float(parse_hz(span))
            except (TypeError, ValueError) as exc:
                raise SpectrumError(f"near: FREQ:SPAN, for example 145.5M:100k ({exc})") from None
            if not NEAR_SPAN[0] <= wide <= NEAR_SPAN[1]:
                raise SpectrumError(
                    f"near: the span must be {NEAR_SPAN[0] / 1e3:g} to {NEAR_SPAN[1] / 1e3:g} kHz"
                )
        kind, _, ref = source.partition(":")
        if kind == "capture":
            from .workbench import CatalogBusy

            try:
                c = self.catalog.get(ref)
            except CatalogBusy as exc:
                raise SpectrumError(str(exc), 429) from None
            if c is None:
                raise SpectrumError(f"no capture {ref}", 404)
            argv = [*self._base(), "--source", f"file:{c['path']}", "--loop", *common]
            if q.get("near"):
                argv += ["--near", f"{around:.0f}:{wide:.0f}"]
            return source, argv, {"label": c["name"], "bins": bins, "fps": fps, "average": average}
        if kind != "device":
            raise SpectrumError("source must be device:<name> or capture:<id>")
        r = self.manager.resolved.get(ref)
        if r is None:
            raise SpectrumError(f"unknown device {ref!r}", 404)
        dev = r.device
        if dev is None:
            raise SpectrumError(f"device {ref!r}: {r.problem or 'not connected'}", 409)
        driver = dev.driver
        jobs = self.manager.supervisor.active_on(dev.key) if q.get("near") else []
        if jobs and not self.simulated and (rec := self._recorded(jobs[0])):
            # The radio stays with its station: the meter reads the file it writes.
            argv = [*self._base(), "--source", f"growing:{rec['path']}", *common]
            argv += ["--near", f"{around:.0f}:{min(wide, WIDE * rec['rate']):.0f}"]
            label = f"{ref}: recording of {rec['station']}"
            return f"recording:{ref}", argv, {"label": label, "bins": bins, "fps": fps,
                                              "average": average}  # fmt: skip
        dfreq, drate = self._device_defaults(ref, driver)
        if q.get("near") and driver != "airspy":
            # A station may run wide or very narrow; a meter needs neither. An Airspy
            # knows only its own rates, which the station has right.
            drate = DEFAULT_RATE.get(driver, drate)
        if q.get("near") and wide > WIDE * drate:  # the whole signal of a satellite
            drate = next((r for r in sorted(view_rates(driver)) if wide <= WIDE * r), drate)
        try:
            freq = float(parse_freq(q["freq"])) if q.get("freq") else dfreq
            rate = float(parse_hz(q["rate"])) if q.get("rate") else drate
        except (TypeError, ValueError) as exc:
            raise SpectrumError(f"frequency: {exc}") from None
        if q.get("near"):  # of a signal that fills all the radio takes, the middle
            common += ["--near", f"{around:.0f}:{min(wide, WIDE * rate):.0f}"]
        rs = self._ranges(r)
        if not any(lo <= freq <= hi for lo, hi in rs):
            reach = " or ".join(f"{lo / 1e6:g}-{hi / 1e6:g}" for lo, hi in sorted(rs))
            boards = "" if len(rs) > 1 or rs[0] != RANGE.get(driver) else " without a converter"
            raise SpectrumError(
                f"{freq / 1e6:g} MHz is outside the {driver} range ({reach} MHz{boards})"
            )
        if not 100e3 <= rate <= MAX_RATE:
            raise SpectrumError(f"rate must be 0.1-{MAX_RATE / 1e6:g} MS/s")
        params: dict[str, Any] = {
            "label": ref,
            "device_key": dev.key,
            "bins": bins,
            "fps": fps,
            "average": average,
            "simulated": self.simulated,
        }
        gain = q.get("gain")
        if gain in (None, "", "auto"):
            gain = None
        else:
            try:
                gain = float(gain)
            except ValueError:
                gain = float("nan")
            if not GAIN_DB[0] <= gain <= GAIN_DB[1]:
                raise SpectrumError(f"gain must be auto or {GAIN_DB[0]:g}..{GAIN_DB[1]:g} dB")
        # Levels under the radio's AGC move with it: the page says which it is.
        params["gain"] = "auto" if gain is None else gain
        tune = ["--freq", f"{freq:.0f}", "--rate", f"{rate:.0f}"]
        if self.simulated:
            # Each made-up radio hears the band a little differently (the Side by side panel).
            which = list(self.manager.resolved).index(ref)
            vary = ["--vary", str(which)] if which else []
            return source, [*self._base(), "--simulate", *tune, *common, *vary], params
        if driver not in DRIVERS:
            raise SpectrumError(f"sdrdsp has no source for {driver}", 409)
        try:
            spec = radio_target(dev, r.spec.options)
        except ValueError as exc:
            raise SpectrumError(str(exc)) from None
        argv = [*self._base(), "--source", spec, *tune, *common]
        if gain is not None:
            argv += ["--gain", f"{gain:g}"]
        for k, v in biastee.device_settings(r.spec, driver).items():
            v = str(v).lower() if str(v).lower() in ("true", "false") else v
            argv += ["--setting", f"{k}={v}"]
        # The radio's clock correction and its upconverter, as its stations get them:
        # the view shows RF frequencies, the radio tunes freq + the converter's LO.
        if getattr(r.spec, "ppm", 0):
            argv += ["--ppm", f"{r.spec.ppm:g}"]
        up = int(getattr(r.spec, "upconverter", 0) or 0)
        if up and not any(lo <= freq <= hi for lo, hi in self._ranges(r, with_up=False)):
            argv += ["--upconverter", str(up)]
        return source, argv, params

    def open(self, source: str, q: dict) -> tuple[Feed, Viewer]:
        key, argv, params = self.plan(source, q)
        with self._lock:
            old = self.feeds.get(key)
            if old is not None and old.argv == argv and not (old.done or old.stopping):
                return old, self._add_viewer_locked(old)
            if old is not None:
                self.feeds.pop(key, None)
        if old is not None:
            # Retuned: everyone watching this radio follows the new setting.
            old.stop("retuned")
        with self._lock:
            feed = self.feeds.get(key)
            if feed is not None and not (feed.done or feed.stopping):
                return feed, self._add_viewer_locked(feed)  # opened meanwhile
            if len(self._viewers) >= self.max_viewers:
                raise SpectrumError(
                    f"{self.max_viewers} spectrum viewers already open; close one first", 429
                )
            if len(self.feeds) >= self.max_feeds:
                raise SpectrumError(
                    f"{self.max_feeds} spectrum views already run; close one first", 429
                )
            dk = params.get("device_key")
            hold = bool(dk) and not params["simulated"]
            lease = None
            if hold:
                jobs = self.manager.supervisor.active_on(dk)
                if jobs:
                    raise SpectrumError(
                        f"{params['label']} is in use by station {jobs[0].name}; stop it "
                        "first, or use OpenWebRX+",
                        409,
                    )
                try:
                    lease = self.manager.leases.acquire(dk, OWNER)
                except DeviceBusy as exc:
                    raise SpectrumError(str(exc), 409) from None

            def exited(f: Feed, lease: Lease | None = lease) -> None:
                self._exited(f, lease)

            try:
                radio = params["label"] if dk else None
                feed = Feed(
                    key, argv, params, self.popen, exited, lambda count: self._lost(count, radio)
                )
            except OSError as exc:
                if lease is not None:
                    self.manager.leases.release(dk, OWNER, lease)
                raise SpectrumError(f"cannot run sdrdsp: {exc}", 500) from None
            self.feeds[key] = feed
            # Feed starts its readers in __init__; a child that fails at once
            # can finish before registration and therefore before _exited can
            # remove it. Keep its terminal event for the viewer, not a stale
            # entry in the active-feed registry.
            if feed.done is not None:
                self.feeds.pop(key, None)
            return feed, self._add_viewer_locked(feed)

    def close(self, feed: Feed, viewer: Viewer) -> None:
        with self._lock:
            if viewer not in self._viewers:
                return
            self._viewers.remove(viewer)
        feed.remove(viewer, self.linger, lambda: feed.stop("no viewers"))

    async def open_for_stream(self, source: str, q: dict) -> tuple[Feed, Viewer]:
        """Open off-loop, transferring or cleaning ownership on cancellation."""
        worker = asyncio.create_task(asyncio.to_thread(self.open, source, q))
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            # `to_thread` keeps running after its waiter is cancelled. Shield it
            # and hand any eventual viewer straight back instead of leaking the
            # viewer queue, feed and (for hardware) device lease.
            def cleanup(done):
                with contextlib.suppress(Exception):
                    feed, viewer = done.result()
                    self.close(feed, viewer)

            worker.add_done_callback(cleanup)
            raise

    # -- API ---------------------------------------------------------------
    def routes(self, app: Any) -> None:
        from fastapi import HTTPException, Request
        from fastapi.responses import StreamingResponse

        class SpectrumStreamingResponse(StreamingResponse):
            def __init__(self, *args, finalize, **kwargs):
                super().__init__(*args, **kwargs)
                self.finalize = finalize

            async def __call__(self, scope, receive, send):
                await _run_with_finalizer(super().__call__, scope, receive, send, self.finalize)

        @app.get("/api/spectrum")
        def spectrum_status():
            return self.status()

        @app.get("/api/spectrum/sources")
        def spectrum_sources():
            return self.sources()

        async def spectrum_stream(request: Request, source: str, once: bool = False):
            q = dict(request.query_params)
            try:
                feed, viewer = await self.open_for_stream(source, q)
            except SpectrumError as exc:
                raise HTTPException(exc.status, str(exc)) from None

            async def events():
                yield "retry: 5000\n\n"
                quiet = 0.0
                while True:
                    item = await asyncio.to_thread(viewer.get, 1.0)
                    # Ask each time: a busy feed has no quiet second, and uvicorn drops
                    # what is sent to a closed connection without an error.
                    if await request.is_disconnected():
                        return
                    if item is None:
                        quiet += 1.0
                        if quiet >= 15:
                            quiet = 0.0
                            yield ": keep-alive\n\n"
                        continue
                    quiet = 0.0
                    event, data = item
                    yield f"event: {event}\ndata: {data}\n\n"
                    if event in ("end", "error") or (once and event == "row"):
                        return

            return SpectrumStreamingResponse(
                events(),
                finalize=lambda: self.close(feed, viewer),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        # This module postpones annotations (strings); FastAPI must see the class.
        spectrum_stream.__annotations__.update(request=Request, source=str, once=bool)
        app.get("/api/spectrum/stream")(spectrum_stream)


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--no-spectrum", action="store_true", help="no live spectrum view in the dashboard"
    )


def make_extension(args, config, manager) -> SpectrumExtension | None:
    if getattr(args, "no_spectrum", False):
        return None
    return SpectrumExtension(manager)
