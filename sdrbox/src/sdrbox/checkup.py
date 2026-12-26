"""Station check-up: is the antenna quiet, what disturbs it, where is it deaf, what to do.

For one radio and one frequency `sdrdsp steady` measures the noise floor and every carrier
that never stops, and looks whether such carriers sit on the multiples of a reference clock
(10 MHz). This module picks the radio, keeps the results, sets the last one beside the one
before, adds what the antenna survey and the comparison with online aircraft found out about
directions, and says in plain words what it means and what to do.

    System page, panel "Station check-up"
    sdrbox checkup airspy --freq 145M
    sdrbox checkup --last

    GET  /api/checkup            radios, frequencies, the check that runs, results, coverage
    POST /api/checkup/run        {"device", "freq", "take_over"}: start one, half a minute
    POST /api/checkup/cancel     stop it

A check needs the radio for itself. With `take_over` its station pauses and goes on
afterwards. It only receives, and it never starts by itself.

Where the limits in the advice come from (docs/checkup.md): a carrier with 1 % of the power of
the noise cost the aircraft decoder nothing that could be measured, one as strong as the noise
cost it 10 to 28 % of the messages (issue 413). A line in a narrow channel disturbs from the
noise of that channel on.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import biastee, origin, oscompat, rfmeasure
from .extensions import Extension
from .leases import DeviceBusy
from .processio import run_control

OWNER = "station check-up"
FILE = "checkups.json"
KEEP = 200
SHOWN = 12
TIMEOUT_S = 180.0
REFERENCE = "10M"
SAME_PPM = 5.0  # a line that moved less is the same one: crystals drift
NOISE_STEP_DB = 3.0
SOME_PCT, MUCH_PCT = 10.0, 100.0  # of the noise, all lines together
CHANNEL_HZ = 12_500.0
STILL = "nothing steady disturbs it"

# What people look at, for a radio without a station.
FREQUENCIES = {
    "adsb": ("Aircraft, 1090 MHz", 1090e6),
    "2m": ("2 m, 145 MHz", 145e6),
    "70cm": ("70 cm, 433.5 MHz", 433.5e6),
    "wx137": ("Weather satellites, 137.5 MHz", 137.5e6),
    "airband": ("Airband, 125 MHz", 125e6),
    "ais": ("Ships, 162 MHz", 162e6),
    "l1": ("GPS, 1575.42 MHz", 1575.42e6),
}


class CheckupError(Exception):
    def __init__(self, text: str, status: int = 409) -> None:
        super().__init__(text)
        self.status = status


def mhz(freq: float) -> str:
    return f"{freq / 1e6:.4f}".rstrip("0").rstrip(".") + " MHz"


def day(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


def number(x: Any, low: float, high: float) -> float | None:
    if isinstance(x, bool) or not isinstance(x, int | float) or not math.isfinite(x):
        return None
    return float(x) if low <= x <= high else None


def read_row(text: str) -> dict:
    """The one line of `sdrdsp steady`, checked: a damaged one is no result."""
    rows = []
    for line in text.splitlines():
        if line.lstrip().startswith("{") and len(line) < 65536:
            with contextlib.suppress(ValueError, RecursionError):
                rows.append(json.loads(line))
    rows = [r for r in rows if isinstance(r, dict) and r.get("event") == "steady"]
    if len(rows) != 1:
        tail = text.strip().splitlines()[-1:] or ["no output"]
        raise CheckupError(f"the measurement failed: {tail[0][-300:]}", 502)
    (row,) = rows
    ok = all(
        number(row.get(k), low, high) is not None
        for k, low, high in (
            ("freq", 1e3, 1e10), ("rate", 1e4, 1e8), ("gain", -200, 200),
            ("floor_dbfs_hz", -300, 50), ("clip_pct", 0, 100),
        )
    )  # fmt: skip
    lines = row.get("carriers")
    if not ok or not isinstance(lines, list) or len(lines) > 100:
        raise CheckupError("the measurement failed: a value is missing", 502)
    for c in lines:
        if not isinstance(c, dict) or any(
            number(c.get(k), low, high) is None
            for k, low, high in (
                ("freq", 1e3, 1e10),
                ("channel_db", -200, 200),
                ("noise_pct", 0, 1e12),
            )
        ):
            raise CheckupError("the measurement failed: a line without its values", 502)
    return row


# -- what it means -------------------------------------------------------------------


def same_line(a: float, b: float) -> bool:
    return abs(a - b) <= max(200.0, SAME_PPM * 1e-6 * a)


def changes(row: dict, before: dict | None) -> dict | None:
    """The same check earlier: how the noise moved, which lines are new or gone."""
    if before is None:
        return None
    new = [c for c in row["carriers"] if c["from"] == "outside"]
    old = [c for c in before["carriers"] if c["from"] == "outside"]
    return {
        "time": before["time"],
        "noise_db": round(row["floor_dbfs_hz"] - before["floor_dbfs_hz"], 1),
        "new": [c["freq"] for c in new if not any(same_line(c["freq"], o["freq"]) for o in old)],
        "gone": [o["freq"] for o in old if not any(same_line(c["freq"], o["freq"]) for c in new)],
    }


def _list(freqs: list[float]) -> str:
    more = f" and {len(freqs) - 4} more" if len(freqs) > 4 else ""
    return ", ".join(mhz(f) for f in freqs[:4]) + more


def advise(row: dict, clock: str = "internal") -> list[dict]:
    """Findings in plain words, the ones that need something first: {"level", "text"}."""
    out = []

    def say(level: str, text: str) -> None:
        out.append({"level": level, "text": text})

    if row["clip_pct"] >= 0.01:
        say(
            "warn",
            f"Samples clip at gain {row['gain']:g}: a strong transmitter near by overloads the "
            "radio. Use less gain, or a filter for this band in front of the radio.",
        )
    outside = [c for c in row["carriers"] if c["from"] == "outside"]
    inside = [c for c in row["carriers"] if c["from"] != "outside"]
    share = sum(c["noise_pct"] for c in outside)
    comb = row.get("comb") or {}
    verdict = comb.get("verdict")
    if share >= SOME_PCT:
        cost = (
            "as strong as all the noise together. A receiver of the whole band, such as one for "
            "aircraft, loses a tenth to a quarter of the weak messages to it"
            if share >= MUCH_PCT
            else f"with {share:.0f} % of the power of the noise. That can cost a receiver of the "
            "whole band some of the weakest messages"
        )
        many = (
            "1 carrier that never stops"
            if len(outside) == 1
            else f"{len(outside)} carriers that never stop"
        )
        say("warn", f"{many}, {cost}.")
    on = [
        c for c in outside if abs(c["freq"] - row["freq"]) <= CHANNEL_HZ / 2 and c["channel_db"] > 0
    ]
    if on:
        say(
            "warn",
            f"One stands on your frequency, at {mhz(on[0]['freq'])}, {on[0]['channel_db']:.0f} dB "
            "over the noise of a narrow channel. Weak stations there are covered by it. It may "
            "also be a transmitter you want to hear, such as a beacon.",
        )
    if verdict in ("yes", "likely"):
        name = mhz(comb["reference"])
        hits = len(comb["found"])
        sure = "Carriers sit" if verdict == "yes" else "It may be that carriers sit"
        own = clock == "external" and abs(comb["ppm"]) < 1.0
        weak = share < SOME_PCT and not on
        off = "" if abs(comb["ppm"]) < 1.0 else (
            f" They are all off by {comb['ppm']:+.0f} ppm, which is the error of this radio's own crystal."
        )  # fmt: skip
        say(
            "warn" if verdict == "yes" and not own and not weak else "info",
            f"{sure} on the multiples of {name}: {hits} of {len(comb['looked_at'])} looked at."
            f"{off} "
            + (
                "This radio runs from that reference and has it inside, so this alone proves "
                "nothing. Take the reference's cable off the radio, plug its USB in again, and "
                "check once more: what stays comes through the antenna."
                if own
                else "So a reference clock leaks into the antenna. "
                + ("It is weak here, and can be stronger on other bands. " if weak else "")
                + "Try the clock on a supply of its own, such as a power bank, in place of a long "
                "USB cable, a short and well shielded 10 MHz cable, more distance between the clock "
                "with its cables and the antenna, and ferrites."
            ),
        )
    elif verdict == "no":
        say("ok", f"No sign of a {mhz(comb['reference'])} reference at its multiples near by.")
    was = row.get("before")
    if was:
        if abs(was["noise_db"]) >= NOISE_STEP_DB:
            more = was["noise_db"] > 0
            say(
                "warn",
                f"{abs(was['noise_db']):.0f} dB {'more' if more else 'less'} noise than on "
                f"{day(was['time'])}, with the same radio and gain. "
                + (
                    "Something near the antenna was switched on, or the antenna or its cable changed."
                    if more
                    else "Good if a source is gone. If you changed nothing, look at the plugs and the "
                    "cable of the antenna: with less noise often comes less signal."
                ),
            )
        else:
            say("ok", f"The noise is as on {day(was['time'])} ({was['noise_db']:+.1f} dB).")
        if was["new"]:
            say("info", f"New since then: {_list(was['new'])}.")
        if was["gone"]:
            say("info", f"Gone since then: {_list(was['gone'])}.")
    if row.get("adc_limited"):
        say(
            "info",
            f"At gain {row['gain']:g} the noise is that of the radio itself, not of the antenna. A "
            "source of noise near the antenna could hide under it.",
        )
    if inside:
        say(
            "info",
            f"{len(inside)} lines come from the radio itself: they move along with its tuning. "
            "No work on the antenna changes them."
            if len(inside) > 1
            else "1 line comes from the radio itself: it moves along with its tuning. No work on the "
            "antenna changes it.",
        )
    if not outside:
        say("ok", f"Around {mhz(row['freq'])} {STILL}.")
    elif share < SOME_PCT and not on:
        few = "1 weak carrier" if len(outside) == 1 else f"{len(outside)} weak carriers"
        say("ok", f"{few} from outside, too weak to matter for a receiver of the whole band.")
    if not was:
        say(
            "info",
            "This is the first check here. Its worth is in the next one: change one thing, a "
            "cable, a supply, the place of the antenna, and check again.",
        )
    order = {"warn": 0, "ok": 1, "info": 2}
    return sorted(out, key=lambda x: order[x["level"]])


def coverage(manager: Any, data_dir: Path | None = None) -> list[dict]:
    """What is known about directions, from tools that listened for longer. Reads only."""
    out = []
    engine = getattr(manager, "antenna_survey", None)
    run = None
    if engine is not None:
        with contextlib.suppress(Exception):
            run = engine.latest_coverage()
    for r in ((run or {}).get("result") or {}).get("receivers", []):
        gaps = [f"{g['from_deg']:03.0f} to {g['to_deg']:03.0f}" for g in r.get("gaps", [])]
        text = (
            f"Little or nothing heard from {', '.join(gaps)} degrees."
            if gaps
            else "No direction without reception."
        )
        out.append(
            {"source": "survey", "device": r.get("device") or r.get("name") or "", "gaps": len(gaps),
             "time": run["result"].get("finished"), "text": text, "advice": (r.get("advice") or [])[:2]}
        )  # fmt: skip
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError, IndexError):
        if data_dir is not None:
            from .adsbonline import advice

            last = json.loads((data_dir / "adsb-online.json").read_text(encoding="utf-8"))[-1]
            if last["total"]["share"] is not None:
                heard, more = 100 * last["total"]["share"], advice(last)[:2]
                out.append(
                    {"source": "online", "device": "", "time": last["to"], "advice": more,
                     "gaps": sum(a.startswith("Little is heard from") for a in more),
                     "text": f"It heard {heard:.0f} % of the aircraft that an online service knew."}
                )  # fmt: skip
    return out


# -- the results that are kept --------------------------------------------------------


class Results:
    """One file, newest last."""

    def __init__(self, path: Path, clock: Callable[[], float] = time.time) -> None:
        self.path = path
        self.clock = clock
        self._lock = threading.Lock()

    def all(self) -> list[dict]:
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        good = []
        for r in rows if isinstance(rows, list) else []:
            if not isinstance(r, dict) or number(r.get("time"), 0, 1e11) is None:
                continue
            with contextlib.suppress(CheckupError):
                read_row(json.dumps(r))
                good.append(r)
        return good[-KEEP:]

    def before(self, row: dict) -> dict | None:
        """The last check that can be set beside this one: same radio, place in the band, gain."""

        def same(r: dict) -> bool:
            keys = ("device", "key", "freq", "rate", "gain", "bias_tee", "simulated")
            return all(r.get(k) == row.get(k) for k in keys)

        return next((r for r in reversed(self.all()) if same(r)), None)

    def add(self, row: dict) -> str:
        """Keep it. "" or why that did not work."""
        with self._lock:
            rows = [*self.all(), row][-KEEP:]
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                part = self.path.with_suffix(".tmp")
                part.write_text(json.dumps(rows), encoding="utf-8")
                os.replace(part, self.path)
            except OSError as exc:
                return f"the result could not be kept: {exc.strerror}"
        return ""


def finish(row: dict, results: Results, clock: str) -> dict:
    row["before"] = changes(row, results.before(row))
    row["findings"] = advise(row, clock)
    problem = results.add(row)
    if problem:
        row["findings"].append({"level": "info", "text": problem[0].upper() + problem[1:] + "."})
    return row


def options(r: Any, config: Any) -> dict[str, str]:
    """The driver's settings for this radio, with its antenna power said either way: a program
    before may have left it on."""
    out = biastee.device_settings(r.spec, r.device.driver)
    if biastee.controllable(r.device.driver, r.device, r.spec, config):
        out.update(biastee.soapy_setting(r.device.driver, bool(r.spec.bias_tee)))
    return out


def command(target: str, freq: float, gain: float, settings: dict[str, str]) -> list[str]:
    from .calibration import _prefix

    argv = [
        *_prefix(None, None), "steady", target, "--freq", f"{freq:.0f}", "--gain", f"{gain:g}",
        "--comb", REFERENCE,
    ]  # fmt: skip
    for k, v in settings.items():
        argv += ["--setting", f"{k}={v}"]
    return argv


# -- on the dashboard --------------------------------------------------------------------


class Checkup(Extension):
    name = "checkup"
    script = "checkup.js"
    page = "system"

    def __init__(
        self,
        manager: Any,
        results: Results,
        data_dir: Path | None = None,
        runner: Callable[[list[str], float], tuple[int, str]] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.manager = manager
        self.results = results
        self.data_dir = data_dir
        self.runner = runner or self._run
        self.clock = clock
        self.radios_of = rfmeasure.Measurer(manager)
        self.running: dict | None = None
        self.problem = ""
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._taken = ""  # why the check had to let its radio go
        self._ending = False  # it gives the radio back itself
        self._child: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None

    def attach(self, manager: Any) -> None:
        manager.preempt.append(self.give_way)

    def give_way(self, key: str, why: str) -> None:
        """Somebody else gets the radio, or a planned run begins on it: the check ends."""
        run = self.running
        if run is not None and not self._ending and self.manager.device_key(run["device"]) == key:
            self._taken = why
            self.cancel()

    @property
    def demo(self) -> bool:
        return self.radios_of.demo

    # -- what can be checked ----------------------------------------------------------
    def frequencies(self, name: str) -> list[dict]:
        """What the radio's stations listen to, then what people usually look at."""
        from .capabilities import ranges

        conf = self.manager.config
        r = self.manager.resolved[name]
        driver = r.device.driver if r.device else r.spec.match.get("driver", "")
        reach = ranges(driver, dict(r.spec.options))
        out: list[dict] = []

        def add(label: str, freq: Any) -> None:
            try:
                f = float(freq)
            except (TypeError, ValueError):
                return
            fits = any(lo <= f - 5e5 and f + 5e5 <= hi for lo, hi in reach)
            if fits and not any(abs(f - x["freq"]) < 1e3 for x in out):
                out.append({"label": label, "freq": f})

        active = {j.name for j in self._jobs(name)}
        stations = sorted(conf.stations_for(name), key=lambda s: (s.name not in active, s.name))
        for s in stations[:8]:
            add(f"{s.name}, {mhz(s.freq)}" if s.freq else s.name, s.freq)
        for label, freq in FREQUENCIES.values():
            add(label, freq)
        return out

    def _jobs(self, name: str) -> list[Any]:
        try:
            return self.manager.supervisor.active_on(self.manager.device_key(name))
        except Exception:
            return []

    def radios(self, freq: float | None = None) -> list[dict]:
        keep = ("device", "driver", "gain", "bias", "busy", "ok", "take_over", "why", "receiver_id")
        silent = getattr(self.manager, "silent", {})
        planned = getattr(self.manager, "planned", lambda name: None)
        known = getattr(self.manager.config, "stations", {})
        out = []
        for r in self.radios_of.radios(freq):
            name = r["device"]
            row = {k: r[k] for k in keep}
            if name in silent:
                row.update(ok=False, take_over=False, why="does not answer on USB")
            elif (run := planned(name)) is not None:
                row.update(ok=False, take_over=False, why=f"kept for {run.title}")
            elif row["take_over"]:
                # Only what can go on afterwards as it was may pause.
                once = [j.name for j in self._jobs(name) if j.name not in known]
                if once:
                    row.update(take_over=False, why=f"busy with {once[0]}: stop it first")
            out.append({**row, "frequencies": self.frequencies(name)})
        return out

    # -- one check ------------------------------------------------------------------------
    def begin(self, body: Any) -> None:
        if not isinstance(body, dict):
            raise CheckupError("send a JSON object", 422)
        freq = number(body.get("freq"), 1e6, 6e9)
        if freq is None:
            raise CheckupError("freq: a frequency in Hz, 1 MHz to 6 GHz", 422)
        name = body.get("device")
        rows = {r["device"]: r for r in self.radios(freq)}
        if not isinstance(name, str) or name not in rows:
            raise CheckupError("choose a radio of this box", 404)
        rx = rows[name]
        pause: list[str] = []
        if not rx["ok"]:
            if not (rx["take_over"] and body.get("take_over") is True):
                raise CheckupError(f"{name}: {rx['why']}")
            pause = [j.name for j in self._jobs(name)]
        # What the person saw and agreed to must still be so.
        if ("receiver_id" in body or rx["bias"]) and body.get("receiver_id") != rx["receiver_id"]:
            raise CheckupError("the radio or its station changed: look at the panel again")
        if rx["bias"] and body.get("confirm_dc") is not True:
            raise CheckupError(
                f"{name} powers its antenna. Confirm that what is connected takes DC power", 422
            )
        guard = getattr(self.manager, "tx_guard", None)
        if guard is not None and guard.session is not None:
            raise CheckupError("a transmission is on: check afterwards")
        with self._lock:
            if self.running:
                raise CheckupError("a check is running already")
            self.running = {"device": name, "freq": freq, "from": self.clock(), "paused": pause}
            self.problem = self._taken = ""
            self._ending = False
            self._cancel.clear()
        self._thread = threading.Thread(
            target=self._work, args=(name, freq, rx, pause), name="checkup", daemon=True
        )
        self._thread.start()

    def _run(self, argv: list[str], timeout: float) -> tuple[int, str]:
        def launch(*args, **kwargs):
            with self._lock:
                if self._cancel.is_set():
                    raise CheckupError("cancelled")
                self._child = subprocess.Popen(*args, **kwargs)
                return self._child

        command, env = oscompat.direct(argv)
        try:
            done = run_control(command, timeout, popen=launch, env=env)
        except subprocess.TimeoutExpired:
            return 124, f"no answer after {timeout:g} s"
        except OSError as exc:
            return 126, f"cannot run: {exc}"
        finally:
            with self._lock:
                self._child = None
        return done.returncode, done.stdout + done.stderr

    def _work(self, name: str, freq: float, rx: dict, pause: list[str]) -> None:
        stopped: list[str] = []
        key = lease = None
        trouble = []
        try:
            r = self.manager.resolved[name]
            for station in pause:
                self.manager.stop_station(station)
                stopped.append(station)
            settings: dict[str, str] = {}
            target = "simulate"
            if not self.demo:
                key = self.manager.device_key(name)
                until = time.monotonic() + (8.0 if pause else 0.0)
                while True:
                    try:
                        lease = self.manager.leases.acquire(key, OWNER)
                        break
                    except DeviceBusy as exc:
                        if time.monotonic() >= until:
                            raise CheckupError(f"{name} is busy: {exc}") from None
                        time.sleep(0.2)
                target = f"{r.device.driver}:serial={r.device.serial}"
                settings = options(r, getattr(self.manager, "config", None))
            code, text = self.runner(command(target, freq, rx["gain"], settings), TIMEOUT_S)
            if self._cancel.is_set():
                raise CheckupError("cancelled")
            row = read_row(text)
            if code:
                raise CheckupError(f"the measurement failed (exit {code})")
            row.update(
                device=name, key=r.device.key if r.device else "", time=self.clock(),
                bias_tee=bool(rx["bias"]), simulated=self.demo,
            )  # fmt: skip
            finish(row, self.results, r.spec.clock)
        except Exception as exc:
            trouble.append(self._taken or str(exc) or type(exc).__name__)
        finally:
            self._ending = True
            if lease is not None:
                self.manager.leases.release(key, OWNER, lease)
            for station in stopped:
                try:
                    self._go_on(name, station)
                except Exception as exc:  # its card shows it too
                    trouble.append(f"{station} did not start again: {exc}")
            with self._lock:
                self.problem = "; ".join(trouble)
                self.running = None

    def _go_on(self, name: str, station: str) -> None:
        """Start the paused station again, unless the radio went to somebody else."""
        planned = getattr(self.manager, "planned", lambda name: None)
        until = time.monotonic() + (3.0 if self._taken else 0.0)
        while (run := planned(name)) is None and time.monotonic() < until:
            time.sleep(0.05)  # a run that has just begun is noted a moment later
        if run is not None:  # it gives the radio back to the station that had it
            run.previous = run.previous or station
            self.manager.stopped.discard(station)
        elif not self._taken and not self._jobs(name):
            with origin.by("back", "the station check-up"):
                self.manager.start_station(station)

    def cancel(self) -> None:
        with self._lock:
            self._cancel.set()
            child = self._child
        if child is not None and child.poll() is None:
            with contextlib.suppress(OSError):
                oscompat.signal_group(child.pid, oscompat.SIGKILL, fallback=child.kill)

    # -- what the panel shows ---------------------------------------------------------------
    def view(self) -> dict:
        latest: dict[tuple, dict] = {}
        for r in self.results.all():
            if bool(r.get("simulated")) == self.demo:
                latest.pop(k := (r.get("device"), r["freq"]), None)
                latest[k] = r
        return {
            "now": self.clock(),
            "simulated": self.demo,
            "radios": self.radios(),
            "running": self.running,
            "problem": self.problem,
            "results": list(reversed(latest.values()))[:SHOWN],
            "coverage": coverage(self.manager, self.data_dir),
        }

    def stop(self) -> None:
        self.cancel()
        if self._thread is not None:
            self._thread.join(5)

    def routes(self, app: Any) -> None:
        from fastapi import Body, HTTPException

        @app.get("/api/checkup")
        def view():
            return self.view()

        @app.post("/api/checkup/run")
        def run(data: Any = Body(default=None)):  # noqa: B008
            try:
                self.begin(data)
            except CheckupError as exc:
                raise HTTPException(exc.status, str(exc)) from None
            return self.view()

        @app.post("/api/checkup/cancel")
        def cancel():
            self.cancel()
            return self.view()


