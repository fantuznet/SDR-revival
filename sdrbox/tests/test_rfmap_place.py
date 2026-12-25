"""RF map: finding a place by name goes through the box, one question at a time."""

import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sdrbox import rfmap

FOUND = {
    "places": [{"name": "Made-up Hill", "kind": "peak", "lat": 46.51, "lon": 7.02}],
    "credit": "Place search: Nominatim, © OpenStreetMap contributors",
}


@pytest.fixture
def box(tmp_path, monkeypatch):
    asked = []

    def helper(argv, timeout=0, **kwargs):
        asked.append((time.monotonic(), argv))
        if argv == ["rfmap-place", "--name=offline"]:
            raise rfmap.PanelError("could not reach the place search (offline?)")
        return FOUND

    monkeypatch.setattr(rfmap, "sdrdsp_json", helper)
    manager = SimpleNamespace(settings=SimpleNamespace(location=(46.5, 7.0)))
    ext = rfmap.make_extension(SimpleNamespace(rfmap_dir=str(tmp_path)), None, manager)
    app = FastAPI()
    ext.routes(app)
    with TestClient(app) as client:
        yield client, ext, asked


def ask(client, name):
    return client.post("/api/rfmap/place", json={"name": name})


def test_the_name_alone_is_passed_on(box):
    client, _ext, asked = box
    got = ask(client, "--Made-up Hill")
    assert got.status_code == 200 and got.json() == FOUND
    assert got.headers["cache-control"] == "no-store"
    assert [argv for _, argv in asked] == [["rfmap-place", "--name=--Made-up Hill"]]


@pytest.mark.parametrize("name", ["", "x", "a" * 121, "a\x00b", None, 5, ["a"]])
def test_other_input_never_leaves_the_box(box, name):
    client, _ext, asked = box
    got = ask(client, name)
    assert got.status_code == 422 and "name of a place" in got.json()["detail"]
    assert not asked


def test_no_more_than_one_question_a_second(box, monkeypatch):
    client, ext, asked = box
    monkeypatch.setattr(rfmap, "PLACE_PAUSE_S", 0.3)
    assert ask(client, "one").status_code == ask(client, "two").status_code == 200
    (first, _), (second, _) = asked
    assert second - first >= 0.3 - 0.016  # Windows counts time in steps of 15.6 ms
    assert ext.place_gate.acquire(blocking=False)  # somebody else is asking
    try:
        assert ask(client, "three").status_code == 429
    finally:
        ext.place_gate.release()
    assert ask(client, "four").status_code == 200


def test_an_unreachable_server_is_not_this_box_s_fault(box):
    client, _ext, _asked = box
    got = ask(client, "offline")
    assert got.status_code == 502 and "offline?" in got.json()["detail"]
