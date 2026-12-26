"""Names in a hand-written stations file (sdrbox/names.py): each cost is tried out here,
so that `sdrbox check` neither invents one nor leaves one out."""

import io
import secrets
import urllib.parse
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient
from sdrbox.cli import main
from sdrbox.commands import Settings
from sdrbox.editor import NAME_RULE, StationsFile
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor
from sdrbox.web import create_app

from sdrbox import config as cfg
from sdrbox import fleet, fleetnode, health, names, remotes, scheduler

FINE = ("aprs", "ADS-B", "a.b_c-1", "433", "x" * 40)
RTL = {"match": {"driver": "rtlsdr", "serial": "00000001"}}


def station(name, radio="rtl", **more):
    entry = {"device": radio, "run": "decoder", "decoder": "readsb", "freq": "1090M"}
    return {"devices": {radio: RTL}, "stations": {name: {**entry, "autostart": False, **more}}}


def costs(data):
    return {(o.what, o.name): o.cost for o in names.odd(cfg.parse(data))}


@pytest.fixture
def box(tmp_path):
    """serve(data) -> (client with the dashboard's login, client with a fleet key)"""
    managers = []

    def serve(data):
        path = tmp_path / "stations.yaml"
        path.write_text(yaml.safe_dump(data))
        m = Manager(
            cfg.load(path),
            SimulatedBackend(DEMO_DEVICES),
            Settings(demo=True, data_dir=tmp_path),
            supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
        )
        managers.append(m)
        key, token = secrets.token_urlsafe(32), "t" * 40
        key_file = tmp_path / "fleet.key"
        key_file.write_text(f"control:{key}\n")
        key_file.chmod(0o600)
        ext = fleet.FleetExtension(
            fleet.Fleet([], fleetnode.Reporter(m)), fleetnode.Grant(key_file)
        )
        app = create_app(
            m, autostart=False, health_interval=3600, extensions=[ext], token=token,
            stations_file=StationsFile(path, tmp_path),
        )  # fmt: skip
        own, other = (
            TestClient(app, headers={"X-Sdrbox": "1", "Authorization": f"Bearer {b}"})
            for b in (token, key)
        )
        return own, other

    yield serve
    for m in managers:
        m.shutdown()


@pytest.mark.parametrize(
    "name",
    [*FINE, "my station", "käse", ".hidden", "-x", "a#b?c%d", "roof/watch", "x" * 41, "x" * 80,
     "x" * 81, ".", "..", "two\nlines", 433, 1.5, True, None],
)  # fmt: skip
def test_what_a_name_of_a_station_costs(box, name):
    own, other = box(station(name))
    said = costs(station(name)).get(("station", name), "")
    assert bool(said) == (name not in FINE)
    address = urllib.parse.quote(str(name), safe="")
    with own, other:
        started = own.post(f"/api/stations/{address}/start").status_code == 200
        own.post(f"/api/stations/{address}/stop")
        remote = other.post(f"/api/fleet/box/stations/{address}/start").status_code == 200
        own.post(f"/api/stations/{address}/stop")
        entry = {**station("x")["stations"]["x"], "gain": 20}
        saved = own.put(f"/api/stations/{address}", json={"station": entry})
        assert started == ("cannot start, stop or change" not in said)
        if started:
            assert remote == ("another box's Fleet page" not in said)
            assert (saved.status_code == 200) == (not said)
            if said:
                assert "only under another name" in said and NAME_RULE in saved.json()["detail"]
                new = {"station": entry, "rename_from": name}
                assert own.put("/api/stations/plain", json=new).status_code == 200


def test_a_number_in_quotes_is_a_name():
    """What the warning advises does help."""
    data = yaml.safe_load(
        "devices: {rtl: {match: {driver: rtlsdr}}}\n"
        "stations: {433: {device: rtl, run: free}, on: {device: rtl, run: free, autostart: false}}"
    )
    said = costs(data)
    assert "put it in quotes" in said["station", 433] and "reads this name as int" in str(said)
    assert "true or false (on, off, yes and no are)" in said["station", True]
    data["stations"] = {str(k): v for k, v in data["stations"].items()}
    assert costs(data) == {}


def test_a_recording_with_a_slash(tmp_path):
    """record-iq.sh and `sdrdsp record` put the name into the file's name."""
    recorder = {"run": "recorder", "decoder": None}
    dsp = {"run": "sdrdsp", "decoder": None, "command": "record"}
    for more in (recorder, dsp):
        assert "recordings fail unless" in costs(station("roof/iq", **more))["station", "roof/iq"]
        assert "recordings" not in costs(station("roof iq", **more))["station", "roof iq"]
    assert "recordings" not in costs(station("roof/iq"))["station", "roof/iq"]
    # The name a schedule gives instead has no slash.
    run = scheduler.Run("day/one", "roof/iq", "rtl", None, None)
    assert run.file_label() == "day-one"


