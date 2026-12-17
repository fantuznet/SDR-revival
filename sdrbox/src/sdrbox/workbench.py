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
import json
import shlex
import statistics
import subprocess
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from . import __version__, oscompat
from .extensions import Extension
from .paths import native
from .store import TEXT_PARSERS, Store, classify

# SigMF datatype -> bytes per complex sample
BYTES_PER_SAMPLE = {
    "cf32_le": 8,
    "ci32_le": 8,
    "ci16_le": 4,
    "cu16_le": 4,
    "ci8": 2,
    "cu8": 2,
}
# rtl_433 -r <format>:<file>
RTL433_FORMATS = {"cu8": "cu8", "ci8": "cs8", "ci16_le": "cs16", "cf32_le": "cf32"}
REPLAY_DECODERS = ("direwolf", "multimon", "rtl_433")
MAX_REPLAYS = 2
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


# -- captures ------------------------------------------------------------------


def capture_id(meta_path: Path) -> str:
    return hashlib.sha1(str(meta_path.resolve()).encode()).hexdigest()[:12]


def describe(meta_path: Path) -> dict:
    """Catalogue entry of one recording, from its .sigmf-meta (never the samples)."""
    raw = json.loads(meta_path.read_text())
    g = raw.get("global", {})
    caps = raw.get("captures") or [{}]
    data = meta_path.with_suffix(".sigmf-data")
    datatype = g.get("core:datatype", "")
    rate = float(g.get("core:sample_rate") or 0)
    size = data.stat().st_size if data.exists() else 0
    bps = BYTES_PER_SAMPLE.get(datatype)
    seconds = size / bps / rate if bps and rate else None
    freq = float(caps[0].get("core:frequency") or 0)
    start = caps[0].get("core:datetime")
    extra = {k.split(":", 1)[1]: v for k, v in g.items() if k.startswith("sdrbox:")}
    anns = raw.get("annotations") or []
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
        "seconds": round(seconds, 3) if seconds is not None else None,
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
    }


class Catalog:
    """Every .sigmf-meta under the capture folders, re-read only when it changes."""

    def __init__(self, dirs: Sequence[Path]):
        self.dirs = [Path(d) for d in dirs]
        self._cache: dict[Path, tuple[float, dict]] = {}
        self._lock = threading.Lock()

    def scan(self) -> list[dict]:
        out = []
        seen = set()
        for d in self.dirs:
            if not d.is_dir():
                continue
            for meta in d.rglob("*.sigmf-meta"):
                seen.add(meta)
                try:
                    mtime = meta.stat().st_mtime
                    with self._lock:
                        hit = self._cache.get(meta)
                    if hit and hit[0] == mtime:
                        out.append(hit[1])
                        continue
                    info = describe(meta)
                except (OSError, ValueError, KeyError, TypeError):
                    continue
                with self._lock:
                    self._cache[meta] = (mtime, info)
                out.append(info)
        with self._lock:
            for gone in set(self._cache) - seen:
                del self._cache[gone]
        out.sort(key=lambda c: (c.get("start") or "", c["modified"]), reverse=True)
        return out

    def get(self, cid: str) -> dict | None:
        return next((c for c in self.scan() if c["id"] == cid), None)

    def resolve(self, ref: str) -> dict:
        """A capture id, or a path to x.sigmf-meta / x.sigmf-data / x."""
        hit = self.get(ref)
        if hit:
            return hit
        p = Path(ref).expanduser()
        for cand in (p, Path(str(p) + ".sigmf-meta"), p.with_suffix(".sigmf-meta")):
            if cand.name.endswith(".sigmf-meta") and cand.exists():
                return describe(cand)
        raise WorkbenchError(f"no capture {ref!r} (an id from `sdrbox captures list`, or a path)")


def full_meta(capture: dict) -> dict:
    return json.loads(Path(capture["path"]).read_text())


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
    else:
        modes = st.extra.get("modes", ["POCSAG512", "POCSAG1200", "POCSAG2400"])
        flags = " ".join(f"-a {shlex.quote(m)}" for m in modes)
        out, consumer = oscompat.sample_out(22050), f"multimon-ng -t raw {flags} -"
    rx = [*prefix, "rx", f"file:{path}", str(st.freq), "nbfm", "--out", out]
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


def parse_output(line: str, decoder: str) -> dict | None:
    line = line.strip()
    if not line:
        return None
    if line.startswith("{"):
        try:
            msg = json.loads(line)
        except ValueError:
            return None
        return msg if isinstance(msg, dict) else None
    parser = TEXT_PARSERS.get(decoder)
    return parser(line) if parser else None


