"""Invent panel: the receive-only experiments of `sdrdsp invent` in the dashboard.

Browse the catalogue (ratings, what each needs), run an invention's
simulated demo or run it on a recording or log from the data folder, and
start it live on a radio. The analysis runs in sdrdsp with the distro's
python3 (`python3 -m sdrdsp.panel`), as every sdrdsp job does; sdrbox only
passes the JSON on.

Live runs are quick stations from the radio's feature menu
(`invent-<name>@<radio>`, `sdrdsp invent live`): the same supervisor, lease
and TX guard as any station. Their results arrive as decoded messages, so
the page gets them over the live event stream like every other decode.

    GET  /api/invent                          the catalogue
    GET  /api/invent/files                    recordings and logs to run on
    POST /api/invent/{name}/demo   {seed}
    POST /api/invent/{name}/run    {path, set: {key: value}}
"""

from __future__ import annotations

import asyncio
import contextlib
import heapq
import json
import math
import os
import subprocess
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

from . import boxconf, oscompat
from .processio import bounded_run
from .sdrdsp_jobs import default_python, default_repo_dir

TIMEOUT_S = 120.0
# A catalogue that could not be read is asked for again after this long, not
# on every request (each try starts a Python process).
RETRY_S = 30.0
# What `run` reads: recordings, and decoder logs and tables.
INPUT_SUFFIXES = (".sigmf-meta", ".jsonl", ".json", ".csv", ".log", ".txt")
MAX_FILES = 300
MAX_DEPTH = 4
MAX_SCAN_ENTRIES = 10_000
MAX_SCAN_DIRS = 1024
DEMO_CACHE_ENTRIES = 64
DEMO_CACHE_TTL_S = 3600.0
DEMO_CACHE_BYTES = 16 << 20
DEMO_JOBS = 1
PANEL_JOBS = 8  # all panels together, including replacements still draining
_panel_slots = threading.BoundedSemaphore(PANEL_JOBS)
PANEL_STDOUT_MAX = 8 << 20
PANEL_STDERR_MAX = 64 << 10
MIN_SEED = -(2**31)
MAX_SEED = 2**31 - 1
MAX_OPTIONS = 32
MAX_OPTION_BYTES = 1024
MAX_OPTIONS_BYTES = 8192


def _option_args(opts: Any) -> list[str]:
    """Limit count and encoded argument bytes before any worker can start."""
    if not isinstance(opts, dict) or len(opts) > MAX_OPTIONS:
        raise ValueError(f"set must be a mapping of at most {MAX_OPTIONS} options")
    argv = []
    seen = set()
    remaining = MAX_OPTIONS_BYTES
    for key, value in opts.items():
        if not isinstance(value, (str, int, float, bool)) or (
            isinstance(value, float) and not math.isfinite(value)
        ):
            raise ValueError("each option needs a string, number or boolean")
        if len(key) > MAX_OPTION_BYTES or (
            isinstance(value, str) and len(value) > MAX_OPTION_BYTES
        ):
            raise ValueError(f"each option is limited to {MAX_OPTION_BYTES} bytes")
        key = key.strip()
        if not key or key.startswith("-") or "=" in key or key in seen:
            raise ValueError(
                "option names must be distinct, non-empty and contain no = or leading -"
            )
        seen.add(key)
        option = f"{key}={value}"
        size = len(option.encode())
        if "\x00" in option or size > MAX_OPTION_BYTES:
            raise ValueError(f"each option is limited to {MAX_OPTION_BYTES} bytes without NUL")
        remaining -= size
        if remaining < 0:
            raise ValueError(f"options exceed {MAX_OPTIONS_BYTES} bytes in total")
        argv.extend(("--set", option))
    return argv


class PanelError(RuntimeError):
    pass


