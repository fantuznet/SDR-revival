"""One radio, every source in turn: the wide job of the antenna survey (survey.py).

An antenna is judged by what arrives, and what arrives differs from band to band. So a
radio that is given to the survey for a while can go round: aircraft, a look at the GPS
satellites, the carriers of DMR and TETRA networks, FM and DAB+ transmitters, the VOR of the
airports, Orbcomm satellites, APRS, ships, ACARS, weather balloons. Each of them is something the box can already receive, started as the
quick station of the radio's menu, one after the other. What comes out is told band by band
(surveybands.py).

This module says which sources a radio can take, divides the time between them, and starts
and ends the turns. It holds no state of its own: everything is in the run, which is saved,
so a survey that was cut short knows how long it listened to what.

What needs an antenna of its own or a lot of time (short-wave beacons, time senders,
Iridium, Inmarsat, beacons and FM repeaters of amateurs) is left out unless it is ticked,
and so is TETRAPOL (Polycom, INPT). Of that one, as everywhere in the
reception map, the box keeps how many cells it heard and how strong, and no frequency.
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Any, NamedTuple

from . import capabilities, netplan, origin
from .reachbands import SOURCES, band_of, gain_words, jobs_of


class Turn(NamedTuple):
    id: str
    sources: tuple[str, ...]  # of reachbands.SOURCES
    feature: str  # of the radio's menu; "" for GPS and the networks
    seconds: float  # its part of a round, a quarter of an hour with all of them
    least: float  # shorter than this it is not worth to start it


# The first is the most telling one: with little time, the last ones are left out.
TURNS = (
    Turn("aircraft", ("aircraft",), "adsb", 270.0, 40.0),
    Turn("gps", ("gps",), "", 75.0, 60.0),
    Turn("networks", ("dmr", "tetra", "tetrapol"), "", 90.0, 30.0),
    Turn("fm", ("fm",), "invent-fm-stations", 45.0, 15.0),
    Turn("nav", ("nav",), "invent-known-senders", 75.0, 25.0),
    Turn("dab", ("dab",), "invent-known-senders", 45.0, 15.0),
    Turn("orbcomm", ("orbcomm",), "invent-known-senders", 45.0, 40.0),
    Turn("aprs", ("aprs",), "aprs", 180.0, 60.0),
    Turn("ships", ("ships",), "ais", 90.0, 40.0),
    Turn("acars", ("acars",), "acars", 90.0, 40.0),
    Turn("sonde", ("sonde",), "invent-radiosonde", 45.0, 15.0),
    Turn("beacon", ("beacon",), "invent-known-senders", 80.0, 75.0),
    Turn("repeater", ("repeater",), "invent-known-senders", 45.0, 15.0),
    Turn("iridium", ("iridium",), "invent-known-senders", 45.0, 40.0),
    Turn("inmarsat", ("inmarsat",), "invent-known-senders", 60.0, 20.0),
    Turn("time", ("time",), "invent-known-senders", 80.0, 75.0),
    # A round of the beacons begins every three minutes and takes as long.
    Turn("ncdxf", ("ncdxf",), "invent-known-senders", 380.0, 375.0),
)
CHOICES = tuple(s for t in TURNS for s in t.sources)
# Only when it is ticked.
OPT_IN = ("tetrapol", "beacon", "repeater", "iridium", "inmarsat", "time", "ncdxf")
USUAL = tuple(s for s in CHOICES if s not in OPT_IN)
LABELS = {
    "aircraft": "aircraft",
    "gps": "GPS satellites",
    "dmr": "DMR repeaters",
    "tetra": "TETRA cells",
    "tetrapol": "TETRAPOL cells (Polycom, INPT): how many and how strong",
    "fm": "FM transmitters",
    "aprs": "APRS",
    "ships": "ships",
    "acars": "ACARS",
    "sonde": "weather balloons",
    "nav": "VOR of airports",
    "dab": "DAB+ transmitters",
    "orbcomm": "Orbcomm satellites",
    "beacon": "amateur beacons: a minute for each band",
    "repeater": "FM repeaters: they send only when somebody talks",
    "iridium": "Iridium satellites: with an antenna for 1.6 GHz",
    "inmarsat": "Inmarsat satellites: with an antenna for 1.5 GHz",
    "time": "time senders on long wave (DCF77, MSF)",
    "ncdxf": "short-wave beacons (NCDXF): three minutes and more for each band",
}
# Where the experiment known-senders listens for each of them, Hz: one after the other.
STOPS = {
    "nav": (109e6, 111e6, 113e6, 115e6, 117e6),
    "dab": tuple(b * 1e3 for b in (
        227360, 178352, 220352, 188928, 195936, 206352, 213360, 222064, 225648, 229072, 199360,
        176640, 180064, 181936, 183648, 185360, 187072, 190640, 192352, 194064, 197648, 201072,
        202928, 204640, 208064, 209936, 211648, 215072, 216928, 218640, 223936, 230784,
    )),
    "orbcomm": (137.5e6,),
    "beacon": (144.45e6, 432.45e6, 1296.85e6, 50.45e6),
    "repeater": (145.7e6, 438.8e6),
    "iridium": (1626.27e6,),
    "inmarsat": (1537.7e6, 1541.45e6, 1537.1e6),
    "time": (77.5e3, 60e3, 162e3),
    "ncdxf": (14.1e6, 21.15e6, 28.2e6, 18.11e6, 24.93e6),
}  # fmt: skip

NET_BANDS = {"dmr": "dmr-70cm", "tetra": "tetra-420", "tetrapol": "tetrapol-390"}
NET_DWELL_S = 5.0  # two blocks of the decoder on each slice
# Bands wider than what the radio sees at once: one slice after the other.
SLICE_HZ = 2.1e6  # of the 2.4 MS/s an experiment runs with
SLICE_S = 15.0  # with the start of the program, three blocks or more
SONDE_HZ = (400.15e6, 406e6)
NEAR_HZ = {"nav": 1.08e6, "dab": 100e3, "repeater": 1.08e6, "beacon": 110e3}
RETRY_S = 30.0  # for a radio that somebody else uses


def whom(sources: Iterable[str]) -> str:
    """The sources in words: DMR repeaters and TETRA cells."""
    names = [LABELS.get(s, s).partition(":")[0] for s in sources]
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


# ---------------------------------------------------------------- dividing the time


def divide(turns: Iterable[Turn], duration: float) -> tuple[list[tuple[Turn, float]], list[Turn]]:
    """([(turn, seconds)] over the whole time, what there is no time for).

    Short rounds rather than long turns: aircraft and ships move on meanwhile, and a source
    that is quiet now is asked again."""
    kept, out = list(turns), []
    while len(kept) > 1 and sum(t.least for t in kept) > duration:
        out.insert(0, kept.pop())
    if not kept:
        return [], out
    need = sum(t.least for t in kept)
    rounds = min(round(duration / sum(t.seconds for t in kept)), int(duration // need))
    rounds = max(1, rounds)
    left, open_, parts = duration / rounds, list(kept), {}
    while open_:
        scale = max(0.0, left) / sum(t.seconds for t in open_)
        low = [t for t in open_ if t.seconds * scale < t.least]
        if not low or len(kept) == 1:
            parts |= {t.id: t.seconds * scale for t in open_}
            break
        for t in low:  # those keep what they need, the others share the rest
            parts[t.id] = t.least
            left -= t.least
            open_.remove(t)
    return [(t, parts[t.id]) for t in kept] * rounds, out


def slices(low: float, high: float, known: Iterable[float] = ()) -> list[float]:
    """The middles of the slices of a band: first those with the most known senders, then
    far apart from each other, so that a short look has seen both ends."""
    n = max(1, -int(-(high - low) // SLICE_HZ))
    wide = (high - low) / n
    count = [0] * n
    for hz in known:
        if low <= hz < high:
            count[int((hz - low) // wide)] += 1
    apart = {k: (k * 7 % n if n % 7 else k) for k in range(n)}
    order = sorted(range(n), key=lambda k: (-count[k], apart[k]))
    return [round((low + (k + 0.5) * wide) / 1e5) * 1e5 for k in order]


# ---------------------------------------------------------------- what a radio can take


def _network_feature() -> Any:
    from .netwatch import FEATURE

    return FEATURE


def _net_bands(manager: Any, sources: Iterable[str]) -> list[netplan.Band]:
    """The bands of the network watch where the stations file names some."""
    try:
        conf = netplan.parse_conf(
            (getattr(manager.config, "sections", None) or {}).get("netwatch"), manager.resolved
        )
        given = conf.bands
    except netplan.PlanError:
        given = ()
    out: list[netplan.Band] = []
    for s in sources:
        mine = [b for b in given if s in b.systems] or [netplan.parse_band(NET_BANDS[s])]
        out += [replace(b, systems=(s,)) for b in mine]
    return out


def can(manager: Any, device: str, features: Mapping[str, dict], gps: dict) -> dict[str, dict]:
    """{source: {ok, why}} for one radio. `features` is its menu by id."""
    out: dict[str, dict] = {}
    for turn in TURNS:
        for source in turn.sources:
            if turn.id == "gps":
                row = gps
            elif turn.id == "networks":
                row = _net_can(manager, device, source)
            elif turn.id in STOPS:
                row = _stops_can(manager, device, turn)
            else:
                f = features.get(turn.feature) or {}
                row = {"ok": bool(f.get("ok")), "why": "" if f.get("ok") else f.get("why", "not available")}  # fmt: skip
            out[source] = {"ok": bool(row["ok"]), "why": "" if row["ok"] else row.get("why", "")}
    return out


def _feature(manager: Any, turn: Turn) -> Any:
    return next(
        (f for f in capabilities.features_for(manager.config) if f.id == turn.feature), None
    )


def _reached(manager: Any, device: str, turn: Turn) -> tuple[list[float], str]:
    """(the frequencies of a turn this radio can take, why not where there is none)."""
    f, why, out = _feature(manager, turn), "not available", []
    for hz in STOPS[turn.id] if f is not None else ():
        if no := capabilities.why_not(manager, device, replace(f, freq=hz)):
            why = no
        else:
            out.append(hz)
    return out, why


def _stops_can(manager: Any, device: str, turn: Turn) -> dict:
    found, why = _reached(manager, device, turn)
    return {"ok": bool(found), "why": why}


def _net_can(manager: Any, device: str, source: str) -> dict:
    try:
        if why := capabilities.why_not(manager, device, _network_feature()):
            return {"ok": False, "why": why}
        plan = _net_plan(manager, device, (source,))
    except ValueError as exc:  # netplan.PlanError too
        return {"ok": False, "why": str(exc)}
    return {"ok": bool(plan), "why": "" if plan else "outside the range of this radio"}


def _net_plan(manager: Any, device: str, sources: Iterable[str]) -> dict[str, Any] | None:
    """The fields of a network watch over the bands of these systems, on this radio alone."""
    from .netwatch import radio_of

    r = manager.resolved[device]
    radio = radio_of(device, r.spec, r.device.driver if r.device else "")
    plan = netplan.plan([radio], (), _net_bands(manager, sources))
    return plan.fields(device, NET_DWELL_S) if plan.looks.get(device) else None


# ---------------------------------------------------------------- the plan of one radio


def plan(manager: Any, rx: dict, able: dict[str, dict], duration: float, fm: tuple[float, float],
         known: Mapping[str, list[float]] | None = None) -> dict:  # fmt: skip
    """What one radio does during the survey: {steps, enough_min, left_out, cannot}."""
    asked = [s for s in CHOICES if s in rx["sources"]]
    good = [s for s in asked if able.get(s, {}).get("ok")]
    turns = [t for t in TURNS if any(s in good for s in t.sources)]
    parts, late = divide(turns, duration)
    known = known or {}
    middles = {"fm": slices(*fm, known.get("fm", ())), "sonde": slices(*SONDE_HZ)}
    for turn in turns:
        if turn.id in STOPS:
            there = _reached(manager, rx["device"], turn)[0]
            # Where most of the known senders are comes first.
            near = {hz: sum(abs(k - hz) <= NEAR_HZ.get(turn.id, 0.0) for k in known.get(turn.id, ()))
                    for hz in there}  # fmt: skip
            middles[turn.id] = sorted(there, key=lambda hz: -near[hz])
    at = dict.fromkeys(middles, 0)
    steps: list[dict] = []
    for turn, seconds in parts:
        sources = [s for s in turn.sources if s in good]
        step = {"turn": turn.id, "sources": sources, "seconds": round(seconds, 1)}
        if turn.id not in middles:
            steps.append(step)
            continue
        looks = max(1, int(seconds // max(SLICE_S, turn.least)))
        for _ in range(min(looks, len(middles[turn.id]))):
            hz = middles[turn.id][at[turn.id] % len(middles[turn.id])]
            at[turn.id] += 1
            steps.append(step | {"seconds": round(seconds / min(looks, len(middles[turn.id])), 1),
                                 "hz": hz})  # fmt: skip
    return {
        "steps": steps,
        "enough_min": max(15, math.ceil(sum(t.least for t in turns) / 60)),
        "left_out": [s for t in late for s in t.sources if s in good],
        "cannot": {
            s: able.get(s, {}).get("why") or "not available" for s in asked if s not in good
        },
    }


def station(manager: Any, device: str, step: dict) -> Any:
    """The quick station of one step; ValueError when it cannot run."""
    if step["turn"] == "networks":
        from .config import Station
        from .netwatch import radio_of, station_name

        fields = _net_plan(manager, device, step["sources"])
        if fields is None:
            raise ValueError("outside the range of this radio")
        r = manager.resolved[device]
        radio = radio_of(device, r.spec, r.device.driver if r.device else "")
        return Station(station_name(device), device, "sdrdsp", autostart=False,
                       rate=int(radio.rate) if radio.set_rate else None, extra=fields)  # fmt: skip
    turn = next(t for t in TURNS if t.id == step["turn"])
    if turn.id in STOPS:
        st = capabilities.station_for(device, turn.feature, manager, freq=step["hz"])
    else:
        st = capabilities.station_for(device, turn.feature, manager)
    return replace(st, freq=int(step["hz"])) if step.get("hz") else st


# ---------------------------------------------------------------- what was listened to


def heard_of(manager: Any, name: str) -> list[list]:
    """[[sources, Hz], ..] of a running station; none for one that tells no reception."""
    from .gain import station_freq

    st = manager.station(name)
    if st is None:
        return []
    found = jobs_of(st, lambda s: station_freq(s, manager.config))
    return [[job, hz] for job, hz in found if job and band_of(hz) is not None]


def began(run: dict, manager: Any, device: str, name: str, now: float) -> bool:
    """Note that a station listens for the survey from now on; False when it is of no use."""
    what = heard_of(manager, name)
    if what:
        run["turns"].append({"device": device, "station": name, "what": what, "from": now,
                             "until": None, "gain": None})  # fmt: skip
    return bool(what)


def ended(run: dict, manager: Any, now: float, name: str | None = None) -> None:
    """The end of a turn, or of all of them, with the gain it had."""
    gains = (getattr(manager, "extensions", None) or {}).get("gain")
    for t in run["turns"]:
        if t["until"] is not None or name not in (None, t["station"]):
            continue
        t["until"] = max(now, t["from"])
        with contextlib.suppress(Exception):  # a word about the gain is not worth a survey
            st = manager.station(t["station"])
            applied = gains._applied(t["station"]) if gains is not None else None
            t["gain"] = gain_words(st, applied) if st is not None else None


def seconds_of(run: dict, now: float) -> dict[str, float]:
    """How long each source was listened to so far, over all radios."""
    out: dict[str, float] = {}
    for t in run.get("turns") or []:
        spent = max(0.0, (t["until"] or now) - t["from"])
        for job, _ in t["what"]:
            for source in job.split("+"):
                out[source] = out.get(source, 0.0) + spent / len(t["what"])
    return out


# ---------------------------------------------------------------- taking turns


class Rota:
    """Starts and ends the turns of one radio, from the plan in the run."""

    def __init__(self, survey: Any, run: dict, device: str):
        self.survey, self.manager, self.run = survey, survey.manager, run
        self.device, self.plan = device, run["rota"][device]
        self.who = origin.current()  # the turns are started for whoever started the survey
        self.failed = 0

    def due(self, now: float) -> float:
        """Seconds until something has to be done here."""
        until = self.plan["until"]
        if until is None:
            return float("inf")
        if self.plan["gps"] and now - self.plan["began"] > 10 and self._gps_done():
            return 0.0
        if any(self._gone(n) for n in self._mine()):
            return 0.0  # its program ended, or somebody stopped it
        return max(0.0, until - now)

    def step(self, now: float) -> None:
        """End the turn that is over and start the next one that can run."""
        self.end(now)
        now = self.survey.clock()  # a decoder takes a moment to give the radio back
        if why := self._taken():
            # Somebody wanted the radio meanwhile: theirs it is, for as long as they like.
            self._note(f"{self.device}: no turns while {why}.")
            self.plan.update(now=None, until=now + RETRY_S)
            return
        steps = self.plan["steps"]
        while self.failed < len(steps) and now < self.run["ends"]:
            step = steps[self.plan["next"] % len(steps)]
            self.plan["next"] += 1
            if why := self._start(step, now):
                self.failed += 1
                self._note(f"{self.device}: no turn for {whom(step['sources'])}: {why}")
                continue
            self.failed = 0
            self.plan.update(now=step, began=now, until=now + step["seconds"])
            return
        self.plan.update(now=None, until=None)  # nothing here can run any more

    def _mine(self) -> list[str]:
        return [n for n in self.run["started_here"] if self.run["stations"].get(n) == self.device]

    def _gone(self, name: str) -> bool:
        job = self.manager.supervisor.get(name)
        return job is not None and job not in self.manager.supervisor.active_on(job.device)

    def _note(self, text: str) -> None:
        if text not in self.run["notes"]:
            self.run["notes"].append(text)

    def _taken(self) -> str | None:
        if others := self.survey._running_on(self.device):
            return f"{' and '.join(j['station'] for j in others)} ran on the radio"
        kept = self.manager.kept(self.device)
        return f"the radio {kept}" if kept else None

    def _start(self, step: dict, now: float) -> str | None:
        """None when it runs, or why it does not."""
        if step["turn"] == "gps":
            return self._ask_gps(now)
        try:
            st = station(self.manager, self.device, step)
            with origin.by(
                self.who.kind,
                self.who.name,
                where=self.who.where,
                account=self.who.account,
                radio="take",
            ):
                self.manager.start_quick(st)
        except Exception as exc:
            return str(exc).removeprefix(f"{self.device}: ")
        self.run["started_here"].append(st.name)
        self.run["stations"][st.name] = self.device
        began(self.run, self.manager, self.device, st.name, now)
        return None

    def _ask_gps(self, now: float) -> str | None:
        if not self.run["demo"]:
            try:
                self.survey.gps().request(self.device, False)
            except Exception as exc:
                return str(exc)
            self.plan["gps"] = True
        self.run["turns"].append({"device": self.device, "station": f"gps@{self.device}",
                                  "what": [["gps", SOURCES["gps"].hz]], "from": now,
                                  "until": None, "gain": None})  # fmt: skip
        return None

    def _gps_done(self) -> bool:
        g = self.survey.gps()
        capture = getattr(g, "capture", None)
        return (self.device, False) not in list(getattr(g, "queue", ()) or ()) and not (
            capture is not None and getattr(capture, "device", self.device) == self.device
        )

    def leave(self) -> None:
        """No more GPS snapshot is wanted from this radio."""
        if self.plan["gps"]:
            self.plan["gps"] = False
            queue = getattr(self.survey.gps(), "queue", None)
            with contextlib.suppress(ValueError, AttributeError):
                queue.remove((self.device, False))

    def end(self, now: float) -> None:
        """Free the radio: the turn that runs here is over."""
        self.leave()
        for t in [t for t in self.run["turns"]
                  if t["until"] is None and t["device"] == self.device]:  # fmt: skip
            ended(self.run, self.manager, now, t["station"])
        for name in self._mine():
            with contextlib.suppress(Exception):
                self.manager.stop_station(name)
            with contextlib.suppress(Exception):
                self.manager.quick.pop(name, None)
            self.run["started_here"].remove(name)
