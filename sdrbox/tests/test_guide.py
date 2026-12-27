"""Guided paths (guide.py, guidepaths.py, guidechecks.py): every step points to a
panel, buttons and a document that exist, and the ticks follow what the box has."""

import dataclasses
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient
from sdrbox.calls import Calls
from sdrbox.checkup import Results
from sdrbox.cli import build_parser
from sdrbox.config import DeviceSpec
from sdrbox.guide import Guide
from sdrbox.guidechecks import Box
from sdrbox.guidepaths import GOALS, STEPS
from sdrbox.store import Store
from sdrbox.web import create_app

from sdrbox import extensions, guidechecks, pointing

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "sdrbox/src/sdrbox/static"
NOW = 1_790_000_000.0


def text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


@pytest.fixture
def built(client, tmp_path):
    """The demo box with every feature, as `sdrbox --simulate demo serve` makes it."""
    m = client.manager
    m.settings = dataclasses.replace(m.settings, data_dir=tmp_path / "data")
    args = build_parser().parse_args(
        ["serve", "--db", str(tmp_path / "m.db"), "--survey-dir", str(tmp_path / "survey"),
         "--data-dir", str(tmp_path / "data"), "--allow-edit", "--allow-tx"]
    )  # fmt: skip
    args.simulate = "demo"
    exts = extensions.build(args, m.config, m)
    yield m, exts
    m.extensions["store"].store.close()


def slug(heading: str) -> str:  # as index.html's slug()
    return "p-" + re.sub(r"[^a-z0-9]+", "-", heading.lower()).strip("-")


def panels_of(script: str) -> set[str]:
    source = text(STATIC / script)
    named = set(re.findall(r'panel\((?:true, |false, )?"(p-[a-z0-9-]+)"', source))
    heads = re.findall(r"<h2>([^<`$]+)", source)
    return named | {slug(h.replace("&amp;", "&").strip()) for h in heads}


# -- the steps point to what is there --------------------------------------------


def test_every_step_opens_a_panel_of_its_page(built):
    m, _ = built
    for s in STEPS.values():
        if s.panel.startswith("top-"):
            assert s.page == "home" and f'id="{s.panel}"' in text(STATIC / "index.html"), s.id
            continue
        assert s.ext in m.extensions, f"{s.id}: no feature {s.ext!r}"
        ext = m.extensions[s.ext]
        if s.panel:
            assert s.page == ext.page, f"{s.id}: {s.ext} is on {ext.page}"
            assert s.panel in panels_of(ext.script), f"{s.id}: {ext.script} has no {s.panel}"
        else:
            assert s.page in ("map", "point"), s.id
        if s.ask:  # point.js reads it from the address
            key, value = s.ask.split("=")
            source = text(STATIC / f"{s.page}.js") + text(STATIC / f"{s.page}.html")
            assert f'q.get("{key}")' in source and f'"{value}"' in source, s.id


def test_the_names_on_the_buttons_are_right():
    """What a step quotes stands on the dashboard, or is a word of the stations file."""
    files = [p for p in [*STATIC.glob("*.js"), *STATIC.glob("*.html")] if "guide" not in p.name]
    # The verdict of a clock measurement comes from the box.
    pages = "".join(map(text, [*files, STATIC.parent / "clockproof.py"])).replace("&amp;", "&")
    config = text(ROOT / "sdrbox/examples/stations.yaml") + text(ROOT / "docs/maintenance.md")
    for s in STEPS.values():
        for quoted in re.findall("“([^”]+)”", s.do + s.know):
            if quoted.startswith(("sdrbox ", "--")):
                command = quoted.split()[1] if " " in quoted else quoted
                assert command in text(ROOT / "docs/regions.md"), f"{s.id}: {quoted}"
            else:
                assert quoted in pages or quoted in config, f"{s.id}: {quoted}"


