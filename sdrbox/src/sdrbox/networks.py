"""One view per DMR, TETRA or TETRAPOL network, put together from what several radios heard.

The TETRA and DMR panels list channels. A network is more than that: cells or
sites, their control channels, the channels those hand out and the cells next
door. `build` joins the rows of the monitors (tetra.py, dmr_heard.py, tetrapol.py) into
that shape and says for every channel which radio hears it and how well, or
that a radio looked there in vain, or that no radio has looked yet. `targets`
turns the same view into what the planner (netplan.py) sends radios to.

A network is known by what it broadcasts: country and network code for TETRA,
model and network number for DMR Tier III, two numbers for TETRAPOL. Channels that
do not say belong to no network and are listed on their own. DMR and TETRAPOL name
their channels by number: dmr_numbers.py and tetrapol.py find the frequencies.

A network that has a control channel in the chosen bands is followed wherever it
leads: its neighbour cells or sites, their neighbours, and all the channels
they hand out, in the bands or not.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from itertools import combinations
from typing import Any

from . import dmr_numbers, tetrapol
from .monitors import BLOCK_S
from .netplan import SYSTEMS, USABLE, Band, Target

SAME_HZ = {
    "tetra": 6_250,
    "dmr": 4_500,
    "tetrapol": 4_500,
}  # nearer than this it is the same channel
MAX_CHANNELS = 300  # per network
VAIN_LOOKS = 40  # a neighbour or a guess never heard in so many looks is left alone
DEAF_LOOKS = 8  # a radio that misses a control channel this often does not hear it

HEARD, COVERED, NOT_COVERED, NO_FREQUENCY = "heard", "covered", "not covered", "no frequency"


class Looks:
    """Where radios have listened, and how often."""

    def __init__(self, seen: dict[str, list[dict]], device_of: Callable[[str], str]):
        self.by_system: dict[str, list[dict]] = {}
        for system, slices in seen.items():
            rows = []
            for s in slices:
                width = (s["high_hz"] - s["low_hz"]) / 2
                half = width * USABLE
                rows.append(
                    {
                        "device": device_of(s["station"]),
                        "system": system,
                        "freq": s["freq"],
                        "low_hz": s["freq"] - half,
                        "high_hz": s["freq"] + half,
                        "width": width,
                        "last": s["time"],
                        "scans": s["scans"],
                        "seconds": s["seconds"],
                    }
                )
            self.by_system[system] = sorted(rows, key=lambda r: -r["last"])

    def at(self, system: str, hz: float) -> list[dict]:
        """Slices that held a frequency, the newest first."""
        return [s for s in self.by_system.get(system, []) if s["low_hz"] <= hz <= s["high_hz"]]

    def seconds(self, system: str, hz: float, devices: Iterable[str]) -> float:
        """How long radios that hear a channel listened to it, the edges of a slice included."""
        return sum(
            s["seconds"]
            for s in self.by_system.get(system, [])
            if s["device"] in devices and abs(s["freq"] - hz) <= s["width"]
        )

    def last(self) -> dict[tuple[tuple[str, ...], int], float]:
        """When a search slice was visited last, for netplan.plan."""
        out: dict[tuple[tuple[str, ...], int], float] = {}
        times = {
            system: {round(r["freq"]): r["last"] for r in reversed(rows)}
            for system, rows in self.by_system.items()
        }
        for n in range(1, len(SYSTEMS) + 1):
            for systems in combinations(SYSTEMS, n):
                at = [times.get(s, {}) for s in systems]
                for hz in set(at[0]).intersection(*at[1:]):
                    out[systems, hz] = min(t[hz] for t in at)
        return out

    def view(self) -> list[dict]:
        rows = (r for rows in self.by_system.values() for r in rows)
        return [{k: v for k, v in r.items() if k != "width"} for r in rows]


def _radios(row: dict, device_of: Callable[[str], str]) -> list[dict]:
    """Who hears a channel, the strongest first. Two stations of one radio count as one."""
    out: dict[str, dict] = {}
    for station, r in row["radios"].items():
        device = device_of(station)
        had = out.get(device)
        times = r["heard"] + (had["heard"] if had else 0)
        newest = r if had is None or r["last"] >= had["last"] else had
        out[device] = {
            "device": device,
            "level_db": newest["level_db"],
            "last": newest["last"],
            "heard": times,
        }
    return sorted(out.values(), key=lambda r: -(r["level_db"] or 0))


def _load(system: str, row: dict, role: str, listened: float) -> float | None:
    """Share of a channel's time slots with calls or data, while radios listened there."""
    if not listened:
        return None
    if system == "dmr":  # two slots
        busy = sum(s for use in row["calls"].values() for s in use.values())
        return round(min(1.0, busy / listened / 2), 4)
    total, looks = row["shares"]
    if not looks:
        return None
    share = total / looks
    if role != "control":  # a traffic carrier may be off between calls
        share = min(share, total * BLOCK_S / listened)
    return round(share, 4)