# -- replay runner -----------------------------------------------------------------

Popen = Callable[..., subprocess.Popen]


class Replays:
    """Runs replays in the background; at most MAX_REPLAYS at once."""

    def __init__(self, store: Store, settings: Any, popen: Popen = subprocess.Popen):
        self.store = store
        self.settings = settings
        self.popen = popen
        self._procs: dict[int, subprocess.Popen] = {}
        self._stopping: set[int] = set()  # stop() asked: any exit code means "stopped"
        self._threads: dict[int, threading.Thread] = {}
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
        if len(self.active()) >= MAX_REPLAYS and not wait:
            raise WorkbenchError(f"{MAX_REPLAYS} replays are already running; wait or stop one")
        if self.settings.demo:
            from .commands import demo_command

            argv, decoder = demo_command(st), st.decoder or "sdrdsp"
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
        t.start()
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
        try:
            proc = self.popen(
                argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                text=True,
                **oscompat.GROUP,
            )
        except OSError as exc:
            self.store.end_run(run_id, "failed", {"error": str(exc)})
            return
        with self._lock:
            self._procs[run_id] = proc

        def drain_err() -> None:
            for line in proc.stderr:  # type: ignore[union-attr]
                errors.append(line.rstrip()[:300])

        err_t = threading.Thread(target=drain_err, daemon=True)
        err_t.start()
        try:
            for line in proc.stdout:  # type: ignore[union-attr]
                msg = parse_output(line, decoder)
                if msg is None:
                    continue
                kinds[classify(msg, None if decoder == "sdrdsp" else decoder)[0]] += 1
                batch.append((label, msg, time.time(), None if decoder == "sdrdsp" else decoder))
                if len(batch) >= 200:
                    self.store.add_many(batch, run_id=run_id)
                    batch = []
            code = proc.wait()
            err_t.join(5)
            with self._lock:
                asked = run_id in self._stopping
                self._stopping.discard(run_id)
            # Killed by stop(): SIGTERM on Linux (-15, or 143 through sh); on
            # Windows Ctrl-Break leaves 0xC000013A, so stop() itself is the record.
            if code == 0:
                state = "done"
            elif asked or code in (-15, 143):
                state = "stopped"
            else:
                state = "failed"
        finally:
            if batch:
                self.store.add_many(batch, run_id=run_id)
            wall = time.monotonic() - t0
            seconds = capture.get("seconds") or 0
            self.store.end_run(
                run_id,
                state,
                {
                    "exit_code": code,
                    "wall_s": round(wall, 3),
                    "capture_s": seconds,
                    "realtime_x": round(seconds / wall, 2) if seconds and wall else None,
                    "kinds": dict(kinds),
                    "log_tail": list(errors)[-10:],
                },
            )
            with self._lock:
                self._procs.pop(run_id, None)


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


