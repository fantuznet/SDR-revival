"""Field tests: what was tried on real radios, and what still has to be (docs/field-tests.md).

Much of this project was written without the radio at hand. fieldtests.yaml beside this
file lists what a real radio has to show, one test for each GitHub issue, and which
points were proven, when and with what. The "Field tests" panel of the Guide page shows
the list, and takes the results of this box:

    GET    /api/fieldtests               the list, and the results of this box
    POST   /api/fieldtests/result        note one: {check, result, date, radios, note}
    DELETE /api/fieldtests/result/{id}   take one back
    GET    /api/fieldtests/report?test=  a test's results as text for its issue

Results are kept in /var/lib/sdrbox/fieldtests.json. They name kinds of radio, never the
name or the serial number of one. Nothing is sent anywhere: whoever wants to report a
result copies the text into the issue. Simulated radios prove nothing, so a simulated box
takes no results.

The box never asks GitHub. `scripts/ci/field_tests.py compare` compares the list with the
issues, once a week and before a release.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, fields
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from . import __version__, fileio, userdata
from .extensions import Extension

FILE = Path(__file__).with_name("fieldtests.yaml")
KEPT = "fieldtests.json"
ISSUES = "https://github.com/fantuznet/sdr-revival/issues/"
RADIOS = ("rtlsdr", "airspy", "airspyhf", "hackrf", "bladerf", "sdrplay")
RESULTS = {"pass": "passed", "partly": "works partly", "fail": "failed"}
STATES = {"pass": "done", "partly": "partly", "fail": "failed"}
MAX_RESULTS = 500
MAX_NOTE = 300
MAX_FILE_BYTES = 512 * 1024
_ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


class ListError(ValueError):
    """The list of tests is not as it should be."""


class ResultError(ValueError):
    """A result that cannot be kept, in words for the user."""


# -- the list -----------------------------------------------------------------------


@dataclass(frozen=True)
class Check:
    id: str  # "bias-tee.hackrf"
    text: str
    line: str = ""  # how its line begins in the issue
    radios: tuple[str, ...] = ()  # any of them; () = no radio needed
    proven: dict[str, str] | None = None  # {date, with, said}


@dataclass(frozen=True)
class Test:
    id: str
    issue: int
    area: str
    title: str
    checks: tuple[Check, ...]
    radios: tuple[str, ...] = ()
    needs: str = ""
    note: str = ""
    page: str = ""
    panel: str = ""
    doc: str = ""
    other: tuple[str, ...] = ()  # lines of the issue that nobody can try on a radio


@dataclass(frozen=True)
class Catalog:
    checked: str  # the day the list was last compared with the issues
    areas: dict[str, str]
    left_out: dict[int, str]
    tests: tuple[Test, ...]

    def test(self, tid: str) -> Test | None:
        return next((t for t in self.tests if t.id == tid), None)

    @property
    def checks(self) -> dict[str, Check]:
        return {c.id: c for t in self.tests for c in t.checks}


def _need(ok: Any, where: str, what: str) -> None:
    if not ok:
        raise ListError(f"{where}: {what}")


def _keys(raw: Any, allowed: Iterable[str], where: str) -> dict:
    _need(isinstance(raw, dict), where, "must be a table")
    extra = sorted(set(raw) - set(allowed))
    _need(not extra, where, f"unknown key {', '.join(map(str, extra))}")
    return raw


def _radios(raw: Any, where: str) -> tuple[str, ...]:
    _need(isinstance(raw, list) and set(raw) <= set(RADIOS), where, f"with: any of {RADIOS}")
    return tuple(r for r in RADIOS if r in raw)


def _day(raw: Any, where: str) -> str:
    _need(type(raw) is date, where, "needs a date such as 2026-12-26")
    return raw.isoformat()


def _check(raw: Any, tid: str, radios: tuple[str, ...]) -> Check:
    where = f"{tid}.{raw.get('id') if isinstance(raw, dict) else '?'}"
    _keys(raw, ("id", "line", "text", "with", "proven"), where)
    _need(isinstance(raw.get("id"), str) and _ID.fullmatch(raw["id"]), where, "bad id")
    _need(isinstance(raw.get("text"), str) and raw["text"], where, "needs a text")
    mine = _radios(raw["with"], where) if "with" in raw else radios
    proven = None
    if "proven" in raw:
        p = _keys(raw["proven"], ("date", "with", "said"), f"{where}.proven")
        _need(p.get("with") and p.get("said"), where, "proven needs date, with and said")
        proven = {
            "date": _day(p.get("date"), where),
            "with": str(p["with"]),
            "said": str(p["said"]),
        }
    return Check(where, raw["text"], str(raw.get("line", "")), mine, proven)


def _test(raw: Any, areas: dict[str, str]) -> Test:
    tid = str(raw.get("id") if isinstance(raw, dict) else "?")
    known = {f.name for f in fields(Test)} - {"radios"} | {"with"}
    _keys(raw, known, tid)
    _need(_ID.fullmatch(tid), tid, "bad id")
    _need(type(raw.get("issue")) is int, tid, "needs the number of its issue")
    _need(raw.get("area") in areas, tid, "unknown area")
    _need(raw.get("title") and raw.get("checks"), tid, "needs a title and checks")
    radios = _radios(raw.get("with"), tid)
    checks = tuple(_check(c, tid, radios) for c in raw["checks"])
    texts = {k: str(raw.get(k, "")) for k in ("title", "needs", "note", "page", "panel", "doc")}
    other = tuple(str(o) for o in raw.get("other", ()))
    return Test(tid, raw["issue"], raw["area"], checks=checks, radios=radios, other=other, **texts)


def parse(raw: Any) -> Catalog:
    _keys(raw, ("checked", "areas", "left_out", "tests"), "the list")
    tests = tuple(_test(t, raw["areas"]) for t in raw["tests"])
    left_out = {int(k): str(v) for k, v in raw.get("left_out", {}).items()}
    for what, all_of_them in (
        ("test", [t.id for t in tests]),
        ("issue", [*(t.issue for t in tests), *left_out]),
        ("check", [c.id for t in tests for c in t.checks]),
    ):
        twice = sorted({str(x) for x in all_of_them if all_of_them.count(x) > 1})
        _need(not twice, what, f"twice in the list: {', '.join(twice)}")
    return Catalog(_day(raw.get("checked"), "checked"), dict(raw["areas"]), left_out, tests)


@lru_cache(maxsize=1)
def catalog() -> Catalog:
    return parse(yaml.safe_load(FILE.read_text(encoding="utf-8")))


# -- the results of this box -------------------------------------------------------------


def _row(raw: dict) -> dict:
    """One result as it was kept. Raises when it is not one."""
    row = {
        "id": int(raw["id"]),
        "check": str(raw["check"]),
        "text": str(raw["text"]),
        "date": date.fromisoformat(raw["date"]).isoformat(),
        "time": float(raw["time"]),
        "result": str(raw["result"]),
        "radios": [str(r) for r in raw["radios"]],
        "version": str(raw["version"]),
        "note": str(raw["note"]),
    }
    if row["result"] not in RESULTS:
        raise ValueError(f"unknown result {row['result']!r}")
    return row


class Results:
    """The results of this box, in one file. A file that cannot be read is never written
    over: it holds work that nobody wants to do twice."""

    def __init__(self, path: Path | None, clock: Callable[[], float] = time.time):
        self.path = path  # None: a simulated box, which keeps nothing
        self.clock = clock
        self._lock = threading.Lock()
        self._stamp: tuple[int, int] | None = None
        self._rows: list[dict] = []

    def all(self) -> list[dict]:
        with self._lock:
            return list(self._load())

    def _load(self) -> list[dict]:
        if self.path is None:
            return []
        try:
            st = self.path.stat()
            if (st.st_mtime_ns, st.st_size) != self._stamp:
                if st.st_size > MAX_FILE_BYTES:
                    raise ValueError(f"larger than {MAX_FILE_BYTES // 1024} kB")
                raw = fileio.read_json(self.path, maximum=MAX_FILE_BYTES)
                self._rows = [_row(r) for r in raw["results"]]
                self._stamp = (st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            self._rows, self._stamp = [], None
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            self._stamp = None
            raise ResultError(
                f"{self.path} cannot be read ({exc!r}). It stays as it is, and no new results are "
                "taken until it is repaired or moved away."
            ) from None
        return self._rows

    def _write(self, rows: list[dict]) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            text = json.dumps({"version": 1, "results": rows}, indent=1, ensure_ascii=False)
            tmp.write_text(text + "\n", encoding="utf-8")
            fileio.replace(tmp, self.path)
        except OSError as exc:
            raise ResultError(f"cannot write {self.path}: {exc.strerror or exc}") from None
        self._stamp = None

    def _writable(self) -> None:
        if self.path is None:
            raise ResultError("The radios of this box are simulated: they prove nothing.")

    def add(self, data: Any, tests: Catalog) -> dict:
        self._writable()
        row = self._clean(data, tests)
        with self._lock:
            rows = self._load()
            if len(rows) >= MAX_RESULTS:
                raise ResultError(f"{MAX_RESULTS} results are kept. Take back some old ones first.")
            row["id"] = max((r["id"] for r in rows), default=0) + 1
            self._write([*rows, row])
        return row

    def drop(self, rid: int) -> bool:
        self._writable()
        with self._lock:
            rows = self._load()
            left = [r for r in rows if r["id"] != rid]
            if len(left) == len(rows):
                return False
            self._write(left)
        return True

    def _clean(self, data: Any, tests: Catalog) -> dict:
        if not isinstance(data, dict):
            raise ResultError("send {check, result, date, radios, note}")
        check = tests.checks.get(str(data.get("check")))
        if check is None:
            raise ResultError("There is no such check.")
        if data.get("result") not in RESULTS:
            raise ResultError(f"The result is one of: {', '.join(RESULTS)}.")
        now = self.clock()
        try:
            day = date.fromisoformat(str(data.get("date")))
        except ValueError:
            raise ResultError("On which day? Send a date such as 2026-12-26.") from None
        # A day of room: the browser may be further east than the box.
        if day > date.fromtimestamp(now) + timedelta(days=1):
            raise ResultError("This day is still to come.")
        radios = data.get("radios") or []
        if not isinstance(radios, list) or not all(r in RADIOS for r in radios):
            raise ResultError(f"Radios are any of: {', '.join(RADIOS)}.")
        if check.radios and not set(radios) & set(check.radios):
            raise ResultError(f"With which radio? This check takes {labels(check.radios, 'or')}.")
        note = data.get("note") or ""
        if not isinstance(note, str):
            raise ResultError("The note is text.")
        note = " ".join("".join(c if c.isprintable() else " " for c in note).split())
        if len(note) > MAX_NOTE:
            raise ResultError(f"The note is longer than {MAX_NOTE} characters.")
        return {
            "id": 0,
            "check": check.id,
            "text": check.text,  # what was asked at the time, if the list changes later
            "date": day.isoformat(),
            "time": now,
            "result": data["result"],
            "radios": [r for r in RADIOS if r in radios],
            "version": __version__,
            "note": note,
        }


# -- both together --------------------------------------------------------------------------


def labels(radios: Iterable[str], word: str = "and") -> str:
    from .capabilities import CAPS  # here: scripts/ci reads the list without the rest

    names = [CAPS[r].label if r in CAPS else r for r in radios]
    return f"{', '.join(names[:-1])} {word} {names[-1]}" if len(names) > 1 else "".join(names)


def by_check(rows: Iterable[dict]) -> dict[str, list[dict]]:
    """{check: its results, newest first}."""
    out: dict[str, list[dict]] = {}
    for r in sorted(rows, key=lambda r: (r["date"], r["id"]), reverse=True):
        out.setdefault(r["check"], []).append(r)
    return out


def state(check: Check, mine: list[dict]) -> str:
    """What this box found last counts more than what was proven elsewhere."""
    if mine:
        return STATES[mine[0]["result"]]
    return "done" if check.proven else "open"


def view(tests: Catalog, rows: list[dict], here: set[str]) -> dict:
    found = by_check(rows)
    out = []
    for t in tests.tests:
        checks = [
            {
                "id": c.id,
                "text": c.text,
                "with": c.radios,
                "proven": c.proven,
                "state": state(c, found.get(c.id, [])),
                "results": [
                    {k: v for k, v in r.items() if k not in ("check", "text", "time")}
                    for r in found.get(c.id, [])
                ],
            }
            for c in t.checks
        ]
        out.append(
            {
                "id": t.id,
                "issue": t.issue,
                "url": f"{ISSUES}{t.issue}",
                "area": t.area,
                "title": t.title,
                "needs": t.needs,
                "note": t.note,
                "with": labels(t.radios, "or"),
                "page": t.page,
                "panel": t.panel,
                "doc": t.doc,
                "possible": not t.radios or bool(here & set(t.radios)),
                "done": sum(c["state"] == "done" for c in checks),
                "checks": checks,
            }
        )
    every = [c for t in out for c in t["checks"]]
    known = tests.checks
    return {
        "checked": tests.checked,
        "areas": [{"id": k, "title": v} for k, v in tests.areas.items()],
        "radios": [{"id": r, "label": labels([r]), "here": r in here} for r in RADIOS],
        "tests": out,
        "counts": {
            "checks": len(every),
            "done": sum(c["state"] == "done" for c in every),
            "proven": sum(c["proven"] is not None for c in every),
            "here": sum(bool(c["results"]) for c in every),
            "trouble": sum(c["state"] in ("partly", "failed") for c in every),
        },
        # Results of checks that a newer list does not have any more.
        "old": [r for r in rows if r["check"] not in known],
    }


def report(test: Test, rows: Iterable[dict]) -> str:
    """The results of one test as Markdown, for its issue. "" when there are none."""
    found = by_check(rows)
    lines = []
    for c in test.checks:
        for r in found.get(c.id, []):
            radios = f", {labels(r['radios'])}" if r["radios"] else ""
            note = f" Note: {r['note']}" if r["note"] else ""
            lines.append(
                f"- **{RESULTS[r['result']]}** on {r['date']}{radios}, sdrbox {r['version']}: "
                f"{r['text']}{note}"
            )
    return "\n".join([f"Field test: {test.title}", "", *lines, ""]) if lines else ""


# -- the panel ---------------------------------------------------------------------------------


def make_extension(args, config, manager):
    settings = getattr(manager, "settings", None)

    class FieldTests(Extension):
        name = "fieldtests"
        script = "fieldtests.js"
        page = "guide"

        def attach(self, m: Any) -> None:
            self.manager = m
            real = settings is not None and not settings.demo
            self.results = Results(userdata.default_file(KEPT) if real else None)

        def view(self) -> dict:
            resolved = dict(getattr(self.manager, "resolved", {})).values()
            here = {r.spec.match.get("driver") for r in resolved if r.device is not None}
            rows, error = [], ""
            try:
                rows = self.results.all()
            except ResultError as exc:
                error = str(exc)
            return {
                "simulated": self.results.path is None,
                "version": __version__,
                "error": error,
                **view(catalog(), rows, here),
            }

        def routes(self, app: Any) -> None:
            from fastapi import Body, HTTPException

            @app.get("/api/fieldtests")
            def fieldtests():
                return self.view()

            @app.post("/api/fieldtests/result")
            def result(data: dict = Body(...)):  # noqa: B008
                try:
                    self.results.add(data, catalog())
                except ResultError as exc:
                    raise HTTPException(
                        409 if self.results.path is None else 422, str(exc)
                    ) from None
                return self.view()

            @app.delete("/api/fieldtests/result/{rid}")
            def drop(rid: int):
                try:
                    if not self.results.drop(rid):
                        raise HTTPException(404, "This result is gone already.")
                except ResultError as exc:
                    raise HTTPException(409, str(exc)) from None
                return self.view()

            @app.get("/api/fieldtests/report")
            def text(test: str):
                found = catalog().test(test)
                if found is None:
                    raise HTTPException(404, "There is no such test.")
                try:
                    return {"text": report(found, self.results.all())}
                except ResultError as exc:
                    raise HTTPException(409, str(exc)) from None

    return FieldTests()


# -- the command -----------------------------------------------------------------------------------


def _file(given: str | None) -> Path:
    """The file of the dashboard's user, also for somebody who may not write it."""
    kept = userdata.STATE / KEPT
    return Path(given) if given else kept if kept.exists() else userdata.default_file(KEPT)