def _heard(system: str, row: dict, role: str, site: Any, looks: Looks, device_of) -> dict:
    radios = _radios(row, device_of)
    listened = looks.seconds(system, row["frequency_hz"], {r["device"] for r in radios})
    ch = {
        "system": system,
        "frequency_hz": row["frequency_hz"],
        "role": role,
        "site": site,
        "state": HEARD,
        "encryption": row.get("encryption"),
        "colour_code": row.get("colour_code"),
        "first": row["first"],
        "last": row["last"],
        "heard": row["heard"],
        "radios": radios,
        "listened_s": round(listened, 1),
        "read_share": row.get("read_share"),
        "load": _load(system, row, role, listened),
        "handed_out": 0,
        "hands_out": sum(row["granted"].values()),
    }
    if system == "tetrapol":
        ch["traffic_share"] = row["traffic_share"]
        ch["scrambling_code"] = row["scrambling_code"]
    elif system == "tetra":
        ch["traffic_share"] = row["traffic_share"]
    else:
        ch["calls"] = {
            slot: {kind: round(s, 1) for kind, s in use.items()}
            for slot, use in sorted(row["calls"].items())
        }
        ch["kind"] = row["trunking"] or row["type"]
        ch["makers"] = row["makers"]
    return ch


def _announced(system: str, hz: float | None, role: str, site: Any, looks: Looks, **more) -> dict:
    """A channel that a control channel named and nobody has heard."""
    ch = {
        "system": system, "frequency_hz": hz, "role": role, "site": site, "encryption": None,
        "radios": [], "handed_out": 0, **more,
    }  # fmt: skip
    if hz is None:
        return {**ch, "state": NO_FREQUENCY}
    been = looks.at(system, hz)
    ch["looks"] = sum(s["scans"] for s in been)
    if been:
        ch["looked"] = {"device": been[0]["device"], "time": been[0]["last"]}
    return {**ch, "state": COVERED if been else NOT_COVERED}


class _Network:
    def __init__(self, system: str, name: str, **facts):
        self.system, self.facts = system, {"system": system, "id": name, **facts}
        self.sites: dict[Any, dict] = {}
        self.channels: list[dict] = []
        self.names: dict[Any, set] = {}  # site -> neighbours it announces

    def site(self, key: Any, **facts) -> dict:
        site = self.sites.setdefault(key, {"id": key, "heard": False})
        site.update({k: v for k, v in facts.items() if v is not None})
        return site

    def near(self, hz: float | None) -> dict | None:
        if hz is None:
            return None
        close = [
            c
            for c in self.channels
            if c["frequency_hz"] is not None and abs(c["frequency_hz"] - hz) < SAME_HZ[self.system]
        ]
        return min(close, key=lambda c: abs(c["frequency_hz"] - hz)) if close else None

    def _sites(self) -> list[dict]:
        """Each site with its control channel, and who announces whom."""
        controls: dict[Any, dict] = {}
        for ch in self.channels:
            if ch["role"] == "control":
                had = controls.get(ch["site"])
                if had is None or (had["state"] != HEARD and ch["state"] == HEARD):
                    controls[ch["site"]] = ch
        out = []
        for key in sorted(self.sites, key=lambda k: (k is None, k)):
            ch = controls.get(key) or {}
            out.append(
                {
                    **self.sites[key],
                    "frequency_hz": ch.get("frequency_hz"),
                    "number": ch.get("number"),
                    "state": ch.get("state"),
                    "last": ch.get("last") if ch.get("state") == HEARD else None,
                    "names": sorted(self.names.get(key, ())),
                    "named_by": sorted(k for k, near in self.names.items() if key in near),
                }
            )
        return out

    def view(self) -> dict:
        self.channels.sort(key=lambda c: (c["frequency_hz"] is None, c["frequency_hz"] or 0))
        heard = [c for c in self.channels if c["state"] == HEARD]
        return {
            **self.facts,
            "sites": self._sites(),
            "channels": [
                {**c, "given_up": True} if given_up(c) else c for c in self.channels[:MAX_CHANNELS]
            ],
            "heard": len(heard),
            "gaps": sum(c["state"] == NOT_COVERED for c in self.channels),
            "last": max((c["last"] for c in heard), default=None),
            "radios": sorted({r["device"] for c in heard for r in c["radios"]}),
        }


