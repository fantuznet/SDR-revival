"""A station that moves: its place follows the GPS (moving.py). Made-up places."""

import json
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.inventory import SimulatedBackend
from sdrbox.manager import Manager
from sdrbox.store import Store
from sdrbox.survey import SurveyError
from test_reception import HOME, Terrain, aircraft, box

from sdrbox import adsb, commands, coverage, gpsdo, gpsplace, location, moving, reception
from sdrbox import config as cfg

SAVED = (46.5, 7.0)


@pytest.fixture
def own(tmp_path, monkeypatch):
    p = tmp_path / "lib" / "location.yaml"
    p.parent.mkdir()
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(p))
    return p


def off(metres, bearing=90.0, frm=SAVED):
    return coverage.destination(*frm, bearing, metres / 1000)


def fix(metres, sure=5.0, bearing=90.0, frm=SAVED):
    return moving.Fix(*off(metres, bearing, frm), sure)


# ------------------------------------------------------------------- the reports of gpsd


def tpv(**more):
    return {"class": "TPV", "mode": 3, "lat": 46.5, "lon": 7.0, "eph": 4.2, "altMSL": 500.0} | more


def test_a_report_of_gpsd():
    assert moving.from_tpv(tpv()) == moving.Fix(46.5, 7.0, 4.2, 500.0)
    assert moving.from_tpv(tpv(mode=2)).alt is None
    older = {k: v for k, v in tpv(epx=3.0, epy=4.0).items() if k != "eph"}
    assert moving.from_tpv(older).sure_m == 5.0
    assert moving.from_tpv({k: v for k, v in tpv().items() if k != "eph"}).sure_m == 50.0
    for bad in (tpv(mode=1), tpv(lat=None), tpv(lat=95), tpv(lat=0, lon=0), tpv(lon="7"),
                tpv(lat=True), {"class": "SKY"}, [], None, tpv(lat=float("nan"))):  # fmt: skip
        assert moving.from_tpv(bad) is None, bad


class Sock:
    def __init__(self, *chunks):
        self.chunks = list(chunks)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True

    def settimeout(self, s): ...
    def sendall(self, data):
        assert data == gpsdo.WATCH

    def recv(self, n):
        if not self.chunks:
            raise TimeoutError
        return self.chunks.pop(0)


def ask(*chunks):
    sock = Sock(*chunks)
    return *moving.read_gpsd(gpsdo.GpsdTarget(), connect=lambda *a, **k: sock), sock


def test_asking_gpsd():
    line = json.dumps(tpv()).encode() + b"\n"
    found, why, sock = ask(b'{"class":"VERSION"}\nnot json\n' + line[:20], line[20:])
    assert found.at == SAVED and why == "" and sock.closed
    assert "needs a view of the sky" in ask(b'{"class":"TPV","mode":1}\n')[1]
    assert "reports no place" in ask(b'{"class":"VERSION"}\n')[1]
    assert "reports no place" in ask(b"")[1]
    assert "off" in moving.read_gpsd(gpsdo.GpsdTarget(enabled=False))[1]

    def refused(*a, **k):
        raise ConnectionRefusedError(111, "Connection refused")

    assert "no gpsd on" in moving.read_gpsd(gpsdo.GpsdTarget(), connect=refused)[1]


# -------------------------------------------------------------------- which place counts


def test_the_noise_of_a_gps_at_rest_changes_nothing():
    t = moving.Track(SAVED)
    for i in range(500):
        assert not t.feed(fix(20 + 60 * (i % 2), bearing=i * 37 % 360), i * 5.0)
    assert t.place == SAVED and not t.moving
    # Poor fixes: 150 m away, give or take 100 m, is no step either.
    for i in range(500, 520):
        assert not t.feed(fix(150, sure=100), i * 5.0)
        assert not t.feed(fix(5000, sure=2000), i * 5.0)


def test_one_wrong_fix_changes_nothing_and_a_drive_does():
    t = moving.Track(SAVED)
    t.feed(fix(3), 0)
    assert not t.feed(fix(9000), 5) and not t.feed(fix(3), 10) and t.place == SAVED
    # Two that jump about faster than anything drives are both wrong.
    assert not t.feed(fix(9000), 15) and not t.feed(fix(9000, bearing=270), 20)
    t = moving.Track(SAVED)
    steps = [t.feed(fix(25.0 * s), s) for s in range(0, 600, 5)]  # 90 km/h
    assert t.moving and t.settled == SAVED and sum(steps) > 50
    assert moving._km(t.place, off(25 * 595)) < 0.13


