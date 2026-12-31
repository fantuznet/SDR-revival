"""Notice a radio that is on USB and answers nothing, say why, and bring it back.

An Airspy R2 looks for a 10 MHz signal at its clock input once, when it gets power.
If there is one, everything in the radio runs from it, also its processor and its USB
(airspyone_firmware, airspy_core.c). When that 10 MHz goes away the radio stands still:
its programs stop, no command reaches it, and Linux goes on listing it as if nothing had
happened. Its power alone brings it back: unplug its USB cable and plug it in again, or
let a hub switch it (power.py). Without the 10 MHz it then starts on its own crystal.

So every few seconds this asks each configured radio on USB that no program has open the
one question every USB device must answer (usbport.py). After two looks without an answer:

    the radio's card, the health check and the alerts say since when, why and what to do,
    and which pass is planned on the radio. The log of its failed station says it too
    the recovery of stations (autopilot.py) waits, and does not use up its tries
    an hour before a pass planned on the radio there is an alert of its own

When the radio answers again, or was plugged in again, its stations go on at once. That
holds for a radio that was unplugged for any other reason, too.

A USB reset can help a radio that only hangs, and may help an Airspy whose 10 MHz is back.
Nobody has seen that yet on a real one. So it is off until `autopilot: {usb_reset: true}`,
the switch in the Automation panel, or by hand:

    sdrbox usb-reset airspy
    POST /api/devices/{name}/usb-reset        the button in the panel Clock reference

By itself it makes 3 tries with growing pauses, says that it gave up, and stops. The count
begins again when a person acts, or after the radio worked for half an hour. A radio that
comes and goes does not start it again.

Linux only: other systems do not let a program ask. A program that keeps a silent radio
open is not seen here: `stall_timeout` ends such a station (docs/station-health.md).
"""

from __future__ import annotations

import contextlib
import logging
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from . import firmware as fw
from . import oscompat, usbport
from .bodnar import REFERENCE_HZ
from .clockref import norm_serial, same_serial
from .extensions import Extension
from .leases import DeviceBusy
from .txguard import automation_session

log = logging.getLogger(__name__)

IDS = {**fw.USB_IDS, ("0bda", "2832"): "rtlsdr", ("0bda", "2838"): "rtlsdr"}
EVERY = 10.0  # seconds between two looks
QUIET_LOOKS = 2  # looks without an answer before it is said
OPEN_LOOKS = 2  # looks with the radio open in another program, before it is named
SETTLE = 5.0  # seconds a radio is back on USB before its stations go on
AFTER_RESET = 2.0  # seconds until a radio is asked again after a reset
RESET_WAITS = (30.0, 300.0, 900.0, 3600.0)  # before each reset, the last repeats
WELL = 1800.0  # seconds a radio answers before its resets are counted anew
TEXT_EVERY = 60.0  # seconds one description stands
PASS_HOURS = 24.0  # a pass planned within this time is named
PASS_SOON = 3600.0  # seconds before a pass that a silent radio is an alert of its own
JUMP = 5.0  # seconds the time of plugging in may seem to move
OWNER = "usb reset"
REPLUG = "unplug the radio's USB cable and plug it in again"


class ResetError(Exception):
    def __init__(self, text: str, status: int = 409) -> None:
        super().__init__(text)
        self.status = status


@dataclass
class Seen:
    """What the looks at one radio have found."""

    serial: str = ""
    key: str = ""
    here: bool | None = None  # on USB at the last look, None: never looked
    plugged: float | None = None
    back: float | None = None  # plugged in again, and its stations not told yet
    quiet: int = 0
    since: float = 0.0
    well: float | None = None
    opened: int = 0
    text_at: float = 0.0
    resets: int = 0
    next_reset: float = 0.0
    gave_up: bool = False
    result: str = ""


def _clock(t: float) -> str:
    return time.strftime("%H:%M", time.localtime(t))


