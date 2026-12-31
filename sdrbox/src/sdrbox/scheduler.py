"""Scheduled jobs: start a station at set times or for satellite passes.

A `schedules:` section in stations.yaml lists entries such as

    schedules:
      meteor-passes:
        station: meteor              # a station from the stations section
        satellites: [METEOR-M2-3, METEOR-M2-4]
        min_elevation: 20            # skip passes lower than this (degrees)
        decode: true                 # pictures afterwards, see satpictures.py
        priority: 10
      amateur-satellites:
        station: amsat               # run: sdrdsp, command: record
        satellites: amateur          # the list of satcatalog.py, or names of it
        per_day: 12                  # the most promising ones, see satplan.py
      evening-airband:
        station: airband
        at: weekdays 18:00           # see CronRule
        duration: 2h

At the start of a run the scheduler starts the station (which stops
whatever ran on that device), and at the end it stops it and restarts the
station that ran before. Runs on the same device that overlap are settled
by priority (then by who starts first); the loser is skipped and listed
with the reason. Satellite passes need `location:` (top level or per entry)
and orbital elements: see satpass.ElementSource and the `satellites:`
section. A weather satellite that stands still (weathersats.py) has no passes: it is
recorded at the times of its broadcasts, `services: [lrit]` picks among them.
`passes: chosen` leaves it to people which passes are recorded, for a dish that
somebody has to turn. `tune: true` (always so for `satellites: amateur`) tunes the station
for each pass to what that satellite sends (satcatalog.tuning).

For a box left alone for weeks: orbital elements are fetched again every
ELEMENTS_REFRESH (passes computed from week-old elements drift by minutes),
and a run that cannot start (its radio is off the bus, say) is tried again
every START_RETRY until its window closes, instead of being given up. One whose
program dies on the way (another program had the radio open) is tried again as
often as MAX_TRIES, but never while something transmits and never against a
station that somebody started meanwhile.

A recording starts LEAD before its time: bias tee, gain and the program itself each
open the radio first, and without that the first seconds of a pass were missing.

Bookings of a radio (radioplan.py) are runs like the others, above them all:
there is one plan, and one place that decides who gets a radio.
docs/radio-plan.md has the rules in words.
"""

from __future__ import annotations

import contextlib
import logging
import re
import secrets
import threading
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any

from . import origin, satcatalog, satpass, satpictures, satsignals, weathersats
from .extensions import Extension
from .paths import native
from .txguard import automation_session
from .units import parse_freq

log = logging.getLogger(__name__)

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_SETS = {
    "daily": set(range(7)),
    "everyday": set(range(7)),
    "weekdays": set(range(5)),
    "weekends": {5, 6},
}
WINDOW = timedelta(hours=24)
LONGEST = timedelta(days=366)  # of any duration; a slip of the finger is longer
AHEAD_HOURS = 24 * 31  # of `sdrbox schedule list`; the orbits are guesses long before that
DEFAULT_MANUAL = timedelta(minutes=15)
# Elements older than this are fetched again in the background; the old ones
# stay in use until the new ones arrive (and if the fetch fails).
ELEMENTS_REFRESH = timedelta(hours=12)
# A run whose start failed is tried again this often until its window ends,
# as long as at least START_RETRY of the window is left.
START_RETRY = timedelta(seconds=30)
# A run whose program ended is tried again this often.
MAX_TRIES = 20
# From the start of a recorder station to its first sample. On a laptop with Windows and an
# RTL-SDR it took 5 to 9 s, most of it opening the radio three times (issue 430).
LEAD = timedelta(seconds=8)
# Schedules that tune for each pass (`tune:`):
PER_DAY = 12  # passes recorded in 24 hours, unless `per_day:` says otherwise
TUNED_HORIZON = 5.0  # degrees: nothing but noise is lost below
PICKED = 1000  # priority of a pass that somebody asked for
BOOKED = 2000  # priority of a booking (radioplan.py): above everything planned
# When the next run on a radio begins this soon, the station that lent the radio does not come
# back in between: it would be cut off twice.
SHORT_BREAK = timedelta(minutes=2)
MAX_STATIONS = 8  # that one schedule may choose from
AGAIN = 0.7  # what the next pass of the same satellite counts, compared with the last
WORTHLESS = 0.1  # passes rated lower are never recorded by themselves


class ScheduleError(ValueError):
    pass


_DUR = re.compile(r"(\d+(?:\.\d+)?)\s*([hms])")