class Slot:
    """One `sdrdsp.panel` process at a time for a panel, which can be stopped.

    A panel run used to be a plain subprocess.run: a slow one (an RF map
    with terrain, an experiment on a long recording) held its button on
    "Working..." until it finished or hit the timeout, a second click got
    "still running", and closing the page did not stop it. Now the page can
    cancel it, and a panel that only ever wants its newest answer (the RF
    map) replaces the older run instead of queueing behind it.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._owner: threading.Event | None = None
        self.what = ""
        self.since = 0.0

    def view(self) -> dict | None:
        with self._lock:
            if self._proc is None:
                return None
            return {"what": self.what, "seconds": round(time.time() - self.since, 1)}

    def busy(self) -> bool:
        with self._lock:
            return self._proc is not None

    def start(
        self,
        argv: list[str],
        what: str,
        replace: bool,
        *,
        owner: threading.Event | None = None,
        **popen,
    ) -> subprocess.Popen:
        with self._lock:
            # A disconnected request must neither launch nor replace a newer job.
            if owner is not None and owner.is_set():
                raise PanelError("cancelled")
            if self._proc is not None:
                if not replace:
                    raise PanelError(
                        f"another experiment is still running ({self.what}); "
                        "cancel it or try again in a moment"
                    )
                self._stop_locked()
            usual = {"stdin": subprocess.DEVNULL, **oscompat.GROUP}
            self._proc = subprocess.Popen(argv, **(usual | popen))
            self._owner = owner
            self.what, self.since = what, time.time()
            return self._proc

    def done(self, proc: subprocess.Popen) -> bool:
        """Forget proc; True when it was cancelled (by cancel() or a newer run)."""
        with self._lock:
            if self._proc is not proc:
                return True  # cancelled or replaced while its pipes were draining
            self._proc = self._owner = None
            return False

    def cancel(self, owner: threading.Event | None = None) -> bool:
        with self._lock:
            if owner is not None and owner is not self._owner:
                return False
            return self._stop_locked()

    def _stop_locked(self) -> bool:
        proc = self._proc
        if proc is None:
            return False
        with contextlib.suppress(OSError):
            oscompat.signal_group(proc.pid, oscompat.SIGKILL, fallback=proc.kill)
        self._proc = self._owner = None
        return True


@contextlib.asynccontextmanager
async def slot_owner(request, slot: Slot):
    """Cancel only this request's calculation, even if another tab starts one."""
    owner = threading.Event()

    async def disconnect():
        while (await request.receive())["type"] != "http.disconnect":
            pass
        owner.set()
        await asyncio.to_thread(slot.cancel, owner)

    watcher = asyncio.create_task(disconnect())
    try:
        yield owner
    except asyncio.CancelledError:
        owner.set()
        await asyncio.shield(asyncio.to_thread(slot.cancel, owner))
        raise
    finally:
        # The web server's middleware can swallow a cancellation that arrives
        # with another event: ask again until the task has really ended.
        while not watcher.done():
            watcher.cancel()
            await asyncio.wait([watcher], timeout=0.1)


def sdrdsp_json(
    args: list[str],
    timeout: float = TIMEOUT_S,
    slot: Slot | None = None,
    replace: bool = False,
    owner: threading.Event | None = None,
    env: dict[str, str] | None = None,
) -> dict:
    """Run `python3 -m sdrdsp.panel ARGS` and return its JSON; PanelError on failure.

    slot: run it there (one at a time, cancellable; replace stops the run
    already in it instead of refusing).
    env: more environment for it. Secrets go here: every user can read the
    arguments of a process."""
    env = {**os.environ, **(env or {})}
    repo = str(default_repo_dir())
    env["PYTHONPATH"] = repo + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    argv = [default_python(), "-m", "sdrdsp.panel", *args]
    slot = slot or Slot()
    proc = None

    def start(cmd, **kwargs):
        nonlocal proc
        proc = slot.start(cmd, " ".join(args[:2]), replace, owner=owner, **kwargs)
        return proc

    if not _panel_slots.acquire(blocking=False):
        raise PanelError("too many experiments still running, try again in a moment")
    try:
        result = bounded_run(
            argv,
            timeout,
            popen=start,
            cwd=repo,
            env=env,
            stdout_limit=PANEL_STDOUT_MAX,
            stderr_limit=PANEL_STDERR_MAX,
            stderr_tail=True,
        )
    except FileNotFoundError:
        raise PanelError(f"{default_python()} not found (SDRBOX_SDRDSP_PYTHON)") from None
    finally:
        cancelled = proc is not None and slot.done(proc)
        _panel_slots.release()
    if cancelled:
        raise PanelError("cancelled")
    if result.timed_out:
        raise PanelError(f"sdrdsp took longer than {timeout:g} s and was stopped") from None
    stdout, stderr = result.stdout, result.stderr
    if result.error:
        detail = f"; stderr tail: {stderr}" if stderr.strip() else ""
        raise PanelError(f"panel {result.error}{detail}")
    if result.returncode != 0:
        # sdrdsp.panel says what went wrong as {"error": "..."}; anything
        # else (a crash) is reported by its last line.
        try:
            err = json.loads(stdout).get("error")
        except (ValueError, AttributeError):
            err = None
        if err:
            raise PanelError(err)
        tail = (stderr or stdout).strip().splitlines()[-1:] or ["no output"]
        if "No module named" in tail[0]:
            tail = [f"sdrdsp is not installed for {default_python()} ({tail[0]})"]
        raise PanelError(tail[0])
    try:
        return json.loads(stdout)
    except ValueError:
        raise PanelError("sdrdsp printed something that is not JSON") from None