def _summary(run: dict, msgs: list[dict]) -> dict:
    end = run["ended"] or time.time()
    dur = max(end - run["started"], 1e-9)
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
        "seconds": round(dur, 1),
        "state": run["state"],
        "messages": len(msgs),
        "per_minute": round(len(msgs) / dur * 60, 2),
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
    wall-clock times, 2 s apart at most, and only the time both ran counts.
    """
    replays = a["kind"] == "replay" and b["kind"] == "replay"
    if tolerance is None:
        tolerance = 0.25 if replays else 2.0
    if not replays and a["kind"] == "live" and b["kind"] == "live":
        lo = max(a["started"], b["started"])
        hi = min(a["ended"] or time.time(), b["ended"] or time.time())
        a_msgs = [m for m in a_msgs if lo <= m["time"] <= hi]
        b_msgs = [m for m in b_msgs if lo <= m["time"] <= hi]
        overlap = max(0.0, hi - lo)
    else:
        overlap = None
    use_t = replays
    pool: dict[str, list[tuple[float, int]]] = {}
    for i, m in enumerate(b_msgs):
        pool.setdefault(message_key(m), []).append((_when(m, b, use_t), i))
    matched_b: set[int] = set()
    common, only_a = [], []
    for m in a_msgs:
        key = message_key(m)
        t = _when(m, a, use_t)
        best = None
        for tb, i in pool.get(key, []):
            if i in matched_b:
                continue
            has_t = not use_t or (
                isinstance(m["data"].get("t"), int | float)
                and isinstance(b_msgs[i]["data"].get("t"), int | float)
            )
            gap = abs(tb - t) if has_t else 0.0
            if gap <= tolerance and (best is None or gap < best[0]):
                best = (gap, i)
        if best is None:
            only_a.append(m)
        else:
            matched_b.add(best[1])
            common.append((m, b_msgs[best[1]]))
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
        "a": _summary(a, a_msgs),
        "b": _summary(b, b_msgs),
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
    if res["level_delta_db"] is not None:
        lines.append(
            f"Run {a['id']} hears common signals {res['level_delta_db']:+} dB vs run {b['id']}"
        )
    return "\n".join(lines) + "\n"


# -- annotations ------------------------------------------------------------------------


def annotations_for(run: dict, msgs: list[dict], capture: dict) -> tuple[list[dict], int]:
    """SigMF annotations from a run's decodes that carry stream time ("t")."""
    rate = capture["sample_rate"]
    out, skipped = [], 0
    for m in msgs:
        d = m["data"]
        t = d.get("t")
        if not isinstance(t, int | float):
            skipped += 1
            continue
        if d.get("event") == "signal" and d.get("state") == "open":
            continue  # the close event carries the duration
        start = t - d.get("duration_s", 0) if d.get("state") == "close" else t
        ann = {
            "core:sample_start": max(0, round(start * rate)),
            "core:label": str(m.get("label") or d.get("text") or m.get("ident") or m["kind"])[:60],
            "core:comment": json.dumps(d, default=str)[:500],
            "core:generator": f"sdrbox {__version__}",
            "sdrbox:source": f"run:{run['id']}",
            "sdrbox:station": run["station"],
            "sdrbox:kind": m["kind"],
        }
        if isinstance(d.get("duration_s"), int | float):
            ann["core:sample_count"] = round(d["duration_s"] * rate)
        if isinstance(d.get("freq"), int | float):
            ann["core:freq_lower_edge"] = d["freq"] - 6250
            ann["core:freq_upper_edge"] = d["freq"] + 6250
        out.append(ann)
    return out, skipped


def write_annotations(capture: dict, anns: list[dict], source: str) -> int:
    path = Path(capture["path"])
    raw = json.loads(path.read_text())
    keep = [a for a in raw.get("annotations") or [] if a.get("sdrbox:source") != source]
    raw["annotations"] = sorted(keep + anns, key=lambda a: a.get("core:sample_start", 0))
    exts = raw.setdefault("global", {}).setdefault("core:extensions", [])
    if not any(e.get("name") == "sdrbox" for e in exts):
        exts.append({"name": "sdrbox", "version": "1.0.0", "optional": True})
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(raw, indent=2) + "\n")
    tmp.replace(path)
    return len(raw["annotations"])


# -- waterfall ---------------------------------------------------------------------------

Runner = Callable[[Sequence[str], float], tuple[int, str, str]]