def test_every_document_and_heading_exists():
    def anchors(doc: Path) -> set[str]:
        heads = re.findall(r"^#+ (.+)$", text(doc), re.M)
        return {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in heads}

    for what in [*STEPS.values(), *GOALS]:
        name, _, anchor = what.doc.partition("#")
        doc = ROOT / "docs" / name
        assert doc.is_file(), f"{what.id}: {name}"
        assert not anchor or anchor in anchors(doc), f"{what.id}: {what.doc}"


def test_the_paths_can_be_addressed():
    """?guide=GOAL.STEP: one dot, and one step per name."""
    assert len({g.id for g in GOALS}) == len(GOALS)
    for g in GOALS:
        assert re.fullmatch(r"[a-z]+", g.id) and 3 <= len(g.steps) <= 7, g.id
        assert len({s.id for s in g.steps}) == len(g.steps), g.id
        for s in g.steps:
            assert STEPS[s.id] is s, f"two steps are called {s.id}"
            assert re.fullmatch(r"[a-z-]+", s.id), s.id
            assert s.know.endswith(".") and s.do.endswith("."), s.id


# -- what the box has done -------------------------------------------------------


def test_the_demo_box_knows_what_it_did(built, tmp_path):
    m, _ = built
    view = m.extensions["guide"].guide.view()
    assert view["simulated"] is True
    steps = view["steps"]
    assert steps["radios"]["state"] == "done" and "connected" in steps["radios"]["said"]
    assert steps["place"]["state"] == "done"
    assert steps["passes"]["said"] == "Schedule meteor-passes is on"
    assert steps["lock"]["state"] == steps["bearing"]["state"] == "open"
    assert not m.extensions["guide"].guide._broken, "a check failed"
    first = view["goals"][0]
    assert first["id"] == "first" and first["next"] == "listen" and view["begin"] == "first"
    # A simulated box writes nothing.
    assert not (tmp_path / "data" / "guide.json").exists()


def test_bearings_messages_and_surveys_are_read(built, tmp_path):
    m, _ = built
    guide = Guide(m, None, clock=lambda: NOW)
    m.message_store.add("adsb", {"hex": "4b1805"}, NOW - 60, "readsb")
    hunts = m.extensions["foxhunt"].hunts
    hunts.add("fox", {"freq": 145.5e6, "bearing": 90, "lat": 47.0, "lon": 8.0})
    steps = guide.view()["steps"]
    # The demo's own station may have sent newer ones by now.
    assert steps["aircraft"]["state"] == "done" and steps["aircraft"]["time"] >= NOW - 60
    assert "aircraft" in steps["decode"]["said"]
    assert steps["bearing"]["said"] == "Hunt “fox”: 1 bearing"
    assert steps["crossing"]["state"] == "open"
    hunts.add("fox", {"freq": 145.5e6, "bearing": 0, "lat": 46.9, "lon": 8.1})
    turn = [[a, -80 + 20 * max(0, 1 - abs((a - 120 + 180) % 360 - 180) / 60), -80, a / 6]
            for a in range(0, 361, 10)]  # fmt: skip
    m.extensions["pointing"].sweeps.save(
        pointing.clean_sweep({"freq": 145.5e6, "name": "roof", "samples": turn}, NOW - 30)
    )
    guide._seen = None
    steps = guide.view()["steps"]
    assert steps["crossing"]["state"] == "done"
    assert steps["pattern"]["time"] == NOW - 30 and "roof, beam" in steps["pattern"]["said"]


def test_three_checks_of_one_kind_say_how_well_you_point(tmp_path):
    checks = pointing.Checks(tmp_path)
    b = box(pointing=NS(checks=checks))
    assert guidechecks.pointing_checked(b) == guidechecks.Found(False, "No check yet.")
    # Two with the compass and one by hand say nothing yet, for either.
    for n, (off, by) in enumerate(((4, "compass-top"), (6, "hand"), (8, "compass-top"))):
        checks.add(pointing.clean_check({"true": 90, "measured": 90 + off, "by": by}, NOW + n))
    got = guidechecks.pointing_checked(b)
    assert not got.done and got.said == "3 checks so far, three of one kind are needed."
    body = {"true": 350, "measured": 356, "by": "compass-top"}
    checks.add(pointing.clean_check(body, NOW + 60))
    checks.add(pointing.clean_check({"true": 90, "measured": 91, "by": "hand"}, NOW + 90))
    assert guidechecks.pointing_checked(b) == guidechecks.Found(
        True, "3 checks: 6° off on average, varying by 2°", NOW + 60
    )