def make_extension(args: Any, config: Any, manager: Any) -> Checkup:
    folder = Path(manager.settings.data_dir)
    return Checkup(manager, Results(folder / FILE), folder)


# -- on the command line --------------------------------------------------------------------


def text(row: dict) -> str:
    lines = [f"{row['device']} around {mhz(row['freq'])}, {day(row['time'])}"]
    lines.append(f"  noise {row['floor_dbfs_hz']:.1f} dBFS/Hz at gain {row['gain']:g}")
    marks = {"warn": "!", "ok": "+", "info": "-"}
    lines += [f"  {marks.get(f['level'], '-')} {f['text']}" for f in row.get("findings", [])]
    if row["carriers"]:
        lines.append(f"  {'carrier':>16}  over a 12.5 kHz channel  share of the noise  from")
    for c in row["carriers"]:
        multiple = (
            f", {c['multiple']} x {mhz(row['comb']['reference'])}" if c.get("multiple") else ""
        )
        lines.append(
            f"  {mhz(c['freq']):>16}  {c['channel_db']:>+20.1f} dB  {c['noise_pct']:>16.2g} %  "
            f"{c['from']}{multiple}"
        )
    return "\n".join(lines)


def cmd_checkup(args: Any, out: Any = None, runner: Callable | None = None) -> int:
    from . import bench, boxconf
    from . import config as cfg
    from .cli import make_backend
    from .inventory import discover_radios
    from .units import parse_freq

    out = out or sys.stdout
    results = Results(Path(args.data_dir or boxconf.data_dir()) / FILE)
    if args.last:
        rows = [r for r in results.all() if args.device in (None, r.get("device"))]
        if args.json:
            out.write(json.dumps(rows[-1:]) + "\n")
        else:
            out.write((text(rows[-1]) if rows else "no check so far") + "\n")
        return 0 if rows else 1
    try:
        conf = cfg.load(args.config)
        freq = parse_freq(args.freq)
    except (cfg.ConfigError, ValueError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    if args.device not in conf.devices:
        out.write(f"error: name a radio of the stations file: {', '.join(conf.devices)}\n")
        return 2
    r = cfg.resolve(conf, discover_radios(make_backend(args.simulate), conf))[args.device]
    if r.device is None or r.device.remote or not r.device.selectable_by_serial:
        out.write(f"error: {args.device}: {r.problem or 'not a radio of this computer'}\n")
        return 1
    from .survey import NOISE_GAIN

    if r.spec.bias_tee:
        out.write(
            f"{args.device} powers its antenna during the check, as the stations file says.\n"
        )
    settings = {} if args.simulate else options(r, conf)
    gain = NOISE_GAIN.get(r.device.driver, 20.0) if args.gain is None else args.gain
    target = "simulate" if args.simulate else f"{r.device.driver}:serial={r.device.serial}"
    argv = command(target, freq, gain, settings)
    _, said = (runner or bench.run)(argv, TIMEOUT_S)
    try:
        row = read_row(said)
    except CheckupError as exc:
        out.write(f"error: {exc}. Is a station using the radio? Stop it first\n")
        return 1
    row.update(
        device=args.device, key=r.device.key, time=time.time(), simulated=bool(args.simulate)
    )
    row["bias_tee"] = bool(r.spec.bias_tee)
    finish(row, results, r.spec.clock)
    out.write((json.dumps(row) if args.json else text(row)) + "\n")
    return 0


def add_commands(sub: Any) -> None:
    p = sub.add_parser("checkup", help="noise and steady carriers at one radio, in plain words")
    p.add_argument("device", nargs="?", help="device name from the stations file")
    p.add_argument("--freq", default="1090M", help="the frequency that matters to you")
    p.add_argument("--gain", type=float, help="the same every time (default: as the panel)")
    p.add_argument("--last", action="store_true", help="show the last result, measure nothing")
    p.add_argument("--data-dir", help="where the results are kept (default: the box's data disk)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=lambda args, out=None: cmd_checkup(args, out))