def input_listing(data: Path, *, suffixes: tuple[str, ...] = INPUT_SUFFIXES) -> dict:
    """Bounded input-file catalogue with explicit truncation status."""
    heap: list[tuple[float, str, dict]] = []
    if not data.is_dir():
        return {
            "files": [],
            "partial": False,
            "reason": None,
            "scanned_entries": 0,
            "scanned_dirs": 0,
        }
    root = data.resolve()
    stack = [(root, 0)]
    queued_dirs = 1
    scanned_dirs = 0
    scanned_entries = 0
    reasons: set[str] = set()
    stop = False
    while stack and not stop:
        folder, depth = stack.pop()
        scanned_dirs += 1
        try:
            iterator = os.scandir(folder)
        except OSError:
            continue
        with iterator:
            for entry in iterator:
                scanned_entries += 1
                if scanned_entries > MAX_SCAN_ENTRIES:
                    reasons.add(f"entry limit {MAX_SCAN_ENTRIES} reached")
                    stop = True
                    break
                if entry.name.startswith("."):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if depth >= MAX_DEPTH:
                            reasons.add(f"depth limit {MAX_DEPTH} reached")
                        elif queued_dirs >= MAX_SCAN_DIRS:
                            reasons.add(f"directory limit {MAX_SCAN_DIRS} reached")
                        else:
                            stack.append((Path(entry.path), depth + 1))
                            queued_dirs += 1
                        continue
                    if not entry.name.endswith(suffixes) or not entry.is_file(
                        follow_symlinks=False
                    ):
                        continue
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                p = Path(entry.path)
                try:
                    rel = p.relative_to(root).as_posix()  # the same on Windows
                except ValueError:
                    continue
                item = {"path": rel, "bytes": st.st_size, "time": st.st_mtime}
                candidate = (st.st_mtime, rel, item)
                if len(heap) < MAX_FILES:
                    heapq.heappush(heap, candidate)
                else:
                    reasons.add(f"file limit {MAX_FILES} reached")
                    if candidate > heap[0]:
                        heapq.heapreplace(heap, candidate)
    files = [item for _, _, item in sorted(heap, reverse=True)]
    return {
        "files": files,
        "partial": bool(reasons),
        "reason": "; ".join(sorted(reasons)) or None,
        "scanned_entries": min(scanned_entries, MAX_SCAN_ENTRIES),
        "scanned_dirs": scanned_dirs,
    }


def list_inputs(data: Path) -> list[dict]:
    """Compatibility view of :func:`input_listing` for internal callers."""
    return input_listing(data)["files"]


def inside(data: Path, rel: str) -> Path:
    """The data-folder file `rel` names; ValueError for anything outside it."""
    p = (data / rel).resolve()
    root = data.resolve()
    if root not in p.parents or not p.is_file():
        raise ValueError(f"{rel!r} is not a file in {data}")
    return p


