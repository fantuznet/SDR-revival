"""The station watch: states from the network view, and a quiet station that alerts."""

from __future__ import annotations

import itertools
import os
import time
from io import StringIO
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.store import Store
from sdrbox.userdata import JsonFile

from sdrbox import (
    alerts,
    cli,
    dmr_heard,
    netdemo,
    networks,
    stationwatch,
    tetra,
    tetrapol,
    userdata,
)

# The demo scene's channels (sdrbox/netdemo.py).
DMR_CONTROL = 439_100_000
TETRA_MAIN = 420_112_500
POL_CELL = 391_050_000


def demo_view(now):
    """A combined view built from the made-up scene, as the box builds it live."""
    store = Store(":memory:")
    for sl in (["tetra:420.3M"], ["dmr:438.8M"], ["tetrapol:392M"]):
        given = {"command": "netwatch", "slices": sl, "search": [], "rate": 2_400_000, "dwell": 10}
        for line in itertools.islice(netdemo.lines("hackrf", given, clock=lambda: now), 0, 400):
            if line:
                store.add("netwatch@hackrf", line, now)
    raw = {
        name: mod.new_reader().raw(store, 24.0, now + 2)
        for name, mod in (("tetra", tetra), ("dmr", dmr_heard), ("tetrapol", tetrapol))
    }
    store.close()
    return networks.build(raw["tetra"], raw["dmr"], lambda s: "hackrf", None, raw["tetrapol"])


# -- parsing --------------------------------------------------------------------------------


def test_parse_entry_good_and_bad():
    e = stationwatch.parse_entry("dmr", "439.1M", "Home")
    assert e == {"system": "dmr", "hz": 439_100_000, "name": "Home"}
    assert stationwatch.parse_entry("TETRA", "420.1125M")["system"] == "tetra"
    with pytest.raises(stationwatch.WatchError):
        stationwatch.parse_entry("fm", "439.1M")
    with pytest.raises(stationwatch.WatchError):
        stationwatch.parse_entry("dmr", "not a frequency")
    with pytest.raises(stationwatch.WatchError):
        stationwatch.parse_entry("dmr", "5G")  # outside 30 MHz - 1 GHz


# -- states from the view -------------------------------------------------------------------


def test_states_on_air_quiet_and_nobody_listening():
    now = time.time()
    view, looks = demo_view(now)
    entries = [
        {"system": "dmr", "hz": DMR_CONTROL, "name": "Home"},
        {"system": "tetra", "hz": TETRA_MAIN, "name": None},
        {"system": "dmr", "hz": 430_000_000, "name": "Nowhere"},  # no radio covers it
    ]
    by_id = {
        s["id"]: s for s in stationwatch.judge(entries, view, looks, 600.0, now + 2)["stations"]
    }
    home = by_id[f"dmr:{DMR_CONTROL}"]
    assert home["state"] == stationwatch.ON_AIR
    assert home["level_db"] is not None and home["error_rate"] is not None and home["listening"]
    assert by_id[f"tetra:{TETRA_MAIN}"]["state"] == stationwatch.ON_AIR
    nowhere = by_id["dmr:430000000"]
    assert nowhere["state"] == stationwatch.NOT_LISTENING and not nowhere["listening"]
    assert nowhere["says"] == "nobody listening"

    # The heard channels that are not on the list are offered for quick adding.
    available = stationwatch.judge(entries, view, looks, 600.0, now + 2)["available"]
    assert any(a["system"] == "tetrapol" for a in available)
    assert not any(a["id"] == f"dmr:{DMR_CONTROL}" for a in available)


def _one_channel_view(system, hz, last, state=networks.HEARD):
    """A view with one channel, heard at `last`, for the state tests."""
    ch = {
        "system": system,
        "frequency_hz": hz,
        "state": state,
        "last": last,
        "read_share": 0.95,
        "load": 0.1,
        "encryption": None,
        "site": None,
        "role": None,
        "radios": [{"device": "hackrf", "level_db": -72.0}],
    }
    return {"networks": [{"id": "1", "system": system, "channels": [ch]}], "others": []}