def _tetra(rows: list[dict], looks: Looks, device_of) -> tuple[list[_Network], list[dict]]:
    nets: dict[str, _Network] = {}
    others = []

    def network(name: str, country: str | None = None) -> _Network:
        net = nets.setdefault(name, _Network("tetra", name, country=None, security=[]))
        net.facts["country"] = net.facts["country"] or country
        return net

    for r in rows:
        main = r["frequency_hz"] if r["main_carrier"] else r["cell_hz"]
        role = "control" if r["main_carrier"] else "traffic"
        ch = _heard("tetra", r, role, main, looks, device_of)
        if not r["network"]:
            others.append(ch)
            continue
        net = network(r["network"], r["country"])
        net.channels.append(ch)
        if r["security"] and r["security"] not in net.facts["security"]:
            net.facts["security"].append(r["security"])
        if main:
            heard = {"heard": True} if r["main_carrier"] else {}
            net.site(main, location_area=r["location_area"], **heard)
    for r in rows:  # what they announce, once every carrier heard is in its place
        if not r["network"]:
            continue
        main = r["frequency_hz"] if r["main_carrier"] else r["cell_hz"]
        net = nets[r["network"]]
        if main and net.near(main) is None:  # a traffic carrier names its control channel
            net.channels.append(_announced("tetra", main, "control", main, looks, last=r["last"]))
        for hz, times in r["granted"].items():
            if (ch := net.near(hz)) is None:
                ch = _announced("tetra", hz, "traffic", main, looks, last=r["last"])
                net.channels.append(ch)
            ch["handed_out"] += times
        for hz, n in r["neighbours"].items():
            net = network(n["network"] or r["network"])
            if net.near(hz) is None:
                net.channels.append(
                    _announced("tetra", hz, "control", hz, looks, last=r["last"], neighbour=True)
                )
            load = None if n["load"] == "unknown" else n["load"]
            net.site(hz, location_area=n["location_area"], load=load)
            if main and net is nets[r["network"]] and hz != main:
                net.names.setdefault(main, set()).add(hz)
    return list(nets.values()), others


def _number(ch: dict, number: int, place: dict | None) -> None:
    """Note the number of a channel, and how its frequency is known."""
    ch["number"] = number
    if place:
        ch["number_by"] = place["by"]
        if "calls" in place:
            ch["number_calls"] = place["calls"]


