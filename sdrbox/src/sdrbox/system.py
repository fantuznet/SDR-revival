"""The System page: operator tools that were on the command line only.

Each panel shows what an existing command already reports, from the same
functions, so the page and the command never disagree:

    Storage       sdrbox storage status, sdrbox clean --last   (storage, clean, wear)
    Backups       sdrbox backup --dir DIR, sdrbox restore FILE --verify / --dry-run
    Diagnostics   sdrbox doctor --stdout                       (doctor, redacted)
    Bias tee      sdrbox bias-tee status                       (biastee)
    Alerts        the health alerts' state; sdrbox alerts test (alerts)
    Host          sdrbox tune, sdrbox board, sdrbox gpu status (tune, board, gpu)

Everything is read-only except "Back up now", "Verify" and "Send test alert",
which need `sdrbox serve --allow-edit` (as station edits do). Restoring a
backup, applying system settings and switching a bias tee stay on the command
line: the panels show the exact command.

Slow probes (subprocesses, archive reads) run in worker threads with a time
limit and a short cache, one at a time per probe, so a hung tool never holds
up the event loop or piles up threads. With `--simulate` the radios are
simulated: the bias tee table uses them, and the diagnostics report leaves
out the radio, USB and log probes; the host checks still read this computer.
"""

from __future__ import annotations

import asyncio
import contextlib
import heapq
import math
import os
import platform
import re
import shutil
import sqlite3
import stat
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from . import archive_bridge, qualification
from .extensions import Extension
from .paths import native, root

# Where the weekly timer writes archives (systemd/sdrbox-backup.service).
DEFAULT_ARCHIVES = native("/var/backups/sdrbox")
ARCHIVE_RE = re.compile(r"sdrbox-backup-[A-Za-z0-9_.-]{1,200}\.tar\.gz")
MAX_LISTED = 200
MAX_SCANNED = 4096
MAX_PLAN_ROWS = 2000
PLAN_TIMEOUT = 60.0
# The Windows bundle has no data disk, cleaner, flash-wear check, backups or
# system tuning (docs/windows.md: Linux system integration). The page says so.
WINDOWS = os.name == "nt"
LINUX_ONLY = "Not on Windows: {} is a Linux tool of the SDR box."

TEST_ALERT_INTERVAL = 60.0
PROBE_TIMEOUT = 20.0
# The whole diagnostics report: probes left when this runs out are skipped.
REPORT_BUDGET = 180.0
# Probes of the diagnostics report that only read this computer, not radios,
# USB or logs: the report with --simulate.
SIMULATED_PROBES = ("Operating system", "Kernel", "Uptime and load", "Memory", "Disks", "Windows")


class Cached:
    """A slow read-only probe: in a worker thread, at most one at a time,
    answered from cache for `ttl` seconds. A probe that outlives `timeout`
    keeps running (threads cannot be killed) but the request returns; the
    next request waits for that same run instead of starting another."""

    def __init__(self, fn: Callable[[], Any], ttl: float, timeout: float = PROBE_TIMEOUT):
        self.fn, self.ttl, self.timeout = fn, ttl, timeout
        self._lock = threading.Lock()
        self._value: Any = None
        self._at = -1e9
        self._running: threading.Event | None = None
        self._error: str | None = None

    def _run(self, done: threading.Event) -> None:
        try:
            value, error = self.fn(), None
        except Exception as exc:  # shown in the panel, never a server error
            value, error = None, f"{type(exc).__name__}: {exc}"
        with self._lock:
            self._value, self._error, self._at = value, error, time.monotonic()
            self._running = None
        done.set()

    def _start(self) -> threading.Event:
        with self._lock:
            if self._running is None:
                self._running = threading.Event()
                threading.Thread(
                    target=self._run, args=(self._running,), name="system-probe", daemon=True
                ).start()
            return self._running

    def fresh(self) -> bool:
        return self._at > -1e9 and time.monotonic() - self._at < self.ttl

    def get(self) -> tuple[Any, str | None]:
        """(value, error); raises TimeoutError when the probe is still running."""
        if not self.fresh() and not self._start().wait(self.timeout):
            raise TimeoutError
        with self._lock:
            return self._value, self._error