def _looks_at(system, hz, when):
    """A `Looks` holding one radio that looked at `hz` at time `when`."""
    seen = {
        system: [
            {
                "station": "netwatch@hackrf",
                "freq": hz,
                "low_hz": hz - 50_000,
                "high_hz": hz + 50_000,
                "time": when,
                "scans": 1,
                "seconds": 10.0,
            }
        ]
    }
    return networks.Looks(seen, lambda s: "hackrf")


def test_a_just_heard_station_is_not_falsely_quiet_without_a_look_since():
    # The station was heard at the most recent look and no radio has looked since
    # (a long netwatch round, or a schedule borrowed the radio). It must NOT alert
    # as quiet quiet_after later: nobody has had the chance to not-hear it.
    heard_at = 10_000.0
    view = _one_channel_view("dmr", DMR_CONTROL, last=heard_at)
    looks = _looks_at("dmr", DMR_CONTROL, when=heard_at)  # the only look was when it was heard
    entry = {"system": "dmr", "hz": DMR_CONTROL, "name": "Home"}
    row = stationwatch.state_of(entry, view, looks, 600.0, heard_at + 700)
    assert row["state"] != stationwatch.QUIET
    assert row["state"] == stationwatch.NOT_LISTENING and row["says"] == "listening"


def test_a_watched_station_goes_quiet_when_a_radio_listened_past_it():
    # The station was heard at T; a radio then kept listening well past quiet_after
    # and heard nothing. That is a real quiet alert.
    heard_at = 10_000.0
    now = heard_at + 700
    view = _one_channel_view("dmr", DMR_CONTROL, last=heard_at)
    looks = _looks_at("dmr", DMR_CONTROL, when=now)  # a fresh look, 700 s after last heard
    entry = {"system": "dmr", "hz": DMR_CONTROL, "name": "Home"}
    row = stationwatch.state_of(entry, view, looks, 600.0, now)
    assert row["state"] == stationwatch.QUIET and row["listening"]


def test_quiet_after_rejects_nan_and_clamps():
    # A NaN (or inf) quiet_after would make now - last <= quiet_after false for ever,
    # so every station would read quiet (or never on air): reject it.
    assert stationwatch.StationWatch._quiet_after({"quiet_after": float("nan")}) == (
        stationwatch.DEFAULT_QUIET_AFTER_S
    )
    assert stationwatch.StationWatch._quiet_after({"quiet_after": float("inf")}) == (
        stationwatch.DEFAULT_QUIET_AFTER_S
    )
    lo, hi = stationwatch.QUIET_AFTER_RANGE
    assert stationwatch.StationWatch._quiet_after({"quiet_after": 1.0}) == lo
    assert stationwatch.StationWatch._quiet_after({"quiet_after": 10 * hi}) == hi


# -- the health check feeds the alerts --------------------------------------------------------


def _manager(view, looks, demo=False):
    coord = SimpleNamespace(heard=lambda hours: (view, looks, {}))
    netwatch_ext = SimpleNamespace(watch=coord)
    return SimpleNamespace(
        extensions={"netwatch": netwatch_ext},
        health_checks=[],
        settings=SimpleNamespace(demo=demo),
        config=SimpleNamespace(sections={}),
    )


