"""Watch a few chosen stations and get told when one goes quiet.

The network watch (sdrbox/netwatch.py) hears every DMR, TETRA and TETRAPOL
channel several radios cover. This is the short list on top of it: the cells
and repeaters an operator cares about. For each one it shows whether it is on
the air now, on which level, with how many errors, how busy, and when it was
last heard; and it raises a health problem when one that a radio is listening
to falls silent, so the existing alerts (ntfy, webhook, e-mail) go out. When it
is heard again the alert resolves by itself.

"Quiet" means a radio is listening on that frequency and the station has not
been heard for ``quiet_after`` seconds. It stays quiet until it is heard again,
also when the radio goes away or the box restarts: stationwatch-quiet.json beside
the list keeps when it was heard last. A station that no radio covers is not
an alert, because silence then says nothing: it is shown as "nobody listening".

The list is kept in /var/lib/sdrbox/stationwatch.json and managed from the
panel or with `sudo sdrbox stationwatch add`. Receive only: this reads the same network view, never voice, messages or
who is talking.

    GET  /api/stationwatch              the watched stations and their state
    POST /api/stationwatch/add          {"system": "dmr", "freq": "439.1M", "name": "..."}
    POST /api/stationwatch/remove       {"id": "dmr:439100000"}

    stationwatch:                       # optional, in the stations file
      quiet_after: 600                  # seconds of silence before a station counts as quiet
      stations:                         # ones to watch from the start
        - {system: dmr, freq: 439.1M, name: Home repeater}
"""

from __future__ import annotations

import logging
import math
import os
import threading
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from . import monitors, networks
from .extensions import Extension
from .netplan import SYSTEMS
from .units import parse_hz

log = logging.getLogger(__name__)

NAME = "stationwatch"
MAX_STATIONS = 50
MAX_NAME = 60
MAX_AVAILABLE = 200
DEFAULT_QUIET_AFTER_S = 600.0
QUIET_AFTER_RANGE = (60.0, 24 * 3600.0)
PANEL_HOURS = 24.0  # what the panel shows last-heard over
HEALTH_HOURS = 2.0  # what the health check reads; what it heard before that it remembers
LISTEN_FRESH_S = 1800.0  # a slice looked at longer ago than this is not "listening now"

ON_AIR, QUIET, NOT_LISTENING = "on air", "quiet", "nobody listening"

# Shown on the demo website (sdrbox --simulate demo): channels the made-up scene hears.
DEMO_STATIONS = (
    {"system": "dmr", "hz": 439_100_000, "name": "Home repeater"},
    {"system": "tetra", "hz": 420_112_500, "name": "Town centre"},
    {"system": "tetrapol", "hz": 391_050_000, "name": "Fire brigade (demo)"},
)


class WatchError(ValueError):
    """A watched station that cannot be kept, in words for the user."""


def entry_id(system: str, hz: float) -> str:
    return f"{system}:{round(hz)}"


def parse_entry(system: Any, freq: Any, name: Any = None) -> dict:
    """One watched station from what the panel or the stations file gives."""
    system = str(system or "").lower()
    if system not in SYSTEMS:
        raise WatchError(f"system is one of {', '.join(SYSTEMS)}")
    try:
        hz = float(parse_hz(str(freq)))
    except (TypeError, ValueError):
        raise WatchError(f"bad frequency {freq!r} (e.g. 439.1M)") from None
    if not 30e6 <= hz <= 1e9:
        raise WatchError("these networks live between 30 MHz and 1 GHz")
    label = str(name or "").strip()[:MAX_NAME]
    out: dict[str, Any] = {"system": system, "hz": round(hz)}
    if label:
        out["name"] = label
    return out


def entries_of(file: Any) -> list[dict]:
    """The stations on the list that a JsonFile holds."""
    out = []
    for raw in file.load().values():
        if isinstance(raw, dict) and raw.get("system") in SYSTEMS and "hz" in raw:
            out.append({"system": raw["system"], "hz": int(raw["hz"]), "name": raw.get("name")})
    out.sort(key=lambda e: (SYSTEMS.index(e["system"]), e["hz"]))
    return out