def test_a_call_counts_only_from_an_amateur_band(built, tmp_path):
    m, _ = built
    b = box(calls=m.extensions["calls"])  # the demo's calls, one of them newer in test mode
    got = guidechecks.amateur_call(b)
    assert got.done and re.fullmatch(r"DMR call of 7 s with 0\.0 % wrong bits", got.said)
    # A real box: files in the calls folder, and no program is started to read them.
    calls = Calls(NS(settings=NS(data_dir=tmp_path, demo=False)), None)
    calls.ask = None
    b = box(calls=calls)
    nothing = guidechecks.Found(False, "No call from an amateur band kept yet.")
    assert guidechecks.amateur_call(b) == nothing
    day = calls.folder / "2026-12-26"
    day.mkdir(parents=True)

    def keep(stem, kind):
        about = {"system": "tetra", "seconds": 9.4, "error_rate": 0.031, "start": NOW}
        about["until"] = time.time() + 60  # past its time, a call is as good as deleted
        (day / f"{stem}.json").write_text(json.dumps({**about, "allowed": {"kind": kind}}))

    keep("190001-451.21250-1", "test")
    (day / "190002-438.51250-1.json").write_text("{half")
    (day / "notes.json").write_text("{}")
    assert guidechecks.amateur_call(b) == nothing
    # A text message has no length and no error rate, and is not what the step asks for.
    text = {"kind": "text", "system": "dmr", "text": "hello", "start": NOW}
    text |= {"allowed": {"kind": "amateur"}, "until": time.time() + 60}
    (day / "190003-438.51250-1.json").write_text(json.dumps(text))
    assert guidechecks.amateur_call(b) == nothing
    keep("190000-438.90000-3", "amateur")
    assert guidechecks.amateur_call(b) == guidechecks.Found(
        True, "TETRA call of 9 s with 3.1 % wrong bits", NOW
    )


def test_the_last_comparison_with_online_data_is_told():
    runs = []
    b = box(adsbonline=NS(runs=runs))
    assert guidechecks.missed(b) == guidechecks.Found(False, "Not compared with online data yet.")
    runs.append({"to": NOW - 60, "aircraft": {"heard": 9, "all": 9}, "total": {"share": 1.0}})
    runs.append({"to": NOW, "aircraft": {"heard": 14, "all": 40}, "total": {"share": 0.314}})
    said = "14 of 40 aircraft in sight heard, 31 % of the time"
    assert guidechecks.missed(b) == guidechecks.Found(True, said, NOW)
    runs[-1]["total"]["share"] = None  # too few to say
    assert guidechecks.missed(b).said == "14 of 40 aircraft in sight heard"


def test_only_a_check_up_without_a_clock_counts_as_done(tmp_path):
    results = Results(tmp_path / "checkups.json", clock=lambda: NOW)
    b = box(checkup=NS(results=results, demo=False))
    assert guidechecks.disturbed(b) == guidechecks.Found(False, "No station check-up yet.")
    row = {
        "event": "steady", "device": "stick", "time": NOW - 60, "freq": 1090e6, "rate": 2.4e6,
        "gain": 30, "floor_dbfs_hz": -110, "clip_pct": 0, "carriers": [], "comb": {"verdict": "yes"},
    }  # fmt: skip
    assert results.add(row) == ""
    said = "stick at 1090 MHz: lines of a reference clock. The panel says what helps."
    assert guidechecks.disturbed(b) == guidechecks.Found(False, said)
    # A made-up one on a real box, and one that did not look for a clock, say nothing.
    results.add({**row, "time": NOW, "simulated": True, "comb": {"verdict": "no"}})
    results.add({**row, "time": NOW, "comb": None})
    assert guidechecks.disturbed(b).said == said
    results.add({**row, "time": NOW, "comb": {"verdict": "no"}})
    said = "stick at 1090 MHz: no sign of a reference clock"
    assert guidechecks.disturbed(b) == guidechecks.Found(True, said, NOW)