def _dmr(
    rows: list[dict], looks: Looks, device_of, plans: Mapping | None
) -> tuple[list[_Network], list[dict]]:
    nets: dict[tuple, _Network] = {}
    others = []
    numbers = dmr_numbers.places(rows, plans)

    def network(code: dict) -> _Network:
        key = (code["model"], code["net"])
        name = f"{code['net']} ({code['model']})"
        return nets.setdefault(key, _Network("dmr", name, model=code["model"], net=code["net"]))

    for r in rows:
        role = "control" if r["control_channel"] else "traffic"
        code = r["system"]
        ch = _heard("dmr", r, role, code["site"] if code else None, looks, device_of)
        if code is None:
            others.append(ch)
            continue
        net = network(code)
        net.channels.append(ch)
        net.site(code["site"], heard=True)
    for key, found in numbers.items():
        nets[key].facts["numbers"] = found.view()
        for number, place in found.places.items():
            if ch := nets[key].near(place["frequency_hz"]):
                _number(ch, number, place)
    for r in rows:
        if not r["system"]:
            continue
        net, own = network(r["system"]), r["system"]["site"]
        found = numbers[r["system"]["model"], r["system"]["net"]]
        for number, times in r["granted"].items():
            hz = found.hz(number)
            ch = net.near(hz) or next((c for c in net.channels if c.get("number") == number), None)
            if ch is None:
                ch = _announced("dmr", hz, "traffic", own, looks, last=r["last"])
                net.channels.append(ch)
            _number(ch, number, found.places.get(number))
            ch["handed_out"] += times
        for (model, code, site), n in r["neighbours"].items():
            other = network({"model": model, "net": code})
            hz = found.hz(n["channel"])
            known = other.near(hz) or any(
                c["site"] == site and c["role"] == "control" for c in other.channels
            )
            if not known:
                ch = _announced("dmr", hz, "control", site, looks, last=r["last"], neighbour=True)
                if n["channel"]:
                    _number(ch, n["channel"], found.places.get(n["channel"]))
                other.channels.append(ch)
            other.site(site, online=n["online"])
            if other is net and site != own:
                net.names.setdefault(own, set()).add(site)
    return list(nets.values()), others


def _tetrapol(rows: list[dict], looks: Looks, device_of) -> tuple[list[_Network], list[dict]]:
    """TETRAPOL: cells say who they are, traffic channels do not. One of those belongs to the
    cell that hands out its number, or that says it keeps the channel for data."""
    nets: dict[str, _Network] = {}
    cells = [r for r in rows if r["network"] and r["site"]]
    cells.sort(key=lambda r: -r["last"])
    rest = [r for r in rows if not (r["network"] and r["site"])]
    traffic = [(r["frequency_hz"], code) for r in rest for code in r["codes"]]
    for r in cells:
        net = nets.setdefault(r["network"], _Network("tetrapol", r["network"]))
        ch = _heard("tetrapol", r, "control", r["site"], looks, device_of)
        ch["encryption"] = tetrapol.encryption(r["marked"])
        net.channels.append(ch)
        net.site(r["site"], location_area=r["location_area"], simulcast=r["simulcast"], heard=True)
    taken: set[int] = set()
    for name, net in nets.items():
        mine = [r for r in cells if r["network"] == name]
        handed = {key for r in mine for key in r["granted"]}
        handed |= {(number, code) for r in mine for number, code, _ in r["own"]}
        near = {n for r in mine for n in r["neighbours"]}
        # Cells announce those of their own network, so only these are candidates.
        controls = [r["frequency_hz"] for r in mine]
        rule = tetrapol.numbering(handed, near, controls, traffic)
        named = {n for n, _ in handed} | near
        if named:
            net.facts["numbers"] = {
                "named": len(named),
                "placed": len(named) if rule else 0,
                "rule": {"step_hz": rule.step_hz, "fits": rule.fits} if rule else None,
                "disputed": [],
            }
        _tetrapol_names(net, mine, rest, taken, rule, looks, device_of)
    others = []
    for r in rest:
        if r["kind"] and r["frequency_hz"] not in taken:  # without one it may be another system
            role = "control" if r["kind"] == "control" else "traffic"
            ch = _heard("tetrapol", r, role, None, looks, device_of)
            others.append({**ch, "use": "data"} if r["kind"] == "data" else ch)
    return list(nets.values()), others


