"""Clear calls: record the DMR and TETRA calls and texts that are not encrypted.

A radio runs `sdrdsp calls live` as a quick station "calls@<radio>" and follows up
to 16 channels of one band slice (a TETRA carrier counts as two). What it keeps lies in
calls/ of the data folder, and `sdrdsp calls` alone decides what that is: encrypted calls
never, and outside the amateur bands only while test mode or the permanent switch opens
them (docs/clear-traffic.md). This module starts and shows, it opens nothing itself:

- Test mode can be switched on here, for at most a day, on a private dashboard: one with a
  login, or one that only the computer it runs on can reach.
- The permanent switch cannot. Its file belongs to the administrator of the box.
- Calls of other services are played, and their texts shown, only on a private dashboard.
- Calls past their time are deleted from here too, for the recorder may have stopped.

    GET  /api/calls                    what is open, radios, running jobs, kept calls
    POST /api/calls/check              same fields as start, without opening a radio
    POST /api/calls/start              {"device": "rtl", "channels": "438.5125M, 438.7M"}
    POST /api/calls/test               {"who": "...", "reason": "...", "hours": 2,
                                        "channels": ""}; an empty list opens all
    POST /api/calls/test/stop
    GET  /api/calls/sound/<day>/<name> the WAV file; POST makes it first
    POST /api/calls/delete             {"ids": ["<day>/<name>", ...]}

    calls: {device: rtl, run: sdrdsp, command: calls, channels: [438.5125M, tetra:438.7M]}
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from math import inf
from pathlib import Path
from typing import Any

from . import boxconf, callsdemo, capabilities, faults, fileio, location, oscompat
from .callchannels import NAME, CallsError, folder, frequencies, parse_channels, recording_options
from .config import Station
from .extensions import Extension
from .invent import PanelError, Slot, sdrdsp_json
from .leases import DeviceBusy
from .paths import native
from .tetra import region_notes
from .units import parse_hz

log = logging.getLogger(__name__)

LIVE = ("running", "starting")  # states of a job that goes on
FRESH_S = 10.0  # the list is read again after this, for a new call, or when one's time is over
FIRST_TIDY_S, TIDY_S = 60.0, 3600.0  # calls past their time are deleted: first, then every
SHOWN = 200
MAX_ABOUT = 16_384
CALL_ID = re.compile(r"\d{4}-\d\d-\d\d/\d{6}-\d+\.\d{5}-[1-4x](-\d{1,3})?")
AMATEUR = "amateur"
FEATURE = capabilities.Feature(
    NAME,
    "Record clear calls (DMR, TETRA)",
    "Record",
    "sdrdsp",
    fields={"command": NAME},
    sdrdsp=True,
)
NO_LOGIN = (
    "This needs a dashboard with a login, for other computers reach this one. "
    "docs/dashboard.md#login-token says how to set one."
)


def station_name(device: str) -> str:
    return f"{NAME}@{device}"


VOICE_SCRIPT = "13-voice-codecs.sh"


def switches() -> list[Path]:
    """The files of the permanent switch and of test mode (sdrdsp/calls/permit.py)."""
    fixed = os.environ.get("SDRDSP_CLEAR_TRAFFIC") or native("/etc/sdrdsp/clear-traffic.toml")
    return [Path(fixed), location.path().with_name("clear-traffic-test.json")]


def _changed(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def terminal(demo: bool = False) -> dict:
    """How the switches are turned on by hand: where to type, and the commands. On Windows
    each copy of the program has its own settings, so it has to be typed in this one's."""
    whole = '--who "HB9XYZ" --reason "our own network" --freq 451.2125M'
    where, root, box = "open a terminal on the box", "sudo ", "sudo -u sdr "
    if oscompat.WINDOWS and not demo:
        root = box = ""
        home = os.environ.get("SDRBOX_HOME")
        where = "open a command prompt"
        if home and (Path(home) / "installed.txt").is_file():
            where = 'open "SDR box command prompt" in the Start menu'
        elif home:
            where = f"start {Path(home) / 'sdr-shell.cmd'}"
    return {
        "open": where,
        "switch_on": f"{root}sdrdsp calls switch on {whole}",
        "switch_off": f"{root}sdrdsp calls switch off",
        "test": f"{box}sdrdsp calls test start {whole}",
    }


PROXY = {"forwarded", "x-forwarded-for", "x-forwarded-host", "x-real-ip"}  # headers of one


def only_here(args: Any) -> bool:
    """Whether the dashboard answers only the computer it runs on: it listens to no other,
    and no name is set for a proxy that would pass others on to it."""
    from .cli import loopback_bind

    host = getattr(args, "host", None)
    return bool(host) and loopback_bind(host) and not getattr(args, "trusted_host", None)


