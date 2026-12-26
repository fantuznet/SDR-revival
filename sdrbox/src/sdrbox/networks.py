"""One view per DMR or TETRA network, put together from what several radios heard.

The TETRA and DMR panels list channels. A network is more than that: cells or
sites, their control channels, the channels those hand out and the cells next
door. `build` joins the rows of both monitors (tetra.py, dmr_heard.py) into
that shape and says for every channel which radio hears it and how well, or
that a radio looked there in vain, or that no radio has looked yet. `targets`
turns the same view into what the planner (netplan.py) sends radios to.

A network is known by what it broadcasts: country and network code for TETRA,
model and network number for DMR Tier III. Channels that do not say belong to
no network and are listed on their own.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from .netplan import USABLE, Band, Target

SAME_HZ = {"tetra": 6_250, "dmr": 4_500}  # nearer than this it is the same channel
MAX_CHANNELS = 300  # per network
VAIN_LOOKS = 40  # an announced neighbour never heard in so many looks is left alone
DEAF_LOOKS = 8  # a radio that misses a control channel this often does not hear it

HEARD, COVERED, NOT_COVERED, NO_FREQUENCY = "heard", "covered", "not covered", "no frequency"


class Looks:
    """Where radios have listened, and how often."""

    def __init__(self, seen: dict[str, list[dict]], device_of: Callable[[str], str]):
        self.by_system: dict[str, list[dict]] = {}
        for system, slices in seen.items():
            rows = []
            for s in slices:
                half = (s["high_hz"] - s["low_hz"]) / 2 * USABLE
                rows.append(
                    {
                        "device": device_of(s["station"]),
                        "system": system,
                        "freq": s["freq"],
                        "low_hz": s["freq"] - half,
                        "high_hz": s["freq"] + half,
                        "last": s["time"],
                        "scans": s["scans"],
                    }
                )
            self.by_system[system] = sorted(rows, key=lambda r: -r["last"])

    def at(self, system: str, hz: float) -> list[dict]:
        """Slices that held a frequency, the newest first."""
        return [s for s in self.by_system.get(system, []) if s["low_hz"] <= hz <= s["high_hz"]]

    def last(self) -> dict[tuple[tuple[str, ...], int], float]:
        """When a search slice was visited last, for netplan.plan."""
        out: dict[tuple[tuple[str, ...], int], float] = {}
        times = {
            system: {round(r["freq"]): r["last"] for r in reversed(rows)}
            for system, rows in self.by_system.items()
        }
        for system, at in times.items():
            for hz, last in at.items():
                out[(system,), hz] = last
        for hz in times.get("tetra", {}).keys() & times.get("dmr", {}).keys():
            out[("tetra", "dmr"), hz] = min(times["tetra"][hz], times["dmr"][hz])
        return out

    def view(self) -> list[dict]:
        return [r for rows in self.by_system.values() for r in rows]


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


def _heard(system: str, row: dict, role: str, site: Any, device_of) -> dict:
    ch = {
        "system": system,
        "frequency_hz": row["frequency_hz"],
        "role": role,
        "site": site,
        "state": HEARD,
        "encryption": row["encryption"],
        "colour_code": row["colour_code"],
        "first": row["first"],
        "last": row["last"],
        "heard": row["heard"],
        "radios": _radios(row, device_of),
        "handed_out": 0,
        "hands_out": sum(row["granted"].values()),
    }
    if system == "tetra":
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

    def view(self) -> dict:
        self.channels.sort(key=lambda c: (c["frequency_hz"] is None, c["frequency_hz"] or 0))
        heard = [c for c in self.channels if c["state"] == HEARD]
        return {
            **self.facts,
            "sites": [self.sites[k] for k in sorted(self.sites, key=str)],
            "channels": self.channels[:MAX_CHANNELS],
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
        ch = _heard("tetra", r, "control" if r["main_carrier"] else "traffic", main, device_of)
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
    return list(nets.values()), others


def _dmr(rows: list[dict], looks: Looks, device_of) -> tuple[list[_Network], list[dict]]:
    nets: dict[tuple, _Network] = {}
    others = []

    def network(code: dict) -> _Network:
        key = (code["model"], code["net"])
        name = f"{code['net']} ({code['model']})"
        return nets.setdefault(key, _Network("dmr", name, model=code["model"], net=code["net"]))

    for r in rows:
        role = "control" if r["control_channel"] else "traffic"
        code = r["system"]
        ch = _heard("dmr", r, role, code["site"] if code else None, device_of)
        if code is None:
            others.append(ch)
            continue
        net = network(code)
        net.channels.append(ch)
        net.site(code["site"], heard=True)
    plans: dict[tuple, dict[int, int]] = {}
    for r in rows:
        if r["system"]:
            key = (r["system"]["model"], r["system"]["net"])
            plans.setdefault(key, {}).update(r["plan"])
    for r in rows:
        if not r["system"]:
            continue
        net = network(r["system"])
        plan = plans[r["system"]["model"], r["system"]["net"]]
        for number, times in r["granted"].items():
            hz = plan.get(number)
            ch = net.near(hz) or next((c for c in net.channels if c.get("number") == number), None)
            if ch is None:
                site = r["system"]["site"]
                ch = _announced("dmr", hz, "traffic", site, looks, last=r["last"])
                net.channels.append(ch)
            ch["number"] = number
            ch["handed_out"] += times
        for (model, number, site), n in r["neighbours"].items():
            other = network({"model": model, "net": number})
            hz = plan.get(n["channel"]) if n["channel"] else None
            known = other.near(hz) or any(c["site"] == site for c in other.channels)
            if not known:
                more = {"number": n["channel"]} if n["channel"] else {}
                other.channels.append(
                    _announced("dmr", hz, "control", site, looks, last=r["last"],
                               neighbour=True, **more)
                )  # fmt: skip
            other.site(site, online=n["online"])
    return list(nets.values()), others


def build(
    tetra: dict | None, dmr: dict | None, device_of: Callable[[str], str]
) -> tuple[dict, Looks]:
    """The combined view of what monitors.Heard.raw gave for both systems."""
    found = {"tetra": tetra or {}, "dmr": dmr or {}}
    looks = Looks({name: raw.get("seen", []) for name, raw in found.items()}, device_of)
    nets, others = _tetra(found["tetra"].get("rows", []), looks, device_of)
    more, rest = _dmr(found["dmr"].get("rows", []), looks, device_of)
    views = [n.view() for n in [*nets, *more]]
    views.sort(key=lambda n: (n["system"] != "tetra", n["last"] is None, n["id"]))
    others = sorted([*others, *rest], key=lambda c: c["frequency_hz"])
    view = {
        "networks": views,
        "others": others[:MAX_CHANNELS],
        "scans": sum(raw.get("scans", 0) for raw in found.values()),
        "capped": any(raw.get("capped", False) for raw in found.values())
        or len(others) > MAX_CHANNELS,
    }
    return view, looks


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


def targets(view: dict, looks: Looks, bands: Iterable[Band] = ()) -> list[Target]:
    """What the planner should send radios to: control channels first, then the newest.

    Only channels in `bands`, and traffic channels that a control channel there hands out."""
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
    for net, ch in known:
        heard = ch["state"] == HEARD
        sent = net and ch["role"] == "traffic" and (net["system"], net["id"], ch["site"]) in inside
        if not sent and not _in_bands(ch, bands):
            continue
        if not heard and ch.get("neighbour") and ch.get("looks", 0) >= VAIN_LOOKS:
            continue  # a cell out of reach: a search still passes by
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