def _quiet_file(path: Path | None) -> Path | None:
    """Beside the list: the stations of it that are quiet."""
    return path and path.with_name(path.stem + "-quiet" + path.suffix)


def auto_label(entry: dict) -> str:
    return f"{entry['system'].upper()} {entry['hz'] / 1e6:.4f} MHz"


def _match(view: dict, system: str, hz: float) -> dict | None:
    """The heard-or-known channel of the view nearest `hz`, within one channel's width."""
    near = networks.SAME_HZ[system]
    best = None
    channels = [
        *(c for n in view["networks"] if n["system"] == system for c in n["channels"]),
        *(c for c in view["others"] if c["system"] == system),
    ]
    for c in channels:
        f = c["frequency_hz"]
        if f is None or abs(f - hz) >= near:
            continue
        if best is None or abs(f - hz) < abs(best["frequency_hz"] - hz):
            best = c
    return best


def state_of(
    entry: dict,
    view: dict,
    looks: networks.Looks,
    quiet_after: float,
    now: float,
    before: Mapping | None = None,
) -> dict:
    """One watched station judged against the current view: its state and the numbers.

    `before` is what was known of it already, because a view ends after some hours: when
    it was heard `last`, and whether it was `quiet` then."""
    system, hz = entry["system"], entry["hz"]
    ch = _match(view, system, hz)
    look_last = max((s["last"] for s in looks.at(system, hz)), default=None)
    listening = look_last is not None and now - look_last <= LISTEN_FRESH_S
    row: dict[str, Any] = {
        "id": entry_id(system, hz),
        "system": system,
        "hz": hz,
        "name": entry.get("name") or "",
        "label": entry.get("name") or auto_label(entry),
        "listening": listening,
        "frequency_hz": ch["frequency_hz"] if ch else None,
        "last": None,
        "level_db": None,
        "error_rate": None,
        "load": None,
        "encryption": None,
        "site": None,
        "role": None,
        "radios": [],
    }
    # A channel can also be in the view because another one announced it: nobody heard it then.
    heard = ch is not None and ch["state"] == networks.HEARD
    before = before or {}
    known = before.get("last")
    row["last"] = max((t for t in (known, ch["last"] if heard else None) if t), default=None)
    still = bool(before.get("quiet")) and row["last"] == known
    if ch is not None:
        read = ch.get("read_share")
        row.update(
            load=ch.get("load"),
            encryption=ch.get("encryption"),
            site=ch.get("site"),
            role=ch.get("role"),
            error_rate=None if read is None else round(1 - read, 3),
            level_db=max(
                (r["level_db"] for r in ch["radios"] if r["level_db"] is not None), default=None
            ),
            radios=[r["device"] for r in ch["radios"]],
        )
    # "Quiet" is an alert: a station that was heard before and now is not, though a
    # radio is listening. It needs a look taken at least quiet_after AFTER the last
    # time it was heard -- otherwise a station heard at the most recent look would
    # turn quiet quiet_after later even though no radio has listened to it since
    # (which happens when a network-watch round is longer than quiet_after, or a
    # schedule has borrowed the radio away).
    listened_past_last = (
        row["last"] is not None and look_last is not None and look_last - row["last"] >= quiet_after
    )
    if row["last"] is not None and now - row["last"] <= quiet_after:
        row["state"] = ON_AIR
    elif still or (listening and listened_past_last):
        # Only the station itself ends that: a radio that goes away says nothing.
        row["state"] = QUIET
    else:
        row["state"] = NOT_LISTENING
    row["says"] = _says(row)
    return row


def _says(row: dict) -> str:
    """The state in words: a radio may listen there without having settled anything yet."""
    if row["state"] == QUIET and not row["listening"]:
        return "quiet, no radio there now"
    if row["state"] == NOT_LISTENING and row["listening"]:
        return "listening" if row["last"] else "not heard yet"
    return row["state"]


def states_of(
    entries: list[dict],
    view: dict,
    looks: networks.Looks,
    quiet_after: float,
    now: float,
    before: Mapping[str, Mapping],
) -> list[dict]:
    """`state_of` for each of them; `before` by their ids."""
    return [
        state_of(e, view, looks, quiet_after, now, before.get(entry_id(e["system"], e["hz"])))
        for e in entries
    ]


