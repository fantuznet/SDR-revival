"""The digital-stations map layer: register DMR/TETRA stations joined to the view."""

from __future__ import annotations

import time
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from sdrbox import digistations, networks

DMR_HZ = 439_100_000
TETRA_HZ = 420_112_500
POL_HZ = 391_050_000  # inside 380-400 MHz: never placed, never listed


def _ch(system, hz, state=networks.HEARD, levels=(-80.0,), read_share=0.9, load=0.3, last=1000.0):
    return {
        "system": system,
        "frequency_hz": hz,
        "state": state,
        "site": "cell-1",
        "read_share": read_share,
        "load": load,
        "last": last,
        "radios": [{"device": "r", "level_db": lv, "last": last} for lv in levels],
    }


def _view(*channels):
    return {"networks": [{"system": "net", "id": "n", "channels": list(channels)}], "others": []}


def _station(system, hz, lat=46.2, lon=6.14, name="Repeater", code=1):
    return {
        "kind": system,
        "hz": hz,
        "name": name,
        "site": None,
        "code": code,
        "lat": lat,
        "lon": lon,
        "power_dbm": None,
        "credit": "test register",
    }


class _Looks:
    """Minimal stand-in for networks.Looks: just which frequencies a radio listened on."""

    def __init__(self, *looked_hz):
        self._looked = looked_hz

    def at(self, system, hz):
        return [{"device": "r"}] if any(abs(hz - h) <= 7000 for h in self._looked) else []


def test_a_heard_register_station_is_placed_with_its_reception():
    view = _view(_ch("dmr", DMR_HZ, levels=(-90.0, -78.0)))
    out = digistations.digital_stations(view, _Looks(DMR_HZ), [_station("dmr", DMR_HZ)])
    assert out["counts"] == {"placed": 1, "unplaced": 0}
    s = out["placed"][0]
    assert s["lat"] == 46.2 and s["lon"] == 6.14
    assert s["reception"]["state"] == "heard"
    assert s["reception"]["level_db"] == -78.0  # the strongest radio
    assert s["reception"]["read_share"] == 0.9


def test_a_known_station_is_not_heard_when_looked_for_and_not_listened_otherwise():
    # Two register stations on frequencies the view does not report heard; a radio
    # listened on one of them and not the other.
    looked, unlistened = 435_000_000, 436_000_000
    reg = [_station("dmr", looked), _station("dmr", unlistened)]
    out = digistations.digital_stations(_view(), _Looks(looked), reg)
    by_hz = {s["hz"]: s["reception"]["state"] for s in out["placed"]}
    assert by_hz[looked] == "not heard"  # a radio was there, heard nothing
    assert by_hz[unlistened] == "not listened"  # no radio ever covered it
    assert out["counts"]["unplaced"] == 0


def test_a_heard_channel_with_no_register_entry_is_listed_unplaced():
    out = digistations.digital_stations(_view(_ch("tetra", TETRA_HZ)), _Looks(), [])
    assert out["counts"] == {"placed": 0, "unplaced": 1}
    u = out["unplaced"][0]
    assert u["hz"] == TETRA_HZ and u["reason"] == "no register entry"
    assert u["reception"]["state"] == "heard"


def test_the_authorities_band_is_never_placed_or_listed():
    # A register station and a heard channel both at 391 MHz (Polycom/TETRAPOL band).
    view = _view(_ch("tetra", POL_HZ), _ch("dmr", DMR_HZ))
    out = digistations.digital_stations(view, _Looks(POL_HZ), [_station("tetra", POL_HZ)])
    assert all(s["hz"] != POL_HZ for s in out["placed"])
    assert all(u["hz"] != POL_HZ for u in out["unplaced"])
    assert out["counts"] == {"placed": 0, "unplaced": 1}  # only the clean DMR channel is unplaced


def test_two_repeaters_on_one_channel_are_both_placed_and_the_channel_is_not_unplaced():
    view = _view(_ch("dmr", DMR_HZ))
    reg = [
        _station("dmr", DMR_HZ, lat=46.2, lon=6.1, name="A"),
        _station("dmr", DMR_HZ, lat=46.5, lon=6.6, name="B"),
    ]
    out = digistations.digital_stations(view, _Looks(DMR_HZ), reg)
    assert out["counts"] == {"placed": 2, "unplaced": 0}
    assert {s["name"] for s in out["placed"]} == {"A", "B"}
    assert [s["reception"]["one_of"] for s in out["placed"]] == [2, 2]  # nobody knows which


def test_the_colour_code_tells_two_repeaters_on_one_channel_apart():
    view = _view({**_ch("dmr", DMR_HZ), "colour_code": 3})
    reg = [_station("dmr", DMR_HZ, name="A", code="3"), _station("dmr", DMR_HZ, name="B", code=1)]
    out = digistations.digital_stations(view, _Looks(DMR_HZ), reg)
    assert [(s["name"], s["reception"]["state"]) for s in out["placed"]] == [
        ("A", "heard"), ("B", "not heard"),
    ]  # fmt: skip
    assert out["placed"][0]["reception"]["one_of"] == 1
    alone = digistations.digital_stations(view, _Looks(DMR_HZ), reg[1:])
    assert alone["unplaced"][0]["reason"] == "another colour code"


def test_a_tetra_channel_is_not_a_dmr_repeater_on_its_frequency():
    out = digistations.digital_stations(
        _view(_ch("tetra", DMR_HZ)), _Looks(), [_station("dmr", DMR_HZ)]
    )
    assert out["placed"][0]["reception"]["state"] == "not listened"
    assert out["counts"] == {"placed": 1, "unplaced": 1}


def test_placed_are_ordered_heard_first_then_by_level():
    reg = [
        _station("dmr", 435_000_000, name="silent"),  # not listened
        _station("dmr", DMR_HZ, name="weak"),
        _station("dmr", 431_000_000, name="strong"),
    ]
    view = _view(_ch("dmr", DMR_HZ, levels=(-95.0,)), _ch("dmr", 431_000_000, levels=(-70.0,)))
    out = digistations.digital_stations(view, _Looks(), reg)
    assert [s["name"] for s in out["placed"]] == ["strong", "weak", "silent"]


def test_the_layer_endpoint_answers_with_the_join():
    # A fake manager that exposes a netwatch coordinator and the box location.
    view = _view(_ch("dmr", DMR_HZ))

    class _Watch:
        def heard(self, hours):
            return view, _Looks(DMR_HZ), {}

    manager = SimpleNamespace(
        extensions={"netwatch": SimpleNamespace(watch=_Watch())},
        settings=SimpleNamespace(location=(46.2, 6.14), demo=False),
    )
    ext = digistations.make_extension(SimpleNamespace(), None, manager)
    ext._cache = (time.time(), (46.2, 6.14), [_station("dmr", DMR_HZ)])  # skip register IO
    app = FastAPI()
    ext.routes(app)
    body = TestClient(app).get("/api/map/digital").json()
    assert body["netwatch"] is True
    assert body["home"] == {"lat": 46.2, "lon": 6.14}
    assert body["counts"] == {"placed": 1, "unplaced": 0}
    assert body["placed"][0]["reception"]["state"] == "heard"


def test_the_layer_is_empty_without_a_location_or_a_netwatch():
    manager = SimpleNamespace(extensions={}, settings=SimpleNamespace(location=None, demo=False))
    ext = digistations.make_extension(SimpleNamespace(), None, manager)
    out = ext.layer(24.0)
    assert out["counts"] == {"placed": 0, "unplaced": 0}
    assert out["netwatch"] is False and out["home"] is None
