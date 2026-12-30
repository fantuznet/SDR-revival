import io
import shutil
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from sdrbox.commands import Settings
from sdrbox.editor import EditError, StationsFile, render
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor
from sdrbox.web import create_app

from sdrbox import config as cfg
from sdrbox import editor, goodcopy, oscompat


@pytest.fixture
def sf(example_config_path, tmp_path):
    path = tmp_path / "stations.yaml"
    shutil.copy(example_config_path, path)
    backups = tmp_path / "backups"
    backups.mkdir()
    return StationsFile(path, backups)


def test_render_round_trips(example_config_path):
    data = yaml.safe_load(example_config_path.read_text())
    assert cfg.parse(yaml.safe_load(render(data))) == cfg.parse(data)


def test_change_frequency_keeps_order_and_backs_up(sf):
    before = list(sf.raw()["stations"])
    saved = sf.upsert(
        "ism", {"device": "nesdr", "run": "decoder", "decoder": "rtl_433", "freq": "868.3M"}
    )
    assert saved.config.stations["ism"].freq == 868_300_000
    assert list(sf.raw()["stations"]) == before
    assert saved.backup.exists() and "433.92M" in saved.backup.read_text()
    assert cfg.load(sf.path).stations["ism"].freq == 868_300_000


def test_a_change_keeps_the_comments_and_the_layout(sf):
    """All of the file but the changed value, also what `sdrbox setup` noted in it."""
    text = "# XB-200 confirmed for Classic serial 0123\n" + sf.path.read_text()
    sf.path.write_text(text)
    ism = {"device": "nesdr", "run": "decoder", "decoder": "rtl_433", "freq": "868.3M"}
    sf.upsert("ism", ism)
    was = "  ism:     {device: nesdr, run: decoder, decoder: rtl_433, freq: 433.92M}\n"
    assert was in text
    text = text.replace(was, was.replace("433.92M", "868.3M"))
    assert sf.path.read_text() == text
    sf.upsert("sensors", ism, rename_from="ism")
    text = text.replace("  ism:     {device", "  sensors:     {device")
    assert sf.path.read_text() == text
    sf.set_location(46.2, 6.14)
    old = "location: {lat: 47.37, lon: 8.54, alt: 410}"
    text = text.replace(old, "location: {lat: 46.2, lon: 6.14, alt: 410}")
    assert sf.path.read_text() == text


@pytest.mark.parametrize("end", [b"\r\n", b"\n"])
def test_line_ends_stay_as_they_are(sf, end):
    before = sf.path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", end)
    sf.path.write_bytes(before)
    sf.set_location(46.2, 6.14)
    after = sf.path.read_bytes()
    assert b"lat: 46.2, lon: 6.14" in after
    assert after.count(end) == before.count(b"\n") == after.count(b"\n")


def test_a_change_made_meanwhile_is_not_lost(sf, monkeypatch):
    """An editor or `sdrbox setup` writes the file between reading and writing it here."""
    text = sf.path.read_text()

    def validate(data):
        sf.path.write_text(text + "# mine\n")
        return cfg.parse(data)

    monkeypatch.setattr(sf, "_validate", validate)
    with pytest.raises(EditError, match="changed by someone else"):
        sf.set_location(46.2, 6.14)
    assert sf.path.read_text() == text + "# mine\n"
    assert not list(sf.backup_dir.iterdir())


@pytest.mark.parametrize("while_writing", [False, True])
def test_a_full_disk_leaves_the_old_file(sf, monkeypatch, while_writing):
    before = sf.path.read_bytes()

    class Full(io.TextIOWrapper):
        def __init__(self, path, mode, **kw):
            super().__init__(io.FileIO(path, mode))

        def write(self, text):
            super().write(text[:100])
            self.flush()
            raise OSError(28, "No space left on device")

    opened = []

    def on(path, mode="r", **kw):
        opened.append(Path(path))
        return (
            Full(path, mode) if (Path(path) == sf.path) == while_writing else open(path, mode, **kw)
        )

    monkeypatch.setattr(editor, "open", on, raising=False)
    with pytest.raises(EditError, match="No space left"):
        sf.set_location(46.2, 6.14)
    assert sf.path.read_bytes() == before
    assert (sf.path in opened) == while_writing  # else it is not even touched
    assert [f.suffix for f in sf.backup_dir.iterdir()] == [".bak"]