def test_health_results_and_resolve(tmp_path, monkeypatch):
    now = time.time()
    view, looks = demo_view(now)
    manager = _manager(view, looks)
    ext = stationwatch.StationWatch(
        manager, manager.config, allow_edit=True, file_path=tmp_path / "sw.json"
    )
    ext.add("dmr", DMR_CONTROL, "Home")

    # On the air now: a passing health result, nothing alerts.
    results = [dataclass_to_dict(r) for r in ext.watcher.health()]
    assert results and all(r["status"] == "PASS" for r in results)

    s = alerts.Settings(ntfy="https://ntfy.example/x")
    sent = []
    alerter = alerts.Alerter(
        s, sender=lambda *a, **k: sent.append(a) or {"ntfy": "ok"}, clock=lambda: now
    )
    alerter.evaluate(results)
    assert not sent  # a PASS never alerts

    # The station falls silent while a radio keeps listening PAST it: a FAIL, so an alert
    # goes out. The view still shows it last heard ~now, but at now+700 a radio has looked
    # there again and not heard it -- a look after the last reception is what makes it quiet.
    stale_view, _ = demo_view(now)
    _, fresh_looks = demo_view(now + 700)
    ext.watcher._netwatch = lambda: SimpleNamespace(
        heard=lambda hours: (stale_view, fresh_looks, {})
    )
    monkeypatch.setattr(stationwatch.time, "time", lambda: now + 700)
    down = [dataclass_to_dict(r) for r in ext.watcher.health()]
    assert any(r["status"] == "FAIL" and r["check"] == "quiet" for r in down)
    alerter.clock = lambda: now + 700
    alerter.evaluate(down)
    assert sent and "new problem" in sent[-1][1]

    # Back on the air: a fresh view hears it again, so the alert resolves by itself.
    fresh_view, fresh_looks = demo_view(now + 700)
    ext.watcher._netwatch = lambda: SimpleNamespace(
        heard=lambda hours: (fresh_view, fresh_looks, {})
    )
    monkeypatch.setattr(stationwatch.time, "time", lambda: now + 702)
    back = [dataclass_to_dict(r) for r in ext.watcher.health()]
    assert all(r["status"] == "PASS" for r in back)
    alerter.clock = lambda: now + 702
    alerter.evaluate(back)
    assert "resolved" in sent[-1][1]


def dataclass_to_dict(r):
    return {"device": r.device, "check": r.check, "status": r.status, "detail": r.detail}


# -- a station that stays away ----------------------------------------------------------------


class _Watch:
    """A network watch: one channel heard at the given times, one radio that looks when told."""

    def __init__(self, clock):
        self.clock, self.heard_at, self.looked_at = clock, [], []

    def heard(self, hours):
        since = self.clock() - hours * 3600
        heard = [t for t in self.heard_at if t >= since]
        looks = [t for t in self.looked_at if t >= since]
        view = _one_channel_view("dmr", DMR_CONTROL, max(heard)) if heard else NOTHING_HEARD
        return view, _looks_at("dmr", DMR_CONTROL, max(looks)) if looks else NO_LOOKS, {}


NOTHING_HEARD = {"networks": [], "others": []}
NO_LOOKS = networks.Looks({}, lambda s: "hackrf")
STEP_S = 300.0  # the health check comes every five minutes


class _Box:
    """The station watch of a box with one station on its list, and the alerts it sends."""

    def __init__(self, tmp_path, monkeypatch, start=1_000_000.0):
        self.now, self.sent, self.folder = start, [], tmp_path
        monkeypatch.setattr(stationwatch.time, "time", lambda: self.now)
        self.watch = _Watch(lambda: self.now)
        self.alerter = alerts.Alerter(
            alerts.Settings(ntfy="https://ntfy.example/x"),
            sender=lambda s, title, text, prio: self.sent.append((title, text)) or {},
            clock=lambda: self.now,
        )
        self.start()
        self.ext.add("dmr", DMR_CONTROL, "Home")

    def start(self):
        manager = _manager(None, None)
        manager.extensions["netwatch"].watch = self.watch
        self.ext = stationwatch.StationWatch(
            manager, manager.config, allow_edit=True, file_path=self.folder / "sw.json"
        )

    def run(self, hours, on_air=False, listening=True):
        """The health check for so long; returns its last result."""
        for _ in range(round(hours * 3600 / STEP_S)):
            self.now += STEP_S
            if listening:
                self.watch.looked_at.append(self.now)
                if on_air:
                    self.watch.heard_at.append(self.now)
            results = [dataclass_to_dict(r) for r in self.ext.watcher.health()]
            self.alerter.evaluate(results)
        return results[0]

    def titles(self):
        return [title.split(": ")[1] for title, _ in self.sent]

    def panel(self, hours=stationwatch.PANEL_HOURS):
        return self.ext.watcher.states(hours)["stations"][0]


