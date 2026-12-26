"""The rules panel: the station's country, the next borders, and one country to compare."""

import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.invent import PanelError

from sdrbox import countryrules, gpsplace

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.checkout  # runs sdrdsp from the repository
GENEVA = (46.204, 6.143)


@pytest.fixture(autouse=True)
def sdrdsp_here(monkeypatch):
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(ROOT))


def panel(location=GENEVA, **licence):
    config = SimpleNamespace(
        sections={"licence": {"country": "CH", "callsign": "HB9XYZ", **licence}}
    )
    manager = SimpleNamespace(config=config)
    move(manager, location)
    ext = countryrules.make_extension(None, config, manager)
    app = FastAPI()
    ext.routes(app)
    return manager, ext, TestClient(app)


def move(manager, where):
    manager.config.sections["location"] = where and {"lat": where[0], "lon": where[1]}


def test_here_and_across_the_border():
    _, _, c = panel()
    got = c.get("/api/rules").json()
    assert got["callsign"] == "HB9XYZ" and got["has_location"] and got["error"] is None
    rules = got["rules"]
    assert rules["where"]["country"] == "CH" and rules["allowed"] and not rules["visiting"]
    france = rules["across"][0]
    assert france["country"] == "FR" and france["prefix"] == "F" and france["km"] < 6
    assert any(b["kind"] == "only here" for b in france["bands"])
    italy = c.get("/api/rules?to=it").json()["rules"]["to"]
    assert italy["country"] == "IT" and italy["allowed"]
    assert c.get("/api/rules?to=Italy").status_code == 400
    assert "JP" in c.get("/api/rules?to=JP").json()["error"]


def test_calling_and_emergency_frequencies_here_and_there():
    _, _, c = panel()
    rules = c.get("/api/rules?to=US").json()["rules"]
    here = rules["channels"]
    assert here["name"] == "Switzerland" and here["listening"]
    kinds = {r["kind"] for r in here["rows"]}
    assert kinds == {"calling", "emergency", "distress"}
    assert any(r["freq"] == 161_300_000 for r in here["rows"])
    france = rules["across"][0]["channels"]
    assert france["country"] == "FR" and any(r["freq"] == 145_450_000 for r in france["rows"])
    us = rules["to"]["channels"]
    assert any(r["freq"] == 146_520_000 and r["kind"] == "calling" for r in us["rows"])
    assert all(us["sources"][r["source"]]["url"].startswith("https://") for r in us["rows"])


def test_a_box_that_moved_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(tmp_path / "location.yaml"))
    como = {"lat": 45.8081, "lon": 9.0852, "alt": 200.0, "time": time.time()}
    manager, _, c = panel()
    assert c.get("/api/rules").json()["rules"]["gps"] is None
    gpsplace.record(como)  # a new fix asks again at once
    gps = c.get("/api/rules").json()["rules"]["gps"]
    assert gps["elsewhere"] and "in Italy" in gps["refused"]
    move(manager, None)  # sdrdsp then compares with home
    assert "no position is saved" in c.get("/api/rules").json()["rules"]["gps"]["refused"]
    move(manager, GENEVA)
    gpsplace.dismiss(gpsplace.fix(), GENEVA, "a test")
    gps = c.get("/api/rules").json()["rules"]["gps"]
    assert gps["refused"] is None and gps["dismissed"]["who"] == "a test"
    gpsplace.record({**como, "time": time.time() - 8 * 86400})
    gps = c.get("/api/rules").json()["rules"]["gps"]
    assert gps["elsewhere"] and not gps["counts"] and gps["refused"] is None


def test_answers_are_kept_and_asked_again_after_a_move(monkeypatch):
    runs = []
    monkeypatch.setattr(
        countryrules, "sdrdsp_json", lambda argv, timeout: runs.append(argv) or {"n": len(runs)}
    )
    manager, ext, _ = panel()
    assert ext.snapshot()["rules"] == ext.snapshot()["rules"] == {"n": 1}
    move(manager, (45.8, 9.08))
    assert ext.snapshot()["rules"] == {"n": 2} and "--lat=45.8" in runs[1] and "--gps" in runs[1]
    move(manager, None)
    ext.snapshot()
    assert runs[2] == ["country"]  # sdrdsp then takes the rules of home
    for n in range(40):
        move(manager, (n, n))
        ext.snapshot()
    assert len(ext.kept) == countryrules.MOST


def test_a_failure_is_shown_and_not_kept(monkeypatch):
    def broken(argv, timeout):
        raise PanelError("no such file")

    monkeypatch.setattr(countryrules, "sdrdsp_json", broken)
    _, ext, c = panel()
    got = c.get("/api/rules").json()
    assert got["rules"] is None and got["error"] == "no such file" and not ext.kept
    _, _, c = panel(location=("x", 1))
    got = c.get("/api/rules").json()
    assert got["has_location"] and "`lat` and `lon`" in got["error"]
