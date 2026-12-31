"""What the guided paths can see on this box (guide.py, guidepaths.py).

One function per step: `Found` says whether it is done, in words, and when. The
functions named no_... say why a step cannot be done here, or "".
They read what other features have kept and never open a radio, start a program
or ask the internet: the Guide page and its strip ask every few seconds.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from functools import cached_property
from typing import Any

from . import callprefixes, capabilities, regions

DAY_S = 86400.0
# Receptions the 3D map needs before its shape means something: an evening of
# aircraft gives several thousand.
MAP_RECEPTIONS = 1000
HISTORY_DAYS = 2  # of networks, before "over days" shows a change
CALLS_READ = 100  # so many of the newest clear calls are looked through
FOLLOW_DAYS = 3  # clock error results this far apart show a drift
AIRCRAFT_HZ = (1089e6, 1091e6)
DAB_HZ = (174e6, 240e6)
METEOR_HZ = (137e6, 138e6)
AMSAT_HZ = (435e6, 438e6)
NETWORK_HZ = (380e6, 470e6)
COMB_WORDS = {
    "no": "no sign of a reference clock",
    "likely": "perhaps lines of a reference clock. The panel says what helps.",
    "yes": "lines of a reference clock. The panel says what helps.",
}
KIND_WORDS = {
    "adsb": "aircraft",
    "ais": "ships",
    "aprs": "APRS",
    "pager": "pagers",
    "ism": "sensors",
    "acars": "ACARS",
    "other": "other signals",
}


@dataclass(frozen=True)
class Found:
    """What a check saw: is it done, in words, and when (seconds since 1970)."""

    done: bool
    said: str = ""
    time: float | None = None


class Box:
    """What the checks ask about this box. Made new for every look, so that one
    look reads each source once."""

    def __init__(self, manager: Any, now: float):
        self.manager, self.now = manager, now
        self.config = manager.config

    def ext(self, name: str) -> Any:
        """The extension, or None when this box does not have the feature."""
        return (getattr(self.manager, "extensions", None) or {}).get(name)

    @cached_property
    def radios(self) -> dict[str, Any]:
        """Connected radios of the stations file: name -> DeviceSpec."""
        return {n: r.spec for n, r in dict(self.manager.resolved).items() if r.device is not None}

    @cached_property
    def clocked(self) -> dict[str, Any]:
        """Connected radios with an input for a 10 MHz reference."""
        caps = capabilities.CAPS
        return {
            n: s
            for n, s in self.radios.items()
            if (c := caps.get(s.match.get("driver", ""))) and c.ext_clock
        }

    def reaching(self, span: tuple[float, float], among: dict[str, Any] | None = None) -> list[str]:
        """Radios that receive at least a part of `span` (Hz)."""
        out = []
        for name, s in (self.radios if among is None else among).items():
            bands = capabilities.ranges(
                s.match.get("driver", ""), s.options, s.upconverter, s.match
            )
            if any(lo <= span[1] and hi >= span[0] for lo, hi in bands):
                out.append(name)
        return out

    @property
    def store(self) -> Any:
        return getattr(self.manager, "message_store", None)

    def newest(self, kind: str) -> tuple | None:
        """(time, station, ...) of the newest message of a kind, received here."""
        rows = self.store.rows(kind, 0, limit=1, newest=True) if self.store else []
        return rows[0] if rows else None

    @cached_property
    def clock(self) -> dict:
        return self.ext("clock").view()

    @cached_property
    def drift(self) -> dict[str, dict]:
        from . import calibration

        entries = getattr(self.manager, "calibration_entries", None)
        return calibration.drift(entries()) if entries else {}

    @cached_property
    def networks(self) -> dict:
        view, _, _ = self.ext("netwatch").watch.heard(24)
        return view


def _names(names: list[str], most: int = 4) -> str:
    more = len(names) - most
    return ", ".join(names[:most]) + (f" and {more} more" if more > 0 else "")


def _some(n: int, one: str, many: str = "") -> str:
    return f"{n:,} {one if n == 1 else many or one + 's'}".replace(",", " ")


# -- what the box has already ---------------------------------------------------


def radios(b: Box) -> Found:
    if not b.radios:
        return Found(False, "No radio of the stations file is connected.")
    return Found(True, f"{_some(len(b.radios), 'radio')} connected: {_names(sorted(b.radios))}")


def place(b: Box) -> Found:
    from . import location
    from .commands import location_of

    if location_of(location.merged(b.config.sections)):
        return Found(True, "The box knows where it stands")
    return Found(False, "No position yet.")


def country(b: Box) -> Found:
    plan = regions.plan(b.config)
    if plan.country:
        name = callprefixes.NAMES.get(plan.country, plan.country)
        return Found(True, f"Frequencies of {name} ({plan.country})")
    return Found(False, "No country yet: the band plan of Europe and Africa counts.")


def decode(b: Box) -> Found:
    found = [(row[0], row[1], kind) for kind in KIND_WORDS if (row := b.newest(kind))]
    if not found:
        return Found(False, "Nothing decoded yet.")
    at, station, _ = max(found)
    heard = [KIND_WORDS[k] for _, _, k in sorted(found, reverse=True)]
    return Found(True, f"Heard so far: {_names(heard)}. Newest from {station}", at)


def lock(b: Box) -> Found:
    rows = [r for r in b.clock.get("bodnar") or [] if r.get("status")]
    for r in rows:
        if r["status"].get("locked"):
            return Found(True, f"{r['model']}: GPS and output locked", b.clock.get("gnss_checked"))
    if rows:
        what = (
            "no GPS lock" if not rows[0]["status"].get("sat_lock") else "the output is not locked"
        )
        return Found(False, f"{rows[0]['model']}: {what} yet")
    return Found(
        False,
        "No GPS clock found on USB. One without USB works as well: look at its lock light, "
        "then tick this step yourself.",
    )


def no_input(b: Box) -> str:
    if b.clocked:
        return ""
    return "No radio with a clock input is connected. HackRF One, Airspy R2 and bladeRF have one."


def cable(b: Box) -> Found:
    rows = b.clock.get("devices") or []
    used = [d["name"] for d in rows if d["state"] == "external"]
    seen = [d["name"] for d in rows if d["state"] == "present"]
    at = max(
        (d["reading"].get("checked") or 0 for d in rows if d["state"] in ("external", "present")),
        default=0,
    )
    if used or seen:
        said = [f"{_names(used)} on the external clock"] if used else []
        said += [f"{_names(seen)}: a signal at the input"] if seen else []
        return Found(True, ". ".join(said), at or None)
    if any(d["state"] == "lost" for d in rows):
        return Found(False, "A radio lost the signal at its clock input.")
    return Found(False, "No clock signal seen yet.")


def expected(b: Box) -> Found:
    names = [n for n, s in b.clocked.items() if s.clock == "external"]
    if names:
        return Found(True, f"clock: external for {_names(names)}")
    return Found(False, "Every radio is still set to its own crystal.")


def no_dab(b: Box) -> str:
    if why := no_input(b):
        return why
    if b.reaching(DAB_HZ, b.clocked):
        return ""
    return f"{_names(list(b.clocked))} cannot tune to DAB+ (174 to 240 MHz)."


def proof(b: Box) -> Found:
    rows = [(d["name"], d["proof"]) for d in b.clock.get("devices") or [] if d.get("proof")]
    rows = [(n, p) for n, p in rows if p.get("ppm") is not None]
    for name, p in rows:
        if p["verdict"] == "match":
            return Found(True, f"{name}: {p['ppm']:+.3f} ppm, follows the reference", p["time"])
    if rows:
        name, p = max(rows, key=lambda r: r[1].get("time") or 0)
        return Found(False, f"{name}: {p['ppm']:+.3f} ppm, {p['verdict_text']}")
    return Found(False, "Not measured yet.")


def _without_input(b: Box) -> list[str]:
    return [n for n in b.radios if n not in b.clocked]


def no_crystal(b: Box) -> str:
    if _without_input(b):
        return ""
    return "Every connected radio has a clock input." if b.radios else "No radio is connected."


def crystals(b: Box) -> Found:
    names = _without_input(b)
    known = [n for n in names if b.radios[n].ppm or n in b.drift]
    at = max((b.drift[n]["latest_time"] for n in known if n in b.drift), default=None)
    said = f"{len(known)} of {len(names)} measured"
    if known:
        ppm = [
            f"{n} {b.drift[n]['latest'] if n in b.drift else b.radios[n].ppm:+.1f}" for n in known
        ]
        said += f": {_names(ppm)} ppm"
    return Found(bool(names) and len(known) == len(names), said, at)


def followed(b: Box) -> Found:
    best = None
    for name, d in b.drift.items():
        times = [t for t, _ in d["history"]]
        span = (max(times) - min(times)) / DAY_S if times else 0
        if best is None or span > best[1]:
            best = (name, span, d)
    if best is None:
        return Found(False, "No measurement yet.")
    name, span, d = best
    said = f"{name}: {_some(d['count'], 'result')} over {_some(round(span), 'day')}"
    if d["per_day"] is not None:
        said += f", {d['per_day']:+.3f} ppm per day"
    return Found(span >= FOLLOW_DAYS, said, d["latest_time"])


def no_aircraft(b: Box) -> str:
    if b.reaching(AIRCRAFT_HZ):
        return ""
    return "No connected radio reaches 1090 MHz."


def aircraft(b: Box) -> Found:
    row = b.newest("adsb")
    if row is None:
        return Found(False, "No aircraft heard yet.")
    return Found(True, f"Aircraft heard by {row[1]}", row[0])


def survey(b: Box) -> Found:
    engine = b.ext("survey").engine
    run = engine.run
    if run and run["state"] == "listening":
        return Found(False, "A survey is listening now.")
    if last := engine.latest_coverage():
        name = f" “{last['name']}”" if last.get("name") else ""
        return Found(True, f"Survey{name} finished", last.get("finished"))
    return Found(False, "No finished survey from this place yet.")


def gain(b: Box) -> Found:
    radios = b.ext("gain").store.read()["radios"]
    at = [r["tuned_at"] for v in radios.values() for r in v["bands"].values() if r.get("tuned_at")]
    if not at:
        return Found(False, "No band tuned yet.")
    return Found(True, f"{_some(len(at), 'band')} tuned", max(at))


def _setups(b: Box) -> list[dict]:
    return b.manager.reception.history().setups()


def missed(b: Box) -> Found:
    runs = b.ext("adsbonline").runs
    if not runs:
        return Found(False, "Not compared with online data yet.")
    seen, share = runs[-1]["aircraft"], runs[-1]["total"]["share"]
    said = f"{seen['heard']} of {seen['all']} aircraft in sight heard"
    if share is not None:
        said += f", {100 * share:.0f} % of the time"
    return Found(True, said, runs[-1]["to"])


def reception(b: Box) -> Found:
    n = sum(s["receptions"] for s in _setups(b))
    return Found(n >= MAP_RECEPTIONS, f"{_some(n, 'reception')} on the map")


def disturbed(b: Box) -> Found:
    """The newest check-up that looked for the multiples of a reference clock."""
    checkup = b.ext("checkup")
    for row in reversed(checkup.results.all()):
        verdict = (row.get("comb") or {}).get("verdict")
        if verdict in COMB_WORDS and bool(row.get("simulated")) == checkup.demo:
            where = f"{row.get('device')} at {row['freq'] / 1e6:g} MHz"
            said = f"{where}: {COMB_WORDS[verdict]}"
            return Found(True, said, row["time"]) if verdict == "no" else Found(False, said)
    return Found(False, "No station check-up yet.")


def moved(b: Box) -> Found:
    rows = [s for s in _setups(b) if s["receptions"] >= MAP_RECEPTIONS]
    if len(rows) < 2:
        return Found(False, "One antenna setup so far.")
    return Found(True, f"“{rows[-1]['label']}” after “{rows[-2]['label']}”", rows[-1]["started"])


def pattern(b: Box) -> Found:
    sweeps = b.ext("pointing").sweeps.all()
    for s in sweeps:  # newest first
        if s["result"].get("ok"):
            beam = f", beam {s['result']['beam']}°" if s["result"].get("beam") else ""
            return Found(True, f"Sweep {s.get('name') or s['id']}{beam}", s["time"])
    return Found(False, "The last sweep showed no direction." if sweeps else "No sweep saved yet.")


def pointing_checked(b: Box) -> Found:
    """Three checks read in the same way, as many as the page needs for its verdict."""
    from . import pointing

    rows = b.ext("pointing").checks.all()  # oldest first
    if not rows:
        return Found(False, "No check yet.")
    ways = {way: got for way, got in pointing.judge(rows).items() if "spread" in got}
    if not ways:
        return Found(False, f"{_some(len(rows), 'check')} so far, three of one kind are needed.")
    last = next(r for r in reversed(rows) if r["by"] in ways)
    got = ways[last["by"]]
    off = f"{abs(got['mean']):g}° off on average, varying by {got['spread']:g}°"
    return Found(True, f"{_some(got['checks'], 'check')}: {off}", last.get("time"))


def bearing(b: Box) -> Found:
    hunts = b.ext("foxhunt").hunts
    for h in hunts.names()[:10]:
        n = sum("bearing" in r for r in hunts.read(h["name"]))
        if n:
            return Found(True, f"Hunt “{h['name']}”: {_some(n, 'bearing')}", h["changed"])
    return Found(False, "No bearing yet.")


def crossing(b: Box) -> Found:
    from . import foxhunt

    hunts = b.ext("foxhunt").hunts
    for h in hunts.names()[:10]:
        est = foxhunt.estimate(hunts.read(h["name"]))
        if est and est.get("ok"):
            return Found(True, f"The bearings of “{h['name']}” cross", h["changed"])
    return Found(False, "No two bearings from different places cross yet.")


def no_vhf(b: Box) -> str:
    return "" if b.reaching(METEOR_HZ) else "No connected radio reaches 137 MHz."


def _satellite_schedules(b: Box, tuned: bool) -> list[str]:
    """Those for weather pictures, or those that tune for each amateur satellite."""
    rows = b.manager.scheduler.schedules
    return [s.name for s in rows if s.enabled and s.satellites and s.tune is tuned]


def _passes(b: Box, amateur: bool) -> list[dict]:
    """Passes recorded for a decoder, the newest first."""
    notes = b.ext("satpictures").decoder.passes()
    return [n for n in notes if (n.get("kind") == "signals") is amateur]


def _when(note: dict) -> float | None:
    from .store import parse_time

    return parse_time(note.get("time"))


def passes_planned(b: Box) -> Found:
    if names := _satellite_schedules(b, tuned=False):
        return Found(True, f"Schedule {_names(names)} is on")
    return Found(False, "No schedule for weather satellites yet.")


def recorded(b: Box) -> Found:
    for note in _passes(b, amateur=False):
        frames = note.get("frames")
        said = f"{note.get('satellite') or 'A satellite'} recorded"
        return Found(True, said + (f", {frames} frames" if frames else ""), _when(note))
    return Found(False, "No pass recorded yet.")


def picture(b: Box) -> Found:
    for note in _passes(b, amateur=False):
        if note.get("pictures"):
            n = len(note["pictures"])
            return Found(True, f"{_some(n, 'picture')} from {note.get('satellite')}", _when(note))
    return Found(False, "No picture yet.")


def no_amsat(b: Box) -> str:
    return "" if b.reaching(AMSAT_HZ) else "No connected radio reaches 435 to 438 MHz."


def amateur_planned(b: Box) -> Found:
    if names := _satellite_schedules(b, tuned=True):
        return Found(True, f"Schedule {_names(names)} is on")
    return Found(False, "No schedule for amateur satellites is on.")


def amateur_read(b: Box) -> Found:
    from . import satsignals

    notes = _passes(b, amateur=True)
    for note in notes:
        if note.get("state") == satsignals.DONE:
            return Found(True, f"{note.get('satellite')}: {satsignals.summary(note)}", _when(note))
    if notes:
        return Found(False, f"{_some(len(notes), 'pass', 'passes')} recorded, nothing read yet.")
    return Found(False, "No pass recorded yet.")


def no_satdump(b: Box) -> str:
    if b.ext("satpictures").decoder.program() is not None:
        return ""
    return "SatDump is not installed: sudo sdrbox extras install more-decoders"


def no_uhf(b: Box) -> str:
    return "" if b.reaching(NETWORK_HZ) else "No connected radio reaches 380 to 470 MHz."


def no_second_uhf(b: Box) -> str:
    n = len(b.reaching(NETWORK_HZ))
    if n >= 2:
        return ""
    return f"This needs two radios that reach 380 to 470 MHz. Connected: {n}."


def networks(b: Box) -> Found:
    nets, others = b.networks["networks"], b.networks["others"]
    if nets or others:
        channels = sum(len(n["channels"]) for n in nets) + len(others)
        said = f"{_some(len(nets), 'network')}, {_some(channels, 'channel')} in the last day"
        return Found(True, said)
    if n := b.networks["scans"]:
        return Found(False, f"Nothing heard in {_some(n, 'scan')} of the last day.")
    return Found(False, "No radio listened for networks in the last day.")


def _kept_calls(calls: Any) -> Iterator[dict]:
    """The newest clear calls, from their files: the panel's own list starts a program."""
    if calls.demo:
        yield from calls.kept()["calls"]
        return
    for path in sorted(calls.folder.glob("????-??-??/*.json"), reverse=True)[:CALLS_READ]:
        try:
            about = calls.about(f"{path.parent.name}/{path.stem}")[1]
        except ValueError:  # not a call, or deleted meanwhile
            continue
        yield about


