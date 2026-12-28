"""Aircraft online beside the box's own. No test asks a service: the answers are made up."""

import io
import itertools
import json
import math
import time
import urllib.error

import pytest
from sdrbox.adsbonline import Comparison, Plane, read_answer, watch

from sdrbox import adsbonline, cli

HOME = (46.5, 7.0)  # made up


def plane(k, bearing, km, alt_m, at):
    turn = math.radians(bearing)
    lat = HOME[0] + km * math.cos(turn) / 111.195
    lon = HOME[1] + km * math.sin(turn) / 111.195 / math.cos(math.radians(HOME[0]))
    return Plane(f"{0x400000 + k:06x}", at, lat, lon, alt_m, f"TEST{k}")


def own(heard, now):
    return {
        "now": now,
        "aircraft": [{"hex": h, "seen": 1.0, "seen_pos": 2.0, "messages": 9} for h in heard],
    }


def compared(sky, hears, minutes=10):
    """A comparison over some minutes. `sky(t)`: the aircraft; `hears(plane)`: is it heard?"""
    comparison = Comparison(HOME)
    for step in range(4 * minutes + 1):
        now = 1_000_000_000 + 15.0 * step
        planes = sky(now)
        comparison.own([own([p.address for p in planes if hears(p)], now)], now)
        comparison.online(planes, now)
    return comparison.report()


def ring(now):
    return [plane(k, 15 + 30 * (k % 12), 30 + k, 9000, now - 1) for k in range(36)]


def test_a_blocked_side_is_named_and_the_others_are_not():
    east = {f"{0x400000 + k:06x}" for k in range(36) if k % 12 in (1, 2, 3)}
    report = compared(ring, lambda p: p.address not in east)
    assert report["aircraft"] == {"heard": 27, "all": 36}
    shares = [s["share"] for s in report["sectors"]]
    assert all(s is None for s in shares)  # three aircraft in each direction are too few
    more = compared(
        lambda now: [plane(k, 15 + 30 * (k % 12), 30 + k / 9, 9000, now - 1) for k in range(72)],
        lambda p: int(p.address, 16) % 12 not in (1 + 4, 2 + 4, 3 + 4),
    )
    weak = [s["from"] for s in more["sectors"] if s["share"] == 0]
    assert len(weak) == 3 and weak[2] - weak[0] == 60
    assert f"{weak[0]:03d} to {weak[2] + 30:03d} degrees" in more["advice"][0]


def test_directions_across_north_are_one():
    sectors = [{"from": f} for f in (0, 30, 330)]
    assert adsbonline._ways(sectors) == ["330 to 060"]
    assert adsbonline._ways([{"from": f} for f in range(0, 360, 30)]) == ["all around"]
    assert adsbonline._ways([{"from": 330}]) == ["330 to 360"]


def test_only_aircraft_that_could_be_heard_count():
    def sky(now):
        return [
            plane(1, 90, 40, 9000, now - 1),
            plane(2, 90, 150, 300, now - 1),  # below the horizon of flat ground
            plane(3, 90, 41, 9000, now - 90),  # an old position
            plane(4, 90, 900, 12000, now - 1),  # out of any reach
        ]

    report = compared(sky, lambda p: False)
    assert [p["hex"] for p in report["now"]] == ["400001"]
    assert report["aircraft"] == {"heard": 0, "all": 1}


@pytest.mark.parametrize("heard", [False, True])
def test_an_aircraft_counts_only_after_it_was_there_for_a_while(heard):
    # The same for heard ones, or a short comparison would find that all are heard.
    comparison = Comparison(HOME)
    for t, count in ((0, 0), (15, 0), (30, 1)):
        now = 1_000_000_000.0 + t
        comparison.own([own(["400001"] if heard else [], now)], now)
        comparison.online([plane(1, 0, 30, 5000, now)], now)
        assert [p["heard"] for p in comparison.report()["now"]] == [heard] * count
    # It leaves, comes back later, and gets the same time again.
    now += 600
    comparison.online([plane(1, 0, 30, 5000, now)], now)
    assert not comparison.report()["now"]