def judge(
    entries: list[dict],
    view: dict,
    looks: networks.Looks,
    quiet_after: float,
    now: float,
    before: Mapping[str, Mapping] | None = None,
) -> dict:
    """The rows for the watched stations, and the heard channels not on the list yet."""
    rows = states_of(entries, view, looks, quiet_after, now, before or {})
    watched = {r["id"] for r in rows}
    available = []
    pairs = [
        *((n["id"], n["system"], c) for n in view["networks"] for c in n["channels"]),
        *((None, c["system"], c) for c in view["others"]),
    ]
    for net_id, system, c in pairs:
        if c["state"] != networks.HEARD:
            continue
        key = entry_id(system, c["frequency_hz"])
        if key in watched or any(a["id"] == key for a in available):
            continue
        where = f" {net_id}" if net_id else ""
        role = f" {c['role']}" if c.get("role") else ""
        available.append(
            {
                "id": key,
                "system": system,
                "hz": c["frequency_hz"],
                "label": f"{system.upper()}{where}{role} {c['frequency_hz'] / 1e6:.4f}",
            }
        )
    available.sort(key=lambda a: (SYSTEMS.index(a["system"]), a["hz"]))
    return {"stations": rows, "available": available[:MAX_AVAILABLE]}


def _span(seconds: float) -> str:
    minutes = seconds / 60
    if minutes < 120:
        return f"{minutes:.0f} min"
    return f"{minutes / 60:.0f} h" if minutes < 72 * 60 else f"{minutes / 1440:.0f} days"


class Memory:
    """When each watched station was heard last, and which of them are quiet since.

    The network view ends after some hours and a restart ends everything else, but a
    station that went quiet stays quiet until it is heard. So these are on the disk; the
    others are in the messages. Only the health check changes it."""

    def __init__(self, file: Any):
        self.file = file
        self._lock = threading.Lock()
        self._known = {
            key: {"last": float(row["last"]), "quiet": True}
            for key, row in file.load().items()
            if isinstance(row, dict) and isinstance(row.get("last"), (int, float))
        }

    def all(self) -> dict[str, dict]:
        with self._lock:
            return {key: dict(row) for key, row in self._known.items()}

    def note(self, row: dict) -> None:
        """Keep what `state_of` found about a station."""
        self._set(row["id"], {"last": row["last"], "quiet": row["state"] == QUIET})

    def keep(self, watched: Iterable[str]) -> None:
        """Forget the stations that are not on the list any more."""
        for key in set(self.all()) - set(watched):
            self._set(key, None)

    def _set(self, key: str, now: dict | None) -> None:
        with self._lock:
            before = self._known.pop(key, None)
            if now is not None:
                self._known[key] = now
        was, quiet = (bool(row and row["quiet"]) for row in (before, now))
        if quiet or was:
            if quiet and was and before["last"] == now["last"]:
                return  # already on the disk
            try:
                self.file.update(key, {"last": now["last"]} if quiet else None)
            except (OSError, ValueError) as exc:  # the alerts go on; a restart would forget it
                log.warning("cannot keep which watched stations are quiet: %s", exc)