_MARKS = {"done": "x", "open": " ", "partly": "~", "failed": "!"}


def cmd_fieldtests(args, out) -> int:
    tests = catalog()
    try:
        rows = Results(_file(args.file)).all()
    except (ResultError, OSError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    if args.action == "list":
        got = view(tests, rows, set())
        if args.json:
            out.write(json.dumps(got) + "\n")
            return 0
        n = got["counts"]
        out.write(f"{n['done']} of {n['checks']} checks done, {n['here']} noted on this box\n")
        for area in got["areas"]:
            out.write(f"\n{area['title']}\n")
            for t in (t for t in got["tests"] if t["area"] == area["id"]):
                done = f"{t['done']} of {len(t['checks'])}"
                out.write(f"  {t['id']:<20}{done:<10}{t['title']} (issue {t['issue']})\n")
        return 0
    test = tests.test(args.test or "")
    if test is None:
        out.write(f"error: {args.action} needs the name of a test: sdrbox fieldtests list\n")
        return 2
    if args.action == "report":
        text = report(test, rows)
        out.write(text or "No results on this box yet (dashboard: Guide, Field tests).\n")
        return 0 if text else 1
    found = by_check(rows)
    out.write(f"{test.title}\n{ISSUES}{test.issue}\n\n")
    if test.radios:
        out.write(f"Radio: {labels(test.radios, 'or')}\n")
    if test.needs:
        out.write(f"It takes: {test.needs}\n")
    for c in test.checks:
        mine = found.get(c.id, [])
        out.write(f"[{_MARKS[state(c, mine)]}] {c.text}\n")
        for r in mine:
            with_ = f" with {labels(r['radios'])}" if r["radios"] else ""
            out.write(
                f"    {RESULTS[r['result']]} here on {r['date']}{with_}. {r['note']}".rstrip()
            )
            out.write("\n")
        if c.proven:
            p = c.proven
            out.write(f"    proven on {p['date']} with {p['with']}: {p['said']}\n")
    return 0


def add_commands(sub) -> None:
    p = sub.add_parser(
        "fieldtests", help="what was tried on real radios, and what still has to be (read-only)"
    )
    p.add_argument(
        "action",
        choices=("list", "show", "report"),
        help="list every test, show the checks of one, or report: this box's results as text "
        "for the test's GitHub issue",
    )
    p.add_argument("test", nargs="?", help="with show and report: the test, such as bias-tee")
    p.add_argument("--json", action="store_true", help="with list: everything, as JSON")
    p.add_argument("--file", help=f"the results (default: {KEPT} in the box's own folder)")
    p.set_defaults(func=cmd_fieldtests)
