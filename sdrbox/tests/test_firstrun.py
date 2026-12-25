"""The dashboard of a box that has no radios yet (sdrbox.firstrun)."""

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.inventory import SimulatedBackend
from sdrbox.manager import Manager

from sdrbox import config as cfg
from sdrbox import firstrun, wizard

STICK = {"driver": "rtlsdr", "serial": "77", "label": "Some stick"}


@pytest.fixture
def box(tmp_path, monkeypatch, example_config_path):
    """A freshly installed box: the packaged stations file, not configured."""
    text = example_config_path.read_text()
    stations = tmp_path / "stations.yaml"
    pristine = tmp_path / "pristine.yaml"
    stations.write_text(text)
    pristine.write_text(text)
    unit = tmp_path / "sdrbox-find-radios.path"
    unit.write_text("")
    monkeypatch.setattr(cfg, "DEFAULT_PATH", stations)
    monkeypatch.setattr(wizard, "PRISTINE", pristine)
    monkeypatch.setattr(wizard, "MARKER", tmp_path / ".configured")
    monkeypatch.setattr(firstrun, "REQUEST_UNIT", unit)
    monkeypatch.setattr(firstrun, "REQUEST_FILE", tmp_path / "find-radios")
    return SimpleNamespace(stations=stations, dir=tmp_path, unit=unit)


def test_pending_until_the_wizard_ran(box):
    assert firstrun.pending(box.stations)
    (box.dir / ".configured").write_text("")
    assert not firstrun.pending(box.stations)


def test_a_file_someone_wrote_is_not_pending(box):
    with box.stations.open("a") as f:
        f.write("# mine\n")
    assert not firstrun.pending(box.stations)


def test_only_the_installed_stations_file_counts(box, example_config_path):
    # `sdrbox --config examples/stations.yaml serve --simulate demo` on such a box.
    assert not firstrun.pending(example_config_path)


def test_a_source_checkout_is_not_pending(box, monkeypatch):
    monkeypatch.setattr(wizard, "PRISTINE", box.dir / "not-there")
    assert not firstrun.pending(box.stations)
    box.stations.unlink()
    assert not firstrun.pending(box.stations)


def test_the_example_radios_are_not_shown(box):
    conf = firstrun.blank(cfg.load(box.stations))
    assert not conf.devices and not conf.stations
    # Nothing that acts on radios or on OpenWebRX+; the countries stay.
    assert set(conf.sections) <= {"location", "regions", "licence"}
    assert conf.sections["regions"] == ["CH", "FR"]


def app(radios=(), first_run=True):
    manager = Manager(cfg.Config({}, {}), SimulatedBackend(list(radios)))
    ext = firstrun.make_extension(SimpleNamespace(first_run=first_run), manager.config, manager)
    fast = FastAPI()
    ext.routes(fast)
    return TestClient(fast), ext


def test_find_radios_without_any(box):
    c, ext = app()
    assert ext.script == "firstrun.js" and c.get("/api/firstrun").json() == {"pending": True}
    r = c.post("/api/firstrun/find")
    assert r.status_code == 200
    assert r.json()["found"] == [] and not r.json()["queued"]
    assert "lsusb" in r.json()["message"]
    assert not firstrun.REQUEST_FILE.exists()
    assert c.post("/api/firstrun/find").status_code == 200  # try again at once


def test_find_radios_asks_for_the_wizard(box):
    c, _ = app([STICK])
    r = c.post("/api/firstrun/find").json()
    assert r["queued"] and r["found"] == ["Some stick"]
    assert json.loads(firstrun.REQUEST_FILE.read_text())["found"] == 1
    # The setup runs now: a second press does not start another.
    assert c.post("/api/firstrun/find").status_code == 429


def test_find_radios_without_the_helper_unit(box):
    box.unit.unlink()
    c, _ = app([STICK])
    r = c.post("/api/firstrun/find")
    assert r.status_code == 409 and "sudo sdrbox setup" in r.json()["detail"]


def test_find_radios_without_a_writable_folder(box, monkeypatch):
    monkeypatch.setattr(firstrun, "REQUEST_FILE", box.dir / "nope" / "find-radios")
    c, _ = app([STICK])
    r = c.post("/api/firstrun/find")
    assert r.status_code == 409 and "nope" in r.json()["detail"]


def test_a_radio_driver_that_fails_is_told(box, monkeypatch):
    c, ext = app()

    def boom():
        raise RuntimeError("driver crashed")

    monkeypatch.setattr(ext.manager.backend, "enumerate", boom)
    r = c.post("/api/firstrun/find")
    assert r.status_code == 503 and "driver crashed" in r.json()["detail"]


def test_a_configured_box_has_no_first_run(box):
    c, ext = app([STICK], first_run=False)
    assert ext.script is None and c.get("/api/firstrun").json() == {"pending": False}
    assert c.post("/api/firstrun/find").status_code == 409
    assert not firstrun.REQUEST_FILE.exists()


def serve(box, monkeypatch, tmp_path, *extra):
    """The dashboard that `sdrbox serve` starts on this box, and what it says."""
    import io

    import uvicorn

    from sdrbox import cli

    apps = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: apps.append(app))
    none = tmp_path / "no-radios.yaml"
    none.write_text("[]\n")
    args = cli.build_parser().parse_args(
        [
            *("--config", str(box.stations), "--simulate", str(none), "serve", "--no-store"),
            *("--token-file", str(tmp_path / "missing"), *extra),
        ]
    )
    out = io.StringIO()
    assert cli.cmd_serve(args, out) == 0
    return TestClient(apps[0], base_url="http://127.0.0.1"), out.getvalue()


def test_serve_on_a_new_box_shows_the_first_run_page(box, monkeypatch, tmp_path):
    c, out = serve(box, monkeypatch, tmp_path, "--allow-edit")
    assert "No radios found yet" in out
    status = c.get("/api/status").json()
    assert status["devices"] == [] and status["stations"] == []
    assert status["panel_pages"]["/static/firstrun.js"] == "home"
    # The file belongs to the setup until it ran: an edit would stop it.
    assert status["editable"] is False


def test_serve_on_a_configured_box_is_as_before(box, monkeypatch, tmp_path):
    (box.dir / ".configured").write_text("")
    c, out = serve(box, monkeypatch, tmp_path)
    assert "No radios found yet" not in out
    assert "airspy" in c.get("/api/config").json()["devices"]
    assert c.get("/api/firstrun").json() == {"pending": False}
