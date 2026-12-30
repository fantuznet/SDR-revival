"""The station report: a day or a week of this box on one page.

What each station heard and how that compares with the time before, who was heard for the
first time, how far the antennas reached, what broke and came back, satellite passes, and
the lowest and highest values of the sensors.

    report:                  # sends it through the targets in `alerts:`
      at: mon 07:30          # days and time as in `schedules:`; `07:30` alone is every day
      days: 7                # how far back; without it 1 every day and 7 on one day a week

The message log answers nearly all of it, up to the moment somebody asks. Troubles are not
in there: `Troubles` writes down when a health check began to fail and when it was well
again, and the times in which sdrbox did not run. That record is a small file that is
written when something changes, and every quarter of an hour, so that a power cut is known
to that much.

What is sent holds numbers, and the names of stations, radios and sensors. Call signs,
ships, aircraft and pagers are on the page only: a public ntfy topic can be read by anyone.
"""

from __future__ import annotations

import json
import logging
import math
import platform
import sqlite3
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import faults

log = logging.getLogger(__name__)

DAY = 86400.0
PERIODS = (1, 7, 30)  # the page offers these
MOST_DAYS = 31
KEEP_S = 70 * DAY  # of troubles: the longest period, and the one before it
MOST_TROUBLES = 500
AGAIN_S = 1800.0  # well for less than this: the same trouble, on and off
SAVE_S = 900.0
CLEAN_S = 300.0  # a restart is shorter
LATE_S = 12 * 3600.0  # a report that could not be made is sent up to so much later
CACHE_S = 600.0
WAIT_S = 6.0  # for a report that is being made; the page asks again
WORDS = {
    "adsb": "aircraft",
    "ais": "ships",
    "aprs": "APRS stations",
    "ism": "sensors",
    "pager": "pager addresses",
    "acars": "aircraft with messages",
    "ham": "amateur stations",
    "other": "other senders",
}
# By line of sight, with good conditions; farther than this is an error in the message.
FAR_KM = {"adsb": 700.0, "ais": 700.0, "aprs": 700.0}
BAD = ("WARN", "FAIL")


class ReportError(ValueError):
    pass


# -- when it is sent -----------------------------------------------------------------


@dataclass(frozen=True)
class Plan:
    rule: Any  # scheduler.CronRule
    days: int

    def last(self, now: float) -> float | None:
        """The latest time at or before now that the rule names."""
        today = datetime.fromtimestamp(now).date()
        past = [
            t
            for at in self.rule.occurrences(today - timedelta(days=8), today)
            if (t := at.timestamp()) <= now
        ]
        return max(past, default=None)


def parse(raw: Any) -> Plan | None:
    """The `report:` section, or None when it is absent or empty."""
    from .scheduler import CronRule, ScheduleError

    if not raw:
        return None
    if not isinstance(raw, dict):
        raise ReportError("report: must be a mapping with `at`, such as `at: mon 07:30`")
    if unknown := sorted(map(str, set(raw) - {"at", "days"})):
        raise ReportError(f"report: unknown key(s) {', '.join(unknown)}")
    at = raw.get("at")
    if type(at) is int and 0 <= at < 24 * 60:  # YAML reads 18:30 without quotes as a number
        at = f"{at // 60}:{at % 60:02d}"
    if not isinstance(at, str):
        raise ReportError("report.at: days and time, such as `mon 07:30` or `daily 20:00`")
    try:
        rule = CronRule.parse(at)
    except ScheduleError as exc:
        raise ReportError(f"report.at: {exc}") from None
    if rule.every or len(rule.times) != 1:
        raise ReportError("report.at: one time of day, such as `mon 07:30`")
    days = raw.get("days", 7 if len(rule.days) == 1 else 1)
    if type(days) is not int or not 1 <= days <= MOST_DAYS:
        raise ReportError(f"report.days: a whole number from 1 to {MOST_DAYS}")
    return Plan(rule, days)


# -- what broke ----------------------------------------------------------------------


