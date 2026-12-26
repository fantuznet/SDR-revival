"""What the rules say here and across the next border, as JSON and as text.

Used by `sdrdsp country`, `sdrdsp tx-bands` and the dashboard's panel. Nothing
here decides about transmitting: sdrdsp.bands does, and this shows its limits.
"""

from __future__ import annotations

import itertools

from .. import bands as tx
from .. import site
from ..units import distance
from . import (
    Band,
    Channel,
    Country,
    channels_of,
    covering,
    known,
    load,
    region_channels,
    region_of,
    watts,
)
from .where import Where, locate, part_name

ACROSS = 3  # how many neighbouring countries with other rules are compared
FAR_KM = 50.0  # the text leaves out borders farther than this, except the next one


def _row(row: Band, cls: str) -> dict:
    out = {"name": row.name, "low": row.low, "high": row.high, "status": row.status}
    out["power"] = row.power[cls]
    if len(row.modes_for(cls)) < 3:
        out["modes"] = list(row.modes_for(cls))
    if row.width:
        out["width"] = row.width
    if row.widths:
        out["widths"] = dict(row.widths)
    if row.wide:
        out["wide"] = {"over": row.wide.over, "power": row.wide.power}
    if row.partly:
        out["partly"] = True
    if row.note:
        out["note"] = row.note
    if row.since:
        out["from"] = row.since.isoformat()
    if row.until:
        out["until"] = row.until.isoformat()
    return out


def _layer(layer: tx.Layer) -> dict:
    c = layer.country
    lic = c.licence(layer.cls)
    return {
        "country": c.code,
        "name": c.name,
        "class": layer.cls,
        "class_name": lic.name if lic else layer.cls,
        "rows": [_row(r, layer.cls) for r in c.rows(layer.cls)],
    }


def _where(where: Where | None) -> dict | None:
    if where is None:
        return None
    return {
        "country": where.code,
        "name": where.name,
        "listening": site.country_there(where),  # whose frequencies count there, at sea as well
        "area": where.area,
        "area_name": part_name(where.area),
        "also": list(where.also),
        "borders": [
            {"country": b.code, "name": b.name, "km": b.km, "bearing": b.bearing}
            for b in where.borders
        ],
    }


def _channels(iso: str) -> tuple[Channel, ...]:
    c = covering(iso)
    return channels_of(c) if c else region_channels(region_of(iso))


def channels_json(iso: str, name: str) -> dict:
    """The calling and emergency frequencies of a place, with their sources.
    A country without a file has those of its ITU region."""
    c = covering(iso)
    rows, sources = [], []
    for r in _channels(iso):
        source = {**r.source, "read": r.read}
        if source not in sources:
            sources.append(source)
        rows.append({"freq": r.freq, "name": r.name, "mode": r.mode, "kind": r.kind,
                     "source": sources.index(source)})  # fmt: skip
    return {
        "country": c.code if c else iso,
        "name": c.name if c else name,
        "listening": c.listening if c else "",
        "rows": rows,
        "sources": sources,
    }


def channels_near(limits: tx.Limits) -> list[dict]:
    """What sdrbox keeps its beacons off: the channels of the country the station
    stands in, at a border also those of the other side."""
    codes = limits.where.codes if limits.where else (limits.stands.country.code,)
    out: dict[tuple[int, str], dict] = {}
    for iso in codes:
        name = covering(iso).name
        for r in _channels(iso):
            row = {"freq": r.freq, "low": r.low, "high": r.high, "name": r.name,
                   "mode": r.mode, "kind": r.kind, "country": name}  # fmt: skip
            out.setdefault((r.freq, r.kind), row)
    return list(out.values())


def prefix(limits: tx.Limits) -> str | None:
    """What goes in front of the call where the station stands; None at home."""
    return limits.prefixes[0] if limits.prefixes else None


def limits_json(limits: tx.Limits) -> dict:
    v = limits.visitor
    stands = limits.stands.country
    return {
        "limits": limits.text,
        "where": _where(limits.where),
        "visiting": v is not None,
        "prefix": prefix(limits),
        "prefixes": list(limits.prefixes),
        "needs_district": bool(v and v.needs_digit and prefix(limits) == v.prefix),
        "visitor_note": v.note if v else "",
        "unattended": limits.stands.country.unattended,
        "gps": limits.gps,
        "licences": tx.licences(),
        "coming": [_row(b, limits.stands.cls) for b in stands.coming(limits.stands.cls)],
        "clock": " ".join(x.country.doubt for x in limits.layers if x.country.doubt),
        "layers": [_layer(x) for x in limits.layers],
        "stands": limits.layers.index(limits.stands),  # the layer of the country it is in
    }