def _run(argv: Sequence[str], timeout: float) -> tuple[int, str, str]:
    try:
        p = subprocess.run(list(argv), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)
    return p.returncode, p.stdout, p.stderr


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
        self._wf_cache: dict[tuple, dict] = {}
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
        if not hasattr(manager, "run_ids"):
            manager.run_ids = {}
        manager.subscribe("started", self.on_started)
        manager.subscribe("stopped", self.on_stopped)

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
            self.store.close_dangling_runs()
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

    def status(self) -> dict:
        return {
            "captures": len(self.catalog.scan()),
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
            c = self.catalog.get(cid)
            if c is None:
                raise HTTPException(404, f"no capture {cid}")
            return c

        @app.get("/api/captures")
        def list_captures():
            return {"dirs": [str(d) for d in self.catalog.dirs], "items": self.catalog.scan()}

        @app.get("/api/captures/{cid}")
        def get_capture(cid: str):
            c = capture(cid)
            raw = full_meta(c)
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
            key = (cid, c["modified"], rows, bins, start, seconds)
            if key not in self._wf_cache:
                try:
                    res = waterfall(
                        c, self.manager.settings, rows, bins, start, seconds, self.runner
                    )
                except (WorkbenchError, ValueError) as exc:
                    raise HTTPException(500, str(exc)) from None
                if len(self._wf_cache) > 32:
                    self._wf_cache.clear()
                self._wf_cache[key] = res
            return self._wf_cache[key]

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

        @app.get("/api/runs")
        def list_runs(station: str | None = None, kind: str | None = None, limit: int = 100):
            return {"items": need_store().runs(station, kind, limit)}

        @app.get("/api/runs/compare")
        def runs_compare(a: int, b: int, tolerance: float | None = None):
            store = need_store()
            ra, rb = store.run(a), store.run(b)
            if ra is None or rb is None:
                raise HTTPException(404, "no such run")
            res = compare_runs(ra, store.run_messages(a), rb, store.run_messages(b), tolerance)
            return {**res, "text": compare_text(res)}

        @app.get("/api/runs/{run_id}")
        def get_run(run_id: int, limit: int = 500):
            store = need_store()
            r = store.run(run_id)
            if r is None:
                raise HTTPException(404, f"no run {run_id}")
            return {**r, "items": store.run_messages(run_id, limit)}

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


def _context(args):
    """(config, settings, store) for the CLI, from the stations file."""
    from . import config as cfg
    from .commands import Settings
    from .store import default_path

    conf = cfg.load(args.config)
    settings = (
        Settings(data_dir=Path(args.data_dir)) if getattr(args, "data_dir", None) else Settings()
    )
    store = Store(default_path(conf, getattr(args, "db", None)))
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


def cmd_captures_list(args, out) -> int:
    from . import config as cfg

    data = Path(args.data_dir) if args.data_dir else native("/srv/sdr")
    dirs = [Path(d) for d in args.dir] or [data / "recordings"]
    with contextlib.suppress(Exception):
        conf = cfg.load(args.config)
        dirs += [Path(str(d)) for d in (conf.sections.get("workbench") or {}).get("captures", [])]
    items = Catalog(dirs).scan()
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
    return 0


def cmd_captures_show(args, out) -> int:
    try:
        c = Catalog([]).resolve(args.capture)
    except WorkbenchError as exc:
        out.write(f"error: {exc}\n")
        return 2
    out.write(json.dumps({**c, "meta": full_meta(c)}, indent=2) + "\n")
    return 0


def cmd_captures_annotate(args, out) -> int:
    try:
        c = Catalog([]).resolve(args.capture)
        _, _, store = _context(args)
    except (WorkbenchError, ValueError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    run = store.run(args.run)
    if run is None:
        out.write(f"error: no run {args.run}\n")
        return 2
    anns, skipped = annotations_for(run, store.run_messages(args.run), c)
    total = write_annotations(c, anns, f"run:{args.run}")
    out.write(
        f"{len(anns)} annotations from run {args.run} written to {c['path']} ({total} in the file)"
        + (f"; {skipped} decodes had no stream time and were left out" if skipped else "")
        + "\n"
    )
    return 0


def cmd_replay(args, out) -> int:
    try:
        c = Catalog([]).resolve(args.capture)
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


def cmd_runs_list(args, out) -> int:
    _, _, store = _context(args)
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


def cmd_runs_show(args, out) -> int:
    _, _, store = _context(args)
    r = store.run(args.run)
    if r is None:
        out.write(f"error: no run {args.run}\n")
        return 2
    out.write(
        json.dumps({**r, "items": store.run_messages(args.run, args.limit)}, indent=2, default=str)
        + "\n"
    )
    return 0


def cmd_runs_compare(args, out) -> int:
    _, _, store = _context(args)
    a, b = store.run(args.a), store.run(args.b)
    if a is None or b is None:
        out.write("error: no such run\n")
        return 2
    res = compare_runs(a, store.run_messages(args.a), b, store.run_messages(args.b), args.tolerance)
    out.write(json.dumps(res, indent=2, default=str) + "\n" if args.json else compare_text(res))
    return 0


def add_commands(sub) -> None:
    def db(p):
        p.add_argument("--db", help="message database (default from the stations file)")
        p.add_argument("--data-dir", help="data directory (default /srv/sdr)")

    p = sub.add_parser("captures", help="recordings (SigMF) for the workbench")
    csub = p.add_subparsers(dest="captures_command", required=True)
    c = csub.add_parser("list", help="recordings under the data directory")
    c.add_argument("--dir", action="append", default=[], help="look here instead (repeatable)")
    c.add_argument("--data-dir")
    c.add_argument("--json", action="store_true")
    c.set_defaults(func=cmd_captures_list)
    c = csub.add_parser("show", help="metadata and annotations of one recording")
    c.add_argument("capture", help="path to x.sigmf-meta")
    c.set_defaults(func=cmd_captures_show)
    c = csub.add_parser("annotate", help="write a run's decodes into the recording (SigMF)")
    c.add_argument("capture")
    c.add_argument("--run", type=int, required=True)
    db(c)
    c.set_defaults(func=cmd_captures_annotate)

    r = sub.add_parser("replay", help="run a station's decoder on a recording")
    r.add_argument("capture", help="path to x.sigmf-meta")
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