def test_a_station_that_stays_off_the_air_stays_an_open_problem(tmp_path, monkeypatch):
    """The view holds 2 hours: once the last reception was older, the alert ended with
    "resolved" while the station was still off (issue 502)."""
    box = _Box(tmp_path, monkeypatch)
    box.run(1, on_air=True)
    last = box.now
    assert box.run(5)["status"] == "FAIL"
    assert box.titles() == ["1 new problem(s)"]
    result = box.run(25)  # longer than the panel looks back
    assert result["status"] == "FAIL" and "not heard for 30 h while hackrf listens" in str(result)
    assert "resolved" not in box.titles()
    assert box.panel()["state"] == stationwatch.QUIET and box.panel()["last"] == last
    box.run(0.5, on_air=True)
    assert box.titles()[-1] == "resolved"
    assert box.panel()["state"] == stationwatch.ON_AIR


def test_a_radio_that_goes_away_does_not_end_the_problem(tmp_path, monkeypatch):
    box = _Box(tmp_path, monkeypatch)
    box.run(1, on_air=True)
    box.run(1)
    result = box.run(4, listening=False)
    assert result["status"] == "FAIL" and "no radio is listening there now" in result["detail"]
    assert "resolved" not in box.titles()
    row = box.panel()
    assert row["state"] == stationwatch.QUIET and not row["listening"]
    assert row["says"] == "quiet, no radio there now"
    box.ext.manager.extensions.clear()  # and without the network watch at all
    assert box.run(0.1)["status"] == "WARN"
    assert "resolved" not in box.titles()


def test_a_restart_does_not_forget_a_quiet_station(tmp_path, monkeypatch):
    box = _Box(tmp_path, monkeypatch)
    box.run(1, on_air=True)
    box.run(1)
    box.start()
    box.now += 30 * 3600  # off for more than a day
    assert box.run(0.5)["status"] == "FAIL"
    box.run(0.5, on_air=True)
    box.start()
    assert box.run(0.1, listening=False)["status"] == "PASS"


def test_a_station_that_went_quiet_before_a_start_is_found(tmp_path, monkeypatch):
    """Off the air since some hours when the box, or the list, is new."""
    box = _Box(tmp_path, monkeypatch)
    box.watch.heard_at.append(box.now - 5 * 3600)
    assert box.run(0.1)["status"] == "FAIL"


def test_a_radio_that_goes_away_from_a_station_on_the_air_is_no_problem(tmp_path, monkeypatch):
    box = _Box(tmp_path, monkeypatch)
    box.run(1, on_air=True)
    assert box.run(30, listening=False)["status"] == "PASS"
    assert box.sent == []


def test_a_station_taken_off_the_list_is_forgotten(tmp_path, monkeypatch):
    box = _Box(tmp_path, monkeypatch)
    box.run(1, on_air=True)
    box.run(1)
    box.ext.remove(f"dmr:{DMR_CONTROL}")
    assert box.ext.watcher.health() == []
    box.ext.add("dmr", DMR_CONTROL, "Home")
    box.watch.heard_at.clear()
    assert box.run(0.1)["detail"] == "not heard yet while hackrf listens"


def test_the_quiet_stations_are_kept_in_the_box_even_if_the_disk_is_full(tmp_path, monkeypatch):
    box = _Box(tmp_path, monkeypatch)

    def full(*_a):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(box.ext.quiet, "update", full)
    box.run(1, on_air=True)
    assert box.run(5)["status"] == "FAIL"


def test_a_channel_that_was_only_announced_was_not_heard():
    """A control channel names its neighbours: the time of that is not a reception."""
    now = 10_000.0
    view = _one_channel_view("dmr", DMR_CONTROL, last=now - 5, state=networks.COVERED)
    view["networks"][0]["channels"][0]["radios"] = []
    looks = _looks_at("dmr", DMR_CONTROL, when=now)
    entry = {"system": "dmr", "hz": DMR_CONTROL, "name": "Home"}
    row = stationwatch.state_of(entry, view, looks, 600.0, now)
    assert row["last"] is None and row["listening"] and row["says"] == "not heard yet"
    before = {"last": now - 9000, "quiet": True}
    quiet = stationwatch.state_of(entry, view, looks, 600.0, now, before)
    assert quiet["state"] == stationwatch.QUIET and quiet["last"] == now - 9000


# -- the API --------------------------------------------------------------------------------