def country_json(code: str) -> dict:
    """Everything a country file says."""
    c = load(code)
    return {
        "country": c.code,
        "name": c.name,
        "itu_region": c.itu_region,
        "covers": list(c.covers),
        "regulator": c.regulator,
        "checked": c.checked,
        "builtin": c.builtin,
        "sources": [{k: str(v) for k, v in s.items()} for s in c.sources],
        "licences": [
            {"id": f"{c.code}-{x.id}", "name": x.name, "cept": x.cept, "calls": x.calls}
            for x in c.licences
        ],
        "visitors": [
            {"cept": v.cept, "as": v.cls, "prefix": v.prefix, "areas": v.areas, "note": v.note}
            for v in c.visitors
        ],
        "unattended": c.unattended,
        "districts": {p: [part_name(x) or x for x in parts] for p, parts in c.districts.items()},
        "bands": [
            {
                "name": b.name,
                "low": b.low,
                "high": b.high,
                "status": b.status,
                "power": b.power,
                "modes": list(b.modes),
                "class_modes": {k: list(m) for k, m in b.class_modes.items()},
                "width": b.width,
                "widths": dict(b.widths),
                "wide": {"over": b.wide.over, "power": b.wide.power} if b.wide else None,
                "partly": b.partly,
                "note": b.note,
                "from": b.since.isoformat() if b.since else None,
                "until": b.until.isoformat() if b.until else None,
            }
            for b in c.bands
        ],
        "channels": channels_json(c.code, c.name),
    }


def _side(limits: tx.Limits | None, low: int, high: int) -> dict | None:
    """What a side allows in a range: the power of the country the station is in."""
    if not limits or not any(a <= low and high <= b for a, b in limits.segments):
        return None
    layer = limits.stands
    row = layer.rows(low, high)[0]
    out = {"name": row.name, "power": row.power[layer.cls], "modes": list(row.modes_for(layer.cls))}
    if row.width:
        out["width"] = row.width
    if row.widths:
        out["widths"] = dict(row.widths)
    if row.wide:
        out["wide"] = {"over": row.wide.over, "power": row.wide.power}
    return out


EIRP_PER_ERP = 1.64  # 0 dBd is 2.15 dBi


def as_eirp(erp: str) -> str:
    """ "1 W ERP" -> "1.64 W EIRP": the same transmission, counted from an
    isotropic antenna instead of a dipole."""
    return f"{float(f'{watts(erp)[0] * EIRP_PER_ERP:.3g}'):.10g} W EIRP"


def _change(a: str, b: str) -> str:
    """From power a to power b: "more there", "less there", "power" when one is
    the transmitter's and the other the antenna's, or "same"."""
    (wa, ka), (wb, kb) = watts(a), watts(b)
    if {ka, kb} == {"ERP", "EIRP"}:
        wa, wb = (w * EIRP_PER_ERP if k == "ERP" else w for w, k in ((wa, ka), (wb, kb)))
    elif ka != kb:
        return "power"
    return "same" if abs(wa - wb) < 0.02 * wa else "more there" if wb > wa else "less there"


def compare(here: tx.Limits | None, there: tx.Limits | None) -> list[dict]:
    """What two places allow this licence, side by side in ascending order. A
    row's kind is "same" or how the second place differs. None: nothing there.
    Where one side counts ERP and the other EIRP, `as_eirp` makes them comparable."""
    sides = [x for x in (here, there) if x]
    edges = {e for lim in sides for x in lim.layers for r in x.country.bands
             for e in (r.low, r.high)}  # fmt: skip
    edges |= {e for lim in sides for s in lim.segments for e in s}
    out: list[dict] = []
    marks = sorted(edges)
    for low, high in itertools.pairwise(marks):
        a, b = _side(here, low, high), _side(there, low, high)
        if a is None and b is None:
            continue
        kind = "signals"
        if a is None or b is None:
            kind = "only there" if a is None else "only here"
        elif (change := _change(a["power"], b["power"])) != "same":
            kind = change
        elif {**a, "power": "", "name": ""} == {**b, "power": "", "name": ""}:
            kind = "same"
        if a and b and {watts(s["power"])[1] for s in (a, b)} == {"ERP", "EIRP"}:
            erp = a if watts(a["power"])[1] == "ERP" else b
            erp["as_eirp"] = as_eirp(erp["power"])
        name = (a or b).pop("name")
        if b:
            b.pop("name", None)
        item = {"name": name, "low": low, "high": high, "kind": kind, "here": a, "there": b}
        last = out[-1] if out else None
        if (
            last
            and last["high"] == low
            and {**last, "low": 0, "high": 0}
            == {
                **item,
                "low": 0,
                "high": 0,
            }
        ):
            last["high"] = high
        else:
            out.append(item)
    return out


