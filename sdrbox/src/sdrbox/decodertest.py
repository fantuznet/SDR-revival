"""Run every digital reader on one recording, keep the result, and see what got worse.

Much of this project was written without the radio at hand. The decoder test is
the check for the readers: it takes one SigMF recording and runs the system
identifier (trunk-id) and the DMR, TETRA and TETRAPOL readers on it, one after
the other, and shows what each found. Save the result as the expected one, and a
later run says whether a reader now finds less than it did, so a change that made
a reader worse is caught before it ships.

It runs on recordings you already have (the recorder, the workbench, a scheduled
run, or the test mode of the clear-calls panel). Making a recording outside the
amateur bands needs the test mode or the permanent switch, as recording calls
does; the test itself only reads one. TETRAPOL had no recording check on the
dashboard before this.

Receive only, and the saved result keeps counts and shares, never network names,
frequencies or who was on the air, so it is safe to keep and to compare.

    GET  /api/decodertest                 the recordings, and which have an expected result
    POST /api/decodertest/run             {"path": "recordings/x.sigmf-meta"}
    POST /api/decodertest/save            the same, and keep the result as expected
    POST /api/decodertest/demo            run the readers on their made-up scenes
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any

from . import boxconf
from .extensions import Extension
from .invent import PanelError, Slot, input_listing, sdrdsp_json

NAME = "decodertest"
SUFFIX = ".sigmf-meta"
TESTS_DIR = "decoder-tests"  # under the data folder; baselines live here
RUN_TIMEOUT_S = 300.0
WORSE_SHARE = 0.05  # a read share that drops by more than this counts as worse
MAX_BASELINE_BYTES = 256 * 1024

# Each reader: the panel command to run it on a recording, and a name to show.
READERS = (
    ("trunk_id", ["run", "trunk-id"], "System identifier"),
    ("dmr", ["dmr-networks"], "DMR"),
    ("tetra", ["tetra-scan"], "TETRA"),
    ("tetrapol", ["tetrapol-scan"], "TETRAPOL"),
)
DEMOS = {
    "trunk_id": ["demo", "trunk-id"],
    "dmr": ["dmr-demo", "--networks"],
    "tetra": ["tetra-demo"],
    "tetrapol": ["tetrapol-demo"],
}


def _shares(items, *keys) -> float | None:
    """The lowest read share over the carriers/channels of a result, as a percentage of 1."""
    found = []
    for it in items or ():
        for key in keys:
            v = it.get(key)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                found.append(float(v))
                break
    return round(min(found), 3) if found else None


def summarise(reader: str, result: dict) -> dict:
    """The few numbers a reader's result is judged by. Counts and shares only."""
    if reader == "trunk_id":
        inner = result.get("result", result)
        return {"system": inner.get("system"), "confidence": inner.get("confidence")}
    if reader == "dmr":
        chans = result.get("channels", [])
        return {
            "decoded": result.get("dmr_channels", len(chans)),
            "networks": len(result.get("networks", [])),
            "read_share": _shares(chans, "read_share", "readable_share"),
        }
    if reader == "tetra":
        carriers = result.get("carriers", [])
        return {
            "decoded": result.get("tetra_carriers", 0),
            "networks": len(result.get("networks", [])),
            "read_share": _shares(carriers, "read_share"),
            "modulation": _shares(carriers, "modulation_quality"),
        }
    carriers = result.get("carriers", [])
    reads = [
        c["frames_read"] / c["frames"]
        for c in carriers
        if isinstance(c.get("frames"), int) and c["frames"] > 0
    ]
    return {
        "decoded": result.get("tetrapol_carriers", 0),
        "networks": len(result.get("networks", [])),
        "read_share": round(min(reads), 3) if reads else None,
    }


def _worse(reader: str, was: dict, now: dict) -> list[str]:
    """What the new run does less well than the expected one."""
    out = []
    if reader == "trunk_id":
        if was.get("system") and now.get("system") != was.get("system"):
            out.append(f"names it {now.get('system') or 'nothing'}, was {was['system']}")
        return out
    for key, word in (("decoded", "decoded"), ("networks", "networks")):
        a, b = was.get(key), now.get(key)
        if isinstance(a, int) and isinstance(b, int) and b < a:
            out.append(f"{b} {word}, was {a}")
    a, b = was.get("read_share"), now.get("read_share")
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and b < a - WORSE_SHARE:
        out.append(f"read share {b:.0%}, was {a:.0%}")
    return out


def compare(expected: dict, now: dict) -> dict:
    """Reader by reader: what got worse against the expected result."""
    was = expected.get("readers", {})
    rows = {}
    regressed = False
    for reader, summary in now.get("readers", {}).items():
        base = was.get(reader)
        if not base or "error" in base:
            # No usable baseline for this reader (missing, or it errored when saved):
            # there is nothing to compare against, so it is left unchecked.
            rows[reader] = {"checked": False}
            continue
        if "error" in summary:
            # It read this recording when the result was saved and now crashes: a
            # regression, not an "unchecked" reader.
            rows[reader] = {"checked": True, "worse": ["could not run, but did when saved"]}
            regressed = True
            continue
        worse = _worse(reader, base, summary)
        regressed = regressed or bool(worse)
        rows[reader] = {"checked": True, "worse": worse}
    return {"against": expected.get("when"), "regressed": regressed, "readers": rows}


