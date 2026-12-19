"""Pagers panel: POCSAG, FLEX and 5-tone pages, live and from recordings.

Live: a radio runs multimon-ng (the `pager` feature, POCSAG 512/1200/2400 by
default; FLEX, FLEX_NEXT and the 5-tone selective calls ZVEI, CCIR, EEA and
EIA on request, as far as the installed multimon-ng has them) on DAPNET
439.9875 MHz or a channel you choose; its pages land in the message store,
and the panel shows the latest ones and who is paged most. Recordings:
sdrdsp's own POCSAG decoder (sdrdsp.gadgets.pocsag, every speed, two-bit
error correction) reads a SigMF file from the data folder, so a page can be
checked without multimon-ng and without a radio; its FLEX and 5-tone
decoders (sdrdsp.gadgets.flex and .selcall) read the same recording on
request. The self-test sends
made-up pages through noise and reads them back.

Receive only. Pages that are not meant for the public (most non-amateur
paging) are protected by telecommunications secrecy in many countries; the
panel shows the active region's note. DAPNET is amateur radio.
"""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from . import boxconf
from .invent import PanelError, Slot, inside, list_inputs, sdrdsp_json
from .processio import CONTROL_BUSY, run_control
from .tracks import level_of

DAPNET_HZ = 439_987_500
SELCALL_MODES = ("ZVEI1", "ZVEI2", "ZVEI3", "DZVEI", "PZVEI", "EEA", "EIA", "CCIR")
MODES = ("POCSAG512", "POCSAG1200", "POCSAG2400", "FLEX", "FLEX_NEXT", *SELCALL_MODES)
DEFAULT_MODES = MODES[:3]
DECODERS = ("pocsag", "flex", "selcall")  # sdrdsp's own, for recordings


def parse_decoders(value: Any) -> list[str]:
    """The recording decoders asked for (default POCSAG), refused if unknown."""
    if value in (None, "", []):
        return ["pocsag"]
    items = value if isinstance(value, list) else str(value).split(",")
    chosen = [str(v).strip().lower() for v in items if str(v).strip()]
    bad = [v for v in chosen if v not in DECODERS]
    if bad or not chosen or len(chosen) > len(DECODERS):
        raise ValueError(f"decoders: some of {', '.join(DECODERS)}")
    return list(dict.fromkeys(chosen))


PROBE_TIMEOUT_S = 5.0
# What a pager receiver may tune: VHF and UHF paging (and 70 cm DAPNET).
FREQ_RANGE = (25e6, 1000e6)
DECODE_TIMEOUT_S = 600.0
RECENT = 200
TOP_RICS = 25
MAX_SCAN = 5000  # pages read for the counts (newest first)


def summary(items: list[dict]) -> dict:
    """Per-RIC counts and the speeds heard, from /api/messages items."""
    rics: dict[str, dict] = {}
    protocols: dict[str, int] = {}
    for m in items:
        d = m.get("data") or {}
        proto = str(d.get("protocol") or "?")
        protocols[proto] = protocols.get(proto, 0) + 1
        ric = str(m.get("ident") or d.get("address") or "?")
        r = rics.setdefault(
            ric, {"ric": ric, "count": 0, "first": m["time"], "last": 0.0, "message": ""}
        )
        r["count"] += 1
        r["first"] = min(r["first"], m["time"])
        if m["time"] >= r["last"]:
            r["last"] = m["time"]
            r["message"] = str(d.get("message") or "")
            r["protocol"] = proto
    top = sorted(rics.values(), key=lambda r: (-r["count"], -r["last"]))[:TOP_RICS]
    return {"rics": top, "ric_count": len(rics), "protocols": protocols}


def page_row(m: dict) -> dict:
    d = m.get("data") or {}
    return {
        "time": m["time"],
        "station": m.get("station"),
        "protocol": d.get("protocol"),
        "ric": m.get("ident") or d.get("address"),
        "function": d.get("function"),
        "message": d.get("message") or "",
        "level": level_of(d),
    }


def region_notes(config: Any) -> list[str]:
    """The active regions' notes about pagers (telecom secrecy and the like)."""
    if config is None:
        return []
    from . import regions

    try:
        active = regions.active(config)
    except Exception:  # a bad regions: line is reported elsewhere
        return []
    return [f"{r.code}: {n}" for r in active for n in r.notes if "pager" in n.lower()]