def test_the_newest_message_counts(tmp_path):
    b = box()
    assert guidechecks.aircraft(b).said == "No aircraft heard yet."
    b = box()
    b.manager.message_store = Store(tmp_path / "m.db")
    for hour in (3, 1, 2):
        b.manager.message_store.add(f"radio{hour}", {"hex": "4b1805"}, NOW - hour * 3600, "readsb")
    assert guidechecks.aircraft(b) == guidechecks.Found(
        True, "Aircraft heard by radio1", NOW - 3600
    )
    b.manager.message_store.close()


def test_weather_and_amateur_passes_are_told_apart():
    plans = [
        NS(name="weather", enabled=True, satellites=["METEOR-M2-3"], tune=False),
        NS(name="amateur", enabled=False, satellites=["ISS"], tune=True),
        NS(name="evening", enabled=True, satellites=None, tune=False),
    ]
    empty = {"kind": "signals", "state": "empty", "satellite": "SO-50", "time": "2026-12-26T10:00Z"}
    iss = {**empty, "state": "done", "satellite": "ISS", "packets": 3, "pictures": [{}]}
    meteor = {"satellite": "METEOR-M2-3", "frames": 1880, "time": "2026-12-25T10:00:00+00:00"}
    kept = [empty]
    b = box(satpictures=NS(decoder=NS(passes=lambda: kept)))
    b.manager.scheduler = NS(schedules=plans)
    assert guidechecks.passes_planned(b).said == "Schedule weather is on"
    assert not guidechecks.amateur_planned(b).done
    plans[1].enabled = True
    assert guidechecks.amateur_planned(b).said == "Schedule amateur is on"
    assert guidechecks.amateur_read(b).said == "1 pass recorded, nothing read yet."
    assert not guidechecks.recorded(b).done
    kept[:] = [empty, iss, meteor]
    assert guidechecks.amateur_read(b).said == "ISS: 1 picture, 3 packets"
    assert guidechecks.recorded(b).said == "METEOR-M2-3 recorded, 1880 frames"
    assert not guidechecks.picture(b).done, "a picture from the ISS is not one of the weather"


def test_the_history_needs_days():
    def kept(first, last):
        history = NS(first_hour=lambda: first, last_hour=lambda: last)
        return guidechecks.history(box(netwatch=NS(history=NS(history=lambda: history))))

    assert not kept(None, 100).done
    assert kept(90, 100).said == "The history began 11 hours ago."
    assert kept(40, 100).done and "goes back 2 days" in kept(40, 100).said
    off = NS(history=NS(history=lambda: None))  # --no-store
    assert not guidechecks.history(box(netwatch=off)).done


def radio(driver="rtlsdr", **kw):
    return NS(spec=DeviceSpec(kw.pop("name", "r"), {"driver": driver}, **kw), device=NS(key="k"))


def box(radios=None, sections=None, **ext):
    config = NS(sections=sections or {}, source=None)
    manager = NS(resolved=radios or {}, config=config, extensions=ext)
    return Box(manager, NOW)


