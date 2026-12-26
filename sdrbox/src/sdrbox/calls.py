"""Clear calls: record the DMR and TETRA calls and texts that are not encrypted.

A radio runs `sdrdsp calls live` as a quick station "calls@<radio>" and follows up
to 16 channels of one band slice (a TETRA carrier counts as two). What it keeps lies in
calls/ of the data folder, and `sdrdsp calls` alone decides what that is: encrypted calls
never, and outside the amateur bands only while test mode or the permanent switch opens
them (docs/clear-traffic.md). This module starts and shows, it opens nothing itself:

- Test mode can be switched on here, for at most a day, by a dashboard with a login.
- The permanent switch cannot. Its file belongs to the administrator of the box.
- Calls of other services are played, and their texts shown, only to people who logged in.

    GET  /api/calls                    what is open, radios, running jobs, kept calls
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
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from . import boxconf, callsdemo, capabilities, fileio, location, oscompat
from .callchannels import NAME, CallsError, folder, frequencies, parse_channels
from .config import Station
from .extensions import Extension
from .invent import PanelError, Slot, sdrdsp_json
from .leases import DeviceBusy
from .paths import native
from .tetra import region_notes

FRESH_S = 10.0  # the list is read again after this, or when a new call was kept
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
    "This needs a dashboard with a login: anybody who reaches this one could use it. "
    "docs/dashboard.md#login-token says how to set one."
)


def station_name(device: str) -> str:
    return f"{NAME}@{device}"


VOICE_SCRIPT = "13-voice-codecs.sh"


def switches() -> list[Path]:
    """The files of the permanent switch and of test mode (sdrdsp/calls/permit.py)."""
    fixed = os.environ.get("SDRDSP_CLEAR_TRAFFIC") or native("/etc/sdrdsp/clear-traffic.toml")
    return [Path(fixed), location.path().with_name("clear-traffic-test.json")]


def closed(call: dict) -> dict:
    """An entry for people who did not log in: without the text, where it needs a login."""
    if "text" not in call or call["allowed"]["kind"] == AMATEUR:
        return call
    return {**call, "text": None}


def _ask(argv: list[str], timeout: float = 45, slot: Slot | None = None) -> dict:
    return sdrdsp_json([NAME, *argv], timeout, slot)


class Calls(Extension):
    name = NAME
    script = "calls.js"
    page = "decode"

    def __init__(self, manager: Any, config: Any):
        self.manager, self.config = manager, config
        settings = getattr(manager, "settings", None)
        self.folder = folder(settings.data_dir if settings else boxconf.data_dir())
        self.demo = bool(getattr(settings, "demo", False))
        self.making = Slot()
        self.ask = callsdemo.Box().ask if self.demo else _ask
        self._lock = threading.Lock()
        self._kept: tuple[float, dict] | None = None
        self.latest: dict[str, dict] = {}  # what each job said last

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

    def stop(self) -> None:
        self.making.cancel()

    # -- what is kept, and what is open --------------------------------------------------

    def forget(self) -> None:
        self._kept = None

    def kept(self) -> dict:
        """The calls on the disk and the switches, as `sdrdsp calls list` says them."""
        with self._lock:
            if self._kept and 0 <= time.monotonic() - self._kept[0] < FRESH_S:
                return self._kept[1]
            asked = time.monotonic()
            found = self.ask(["list", "--allowed", f"--limit={SHOWN}", f"--folder={self.folder}"])
            self._kept = asked, found
            return found

    def about(self, call_id: str) -> tuple[Path, dict]:
        """The .json of a call. Only names that the recorder gives reach the disk."""
        if not CALL_ID.fullmatch(call_id):
            raise CallsError("no such call")
        try:
            path = fileio.anchored_path(self.folder, self.folder / f"{call_id}.json")
            with path.open("rb") as fh:
                about = json.loads(fh.read(MAX_ABOUT))
            about["allowed"]["kind"]
        except (OSError, ValueError, KeyError, TypeError):
            raise CallsError("no such call") from None
        return path, about

    def state(self, login: bool) -> dict:
        try:
            found, trouble = self.kept(), None
        except PanelError as exc:
            found, trouble = {"calls": [], "total": 0, "bytes": 0, "allowed": None}, str(exc)
        if not login:
            found = {**found, "calls": [closed(c) for c in found["calls"]]}
        return {
            **found,
            "trouble": trouble,
            "login": login,
            "receivers": self.receivers(),
            "running": self.running(),
            "latest": self.latest,
            "notes": region_notes(self.config),
            "voice_script": self.voice_script(),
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
                    {"station": name, "device": st.device, "channels": channels, "state": state}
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

    def start_job(self, device: str, asked: Any) -> dict:
        channels = [str(c) for c in parse_channels(asked)]
        if why := capabilities.why_not(self.manager, device, FEATURE):
            raise CallsError(f"{device}: {why}")
        if not self.demo:  # permission, radio and width, in words, before a radio is taken
            driver = self.manager.resolved[device].device.driver
            self.ask(["live", driver, "--check", *(f"--freq={c}" for c in channels)])
        st = Station(
            station_name(device),
            device,
            "sdrdsp",
            autostart=False,
            extra={"command": NAME, "channels": channels},
        )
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
        from fastapi import Body, HTTPException
        from fastapi.responses import FileResponse

        from .manager import StationError

        def login() -> bool:
            return bool(getattr(app.state, "login_required", False))

        def answer(fn: Any, *args: Any) -> Any:
            try:
                return fn(*args)
            except (CallsError, PanelError) as exc:
                raise HTTPException(422, str(exc)) from None
            except (StationError, DeviceBusy, ValueError) as exc:
                raise HTTPException(409, str(exc)) from None

        def heard_by_all(call_id: str) -> Path:
            """The call's file, unless it needs a login that the dashboard does not have."""
            try:
                path, about = self.about(call_id)
            except CallsError as exc:
                raise HTTPException(404, str(exc)) from None
            if about["allowed"]["kind"] != AMATEUR and not login():
                raise HTTPException(403, NO_LOGIN)
            return path

        @app.get("/api/calls")
        def state():
            return self.state(login())

        @app.post("/api/calls/start")
        def start(body: dict = Body(default={})):  # noqa: B008
            return answer(self.start_job, str(body.get("device") or ""), body.get("channels"))

        @app.post("/api/calls/test")
        def test(body: dict = Body(default={})):  # noqa: B008
            if not login():
                raise HTTPException(403, NO_LOGIN)
            return answer(self.test_mode, body)

        @app.post("/api/calls/test/stop")
        def test_stop():
            out = answer(self.ask, ["test", "stop"])
            self.forget()
            return out

        @app.get("/api/calls/sound/{day}/{name}")
        def sound(day: str, name: str):
            path = heard_by_all(f"{day}/{name}").with_suffix(".wav")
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
        def make_sound(day: str, name: str):
            heard_by_all(f"{day}/{name}")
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
        live = [r["station"] for r in self.running() if r["state"] in ("running", "starting")]
        return {"recording": live} if live else None


def make_extension(args: Any, config: Any, manager: Any) -> Calls:
    return Calls(manager, config)