def parse_freq(value: Any) -> int:
    from .units import parse_freq as parse_typed

    try:
        hz = float(parse_typed(str(value)))
    except (TypeError, ValueError):
        raise ValueError(f"bad frequency {value!r} (e.g. 439.9875M)") from None
    if not FREQ_RANGE[0] <= hz <= FREQ_RANGE[1]:
        raise ValueError("pager channels are between 25 MHz and 1 GHz")
    return round(hz)


class _ProbeBusy(Exception):
    """No control slot was free, so no capability result exists to cache."""


def multimon_modes(run=None, binary: str = "multimon-ng") -> set[str] | None:
    """The demodulators the installed multimon-ng lists, or None when it cannot be asked.

    FLEX_NEXT and some 5-tone modes are newer than the multimon-ng of older
    systems; offering only what the binary has keeps a listen from failing. The
    banner goes through the bounded control runner: an oversized reply (exit
    125) lists no demodulators. Only a slot refusal raises _ProbeBusy."""
    try:
        res = (run or run_control)([binary, "-h"], timeout=PROBE_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode == 125 and res.stderr == CONTROL_BUSY:
        raise _ProbeBusy
    for line in f"{res.stderr or ''}\n{res.stdout or ''}".splitlines():
        if line.startswith("Available demodulators:"):
            return set(line.split(":", 1)[1].split())
    return None


def parse_modes(value: Any, available: set[str] | None = None) -> list[str]:
    if value in (None, "", []):
        return list(DEFAULT_MODES)
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError("modes must be a list, e.g. ['POCSAG1200']")
    bad = [v for v in value if v not in MODES]
    if bad:
        raise ValueError(f"unknown mode {bad[0]!r} (known: {', '.join(MODES)})")
    missing = [v for v in value if available is not None and v not in available]
    if missing:
        raise ValueError(
            f"multimon-ng on this box has no {missing[0]} (an older version?); "
            f"it offers {', '.join(m for m in MODES if m in available) or 'none of these'}"
        )
    return [m for m in MODES if m in value]


def make_extension(args, config, manager):
    from .extensions import Extension

    settings = getattr(manager, "settings", None)
    data_dir = Path(settings.data_dir) if settings else boxconf.data_dir()

    class Pagers(Extension):
        name = "pagers"
        script = "pagers.js"
        page = "decode"

        def __init__(self):
            self.slot = Slot()
            self._demo: dict | None = None
            self.last_decode: dict | None = None
            self._modes: set[str] | None = None
            self._probed = False
            self._probe_lock = threading.Lock()

        def available_modes(self) -> set[str] | None:
            """What the local multimon-ng can decode (asked once per run of sdrbox)."""
            with self._probe_lock:
                if not self._probed:
                    try:
                        self._modes = multimon_modes()
                    except _ProbeBusy:
                        return None  # retry on the next request
                    self._probed = True
                return self._modes

        # -- live -----------------------------------------------------------------

        def receivers(self) -> list[dict]:
            """Every radio and whether it can run the pager decoder."""
            from .capabilities import menu

            out = []
            try:
                entries = menu(manager)
            except Exception as exc:  # no radios configured: say why, keep the panel
                return [{"device": "", "ok": False, "why": str(exc)}]
            for dev, entry in entries.items():
                item = next((f for f in entry["features"] if f["id"] == "pager"), None)
                if item is None:
                    continue
                row = {"device": dev, "driver": entry["driver"], "ok": item["ok"]}
                if not item["ok"]:
                    row["why"] = item.get("why", "")
                out.append(row)
            return out

        def running(self) -> list[dict]:
            """Pager stations (stations file or the panel's) and their jobs."""
            stations = {**manager.config.stations, **getattr(manager, "quick", {})}
            jobs = manager.supervisor.jobs()
            out = []
            for name, st in stations.items():
                if st.decoder != "multimon":
                    continue
                job = jobs.get(name)
                out.append(
                    {
                        "station": name,
                        "device": st.device,
                        "freq": st.freq,
                        "modes": st.extra.get("modes", list(DEFAULT_MODES)),
                        "state": job.state if job else "stopped",
                        "since": job.started_at if job else None,
                        "quick": name not in manager.config.stations,
                    }
                )
            return out

        def pages(self, days: float, ric: str | None) -> dict:
            store = getattr(manager, "message_store", None)
            if store is None:
                return {"store": False, "items": [], "total": 0, **summary([])}
            since = time.time() - days * 86400
            every = store.search(kind="pager", since=since, limit=MAX_SCAN)["items"]
            shown = [m for m in every if not ric or str(m.get("ident")) == ric]
            return {
                "store": True,
                "total": len(shown),
                "capped": len(every) >= MAX_SCAN,
                "items": [page_row(m) for m in shown[:RECENT]],
                **summary(every),
            }

        def listen(self, device: str, freq: Any, modes: Any) -> dict:
            from .capabilities import station_for

            hz = parse_freq(freq if freq not in (None, "") else DAPNET_HZ)
            fields = {"modes": parse_modes(modes, self.available_modes())}
            st = station_for(device, "pager", manager, freq=hz, fields=fields)
            return manager.start_quick(st).summary()

        # -- recordings ------------------------------------------------------------

        def decode(self, rel: str, freq: Any, baud: Any, decoders: Any = None) -> dict:
            path = inside(data_dir, rel)
            chosen = parse_decoders(decoders)
            argv = ["pagers", str(path), "--decoders", ",".join(chosen)]
            if freq not in (None, ""):
                argv += ["--freq", str(parse_freq(freq))]
            baud = str(baud or "auto")
            if baud not in ("auto", "512", "1200", "2400"):
                raise ValueError("baud: auto, 512, 1200 or 2400")
            argv += ["--baud", baud]
            res = sdrdsp_json(argv, DECODE_TIMEOUT_S, slot=self.slot)
            res = {**res, "input": path.relative_to(data_dir.resolve()).as_posix()}
            res["time"] = time.time()
            self.last_decode = res
            return res

        def demo(self) -> dict:
            if self._demo is None:  # deterministic: once per run of sdrbox
                self._demo = {**sdrdsp_json(["pocsag-demo"], 60), "time": time.time()}
            return self._demo

        def routes(self, app):
            import asyncio

            from fastapi import Body, HTTPException

            from .leases import DeviceBusy
            from .manager import StationError

            def answer(fn, *a):
                try:
                    return fn(*a)
                except PanelError as exc:
                    msg = str(exc)
                    code = 409 if "still running" in msg else 499 if msg == "cancelled" else 422
                    raise HTTPException(code, msg) from None
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from None

            @app.get("/api/pagers")
            def pagers(days: float = 7.0, ric: str | None = None):
                days = max(0.01, min(days, 90.0))
                have = self.available_modes()
                return {
                    "dapnet_hz": DAPNET_HZ,
                    "modes": [m for m in MODES if have is None or m in have],
                    "modes_checked": have is not None,
                    "default_modes": list(DEFAULT_MODES),
                    "receivers": self.receivers(),
                    "running": self.running(),
                    "notes": region_notes(config),
                    "days": days,
                    "decoding": self.slot.view(),
                    "last_decode": self.last_decode,
                    **self.pages(days, (ric or "").strip() or None),
                }

            @app.get("/api/pagers/files")
            def files():
                items = [f for f in list_inputs(data_dir) if f["path"].endswith(".sigmf-meta")]
                return {"data_dir": str(data_dir), "files": items}

            @app.post("/api/pagers/start")
            def start(b: dict = Body(default={})):  # noqa: B008
                device = str(b.get("device") or "")
                try:
                    return self.listen(device, b.get("freq"), b.get("modes"))
                except ValueError as exc:
                    msg = str(exc)
                    raise HTTPException(404 if msg.startswith("unknown d") else 409, msg) from None
                except (StationError, DeviceBusy) as exc:
                    raise HTTPException(409, str(exc)) from None

            @app.post("/api/pagers/decode")
            async def decode(b: dict = Body(default={})):  # noqa: B008
                return await asyncio.to_thread(
                    answer,
                    self.decode,
                    str(b.get("path", "")),
                    b.get("freq"),
                    b.get("baud"),
                    b.get("decoders"),
                )

            @app.post("/api/pagers/cancel")
            def cancel():
                return {"cancelled": self.slot.cancel()}

            @app.post("/api/pagers/demo")
            async def demo():
                return await asyncio.to_thread(answer, self.demo)

        def status(self) -> dict[str, Any] | None:
            run = [r for r in self.running() if r["state"] in ("running", "starting")]
            return {"listening": [r["station"] for r in run]} if run else None

    return Pagers()