def test_the_advice_fits_the_shares():
    near = compared(
        lambda now: [plane(k, 7 * k, 10 + 3.5 * k, 9000, now) for k in range(50)],
        lambda p: math.dist((p.lat, p.lon), HOME) < 0.5,
    )
    assert any("height helps most" in text for text in near["advice"])
    good = compared(lambda now: [plane(k, 9 * k, 40, 9000, now) for k in range(40)], lambda p: True)
    assert good["advice"] == [
        "It hears nearly all that flies in sight. There is little left to gain."
    ]
    few = compared(lambda now: [plane(1, 0, 30, 9000, now)], lambda p: True)
    assert few["total"]["share"] is None and "Too few" in few["advice"][0]


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"aircraft": "wrong"},
        {"aircraft": [None]},
        {"now": "NaN", "aircraft": []},
        {"now": 969, "aircraft": []},
        {"now": 1100, "aircraft": []},
    ],
)
def test_no_local_evidence_does_not_create_missed_aircraft(bad):
    comparison = Comparison(HOME)
    for now in (1000, 1015, 1030):
        comparison.own({"roof": bad}, now)
        comparison.online(ring(now), now)
    report = comparison.report()
    assert report["answers"] == report["skipped_local"] == 3
    assert not report["now"] and not report["cells"] and not report["total"]["all"]
    assert not comparison.since and not comparison.cases
    assert "no local evidence" in report["advice"][0]
    assert "Skipped 3 of 3" in adsbonline.table(report)


def test_current_silence_is_evidence_and_an_outage_restarts_the_wait():
    comparison = Comparison(HOME)
    for now in (0, 15, 30, 45, 60, 75, 90):
        comparison.own([None, own([], now) if now != 45 else None], now)
        comparison.online([plane(1, 90, 40, 9000, now)], now)
        report = comparison.report()
        assert bool(report["now"]) == (now in (30, 90))
        assert report["total"]["all"] == int(now >= 30) + int(now >= 90)
        assert report["aircraft"]["heard"] == 0
    assert report["skipped_local"] == 1 and not report["untimed_local"]
    assert "skipped_local" not in adsbonline.summary(report)


@pytest.mark.parametrize("peer", [False, True])
def test_receiver_outage_only_skips_an_answer_when_no_peer_remains(peer):
    comparison = Comparison(HOME)
    for now in (1000, 1015, 1030):
        docs = {"roof": own(["400001"], now) if now < 1030 else None}
        if peer:
            docs["other"] = own([], now)
        comparison.own(docs, now)
        comparison.online([plane(1, 90, 40, 9000, now)], now)
    report = comparison.report()
    assert comparison.feeds == ({"other": 1030} if peer else {})
    assert report["skipped_local"] == (0 if peer else 1)
    # A genuine recent reception remains evidence in the combined comparison.
    assert report["aircraft"] == {"heard": int(peer), "all": int(peer)}


def test_legacy_receiver_uses_read_time_but_reports_uncertainty():
    comparison = Comparison(HOME)
    for now in (1000, 1030):
        docs = {
            "roof": {"aircraft": [{"hex": "400001", "seen": 1}]},
            "stale": own(["400002"], now - 31),
        }
        comparison.own(docs, now)
        comparison.online([plane(k, 90, 40, 9000, now) for k in (1, 2)], now)
    report = comparison.report()
    assert report["untimed_local"] == 2 and report["skipped_local"] == 0
    assert report["aircraft"] == {"heard": 1, "all": 2}
    assert "freshness cannot be verified" in adsbonline.table(report)


ANSWER = {
    "now": 1766780000000,
    "ac": [
        {"hex": "4B1801", "type": "adsb_icao", "flight": "TEST1   ", "lat": 46.7, "lon": 7.1,
         "alt_baro": 12000, "alt_geom": 12400, "seen_pos": 0.4, "seen": 0.1},
        {"hex": "4b1802", "type": "mlat", "lat": 46.8, "lon": 7.2, "alt_baro": 9000, "seen_pos": 3},
        {"hex": "4b1803", "lat": 46.5, "lon": 7.0, "alt_baro": "ground", "alt_geom": 1500},
        {"hex": "4b1804", "alt_baro": 9000},
        {"hex": 7, "lat": 1, "lon": 1, "alt_baro": 1}, "no aircraft",
        {"hex": "4b1805", "lat": "nan", "lon": 7, "alt_baro": 900},
    ],
}  # fmt: skip


