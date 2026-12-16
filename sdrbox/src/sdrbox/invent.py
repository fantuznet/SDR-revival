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

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .sdrdsp_jobs import default_python, default_repo_dir

TIMEOUT_S = 120.0
# What `run` reads: recordings, and decoder logs and tables.
INPUT_SUFFIXES = (".sigmf-meta", ".jsonl", ".json", ".csv", ".log", ".txt")
MAX_FILES = 300
MAX_DEPTH = 4


class PanelError(RuntimeError):
    pass


def sdrdsp_json(args: list[str], timeout: float = TIMEOUT_S) -> dict:
    """Run `python3 -m sdrdsp.panel ARGS` and return its JSON; PanelError on failure."""
    env = {**os.environ}
    repo = str(default_repo_dir())
    env["PYTHONPATH"] = repo + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    try:
        proc = subprocess.run(
            [default_python(), "-m", "sdrdsp.panel", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=repo,
            env=env,
        )
    except FileNotFoundError:
        raise PanelError(f"{default_python()} not found (SDRBOX_SDRDSP_PYTHON)") from None
    except subprocess.TimeoutExpired:
        raise PanelError(f"sdrdsp took longer than {timeout:g} s") from None
    if proc.returncode != 0:
        # sdrdsp.panel says what went wrong as {"error": "..."}; anything
        # else (a crash) is reported by its last line.
        try:
            err = json.loads(proc.stdout).get("error")
        except (ValueError, AttributeError):
            err = None
        if err:
            raise PanelError(err)
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or ["no output"]
        if "No module named" in tail[0]:
            tail = [f"sdrdsp is not installed for {default_python()} ({tail[0]})"]
        raise PanelError(tail[0])
    try:
        return json.loads(proc.stdout)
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

        def __init__(self):
            self._catalogue: dict | None = None
            self._busy = threading.Lock()
            self._demos: dict[tuple[str, int], dict] = {}

        def catalogue(self) -> dict:
            if self._catalogue is None:
                try:
                    self._catalogue = {"available": True, **sdrdsp_json(["catalogue"])}
                except PanelError as exc:
                    return {"available": False, "why": str(exc), "inventions": []}
            return self._catalogue

        def names(self) -> set[str]:
            return {i["name"] for i in self.catalogue()["inventions"]}

        def analyse(self, args: list[str]) -> dict:
            # One at a time: some demos take a core for a second or two, and a
            # second click must not queue up more.
            if not self._busy.acquire(blocking=False):
                raise PanelError("another experiment is still running; try again in a moment")
            try:
                return sdrdsp_json(args)
            finally:
                self._busy.release()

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
                    raise HTTPException(
                        409 if "still running" in str(exc) else 422, str(exc)
                    ) from None

            @app.get("/api/invent")
            def catalogue():
                return {**self.catalogue(), "data_dir": str(data_dir)}

            @app.get("/api/invent/files")
            def files():
                return {"data_dir": str(data_dir), "files": list_inputs(data_dir)}

            @app.post("/api/invent/{name}/demo")
            async def demo(name: str, b: dict = Body(default={})):  # noqa: B008
                import asyncio

                known(name)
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

                known(name)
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
            return None

    return Invent()