def closed(call: dict) -> dict:
    """An entry on a dashboard that is not private: without a text of other services."""
    if "text" not in call or call["allowed"]["kind"] == AMATEUR:
        return call
    return {**call, "text": None}


def _ends(found: dict) -> float:
    """When the first of these calls, or test mode, is over: the list is not true any more."""
    test = (found.get("allowed") or {}).get("test")
    return min((x["until"] for x in [*found["calls"], *([test] if test else [])]), default=inf)


def _ask(argv: list[str], timeout: float = 45, slot: Slot | None = None) -> dict:
    return sdrdsp_json([NAME, *argv], timeout, slot)


class Calls(Extension):
    name = NAME
    script = "calls.js"
    page = "decode"

    def __init__(self, manager: Any, config: Any, alone: bool = False):
        self.manager, self.config, self.alone = manager, config, alone
        settings = getattr(manager, "settings", None)
        self.folder = folder(settings.data_dir if settings else boxconf.data_dir())
        self.demo = bool(getattr(settings, "demo", False))
        self.making, self.cleaning, self.checking = Slot(), Slot(), Slot()
        self.ask = callsdemo.Box().ask if self.demo else _ask
        self._lock = threading.Lock()
        self._kept: tuple[float, float, dict] | None = None  # read when, true until, the list
        self._turned: list[int | None] = []
        self.latest: dict[str, dict] = {}  # what each job said last
        self.tidying: threading.Thread | None = None
        self._stop = threading.Event()

    def attach(self, manager: Any) -> None:
        manager.subscribe("message", self.on_message)
        manager.subscribe("reloaded", self._reloaded)
        checks = getattr(manager, "health_checks", None)
        if checks is not None:
            checks.append(self.health)

    def _reloaded(self, config: Any) -> None:
        self.config = config

    def on_message(self, station: str, received: float, data: dict) -> None:
        event = data.get("event") if isinstance(data, dict) else None
        if event == "call":
            self.forget()
        elif event == "calls":
            self.latest[station] = {**data, "t": received}

    def start(self) -> None:
        if self.demo:
            return

        def loop() -> None:
            wait = FIRST_TIDY_S  # the box has enough to do while it starts
            while not self._stop.wait(wait):
                with faults.guard(self.manager, NAME, "old recordings may stay too long"):
                    self.tidy()
                wait = TIDY_S

        self.tidying = threading.Thread(target=loop, name=NAME, daemon=True)
        self.tidying.start()

    def stop(self) -> None:
        self._stop.set()
        self.checking.cancel()
        self.making.cancel()
        self.cleaning.cancel()
        if self.tidying:
            self.tidying.join(5)

    def tidy(self) -> None:
        """Have the calls deleted that are past their time: `sdrdsp calls list` does it."""
        try:
            if self.folder.is_dir() and any(self.folder.iterdir()):
                self.ask(["list", "--limit=0", f"--folder={self.folder}"], 45, self.cleaning)
                self.forget()
        except Exception as exc:  # the next time may work
            if not self._stop.is_set():
                log.warning("calls past their time could not be deleted: %s", exc)

    # -- what is kept, and what is open --------------------------------------------------

    def forget(self) -> None:
        self._kept = None

    def kept(self) -> dict:
        """The calls on the disk and the switches, as `sdrdsp calls list` says them."""
        with self._lock:
            turned = [_changed(path) for path in switches()]  # in a terminal, for example
            if turned != self._turned:
                self._turned, self._kept = turned, None
            if self._kept:
                asked, ends, found = self._kept
                if 0 <= time.monotonic() - asked < FRESH_S and time.time() < ends:
                    return found
            asked = time.monotonic()
            found = self.ask(["list", "--allowed", f"--limit={SHOWN}", f"--folder={self.folder}"])
            self._kept = asked, _ends(found), found
            return found

    def about(self, call_id: str) -> tuple[Path, dict]:
        """The .json of a call, unless its time is over. Only names that the recorder gives
        reach the disk."""
        if not CALL_ID.fullmatch(call_id):
            raise CallsError("no such call")
        try:
            path = fileio.anchored_path(self.folder, self.folder / f"{call_id}.json")
            with path.open("rb") as fh:
                about = json.loads(fh.read(MAX_ABOUT))
            about["allowed"]["kind"]
            over = about["until"] <= time.time()
        except (OSError, ValueError, KeyError, TypeError):
            raise CallsError("no such call") from None
        if over:
            raise CallsError("no such call")
        return path, about

    def state(self, private: bool) -> dict:
        try:
            found, trouble = self.kept(), None
        except PanelError as exc:
            found, trouble = {"calls": [], "total": 0, "bytes": 0, "allowed": None}, str(exc)
        if not private:
            found = {**found, "calls": [closed(c) for c in found["calls"]]}
        return {
            **found,
            "trouble": trouble,
            "private": private,
            "receivers": self.receivers(),
            "running": self.running(),
            "latest": self.latest,
            "notes": region_notes(self.config),
            "voice_script": self.voice_script(),
            "voice_none": oscompat.WINDOWS and not self.demo,  # there is none for Windows yet
            "terminal": terminal(self.demo),
            "demo": self.demo,
        }

    def voice_script(self) -> str | None:
        """The script that builds the voice decoder, where this box has it."""
        if self.demo:
            return f"scripts/{VOICE_SCRIPT}"
        path = self.manager.settings.scripts_dir / VOICE_SCRIPT
        return str(path) if not oscompat.WINDOWS and path.is_file() else None

    def receivers(self) -> list[dict]:
        out = []
        for device in self.manager.config.devices:
            why = capabilities.why_not(self.manager, device, FEATURE)
            out.append({"device": device, "ok": not why, **({"why": why} if why else {})})
        return out

    def running(self) -> list[dict]:
        m = self.manager
        jobs = m.supervisor.jobs()
        out = []
        for name, st in {**m.config.stations, **getattr(m, "quick", {})}.items():
            if st.run == "sdrdsp" and (st.extra or {}).get("command") == NAME:
                channels = [str(c) for c in parse_channels(st.extra.get("channels"))]
                state = jobs[name].state if name in jobs else "stopped"
                out.append(
                    {
                        "station": name,
                        "device": st.device,
                        "channels": channels,
                        "state": state,
                        "seconds": st.extra.get("seconds"),
                        "no_sound": st.extra.get("no_sound", False),
                    }
                )
        return out

    def health(self) -> list:
        """While other channels are open, the overview says so."""
        from .health import Result

        if not self.demo and not any(path.exists() for path in switches()):
            return []
        try:
            allowed = self.kept().get("allowed") or {}
        except PanelError:
            return []
        out = []
        for key, what in (("permanent", "permanent switch"), ("test", "test mode")):
            if grant := allowed.get(key):
                which = (
                    f"{len(grant['channels'])} channels" if grant["channels"] else "all channels"
                )
                until = grant.get("until")
                end = time.strftime(", until %d.%m. %H:%M", time.localtime(until)) if until else ""
                text = f"{what} opens {which} outside the amateur bands{end} ({grant['who']})"
                out.append(Result("sdrbox", "clear calls", "PASS", text))
        if allowed.get("trouble"):
            out.append(Result("sdrbox", "clear calls", "WARN", str(allowed["trouble"])[:300]))
        return out

    # -- doing ---------------------------------------------------------------------------

    def start_job(self, body: dict, check: bool = False) -> dict:
        """Build the same checked plan for preview and start. A preview never takes a lease."""
        from .sdrdsp_jobs import hardware_flags

        if body.keys() - {"device", "channels", "seconds", "no_sound", "rate", "gain"}:
            raise CallsError("use only device, channels, seconds, no_sound, rate and gain")
        device = str(body.get("device") or "")
        asked = parse_channels(body.get("channels"))
        channels = [str(c) for c in asked]
        options = {k: body[k] for k in ("seconds", "no_sound") if k in body}
        flags = recording_options(options)
        rate, gain = body.get("rate"), body.get("gain")
        if rate is not None:
            try:
                if len(str(rate)) > 32:
                    raise ValueError
                rate = parse_hz(rate)
                if not 48_000 <= rate <= 10_000_000 or rate % 20:
                    raise ValueError
            except (ValueError, TypeError, OverflowError):
                raise CallsError("use a sample rate from 48k to 10M in steps of 20 Hz") from None
        if gain is not None and (type(gain) not in (int, float) or not -6 <= gain <= 116):
            raise CallsError("use a numeric receiver gain from -6 to 116")
        if why := capabilities.why_not(self.manager, device, FEATURE):
            raise CallsError(f"{device}: {why}")
        st = Station(
            station_name(device),
            device,
            "sdrdsp",
            rate=rate,
            gain=gain,
            autostart=False,
            extra={"command": NAME, "channels": channels, **options},
        )
        if self.demo:
            plan = {
                "channels": [f"{w.system}:{w.hz}" for w in asked],
                "demo": True,
                "rate": rate,
                "seconds": options.get("seconds"),
                "no_sound": options.get("no_sound", False),
            }
        else:
            resolved = self.manager.resolved[device]
            driver = resolved.device.driver
            flags += hardware_flags(st, resolved.spec, driver)
            plan = self.ask(
                ["live", driver, "--check", *flags, *(f"--freq={c}" for c in channels)],
                slot=self.checking,
            )
        if check:
            return plan
        # The same channels again: the job that runs goes on, and what it said still holds.
        goes_on = self.manager.quick.get(st.name) == st and any(
            r["station"] == st.name and r["state"] in LIVE for r in self.running()
        )
        if not goes_on:
            self.latest.pop(st.name, None)
        return self.manager.start_quick(st).summary()

    def test_mode(self, body: dict) -> dict:
        who, reason, hours = body.get("who"), body.get("reason"), body.get("hours", 2)
        if not isinstance(who, str) or not isinstance(reason, str) or len(who + reason) > 500:
            raise CallsError("say who answers for it and why")
        if isinstance(hours, bool) or not isinstance(hours, int | float):
            raise CallsError("hours is a number")
        channels = frequencies(body.get("channels"), at_least=0)
        argv = ["test", "start", f"--who={who}", f"--reason={reason}", f"--hours={hours:g}"]
        out = self.ask([*argv, *(f"--freq={hz}" for hz in channels)])
        self.forget()
        return out

    def routes(self, app: Any) -> None:
        from fastapi import Body, Depends, HTTPException, Request
        from fastapi.responses import FileResponse

        from .manager import StationError

        def is_private(request: Request) -> bool:
            if getattr(app.state, "login_required", False):
                return True
            return self.alone and not PROXY & set(request.headers.keys())

        # FastAPI needs the class itself, which this module does not import at its top.
        is_private.__annotations__["request"] = Request
        asked = Depends(is_private)

        def answer(fn: Any, *args: Any) -> Any:
            try:
                return fn(*args)
            except (CallsError, PanelError) as exc:
                raise HTTPException(422, str(exc)) from None
            except (StationError, DeviceBusy, ValueError) as exc:
                raise HTTPException(409, str(exc)) from None

        def may_hear(private: bool, call_id: str) -> Path:
            """The call's file, unless it needs a private dashboard and this is none."""
            try:
                path, about = self.about(call_id)
            except CallsError as exc:
                raise HTTPException(404, str(exc)) from None
            if about["allowed"]["kind"] != AMATEUR and not private:
                raise HTTPException(403, NO_LOGIN)
            return path

        @app.get("/api/calls")
        def state(private: bool = asked):
            return self.state(private)

        @app.post("/api/calls/check")
        def check(body: dict = Body(default={})):  # noqa: B008
            return answer(self.start_job, body, True)

        @app.post("/api/calls/start")
        def start(body: dict = Body(default={})):  # noqa: B008
            return answer(self.start_job, body)

        @app.post("/api/calls/test")
        def test(body: dict = Body(default={}), private: bool = asked):  # noqa: B008
            if not private:
                raise HTTPException(403, NO_LOGIN)
            return answer(self.test_mode, body)

        @app.post("/api/calls/test/stop")
        def test_stop():
            out = answer(self.ask, ["test", "stop"])
            self.forget()
            return out

        @app.get("/api/calls/sound/{day}/{name}")
        def sound(day: str, name: str, private: bool = asked):
            path = may_hear(private, f"{day}/{name}").with_suffix(".wav")
            if path.is_symlink() or not path.is_file():
                raise HTTPException(404, "this call has no sound yet")
            return FileResponse(
                path,
                media_type="audio/wav",
                filename=f"{day}-{name}.wav",
                content_disposition_type="inline",
                headers={"Cache-Control": "no-store"},
            )

        @app.post("/api/calls/sound/{day}/{name}")
        def make_sound(day: str, name: str, private: bool = asked):
            may_hear(private, f"{day}/{name}")
            argv = ["sound", f"{day}/{name}", f"--folder={self.folder}"]
            out = answer(self.ask, argv, 150, self.making)
            self.forget()
            return {k: out.get(k) for k in ("id", "frames", "bad_frames")}

        @app.post("/api/calls/delete")
        def delete(body: dict = Body(default={})):  # noqa: B008
            ids = body.get("ids")
            if not isinstance(ids, list) or not 1 <= len(ids) <= SHOWN:
                raise HTTPException(422, f"ids: name 1 to {SHOWN} calls")
            if not all(isinstance(i, str) and CALL_ID.fullmatch(i) for i in ids):
                raise HTTPException(404, "no such call")
            out = answer(self.ask, ["delete", *ids, f"--folder={self.folder}"])
            self.forget()
            return out

    def status(self) -> dict | None:
        live = [r["station"] for r in self.running() if r["state"] in LIVE]
        return {"recording": live} if live else None


def make_extension(args: Any, config: Any, manager: Any) -> Calls:
    return Calls(manager, config, only_here(args))