class PowerCut(BaseException):
    """Nothing runs after it, no `except OSError` and no clean-up on the disk."""


@pytest.mark.parametrize("left", ["empty", "half", "zeros", "whole", "untouched"])
def test_a_power_cut_loses_no_change(sf, monkeypatch, left):
    before = sf.path.read_bytes()
    real = editor._write

    def write(path, text, newline):
        if path != sf.path:
            return real(path, text, newline)
        real(path, text, newline)
        done = path.read_bytes()
        cut = {"empty": b"", "half": done[:900], "zeros": done[:900] + b"\0" * 500, "whole": done}
        path.write_bytes(cut.get(left, before))
        kept.append(sf.pending.read_bytes())
        raise PowerCut

    kept = []
    monkeypatch.setattr(editor, "_write", write)
    with pytest.raises(PowerCut):
        sf.set_location(46.2, 6.14)
    monkeypatch.undo()
    sf.pending.write_bytes(kept[0])  # the clean-up did not run
    again = StationsFile(sf.path, sf.backup_dir)
    said = again.finish()
    where = again.raw()["location"]
    if left == "untouched":  # cut before the file was opened: the old one is whole
        assert said is None and sf.path.read_bytes() == before
    else:
        assert (where["lat"], where["lon"]) == (46.2, 6.14)
        assert (said is None) == (left == "whole")
    assert not sf.pending.exists() and again.finish() is None


def test_what_somebody_wrote_after_a_power_cut_stays(sf):
    text = sf.path.read_text()
    sf.pending.write_text(text.replace("47.37", "46.2"))
    sf.path.write_text(text + "# mine\n")
    assert sf.finish() is None
    assert sf.path.read_text() == text + "# mine\n" and not sf.pending.exists()
    # A copy that is no stations file is never put in its place.
    sf.path.write_text("")
    sf.pending.write_text("stations: {x: {device: nope}}\n")
    assert "could not replace it" in sf.finish()
    assert sf.path.read_text() == "" and sf.pending.exists()


def test_serve_names_the_newest_backup_that_loads(sf, monkeypatch):
    from sdrbox import cli

    def serve():
        out = io.StringIO()
        code = cli.main(
            ["--config", str(sf.path), "serve", "--backup-dir", str(sf.backup_dir),
             "--host", "0.0.0.0", "--token-file", str(sf.path.parent / "none")], out=out,
        )  # fmt: skip
        return code, out.getvalue()

    good = sf.set_location(46.2, 6.14).backup
    goodcopy.place(sf.path, sf.backup_dir).unlink()  # as on a box that comes from 0.28.0
    (sf.backup_dir / "stations.yaml.20990101-000000-000000.bak").write_text("devices: [")
    (sf.backup_dir / "stations.yaml.20980101-000000-000000.bak").write_text("")
    older = sf.path.with_name("stations.yaml.20200101-120000.bak")  # by `sdrbox setup`
    shutil.copy(good, older)
    # A server that nobody may use without a token stops before it opens a port.
    code, said = serve()
    assert code == 2 and "backup" not in said and "refusing" in said
    sf.path.write_text("devices: {a: [")
    code, said = serve()
    assert code == 2 and "is not valid YAML" in said and f"loads: {good}" in said
    sf.path.write_text("")
    assert f"has some: {good}" in serve()[1]
    good.unlink()
    assert f"has some: {older}" in serve()[1]


def test_a_shared_anchor_is_written_anew(sf):
    """Changing `a` in place would change `b` as well."""
    data = {"devices": {"r": {"match": {"driver": "rtlsdr"}}}}
    sf.path.write_text(
        yaml.safe_dump(data) + "stations:\n"
        "  a: &a {device: r, run: free}  # mine\n"
        "  b: {<<: *a, autostart: false}\n"
    )
    saved = sf.upsert("a", {"device": "r", "run": "recorder", "freq": "145M"})
    assert sf.raw()["stations"]["b"] == {"device": "r", "run": "free", "autostart": False}
    assert "# mine" not in sf.path.read_text() and "# mine" in saved.backup.read_text()
    assert "written anew" in saved.note and str(saved.backup) in saved.note
    # Without comments there is nothing to look for in the backup.
    text = sf.path.read_text()
    sf.path.write_text("\n".join(ln for ln in text.splitlines() if not ln.startswith("#")))
    assert sf.set_location(46.2, 6.14).note is None