def test_api_add_remove_and_read_only(tmp_path):
    now = time.time()
    view, looks = demo_view(now)

    manager = _manager(view, looks)
    editable = stationwatch.StationWatch(
        manager, manager.config, allow_edit=True, file_path=tmp_path / "sw.json"
    )
    app = FastAPI()
    editable.routes(app)
    client = TestClient(app)

    assert client.get("/api/stationwatch").json()["stations"] == []
    added = client.post(
        "/api/stationwatch/add", json={"system": "dmr", "freq": "439.1M", "name": "Home"}
    )
    assert added.status_code == 200
    state = client.get("/api/stationwatch").json()
    assert len(state["stations"]) == 1 and state["stations"][0]["name"] == "Home"
    assert state["can_edit"] is True
    bad = client.post("/api/stationwatch/add", json={"system": "fm", "freq": "1M"})
    assert bad.status_code == 422
    client.post("/api/stationwatch/remove", json={"id": f"dmr:{DMR_CONTROL}"})
    assert client.get("/api/stationwatch").json()["stations"] == []

    # A read-only dashboard refuses to change the list.
    locked = stationwatch.StationWatch(
        _manager(view, looks), manager.config, allow_edit=False, file_path=tmp_path / "sw2.json"
    )
    app2 = FastAPI()
    locked.routes(app2)
    c2 = TestClient(app2)
    assert (
        c2.post("/api/stationwatch/add", json={"system": "dmr", "freq": "439.1M"}).status_code
        == 403
    )


def test_demo_seeds_a_few_stations(tmp_path):
    now = time.time()
    view, looks = demo_view(now)
    manager = _manager(view, looks, demo=True)
    ext = stationwatch.StationWatch(
        manager, manager.config, allow_edit=False, file_path=tmp_path / "sw.json"
    )
    ids = {e["system"] for e in ext.entries()}
    assert ids == {"dmr", "tetra", "tetrapol"}


# -- the list of the box: the command, the demo, a file that cannot be read ----------------------


@pytest.fixture
def box_folder(monkeypatch, tmp_path):
    """The folder of an installed box, and a home for the user of the command."""
    folder = tmp_path / "state"
    folder.mkdir()
    monkeypatch.setattr(userdata, "STATE", folder)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    return folder


def _command(tmp_path, *argv):
    stations = tmp_path / "stations.yaml"
    stations.write_text("devices: {}\nstations: {}\n")
    out = StringIO()
    code = cli.main(["--config", str(stations), "stationwatch", *argv], out)
    return code, out.getvalue()


def test_the_command_changes_the_list_that_the_dashboard_reads(box_folder, tmp_path):
    manager = _manager(*demo_view(time.time()))
    ext = stationwatch.StationWatch(manager, manager.config, allow_edit=False)
    assert ext.entries() == []
    assert _command(tmp_path, "add", "dmr", "439.1M", "--name", "Home") == (0, "watching Home\n")
    assert ext.entries() == [{"system": "dmr", "hz": DMR_CONTROL, "name": "Home"}]
    db = str(tmp_path / "none.db")
    code, said = _command(tmp_path, "show", "--db", db)
    assert code == 0 and "Home" in said and said.rstrip().endswith("dmr:439100000")
    code, said = _command(tmp_path, "remove", "dmr:1")
    assert code == 2 and "not on the list" in said
    assert _command(tmp_path, "remove", "dmr:439100000")[0] == 0
    assert ext.entries() == []