def amateur_call(b: Box) -> Found:
    for c in _kept_calls(b.ext("calls")):
        if c["allowed"]["kind"] == "amateur" and c.get("kind") != "text":
            system, wrong = str(c.get("system", "dmr")).upper(), 100 * c["error_rate"]
            said = f"{system} call of {c['seconds']:.0f} s with {wrong:.1f} % wrong bits"
            return Found(True, said, c["start"])
    return Found(False, "No call from an amateur band kept yet.")


def shared(b: Box) -> Found:
    watch = b.ext("netwatch").watch.watch
    if watch is not None:
        return Found(True, f"{_some(len(watch.asked), 'radio')} share the work now")
    return Found(False, "The network watch is not running.")


def history(b: Box) -> Found:
    kept = b.ext("netwatch").history.history()
    first, last = (kept.first_hour(), kept.last_hour()) if kept else (None, None)
    if first is None or last is None:
        return Found(False, "Nothing is kept yet. Each hour is added after it ended.")
    days = (last - first) / 24
    if days >= HISTORY_DAYS:
        return Found(True, f"The history goes back {days:.0f} days")
    return Found(False, f"The history began {_some(last - first + 1, 'hour')} ago.")


def scheduled(b: Box) -> Found:
    names = [s.name for s in b.manager.scheduler.schedules if s.enabled]
    if names:
        return Found(True, f"Schedules: {_names(names)}")
    return Found(False, "No schedule is on.")