def test_reads_an_answer_and_leaves_out_what_is_no_aircraft_in_the_air():
    first, second = read_answer(ANSWER, 1000.0)
    assert (first.address, first.flight, first.at, first.sends) == ("4b1801", "TEST1", 999.6, True)
    assert first.alt_m == pytest.approx(12400 * 0.3048)
    assert second.address == "4b1802" and not second.sends
    assert len(read_answer({"aircraft": ANSWER["ac"]}, 0)) == 2
    for wrong in ([], {}, {"ac": 5}, None):
        with pytest.raises(ValueError, match="the service answered"):
            read_answer(wrong, 0)


class Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None


def test_the_question_names_the_place_to_a_tenth_of_a_degree():
    asked = []

    def opener(request, timeout):
        asked.append(request)
        return Reply(json.dumps(ANSWER).encode())

    assert adsbonline.ask((46.51234, 7.04999), 900, opener) == ANSWER
    assert asked[0].full_url.endswith("/lat/46.5/lon/7.0/dist/250")
    assert asked[0].get_header("User-agent") == "sdrbox"


@pytest.mark.parametrize(
    ("trouble", "said"),
    [
        (urllib.error.HTTPError("u", 429, "slow down", {}, None), "wait a minute"),
        (urllib.error.HTTPError("u", 500, "broken", {}, None), "error 500"),
        (OSError("no network"), "no answer from adsb.fi"),
    ],
)
def test_a_service_that_fails_says_so_in_a_sentence(trouble, said):
    def opener(request, timeout):
        raise trouble

    with pytest.raises(ValueError, match=said):
        adsbonline.ask(HOME, opener=opener)


class Clock:
    def __init__(self):
        self.now = 1_000_000_000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        assert seconds > 0
        self.now += seconds


def test_watching_asks_politely_and_lives_through_one_failure():
    clock, asked, told = Clock(), [], []

    def question(place, nm):
        asked.append(clock())
        if len(asked) == 3:
            raise ValueError("no answer")
        return ANSWER

    comparison = Comparison(HOME)
    docs = lambda: [own(["4b1801"], clock()), None]  # noqa: E731
    watch(comparison, docs, 60, told.append, question, clock, clock.sleep)
    assert [b - a for a, b in itertools.pairwise(asked)] == [15.0] * 4
    assert told == ["no answer"] and comparison.answers == 4
    rows = {row["hex"]: row["heard"] for row in comparison.report()["now"]}
    assert rows == {"4b1801": True, "4b1802": False}


def test_watching_stops_when_the_first_question_fails():
    def question(place, nm):
        raise ValueError("no answer")

    with pytest.raises(ValueError, match="no answer"):
        watch(Comparison(HOME), list, 60, print, question, Clock(), lambda s: None)