class Tester:
    """Runs the readers on a recording and keeps the expected results."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.tests = self.root / TESTS_DIR
        self.slot = Slot()
        self._working = threading.Lock()
        self._cancelled = threading.Event()

    # -- baselines ----------------------------------------------------------------

    def _baseline_path(self, rel: str) -> Path:
        # A short hash of the full relative path keeps two recordings apart even when
        # sanitising collapses them to one name (a/b.sigmf-meta and a_b.sigmf-meta both
        # become a_b...), which would otherwise compare one against the other's baseline.
        safe = "".join(c if c.isalnum() or c in "-._" else "_" for c in rel)[:150]
        digest = hashlib.sha1(rel.encode("utf-8")).hexdigest()[:10]
        return self.tests / f"{safe}.{digest}.json"

    def expected(self, rel: str) -> dict | None:
        path = self._baseline_path(rel)
        try:
            if path.stat().st_size > MAX_BASELINE_BYTES:
                return None
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            return None
        # Reject a file that is not a baseline object, or one saved for another
        # recording: a bare list or number would crash compare() on .get().
        if not isinstance(data, dict) or data.get("recording") != rel:
            return None
        return data

    def save(self, rel: str, summary: dict) -> None:
        self.tests.mkdir(parents=True, exist_ok=True)
        tmp = self._baseline_path(rel).with_suffix(".json.tmp")
        tmp.write_text(json.dumps(summary, indent=1), "utf-8")
        tmp.replace(self._baseline_path(rel))

    def saved(self) -> set[str]:
        out = set()
        if self.tests.is_dir():
            for p in self.tests.glob("*.json"):
                try:
                    data = json.loads(p.read_text("utf-8"))
                except (OSError, ValueError):
                    continue
                rel = data.get("recording") if isinstance(data, dict) else None
                if rel:
                    out.add(rel)
        return out

    # -- running ------------------------------------------------------------------

    def _reader(self, argv_head: list[str], recording: str) -> dict:
        try:
            return {"result": sdrdsp_json([*argv_head, recording], RUN_TIMEOUT_S, slot=self.slot)}
        except PanelError as exc:
            return {"error": str(exc)[:300]}

    def run(self, rel: str) -> dict:
        """Run every reader on one recording in the data folder."""
        from .invent import inside

        full = str(inside(self.root, rel))  # refuses anything outside the folder or not a file
        if not self._working.acquire(blocking=False):
            raise PanelError("a decoder test is still running")
        self._cancelled.clear()
        try:
            readers = {}
            for reader, head, _label in READERS:
                if self._cancelled.is_set():  # cancel aborts the whole run, not one reader
                    raise PanelError("the decoder test was cancelled")
                got = self._reader(head, full)
                if "error" in got:
                    readers[reader] = {"error": got["error"]}
                else:
                    readers[reader] = summarise(reader, got["result"])
            out = {"recording": rel, "when": time.time(), "readers": readers}
            expected = self.expected(rel)
            if expected:
                out["comparison"] = compare(expected, out)
            return out
        finally:
            self._working.release()

    def run_demo(self) -> dict:
        """Run each reader on its own made-up scene. The demo result shapes differ by reader."""
        if not self._working.acquire(blocking=False):
            raise PanelError("a decoder test is still running")
        self._cancelled.clear()
        try:
            readers = {}
            for reader, argv in DEMOS.items():
                if self._cancelled.is_set():
                    raise PanelError("the decoder test was cancelled")
                try:
                    res = sdrdsp_json(argv, RUN_TIMEOUT_S, slot=self.slot)
                except PanelError as exc:
                    readers[reader] = {"error": str(exc)[:300]}
                    continue
                if reader == "trunk_id":  # `demo trunk-id` wraps its result under "result"
                    signals = (res.get("result") or res).get("signals") or {}
                    names = [v.get("system") for v in signals.values()]
                    readers[reader] = {
                        "system": ", ".join(filter(None, names))[:160],
                        "confidence": "demo",
                    }
                else:  # tetra-demo / tetrapol-demo nest the scan under "scan"; dmr-demo does not
                    readers[reader] = summarise(reader, res.get("scan", res))
            return {"recording": None, "when": time.time(), "readers": readers}
        finally:
            self._working.release()

    def cancel(self) -> None:
        self._cancelled.set()  # stop the reader loop, not just the reader now running
        self.slot.cancel()


class DecoderTest(Extension):
    name = NAME
    script = "decodertest.js"
    page = "decode"

    def __init__(self, manager: Any, config: Any):
        settings = getattr(manager, "settings", None)
        root = (Path(settings.data_dir) if settings else boxconf.data_dir()).resolve()
        self.manager = manager
        self.config = config
        self.tester = Tester(root)
        self.demo = bool(getattr(settings, "demo", False))

    def routes(self, app: Any) -> None:
        from fastapi import Body, HTTPException

        async def off_thread(fn, *a):
            return await asyncio.get_running_loop().run_in_executor(None, fn, *a)

        @app.get("/api/decodertest")
        def listing():
            found = input_listing(self.tester.root, suffixes=(SUFFIX,))
            return {
                "files": [item["path"] for item in found["files"]],
                "partial": found["partial"],
                "saved": sorted(self.tester.saved()),
                "readers": [{"id": r, "label": label} for r, _h, label in READERS],
            }

        async def _run(rel: str) -> dict:
            try:
                return await off_thread(self.tester.run, rel)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
            except PanelError as exc:
                raise HTTPException(409, str(exc)) from None
            except OSError as exc:  # a name longer than the disk takes, a folder closed to us
                raise HTTPException(422, f"cannot read this recording: {exc.strerror}") from None

        @app.post("/api/decodertest/run")
        async def run(body: dict = Body(default={})):  # noqa: B008
            return await _run(str(body.get("path") or ""))

        @app.post("/api/decodertest/save")
        async def save(body: dict = Body(default={})):  # noqa: B008
            out = await _run(str(body.get("path") or ""))
            await off_thread(self.tester.save, out["recording"], out)
            has_errors = any("error" in s for s in out["readers"].values())
            return {**out, "saved": True, "has_errors": has_errors}

        @app.post("/api/decodertest/demo")
        async def demo():
            try:
                return await off_thread(self.tester.run_demo)
            except PanelError as exc:
                raise HTTPException(409, str(exc)) from None

        @app.post("/api/decodertest/cancel")
        def cancel():
            self.tester.cancel()
            return {"cancelled": True}

    def stop(self) -> None:
        self.tester.cancel()


def make_extension(args, config, manager) -> DecoderTest:
    return DecoderTest(manager, config)


# -- CLI ------------------------------------------------------------------------------------


def add_commands(sub) -> None:
    p = sub.add_parser(NAME, help="run the DMR, TETRA and TETRAPOL readers on a recording")
    p.add_argument("--data", help="data folder (default SDR_DATA from /etc/sdr-box.conf)")
    nsub = p.add_subparsers(dest="decodertest_command", required=True)
    ls = nsub.add_parser("list", help="SigMF recordings in the data folder, and saved baselines")
    ls.set_defaults(func=cmd_list)
    run = nsub.add_parser(
        "run", help="run every reader on a recording and compare with the expected"
    )
    run.add_argument("recording", help="a .sigmf-meta path under the data folder")
    run.add_argument("--save", action="store_true", help="keep the result as the expected one")
    run.add_argument("--json", action="store_true")
    run.set_defaults(func=cmd_run)


def _tester(args) -> Tester:
    from . import storage

    return Tester(Path(args.data) if getattr(args, "data", None) else storage.data_dir())


def cmd_list(args, out) -> int:
    tester = _tester(args)
    found = input_listing(tester.root, suffixes=(SUFFIX,))
    saved = tester.saved()
    if not found["files"]:
        out.write(f"No SigMF recordings under {tester.root}.\n")
        return 1
    for item in found["files"]:
        mark = " [expected saved]" if item["path"] in saved else ""
        out.write(f"{item['path']}{mark}\n")
    return 0


def cmd_run(args, out) -> int:
    tester = _tester(args)
    try:
        result = tester.run(args.recording)
    except (ValueError, PanelError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    errored = [r for r, s in result["readers"].items() if "error" in s]
    if args.save:
        tester.save(result["recording"], result)
        if errored and not args.json:
            out.write(
                f"warning: saved as the expected result, but {', '.join(errored)} could not "
                "run on it, so that reader will not be checked against this baseline.\n"
            )
    if args.json:
        out.write(json.dumps(result) + "\n")
        return 0
    for reader, summary in result["readers"].items():
        if "error" in summary:
            out.write(f"{reader:<10} could not run: {summary['error']}\n")
        elif reader == "trunk_id":
            out.write(
                f"{reader:<10} {summary.get('system') or 'unclear'} ({summary.get('confidence')})\n"
            )
        else:
            share = summary.get("read_share")
            share = f", read {share:.0%}" if isinstance(share, (int, float)) else ""
            out.write(
                f"{reader:<10} {summary.get('decoded', 0)} decoded, {summary.get('networks', 0)} networks{share}\n"
            )
    comp = result.get("comparison")
    if comp and comp["regressed"]:
        out.write("worse than the expected result:\n")
        for reader, row in comp["readers"].items():
            for line in row.get("worse", []):
                out.write(f"  {reader}: {line}\n")
    elif comp:
        out.write("no reader got worse than the expected result.\n")
    return 0