def _tetrapol_names(
    net: _Network,
    cells: list[dict],
    rest: list[dict],
    taken: set[int],
    rule: tetrapol.Numbering | None,
    looks: Looks,
    device_of,
) -> None:
    """The channels that the cells of a network name by number: heard, or announced only."""
    by_rule = {"by": ["rule"]} if rule else None

    def find(number: int) -> tuple[int | None, dict | None]:
        hz = rule.hz(number) if rule else None
        had = net.near(hz) or next((c for c in net.channels if c.get("number") == number), None)
        return hz, had

    def add(hz: int | None, role: str, site: str, last: float, **more) -> dict:
        near = (x for x in rest if hz and abs(x["frequency_hz"] - hz) < SAME_HZ["tetrapol"])
        # One without a kind repeats a frame that nobody can read: a cell never does.
        if heard := next((x for x in near if x["kind"] or role == "traffic"), None):
            taken.add(heard["frequency_hz"])
            ch = {**_heard("tetrapol", heard, role, site, looks, device_of), **more}
        else:
            ch = _announced("tetrapol", hz, role, site, looks, last=last, **more)
        net.channels.append(ch)
        return ch

    for r in cells:
        for (number, _, use), times in r["own"].items():
            hz, ch = find(number)
            if ch is None:
                ch = add(hz, "traffic", r["site"], r["last"])
            if ch["role"] == "traffic":
                ch["use"] = "data" if use == "data" else "more control"
            _number(ch, number, by_rule)
            ch["named"] = ch.get("named", 0) + times
    marked = [(key, n) for r in cells for key, n in r["marked"].items()]
    for r in cells:
        for (number, _), times in r["granted"].items():
            hz, ch = find(number)
            if ch is None:
                ch = add(hz, "traffic", r["site"], r["last"])
                own = {key: n for key, n in marked if key[0] == number}
                ch["encryption"] = tetrapol.encryption(own)
            _number(ch, number, by_rule)
            ch["handed_out"] += times
    for r in cells:
        for number, times in r["neighbours"].items():
            hz, ch = find(number)
            if ch is None:
                site = f"channel {number}"
                ch = add(hz, "control", site, r["last"], neighbour=True)
                net.site(site, **({"heard": True} if ch["state"] == HEARD else {}))
            _number(ch, number, by_rule)
            ch["named"] = ch.get("named", 0) + times
            if ch["role"] == "control" and ch["site"] != r["site"]:
                net.names.setdefault(r["site"], set()).add(ch["site"])


def build(
    tetra: dict | None,
    dmr: dict | None,
    device_of: Callable[[str], str],
    plans: Mapping | None = None,
    pol: dict | None = None,
) -> tuple[dict, Looks]:
    """The combined view of what monitors.Heard.raw gave for TETRA, DMR and TETRAPOL (`pol`).
    `plans`: your own lists of DMR channel numbers (netplan.Conf)."""
    found = {"tetra": tetra or {}, "dmr": dmr or {}, "tetrapol": pol or {}}
    looks = Looks({name: raw.get("seen", []) for name, raw in found.items()}, device_of)
    nets, others = _tetra(found["tetra"].get("rows", []), looks, device_of)
    more, rest = _dmr(found["dmr"].get("rows", []), looks, device_of, plans)
    third, left = _tetrapol(found["tetrapol"].get("rows", []), looks, device_of)
    views = [n.view() for n in [*nets, *more, *third]]
    views.sort(key=lambda n: (SYSTEMS.index(n["system"]), n["last"] is None, n["id"]))
    others = sorted([*others, *rest, *left], key=lambda c: c["frequency_hz"])
    view = {
        "networks": views,
        "others": others[:MAX_CHANNELS],
        "scans": sum(raw.get("scans", 0) for raw in found.values()),
        "capped": any(raw.get("capped", False) for raw in found.values())
        or len(others) > MAX_CHANNELS,
    }
    return view, looks


def summary(net: dict) -> dict:
    """How complete the view of a network is, in counts: no name, no frequency."""
    controls = [c for c in net["channels"] if c["role"] == "control"]
    controls = {c["site"]: c for c in sorted(controls, key=lambda c: c["state"] == HEARD)}
    named = {s for site in net["sites"] for s in site["names"]}
    named |= {c["site"] for c in net["channels"] if c.get("neighbour")}
    states = [controls[s]["state"] if s in controls else NO_FREQUENCY for s in named]
    out = {
        "system": net["system"],
        "sites": len(net["sites"]),
        "sites_heard": sum(s["heard"] for s in net["sites"]),
        "announced": {
            "all": len(named),
            "heard": states.count(HEARD),
            "in_vain": states.count(COVERED),
            "not_looked": states.count(NOT_COVERED),
            "no_frequency": states.count(NO_FREQUENCY),
        },
        "channels_heard": net["heard"],
        "handed_out": sum(bool(c["handed_out"]) for c in net["channels"]),
        "security": len(net.get("security") or []),
        "numbers": None,
    }
    if numbers := net.get("numbers"):
        placed = [c for c in net["channels"] if c.get("number_by")]
        by: dict[str, int] = {}
        for c in placed:
            by[c["number_by"][0]] = by.get(c["number_by"][0], 0) + 1
        out["numbers"] = {
            "named": numbers["named"],
            "placed": numbers["placed"],
            "confirmed": sum(c["state"] == HEARD for c in placed),
            "disputed": len(numbers["disputed"]),
            "by": by,
        }
    return out