def test_on_the_command_line(tmp_path, monkeypatch, capsys):
    stations = tmp_path / "stations.yaml"
    stations.write_text("location: {lat: 46.5, lon: 7.0}\ndevices: {}\nstations: {}\n")
    (tmp_path / "aircraft.json").write_text(json.dumps(own(["4b1801"], 0)))
    monkeypatch.setattr(adsbonline, "ask", lambda place, nm: ANSWER)
    args = [
        "--config",
        str(stations),
        "adsb",
        "online",
        "--seconds",
        "0",
        "--source",
        f"a={tmp_path}",
    ]
    assert cli.main(args) == 0
    said = capsys.readouterr().out
    assert "Asking adsb.fi" in said and said.count("https://adsb.fi/") == 1
    assert "46.5, 7.0" in said
    assert cli.main([*args, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["service"]["name"] == "adsb.fi"
    stations.write_text("devices: {}\nstations: {}\n")
    assert cli.main(args) == 1
    assert "location" in capsys.readouterr().out


@pytest.fixture
def extension(tmp_path):
    from sdrbox.commands import Settings
    from sdrbox.inventory import SimulatedBackend
    from sdrbox.manager import Manager

    from sdrbox import config as cfg

    path = tmp_path / "s.yaml"
    path.write_text("devices: {}\nstations: {}\n")
    conf = cfg.load(path)
    manager = Manager(conf, SimulatedBackend([]), Settings(data_dir=tmp_path / "data", demo=True))
    ext = adsbonline.make_extension(None, conf, manager)
    yield ext
    ext.stop()


def test_the_meter_answers_only_while_it_is_asked(extension, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(adsbonline.time, "time", lambda: now[0])
    web = app_of(extension)
    assert web.get("/api/adsb/meter").json()["senders"] == []
    assert web.post("/api/adsb/meter/zero").status_code == 409
    for _ in range(15):
        now[0] += 2
        web.get("/api/adsb/meter")
    assert abs(web.post("/api/adsb/meter/zero").json()["change"]) < 8
    now[0] += 2
    assert web.get("/api/adsb/meter").json()["senders"][0]["hex"] == "4b3fff"


def app_of(ext):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    ext.routes(app)
    return TestClient(app)


def wait_for(what):
    end = time.monotonic() + 10
    while not what():
        assert time.monotonic() < end
        time.sleep(0.02)


def test_the_dashboard_compares_only_when_asked_and_keeps_the_result(extension, monkeypatch):
    monkeypatch.setattr(adsbonline, "ASK_S", 0.05)
    monkeypatch.setattr(adsbonline, "THERE_S", 0.0)
    client = app_of(extension)
    before = client.get("/api/adsb/online").json()
    assert before["report"] is None and not before["running"] and not before["earlier"]
    assert client.post("/api/adsb/online", json={"minutes": 10}).json()["running"]
    assert client.post("/api/adsb/online", json={"minutes": 10}).status_code == 409
    wait_for(lambda: extension.comparison.answers >= 2)
    after = client.post("/api/adsb/online/stop").json()
    assert not after["running"] and after["report"]["aircraft"]["all"] > 5
    assert 0 < after["report"]["aircraft"]["heard"] < after["report"]["aircraft"]["all"]
    [run] = after["earlier"]
    assert run["aircraft"] == after["report"]["aircraft"] and "now" not in run
    assert extension._load() == [run]


def test_the_dashboard_says_why_it_cannot_compare(extension, monkeypatch):
    client = app_of(extension)
    assert client.post("/api/adsb/online", json={"minutes": 0}).status_code == 409
    monkeypatch.setattr(type(extension), "simulated", False)
    refused = client.post("/api/adsb/online", json={"minutes": 10})
    assert refused.status_code == 409 and "position" in refused.json()["detail"]

    def fails(place, nm):
        raise ValueError("no answer from adsb.fi: no network")

    monkeypatch.setattr(adsbonline, "ask", fails)
    monkeypatch.setattr(type(extension), "place", lambda self: HOME)
    client.post("/api/adsb/online", json={"minutes": 10})
    wait_for(lambda: not extension.running)
    said = client.get("/api/adsb/online").json()
    assert "no network" in said["problem"] and not said["earlier"]


def test_a_broken_file_of_earlier_results_is_no_trouble(extension):
    extension._file().parent.mkdir(parents=True, exist_ok=True)
    for text in ("", "{}", "[1, 2]", "nonsense"):
        extension._file().write_text(text)
        assert extension._load() == []


def test_it_asks_further_around_once_the_antenna_hears_that_far():
    comparison = Comparison(HOME)
    assert comparison.reach_nm() == 100
    for now in (1e9, 1e9 + 30):
        comparison.own([own(["400001"], now)], now)
        comparison.online([plane(1, 0, 150, 11000, now), plane(2, 0, 180, 11000, now)], now)
    assert comparison.reach_nm() == 215