class Watcher:
    """Reads the running network view for the watched stations and judges each one."""

    def __init__(self, manager: Any, file: Any, quiet_after: float, memory: Memory):
        self.manager = manager
        self.file = file
        self.quiet_after = quiet_after
        self.memory = memory

    def _netwatch(self):
        ext = getattr(self.manager, "extensions", {}).get("netwatch")
        return getattr(ext, "watch", None) if ext is not None else None

    def states(self, hours: float) -> dict:
        entries = entries_of(self.file)
        nw = self._netwatch()
        if nw is None:
            return {"netwatch": False, "stations": [], "available": []}
        view, looks, _ = nw.heard(hours)
        found = judge(entries, view, looks, self.quiet_after, time.time(), self.memory.all())
        return {"netwatch": True, **found}

    def health(self) -> list:
        """One health result per watched station; a quiet one is a FAIL (docs/station-health.md)."""
        from .health import Result

        entries, out = entries_of(self.file), []
        if self.file.problem:  # what was on the list before goes on to count
            out.append(Result("station watch", "list", "WARN", self.file.problem))
        else:
            self.memory.keep(entry_id(e["system"], e["hz"]) for e in entries)
        if not entries:
            return out
        nw, now = self._netwatch(), time.time()
        if nw is None:
            out.append(Result("station watch", "quiet", "WARN", "the network watch is off"))
            view, looks = {"networks": [], "others": []}, networks.Looks({}, str)
        else:
            view, looks, _ = nw.heard(HEALTH_HOURS)
        before = self.memory.all()
        rows = states_of(entries, view, looks, self.quiet_after, now, before)
        if nw and any(r["last"] is None and r["id"] not in before for r in rows):
            # New on the list, or the box just started: look back once as far as the panel.
            view, looks, _ = nw.heard(PANEL_HOURS)
            rows = states_of(entries, view, looks, self.quiet_after, now, before)
        for e, st in zip(entries, rows, strict=True):
            self.memory.note(st)
            device = next((s["device"] for s in looks.at(e["system"], e["hz"])), "a radio")
            listens = f"while {device} listens" if st["listening"] else None
            if st["state"] == ON_AIR:
                detail = f"{(st['frequency_hz'] or st['hz']) / 1e6:.4f} MHz heard"
                if st["level_db"] is not None:
                    detail += f", {st['level_db']:g} dB"
                if st["error_rate"]:
                    detail += f", {st['error_rate'] * 100:.0f}% errors"
                out.append(Result(st["label"], "quiet", "PASS", detail))
            elif st["state"] == QUIET:
                how = f"not heard for {_span(now - st['last'])}"
                how += f" {listens}" if listens else ", and no radio is listening there now"
                out.append(Result(st["label"], "quiet", "FAIL", how))
            else:
                never = st["last"] is None and listens
                how = f"not heard yet {listens}" if never else "no radio is listening there"
                out.append(Result(st["label"], "quiet", "PASS", how))
        return out