def _label(net: dict | None, ch: dict) -> str:
    where = f"{ch['frequency_hz'] / 1e6:.4f}"
    if net is None:
        return f"{ch['system'].upper()} {where}"
    return f"{net['system'].upper()} {net['id']} {ch['role']} {where}"


def _deaf(looks: Looks, ch: dict) -> frozenset[str]:
    """Radios that listened where a control channel, always on the air, was heard by others."""
    times: dict[str, int] = {}
    for s in looks.at(ch["system"], ch["frequency_hz"]):
        times[s["device"]] = times.get(s["device"], 0) + s["scans"]
    hear = {r["device"] for r in ch["radios"]}
    return frozenset(d for d, n in times.items() if n >= DEAF_LOOKS and d not in hear)


def _in_bands(ch: dict, bands: tuple[Band, ...]) -> bool:
    hz = ch["frequency_hz"]
    return not bands or any(ch["system"] in b.systems and b.low <= hz <= b.high for b in bands)


def given_up(ch: dict) -> bool:
    """A neighbour out of reach, or a wrong guess: a search still passes by."""
    guess = ch.get("neighbour") or ch.get("number_by") == ["rule"]
    return ch["state"] == COVERED and bool(guess) and ch["looks"] >= VAIN_LOOKS


def _named_once(ch: dict) -> bool:
    """A channel that a single message named and nobody has heard. Its number may be wrong: of
    65,536 broken messages, one passes a check of 16 bits."""
    return ch["state"] != HEARD and ch["handed_out"] + ch.get("named", 0) == 1


def targets(
    view: dict, looks: Looks, bands: Iterable[Band] = (), follow: bool = True
) -> list[Target]:
    """What the planner should send radios to: control channels first, then the newest.

    Channels in `bands`, and with `follow` every channel of a network that has a control
    channel there. Without it only the traffic channels those control channels hand out.
    One outside of `bands` takes a slice of its own, so it has to be named twice."""
    bands = tuple(bands)
    found: list[tuple[int, float, Target]] = []
    every: Iterable[tuple[dict | None, dict]] = [
        *((n, c) for n in view["networks"] for c in n["channels"]),
        *((None, c) for c in view["others"]),
    ]
    known = [(net, ch) for net, ch in every if ch["frequency_hz"] is not None]
    inside = {
        (net["system"], net["id"], ch["site"])
        for net, ch in known
        if net and ch["role"] == "control" and ch["state"] == HEARD and _in_bands(ch, bands)
    }
    led = {(system, name) for system, name, _ in inside}
    for net, ch in known:
        heard = ch["state"] == HEARD
        if follow:
            sent = net and (net["system"], net["id"]) in led
        else:
            sent = (
                ch["role"] == "traffic" and net and (net["system"], net["id"], ch["site"]) in inside
            )
        if given_up(ch) or not (_in_bands(ch, bands) or (sent and not _named_once(ch))):
            continue
        kind = "control" if heard and ch["role"] == "control" else "channel"
        levels = {r["device"]: r["level_db"] for r in ch["radios"] if r["level_db"] is not None}
        target = Target(
            ch["system"],
            ch["frequency_hz"],
            kind if heard else "announced",
            _label(net, ch),
            levels,
            _deaf(looks, ch) if kind == "control" else frozenset(),
            bool(ch.get("hands_out")),
        )
        found.append((kind != "control", -(ch["last"] or 0), target))
    found.sort(key=lambda f: f[:2])
    return [t for _, _, t in found]