def test_invalid_change_writes_nothing(sf):
    text = sf.path.read_text()
    with pytest.raises(EditError, match="needs 'freq'"):
        sf.upsert("ism", {"device": "nesdr", "run": "decoder", "decoder": "rtl_433"})
    with pytest.raises(EditError, match="unknown device"):
        sf.upsert("new", {"device": "nope", "run": "free"})
    with pytest.raises(EditError, match="only one station may autostart"):
        sf.upsert("ism2", {"device": "nesdr", "run": "free"})
    with pytest.raises(EditError, match="station name"):  # a trailing line break is no name
        sf.upsert("ism2\n", {"device": "nesdr", "run": "free", "autostart": False})
    assert sf.path.read_text() == text
    assert not list(sf.backup_dir.iterdir())


def test_args_cannot_be_set_but_survive(sf, tmp_path):
    with pytest.raises(EditError, match="cannot be changed from the dashboard"):
        sf.upsert("ism", {"device": "nesdr", "run": "free", "args": ["--evil"]})
    data = sf.raw()
    data["stations"]["ism"]["args"] = ["-M", "level"]
    sf.path.write_text(yaml.safe_dump(data))
    sf.upsert("ism", {"device": "nesdr", "run": "decoder", "decoder": "rtl_433", "freq": "433.92M"})
    assert sf.raw()["stations"]["ism"]["args"] == ["-M", "level"]


def test_add_rename_delete(sf):
    sf.upsert("pmr", {"device": "nesdr", "run": "recorder", "freq": "446.1M", "autostart": False})
    assert "pmr" in sf.raw()["stations"]
    sf.upsert(
        "pmr446",
        {"device": "nesdr", "run": "recorder", "freq": "446.1M", "autostart": False},
        rename_from="pmr",
    )
    names = list(sf.raw()["stations"])
    assert "pmr446" in names and "pmr" not in names
    with pytest.raises(EditError, match="already exists"):
        sf.upsert("ism", {"device": "nesdr", "run": "free"}, rename_from="pmr446")
    sf.delete("pmr446")
    assert "pmr446" not in sf.raw()["stations"]
    with pytest.raises(EditError, match="unknown station"):
        sf.delete("pmr446")


def test_station_named_by_a_schedule_cannot_go(sf):
    with pytest.raises(EditError, match="schedules"):
        sf.delete("meteor")


def test_bad_names_and_read_only(sf):
    with pytest.raises(EditError, match="station name"):
        sf.upsert("../x", {"device": "nesdr", "run": "free"})
    sf.path.chmod(0o444)
    try:
        if sf.writable() is None:
            pytest.skip("running as root: permissions are not enforced")
        assert "chmod g+w" in sf.writable()
        with pytest.raises(EditError, match="read-only"):
            sf.upsert(
                "ism", {"device": "nesdr", "run": "decoder", "decoder": "rtl_433", "freq": "433.9M"}
            )
    finally:
        sf.path.chmod(0o644)


