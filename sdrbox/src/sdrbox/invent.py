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

import contextlib
import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .sdrdsp_jobs import default_python, default_repo_dir

TIMEOUT_S = 120.0
# A catalogue that could not be read is asked for again after this long, not
# on every request (each try starts a Python process).
RETRY_S = 30.0
# What `run` reads: recordings, and decoder logs and tables.
INPUT_SUFFIXES = (".sigmf-meta", ".jsonl", ".json", ".csv", ".log", ".txt")
MAX_FILES = 300
MAX_DEPTH = 4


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
        self._cancelled: set[int] = set()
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

    def start(self, argv: list[str], what: str, replace: bool, **popen) -> subprocess.Popen:
        with self._lock:
            if self._proc is not None:
                if not replace:
                    raise PanelError(
                        f"another experiment is still running ({self.what}); "
                        "cancel it or try again in a moment"
                    )
                self._stop_locked()
            self._proc = subprocess.Popen(argv, **popen)
            self.what, self.since = what, time.time()
            return self._proc

    def done(self, proc: subprocess.Popen) -> bool:
        """Forget proc; True when it was cancelled (by cancel() or a newer run)."""
        with self._lock:
            if self._proc is proc:
                self._proc = None
            if proc.pid in self._cancelled:
                self._cancelled.discard(proc.pid)
                return True
            return False

    def cancel(self) -> bool:
        with self._lock:
            return self._stop_locked()

    def _stop_locked(self) -> bool:
        proc = self._proc
        if proc is None:
            return False
        self._cancelled.add(proc.pid)
        with contextlib.suppress(OSError):
            proc.kill()
        self._proc = None
        return True


def sdrdsp_json(
    args: list[str],
    timeout: float = TIMEOUT_S,
    slot: Slot | None = None,
    replace: bool = False,
) -> dict:
    """Run `python3 -m sdrdsp.panel ARGS` and return its JSON; PanelError on failure.

    slot: run it there (one at a time, cancellable; replace stops the run
    already in it instead of refusing)."""
    env = {**os.environ}
    repo = str(default_repo_dir())
    env["PYTHONPATH"] = repo + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    argv = [default_python(), "-m", "sdrdsp.panel", *args]
    popen = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=repo, env=env)
    slot = slot or Slot()
    try:
        proc = slot.start(argv, " ".join(args[:2]), replace, **popen)
    except FileNotFoundError:
        raise PanelError(f"{default_python()} not found (SDRBOX_SDRDSP_PYTHON)") from None
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        slot.done(proc)
        raise PanelError(f"sdrdsp took longer than {timeout:g} s and was stopped") from None
    if slot.done(proc):
        raise PanelError("cancelled")
    if proc.returncode != 0:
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


def list_inputs(data: Path) -> list[dict]:
    """Recordings and logs under the data folder, newest first (relative paths)."""
    out: list[tuple[float, dict]] = []
    if not data.is_dir():
        return []
    base = len(data.parts)
    for root, dirs, files in os.walk(data):
        depth = len(Path(root).parts) - base
        dirs[:] = [d for d in sorted(dirs) if not d.startswith(".")] if depth < MAX_DEPTH else []
        for f in files:
            if not f.endswith(INPUT_SUFFIXES) or f.startswith("."):
                continue
            p = Path(root) / f
            try:
                st = p.stat()
            except OSError:
                continue
            rel = p.relative_to(data).as_posix()  # the same on Windows
            out.append((st.st_mtime, {"path": rel, "bytes": st.st_size, "time": st.st_mtime}))
    out.sort(key=lambda x: -x[0])
    return [d for _, d in out[:MAX_FILES]]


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
    data_dir = Path(settings.data_dir) if settings else Path("/srv/sdr")

    class Invent(Extension):
        name = "invent"
        script = "invent.js"
        page = "lab"

        def __init__(self):
            self._catalogue: dict | None = None
            self._failed: tuple[float, dict] | None = None
            self._cat_lock = threading.Lock()
            self.slot = Slot()
            self._demos: dict[tuple[str, int], dict] = {}

        def catalogue(self) -> dict:
            if self._catalogue is not None:
                return self._catalogue
            with self._cat_lock:
                if self._catalogue is not None:
                    return self._catalogue
                if self._failed and time.time() - self._failed[0] < RETRY_S:
                    return self._failed[1]
                try:
                    self._catalogue = {"available": True, **sdrdsp_json(["catalogue"], 60)}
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
                return {"data_dir": str(data_dir), "files": list_inputs(data_dir)}

            @app.post("/api/invent/{name}/demo")
            async def demo(name: str, b: dict = Body(default={})):  # noqa: B008
                import asyncio

                await asyncio.to_thread(known, name)
                try:
                    seed = int(b.get("seed", 1))
                except (TypeError, ValueError):
                    raise HTTPException(422, "seed must be a whole number") from None
                key = (name, seed)
                if key not in self._demos:  # a demo is deterministic per seed
                    res = await asyncio.to_thread(
                        answer, self.analyse, ["demo", name, "--seed", str(seed)]
                    )
                    self._demos[key] = {**res, "time": time.time()}
                return self._demos[key]

            @app.post("/api/invent/{name}/run")
            async def run(name: str, b: dict = Body(default={})):  # noqa: B008
                import asyncio

                await asyncio.to_thread(known, name)
                try:
                    path = inside(data_dir, str(b.get("path", "")))
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from None
                opts = b.get("set") or {}
                if not isinstance(opts, dict):
                    raise HTTPException(422, "set must be a mapping of options")
                argv = ["run", name, str(path)]
                for k, v in opts.items():
                    k = str(k).strip()
                    if not k or "=" in k:
                        raise HTTPException(422, f"bad option name {k!r}")
                    argv += ["--set", f"{k}={v}"]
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