class Troubles:
    """When a health check began to fail, when it was well again, and when nothing ran.

    `file` is a userdata.JsonFile. Times are the clock's; `steady` tells a computer that
    was off or asleep, or whose clock was set, from one that waited for the next check."""

    def __init__(
        self,
        file: Any,
        clock: Callable[[], float] = time.time,
        steady: Callable[[], float] = time.monotonic,
    ):
        self.file, self.clock, self.steady = file, clock, steady
        self._lock = threading.Lock()
        self._saved = -math.inf
        self._at: float | None = None  # `steady` at the last look
        got = read(file)
        self.list, self.off = got["list"], got["off"]
        self.began, self.seen, self.clean = got["began"], got["seen"], got["clean"]
        self.sent = got["sent"]

    def _gap(self, now: float) -> None:
        """Note the time that passed without a check, if it is long."""
        if self.seen is None:
            return
        steady = self.steady()
        waited = 0.0 if self._at is None else steady - self._at
        missing = now - self.seen - waited
        if missing > (CLEAN_S if self.clean else SAVE_S + CLEAN_S):
            self.off.append({"since": self.seen, "until": now})

    def look(self, results: list[dict]) -> None:
        with self._lock:
            now = self.clock()
            self._gap(now)
            changed = self._compare(results, now)
            self.seen, self._at, self.clean = now, self.steady(), False
            if self.began is None:
                self.began = now
            if changed or self.steady() - self._saved >= SAVE_S:
                self._save(now)

    def _compare(self, results: list[dict], now: float) -> bool:
        changed = False
        failing = {(r["device"], r["check"]): r for r in results if r["status"] in BAD}
        latest = {(t["device"], t["check"]): t for t in self.list}  # the newest wins
        for key, t in latest.items():
            if t["until"] is None and key not in failing:
                t["until"], changed = max(now, t["since"]), True
        for key, r in failing.items():
            detail = str(r["detail"])[:200]
            t = latest.get(key)
            if t is None or (t["until"] is not None and now - t["until"] > AGAIN_S):
                t = {"device": key[0], "check": key[1], "status": r["status"], "times": 1}
                self.list.append({**t, "since": now, "until": None, "detail": detail})
                changed = True
            elif t["until"] is not None:
                t["until"], t["detail"], changed = None, detail, True
                t["times"] += 1
            elif r["status"] == "FAIL" != t["status"]:
                t["status"], t["detail"], changed = "FAIL", detail, True
        return changed

    def _save(self, now: float) -> None:
        old = [t for t in self.list if (t["until"] or now) < now - KEEP_S]
        kept = [t for t in self.list if t not in old]
        if len(kept) > MOST_TROUBLES:
            gone, kept = kept[:-MOST_TROUBLES], kept[-MOST_TROUBLES:]
            self.began = max(self.began or 0, max(t["since"] for t in gone))
        self.list = kept
        self.off = [o for o in self.off if o["until"] >= now - KEEP_S][-MOST_TROUBLES:]
        self._saved = self.steady()  # also after a failure: not again at once
        try:
            self.file.update("record", self.record())
        except (OSError, ValueError) as exc:  # a full disk: the health panel says that itself
            log.warning("the record for the station report was not written: %s", exc)

    def record(self) -> dict:
        return {
            "list": self.list, "off": self.off, "began": self.began, "seen": self.seen,
            "clean": self.clean, "sent": self.sent,
        }  # fmt: skip

    def copy(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self.record()))

    def mark_sent(self, slot: float) -> None:
        with self._lock:
            self.sent = slot
            self._save(self.clock())

    def close(self) -> None:
        """sdrbox ends in good order: from now on it does not run."""
        with self._lock:
            if self.seen is not None:
                self.seen, self.clean = self.clock(), True
                self._save(self.seen)


def _time(v: Any) -> float | None:
    ok = isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)
    return float(v) if ok else None