def parse_duration(value: Any) -> timedelta:
    """'90s', '10m', '1h30m', or a number of seconds."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        secs = float(value)
    else:
        text = str(value).strip().lower().replace(" ", "")
        if re.fullmatch(r"\d+(\.\d+)?", text):
            secs = float(text)
        elif text and re.fullmatch(r"(\d+(\.\d+)?[hms])+", text):
            secs = sum(float(n) * {"h": 3600, "m": 60, "s": 1}[u] for n, u in _DUR.findall(text))
        else:
            raise ScheduleError(f"bad duration {value!r}: use e.g. 90s, 10m, 1h30m")
    if not secs > 0:
        raise ScheduleError(f"duration must be positive, got {value!r}")
    if secs > LONGEST.total_seconds():
        raise ScheduleError(f"duration {value!r} is too long: at most {LONGEST.days} days")
    return timedelta(seconds=secs)


def _parse_days(text: str) -> set[int]:
    if text in DAY_SETS:
        return set(DAY_SETS[text])
    out: set[int] = set()
    for part in text.split(","):
        if "-" in part:
            a, b = part.split("-", 1)
            if a not in DAYS or b not in DAYS:
                raise ScheduleError(f"bad day range {part!r}")
            i, j = DAYS.index(a), DAYS.index(b)
            out |= {d % 7 for d in range(i, j + 1 if j >= i else j + 8)}
        elif part[:3] in DAYS and DAYS[DAYS.index(part[:3])].startswith(part[:3]):
            out.add(DAYS.index(part[:3]))
        else:
            raise ScheduleError(f"bad day {part!r} (mon..sun, weekdays, weekends, daily)")
    return out


def _parse_hhmm(text: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        raise ScheduleError(f"bad time {text!r}: use HH:MM (24 h)")
    return int(m[1]), int(m[2])


@dataclass(frozen=True)
class CronRule:
    """A small cron: `[days] HH:MM[,HH:MM...]` or `[days] every N(m|h)`.

    days is daily (default), weekdays, weekends, or a list/range of mon..sun
    such as `mon,wed,fri` or `mon-fri`. `every` counts from midnight, so
    `every 90m` runs at 00:00, 01:30, 03:00 ... each listed day.
    """

    text: str
    days: frozenset[int]
    times: tuple[tuple[int, int], ...] = ()
    every: int = 0  # minutes

    @classmethod
    def parse(cls, text: Any) -> CronRule:
        if isinstance(text, list):
            text = ",".join(str(t) for t in text)
        raw = str(text).strip()
        words = raw.lower().split()
        if not words:
            raise ScheduleError("empty 'at'")
        days: set[int] = set(range(7))
        if not re.match(r"\d", words[0]) and words[0] != "every":
            days = _parse_days(words.pop(0))
        if not words:
            raise ScheduleError(f"{raw!r}: missing time")
        if words[0] == "every":
            m = re.fullmatch(r"(\d+)(m|min|h)", "".join(words[1:]))
            if not m or int(m[1]) == 0:
                raise ScheduleError(f"{raw!r}: use 'every N m' or 'every N h'")
            minutes = int(m[1]) * (60 if m[2] == "h" else 1)
            return cls(raw, frozenset(days), every=minutes)
        times = tuple(sorted({_parse_hhmm(t) for t in "".join(words).split(",") if t}))
        return cls(raw, frozenset(days), times=times)

    def occurrences(self, start: date, end: date):
        """Local wall-clock datetimes (naive) on days start..end."""
        d = start
        while d <= end:
            if d.weekday() in self.days:
                if self.every:
                    for minute in range(0, 24 * 60, self.every):
                        yield datetime(d.year, d.month, d.day, minute // 60, minute % 60)
                else:
                    for h, m in self.times:
                        yield datetime(d.year, d.month, d.day, h, m)
            d += timedelta(days=1)


@dataclass(frozen=True)
class Schedule:
    name: str
    station: str
    device: str
    priority: int = 0
    rule: CronRule | None = None
    duration: timedelta | None = None
    satellites: tuple[str, ...] = ()
    min_elevation: float = 0.0
    horizon: float = 0.0
    location: satpass.Location | None = None
    enabled: bool = True
    decode: Any = None  # pictures from a recorded pass (satpictures.py)
    tune: bool = False  # to what each satellite sends (satcatalog.py)
    per_day: int = 0  # of a schedule that tunes: this many of its passes in 24 hours
    span: tuple[float, float] | None = None  # frequencies the antenna is for
    preempt: bool = True  # false: waits while anything but the start-at-boot station runs
    others: tuple[tuple[str, str], ...] = ()  # (station, radio) to use when `device` is taken
    services: tuple[str, ...] = ()  # of a satellite that stands still; none: all it sends
    chosen_only: bool = False  # only passes that somebody asked for
    at_least: timedelta | None = None  # a run that something is in the way of may be this short

    @property
    def kind(self) -> str:
        return "satellite" if self.satellites else "cron"


def parse_schedules(config: Any) -> list[Schedule]:
    sections = getattr(config, "sections", None) or {}
    raw = sections.get("schedules") or {}
    if not isinstance(raw, dict):
        raise ScheduleError("schedules: expected a mapping of name -> entry")
    top_loc = sections.get("location")
    out = []
    for name, entry in raw.items():
        if not isinstance(entry, dict):
            raise ScheduleError(f"schedule {name!r}: expected a mapping")
        try:
            out.append(_schedule(str(name), entry, config, top_loc))
        except (
            satcatalog.CatalogError,
            satpass.SatError,
            satpictures.PictureError,
            ScheduleError,
        ) as exc:
            raise ScheduleError(f"schedule {name!r}: {exc}") from None
    return out


def _schedule(name: str, e: dict, config: Any, top_loc: Any) -> Schedule:
    station, st, others = _stations(e.get("station"), config)
    sats = e.get("satellites", e.get("satellite"))
    if isinstance(sats, str):
        sats = [sats]
    if sats and "at" in e:
        raise ScheduleError("use either 'at' or 'satellites', not both")
    common = {
        "name": name,
        "station": station,
        "device": st.device,
        "priority": int(e.get("priority", 0)),
        "enabled": bool(e.get("enabled", True)),
        "preempt": _yes_no(e, "preempt", True),
        "others": tuple((o.name, o.device) for o in others),
    }
    if "at_least" in e:
        common["at_least"] = parse_duration(e["at_least"])
    if sats:
        loc_raw = e.get("location", top_loc)
        if loc_raw is None:
            raise ScheduleError("satellite passes need a 'location: {lat, lon, alt}'")
        group = any(str(sat).lower() == satcatalog.GROUP for sat in sats)
        tune = bool(e.get("tune", group))
        if group and not tune:
            raise ScheduleError("satellites: amateur needs tune: true")
        if tune and "at_least" in e:
            raise ScheduleError("at_least does not go with tune: another pass is chosen instead")
        tuned = _tuned(e, st, sats, config) if tune else {}
        for other in others if tune else ():
            _tuned(e, other, sats, config)
        if not tune:
            for sat in sats:
                known = weathersats.find(str(sat))
                if known and known.state != "on":
                    what = "is switched off" if known.state == "off" else "is not for this box"
                    log.warning("schedule %s: %s %s. %s", name, known.name, what, known.note)
                satpictures.parse(e.get("decode"), str(sat), st.freq)
            for key in ("per_day", "range"):
                if key in e:
                    raise ScheduleError(f"{key} needs tune: true")
        return Schedule(
            **common,
            services=_services(e.get("services"), sats),
            chosen_only=_chosen_only(e, tune),
            **{
                "satellites": tuple(str(s) for s in sats),
                "min_elevation": float(e.get("min_elevation", 10)),
                "horizon": float(e.get("horizon", TUNED_HORIZON if tune else 0)),
                **tuned,
            },
            location=satpass.Location.parse(loc_raw),
            duration=parse_duration(e["duration"]) if "duration" in e else None,
            decode=e.get("decode"),
        )
    if "at" not in e:
        raise ScheduleError("needs 'at' (times) or 'satellites'")
    if "duration" not in e:
        raise ScheduleError("needs 'duration' (e.g. 10m)")
    return Schedule(**common, rule=CronRule.parse(e["at"]), duration=parse_duration(e["duration"]))


def _services(raw: Any, sats: list) -> tuple[str, ...]:
    """Which broadcasts of a satellite that stands still."""
    if raw is None:
        return ()
    names = tuple(str(n).lower() for n in (raw if isinstance(raw, list) else [raw]))
    timed = {
        d.service.key
        for sat in sats
        if (known := weathersats.find(str(sat)))
        for d in known.downlinks
        if d.every
    }
    if not timed:
        raise ScheduleError("services is for satellites that stand still, such as ELEKTRO-L3")
    if unknown := set(names) - timed:
        raise ScheduleError(
            f"services: unknown {', '.join(sorted(unknown))} (use {', '.join(sorted(timed))})"
        )
    return names


def _chosen_only(e: dict, tune: bool) -> bool:
    which = e.get("passes", "all")
    if which not in ("all", "chosen"):
        raise ScheduleError("passes must be all or chosen")
    if tune and "passes" in e:
        raise ScheduleError("passes does not go with tune: per_day: 0 records chosen passes only")
    return which == "chosen"


def _stations(raw: Any, config: Any) -> tuple[str, Any, list]:
    """The station of a schedule, and those that take its place on other radios."""
    names = raw if isinstance(raw, list) else [raw]
    if not 1 <= len(names) <= MAX_STATIONS:
        raise ScheduleError(f"station takes one name, or a list of up to {MAX_STATIONS}")
    found: list[Any] = []
    for name in names:
        st = config.stations.get(name) if isinstance(name, str) else None
        if st is None:
            raise ScheduleError(f"unknown station {name!r}")
        if getattr(st, "manual_only", False):
            raise ScheduleError(f"station {name!r} requires a manual start")
        if any(st.device == f.device for f in found):
            raise ScheduleError(f"station {name!r} uses {st.device} too: name one for each radio")
        found.append(st)
    return names[0], found[0], found[1:]


def _yes_no(e: dict, key: str, default: bool) -> bool:
    value = e.get(key, default)
    if not isinstance(value, bool):
        raise ScheduleError(f"{key} must be true or false")
    return value


def _tuned(e: dict, st: Any, sats: list, config: Any) -> dict:
    """The settings of a schedule that tunes its station for each pass."""
    if st.run != "sdrdsp" or st.extra.get("command") != "record":
        raise ScheduleError("tune needs a station with run: sdrdsp and command: record")
    if st.extra.get("source") is not None:
        raise ScheduleError("tune needs a station that uses a radio, not a recording")
    catalog = satcatalog.load(config)
    names = satcatalog.names(sats, catalog)
    if unknown := [n for n in names if catalog.find(n) is None]:
        raise ScheduleError(
            f"tune: {', '.join(unknown)} is not in the list of amateur satellites "
            "(add it under satellites: add)"
        )
    satsignals.parse(e.get("decode"))
    per_day = int(e.get("per_day", PER_DAY))
    if not 0 <= per_day <= 200:
        raise ScheduleError("per_day must be 0 to 200")
    span = None
    if (raw := e.get("range")) is not None:
        lo, dash, hi = str(raw).partition("-")
        try:
            span = (float(parse_freq(lo.strip())), float(parse_freq(hi.strip())))
        except (TypeError, ValueError):
            span = None
        if not dash or span is None or span[0] >= span[1]:
            raise ScheduleError(f"bad range {raw!r}: use e.g. 430M-440M")
    return {"satellites": names, "tune": True, "per_day": per_day, "span": span}


def element_source(config: Any, tle_file: str | None = None) -> satpass.ElementSource:
    raw = (getattr(config, "sections", None) or {}).get("satellites") or {}
    if not isinstance(raw, dict):
        raise ScheduleError("satellites: expected a mapping")
    max_age = raw.get("max_age", "12h")
    local = raw.get("tle_file")
    catalog = satcatalog.load(config)
    return satpass.ElementSource(
        numbers={
            **weathersats.numbers(),
            **{n: s.norad for s in catalog.satellites for n in s.names},
        },
        file=tle_file or (native(local) if local else None),
        cache_dir=native(raw.get("cache_dir") or "/var/lib/sdrbox/tle"),
        max_age=parse_duration(max_age).total_seconds(),
    )


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


@dataclass
class Run:
    schedule: str
    station: str
    device: str
    start: datetime
    end: datetime
    priority: int = 0
    satellite: str | None = None
    max_elevation: float | None = None
    northbound: bool | None = None  # of the satellite, where the orbit is known
    manual: bool = False
    status: str = "planned"  # planned retrying skipped running done failed
    reason: str | None = None
    previous: str | None = None  # station restored when the run ends
    label: str | None = None
    # Of a schedule that tunes for each pass:
    worth: float | None = None  # how promising, from 0 to 1 (satplan.py)
    picked: bool = False  # somebody asked for this pass
    freq: float | None = None  # what the radio was tuned to
    # Of a booking (radioplan.py): its number and what it is for
    booking: str | None = None
    note: str | None = None
    # Why it is skipped: the id of the run that has the radio, and which rule
    # says so (running booked picked priority first).
    lost_to: str | None = None
    rule: str | None = None
    slot: datetime | None = None  # when it would start had nothing been in its way
    # How it went:
    began: datetime | None = None  # its station started
    tries: int = 0  # starts after its program ended
    was_on: bool = False  # the station ran already, and goes on afterwards
    was_free: bool = False  # somebody had freed the radio, and gets it back so
    run_overflows: int | None = None  # station counter change across this recording run
    _overflow_base: tuple[dict[str, int], int] | None = field(
        default=None, repr=False, compare=False
    )

    @property
    def id(self) -> str:
        return f"{self.schedule}@{(self.slot or self.start).astimezone(UTC):%Y%m%dT%H%M%SZ}"

    @property
    def title(self) -> str:
        """What it is, in a sentence about its radio."""
        if self.booking:
            return self.note or "a booking"
        return (
            f"{self.satellite} ({self.schedule})"
            if self.satellite
            else (f"the schedule {self.schedule}")
        )

    def file_label(self) -> str:
        """Label for recordings: the satellite (or schedule) name.

        record-iq.sh puts the UTC start time in front, so files read
        <time>_<device>_<freq>_<satellite>.sigmf-data.
        """
        return _slug(self.satellite or self.schedule)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "schedule": self.schedule,
            "station": self.station,
            "device": self.device,
            "start": self.start.isoformat(timespec="seconds"),
            "end": self.end.isoformat(timespec="seconds"),
            "seconds": round((self.end - self.start).total_seconds()),
            "priority": self.priority,
            "satellite": self.satellite,
            "max_elevation": self.max_elevation,
            "manual": self.manual,
            "status": self.status,
            "reason": self.reason,
            "previous": self.previous,
            "label": self.label,
            "worth": self.worth,
            "picked": self.picked,
            "freq": self.freq,
            "booking": self.booking,
            "note": self.note,
            "lost_to": self.lost_to,
            "rule": self.rule,
            "tries": self.tries,
        }


def _records(st: Any) -> bool:
    return st is not None and (
        st.run == "recorder" or (st.run == "sdrdsp" and st.extra.get("command") == "record")
    )


def _overflow_base(manager: Any, station: str) -> tuple[dict[str, int], int] | None:
    """The existing sparse counter map and its value before opening the radio."""
    counters = getattr(getattr(manager, "metrics", None), "overflows", None)
    if isinstance(counters, dict):
        before = counters.get(station, 0)
        if type(before) is int and before >= 0:
            return counters, before
    return None


def _broadcasts(
    s: Schedule, name: str, sat: weathersats.Satellite, start: datetime, end: datetime
) -> list[satpass.Pass]:
    """What a satellite that stands still sends by its timetable, as passes."""
    assert s.location is not None and sat.lon is not None
    up = round(weathersats.direction(sat.lon, s.location)[0], 1)
    if up < max(s.min_elevation, s.horizon):
        raise satpass.SatError(f"{name} stands only {up:g}° high here: below min_elevation")
    return [
        satpass.Pass(name, t0, t1, up, t0, False)
        for t0, t1, _ in weathersats.broadcasts(sat, start, end, s.services)
    ]


def _same_run(a: Run, b: Run) -> bool:
    """Two runs of one schedule (and satellite) that overlap: one occurrence."""
    return (
        a.schedule == b.schedule
        and a.satellite == b.satellite
        and not b.manual
        and a.start < b.end
        and b.start < a.end
    )


def _most_in_a_day(starts: list[datetime], at: datetime) -> int:
    """The most of `starts` within any 24 hours that `at` belongs to."""
    day = timedelta(hours=24)
    near = [t for t in starts if abs(t - at) < day]
    return max(sum(a <= t < a + day for t in near) for a in near if a <= at)


def _local_now() -> datetime:
    return datetime.now().astimezone()


@dataclass
class Scheduler:
    """Plans runs and, given a manager, starts and stops them on tick()."""

    config: Any
    manager: Any = None
    clock: Callable[[], datetime] = _local_now
    tz: tzinfo | None = None  # wall-clock zone for 'at' times; None = system local
    elements: satpass.ElementSource | None = None
    interval: float = 5.0
    schedules: list[Schedule] = field(default_factory=list)
    elements_refresh: timedelta = ELEMENTS_REFRESH
    start_retry: timedelta = START_RETRY

    def __post_init__(self):
        if not self.schedules:
            self.schedules = parse_schedules(self.config)
        self.by_name = {s.name: s for s in self.schedules}
        self.active: dict[str, Run] = {}  # device -> running run
        self._starting: Run | None = None  # takes its radio right now
        self.finished: dict[str, Run] = {}  # run id -> done/failed/skipped run
        self.log: deque = deque(maxlen=200)
        self.errors: list[str] = []
        self._orbits: dict[str, satpass.Orbit] | None = None
        self._orbits_at: datetime | None = None  # when they were fetched
        # run id -> (run, next try) for runs whose start failed
        self.retrying: dict[str, tuple[Run, datetime]] = {}
        self._pass_cache: dict[str, tuple[datetime, datetime, list[satpass.Pass]]] = {}
        self._next: datetime | None = None  # when a run starts or ends
        # device -> (run that ended, the next one): what lent the radio waits for both
        self.between: dict[str, tuple[Run, Run]] = {}
        # Set by satplan.py: how promising a pass is, and what people chose.
        self.rate: Callable[[Schedule, satpass.Pass], float] = lambda s, p: p.max_elevation / 90
        self.chosen: Callable[[Schedule, satpass.Pass], bool | None] = lambda s, p: None
        # Set by radioplan.py: the radios that people booked, as runs.
        self.booked: Callable[[], list[Run]] = list
        self._lock = threading.RLock()
        self._fetch_lock = threading.Lock()  # one orbital-element fetch at a time
        self._stop = threading.Event()
        self._wake = threading.Event()  # a radio of a run changed hands: look now
        self._thread: threading.Thread | None = None

    # -- time ------------------------------------------------------------
    def now(self) -> datetime:
        t = self.clock()
        return t if t.tzinfo else t.astimezone()

    def _localize(self, naive: datetime) -> datetime:
        return naive.replace(tzinfo=self.tz) if self.tz else naive.astimezone()

    def hhmm(self, t: datetime) -> str:
        """A time on the clock of this box (passes come in UTC)."""
        return f"{t.astimezone(self.tz):%H:%M}"

    def _note(self, text: str) -> None:
        self.log.append({"time": self.now().isoformat(), "event": text})

    # -- candidates ------------------------------------------------------
    def _cron_runs(self, s: Schedule, start: datetime, end: datetime) -> list[Run]:
        assert s.rule and s.duration
        wall = start.astimezone(self.tz) if self.tz else start.astimezone()
        first = (wall - s.duration).date() - timedelta(days=1)
        last = end.astimezone(self.tz).date() if self.tz else end.astimezone().date()
        out = []
        for naive in s.rule.occurrences(first, last):
            t0 = self._localize(naive)
            t1 = t0 + s.duration
            if t1 > start and t0 < end:
                out.append(Run(s.name, s.station, s.device, t0, t1, s.priority))
        return out

    def orbits(self) -> dict[str, satpass.Orbit]:
        """Orbital elements of every scheduled satellite, fetched on first use.

        The fetch may go to CelesTrak (up to 30 s per request): callers must
        not hold self._lock, or every dashboard status poll waits on it."""
        if self._orbits is None:
            with self._fetch_lock:
                if self._orbits is None:
                    self._orbits = self._fetch_orbits()
                    self._orbits_at = self.now()
        elif self._stale():
            self._refresh_in_background()
        return self._orbits

    def _stale(self) -> bool:
        at = self._orbits_at
        return at is not None and self.now() - at >= self.elements_refresh

    def _fetch_orbits(self) -> dict[str, satpass.Orbit]:
        # One that stands still needs no orbit: its place is in the list.
        still = {n for w in weathersats.satellites() if w.lon is not None for n in w.names}
        names = sorted({n for s in self.schedules for n in s.satellites} - still)
        if not names:
            return {}
        src = self.elements or element_source(self.config)
        errors: list[str] = []
        try:
            found = src.orbits(names)
        except (satpass.SatError, OSError, ValueError) as exc:
            errors.append(getattr(exc, "page", str(exc)))  # shown on the pages
            if errors[0] != str(exc):
                log.warning("orbits of the satellites: %s", exc)
            found = {}
        errors += src.errors
        src.errors.clear()
        missing = [n for n in names if n not in found]
        if missing:
            errors.append(f"no orbital elements for {', '.join(missing)}")
        # Each fetch replaces the last one's errors: a box running for months
        # must not collect one copy of the same warning per refresh.
        self.errors = errors
        return found

    def _refresh_orbits(self) -> None:
        """Fetch the elements again; keep the old ones for any not found."""
        if not self._fetch_lock.acquire(blocking=False):
            return  # a fetch is already running
        try:
            if not self._stale():
                return
            fresh = self._fetch_orbits()
            with self._lock:
                self._orbits = {**(self._orbits or {}), **fresh}
                self._orbits_at = self.now()
                self._pass_cache.clear()
        finally:
            self._fetch_lock.release()

    def _refresh_in_background(self) -> None:
        if self._fetch_lock.locked():
            return
        threading.Thread(target=self._refresh_orbits, name="orbital-elements", daemon=True).start()

    def elements_age(self) -> float | None:
        """Seconds since the orbital elements were fetched, None before."""
        at = self._orbits_at
        return None if at is None else (self.now() - at).total_seconds()

    def _load_orbits_in_background(self) -> None:
        if self._orbits is not None or self._fetch_lock.locked():
            return
        threading.Thread(target=self.orbits, name="orbital-elements", daemon=True).start()

    def reload_elements(self) -> None:
        with self._lock:
            self._orbits = None
            self._orbits_at = None
            self._pass_cache.clear()
            self.errors = []

    def _sat_runs(
        self, s: Schedule, start: datetime, end: datetime, wait: bool = True
    ) -> list[Run]:
        assert s.location is not None
        cached = self._pass_cache.get(s.name)
        if cached is None or cached[0] > start - timedelta(hours=2) or cached[1] < end:
            if self._orbits is None and not wait:
                # Not fetched yet: plan without these passes for now (and
                # cache nothing) while the elements load in the background.
                self._load_orbits_in_background()
                return []
            orbits = self.orbits()
            c0, c1 = start - timedelta(hours=2), end + timedelta(hours=12)
            found: list[satpass.Pass] = []
            for sat in s.satellites:
                known, orbit = weathersats.find(sat), orbits.get(sat)
                try:
                    if known and known.lon is not None:
                        found += _broadcasts(s, sat, known, c0, c1)
                        continue
                    if orbit is None:
                        continue
                    for p in satpass.passes(orbit, s.location, c0, c1, s.min_elevation, s.horizon):
                        found.append(replace(p, satellite=sat))
                except satpass.SatError as exc:
                    self.errors.append(str(exc))
            cached = (c0, c1, found)
            self._pass_cache[s.name] = cached
        found = [p for p in cached[2] if p.los > start and p.aos < end]
        runs = [
            Run(
                s.name,
                s.station,
                s.device,
                p.aos,
                p.los,
                s.priority,
                satellite=p.satellite,
                max_elevation=p.max_elevation,
                northbound=p.northbound,
            )
            for p in found
        ]
        if not s.tune:
            # A satellite may have a dish schedule of chosen passes beside this one, which
            # records all: a pass that somebody chose is meant for the dish.
            others = {
                weathersats.find(n)
                for o in self.schedules
                if o.enabled and o.chosen_only and not s.chosen_only
                for n in o.satellites
            }
            keep = []
            for run, p in zip(runs, found, strict=True):
                wanted = self.chosen(s, p)
                if wanted and weathersats.find(p.satellite) in others - {None}:
                    wanted = None
                if wanted:
                    run.picked, run.priority = True, PICKED
                if wanted or (wanted is None and not s.chosen_only):
                    keep.append(run)
            runs = keep
        else:
            for run, p in zip(runs, found, strict=True):
                run.worth = self.rate(s, p)
                wanted = self.chosen(s, p)
                if wanted:
                    run.picked, run.priority = True, PICKED
                elif wanted is False:
                    run.worth = -1.0
        return runs

    def candidates(self, start: datetime, end: datetime, wait: bool = True) -> list[Run]:
        out: list[Run] = []
        for s in self.schedules:
            if not s.enabled:
                continue
            if s.satellites:
                out += self._sat_runs(s, start, end, wait)
            else:
                out += self._cron_runs(s, start, end)
        return out + [r for r in self.booked() if r.start < end and r.end > start]

    # -- planning --------------------------------------------------------
    def plan(
        self,
        now: datetime | None = None,
        window: timedelta = WINDOW,
        wait: bool = True,
        everything: bool = False,
    ) -> list[Run]:
        """Active and upcoming runs until now + window, conflicts resolved.

        wait=False never waits for orbital elements: satellite passes are left
        out until they have loaded (the dashboard's status). A schedule that
        tunes for each pass sees some hundred passes a day: only the ones that
        will be recorded are listed, the others too with `everything`, as "left".
        Which ones that are hangs on the other passes of the day, so a day is looked at
        for a shorter list as well, and a longer one starts with the same day."""
        now = now or self.now()
        with self._lock:
            tunes = any(s.enabled and s.tune for s in self.schedules)
            ahead = max(window, WINDOW) if tunes else window
            runs = [r for r in self.candidates(now, now + ahead, wait) if r.id not in self.finished]
            mine = self.held()
            held_ids = {r.id for r in mine}
            runs = [r for r in runs if r.id not in held_ids]
            # Fresh orbital elements move a pass by a few seconds, which gives
            # it a new id: the same pass must not run (or be skipped) twice.
            done = [*mine, *self.finished.values()]
            runs = [r for r in runs if not any(_same_run(r, d) for d in done)]
            accepted: list[Run] = list(mine)
            free = [r for r in runs if r.worth is None or r.picked]
            free.sort(key=lambda r: (-r.priority, r.start, r.schedule))
            tuned = [r for r in runs if r.worth is not None and not r.picked]
            for level in sorted({r.priority for r in runs}, reverse=True):
                for r in free:
                    if r.priority == level:
                        self._settle(r, accepted, now)
                mates = [r for r in tuned if r.priority == level]
                self._choose([r for r in mates if r.start < now + WINDOW], accepted, now)
                self._choose([r for r in mates if r.start >= now + WINDOW], accepted, now)
            if not everything:
                tuned = [r for r in tuned if r.status in ("planned", "retrying")]
            shown = [*(r for r in [*free, *tuned] if r.start < now + window), *mine]
            return sorted(shown, key=lambda r: (r.start, r.schedule))

    def _there(self, device: str) -> bool:
        """Whether a radio is plugged in, as far as anybody knows."""
        resolved = getattr(self.manager, "resolved", None)
        r = resolved.get(device) if isinstance(resolved, dict) else None
        return r is None or r.device is not None

    def _choices(self, r: Run) -> list[tuple[str, str]]:
        """Where a run may go: (station, radio), the first free one wins."""
        s, first = self.by_name.get(r.schedule), (r.station, r.device)
        if s is None or not s.others or r.booking or r.manual:
            return [first]
        retry = self.retrying.get(r.id)
        if retry is not None and retry[0].previous:  # it stopped something there already
            return [(retry[0].station, retry[0].device)]
        # A radio that is not plugged in comes last: it may be back in time.
        return sorted([(s.station, s.device), *s.others], key=lambda c: not self._there(c[1]))

    def _shorten(self, r: Run, accepted: list[Run], now: datetime) -> bool:
        """Give a run the longest time its radio is free for, if that is long enough."""
        s = self.by_name.get(r.schedule)
        if s is None or s.at_least is None or r.booking or r.manual:
            return False
        best: tuple[timedelta, datetime, datetime, Run] | None = None
        taken = sorted((a for a in accepted if a.device == r.device), key=lambda a: a.start)
        begin, before = r.start, None
        for a in [a for a in taken if a.start < r.end and r.start < a.end]:
            if a.start > begin:
                part = (a.start - max(begin, now), begin, a.start, before or a)
                best = max(best, part, key=lambda p: p[0]) if best else part
            begin, before = max(begin, a.end), a
        if before is not None and r.end > begin:
            part = (r.end - max(begin, now), begin, r.end, before)
            best = max(best, part, key=lambda p: p[0]) if best else part
        if best is None or best[0] < s.at_least:
            return False
        _, start, end, other = best
        r.reason = f"shortened, {other.title} has {r.device} "
        r.reason += f"until {self.hhmm(other.end)}" if start > r.start else f"from {self.hhmm(end)}"
        r.slot, r.start, r.end = r.start, start, end
        return True

    def _settle(self, r: Run, accepted: list[Run], now: datetime) -> None:
        """Take a run into the plan, or say what is in its way."""
        first, clash = None, None
        choices = self._choices(r)
        for station, device in choices:
            r.station, r.device = station, device
            clash = next(
                (
                    a
                    for a in accepted
                    if a.device == r.device and a.start < r.end and r.start < a.end
                ),
                None,
            )  # fmt: skip
            if clash is None:
                break
            first = first or clash
        else:
            for station, device in choices:
                r.station, r.device = station, device
                if self._shorten(r, accepted, now):
                    clash = None
                    break
            else:
                (r.station, r.device), clash = choices[0], first
        if clash is None:
            accepted.append(r)
            retry = self.retrying.get(r.id)
            if retry is not None:
                r.status, r.reason = "retrying", retry[0].reason
            return
        r.status, r.lost_to = "skipped", clash.id
        if clash.booking:
            r.rule = "booked"
            r.reason = f"{r.device} is booked" + (f" ({clash.note})" if clash.note else "")
            return
        if clash.began:
            r.rule, why = "running", "is running"
        elif clash.picked:
            r.rule, why = "picked", "chosen by hand"
        else:
            r.rule = "priority" if clash.priority != r.priority else "first"
            why = f"priority {clash.priority}"
        r.reason = f"overlaps {clash.schedule} on {r.device} ({why})"

    def _choose(self, runs: list[Run], accepted: list[Run], now: datetime) -> None:
        """The most promising passes of schedules that tune for each one.

        The best first, of two equal ones the higher (from 55 degrees on the
        rating is the same). Every further pass of the same satellite counts less, so
        that a day is not all of one; and `per_day` ends it."""
        past = [r for r in self.finished.values() if r.status == "done"]
        left = list(runs)
        seen = Counter(r.satellite for r in [*accepted, *past] if r.worth is not None)
        while left:
            best = max(left, key=lambda r: _promise(r, seen[r.satellite]))
            left.remove(best)
            limit = self.by_name[best.schedule].per_day
            same = [a.start for a in [*accepted, *past] if a.schedule == best.schedule]
            if best.worth is not None and best.worth < WORTHLESS:
                best.status = "left"
                best.reason = "left out by hand" if best.worth < 0 else "hardly worth it"
            elif not limit:
                best.status, best.reason = "left", "only passes chosen by hand"
            elif _most_in_a_day([*same, best.start], best.start) > limit:
                best.status, best.reason = "left", f"{limit} better passes in 24 hours"
            else:
                self._settle(best, accepted, now)
                if best.status == "skipped":
                    best.status = "left"
                    other = next(
                        a
                        for a in accepted
                        if a.device == best.device and a.start < best.end and best.start < a.end
                    )
                    best.reason = f"{other.satellite or other.schedule} at the same time"
                else:
                    seen[best.satellite] += 1

    def tuning(self, run: Run) -> satcatalog.Tuning | None:
        """Where the radio goes for this pass, None if nothing is on."""
        s = self.by_name.get(run.schedule)
        sat = satcatalog.load(self.config).find(run.satellite or "")
        return satcatalog.tuning(sat, run.start, s.span if s else None) if sat else None

    # -- running ---------------------------------------------------------
    def held(self) -> list[Run]:
        """Runs that have a radio: on the air, or between two tries."""
        # Copied in one step: `holds` comes here from other threads, without the lock.
        again = list(self.retrying.values())
        return [*list(self.active.values()), *(r for r, _ in again if r.began)]

    def holds(self, device: str) -> Run | None:
        """The run that has this radio now. Takes no lock: the manager asks under its own."""
        run = self._starting
        if run is not None and run.device == device:
            return run
        run = self.active.get(device)
        if run is not None:
            job = self.manager.supervisor.get(run.station)
            # A recording that is complete has nothing left to lose.
            return None if job is not None and job.state in ("finished", "stopped") else run
        return next((r for r in self.held() if r.device == device), None)

    def _current_station(self, device: str) -> str | None:
        key = self.manager.device_key(device)
        jobs = self.manager.supervisor.active_on(key)
        return jobs[0].name if jobs else None

    def _in_its_way(self, run: Run, current: str | None) -> str | None:
        """What a schedule with `preempt: false` waits for."""
        s = self.by_name.get(run.schedule)
        if s is None or s.preempt or run.manual or current in (None, run.station):
            return None
        boot = self.manager.config.autostart_station(run.device)
        return None if boot is not None and boot.name == current else current

    def _begin(self, run: Run, now: datetime) -> None:
        self._starting = run  # what has to make room must not come back on top of it
        try:
            self._start(run, now)
        finally:
            self._starting = None

    def _start(self, run: Run, now: datetime) -> None:
        st = self.manager.config.stations.get(run.station)
        previous: str | None = None
        baseline = None
        if run.began is None and (first := self.retrying.get(run.id)) is not None:
            run.previous, run.was_free = first[0].previous, first[0].was_free
        if run.began is None and (gap := self.between.pop(run.device, None)) is not None:
            run.previous, run.was_free = gap[0].previous, gap[0].was_free
        before = run.previous
        try:
            kw: dict[str, Any] = {}
            if st is None:
                pass  # booked for a program outside: only keep the radio
            elif _records(st):
                if not run.label:
                    run.label = run.file_label()
                    if run.satellite and not getattr(self.manager.settings, "demo", False):
                        s = self.by_name.get(run.schedule)
                        if (
                            s
                            and s.decode is not False
                            and (s.tune or satpictures.parse(s.decode, run.satellite))
                        ):
                            # Distinguish a scheduled recording from a manual one
                            # with the same satellite name, even across a reboot.
                            run.label = f"p{secrets.token_hex(12)}_{run.label}"
                seconds = max(1, int((run.end - now).total_seconds()))
                kw = {"label": run.label, "extra": {"seconds": seconds}}
                if run.worth is not None:
                    tuned = self.tuning(run)
                    if tuned is None:
                        raise ScheduleError(f"{run.satellite} sends nothing now")
                    run.freq = tuned.freq
                    kw["freq"] = round(tuned.freq)
                    kw["extra"]["channel"] = tuned.channel
            who = ("booking", run.note or "") if run.booking else ("schedule", run.schedule)
            with automation_session(self.manager) as tx, origin.by(*who):
                if tx is not None:
                    raise ScheduleError("TX guard active: waits for the end of the transmission")
                run.was_free = run.was_free or run.device in self.manager.freed
                previous = self._current_station(run.device)
                if other := self._in_its_way(run, previous):
                    raise ScheduleError(f"{run.device} runs {other}, and preempt is false")
                if st is None:
                    self.manager.lend(run.device, run.station)
                else:
                    if (
                        run.satellite
                        and run.label
                        and not run.manual
                        and run.began is None
                        and previous != run.station
                    ):
                        baseline = _overflow_base(self.manager, run.station)
                    self.manager.start_station(run.station, **kw)
        except Exception as exc:
            run.reason = str(exc)
            stopped = previous not in (None, run.station) and self._idle(run.device)
            if run.began is None and stopped and run.previous == before:
                run.previous = previous  # it gets the radio back
            if not run.manual and run.end - now > self.start_retry:
                again = run.id in self.retrying
                run.status = "retrying"
                self.retrying[run.id] = (run, self._later(run, now))
                if not again:  # one log line, not one per retry
                    secs = self.start_retry.total_seconds()
                    self._note(
                        f"{run.schedule}: could not start {run.station}: {exc}; "
                        f"trying again every {secs:g} s until {run.end:%H:%M}"
                    )
                return
            if run.began:  # its last try
                self._finish(run, now, run.reason)
                return
            run.status = "failed"
            self.retrying.pop(run.id, None)
            self._unstarted(run)
            self._note(f"{run.schedule}: could not start {run.station}: {exc}")
            self._put_back(run)
            return
        if self.retrying.pop(run.id, None) is not None:
            self._note(f"{run.schedule}: {run.station} started on a later try")
        run.status, run.reason = "running", None
        if run.began is None:  # a later try knows nothing of what ran before
            run.began = now
            run._overflow_base = baseline
            if run.satellite and run.label:
                self.manager.emit("run_recording", run=run)
            run.was_on = previous == run.station
            if run.was_on:
                run.previous = None
            elif run.previous == before:  # else a tool handed it over just now (put_back)
                run.previous = previous or before
        self.active[run.device] = run
        what = f" for {run.satellite} (max {run.max_elevation}°)" if run.satellite else ""
        pre = f", preempting {previous}" if run.previous else ""
        self._note(f"{run.schedule}: started {run.station} on {run.device}{what}{pre}")

    def cut(self, run: Run, now: datetime, why: str, back: bool = True) -> None:
        """End a run before its time. Without `back` the radio is for whoever asked."""
        if run.began is not None:
            minutes = max(0, round((now - run.began).total_seconds() / 60))
            why = f"cut short after {minutes} min: {why}"
        self._finish(run, now, why, back)

    def _finish(
        self, run: Run, now: datetime, reason: str | None = None, back: bool = True
    ) -> None:
        """End a run and give its radio back. `reason`: why it did not do its work."""
        m = self.manager
        self.active.pop(run.device, None)
        self.retrying.pop(run.id, None)
        cut = self._taken(run)
        if cut and run.began:
            minutes = max(0, round((now - run.began).total_seconds() / 60))
            reason = f"cut short after {minutes} min: {cut}"
        elif reason is None:
            reason = m.timed_failure(run.station)
        run.status, run.reason = ("failed", reason) if reason else ("done", None)
        self.finished[run.id] = run
        if cut:
            result = reason
        elif not back:
            m.stop_station(run.station)
            result = reason
        elif run.was_on and m.timed_failure(run.station) is None:
            result = f"done, {run.station} goes on as before"
        else:
            nxt = self._soon(run, now)
            back_to = None if nxt else run.previous
            with origin.by("booking" if run.booking else "schedule", run.note or run.schedule):
                result = m.finish_timed(run.station, run.device, back_to)
            if nxt is not None and self._idle(run.device):
                self.between[run.device] = (run, nxt)
                result = f"{reason or 'done'}, {run.device} waits for {nxt.title} at "
                result += self.hhmm(nxt.start)
            elif run.was_free and self._idle(run.device):
                m.freed.add(run.device)
        if run.booking and run.station not in m.config.stations:
            m.quick.pop(run.station, None)
        # Include final driver messages, but never read counters in a later
        # decoder job when this station could already be on its next pass.
        if run._overflow_base is not None:
            counters, before = run._overflow_base
            run._overflow_base = None
            if counters is getattr(getattr(m, "metrics", None), "overflows", None):
                after = counters.get(run.station)
                if type(after) is int and 0 <= after - before < 2**53:
                    run.run_overflows = after - before
        self._note(f"{run.schedule}: {result}")
        m.emit("run_finished", run=run)

    def _soon(self, run: Run, now: datetime) -> Run | None:
        """The run that needs this radio in a moment, so that nothing comes back until then."""
        if not run.previous and not run.was_free:
            return None
        with automation_session(self.manager) as tx:
            if tx is not None:
                return None
        for r in self.plan(now, SHORT_BREAK, wait=False):
            if r.device == run.device and r.status == "planned" and r.start - now <= SHORT_BREAK:
                return None if r.station == run.previous else r
        return None

    def _end_breaks(self, now: datetime) -> None:
        """Give a radio back when the run it waited for does not come."""
        for device, (run, nxt) in list(self.between.items()):
            if now >= nxt.start + self.start_retry or not any(
                r.id == nxt.id and r.device == device for r in self.plan(now, SHORT_BREAK)
            ):
                del self.between[device]
                self._put_back(run)
                if run.was_free and self._idle(device):
                    self.manager.freed.add(device)

    def _unstarted(self, run: Run) -> None:
        """A final decision, never a forecast or a start that will be retried."""
        self.finished[run.id] = run
        if run.satellite and not run.manual:
            self.manager.emit("run_unstarted", run=run)

    def _put_back(self, run: Run) -> None:
        """Start again what a run stopped that never began itself."""
        m = self.manager
        with automation_session(m) as tx, origin.by("back", run.schedule):
            if not run.previous or run.previous in m.stopped or not self._idle(run.device):
                return
            if tx is not None:
                tx.expired[run.station] = run.previous
                return
            try:
                m.give_back(run.previous)
            except Exception as exc:
                self._note(f"{run.schedule}: could not start {run.previous} again: {exc}")

    def _idle(self, device: str) -> bool:
        try:
            return self._current_station(device) is None
        except Exception:  # unplugged: nothing runs on it
            return True

    def _taken(self, run: Run) -> str | None:
        """Who ended a run before its time, or None. During a transmission nobody did."""
        m = self.manager
        with automation_session(m) as tx, m._lock:  # not in the middle of a start or stop
            if tx is not None:
                return None
            job = m.supervisor.get(run.station)
            if job is None or job.state not in ("stopped", "failed"):
                return None
            others = [j.name for j in m.supervisor.active_on(job.device) if j.name != run.station]
            if others:
                who = m.started_by.get(others[0])
                by = f" by {who.text()}" if who is not None and who.text() else ""
                return f"{others[0]} was started on {run.device}{by}"
            if run.device in m.freed:
                return f"{run.device} was freed"
            return f"{run.station} was stopped by hand" if run.station in m.stopped else None

    def _look_after(self, run: Run, now: datetime) -> None:
        """A run whose station is gone: say who took its radio, or try again."""
        with automation_session(self.manager) as tx:
            if tx is not None:
                return  # paused: the guard starts it again
            if self._taken(run):
                self._finish(run, now)
                return
            job = self.manager.supervisor.get(run.station)
            if job is None or job.state != "failed":
                return
            if job.missing:
                self._finish(run, now, f"{job.missing} is not installed")
                return
            said = f": {tail}" if (tail := (list(job.log) or [""])[-1].strip()) else ""
            why = f"{run.station} ended{said}"
            if run.tries >= MAX_TRIES:
                self._finish(run, now, f"gave up after {run.tries} more tries: {why}")
            elif run.end - now > self.start_retry:
                if not run.tries:  # one log line, not one per try
                    secs = self.start_retry.total_seconds()
                    self._note(f"{run.schedule}: {why}; trying again every {secs:g} s")
                run.status, run.reason = "retrying", why
                self.retrying[run.id] = (run, self._later(run, now))
                self.active.pop(run.device, None)  # after that: `holds` takes no lock

    def _again(self, run: Run, now: datetime) -> None:
        """Start the station of a run that has begun once more, if nobody took the radio."""
        with automation_session(self.manager) as tx:
            if tx is not None:
                run.reason = "waits for the end of a transmission"
                self.retrying[run.id] = (run, now + self.start_retry)
            elif self._taken(run):
                self._finish(run, now)
            else:
                run.tries += 1
                self._begin(run, now)

    def hand_over(self, device: str, station: str, previous: str | None) -> bool:
        """Something else that borrowed a radio (a rule) ends while a run has it: the
        run gives the radio back to what ran before both."""
        with self._lock:
            run = next((r for r in self.held() if r.device == device), None)
            if run is None or run.previous != station:
                return False
            run.previous = previous
            return True

    def tick(self, now: datetime | None = None) -> None:
        now = now or self.now()
        self.orbits()  # any network fetch happens here, outside the lock
        with self._lock:
            for run in self.held():
                if run.end <= now:
                    self._finish(run, now)
                elif run.id not in self.retrying:
                    self._look_after(run, now)
                elif self._due(run) <= now:
                    self._again(run, now)
            if self.manager is None:
                return
            # Runs still failing to start when their window closes failed.
            for rid, (run, _) in list(self.retrying.items()):
                if run.end - now <= self.start_retry and run.began:
                    self._finish(run, now)
                elif run.end - now <= self.start_retry:
                    del self.retrying[rid]
                    run.status = "failed"
                    self._unstarted(run)
                    self._note(f"{run.schedule}: gave up starting {run.station}: {run.reason}")
                    self._put_back(run)
            ahead = []
            for run in self.plan(now):
                if run.status == "skipped" and run.start <= now:
                    if run.id not in self.finished:
                        self._unstarted(run)
                        self._note(f"{run.schedule}: skipped, {run.reason}")
                elif run.status in ("planned", "retrying"):
                    if (due := self._due(run)) > now:
                        ahead.append(due)
                    elif now < run.end:
                        self._begin(run, now)
            self._end_breaks(now)
            ahead += [r.end for r in self.held()]
            self._next = min(ahead, default=None)
            # forget old history
            cutoff = now - timedelta(days=2)
            for rid in [k for k, r in self.finished.items() if r.end < cutoff]:
                del self.finished[rid]

    def _due(self, run: Run) -> datetime:
        """When a run should (next) be started."""
        retry = self.retrying.get(run.id)
        if retry:
            return retry[1]
        st = self.manager.config.stations.get(run.station) if self.manager else None
        early = _records(st) and all(r.device != run.device for r in self.held())
        return run.start - LEAD if early else run.start

    def _later(self, run: Run, now: datetime) -> datetime:
        """When to try again. What failed before its time gets another try in time."""
        return run.start if now < run.start else now + self.start_retry

    def pause(self) -> float:
        """Seconds until the next look: at the latest when a run starts or ends."""
        left = (self._next - self.now()).total_seconds() if self._next else self.interval
        return min(max(left, 0.1), self.interval)

    def run_now(self, name: str, now: datetime | None = None) -> Run:
        s = self.by_name.get(name)
        if s is None:
            raise KeyError(name)
        now = now or self.now()
        with self._lock:
            busy = {r.device: r for r in self.held()}
            choices = [(s.station, s.device), *s.others]
            free = [c for c in choices if c[1] not in busy]
            if not free:
                raise ScheduleError(f"{s.device} is busy with {busy[s.device].title}")
            station, device = min(free, key=lambda c: not self._there(c[1]))
            run = Run(
                s.name,
                station,
                device,
                now,
                now + (s.duration or DEFAULT_MANUAL),
                s.priority,
                satellite=s.satellites[0] if s.satellites else None,
                manual=True,
            )
            if s.tune:
                up = [r for r in self._sat_runs(s, now, now + timedelta(seconds=1)) if r.end > now]
                if not up:
                    raise ScheduleError("no satellite of this schedule is up now")
                best = max(up, key=lambda r: r.worth or 0)
                run.satellite, run.max_elevation = best.satellite, best.max_elevation
                run.worth, run.end = max(best.worth or 0, 0), best.end
            run.end = min(
                [run.end, *(b.start for b in self.booked() if b.device == device and b.end > now)]
            )
            if run.end <= now:
                raise ScheduleError(f"{device} is booked now")
            self._begin(run, now)
            if run.status == "failed":
                raise ScheduleError(run.reason or "failed")
            return run

    # -- views -----------------------------------------------------------
    def upcoming(self, hours: float = 24) -> dict:
        now = self.now()
        self.orbits()  # outside the lock
        with self._lock:
            runs = self.plan(now, timedelta(hours=hours))
            recent = sorted(self.finished.values(), key=lambda r: r.start)
        return {
            "now": now.isoformat(),
            "schedules": [
                {
                    "name": s.name,
                    "station": s.station,
                    "device": s.device,
                    "others": [{"station": n, "device": d} for n, d in s.others],
                    "kind": s.kind,
                    "priority": s.priority,
                    "enabled": s.enabled,
                }
                for s in self.schedules
            ],
            "runs": [r.to_dict() for r in runs],
            "recent": [r.to_dict() for r in recent[-20:]],
            "log": list(self.log)[-50:],
            "errors": list(dict.fromkeys(self.errors)),
            "elements_age_s": self.elements_age(),
        }

    def health(self) -> list:
        """Health results (health.Result) for the health check and alerts."""
        from .health import Result

        out = []
        with self._lock:
            errors = list(dict.fromkeys(self.errors))
            retrying = [r for r, _ in self.retrying.values()]
        for e in errors[:5]:
            out.append(Result("schedule", "orbital elements", "WARN", e))
        for r in retrying:
            out.append(
                Result(
                    r.device,
                    "schedule",
                    "WARN",
                    f"{r.schedule}: cannot start {r.station}, retrying: {r.reason}",
                )
            )
        return out


class SchedulerExtension(Extension):
    name = "schedule"
    script = "schedule.js"

    def __init__(self, scheduler: Scheduler):
        self.scheduler = scheduler

    def attach(self, manager: Any) -> None:
        manager.subscribe("reloaded", self._reloaded)
        manager.subscribe("moved", self._reloaded)
        manager.subscribe("started", self._changed)
        manager.subscribe("stopped", self._changed)
        # Automation (autopilot.py) leaves radios with a run in progress alone.
        manager.scheduler = self.scheduler
        checks = getattr(manager, "health_checks", None)
        if checks is not None:
            checks.append(self.scheduler.health)

    def _changed(self, station: str, job: Any = None) -> None:
        # Comes under the manager's lock, so the loop does the work.
        st = self.scheduler.manager.station(station)
        device = st.device if st is not None else None  # a freed radio's quick station is gone
        if any(station == r.station or device == r.device for r in self.scheduler.held()):
            self.scheduler._wake.set()

    def _reloaded(self, config: Any) -> None:
        # Station edits from the dashboard: schedules stay, the stations they
        # name may have new settings (checked before the file was written).
        sch = self.scheduler
        with sch._lock:
            sch.config = config
            sch.schedules = parse_schedules(config)
            sch.by_name = {s.name: s for s in sch.schedules}

    def start(self) -> None:
        sch = self.scheduler

        def loop() -> None:
            while True:
                sch._wake.clear()
                with contextlib.suppress(Exception):
                    sch.tick()
                sch._wake.wait(sch.pause())
                if sch._stop.is_set():
                    return

        sch._thread = threading.Thread(target=loop, name="scheduler", daemon=True)
        sch._thread.start()

    def stop(self) -> None:
        self.scheduler._stop.set()
        self.scheduler._wake.set()
        if self.scheduler._thread:
            self.scheduler._thread.join(5)

    def status(self) -> dict:
        sch = self.scheduler
        with sch._lock:
            nxt = next((r for r in sch.plan(wait=False) if r.status == "planned"), None)
            active = [r.to_dict() for r in sch.active.values()]
        return {"active": active, "next": nxt.to_dict() if nxt else None}

    def routes(self, app: Any) -> None:
        from fastapi import HTTPException, Query

        sch = self.scheduler

        @app.get("/api/schedule")
        def schedule(hours: float = Query(24, allow_inf_nan=False)):
            return sch.upcoming(min(max(hours, 0), 24 * 7))

        @app.post("/api/schedule/{name:path}/run-now")
        def run_now(name: str):
            try:
                return sch.run_now(name).to_dict()
            except KeyError:
                raise HTTPException(404, f"unknown schedule {name!r}") from None
            except ScheduleError as exc:
                raise HTTPException(409, str(exc)) from None


def make_extension(args, config, manager) -> SchedulerExtension | None:
    try:
        schedules = parse_schedules(config)
    except ScheduleError as exc:
        raise SystemExit(f"error: {exc}") from None
    if not schedules:
        return None
    tle = getattr(args, "tle_file", None)
    return SchedulerExtension(
        Scheduler(config, manager, schedules=schedules, elements=element_source(config, tle))
    )


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--tle-file", help="orbital elements (TLE or OMM JSON) instead of CelesTrak"
    )


# -- CLI ------------------------------------------------------------------


def add_commands(sub) -> None:
    p = sub.add_parser("schedule", help="scheduled runs and satellite passes")
    ssub = p.add_subparsers(dest="schedule_command", required=True)
    ls = ssub.add_parser("list", help="runs in the next hours, conflicts resolved")
    ls.add_argument("--hours", type=float, default=24)
    ls.add_argument("--tle-file", help="orbital elements (TLE or OMM JSON) instead of CelesTrak")
    ls.add_argument("--utc", action="store_true", help="show times in UTC")
    ls.set_defaults(func=cmd_list)


def _promise(run: Run, seen: int) -> tuple:
    """What a pass is measured by when it is compared with others: the largest is the best."""
    return (run.worth or 0) * AGAIN**seen, run.max_elevation or 0, -run.start.timestamp(), run.id


def cmd_list(args, out) -> int:
    from . import config as cfg
    from . import satplan
    from .cli import _table

    try:
        conf = cfg.load(args.config)
        schedules = parse_schedules(conf)
        source = element_source(conf, args.tle_file)
        sch = Scheduler(conf, schedules=schedules or [], elements=source)
        if any(s.tune and s.enabled for s in schedules or []):
            satplan.for_command(conf, sch, source)  # the passes that the box takes, not others
    except (cfg.ConfigError, ScheduleError, satcatalog.CatalogError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    if not schedules:
        out.write("No schedules in the stations file.\n")
        return 0
    if not 0 < args.hours <= AHEAD_HOURS:
        out.write(f"error: --hours takes a number above 0, up to {AHEAD_HOURS}\n")
        return 2
    view = sch.upcoming(args.hours)
    fmt = "%Y-%m-%d %H:%M:%S"

    def show(iso: str) -> str:
        t = datetime.fromisoformat(iso)
        return (t.astimezone(UTC) if args.utc else t.astimezone()).strftime(fmt)

    rows = [["START", "END", "SCHEDULE", "STATION", "DEVICE", "DETAIL", "STATUS"]]
    for r in view["runs"]:
        detail = f"{r['satellite']} max {r['max_elevation']}°" if r["satellite"] else ""
        status = r["status"] + (f": {r['reason']}" if r["reason"] else "")
        times = [show(r["start"]), show(r["end"])[11:]]
        rows.append([*times, r["schedule"], r["station"], r["device"], detail, status])
    _table(rows, out)
    for e in view["errors"]:
        out.write(f"warning: {e}\n")
    return 0