def test_radios():
    owrx = {"run": "openwebrx", "decoder": None, "profiles": ["2m"]}
    assert costs(station("a", "roof rtl")) == {("radio", "roof rtl"): ""}  # nothing fails
    assert "open its page" in costs(station("a", "roof/rtl", **owrx))["radio", "roof/rtl"]
    assert "its profiles" in costs(station("a", "roof|rtl", **owrx))["radio", "roof|rtl"]
    assert "does nothing" in costs(station("a", ".."))["radio", ".."]
    # No station can name such a radio: `device: 433` is refused, and "433" is another name.
    alone = {"devices": {433: RTL}}
    assert "no station can use it" in costs(alone)["radio", 433]
    for device in (433, "433"):
        with pytest.raises(cfg.ConfigError, match="unknown device"):
            cfg.parse({**alone, "stations": {"a": {"device": device, "run": "free"}}})


def test_schedules_and_boxes(tmp_path):
    entry = {"station": "a", "at": "07:00", "duration": "5m"}
    data = station("a") | {
        "schedules": {"day/one": entry, "..": entry, 7: entry, "fine": entry},
        "remotes": {"attic/2": "10.0.0.2", 433: {"host": "h"}, "..": "10.0.0.3", "pi4": "h"},
    }
    said = costs(data)
    assert said.pop(("schedule", "day/one")) == ""
    assert "Run now" in said.pop(("schedule", ".."))
    assert "fleet join` refuses it" in said.pop(("remote", "attic/2"))
    assert "cannot change its settings" in said.pop(("remote", 433))
    assert "Fleet page cannot start" in said.pop(("remote", ".."))
    assert said == {}
    # As it says: the pairing refuses the one, the editor does not find the other.
    with pytest.raises(fleet.PairingError, match="cannot be a box's name"):
        fleet._join_name(SimpleNamespace(host="h"), "attic/2")
    path = tmp_path / "stations.yaml"
    path.write_text(yaml.safe_dump(data))
    assert "433" in {r.name for r in remotes.of(cfg.load(path))}
    with pytest.raises(ValueError, match="433"):
        StationsFile(path, tmp_path).set_location(47, 8, remote="433")


# -- where it is said --------------------------------------------------------------------------


def check(tmp_path, data):
    path = tmp_path / "stations.yaml"
    path.write_text(yaml.safe_dump(data))
    out = io.StringIO()
    code = main(["--config", str(path), "check"], out)
    return code, out.getvalue()


def test_check_says_it_and_the_file_stays_fine(tmp_path):
    code, text = check(tmp_path, station("roof/watch", "roof rtl"))
    assert code == 0 and "1 devices, 1 stations, OK" in text
    assert "note: station 'roof/watch': the dashboard saves" in text
    assert "note: radio 'roof rtl': it works, but" in text
    assert text.rstrip().endswith(f"names that work everywhere: {NAME_RULE}")
    code, text = check(tmp_path, station("watch"))
    assert code == 0 and "note:" not in text


def many(n):
    data = station("s0")
    data["stations"] = {f"my {i} {'x' * 500}": data["stations"]["s0"] for i in range(n)}
    return data


def test_a_long_list_is_cut(tmp_path):
    _, text = check(tmp_path, many(50))
    assert text.count("note: station") == names.MAX_LISTED and "30 more names like that" in text
    assert max(map(len, text.splitlines())) < 250
    rows = names.health(cfg.parse(many(50)))
    assert len(rows) == names.MAX_ROWS + 1 and "45 more" in rows[-1].detail
    assert len(names.health(cfg.parse(many(5)))) == 5


def test_the_health_check_names_what_costs_something(box, tmp_path):
    own, _ = box(station("roof/watch", "roof rtl"))
    with own:
        rows = [r for r in own.post("/api/health").json() if r["check"] == "name"]
    [row] = rows  # the radio's name costs nothing
    assert row["status"] == "WARN" and "roof/watch" in row["detail"]
    assert row["device"] == "stations file"


def test_the_health_check_follows_an_edit(box):
    own, _ = box(station("roof/watch"))
    with own:
        entry = station("x")["stations"]["x"]
        new = {"station": entry, "rename_from": "roof/watch"}
        assert own.put("/api/stations/watch", json=new).status_code == 200
        found = own.post("/api/health").json()
    assert not [r for r in found if r["check"] == "name"]


def test_demo_and_example_have_plain_names(example_config_path):
    assert not list(names.odd(cfg.load(example_config_path)))
    assert health.Result  # the module the rows come from