class StationWatch(Extension):
    name = NAME
    script = "stationwatch.js"
    page = "decode"

    def __init__(self, manager: Any, config: Any, allow_edit: bool, file_path: Any = None):
        from .userdata import JsonFile, default_file

        self.manager = manager
        self.allow_edit = allow_edit
        section = (getattr(config, "sections", None) or {}).get(NAME) or {}
        self.quiet_after = self._quiet_after(section)
        demo = bool(getattr(getattr(manager, "settings", None), "demo", False))
        # Made-up stations are not for the list that a real box, or a command, reads.
        self.file = JsonFile(
            None if demo and not file_path else default_file(f"{NAME}.json", file_path)
        )
        self._seed(section.get("stations"))
        if demo and not self.entries():
            for entry in DEMO_STATIONS:
                self.file.update(entry_id(entry["system"], entry["hz"]), dict(entry))
        self.quiet = JsonFile(_quiet_file(self.file.path))
        self.watcher = Watcher(manager, self.file, self.quiet_after, Memory(self.quiet))

    @staticmethod
    def _quiet_after(section: Any) -> float:
        try:
            value = float((section or {}).get("quiet_after", DEFAULT_QUIET_AFTER_S))
        except (TypeError, ValueError):
            return DEFAULT_QUIET_AFTER_S
        if not math.isfinite(value):  # NaN or inf would make every station quiet for ever
            return DEFAULT_QUIET_AFTER_S
        lo, hi = QUIET_AFTER_RANGE
        return min(max(value, lo), hi)

    def _seed(self, stations: Any) -> None:
        """Stations from the config section that are not on the list yet."""
        if not isinstance(stations, list):
            return
        have = self.file.load()
        for raw in stations[:MAX_STATIONS]:
            if not isinstance(raw, dict):
                continue
            try:
                entry = parse_entry(raw.get("system"), raw.get("freq"), raw.get("name"))
            except WatchError:
                continue
            key = entry_id(entry["system"], entry["hz"])
            if key not in have:
                try:
                    self.file.update(key, entry)
                except OSError as exc:  # the health check says it too
                    log.warning("%s", _cannot("change", self.file, exc))
                    return

    def entries(self) -> list[dict]:
        return entries_of(self.file)

    def attach(self, manager: Any) -> None:
        manager.health_checks.append(self.watcher.health)

    def add(self, system: Any, freq: Any, name: Any = None) -> dict:
        if len(self.entries()) >= MAX_STATIONS:
            raise WatchError(f"at most {MAX_STATIONS} stations")
        entry = parse_entry(system, freq, name)
        self.file.update(entry_id(entry["system"], entry["hz"]), entry)
        return entry

    def remove(self, key: str) -> None:
        self.file.update(str(key), None)

    def routes(self, app: Any) -> None:
        from fastapi import Body, HTTPException

        def alerts_on() -> bool:
            sections = getattr(self.manager.config, "sections", None) or {}
            raw = sections.get("alerts") or {}
            return any(raw.get(t) for t in ("ntfy", "webhook", "email"))

        @app.get("/api/stationwatch")
        def state(hours: float = PANEL_HOURS):
            found = self.watcher.states(max(0.1, min(hours, monitors.MAX_HOURS)))
            return {
                "quiet_after": self.quiet_after,
                "alerts": alerts_on(),
                "can_edit": self.allow_edit,
                "problem": self.file.problem,
                **found,
            }

        @app.post("/api/stationwatch/add")
        def add(body: dict = Body(default={})):  # noqa: B008
            if not self.allow_edit:
                raise HTTPException(403, "read-only dashboard")
            try:
                return {"added": self.add(body.get("system"), body.get("freq"), body.get("name"))}
            except WatchError as exc:
                raise HTTPException(422, str(exc)) from None
            except OSError as exc:
                raise HTTPException(409, _cannot("change", self.file, exc)) from None

        @app.post("/api/stationwatch/remove")
        def remove(body: dict = Body(default={})):  # noqa: B008
            if not self.allow_edit:
                raise HTTPException(403, "read-only dashboard")
            try:
                self.remove(str(body.get("id") or ""))
            except OSError as exc:
                raise HTTPException(409, _cannot("change", self.file, exc)) from None
            return {"removed": body.get("id")}

    def status(self) -> dict | None:
        n = len(self.entries())
        return {"watching": n} if n else None


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--stationwatch-file",
        help="where the dashboard keeps the station watch (default /var/lib/sdrbox)",
    )


def make_extension(args, config, manager) -> StationWatch:
    return StationWatch(
        manager,
        config,
        allow_edit=bool(getattr(args, "allow_edit", False)),
        file_path=getattr(args, "stationwatch_file", None),
    )


# -- CLI ------------------------------------------------------------------------------------


def add_commands(sub) -> None:
    p = sub.add_parser(NAME, help="watch chosen DMR, TETRA and TETRAPOL stations, alert when quiet")
    nsub = p.add_subparsers(dest="stationwatch_command", required=True)
    show = nsub.add_parser("show", help="the watched stations and their state")
    show.add_argument("--hours", type=float, default=PANEL_HOURS)
    show.add_argument(
        "--db", help="message database (default: the stations file's, else the box's)"
    )
    show.add_argument("--json", action="store_true")
    show.set_defaults(func=cmd_show)
    add = nsub.add_parser("add", help="watch a station")
    add.add_argument("system", choices=SYSTEMS)
    add.add_argument("freq", help="its control-channel or repeater frequency, e.g. 439.1M")
    add.add_argument("--name", help="a name to show and to put in the alert")
    add.set_defaults(func=cmd_add)
    rm = nsub.add_parser("remove", help="stop watching a station")
    rm.add_argument("id", help="its id from `stationwatch show` (system:hz)")
    rm.set_defaults(func=cmd_remove)
    for q in (show, add, rm):
        q.add_argument(
            "--file",
            help="another list than that of this box's dashboard (its --stationwatch-file)",
        )


def _cannot(do: str, file: Any, exc: OSError) -> str:
    return f"cannot {do} {file.path}: {exc.strerror or exc}"


def _hint(args, out, denied: bool) -> None:
    from .userdata import _is_root

    if denied and not args.file and os.name == "posix" and not _is_root():
        out.write("It is the list of this box's dashboard: put sudo before the command.\n")