def make_extension(args, config, manager):
    from .extensions import Extension

    settings = getattr(manager, "settings", None)
    data_dir = Path(settings.data_dir) if settings else boxconf.data_dir()

    class Invent(Extension):
        name = "invent"
        script = "invent.js"
        page = "lab"

        def __init__(self):
            self._catalogue: dict | None = None
            self._cat_country: str | None = None
            self._failed: tuple[float, dict] | None = None
            self._cat_lock = threading.Lock()
            self.slot = Slot()
            self._demos: OrderedDict[tuple[str, int], tuple[dict, int]] = OrderedDict()
            self._demo_bytes = 0
            self._demo_lock = threading.Lock()
            self._demo_slots = threading.BoundedSemaphore(DEMO_JOBS)

        def demo_cached(self, key: tuple[str, int]) -> dict | None:
            now = time.time()
            with self._demo_lock:
                for stale, (value, size) in list(self._demos.items()):
                    if now - value["time"] > DEMO_CACHE_TTL_S:
                        self._demos.pop(stale, None)
                        self._demo_bytes -= size
                entry = self._demos.get(key)
                if entry is not None:
                    self._demos.move_to_end(key)
                    return entry[0]
                return None

        def cache_demo(self, key: tuple[str, int], value: dict) -> dict:
            size = len(json.dumps(value, separators=(",", ":"), default=str).encode())
            with self._demo_lock:
                previous = self._demos.pop(key, None)
                if previous is not None:
                    self._demo_bytes -= previous[1]
                if size > DEMO_CACHE_BYTES:
                    return value
                self._demos[key] = (value, size)
                self._demo_bytes += size
                self._demos.move_to_end(key)
                while self._demos and (
                    len(self._demos) > DEMO_CACHE_ENTRIES or self._demo_bytes > DEMO_CACHE_BYTES
                ):
                    _, (_, old_size) = self._demos.popitem(last=False)
                    self._demo_bytes -= old_size
            return value

        def catalogue(self) -> dict:
            """What sdrdsp offers, with the frequencies of the station's country."""
            country = getattr(manager.settings, "country", None)
            if self._catalogue is not None and self._cat_country == country:
                return self._catalogue
            with self._cat_lock:
                if self._catalogue is not None and self._cat_country == country:
                    return self._catalogue
                if self._failed and time.time() - self._failed[0] < RETRY_S:
                    return self._failed[1]
                try:
                    args = ["catalogue", *(["--country", country] if country else [])]
                    self._catalogue = {"available": True, **sdrdsp_json(args, 60)}
                    self._cat_country = country
                except PanelError as exc:
                    why = {"available": False, "why": str(exc), "inventions": []}
                    self._failed = (time.time(), why)
                    return why
                return self._catalogue

        def names(self) -> set[str]:
            return {i["name"] for i in self.catalogue()["inventions"]}

        def analyse(self, args: list[str]) -> dict:
            # One at a time: some runs take a core for a while, and a second
            # click must not queue up more. The page can cancel it.
            return sdrdsp_json(args, slot=self.slot)

        def routes(self, app):
            from fastapi import Body, HTTPException

            def known(name: str) -> None:
                cat = self.catalogue()
                if not cat["available"]:
                    raise HTTPException(503, cat["why"])
                if name not in self.names():
                    raise HTTPException(404, f"unknown invention {name!r}")

            def answer(fn, *a):
                try:
                    return fn(*a)
                except PanelError as exc:
                    code = (
                        409
                        if "still running" in str(exc)
                        else 499
                        if str(exc) == "cancelled"
                        else 422
                    )
                    raise HTTPException(code, str(exc)) from None

            @app.post("/api/invent/cancel")
            def cancel():
                return {"cancelled": self.slot.cancel()}

            @app.get("/api/invent")
            def catalogue():
                return {**self.catalogue(), "data_dir": str(data_dir)}

            @app.get("/api/invent/files")
            def files():
                return {"data_dir": str(data_dir), **input_listing(data_dir)}

            @app.post("/api/invent/{name}/demo")
            async def demo(name: str, b: dict = Body(default={})):  # noqa: B008
                await asyncio.to_thread(known, name)
                try:
                    seed = int(b.get("seed", 1))
                except (TypeError, ValueError):
                    raise HTTPException(422, "seed must be a whole number") from None
                if not MIN_SEED <= seed <= MAX_SEED:
                    raise HTTPException(422, f"seed must be between {MIN_SEED} and {MAX_SEED}")
                key = (name, seed)
                if (hit := self.demo_cached(key)) is not None:
                    return hit
                if not self._demo_slots.acquire(blocking=False):
                    raise HTTPException(429, "demo computation budget is busy; retry shortly")

                def compute_reserved():
                    try:
                        # A preceding request may have filled this key between
                        # the first cache check and our slot reservation.
                        if (hit := self.demo_cached(key)) is not None:
                            return hit
                        res = answer(self.analyse, ["demo", name, "--seed", str(seed)])
                        return self.cache_demo(key, {**res, "time": time.time()})
                    finally:
                        # Ownership lives with the worker, not the request: an
                        # HTTP disconnect cancels the await but cannot make a
                        # still-running computation's slot available early.
                        self._demo_slots.release()

                try:
                    future = asyncio.get_running_loop().run_in_executor(None, compute_reserved)
                except BaseException:
                    self._demo_slots.release()
                    raise
                return await asyncio.shield(future)

            @app.post("/api/invent/{name}/run")
            async def run(name: str, b: dict = Body(default={})):  # noqa: B008
                try:
                    options = _option_args(b.get("set", {}))
                    path = inside(data_dir, str(b.get("path", "")))
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from None
                await asyncio.to_thread(known, name)
                argv = ["run", name, str(path), *options]
                res = await asyncio.to_thread(answer, self.analyse, argv)
                return {
                    **res,
                    "input": path.relative_to(data_dir.resolve()).as_posix(),
                    "time": time.time(),
                }

        def status(self) -> dict[str, Any] | None:
            run = self.slot.view()
            return {"running": run} if run else None

    return Invent()