def test_a_user_who_may_not_change_the_list_is_told_so(box_folder, tmp_path, monkeypatch, caplog):
    """The command said "watching" and wrote a list in the user's home, which nothing reads."""

    def refused(*_a, **_k):
        raise PermissionError(13, "Permission denied")

    def advised(said):  # Windows has no sudo
        return ("put sudo before the command" in said) == (os.name == "posix")

    monkeypatch.setattr(userdata, "_writable", lambda path: False)
    monkeypatch.setattr(userdata, "_is_root", lambda: False)
    with monkeypatch.context() as m:
        m.setattr(userdata.tempfile, "mkstemp", refused)
        code, said = _command(tmp_path, "add", "dmr", "439.1M")
    assert code == 2 and "Permission denied" in said and advised(said) and "watching" not in said
    assert not (tmp_path / "home").exists()
    _command(tmp_path, "add", "dmr", "439.1M")
    with monkeypatch.context() as m:
        m.setattr(userdata.fileio, "read_json", refused)
        for argv in (["show"], ["add", "dmr", "439.2M"], ["remove", "dmr:439100000"]):
            code, said = _command(tmp_path, *argv)
            assert code == 2 and "cannot read" in said and advised(said)
        assert caplog.records == []  # said once, not again in the log
    mine = str(tmp_path / "mine.json")
    assert _command(tmp_path, "add", "dmr", "439.3M", "--file", mine)[0] == 0
    assert list(JsonFile(mine).load()) == ["dmr:439300000"]


@pytest.mark.skipif(os.name == "nt", reason="there is no root")
def test_sudo_is_no_advice_for_root_or_for_a_damaged_list(box_folder, tmp_path, monkeypatch):
    """As root it said that a link "is damaged", and to put sudo before the command."""
    path = box_folder / "stationwatch.json"
    for root in (True, False):
        path.write_text("{")
        monkeypatch.setattr(userdata, "_is_root", lambda root=root: root)
        code, said = _command(tmp_path, "add", "dmr", "439.1M")
        assert code == 2 and "is damaged" in said and "put sudo" not in said
    monkeypatch.setattr(userdata, "_is_root", lambda: True)
    path.rename(tmp_path / "elsewhere.json")
    path.symlink_to(tmp_path / "elsewhere.json")
    code, said = _command(tmp_path, "add", "dmr", "439.1M")
    assert code == 2 and "it is a link" in said
    assert "damaged" not in said and "put sudo" not in said


def test_a_list_that_cannot_be_read_is_a_warning(box_folder, monkeypatch):
    monkeypatch.setattr(userdata, "_is_root", lambda: False)  # root reads in a way of its own
    now = time.time()
    manager = _manager(*demo_view(now))
    first = stationwatch.StationWatch(manager, manager.config, allow_edit=True)
    first.add("dmr", DMR_CONTROL, "Home")
    first.quiet.update(f"dmr:{DMR_CONTROL}", {"last": now - 9000})

    def refused(path):
        if path.name == "stationwatch.json":
            raise PermissionError(13, "Permission denied")
        return read(path)

    read = userdata.fileio.read_json
    with monkeypatch.context() as m:
        m.setattr(userdata.fileio, "read_json", refused)
        ext = stationwatch.StationWatch(manager, manager.config, allow_edit=True)
        (result,) = ext.watcher.health()
        assert (result.status, result.check) == ("WARN", "list")
        assert "Permission denied" in result.detail
        app = FastAPI()
        ext.routes(app)
        client = TestClient(app)
        assert "Permission denied" in client.get("/api/stationwatch").json()["problem"]
        refusal = client.post("/api/stationwatch/add", json={"system": "dmr", "freq": "439.2M"})
        assert refusal.status_code == 409 and "Permission denied" in refusal.json()["detail"]
        section = SimpleNamespace(
            sections={"stationwatch": {"stations": [{"system": "dmr", "freq": "439.3M"}]}}
        )
        stationwatch.StationWatch(manager, section, allow_edit=True)  # the page still starts
    assert ext.watcher.memory.all()  # which ones are quiet is not forgotten with it
    assert [r.device for r in ext.watcher.health()] == ["Home"]
    assert client.get("/api/stationwatch").json()["problem"] == ""


def test_the_demo_keeps_its_stations_to_itself(box_folder, tmp_path):
    manager = _manager(*demo_view(time.time()), demo=True)
    ext = stationwatch.StationWatch(manager, manager.config, allow_edit=True)
    assert len(ext.entries()) == 3
    ext.add("dmr", "438.8M", "Mine")
    assert len(ext.entries()) == 4 and ext.watcher.health()
    assert list(box_folder.iterdir()) == [] and not (tmp_path / "home").exists()
    code, said = _command(tmp_path, "show")
    assert code == 1 and "No station is being watched" in said