def _open(args, out) -> tuple[Any, Any, list[dict]] | None:
    """(the stations file, the list, what is on it) for a command. None: it said why not."""
    from . import config as cfg
    from .userdata import JsonFile, box_file

    try:
        conf = cfg.load(args.config)
    except cfg.ConfigError as exc:
        out.write(f"error: {exc}\n")
        return None
    file = JsonFile(box_file(f"{NAME}.json", args.file), tell=False)
    entries = entries_of(file)
    if file.problem:
        out.write(f"error: {file.problem}\n")
        _hint(args, out, file.denied)
        return None
    return conf, file, entries


def _change(args, out, file: Any, key: str, value: dict | None) -> bool:
    try:
        file.update(key, value)
    except OSError as exc:
        out.write(f"error: {_cannot('change', file, exc)}\n")
        _hint(args, out, isinstance(exc, PermissionError))
        return False
    return True


def cmd_show(args, out) -> int:
    import json
    import sqlite3

    from . import dmr_heard, tetra, tetrapol
    from .netwatch import device_of
    from .store import Unreadable, default_path, open_to_read
    from .userdata import JsonFile

    opened = _open(args, out)
    if opened is None:
        return 2
    conf, file, entries = opened
    quiet_after = StationWatch._quiet_after((getattr(conf, "sections", None) or {}).get(NAME))
    if not entries:
        out.write("No station is being watched. Add one with `sdrbox stationwatch add`.\n")
        return 1
    raw: dict[str, dict] = {}
    path = default_path(conf, args.db)
    try:
        store = open_to_read(path)
        if store is not None:
            try:
                for name, module in (("tetra", tetra), ("dmr", dmr_heard), ("tetrapol", tetrapol)):
                    raw[name] = module.new_reader().raw(store, max(0.1, args.hours), time.time())
            finally:
                store.close()
    except Unreadable as exc:
        out.write(f"error: {exc}\n")
        if not args.db:
            out.write("Put sudo before the command.\n")
        return 2
    except sqlite3.OperationalError as exc:
        out.write(f"error: cannot open the message log {path}: {exc}\n")
        if not args.db:
            out.write("Put sudo before the command.\n")
        return 2
    from .netplan import given_plans

    view, looks = networks.build(
        raw.get("tetra"),
        raw.get("dmr"),
        device_of(conf.stations),
        given_plans(conf),
        raw.get("tetrapol"),
    )
    before = Memory(JsonFile(_quiet_file(file.path))).all()
    found = judge(entries, view, looks, quiet_after, time.time(), before)
    if args.json:
        out.write(json.dumps(found) + "\n")
        return 0
    for s in found["stations"]:
        level = f"{s['level_db']:g} dB" if s["level_db"] is not None else "-"
        err = f"{s['error_rate'] * 100:.0f}%" if s["error_rate"] is not None else "-"
        load = f"{s['load'] * 100:.0f}%" if s["load"] is not None else "-"
        out.write(
            f"{s['label']:<34} {s['says']:<25} level {level:<9} errors {err:<5} load {load:<5}"
            f" {s['id']}\n"
        )
    return 0


def cmd_add(args, out) -> int:
    opened = _open(args, out)
    if opened is None:
        return 2
    _, file, entries = opened
    try:
        entry = parse_entry(args.system, args.freq, args.name)
    except WatchError as exc:
        out.write(f"error: {exc}\n")
        return 2
    if len(entries) >= MAX_STATIONS:
        out.write(f"error: at most {MAX_STATIONS} stations\n")
        return 2
    if not _change(args, out, file, entry_id(entry["system"], entry["hz"]), entry):
        return 2
    out.write(f"watching {entry.get('name') or auto_label(entry)}\n")
    return 0


def cmd_remove(args, out) -> int:
    opened = _open(args, out)
    if opened is None:
        return 2
    _, file, entries = opened
    key = str(args.id)
    if key not in {entry_id(e["system"], e["hz"]) for e in entries}:
        out.write(
            f"error: {key} is not on the list. The last column of `sdrbox stationwatch show` has the ids.\n"
        )
        return 2
    if not _change(args, out, file, key, None):
        return 2
    out.write(f"stopped watching {key}\n")
    return 0