def visit_json(licence: str, here: tx.Limits | None, iso: str, name: str) -> dict:
    """What a licence may do in another country, next to what it may do here."""
    c = covering(iso)
    out = {"country": iso, "name": name, "channels": channels_json(iso, name)}
    beyond = Where(iso, name, None, (), ())
    try:
        there = tx.limits(licence, beyond)
    except tx.TxNotAllowed as exc:
        return {**out, "allowed": False, "why": str(exc), "known": c is not None}
    v = there.visitor
    return {
        **out,
        "allowed": True,
        "known": True,
        "prefix": prefix(there),
        "class": there.stands.cls,
        "note": v.note if v else "",
        "needs_district": bool(v and v.needs_digit and prefix(there) == v.prefix),
        "unattended": c.unattended.get("rule", ""),
        "bands": compare(here, there),
    }


def where_json(lat: float, lon: float) -> dict:
    """Only which country a place is in and whose frequencies count there. Unlike here_json
    it needs no licence and no band file, so a mistake in those does not matter."""
    return {"where": _where(locate(lat, lon))}


def here_json(lat=None, lon=None, licence=None, to=None, gps=False) -> dict:
    """The rules at a position (default: the saved one) for a licence (default:
    the band file's), and how they change across the next borders.

    to: compare with this country as well, near or far.
    gps: --lat and --lon are the saved position, so compare it with the last GPS fix.
    Without them that is always done.
    """
    if (lat is None) != (lon is None):
        raise ValueError("give both --lat and --lon, or neither")
    where = tx.here() if lat is None else locate(lat, lon)
    at = (lat, lon) if lat is not None else site.saved() if where else None
    licence = str(licence or tx.licence_in_use()).upper()
    home, cls = tx.licence_parts(licence)
    out = {
        "licence": licence,
        "licence_name": home.licence(cls).name,
        "home": home.code,
        "home_name": home.name,
        "licences": tx.licences(),
        "countries": {k: c.name for k, c in sorted(known().items())},
    }
    if at:
        from ..inventions.geo_radio import latlon_to_locator

        out["locator"] = latlon_to_locator(*at)
    try:
        limits = tx.limits(licence, where)
        out |= {"allowed": True, "ceiling": [list(s) for s in limits.segments]}
        out |= limits_json(limits)
    except tx.TxNotAllowed as exc:
        limits = None
        out |= {"allowed": False, "why": str(exc), "where": _where(where)}
    stands: Country | None = home if where is None else covering(where.code) if where.code else None
    if stands:
        out["rules"] = {
            "country": stands.code,
            "name": stands.name,
            "regulator": stands.regulator,
            "checked": stands.checked,
            "builtin": stands.builtin,
            "unattended": stands.unattended,
            "sources": [
                {"title": str(s.get("title", "")), "url": s["url"]} for s in stands.sources
            ],
        }
    if stands or (where and where.code):
        out["channels"] = (
            channels_json(where.code, where.name)
            if where
            else channels_json(stands.code, stands.name)
        )
    seen = {stands.code} if stands else set()
    across = []
    for border in where.borders if where else ():
        c = covering(border.code)
        key = c.code if c else border.code
        if key not in seen and len(across) < ACROSS:
            seen.add(key)
            row = {"km": border.km, "bearing": border.bearing}
            across.append({**visit_json(licence, limits, border.code, border.name), **row})
    out["across"] = across
    if not across and limits:
        out["bands"] = compare(limits, None)
    if to:
        c = load(to)
        out["to"] = visit_json(licence, limits, c.code, c.name)
    if gps or lat is None:
        position = site.saved() if lat is None else (lat, lon)
        out["gps"] = tx.gps_verdict(licence, position, where)
    return out


# -- text ------------------------------------------------------------------------


def _range(low: int, high: int) -> str:
    """Both edges in one unit, to the hertz: 5351.5 - 5366.5 kHz."""
    unit, name = (1e9, "GHz") if low >= 1e10 else (1e6, "MHz") if low >= 6e6 else (1e3, "kHz")
    return f"{low / unit:.10g} - {high / unit:.10g} {name}"


_KINDS = {
    "only here": "allowed here, not there",
    "only there": "allowed there, not here",
    "less there": "less power there",
    "more there": "more power there",
    "power": "power measured another way there",
    "signals": "other kinds or widths of signal",
}


_CHANNELS = {
    "emergency": "Emergency traffic, amateur radio",
    "calling": "Calling and centres of activity",
    "distress": "Other services: listen only, never transmit",
}


def _mhz(hz: int) -> str:
    """145.500, 145.4625: three decimals, more where they are needed."""
    whole, part = f"{hz / 1e6:.6f}".split(".")
    return f"{whole}.{part[:3]}{part[3:].rstrip('0')}"