def test_what_a_radio_lacks_is_said():
    rtl, x115 = radio(), radio("bladerf")
    b = box({"nesdr": rtl})
    assert "HackRF One" in guidechecks.no_input(b)
    assert guidechecks.no_dab(b) == guidechecks.no_input(b)
    assert guidechecks.no_crystal(b) == "" == guidechecks.no_aircraft(b) == guidechecks.no_uhf(b)
    assert guidechecks.no_second_uhf(b).endswith("Connected: 1.")
    b = box({"blade": x115})
    assert guidechecks.no_input(b) == ""
    assert guidechecks.no_dab(b) == "blade cannot tune to DAB+ (174 to 240 MHz)."
    assert "137 MHz" in guidechecks.no_vhf(b)
    assert guidechecks.no_crystal(b) == "Every connected radio has a clock input."
    b = box({"nesdr": rtl, "blade": x115})
    assert guidechecks.no_second_uhf(b) == ""
    gone = NS(spec=rtl.spec, device=None)
    b = box({"nesdr": gone})
    assert not guidechecks.radios(b).done and "1090" in guidechecks.no_aircraft(b)


def clock(**kw):
    return NS(view=lambda: {"bodnar": [], "devices": [], "gnss_checked": NOW, **kw})


def test_the_gps_clock_step_by_step():
    def bodnar(**status):
        return clock(bodnar=[{"model": "LBE-1421", "status": status}])

    lock = guidechecks.lock(box(clock=bodnar(locked=True, sat_lock=True)))
    assert (lock.done, lock.time) == (True, NOW)
    assert "no GPS lock" in guidechecks.lock(box(clock=bodnar(locked=False, sat_lock=False))).said
    assert "output" in guidechecks.lock(box(clock=bodnar(locked=False, sat_lock=True))).said
    # A clock that a program without rights cannot read is no clock seen.
    unread = clock(bodnar=[{"model": "LBE-1421", "status": None}])
    assert "found on USB" in guidechecks.lock(box(clock=unread)).said

    def row(name, state, proof=None):
        return {"name": name, "state": state, "reading": {"checked": NOW - 9}, "proof": proof}

    rows = [row("airspy", "external"), row("hackrf", "present"), row("blade", "unknown")]
    cable = guidechecks.cable(box(clock=clock(devices=rows)))
    assert cable.done and cable.time == NOW - 9
    assert cable.said == "airspy on the external clock. hackrf: a signal at the input"
    assert "lost" in guidechecks.cable(box(clock=clock(devices=[row("airspy", "lost")]))).said

    weak = {"ppm": 0.12, "verdict": "weak", "verdict_text": "fits, but no proof", "time": NOW}
    good = {"ppm": 0.001, "verdict": "match", "verdict_text": "follows", "time": NOW - 5}
    b = box(clock=clock(devices=[row("a", "external", weak)]))
    assert guidechecks.proof(b) == guidechecks.Found(False, "a: +0.120 ppm, fits, but no proof")
    b = box(clock=clock(devices=[row("a", "external", weak), row("b", "external", good)]))
    assert guidechecks.proof(b).done and guidechecks.proof(b).time == NOW - 5

    b = box({"a": radio("airspy", clock="external"), "r": radio()})
    assert guidechecks.expected(b).said == "clock: external for a"


def test_the_drift_needs_days():
    day = guidechecks.DAY_S

    def entries(*days):
        return [
            {
                "kind": "ppm",
                "device": "r",
                "time": NOW + d * day,
                "ppm": 1.0 + d / 10,
                "method": "dab",
            }
            for d in days
        ]

    b = box({"r": radio(), "s": radio()})
    b.manager.calibration_entries = lambda: entries(0, 1)
    assert not guidechecks.followed(b).done
    assert guidechecks.crystals(b).said == "1 of 2 measured: r +1.1 ppm"
    b = box({"r": radio()})
    b.manager.calibration_entries = lambda: entries(0, 1, 4)
    found = guidechecks.followed(b)
    assert found.done and found.said.startswith("r: 3 results over 4 days, +0.1")
    assert guidechecks.crystals(b).done


# -- keeping it --------------------------------------------------------------------


@pytest.fixture
def real(client, tmp_path):
    """A guide that keeps its progress, on a box without any other feature."""
    client.manager.extensions = {}
    path = tmp_path / "data" / "guide.json"
    return path, lambda: Guide(client.manager, path, clock=lambda: NOW)