def read(file: Any) -> dict:
    """The record in a file. What somebody changed in it by hand must not stop anything."""
    raw = file.load().get("record")
    raw = raw if isinstance(raw, dict) else {}

    def rows(name: str) -> list[dict]:
        got = raw.get(name)
        got = [r for r in got if isinstance(r, dict)] if isinstance(got, list) else []
        return [r for r in got if _time(r.get("since")) is not None][-MOST_TROUBLES:]

    return {
        "list": [
            {
                "device": str(t.get("device")),
                "check": str(t.get("check")),
                "status": "FAIL" if t.get("status") == "FAIL" else "WARN",
                "times": t["times"] if type(t.get("times")) is int else 1,
                "since": float(t["since"]),
                "until": _time(t.get("until")),
                "detail": str(t.get("detail") or "")[:200],
            }
            for t in rows("list")
        ],
        "off": [
            {"since": float(o["since"]), "until": u}
            for o in rows("off")
            if (u := _time(o.get("until"))) is not None
        ],
        "began": _time(raw.get("began")),
        "seen": _time(raw.get("seen")),
        "sent": _time(raw.get("sent")),
        "clean": raw.get("clean") is True,
    }


def _inside(row: dict, since: float, until: float) -> float:
    """Seconds of a trouble that lie in the period."""
    end = until if row["until"] is None else row["until"]
    return max(0.0, min(end, until) - max(row["since"], since))


def troubles(record: dict, since: float, until: float) -> dict:
    """What failed in a period, each check once; the longest first, failures before warnings."""
    found: dict[tuple[str, str], dict] = {}
    for t in record["list"]:
        end = until if t["until"] is None else t["until"]
        if t["since"] >= until or end < since:
            continue
        key = (t["device"], t["check"])
        row = found.setdefault(
            key, {"device": key[0], "check": key[1], "status": "WARN", "times": 0, "seconds": 0.0}
        )
        row["times"] += t["times"]
        row["seconds"] += _inside(t, since, until)
        row["now"] = t["until"] is None or t["until"] >= until
        row["last"], row["detail"] = t["since"], t["detail"]
        if t["status"] == "FAIL":
            row["status"] = "FAIL"
    rows = sorted(found.values(), key=lambda r: (r["status"] != "FAIL", -r["seconds"]))
    off = [o for o in record["off"] if o["since"] < until and o["until"] > since]
    return {
        "known_since": record["began"],
        "list": rows,
        "off": off[-20:],
        "off_times": len(off),
        "off_seconds": sum(_inside(o, since, until) for o in off),
    }


# -- the report ----------------------------------------------------------------------


def _stations(now: list[dict], before: list[dict] | None) -> list[dict]:
    out: dict[str, dict] = {}
    for r in now:
        s = out.setdefault(
            r["station"], {"station": r["station"], "n": 0, "before": 0, "kinds": []}
        )
        s["n"] += r["n"]
        s["hours"] = max(s.get("hours", 0), r["hours"])
        s["last"] = max(s.get("last", 0), r["last"])
        s["kinds"].append({k: r[k] for k in ("kind", "n", "senders")})
    for r in before or []:
        s = out.setdefault(
            r["station"],
            {"station": r["station"], "n": 0, "before": 0, "kinds": [], "hours": 0, "last": None},
        )
        s["before"] += r["n"]
    if before is None:
        for s in out.values():
            s["before"] = None
    return sorted(out.values(), key=lambda s: -s["n"])


def _sensors(store: Any, names: dict, since: float, until: float) -> list[dict]:
    """Day by day, so that a month of a busy band is never in memory at once."""
    from .sensors import pick, summarize

    every: dict[str, dict] = {}
    start = since
    while start < until:
        end = min(until, start + DAY)
        rows = sorted(store.rows("ism", start, until=end, newest=True), key=lambda r: r[0])
        for s in summarize(rows, start, end, names):
            s["metrics"] = {
                k: {i: m[i] for i in ("label", "unit", "min", "max")}
                for k, m in s["metrics"].items()
                if k not in ("rssi", "snr")
            }
            if (old := every.get(s["key"])) is not None:
                s["readings"] += old["readings"]
                s["battery"] = s["battery"] or old["battery"]
                for k, m in old["metrics"].items():
                    new = s["metrics"].setdefault(k, m)
                    new["min"], new["max"] = min(new["min"], m["min"]), max(new["max"], m["max"])
            every[s["key"]] = s
        start = end
    shown, _ = pick(sorted(every.values(), key=lambda s: (not s["name"], -s["last"])))
    keys = ("key", "name", "model", "readings", "last", "battery", "metrics")
    return [{k: s[k] for k in keys} for s in shown if s["metrics"]][:50]