@pytest.fixture
def edit_client(sf):
    m = Manager(
        cfg.load(sf.path),
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    app = create_app(m, health_interval=3600, stations_file=sf)
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:
        c.manager = m
        yield c


def test_api_edit_restarts_only_the_changed_station(edit_client):
    c = edit_client
    assert c.get("/api/status").json()["editable"] is True
    conf = c.get("/api/config").json()
    assert conf["editable"] and "nesdr" in conf["devices"] and "ism" in conf["stations"]
    adsb_job = c.manager.supervisor.get("adsb")
    r = c.put(
        "/api/stations/ism",
        json={
            "station": {"device": "nesdr", "run": "decoder", "decoder": "rtl_433", "freq": "868.3M"}
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["results"] == {"ism": "restarted"}
    assert r.json()["note"] is None and "stations.yaml" in r.json()["backup"]
    assert c.manager.config.stations["ism"].freq == 868_300_000
    assert c.manager.supervisor.get("adsb") is adsb_job  # untouched


def test_api_edit_errors(edit_client):
    c = edit_client
    r = c.put("/api/stations/ism", json={"station": {"device": "nesdr", "run": "decoder"}})
    assert r.status_code == 422 and "decoder" in r.json()["detail"]
    assert c.put("/api/stations/ism", json={"nope": 1}).status_code == 400
    assert c.delete("/api/stations/meteor").status_code == 422
    assert c.delete("/api/stations/missing").status_code == 404
    r = c.delete("/api/stations/ism")
    assert r.status_code == 200 and r.json()["results"] == {"ism": "stopped"}
    assert "ism" not in c.manager.config.stations


def test_editing_off_by_default(client):
    assert client.get("/api/config").json()["editable"] is False
    r = client.put("/api/stations/ism", json={"station": {"device": "nesdr", "run": "free"}})
    assert r.status_code == 403 and "--allow-edit" in r.json()["detail"]


def test_api_adds_aprs_ais_and_acars_on_airspy_and_bladerf(edit_client):
    c = edit_client
    conf = c.get("/api/config").json()
    assert {"direwolf", "multimon", "ais-catcher", "acarsdec"} <= set(conf["decoders"])
    for name, device, decoder, freq in (
        ("aprs-airspy", "airspy", "direwolf", "144.8M"),
        ("aprs-blade", "bladerf", "dire wolf", "144.8M"),
        ("pager-blade", "bladerf", "multimon-ng", "439.9875M"),
        ("ships", "airspy", "ais", "162M"),
        ("acars-blade", "bladerf", "acars", "131.725M"),
    ):
        st = {"device": device, "run": "decoder", "decoder": decoder, "freq": freq}
        r = c.put(f"/api/stations/{name}", json={"station": {**st, "autostart": False}})
        assert r.status_code == 200, r.text
        start = c.post(f"/api/stations/{name}/start")
        assert start.status_code == 200, start.text


def test_api_refuses_a_decoder_the_radio_cannot_run_before_saving(edit_client, sf, monkeypatch):
    c = edit_client
    text = sf.path.read_text()
    st = {"device": "airspy", "run": "decoder", "decoder": "dump1090", "freq": "1090M"}
    with monkeypatch.context() as linux:  # on Windows sdrdsp decodes them on any radio
        linux.setattr(oscompat, "WINDOWS", False)
        r = c.put("/api/stations/x", json={"station": {**st, "autostart": False}})
    assert r.status_code == 422 and "use decoder: readsb" in r.json()["detail"]
    st = {"device": "airspy", "run": "decoder", "decoder": "nope", "freq": "1M"}
    r = c.put("/api/stations/x", json={"station": {**st, "autostart": False}})
    assert r.status_code == 422 and "unknown decoder" in r.json()["detail"]
    r = c.put("/api/stations/x", json={"station": {**st, "decoder": "direwolf"}})
    assert r.status_code == 422 and "untick Start at boot" in r.json()["detail"]
    assert sf.path.read_text() == text


def test_late_reload_cannot_revert_a_newer_clock_policy(sf):
    manager = Manager(cfg.load(sf.path), SimulatedBackend(DEMO_DEVICES), Settings(demo=True))
    manager.refresh()
    older = sf.upsert(
        "ism", {"device": "nesdr", "run": "decoder", "decoder": "rtl_433", "freq": "868.3M"}
    )
    with pytest.raises(EditError, match="stations file changed"):
        manager.save_clock_expectation("airspy", manager.resolved["airspy"], "internal", sf)
    assert not manager.leases.all()
    manager.reload(older.config)
    manager.save_clock_expectation("airspy", manager.resolved["airspy"], "internal", sf)
    manager.reload(older.config)
    assert manager.config == cfg.load(sf.path)
    assert manager.config.stations["ism"].freq == 868_300_000
    assert manager.resolved["airspy"].spec.clock == "internal"
    assert not manager.leases.all()
