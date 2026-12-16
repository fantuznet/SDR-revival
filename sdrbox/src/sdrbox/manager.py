"""Ties it together: stations file + devices on the bus + running jobs."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import replace

from . import commands
from .config import Config, Resolved, resolve, unconfigured
from .inventory import Backend
from .leases import LeaseManager
from .supervisor import Job, Supervisor


class StationError(RuntimeError):
    pass


class Manager:
    def __init__(
        self,
        config: Config,
        backend: Backend,
        settings: commands.Settings | None = None,
        supervisor: Supervisor | None = None,
    ):
        self.config = config
        self.backend = backend
        self.settings = settings or commands.Settings()
        self.leases = supervisor.leases if supervisor else LeaseManager()
        self.supervisor = supervisor or Supervisor(self.leases)
        self.supervisor.on_message = self._on_message
        self.supervisor.on_line = self._on_line
        self.feed: deque = deque(maxlen=1000)
        self._lock = threading.RLock()
        self.resolved: dict[str, Resolved] = {}
        self._listeners: dict[str, list[Callable[..., None]]] = {}
        # Extra health checks from features: each returns a list of health.Result.
        self.health_checks: list[Callable[[], list]] = []
        # Called with (device key, reason) before a station takes a radio or
        # Free is pressed: views that borrowed the radio (the live spectrum)
        # let go, so stations always win.
        self.preempt: list[Callable[[str, str], None]] = []
        self.refresh()

    # -- events ----------------------------------------------------------
    # "message"  (station: str, received: float, data: dict)
    # "started"  (station: str, job: Job)
    # "stopped"  (station: str)
    # "line"     (station: str, received: float, line: str)  non-JSON output
    # "reloaded" (config: Config)  the stations file changed (reload())
    def subscribe(self, event: str, fn: Callable[..., None]) -> None:
        self._listeners.setdefault(event, []).append(fn)

    def emit(self, event: str, **kw) -> None:
        for fn in self._listeners.get(event, []):
            try:
                fn(**kw)
            except Exception as exc:  # a broken listener must not stop jobs
                self.feed.append(
                    {"station": "sdrbox", "received": time.time(), "data": {"error": str(exc)}}
                )

    # -- devices ---------------------------------------------------------
    def refresh(self) -> dict[str, Resolved]:
        found = self.backend.enumerate()
        with self._lock:
            self.resolved = resolve(self.config, found)
            self._unnamed = unconfigured(self.config, found)
        return self.resolved

    def device_key(self, device_name: str) -> str:
        r = self.resolved.get(device_name)
        if r is None:
            raise StationError(f"unknown device {device_name!r}")
        if r.device is None:
            raise StationError(f"device {device_name!r}: {r.problem}")
        return r.device.key

    # -- stations --------------------------------------------------------
    def start_station(
        self, name: str, *, label: str | None = None, extra: dict | None = None
    ) -> Job:
        """Start a station, first stopping whatever else runs on its device.

        label replaces the station name in output file names and extra is
        merged into the station's extra keys, for this run only (the
        scheduler uses both for timed recordings).
        """
        with self._lock:
            st = self.config.stations.get(name)
            if st is None:
                raise StationError(f"unknown station {name!r}")
            key = self.device_key(st.device)
            r = self.resolved[st.device]
            run_as = st
            if label or extra:
                run_as = replace(st, name=label or st.name, extra={**st.extra, **(extra or {})})
            try:
                argv = commands.build(run_as, r.device, r.spec, self.settings)
            except commands.CommandError as exc:
                raise StationError(str(exc)) from None
            self._preempt(key, f"station {name} started on this radio")
            for job in self.supervisor.active_on(key):
                if job.name != name:
                    self.supervisor.stop(job.name)
                    self.emit("stopped", station=job.name)
            job = self.supervisor.start(name, key, argv, restart=commands.restarts(st))
        self.emit("started", station=name, job=job)
        return job

    def check_command(self, conf: Config, name: str) -> None:
        """Raise commands.CommandError (a ValueError) when station `name` of
        `conf` cannot run on its radio, e.g. a decoder the radio cannot feed.
        A radio that is not plugged in is checked when the station starts."""
        st = conf.stations.get(name)
        r = self.resolved.get(st.device) if st else None
        if st is None or r is None or r.device is None or st.device not in conf.devices:
            return
        commands.build(st, r.device, conf.devices[st.device], self.settings)

    def stop_station(self, name: str) -> Job | None:
        with self._lock:
            if name not in self.config.stations:
                raise StationError(f"unknown station {name!r}")
            job = self.supervisor.stop(name)
        if job is not None:
            self.emit("stopped", station=name)
        return job

    def free_device(self, device_name: str) -> list[str]:
        """Stop everything on a device so SDR++ or GNU Radio can open it."""
        with self._lock:
            key = self.device_key(device_name)
            self._preempt(key, "the radio was freed")
            stopped = [j.name for j in self.supervisor.active_on(key)]
            for n in stopped:
                self.supervisor.stop(n)
        for n in stopped:
            self.emit("stopped", station=n)
        return stopped

    def _preempt(self, key: str, why: str) -> None:
        for fn in self.preempt:
            try:
                fn(key, why)
            except Exception as exc:  # a broken view must not keep a station off the air
                self.feed.append(
                    {"station": "sdrbox", "received": time.time(), "data": {"error": str(exc)}}
                )

    def autostart(self) -> dict[str, str]:
        """Start each device's autostart station. Returns station -> result."""
        results = {}
        for dev in self.config.devices:
            st = self.config.autostart_station(dev)
            if st is None:
                continue
            try:
                self.start_station(st.name)
                results[st.name] = "started"
            except Exception as exc:
                results[st.name] = f"error: {exc}"
        return results

    def reload(self, config: Config) -> dict[str, str]:
        """Switch to a changed stations file without restarting sdrbox.

        Stations that changed or were removed are stopped; changed ones that
        were running start again with their new settings. Everything else
        keeps running. Returns station -> "restarted" | "stopped" | "error: ..".
        """
        results: dict[str, str] = {}
        restart: list[str] = []
        with self._lock:
            old = self.config
            for name, st in old.stations.items():
                job = self.supervisor.get(name)
                if job is None or job.state not in ("starting", "running", "restarting", "held"):
                    continue
                new = config.stations.get(name)
                same_device = new is not None and old.devices.get(st.device) == config.devices.get(
                    new.device
                )
                if new == st and same_device:
                    continue
                self.supervisor.stop(name)
                self.emit("stopped", station=name)
                if new is None:
                    results[name] = "stopped"
                else:
                    restart.append(name)
            self.config = config
            self.refresh()
        for name in restart:
            try:
                self.start_station(name)
                results[name] = "restarted"
            except Exception as exc:
                results[name] = f"error: {exc}"
        self.emit("reloaded", config=config)
        return results

    def shutdown(self) -> None:
        self.supervisor.stop_all()

    # -- views -----------------------------------------------------------
    def _on_message(self, job: Job, msg: dict) -> None:
        self.publish(job.name, msg)

    def publish(self, station: str, data: dict, received: float | None = None) -> None:
        """Add a decoded message to the feed and tell "message" listeners."""
        received = time.time() if received is None else received
        self.feed.append({"station": station, "received": received, "data": data})
        self.emit("message", station=station, received=received, data=data)

    def _on_line(self, job: Job, line: str) -> None:
        if self._listeners.get("line"):
            self.emit("line", station=job.name, received=time.time(), line=line)

    def snapshot(self) -> dict:
        jobs = self.supervisor.jobs()
        devices = []
        for name, r in self.resolved.items():
            key = r.device.key if r.device else None
            active = self.supervisor.active_on(key) if key else []
            devices.append(
                {
                    "name": name,
                    "key": key,
                    "label": r.device.label if r.device else "",
                    "driver": r.spec.match.get("driver") or (r.device.driver if r.device else ""),
                    "present": r.device is not None,
                    "problem": r.problem,
                    "active": active[0].name if active else None,
                    "stations": [s.name for s in self.config.stations_for(name)],
                }
            )
        stations = []
        for st in self.config.stations.values():
            job = jobs.get(st.name)
            stations.append(
                {
                    "name": st.name,
                    "device": st.device,
                    "run": st.run,
                    "freq": st.freq,
                    "rate": st.rate,
                    "decoder": st.decoder,
                    "profiles": list(st.profiles),
                    "extra": st.extra,
                    "autostart": st.autostart,
                    "state": job.state if job else "stopped",
                    "job": job.summary() if job else None,
                }
            )
        return {
            "devices": devices,
            "stations": stations,
            "unnamed": [{"key": d.key, "label": d.label} for d in self._unnamed],
        }