def _passes(notes: list[dict], since: float, until: float) -> dict:
    from . import satpictures as sat

    out: dict[str, Any] = {"done": 0, "empty": 0, "failed": 0, "waiting": 0, "list": []}
    for n in notes:
        try:
            at = datetime.fromisoformat(str(n.get("time"))).timestamp()
        except (ValueError, OverflowError):
            continue
        if not since <= at < until:
            continue
        state = n.get("state")
        done = {sat.DONE: "done", sat.EMPTY: "empty", sat.FAILED: "failed"}.get(state, "waiting")
        out[done] += 1
        if len(out["list"]) < 12:
            out["list"].append(
                {"time": at, "satellite": n.get("satellite"), "result": done, "id": n.get("id")}
            )
    return out


def build(
    store: Any,
    record: dict,
    since: float,
    until: float,
    here: tuple[float, float] | None = None,
    names: dict | None = None,
    passes: list[dict] | None = None,
) -> dict:
    """Everything the page, the command and the message say."""
    out: dict[str, Any] = {
        "since": since,
        "until": until,
        "made": time.time(),
        "place": here is not None,
        "stations": None,
        "kinds": [],
        "sensors": [],
        "passes": _passes(passes or [], since, until),
        "troubles": troubles(record, since, until),
    }
    if store is None:
        return out
    first = store.beginning()
    out["log_since"] = first
    earlier = since - (until - since)
    # The time before counts only when the log had begun by then.
    before = store.counts(earlier, since) if first is not None and first <= earlier else None
    now = store.counts(since, until)
    out["stations"] = _stations(now, before)
    for kind in WORDS:
        if not any(r["kind"] == kind for r in now):
            continue
        row = {"kind": kind, "words": WORDS[kind], **store.senders(kind, since, until)}
        if first is None or first >= since - DAY / 2:  # everything would be new
            row["new"], row["names"] = None, []
        if here and kind in FAR_KM:
            row["farthest"] = store.farthest(kind, since, until, here, FAR_KM[kind])
        out["kinds"].append(row)
    out["sensors"] = _sensors(store, names or {}, since, until)
    return out


# -- in words ------------------------------------------------------------------------