def _channels_text(doc: dict) -> list[str]:
    lines = ["", f"Calling and emergency frequencies in {doc['name']} (MHz):"]
    for kind, title in _CHANNELS.items():
        groups: dict[tuple[str, str], list[str]] = {}
        for r in doc["rows"]:
            if r["kind"] == kind:
                groups.setdefault((r["name"], r["mode"]), []).append(_mhz(r["freq"]))
        if groups:
            lines.append(f"  {title}")
        lines += [f"    {name} ({m}): {', '.join(f)}" for (name, m), f in groups.items()]
    if doc["listening"]:
        lines.append(f"  Listening: {doc['listening']}")
    return lines


def _power(side: dict | None) -> str:
    if not side:
        return "-"
    return side["power"] + (f" ({side['as_eirp']})" if "as_eirp" in side else "")


def _here_text(doc: dict, units: str) -> list[str]:
    where = doc["where"]
    at = "no position saved, so the rules of home"
    if where:
        area = f"{where['area_name']}, " if where["area_name"] else ""
        at = f"in {area}{where['name']}, {doc['locator']}"
    lines = [f"Licence {doc['licence']} ({doc['licence_name']}), {at}"]
    if refused := (doc.get("gps") or {}).get("refused"):
        lines.append(f"No transmitting now: {refused}")
    if not doc["allowed"]:
        lines.append(f"No transmitting here: {doc['why']}")
    else:
        if doc["visiting"]:
            digit = " and the digit of the district" if doc["needs_district"] else ""
            lines.append(f"As a visitor: {doc['prefix']}{digit}/<your call>. {doc['visitor_note']}")
            if len(doc["prefixes"]) > 1:
                also = " or ".join(doc["prefixes"][1:])
                lines.append(f"Too near a border inside the country to tell: {also} fits as well.")
            lines.append("Only what the home licence and this country both allow:")
        layer = doc["layers"][doc["stands"]]
        for r in layer["rows"]:
            for low, high in doc["ceiling"]:
                a, b = max(low, r["low"]), min(high, r["high"])
                if a < b:
                    only = f", {'/'.join(r['modes'])} only" if "modes" in r else ""
                    end = f", until {r['until']}" if "until" in r else ""
                    lines.append(f"  {r['name']:8} {_range(a, b):32} {r['power']}{only}{end}")
        if doc["clock"]:
            lines.append(doc["clock"])
        for r in doc["coming"]:
            what = f"{r['name']:8} {_range(r['low'], r['high']):32} {r['power']}"
            lines.append(f"  from {r['from']}: {what}")
        if rule := doc["unattended"].get("rule"):
            lines.append(f"Unattended: {rule}")
    if "channels" in doc:
        lines += _channels_text(doc["channels"])
    for x in doc["across"]:
        if x is not doc["across"][0] and x["km"] > FAR_KM:
            continue
        far, unit = distance(x["km"], units)
        lines += ["", f"{x['name']}, {round(far, 1):g} {unit} away:"]
        if not x["allowed"]:
            lines.append(f"  no transmitting there: {x['why']}")
            continue
        changes = [d for d in x["bands"] if d["kind"] != "same"]
        for d in changes:
            power = " / ".join(map(_power, (d["here"], d["there"])))
            lines.append(
                f"  {d['name']:8} {_range(d['low'], d['high']):32} {_KINDS[d['kind']]} ({power})"
            )
        if not changes:
            lines.append("  the same bands and power")
    return lines


def _country_text(doc: dict) -> list[str]:
    lines = [f"{doc['name']} ({doc['country']}), {doc['regulator']}, read {doc['checked']}"]
    lines += [f"  licence {x['id']}: {x['name']} (CEPT: {x['cept']})" for x in doc["licences"]]
    for v in doc["visitors"]:
        lines.append(
            f"  visitors, CEPT {v['cept']}: {v['prefix']}/<call>, as {v['as']}. {v['note']}"
        )
    if not doc["visitors"]:
        lines.append("  visitors: nothing known")
    for b in doc["bands"]:
        power = ", ".join(f"{k} {p}" for k, p in b["power"].items())
        days = "".join(f", {k} {b[k]}" for k in ("from", "until") if b[k])
        lines.append(
            f"  {b['name']:8} {_range(b['low'], b['high']):32} {b['status']}: {power}{days}"
        )
        if b["note"]:
            lines.append(f"           {b['note']}")
    if rule := doc["unattended"].get("rule"):
        lines.append(f"Unattended: {rule}")
    lines += _channels_text(doc["channels"])
    sources = {s["url"]: s["title"] for s in (*doc["sources"], *doc["channels"]["sources"])}
    lines += ["", "Sources:"] + [f"  {title} {url}" for url, title in sources.items()]
    return lines


def as_text(doc: dict, units: str = "km") -> str:
    body = _country_text(doc) if "visitors" in doc else _here_text(doc, units)
    return "\n".join([*body, "", "A summary to find the rules, not legal advice."])