class RefWatch(Extension):
    name = "refwatch"

    def __init__(
        self,
        manager: Any,
        *,
        power: bool = False,
        sysfs: Path = usbport.SYSFS_USB,
        dev: Path = usbport.DEV_USB,
        proc: Path = fw.PROC,
        now: Callable[[], float] = time.time,
        ask: Callable[[Path], bool | None] = usbport.answers,
        reset: Callable[[Path], str] = usbport.reset,
        settle: float = AFTER_RESET,
    ) -> None:
        self.manager = manager
        self.power = power  # --auto-power-cycle: it does more than a reset can
        self.sysfs, self.dev, self.proc = sysfs, dev, proc
        self.now, self.ask, self.reset = now, ask, reset
        self.settle = settle
        self.seen: dict[str, Seen] = {}
        self.ports: dict[str, str] = {}  # where each radio was seen last, such as 1-4.2
        self._lock = threading.RLock()  # one look or reset at a time
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._limit = 0

    # -- the parts it works with ------------------------------------------------
    @property
    def pilot(self) -> Any:
        return getattr(self.manager, "autopilot", None)

    @property
    def clock(self) -> Any:
        return getattr(self.manager, "clock_reference", None)

    @property
    def limit(self) -> int:
        """How many resets the box may try by itself, 0 = none."""
        return self.pilot.usb_resets if self.pilot else 0

    # -- looking ------------------------------------------------------------------
    def look(self) -> None:
        now = self.now()
        with self._lock:
            limit = self.limit
            if limit and not self._limit:  # a person switched it on
                for seen in self.seen.values():
                    seen.resets, seen.gave_up, seen.next_reset = 0, False, now
            self._limit = limit
            usb = fw.usb_devices(self.sysfs, IDS)
            resolved = dict(self.manager.resolved)
            for name in [n for n in self.seen if n not in resolved]:
                del self.seen[name]
                self.ports = {n: p for n, p in self.ports.items() if n != name}
                self.manager.silent.pop(name, None)
                self.manager.holders.pop(name, None)
            for name, r in sorted(resolved.items()):
                if self._stop.is_set():
                    return
                self._look_at(name, r, usb, now)

    def _entry(self, name: str, r: Any, usb: list[dict]) -> dict | bool | None:
        """The radio's row on USB, None when it is not there, False when that is unclear."""
        kind = r.spec.match.get("driver", "")
        dev = r.device
        if kind not in IDS.values() or r.spec.match.get("remote") or r.spec.match.get("node"):
            return False
        if dev is not None and (dev.remote or dev.get("node")):
            return False
        seen = self.seen.setdefault(name, Seen())
        if dev is not None:
            seen.key, seen.serial = dev.key, dev.serial
        want = seen.serial or r.spec.match.get("serial", "")
        family = [u for u in usb if u["kind"] == kind]
        if not want:
            # Without a serial number the one radio of its kind must be meant.
            others = [
                x for x in self.manager.resolved.values() if x.spec.match.get("driver") == kind
            ]
            return False if len(family) > 1 or len(others) > 1 else (family or [None])[0]

        def number(u: dict) -> str:
            return u["serial"].strip().lower().removeprefix("airspy sn:")

        hits = [u for u in family if norm_serial(number(u)) == norm_serial(want)]
        hits = hits or [u for u in family if same_serial(number(u), want)]
        return False if len(hits) > 1 else (hits or [None])[0]

    def _look_at(self, name: str, r: Any, usb: list[dict], now: float) -> None:
        entry = self._entry(name, r, usb)
        if entry is False:
            return
        seen = self.seen[name]
        if entry is None:
            self._left(name, seen, r)
            return
        if self.ports.get(name) != entry["port"]:
            others = {n: p for n, p in self.ports.items() if p != entry["port"]}
            self.ports = {**others, name: entry["port"]}
        ms = entry["connected_ms"]
        plugged = now - int(ms) / 1000 if ms.isascii() and ms.isdigit() else None
        again = seen.here is False or (
            plugged is not None and seen.plugged is not None and plugged - seen.plugged > JUMP
        )
        seen.here, seen.plugged = True, plugged
        if again:
            seen.back, seen.quiet, seen.well = plugged or now, 0, None
        if seen.back is not None and now - seen.back < SETTLE:
            return
        if usbport.claimed(entry["port"], self.sysfs):
            seen.opened += 1
            if seen.opened >= OPEN_LOOKS:
                # It was opened, so it answers. A look by SoapySDR lasts shorter.
                self._name_holder(name, seen, entry)
                self._well(name, seen, now)
            return
        seen.opened = 0
        if self.manager.holders.pop(name, None):
            self.manager.health_due.set()
        with automation_session(self.manager) as tx:
            if tx is not None:
                return  # nothing is asked while something transmits
            alive = self.ask(usbport.node(entry["busnum"], entry["devnum"], self.dev))
        if alive is None:
            if seen.back is not None:
                self._well(name, seen, now)
            return  # no access: nothing can be said about it
        if alive:
            seen.quiet = 0
            self._well(name, seen, now)
            return
        if not seen.quiet:
            seen.since = now
        seen.quiet += 1
        seen.well = None
        if seen.quiet >= QUIET_LOOKS:
            self._silent(name, seen, r, entry, now)

    def _left(self, name: str, seen: Seen, r: Any) -> None:
        was = seen.here
        seen.here, seen.plugged, seen.well, seen.back = False, None, None, None
        self.manager.holders.pop(name, None)
        if name not in self.manager.silent:
            return
        if seen.resets and seen.result:
            if was:  # Linux dropped it after a reset that did not work
                text = f"Left the USB after a reset at {_clock(self.now())}: {REPLUG}"
                self._say(name, seen, text)
            return
        del self.manager.silent[name]
        seen.quiet = 0
        if r.device is not None:
            self._refresh()
        self.manager.health_due.set()

    def _refresh(self) -> None:
        with automation_session(self.manager) as tx:
            if tx is None:
                with contextlib.suppress(Exception):
                    self.manager.refresh()

    def _well(self, name: str, seen: Seen, now: float) -> None:
        """The radio answers. Its stations go on if it was away, or did not answer."""
        if seen.well is None:
            seen.well = now
        elif now - seen.well >= WELL:
            seen.resets, seen.gave_up = 0, False
        was_silent = self.manager.silent.pop(name, None)
        if seen.back is None and was_silent is None:
            return
        how = "was plugged in again" if seen.back is not None else "answers again"
        seen.back, seen.quiet, seen.result = None, 0, ""
        self._refresh()
        if self.pilot:
            self.pilot.radio_back(name)
        self.manager.publish("sdrbox", {"event": "radio-back", "device": name, "text": how})
        self.manager.health_due.set()

    def _name_holder(self, name: str, seen: Seen, entry: dict) -> None:
        """Which program has a radio open that a station has given up on."""
        jobs = self.manager.supervisor.jobs().values()
        states = {j.state for j in jobs if j.device == seen.key}
        if "failed" not in states or states & {"starting", "running", "restarting", "held"}:
            if self.manager.holders.pop(name, None):
                self.manager.health_due.set()
            return
        found = fw.holders(entry["busnum"], entry["devnum"], self.proc)
        who = " and ".join(found) or "Another program"
        if self.manager.holders.get(name) != who:
            self.manager.holders[name] = who
            self.manager.health_due.set()

    # -- a radio that does not answer ----------------------------------------------
    def _silent(self, name: str, seen: Seen, r: Any, entry: dict, now: float) -> None:
        first = name not in self.manager.silent
        if first:
            seen.next_reset = max(seen.next_reset, now + RESET_WAITS[0])
        if first or now - seen.text_at >= TEXT_EVERY:
            self._say(name, seen, self.describe(name, seen, r))
        if first:
            text = self.manager.silent[name]
            for job in self.manager.supervisor.jobs().values():
                if job.device == seen.key and job.state in ("failed", "restarting", "stopping"):
                    job.log.append(f"{name}: {text}")
            self.manager.publish(
                "sdrbox",
                {"event": "radio-silent", "device": name, "text": "on USB, but it does not answer"},
            )
        limit = self.limit
        if not limit or seen.gave_up or now < seen.next_reset:
            return
        if self.power and r.spec.power:
            return  # power.py switches the port, that helps more surely
        if self.reference(name)[0] == "off":
            return  # it would not come back, and could leave the USB for good
        try:
            alive = self._try_reset(name, seen, entry)
        except ResetError as exc:  # in use after all: not counted
            seen.next_reset = now + RESET_WAITS[0]
            log.info("no USB reset of %s: %s", name, exc)
            return
        if alive:
            return
        seen.next_reset = self.now() + RESET_WAITS[min(seen.resets, len(RESET_WAITS) - 1)]
        if seen.resets >= limit:
            seen.gave_up = True
            self.manager.publish(
                "sdrbox", {"event": "usb-reset-gave-up", "device": name, "tries": seen.resets}
            )
        self._say(name, seen, self.describe(name, seen, r))

    def _say(self, name: str, seen: Seen, text: str) -> None:
        self.manager.silent[name] = text
        seen.text_at = self.now()
        self.manager.health_due.set()

    def _cause(self, name: str, seen: Seen, r: Any) -> str:
        """Why it stands still: "sure", "likely", "maybe" its 10 MHz, or "" for other radios."""
        if r.spec.match.get("driver") != "airspy":
            return ""
        last = self.clock.cache.find("airspy", seen.serial) if self.clock else None
        ran = last is not None and last["state"] in ("external", "lost")
        # A reading from before it was plugged in says nothing about now.
        if ran and seen.plugged is not None and last["checked"] >= seen.plugged:
            return "sure"
        return "likely" if r.spec.clock == "external" else "maybe"

    def reference(self, name: str) -> tuple[str, str]:
        """What the GPS clock on this box's USB says of the radio's 10 MHz.

        ("on" | "off" | "", a sentence). A clock that runs from another supply is not
        on USB, so nothing can be said about it."""
        ext = self.clock
        if ext is None:
            return "", ""
        conf = ext.gpsdo_conf
        try:
            rows = ext.gnss()["bodnar"]
        except Exception:
            return "", ""
        rows = [x for x in rows if not conf.serial or same_serial(x["serial"], conf.serial)]
        fed = [n for n, names in conf.feeds.items() if name in names]
        if not rows:
            if conf.serial or conf.feeds:
                return "", "The GPS clock is not on this box's USB, so look at the clock itself."
            return "", ""
        if len(rows) > 1 or not rows[0]["settings"]:
            return "", ""
        outputs = [o for o in rows[0]["settings"]["outputs"] if not fed or o["n"] in fed]
        if any(o["enabled"] and o["hz"] == REFERENCE_HZ for o in outputs):
            return "on", "The GPS clock says that its 10 MHz is on, so look at the cable."
        if fed and outputs and all(o["enabled"] is False or o["enabled"] for o in outputs):
            return "off", "The GPS clock says that this output does not give 10 MHz."
        return "", ""

    def shared(self, name: str) -> list[str]:
        """The other radios on the same 10 MHz, as far as the stations file says."""
        feeds = self.clock.gpsdo_conf.feeds if self.clock else {}
        names = {n for group in feeds.values() if name in group for n in group}
        if not names:
            names = {n for n, d in self.manager.config.devices.items() if d.clock == "external"}
        return sorted(n for n in names - {name} if n in self.manager.config.devices)

    def next_pass(self, name: str, hours: float = PASS_HOURS) -> tuple[str, float] | None:
        """The next run the schedule has planned on this radio: what, and when it starts."""
        schedule = getattr(self.manager, "scheduler", None)
        if schedule is None:
            return None
        try:
            runs = schedule.upcoming(hours)["runs"]
        except Exception:
            return None
        found = []
        for run in runs:
            start = datetime.fromisoformat(run["start"]).timestamp()
            if run["device"] == name and start > self.now():
                found.append((start, run["satellite"] or run["label"] or run["schedule"]))
        return (min(found)[1], min(found)[0]) if found else None

    def describe(self, name: str, seen: Seen, r: Any) -> str:
        """Since when, why, what to do, what else is concerned."""
        out = [f"On USB, but no answer since {_clock(seen.since)}."]
        cause = self._cause(name, seen, r)
        if cause:
            out.append(
                {
                    "sure": "It runs from its 10 MHz input and stands still without it.",
                    "likely": "Most likely its 10 MHz is gone: it stands still without it.",
                    "maybe": "If it started on a 10 MHz input, that is gone.",
                }[cause]
            )
            state, said = self.reference(name)
            out.append(said or "Check the GPS clock and its cable.")
            out.append(f"Then {REPLUG}.")
            if state != "on":
                out.append("Without the 10 MHz it starts on its own crystal.")
            if cause != "maybe" and (others := self.shared(name)):
                out.append(f"On the same clock: {', '.join(others)}.")
        else:
            out.append(f"Please {REPLUG}.")
        if seen.resets:
            tries = "1 USB reset" if seen.resets == 1 else f"{seen.resets} USB resets"
            out.append(f"{tries} did not help{', no more will follow' if seen.gave_up else ''}.")
        if planned := self.next_pass(name):
            out.append(f"Planned on it: {planned[0]} at {_clock(planned[1])}.")
        return " ".join(out)

    # -- the reset ------------------------------------------------------------------
    def _try_reset(self, name: str, seen: Seen, entry: dict) -> bool:
        """One reset and one question. ResetError when the radio is somebody's now."""
        with automation_session(self.manager) as tx:
            if tx is not None:
                raise ResetError("a transmission is on")
            if usbport.claimed(entry["port"], self.sysfs):
                who = " and ".join(fw.holders(entry["busnum"], entry["devnum"], self.proc))
                raise ResetError(f"{who or 'a program'} has the radio open")
            try:
                lease = self.manager.leases.acquire(seen.key, OWNER) if seen.key else None
            except DeviceBusy as exc:
                raise ResetError(f"in use by {exc.holder}") from None
            try:
                node = usbport.node(entry["busnum"], entry["devnum"], self.dev)
                seen.resets += 1
                seen.result = self.reset(node) or "reset"
                self._stop.wait(self.settle)
                now = {u["port"]: u for u in fw.usb_devices(self.sysfs, IDS)}.get(entry["port"])
                alive = bool(now and self.ask(usbport.node(now["busnum"], now["devnum"], self.dev)))
            finally:
                if lease is not None:
                    self.manager.leases.release(seen.key, OWNER, lease)
        if alive:
            seen.result = ""
        self.manager.publish(
            "sdrbox",
            {
                "event": "usb-reset",
                "device": name,
                "ok": alive,
                "text": "the radio answers" if alive else f"no answer ({seen.result})",
            },
        )
        if alive:
            seen.well = None
            self._well(name, seen, self.now())
        return alive

    def reset_now(self, name: str) -> dict:
        """The button and the API: one reset, asked for by a person."""
        with self._lock:
            r = self.manager.resolved.get(name)
            if r is None:
                raise ResetError(f"unknown device {name!r}", 404)
            entry = self._entry(name, r, fw.usb_devices(self.sysfs, IDS))
            if entry is False:
                raise ResetError("this radio cannot be told from another one on USB")
            if entry is None:
                raise ResetError("the radio is not on USB: plug it in again")
            seen = self.seen[name]
            seen.resets, seen.gave_up, seen.next_reset = 0, False, 0.0
            alive = self._try_reset(name, seen, entry)
            if not alive and name in self.manager.silent:
                self._say(name, seen, self.describe(name, seen, r))
            text = "The radio answers." if alive else f"No answer after the reset. Now {REPLUG}."
            return {"device": name, "ok": alive, "text": text}

    # -- what it says -----------------------------------------------------------------
    def row(self, name: str) -> dict:
        """For the clock panel."""
        seen = self.seen.get(name) or Seen()
        return {
            "silent": self.manager.silent.get(name, ""),
            "resets": seen.resets,
            "reset_limit": self.limit,
            "reset_gave_up": seen.gave_up,
        }

    def health(self) -> list:
        from .health import Result

        out = []
        for name in sorted(self.manager.silent):
            seen, r = self.seen.get(name), self.manager.resolved.get(name)
            if seen is None or r is None:
                continue
            if seen.gave_up:
                text = f"gave up after {seen.resets} tries: {REPLUG}"
                out.append(Result(name, "usb reset", "FAIL", text))
            planned = self.next_pass(name)
            if planned and planned[1] - self.now() <= PASS_SOON:
                text = f"{planned[0]} at {_clock(planned[1])} will be missed: the radio does not answer"
                out.append(Result(name, "next pass", "FAIL", text))
            if self._cause(name, seen, r) in ("sure", "likely") and self.reference(name)[0] != "on":
                for other in self.shared(name):
                    if other not in self.manager.silent:
                        text = f"{name} lost this 10 MHz at {_clock(seen.since)}, so {other} runs without it too"
                        out.append(Result(other, "10 MHz", "WARN", text))
        return out

    # -- extension ----------------------------------------------------------------------
    def attach(self, manager: Any) -> None:
        self.manager = manager
        manager.radio_watch = self
        manager.health_checks.append(self.health)

    def _loop(self) -> None:
        while not self._stop.wait(EVERY):
            try:
                self.look()
            except Exception as exc:  # keep watching
                log.warning("looking at the radios on USB failed: %s", exc)

    def start(self) -> None:
        if self._thread is None and self.sysfs.is_dir():
            self._thread = threading.Thread(target=self._loop, name="radio-watch", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(3)

    def routes(self, app: Any) -> None:
        from fastapi import HTTPException

        @app.post("/api/devices/{name:path}/usb-reset")
        def usb_reset(name: str):
            try:
                return self.reset_now(name)
            except ResetError as exc:
                raise HTTPException(exc.status, str(exc)) from None


def make_extension(args: Any, config: Any, manager: Any) -> RefWatch | None:
    from .inventory import SimulatedBackend

    if oscompat.WINDOWS or getattr(getattr(manager, "settings", None), "demo", False):
        return None
    if isinstance(getattr(manager, "backend", None), SimulatedBackend):
        return None
    return RefWatch(manager, power=bool(getattr(args, "auto_power_cycle", False)))


# -- by hand, without the dashboard -------------------------------------------------------


def cmd_usb_reset(
    args: Any,
    out: Any,
    sysfs: Path = usbport.SYSFS_USB,
    dev: Path = usbport.DEV_USB,
    ask: Callable[[Path], bool | None] = usbport.answers,
    reset: Callable[[Path], str] = usbport.reset,
    settle: float = AFTER_RESET,
) -> int:
    from . import config as cfg

    if oscompat.WINDOWS:
        out.write("error: only on Linux. Unplug the radio and plug it in again\n")
        return 2
    try:
        spec = cfg.load(args.config).devices.get(args.device)
    except cfg.ConfigError as exc:
        out.write(f"error: {exc}\n")
        return 2
    if spec is None:
        out.write(f"error: unknown device {args.device!r}\n")
        return 2
    want = spec.match.get("serial", "")

    def find() -> list[dict]:
        rows = [u for u in fw.usb_devices(sysfs, IDS) if u["kind"] == spec.match.get("driver")]
        tail = [u for u in rows if want and same_serial(u["serial"].split(":")[-1], want)]
        return tail if want else rows

    rows = find()
    if len(rows) != 1:
        what = (
            "not on USB" if not rows else "more than one fits, give its serial in the stations file"
        )
        out.write(f"error: {args.device}: {what}\n")
        return 1
    (u,) = rows
    if usbport.claimed(u["port"], sysfs):
        who = " and ".join(fw.holders(u["busnum"], u["devnum"])) or "a program"
        out.write(f"error: {who} has {args.device} open. Stop its station first\n")
        return 1
    node = usbport.node(u["busnum"], u["devnum"], dev)
    before = ask(node)
    problem = reset(node)
    time.sleep(settle)
    rows = find()
    alive = ask(usbport.node(rows[0]["busnum"], rows[0]["devnum"], dev)) if rows else False
    said = {True: "answered", False: "did not answer", None: "could not be asked"}
    out.write(f"{args.device}: {said[before]} before the reset, and {said[alive]} after it\n")
    if problem:
        out.write(f"{problem}\n")
    if not alive:
        out.write(f"Now {REPLUG}.\n")
    return 0 if alive else 1


def add_commands(sub: Any) -> None:
    p = sub.add_parser("usb-reset", help="reset the USB of a radio that does not answer (Linux)")
    p.add_argument("device", help="device name from the stations file")
    p.set_defaults(func=lambda args, out=sys.stdout: cmd_usb_reset(args, out))