def recovers(b: Box) -> Found:
    pilot = b.ext("autopilot").status()
    n = sum(bool(r["enabled"]) for r in pilot["rules"]) if pilot["rules_on"] else 0
    rules = f"{_some(n, 'rule')} on" if n else "no rules"
    if pilot["recover"]:
        return Found(True, f"Failed stations are started again, {rules}")
    return Found(False, f"Recover failed stations is off, {rules}.")


def alerts(b: Box) -> Found:
    from . import alerts

    s = alerts.parse(b.config.sections.get("alerts"))
    return (
        Found(True, "Alerts go to " + _names(s.targets))
        if s and s.targets
        else Found(False, "No alerts yet.")
    )


def backup(b: Box) -> Found:
    from .system import list_archives

    system = b.ext("system")
    if not system.packaged:
        rows = list_archives(system.archives)["archives"]
    elif system.inventory.fresh():  # the panel asked just now; never wait for the service here
        rows = (system.inventory.get()[0] or {}).get("archives") or []
    else:
        rows = []
    if rows:
        return Found(True, _some(len(rows), "backup"), max(r.get("modified") or 0 for r in rows))
    job = system.archive_job.state()
    if job.get("kind") == "backup" and job.get("ok"):
        return Found(True, "Backed up", job.get("finished"))
    return Found(False, "No backup seen yet. Open the panel to look.")