def test_it_stands_after_ten_minutes_and_knows_home_again():
    t = moving.Track(SAVED)
    for s in range(0, 600, 5):
        t.feed(fix(25.0 * s), s)
    there = t.place
    t.feed(None, 1300)  # a tunnel: nobody knows whether it stopped
    assert t.moving
    for s in range(1300, 2000, 5):
        t.feed(fix(25.0 * 595), s)
    assert not t.moving and t.settled == t.place and moving._km(t.place, there) < 0.13
    for i, s in enumerate(range(2000, 2600, 5)):
        t.feed(fix(max(30.0, 25.0 * 595 - 125 * i)), s)
    assert t.moving and moving._km(t.place, SAVED) < 0.13
    for s in range(2600, 3300, 5):
        t.feed(fix(30), s)
    assert not t.moving and t.place == t.settled == SAVED  # exactly, no new place beside it


def test_without_a_gps_the_last_place_holds_for_a_day_then_the_saved_one():
    far = off(50_000)
    t = moving.Track(SAVED, far)
    t.feed(moving.Fix(*far, 5), 0)
    assert not t.feed(None, 80_000) and t.place == far
    assert t.feed(None, 90_000) and t.place == t.settled == SAVED
    t = moving.Track(None)  # no position saved
    t.feed(fix(0), 0)
    assert t.place is None and t.feed(fix(0), 5) and t.place == off(0)


# -------------------------------------------------------------------------- a whole box


CONF = """
location: {lat: 46.5, lon: 7.0, alt: 400}
devices:
  stick: {match: {driver: rtlsdr, serial: "S1"}}
stations:
  planes: {device: stick, run: decoder, decoder: readsb, freq: 1090M}
"""


def a_box(tmp_path, text=CONF):
    path = tmp_path / "stations.yaml"
    path.write_text(text)
    return Manager(cfg.load(path), SimulatedBackend([]),
                   commands.Settings(location=SAVED))  # fmt: skip


class Road:
    """A follower whose GPS and clock are ours."""

    def __init__(self, manager, target=None):
        self.now, self.at = 1000.0, None
        self.f = moving.Follower(
            manager, target or gpsdo.GpsdTarget,
            read=lambda t: (self.at, "" if self.at else "no GPS here"),
            clock=lambda: self.now)  # fmt: skip
        manager.follower = self.f

    def go(self, metres, seconds=5.0, rounds=2):
        for _ in range(rounds):
            self.now += seconds
            self.at = metres if metres is None else fix(metres)
            self.f.step()


def test_the_place_follows_and_comes_back(own, tmp_path):
    m = a_box(tmp_path)
    heard, far = [], []
    location.listeners(m).append(heard.append)
    m.subscribe("moved", lambda config: far.append(config.sections["location"]))
    road = Road(m)
    road.f.begin()
    assert m.settings.gpsd == "localhost,2947"
    assert "Waiting" in moving.under_way(m)
    road.go(10)
    assert moving.under_way(m) is None and heard == [] and m.settings.location == SAVED
    road.go(500, 20)
    assert heard == [off(500)] and far == []
    assert m.settings.location == off(500) == commands.location_of(m.config.sections)
    assert "under way" in moving.under_way(m) and moving.standing(m) == SAVED
    road.go(15_000, 200)
    assert len(far) == 1 and far[0]["lat"] == off(15_000)[0]
    # Somebody edits the stations file on the way: the place stays, the new one is kept.
    m.reload(cfg.parse(cfg.yaml.safe_load(CONF.replace("lon: 7.0", "lon: 7.5"))))
    assert m.settings.location == off(15_000) and m.saved_place() == (46.5, 7.5)
    [[began, ended]] = moving.trips(m)
    assert ended is None and began <= time.time()
    road.f.end()
    assert m.settings.location == (46.5, 7.5) and m.settings.gpsd == ""
    assert m.config.sections["location"] == {"lat": 46.5, "lon": 7.5, "alt": 400}
    assert moving.trips(m)[0][1] and moving.under_way(m) is None


def test_no_track_is_kept_and_transmitting_keeps_its_rules(own, tmp_path):
    m = a_box(tmp_path)
    road = Road(m)
    road.f.begin()
    for km in range(1, 30):
        road.go(km * 1000.0, 20)
    files = {p.name: p.read_text() for p in own.parent.iterdir()}
    assert set(files) == {"gps-fix.json"} and len(files["gps-fix.json"].splitlines()) == 1
    kept = gpsplace.fix()
    assert moving._km((kept["lat"], kept["lon"]), off(29_000)) < 2 and kept["device"] == "gpsd"
    # The rules by place go on with the saved position, not with the one of the GPS.
    assert location.standing(m.config) == SAVED
    # The next start goes on from there.
    after = a_box(tmp_path)
    Road(after).f.begin()
    assert moving._km(after.settings.location, off(29_000)) < 2