class Job:
    """One background action at a time (a backup, a verify, a report)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {"running": False}

    def start(self, kind: str, fn: Callable[[], Any], **info: Any) -> bool:
        with self._lock:
            if self._state.get("running"):
                return False
            self._state = {"kind": kind, "running": True, "started": time.time(), **info}
        threading.Thread(target=self._run, args=(fn,), name=f"system-{kind}", daemon=True).start()
        return True

    def _run(self, fn: Callable[[], Any]) -> None:
        try:
            result: dict[str, Any] = {"ok": True, "result": fn()}
        except Exception as exc:
            result = {"ok": False, "error": str(exc) or type(exc).__name__}
        with self._lock:
            self._state.update(result, running=False, finished=time.time())

    def state(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)


# -- Storage ---------------------------------------------------------------------


def _usage(data: Path) -> dict[str, Any]:
    from . import clean, storage

    where = data
    while not where.exists() and where.parent != where:
        where = where.parent
    try:
        used, total = storage.usage(where)
    except OSError as exc:
        return {"usage": None, "usage_error": str(exc)}
    return {
        "usage": {"path": str(where), "used": used, "total": total, "free": total - used},
        "free_goal": clean.min_free_bytes(total),
    }


def storage_report(data: Path, simulate: bool) -> dict[str, Any]:
    from . import clean, storage, wear

    out: dict[str, Any] = {"data_dir": str(data), "label": storage.LABEL, "simulate": simulate}
    if WINDOWS:
        out.update(windows=True, mounted_from=None, is_data_disk=False, device=None)
        out.update(clean=None, wear=None)
        out.update(_usage(data))
        return out
    try:
        mounted = storage.mounted_device(data)
    except storage.StorageError as exc:
        mounted, out["mount_error"] = None, str(exc)
    out["mounted_from"] = mounted
    out["is_data_disk"] = bool(mounted) and storage.is_data_disk(data)
    # blkid looks at the real disks: not in a simulation.
    out["device"] = None if simulate else storage.find_device()
    out.update(_usage(data))
    rep = clean.last()
    out["clean"] = (
        {
            k: rep.get(k)
            for k in ("time", "dry_run", "freed_bytes", "deleted_count", "notes", "still_low")
        }
        if isinstance(rep, dict)
        else None
    )
    media = wear.system_media()
    out["wear"] = {
        "media": media,
        "media_name": wear.MEDIA_NAMES.get(media, media),
        "flash": media in wear.FLASH,
        "offload": wear.offload_enabled(media),
        "hints": [{"check": c, "advice": a} for c, a in wear.hint(media)],
        "report": wear.report(media),
    }
    return out


# -- Backups ---------------------------------------------------------------------


def list_archives(folder: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"dir": str(folder), "archives": []}
    newest = []
    count = 0
    try:
        with os.scandir(folder) as entries:
            for i, e in enumerate(entries):
                if i >= MAX_SCANNED:
                    out["truncated"] = True
                    break
                if not ARCHIVE_RE.fullmatch(e.name):
                    continue
                try:
                    entry = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISREG(entry.st_mode):
                    continue
                count += 1
                row = (entry.st_mtime, e.name, entry.st_size)
                if len(newest) < MAX_LISTED:
                    heapq.heappush(newest, row)
                else:
                    heapq.heappushpop(newest, row)
    except FileNotFoundError:
        out["problem"] = f"{folder} does not exist yet"
        return out
    except OSError as exc:
        out["problem"] = f"cannot read {folder}: {exc.strerror or exc}"
        return out
    out["archives"] = [
        {"name": name, "size": size, "mtime": mtime}
        for mtime, name, size in sorted(newest, reverse=True)
    ]
    out["more"] = count - len(newest)
    out["writable"] = os.access(folder, os.W_OK | os.X_OK)
    return out


def archive_path(folder: Path, name: str) -> Path:
    """The archive `name` in `folder`, refusing anything that is not one."""
    if not isinstance(name, str) or not ARCHIVE_RE.fullmatch(name):
        raise ValueError("not a backup archive name")
    path = folder / name
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError(f"no archive {name} in {folder}")
    return path


def make_backup(items, folder: Path) -> dict[str, Any]:
    from . import backup

    name = f"sdrbox-backup-{platform.node() or 'sdrbox'}-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz"
    path = folder / name
    if not ARCHIVE_RE.fullmatch(name):
        raise ValueError(f"cannot name an archive after this host: {name}")
    try:
        manifest = backup.create(items, path)
    except PermissionError as exc:
        raise PermissionError(
            f"the dashboard cannot write or read {exc.filename or folder}: "
            "run the command below as root"
        ) from None
    return {
        "name": name,
        "items": [i["name"] for i in manifest["items"]],
        "missing": manifest["missing"],
        "skipped": manifest["skipped"],
        "problems": manifest["problems"],
    }


def verify_archive(path: Path) -> dict[str, Any]:
    from . import backup

    problems = backup.verify(path)
    return {"name": path.name, "problems": problems, "whole": not problems}


def plan_archive(path: Path) -> dict[str, Any]:
    from . import backup

    # Read-only listing: the archive is read in place (restore itself takes a
    # private snapshot first; that stays on the command line).
    steps = backup.plan_restore(path)
    return {
        "name": path.name,
        "files": [str(target) for _, target in steps[:MAX_PLAN_ROWS]],
        "count": len(steps),
    }


# -- Diagnostics -------------------------------------------------------------------


def deadline_runner(budget: float, run=None):
    """doctor.run, but every probe shares one time budget."""
    from . import doctor

    run = run or doctor.run
    started = time.monotonic()

    def runner(argv: Sequence[str], timeout: float) -> tuple[int, str]:
        # Subtract elapsed time so rounding an absolute deadline cannot
        # give the first probe more than the entire report budget.
        left = budget - (time.monotonic() - started)
        if left <= 1:
            return 124, "(skipped: the report's time limit was reached)"
        return run(argv, min(timeout, left))

    return runner


def diagnostics(config_path: str, simulate: bool, budget: float = REPORT_BUDGET) -> str:
    from . import doctor

    kwargs: dict[str, Any] = {
        "runner": deadline_runner(budget),
        "stations_check": doctor._check_stations(config_path),
    }
    if simulate:
        probes = doctor.WINDOWS_PROBES if WINDOWS else doctor.PROBES
        kwargs["probes"] = [p for p in probes if p.title in SIMULATED_PROBES]
        kwargs["files"] = ()
        if not WINDOWS:
            kwargs["computed"] = (
                ("Storage and flash wear", doctor._wear),
                ("Disk space and housekeeping", doctor._clean),
            )
    text = doctor.report(**kwargs)
    if simulate:
        head, sep, rest = text.partition("\n")
        text = (
            head
            + sep
            + "\nSimulated radios (--simulate): radio, USB and log probes are left out.\n"
            + rest
        )
    return doctor.redact(text)


# -- Bias tee ------------------------------------------------------------------------


def bias_rows(conf, resolved: dict, demo: bool) -> list[dict[str, Any]]:
    from . import biastee

    rows = []
    for name, spec in conf.devices.items():
        r = resolved.get(name)
        dev = r.device if r else None
        driver = (dev.driver if dev else "") or spec.match.get("driver", "") or "?"
        sup = biastee.support(driver)
        setting = spec.bias_tee
        why = {
            True: "bias_tee: true on the radio, subject to station overrides",
            False: "bias_tee: false on the radio",
            None: "off: not set on the radio",
        }[setting]
        warnings: list[str] = []
        stations = []
        for st in conf.stations_for(name):
            try:
                own = biastee.station_flag(st)
                on = biastee.wanted(st, spec)
                problem = biastee.problem(st, spec, driver)
            except ValueError as exc:
                warnings.append(str(exc))
                continue
            if problem:
                warnings.append(problem)
            stations.append(
                {
                    "name": st.name,
                    "on": on,
                    "why": (
                        "the station says " + ("on" if own else "off")
                        if own is not None
                        else "as the radio"
                    ),
                }
            )
        if sup.can == "no" and (setting or any(s["on"] for s in stations)):
            warnings.append(f"{name}: this radio has no bias tee ({sup.note})")
        try:
            controllable = biastee.controllable(driver, dev, spec, conf)
        except ValueError:  # a station's bad bias_tee: already a warning above
            controllable = False
        notes = []
        if driver == "rtlsdr" and not controllable:
            notes.append(
                "sdrbox leaves this stick's bias tee alone: not an RTL-SDR Blog stick "
                "and not declared in the stations file"
            )
        if demo:
            notes.append("Simulated radio: nothing is switched.")
        rows.append(
            {
                "radio": name,
                "driver": driver,
                "present": dev is not None,
                "support": {
                    "can": sup.can,
                    "volts": sup.volts,
                    "current": sup.current,
                    "models": sup.models,
                    "note": sup.note,
                },
                "setting": setting,
                "why": why,
                "stations": stations,
                "controllable": controllable,
                "warnings": warnings,
                "notes": notes,
            }
        )
    return rows


# -- Host ----------------------------------------------------------------------------


def decoder_updates(simulate: bool) -> list[dict[str, str]]:
    """Decoders built from source that this release would build in a newer version."""
    from . import components, decoderpins

    if simulate:
        return []
    return [
        {
            "program": u.program,
            "installed": u.installed,
            "pinned": u.pinned,
            "command": components.add_hint(u.component),
        }
        for u in decoderpins.outdated()
    ]


def host_report(conf, resolved: dict, simulate: bool) -> dict[str, Any]:
    from . import board as boards
    from . import gpu, tune

    b = boards.detect()
    found = [r.device for r in resolved.values() if r.device]
    findings = boards.assess(b, conf, boards._drivers(conf, found))
    return {
        "simulate": simulate,
        "tune": [] if WINDOWS else tune.check_all(),
        "updates": decoder_updates(simulate),
        "board": {
            "key": b.key,
            "model": b.model,
            "edge": b.edge,
            "advice": b.advice,
            "max_rate": {d: boards.msps(r) for d, r in b.max_rate.items()},
            "findings": [
                {"station": f.station, "status": f.status, "detail": f.detail} for f in findings
            ],
        },
        # Pi power flags and NVIDIA GPUs are hardware: not in a simulation.
        "throttled": None if simulate else boards.throttled(),
        "gpus": [] if simulate else gpu.query(),
        "nvidia_smi": None if simulate else shutil.which("nvidia-smi") is not None,
    }


# -- The extension -------------------------------------------------------------------


class SystemExtension(Extension):
    name = "system"
    script = "system.js"
    home_script = "receiverhealth.js"
    page = "system"

    def __init__(self, args, config, manager) -> None:
        self.args, self.config, self.manager = args, config, manager
        self.simulate = getattr(args, "simulate", None) is not None
        self.demo = bool(getattr(getattr(manager, "settings", None), "demo", False))
        self.allow_edit = bool(getattr(args, "allow_edit", False))
        self.config_path = str(getattr(args, "config", "") or "")
        data = getattr(args, "data_dir", None)
        self.data_dir = Path(data) if data else None
        archives = getattr(args, "archive_dir", None)
        if not archives and self.simulate:
            # A simulation never writes into the box's own backup folder:
            # the folder it already uses for dashboard edits.
            archives = getattr(args, "backup_dir", None)
        self.archives = Path(archives) if archives else DEFAULT_ARCHIVES
        self.archive_job = Job()
        self.packaged = (
            not WINDOWS
            and not self.simulate
            and not self.demo
            and not archives
            and Path(self.config_path) == archive_bridge.CONFIG
        )
        self.service_allowed = (
            self.packaged and self.allow_edit and bool(getattr(args, "token_set", False))
        )
        self.inventory = Cached(lambda: archive_bridge.request("list"), ttl=10, timeout=6)
        self.report_job = Job()
        self._plan_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._last_test_at: float | None = None
        self.storage = Cached(self._storage, ttl=10)
        self.host = Cached(self._host, ttl=30)

    # what the probes read

    def _data(self) -> Path:
        from . import storage

        return self.data_dir or storage.data_dir()

    def _storage(self) -> dict:
        out = {**storage_report(self._data(), self.simulate), "messages": None}
        room = getattr(self.manager, "message_room", None)  # None with --no-store
        if room is not None:
            with contextlib.suppress(sqlite3.Error):  # the disks are worth a look all the same
                out["messages"] = room.view()
        return out

    def _host(self) -> dict:
        return host_report(self.manager.config, dict(self.manager.resolved), self.simulate)

    def backup_items(self) -> list:
        from . import backup

        if not self.simulate:
            return backup.default_items(Path(self.config_path))
        # A simulation backs up its own files, never the host's /etc/sdrbox.
        items = [backup.Item("stations", Path(os.path.abspath(self.config_path)), "file")]
        db = getattr(self.args, "db", None)
        if db:
            items.append(backup.Item("messages", Path(os.path.abspath(db)), "sqlite"))
        return items

    def private_service(self) -> bool:
        return self.service_allowed and archive_bridge.SOCKET.is_socket()

    def _save_private(self) -> dict:
        result = archive_bridge.request("backup")
        self.inventory = Cached(lambda: archive_bridge.request("list"), ttl=10, timeout=6)
        return result

    def commands(self) -> dict[str, str]:
        d = str(self.archives)
        return {
            "backup": f"sudo sdrbox backup --dir {d} --keep 8",
            "verify": f"sudo sdrbox restore {d}/ARCHIVE --verify",
            "dry_run": f"sudo sdrbox restore {d}/ARCHIVE --dry-run",
            "restore": f"sudo sdrbox restore {d}/ARCHIVE",
        }

    def routes(self, app) -> None:
        from fastapi import Body, HTTPException

        def linux_only(what: str) -> None:
            if WINDOWS:
                raise HTTPException(501, LINUX_ONLY.format(what))

        def editing() -> None:
            if not self.allow_edit:
                raise HTTPException(403, "This needs sdrbox serve --allow-edit.")

        async def probe(cached: Cached, what: str) -> dict:
            try:
                value, error = await asyncio.to_thread(cached.get)
            except TimeoutError:
                raise HTTPException(504, f"Still checking {what}: try again in a moment.") from None
            if error:
                raise HTTPException(500, f"Could not check {what}: {error}")
            return value

        @app.get("/api/system/storage")
        async def system_storage():
            res = dict(await probe(self.storage, "the storage"))
            res["commands"] = ["sdrbox storage status", "sdrbox clean --last"]
            return res

        @app.get("/api/system/backups")
        def system_backups():
            if WINDOWS:
                res = {"dir": str(self.archives), "archives": [], "unsupported": True}
                res["problem"] = (
                    "Not on Windows. Stations, settings, keys, messages and recordings are all "
                    f"in {root()}: stop the dashboard and copy that folder."
                )
            elif self.private_service():
                res = {"dir": str(self.archives), "archives": [], "private": True}
                try:
                    listing, error = self.inventory.get()
                except TimeoutError:
                    listing, error = None, archive_bridge.UNAVAILABLE
                if error:
                    res["problem"] = error
                else:
                    res.update(listing)
            elif self.packaged:
                res = {
                    "dir": str(self.archives),
                    "archives": [],
                    "unsupported": True,
                    "problem": "Private backups need dashboard login, editing and the local backup socket.",
                }
                if self.service_allowed:
                    res["setup"] = "sudo systemctl enable --now sdrbox-archive.socket"
            else:
                res = list_archives(self.archives)
            res.update(
                job=self.archive_job.state(),
                editable=self.allow_edit,
                simulate=self.simulate,
                commands={} if WINDOWS else self.commands(),
            )
            return res

        def use_service() -> bool:
            if self.packaged and not self.private_service():
                raise HTTPException(
                    503, "Enable dashboard login, editing and sdrbox-archive.socket on the host."
                )
            return self.packaged

        def selected_archive(name: str) -> Path | None:
            try:
                if use_service():
                    if not isinstance(name, str) or not ARCHIVE_RE.fullmatch(name):
                        raise ValueError("not a backup archive name")
                    return None
                return archive_path(self.archives, name)
            except (ValueError, OSError) as exc:
                raise HTTPException(404, str(exc)) from None

        @app.post("/api/system/backups")
        def system_backup_now():
            editing()
            linux_only("sdrbox backup")

            def save():
                return make_backup(self.backup_items(), self.archives)

            worker = self._save_private if use_service() else save
            if not self.archive_job.start("backup", worker):
                raise HTTPException(409, "A backup or check is running already.")
            return self.archive_job.state()

        @app.post("/api/system/backups/verify")
        def system_verify(body: dict = Body(...)):  # noqa: B008
            editing()
            linux_only("sdrbox backup")
            name = body.get("name") if isinstance(body, dict) else None
            path = selected_archive(name)

            def verify():
                return (
                    archive_bridge.request("verify", name) if path is None else verify_archive(path)
                )

            if not self.archive_job.start("verify", verify, name=name):
                raise HTTPException(409, "A backup or check is running already.")
            return self.archive_job.state()

        @app.get("/api/system/backups/plan")
        async def system_plan(name: str):
            linux_only("sdrbox restore")
            path = selected_archive(name)
            if not self._plan_lock.acquire(blocking=False):
                raise HTTPException(409, "Another archive is being read: try again in a moment.")
            from . import backup

            def run() -> dict:
                try:
                    if path is None:
                        return archive_bridge.request("plan", name)
                    return plan_archive(path)
                finally:
                    self._plan_lock.release()

            task = asyncio.ensure_future(asyncio.to_thread(run))
            try:
                return await asyncio.wait_for(asyncio.shield(task), PLAN_TIMEOUT)
            except TimeoutError:
                raise HTTPException(504, "Reading the archive takes too long here.") from None
            except archive_bridge.Refused as exc:
                raise HTTPException(409, str(exc)) from None
            except PermissionError:
                raise HTTPException(
                    403, f"The dashboard cannot read {path}: use the command below as root."
                ) from None
            except (backup.RestoreError, OSError, EOFError, ValueError) as exc:
                raise HTTPException(422, f"Cannot read {name}: {exc}") from None
            except Exception as exc:  # tarfile errors and the like
                raise HTTPException(422, f"Cannot read {name}: {exc}") from None

        from .web import ClientBudget, FinalizedStreamingResponse

        downloads = ClientBudget(qualification.DOWNLOAD_SLOTS)

        @app.get("/api/system/qualification.json")
        async def system_qualification():
            return await snapshot(qualification.report, attachment=True)

        @app.get("/api/system/receivers")
        async def receiver_health():
            return await snapshot(qualification.diagnostics, attachment=False)

        async def snapshot(build, *, attachment):
            if not await downloads.acquire():
                raise HTTPException(429, "Hardware downloads busy. Try again.")
            try:
                try:
                    data = build(self.manager, self.simulate or self.demo)
                except ValueError:
                    raise HTTPException(422, "Hardware snapshot unavailable.") from None
                headers = {"Cache-Control": "no-store"}
                if attachment:
                    headers["Content-Disposition"] = 'attachment; filename="sdrbox-hardware.json"'
                return FinalizedStreamingResponse(
                    iter((data,)),
                    media_type="application/json",
                    headers=headers,
                    finalize=downloads.release,
                )
            except BaseException:
                await downloads.release()
                raise

        @app.get("/api/system/report")
        def system_report():
            return {
                **self.report_job.state(),
                "simulate": self.simulate,
                "command": "sdrbox doctor" if WINDOWS else "sudo sdrbox doctor",
            }

        @app.post("/api/system/report")
        def system_report_start():
            started = self.report_job.start(
                "report", lambda: diagnostics(self.config_path, self.simulate)
            )
            if not started:
                raise HTTPException(409, "A report is being written already.")
            return self.report_job.state()

        @app.get("/api/system/biastee")
        def system_biastee():
            return {
                "radios": bias_rows(self.manager.config, dict(self.manager.resolved), self.demo),
                "simulate": self.simulate,
                "commands": [
                    "sdrbox bias-tee status",
                    f"{'' if WINDOWS else 'sudo '}sdrbox bias-tee set RADIO on|off",
                ],
            }

        @app.get("/api/system/alerts")
        def system_alerts():
            from . import alerts

            out: dict[str, Any] = {
                "configured": False,
                "simulate": self.demo,
                "editable": self.allow_edit,
                "command": "sdrbox alerts test",
            }
            try:
                s = alerts.parse((getattr(self.config, "sections", None) or {}).get("alerts"))
            except alerts.AlertError as exc:
                out["error"] = str(exc)
                return out
            if s is not None:
                # Target kinds only: ntfy topics and webhook URLs are secrets.
                out.update(
                    configured=True,
                    targets=s.targets,
                    level=s.level,
                    repeat_hours=round(s.repeat_s / 3600, 2),
                    ignore=s.ignore,
                )
            out["can_test"] = bool(out["configured"] and self.allow_edit and not self.demo)
            return out

        @app.post("/api/system/alerts/test")
        def system_alert_test():
            from . import __version__, alerts

            editing()
            if self.demo:
                raise HTTPException(409, "The demo sends no alerts.")
            try:
                s = alerts.parse((getattr(self.config, "sections", None) or {}).get("alerts"))
            except alerts.AlertError as exc:
                raise HTTPException(409, str(exc)) from None
            if s is None:
                raise HTTPException(409, "No alerts: section in the stations file.")
            if not self._send_lock.acquire(blocking=False):
                raise HTTPException(409, "A test alert is being sent already.")
            try:
                now = time.monotonic()
                # Subtract the clock readings first. Rounding an absolute
                # deadline can otherwise add a second to Retry-After.
                elapsed = (
                    now - self._last_test_at
                    if self._last_test_at is not None
                    else TEST_ALERT_INTERVAL
                )
                if elapsed < TEST_ALERT_INTERVAL:
                    retry = math.ceil(TEST_ALERT_INTERVAL - elapsed)
                    raise HTTPException(
                        429,
                        f"Please wait {retry} s before sending another test alert.",
                        headers={"Retry-After": str(retry)},
                    )
                # Reserve before delivery, including attempts that fail downstream.
                self._last_test_at = now
                host = platform.node()
                results = alerts.send(
                    s,
                    f"sdrbox {host}: test alert",
                    f"This is a test from sdrbox {__version__} on {host}. Alerts work.",
                    "default",
                )
            finally:
                self._send_lock.release()
            return {"results": results, "ok": all(v == "ok" for v in results.values())}

        @app.post("/api/alerts/test")
        def automation_alert_test():
            # The Automation panel expects the per-target results directly.
            # Both buttons share edit checks, demo policy, lock and cooldown.
            return system_alert_test()["results"]

        @app.get("/api/system/host")
        async def system_host():
            res = dict(await probe(self.host, "this computer"))
            tune = {
                "tune": "sdrbox tune",
                "apply": "sudo sdrbox tune apply ID",
                "revert": "sudo sdrbox tune revert ID",
            }
            res["commands"] = {
                **({} if WINDOWS else tune),
                "board": "sdrbox board",
                "gpu": "sdrbox gpu status",
            }
            return res


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--archive-dir",
        help="backup archives the System page lists and writes "
        f"(default {DEFAULT_ARCHIVES}, where sdrbox-backup.timer puts them; "
        "with --simulate the --backup-dir folder)",
    )


def make_extension(args, config, manager):
    return SystemExtension(args, config, manager)
