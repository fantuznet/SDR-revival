"""Switch a hung radio's USB power off and on with uhubctl.

A radio that stops answering (RTL sticks after hours, a bladeRF after a
USB error) usually comes back after a power cycle. With a hub whose ports
can be switched (see https://github.com/mvp/uhubctl for the list), give the
radio's hub location and port in the stations file:

    devices:
      rtl-v3: {match: {driver: rtlsdr, serial: "00000001"}, power: {hub: "1-1", port: 2}}

`sudo uhubctl` lists hubs, ports and what is plugged into each. Then:

    sdrbox power-cycle rtl-v3                 by hand
    sdrbox serve --auto-power-cycle           when a station gives up (failed) or its
                                              radio drops off the bus while in use, cycle
                                              it once and start the station again

Auto cycling waits --power-cooldown between two cycles of the same radio
and stops after --power-max-per-day, so a dead radio is not cycled forever.
The udev rule from this repository lets group plugdev switch port power, so
sdrbox does not need root for it.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from typing import Any

from . import clocks
from . import config as cfg
from .extensions import Extension
from .processio import bounded_run
from .txguard import automation_session

Runner = Callable[[Sequence[str], float], tuple[int, str]]
POWER_STDOUT_LIMIT = 64 * 1024
POWER_STDERR_LIMIT = 16 * 1024
POWER_DETAIL_LIMIT = 4096


def _detail(text: str, maximum: int = POWER_DETAIL_LIMIT) -> str:
    raw = text.strip().encode("utf-8", "replace")
    if len(raw) <= maximum:
        return raw.decode("utf-8", "replace")
    marker = b"[truncated] "
    return (marker + raw[-(maximum - len(marker)) :]).decode("utf-8", "replace")


def run(argv: Sequence[str], timeout: float) -> tuple[int, str]:
    try:
        result = bounded_run(
            argv,
            timeout,
            stdout_limit=POWER_STDOUT_LIMIT,
            stderr_limit=POWER_STDERR_LIMIT,
        )
    except OSError as exc:
        return 127, f"cannot run {argv[0]}: {exc}"
    if result.error:
        code = 124 if result.timed_out else 125
        return code, _detail(result.error)
    return result.returncode, _detail(result.stdout + result.stderr)


def command(spec: cfg.DeviceSpec, uhubctl: str = "uhubctl", off_seconds: int = 3) -> list[str]:
    if spec.power is None:
        raise ValueError(
            f"device {spec.name!r} has no power: {{hub, port}} in the stations file "
            "(find them with `sudo uhubctl`)"
        )
    hub, port = spec.power
    return [
        uhubctl,
        "--location",
        hub,
        "--ports",
        port,
        "--action",
        "cycle",
        "--delay",
        str(off_seconds),
    ]


class PowerExtension(Extension):
    name = "power"

    def __init__(
        self,
        manager: Any,
        auto: bool = False,
        uhubctl: str = "uhubctl",
        interval: float = 60.0,
        cooldown: float = 600.0,
        max_per_day: int = 6,
        settle: float = 8.0,
        runner: Runner = run,
        clock: Callable[[], float] = time.time,
    ):
        self.manager = manager
        self.auto = auto
        self.uhubctl = uhubctl
        self.interval = interval
        self.cooldown = cooldown
        self.max_per_day = max_per_day
        self.settle = settle
        self.runner = runner
        self.clock = clock
        self._set = clocks.Shift(clock)
        self.history: dict[str, list[float]] = {}
        self.last: dict[str, dict] = {}
        self._was_active: dict[str, str] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    # -- actions ----------------------------------------------------------
    def cycle(self, device: str, reason: str = "by hand") -> dict:
        spec = self.manager.config.devices.get(device)
        if spec is None:
            raise KeyError(device)
        argv = command(spec, self.uhubctl)  # ValueError when not configured
        with self._lock:
            code, output = self.runner(argv, 30.0)
            now = self.clock()
            self.history.setdefault(device, []).append(now)
            result = {
                "device": device,
                "time": now,
                "reason": reason,
                "ok": code == 0,
                "output": output[-500:],
            }
            self.last[device] = result
        self.manager.publish("sdrbox", {"event": "power-cycle", **result})
        return result

    def allowed(self, device: str) -> bool:
        if by := self._set.moved():
            self.history = {d: [t + by for t in times] for d, times in self.history.items()}
        now = self.clock()
        recent = [t for t in self.history.get(device, []) if now - t < 86400]
        if recent and now - recent[-1] < self.cooldown:
            return False
        return len(recent) < self.max_per_day

    def tick(self) -> list[str]:
        """One look at all radios; returns the devices cycled. Called by the loop."""
        with automation_session(self.manager) as tx:
            if tx is not None:
                return []
            self.manager.refresh()
            snap = self.manager.snapshot()
        states = {s["name"]: s for s in snap["stations"]}
        cycled = []
        for dev in snap["devices"]:
            name = dev["name"]
            spec = self.manager.config.devices.get(name)
            if spec is None or spec.power is None:
                continue
            restart = None
            reason = None
            if not dev["present"] and self._was_active.get(name):
                restart = self._was_active[name]
                reason = f"dropped off the bus while {restart} ran"
            elif not dev["active"]:
                # A local limit or missed progress marker does not establish a
                # USB fault. A past failure must not interrupt a new receiver.
                failed = [
                    s
                    for s in dev["stations"]
                    if states[s]["state"] == "failed"
                    and not any(
                        (states[s].get("job") or {}).get(key)
                        for key in ("limit_error", "stall_error")
                    )
                ]
                if failed:
                    restart, reason = failed[0], f"{failed[0]} failed"
            if dev["active"]:
                self._was_active[name] = dev["active"]
            elif dev["present"]:
                self._was_active.pop(name, None)
            if reason is None or not self.allowed(name):
                continue
            with automation_session(self.manager) as tx:
                if tx is not None:
                    return cycled
                result = self.cycle(name, reason=f"auto: {reason}")
            cycled.append(name)
            # A planned run starts its station again itself (scheduler.py).
            if result["ok"] and restart and self.manager.planned(name) is None:
                if self._stop.wait(self.settle):
                    return cycled
                with automation_session(self.manager) as tx:
                    if tx is not None:
                        self.last[name]["restart_error"] = "TX guard active"
                        return cycled
                    self.manager.refresh()
                    try:
                        self.manager.start_station(restart)
                        self._was_active[name] = restart
                    except Exception as exc:  # reported, retried at the next cycle
                        self.last[name]["restart_error"] = str(exc)
        return cycled

    # -- extension --------------------------------------------------------
    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.tick()
            except Exception as exc:  # keep watching
                self.manager.publish("sdrbox", {"event": "power-watch-error", "error": str(exc)})

    def start(self) -> None:
        if self.auto and self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="power", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(2)

    def routes(self, app) -> None:
        from fastapi import HTTPException

        @app.post("/api/devices/{name:path}/power-cycle")
        def power_cycle(name: str):
            try:
                result = self.cycle(name)
            except KeyError:
                raise HTTPException(404, f"unknown device {name!r}") from None
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
            if not result["ok"]:
                raise HTTPException(502, f"uhubctl failed: {result['output']}")
            return result

    def status(self) -> dict:
        devices = {
            n: {"hub": s.power[0], "port": s.power[1], "last": self.last.get(n)}
            for n, s in self.manager.config.devices.items()
            if s.power
        }
        return {"auto": self.auto, "devices": devices}


def make_extension(args, config: cfg.Config, manager) -> PowerExtension | None:
    if not any(s.power for s in config.devices.values()):
        return None
    return PowerExtension(
        manager,
        auto=getattr(args, "auto_power_cycle", False),
        uhubctl=getattr(args, "uhubctl", "uhubctl"),
        cooldown=getattr(args, "power_cooldown", 600.0),
        max_per_day=getattr(args, "power_max_per_day", 6),
    )


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--auto-power-cycle",
        action="store_true",
        help="power-cycle a radio (uhubctl) when its station fails or it drops off the bus",
    )
    parser.add_argument("--uhubctl", default="uhubctl", help="uhubctl command")
    parser.add_argument(
        "--power-cooldown", type=float, default=600.0, help="seconds between cycles"
    )
    parser.add_argument("--power-max-per-day", type=int, default=6, help="cycles per radio per day")


def cmd_power_cycle(args, out, runner: Runner = run) -> int:
    try:
        conf = cfg.load(args.config)
    except cfg.ConfigError as exc:
        out.write(f"error: {exc}\n")
        return 2
    spec = conf.devices.get(args.device)
    if spec is None:
        out.write(f"error: unknown device {args.device!r}\n")
        return 2
    try:
        argv = command(spec, args.uhubctl)
    except ValueError as exc:
        out.write(f"error: {exc}\n")
        return 2
    if args.dry_run:
        out.write(" ".join(argv) + "\n")
        return 0
    code, output = runner(argv, 30.0)
    out.write(output + ("\n" if output else ""))
    out.write(f"{args.device}: {'power cycled' if code == 0 else f'uhubctl exit {code}'}\n")
    return 0 if code == 0 else 1


def add_commands(sub) -> None:
    p = sub.add_parser("power-cycle", help="switch a radio's USB port off and on (uhubctl)")
    p.add_argument("device", help="device name from the stations file")
    p.add_argument("--uhubctl", default="uhubctl")
    p.add_argument("--dry-run", action="store_true", help="print the uhubctl command only")
    p.set_defaults(func=cmd_power_cycle)