def test_done_once_stays_done(real, client):
    path, make = real
    assert make().view()["steps"]["radios"]["state"] == "done"
    kept = json.loads(text(path))
    assert kept["done"]["radios"] == {"time": NOW, "by": "box"}
    client.manager.resolved = {}
    later = make().view()
    row = later["steps"]["radios"]
    assert row["state"] == "done" and row["time"] == NOW
    assert row["said"] == "Now: No radio of the stations file is connected."
    # Without a radio the paths begin where none is needed ... if that were here.
    assert later["steps"]["experiment"]["state"] == "blocked"


def test_a_tick_by_hand_and_back(real, client):
    path, make = real
    guide = make()
    assert guide.tick("lock", True)["steps"]["lock"]["by"] == "you"
    assert make().view()["steps"]["lock"]["state"] == "done"
    guide.tick("lock", False)
    assert "lock" not in json.loads(text(path))["done"]
    with pytest.raises(KeyError):
        guide.tick("nothing", True)
    # What the box sees itself later wins over the tick.
    guide.tick("lock", True)
    ok = [{"model": "LBE-1421", "status": {"locked": True}}]
    client.manager.extensions = {"clock": clock(bodnar=ok)}
    assert guide.tick("map", True)["steps"]["lock"]["by"] == "box"


@pytest.mark.parametrize(
    "bad",
    ["", "{", "[]", '{"done": []}', '{"done": {"map": 1}}', '{"done": {"map": {"time": "x"}}}'],
)
def test_a_damaged_file_starts_afresh(real, bad):
    path, make = real
    path.parent.mkdir()
    path.write_text(bad, encoding="utf-8")
    assert make().tick("map", True)["steps"]["map"]["state"] == "done"
    assert json.loads(text(path))["done"]["map"]["by"] == "you"


def test_steps_of_another_version_are_left_out(real):
    path, make = real
    path.parent.mkdir()
    old = {
        "map": {"time": 5, "by": "you"},
        "gone": {"time": 5, "by": "you"},
        "lock": {"time": -1, "by": "you"},
    }
    path.write_text(json.dumps({"done": old}), encoding="utf-8")
    assert set(make().done.steps) == {"map"}


def test_a_folder_that_cannot_be_written(real, caplog):
    path, make = real
    path.parent.write_text("a file, not a folder")
    guide = make()
    guide.tick("map", True)
    guide.tick("listen", True)
    assert guide.view()["steps"]["map"]["state"] == "done"
    assert sum("cannot keep" in r.message for r in caplog.records) == 1


def test_a_broken_source_hides_nothing_else(real, client, caplog):
    client.manager.extensions = {"clock": NS()}
    _, make = real
    guide = make()
    for _ in range(3):
        guide._seen = None
        steps = guide.view()["steps"]
    assert "cannot tell" in steps["lock"]["said"] and steps["radios"]["state"] == "done"
    assert sum("lock cannot be checked" in r.message for r in caplog.records) == 1


def test_a_schedule_can_be_made_without_its_panel(real):
    """The panel is missing until the stations file has a schedule: that is the step."""
    _, make = real
    row = make().view()["steps"]["passes"]
    assert (row["state"], row["here"], row["panel"]) == ("open", False, "")


def test_the_api(built, tmp_path):
    m, exts = built
    app = create_app(m, autostart=False, health_interval=3600, extensions=exts)
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:
        assert c.get("/guide").status_code == 200
        assert len(c.get("/api/guide").json()["goals"]) == len(GOALS)
        done = c.post("/api/guide/done", json={"step": "listen"}).json()
        assert done["steps"]["listen"]["by"] == "you"
        done = c.post("/api/guide/done", json={"step": "listen", "done": False}).json()
        assert done["steps"]["listen"]["state"] == "open"
        assert c.post("/api/guide/done", json={"step": "x"}).status_code == 404
        for bad in ({}, {"step": 1}, {"step": "listen", "done": "yes"}):
            assert c.post("/api/guide/done", json=bad).status_code == 400
        assert c.post("/api/guide/done", json=[]).status_code == 422