def test_decoders_ask_gpsd_or_start_again_after_40_km(own, tmp_path):
    m = a_box(tmp_path)
    where = commands.readsb_place(replace(m.settings, gpsd="localhost,2947"))
    assert where[-2:] == ["--net-connector", "localhost,2947,gpsd_in,silent_fail"]
    assert moving.place_in(["readsb", *where]) is None
    assert moving.place_in(["readsb", *commands.readsb_place(m.settings)]) == SAVED
    assert moving.place_in(["AIS-catcher", "-Z", "46.5", "7.0"]) == SAVED
    assert moving.place_in(["rtl_433"]) is moving.place_in(["x", "--lat"]) is None
    hub = adsb.hub_command([30105], tmp_path, SAVED, gpsd="localhost,2947")
    assert "localhost,2947,gpsd_in,silent_fail" in hub
    assert "gpsd_in" not in str(adsb.hub_command([30105], tmp_path, SAVED))

    again = []
    jobs = {
        "ships": SimpleNamespace(state="running", argv=["AIS-catcher", "-Z", "46.5", "7.0"]),
        "planes": SimpleNamespace(state="running", argv=["readsb", *where]),
        "off": SimpleNamespace(state="stopped", argv=["AIS-catcher", "-Z", "46.5", "7.0"]),
    }
    m.supervisor = SimpleNamespace(jobs=lambda: jobs)
    m.station = lambda name: name
    m.restart_station = again.append
    road = Road(m)
    road.f.begin()
    road.go(30_000, 400)
    assert again == []
    road.go(45_000, 400)
    assert again == ["ships"]


def test_a_radio_can_say_where_the_box_is(own, tmp_path):
    m = a_box(tmp_path)
    m.gps = SimpleNamespace(last_fix=None)
    road = Road(m)
    road.f.begin()
    lat, lon = off(3000)
    m.gps.last_fix = {"lat": lat, "lon": lon, "time": time.time(), "spread_m": 8, "simulated": True}
    road.go(None)
    assert m.settings.location == SAVED
    m.gps.last_fix = {**m.gps.last_fix, "simulated": False}
    road.go(None)
    assert m.settings.location == (lat, lon) and road.f.described()["source"] == "radio"


# ---------------------------------------------------------------------- the statistics


def test_the_reception_map_counts_nothing_on_the_way(own, tmp_path, monkeypatch):
    store = Store(":memory:")
    b = box(store)
    b.follow = lambda here: setattr(b.settings, "location", here or HOME)
    f = moving.Follower(b, gpsdo.GpsdTarget)
    b.follower = f
    f.on, f.since, f.track = True, 0.0, moving.Track(HOME)
    f.track.fix = moving.Fix(*HOME, 5)
    eng = reception.Reception(b, tmp_path / "reception.db", panel=Terrain())
    now = time.time()
    aircraft(store, 10, now - 1000)
    eng.tick()
    assert eng.history().setups()[0]["receptions"] == 10
    f.track.moving, f.track.place = True, coverage.destination(*HOME, 90, 30)
    f.away = [[now - 900, None]]
    aircraft(store, 20, now - 800, seed=2)
    eng.tick()
    assert "under way" in eng.note and eng.home() == HOME
    with pytest.raises(SurveyError, match="under way"):
        from sdrbox.survey import Survey

        Survey(b, tmp_path).start({"receivers": [{"device": "rtl"}]})
    # Back home. sdrbox was started again in between: the trip is in the summary.
    b.follower = None
    b.settings.location = HOME
    eng.close()
    eng = reception.Reception(b, tmp_path / "reception.db", panel=Terrain())
    monkeypatch.setattr(eng, "clock", lambda: now - 500)
    aircraft(store, 5, now - 400, seed=3)
    eng.tick()
    [setup] = eng.history().setups()
    assert setup["receptions"] == 15 and eng.note is None
    eng.restart()  # everything is read again, without the road
    eng.tick()
    assert eng.history().setups()[0]["receptions"] == 15


# -------------------------------------------------------------------------- the switch


def app_for(m, **args):
    ext = moving.make_extension(SimpleNamespace(**args), m.config, m)
    app = FastAPI()
    ext.routes(app)
    return ext, TestClient(app)


def test_the_switch(own, tmp_path):
    m = a_box(tmp_path, CONF + "gpsd: false\n")
    ext, c = app_for(m)
    seen = c.get("/api/moving").json()
    assert seen["on"] is False and seen["editable"] and "lat" not in seen
    assert c.put("/api/moving", json={"on": "yes"}).status_code == 400
    seen = c.put("/api/moving", json={"on": True}).json()
    assert seen["on"] and seen["source"] == "saved" and moving.switched_on()
    m.follower.step()
    assert "gpsd is off" in c.get("/api/moving").json()["why"]
    ext.start()
    ext.stop()
    assert c.put("/api/moving", json={"on": False}).json()["on"] is False
    assert not moving.switched_on() and not m.follower.on
    _, c = app_for(m, lock_location=True)
    assert c.put("/api/moving", json={"on": True}).status_code == 403
    m.settings = replace(m.settings, demo=True)
    _, c = app_for(m)
    assert "simulated" in c.put("/api/moving", json={"on": True}).json()["detail"]