def span(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 90:
        return f"{max(1, minutes)} min"
    hours = seconds / 3600
    return f"{hours:.0f} h" if hours < 48 else f"{hours / 24:.0f} days"


def change(n: int, before: int | None) -> str:
    """How a number compares with the one before, in words that mean something."""
    if before is None:
        return ""
    if not before:
        return "nothing before" if n else ""
    if not n:
        return f"nothing, {before:,} before"
    part = (n - before) / before
    if abs(part) < 0.1:
        return "as before"
    if part > 2:
        return f"{n / before:.0f} times as many as before"
    return f"{abs(part):.0%} {'more' if part > 0 else 'fewer'} than before"


def _when(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%a %d %b %H:%M")


def _values(sensor: dict) -> str:
    parts = []
    for m in sensor["metrics"].values():
        unit = m["unit"] if m["unit"] in ("", "°", "°C") else f" {m['unit']}"
        low, high = f"{m['min']:g}", f"{m['max']:g}"
        value = f"{low}{unit}" if low == high else f"{low} to {high}{unit}"
        parts.append(f"{m['label'].lower()} {value}")
    return ", ".join(parts)


def text(r: dict) -> str:
    """The report as it is sent. No name of anybody who was heard is in it."""
    out = [f"{_when(r['since'])} to {_when(r['until'])}"]
    t = r["troubles"]
    failed = [x for x in t["list"] if x["status"] == "FAIL"]
    if t["off_times"]:
        n = t["off_times"]
        times = "" if n == 1 else f" in all, {n} times"
        out.append(f"The box was not running for {span(t['off_seconds'])}{times}.")
    for x in failed[:8]:
        state = "still failing" if x["now"] else "well again"
        out.append(f"{x['device']} {x['check']}: failed for {span(x['seconds'])}, {state}.")
    if len(failed) > 8:
        out.append(f"{len(failed) - 8} more checks failed.")
    if not failed and not t["off_times"]:
        out.append("No failures.")
    if t["known_since"] is None or t["known_since"] > r["since"] + 3600:
        out.append("Troubles were not written down for the whole time.")
    if r["stations"] is None:
        out.append("The message log is off, so nothing is known about what was heard.")
    elif not r["stations"]:
        out.append("No station stored a message.")
    for s in (r["stations"] or [])[:12]:
        words = change(s["n"], s["before"])
        if s["n"]:
            many = "message" if s["n"] == 1 else "messages"
            out.append(f"{s['station']}: {s['n']:,} {many}{f', {words}' if words else ''}.")
        else:
            out.append(f"{s['station']}: {words}.")
    for k in r["kinds"]:
        new = f", {k['new']:,} of them new" if k["new"] else ""
        far = f", up to {k['farthest']['km']} km away" if k.get("farthest") else ""
        out.append(f"{k['words'][0].upper() + k['words'][1:]}: {k['heard']:,}{new}{far}.")
    p = r["passes"]
    if any(p[k] for k in ("done", "empty", "failed", "waiting")):
        parts = [f"{p['done']} decoded", f"{p['empty']} with nothing in them"]
        parts += [f"{p['failed']} failed"] if p["failed"] else []
        parts += [f"{p['waiting']} still waiting"] if p["waiting"] else []
        out.append(f"Satellite passes: {', '.join(parts)}.")
    for s in [s for s in r["sensors"] if s["name"]][:8]:
        out.append(f"{s['name']}: {_values(s)}.")
    return "\n".join(out)


def title(days: int, host: str | None = None) -> str:
    what = {1: "the last day", 7: "the last week"}.get(days, f"the last {days} days")
    return f"sdrbox {host or platform.node() or 'box'}: {what}"


# -- the extension -------------------------------------------------------------------


class Sender:
    """Makes the report at its time and sends it."""

    def __init__(self, plan: Plan, record: Troubles, make: Callable, outbox: Any, clock=time.time):
        self.plan, self.record, self.make = plan, record, make
        self.outbox, self.clock = outbox, clock

    def turn(self) -> bool:
        self.outbox.again()
        now = self.clock()
        slot = self.plan.last(now)
        if slot is None:
            return False
        sent = self.record.sent
        if sent is None or sent > now + DAY:  # new, or the clock was ahead once
            self.record.mark_sent(slot)
            return False
        if slot <= sent:
            return False
        self.record.mark_sent(slot)  # before it: a report that fails is not tried for ever
        if now - slot > LATE_S:
            return False
        report = self.make(slot - self.plan.days * DAY, slot)
        self.outbox.send(title(self.plan.days), text(report), "default")
        return True


def _notes(data: Path) -> list[dict]:
    from .satpictures import Decoder

    return Decoder(data).passes(500)


def make_extension(args, config, manager):
    from . import alerts
    from .extensions import Extension
    from .system import Cached
    from .userdata import JsonFile, default_file

    sections = getattr(config, "sections", None) or {}
    settings = getattr(manager, "settings", None)
    demo = bool(getattr(settings, "demo", False))
    plan = None if demo else parse(sections.get("report"))
    targets = alerts.parse(sections.get("alerts"))
    file = getattr(args, "report_state", None)
    # What simulated radios do is not written into the record of the box that runs them.
    record = Troubles(JsonFile(file if demo and not file else default_file("report.json", file)))
    names = JsonFile(default_file("sensors.json", getattr(args, "sensor_names", None)))
    data = Path(getattr(settings, "data_dir", None) or ".")
    stop = threading.Event()

    def make(since: float, until: float) -> dict:
        return build(
            getattr(manager, "message_store", None),
            record.copy(),
            since,
            until,
            getattr(settings, "location", None),
            names.load(),
            _notes(data),
        )

    def period(days: int) -> Callable[[], dict]:
        def run() -> dict:
            now = time.time()
            return make(now - days * DAY, now)

        return run

    pages = {d: Cached(period(d), CACHE_S, WAIT_S) for d in PERIODS}
    sender = None
    if plan and targets and targets.targets:
        sender = Sender(plan, record, make, alerts.Outbox(targets))

    def loop() -> None:
        while not stop.wait(60):
            with faults.guard(manager, "station report", "the report was not sent"):
                sender.turn()

    class Report(Extension):
        name = "report"
        script = "report.js"
        page = "home"

        def attach(self, manager: Any) -> None:
            manager.subscribe("health", record.look)
            checks = getattr(manager, "health_checks", None)
            if sender is not None and checks is not None:
                checks.append(sender.outbox.health)

        def start(self) -> None:
            if sender is not None:
                threading.Thread(target=loop, name="station report", daemon=True).start()

        def stop(self) -> None:
            stop.set()
            record.close()

        def routes(self, app: Any) -> None:
            from fastapi import HTTPException

            @app.get("/api/report")
            def get_report(days: int = 1):
                if days not in pages:
                    raise HTTPException(400, f"days: one of {', '.join(map(str, PERIODS))}")
                try:
                    report, error = pages[days].get()
                except TimeoutError:
                    return {"days": days, "pending": True}
                if error:
                    raise HTTPException(503, f"the report could not be made: {error}")
                sends = None
                if plan:
                    sends = {"at": plan.rule.text, "days": plan.days, "to": []}
                    sends["to"] = targets.targets if targets else []
                return {"days": days, "report": report, "sends": sends}

    return Report()


# -- command -------------------------------------------------------------------------


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--report-state",
        help="where the record of troubles for the station report is kept"
        " (default /var/lib/sdrbox/report.json)",
    )


def add_commands(sub) -> None:
    p = sub.add_parser("report", help="a day or a week of this box: heard, new, broken, sensors")
    p.add_argument("--days", type=int, default=1, help=f"how far back, up to {MOST_DAYS}")
    p.add_argument("--json", action="store_true", help="everything the page shows, as JSON")
    p.add_argument("--send", action="store_true", help="send it to the targets in `alerts:`")
    p.add_argument("--db", help="database file (default from stations file)")
    p.set_defaults(func=cmd_report)


def cmd_report(args, out=sys.stdout) -> int:
    from . import alerts, boxconf
    from . import config as cfg
    from .commands import location_of
    from .store import _open_for_cli
    from .userdata import JsonFile, box_file

    if not 1 <= args.days <= MOST_DAYS:
        out.write(f"error: --days takes 1 to {MOST_DAYS}\n")
        return 2
    try:
        sections = cfg.load(Path(args.config)).sections
        targets = alerts.parse(sections.get("alerts"))
    except (OSError, ValueError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    if args.send and not (targets and targets.targets):
        out.write("error: --send needs a target in `alerts:` (see docs/station-report.md)\n")
        return 2
    now = time.time()
    try:
        store = _open_for_cli(args)
        report = build(
            store,
            read(JsonFile(box_file("report.json"))),
            now - args.days * DAY,
            now,
            location_of(sections),
            JsonFile(box_file("sensors.json")).load(),
            _notes(boxconf.data_dir()),
        )
    except (OSError, sqlite3.Error) as exc:
        out.write(f"error: {exc}\n")
        return 1
    if args.json:
        out.write(json.dumps(report) + "\n")
    else:
        out.write(text(report) + "\n")
    if not args.send:
        return 0
    results = alerts.send(targets, title(args.days), text(report), "default")
    for target, result in results.items():
        out.write(f"{target}: {result}\n")
    return 0 if all(v == "ok" for v in results.values()) else 1
