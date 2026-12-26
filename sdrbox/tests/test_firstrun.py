"""The dashboard of a box that has no radios yet (sdrbox.firstrun)."""

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.inventory import SimulatedBackend
from sdrbox.manager import Manager

from sdrbox import config as cfg
from sdrbox import firstrun, rfmap, wizard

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
    # A Linux box, on whatever system the tests run; `windows` below is the other.
    monkeypatch.setattr(firstrun, "WINDOWS", False)
    monkeypatch.setattr(wizard, "WINDOWS", False)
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


def app(radios=(), first_run=True, **args):
    manager = Manager(cfg.Config({}, {}), SimulatedBackend(list(radios)))
    options = SimpleNamespace(first_run=first_run, **args)
    ext = firstrun.make_extension(options, manager.config, manager)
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
    assert "No radios" in out and "the dashboard has a button" in out
    status = c.get("/api/status").json()
    assert status["devices"] == [] and status["stations"] == []
    assert status["panel_pages"]["/static/firstrun.js"] == "home"
    # The file belongs to the setup until it ran: an edit would stop it.
    assert status["editable"] is False


@pytest.mark.parametrize("allow_edit", [True, False])
def test_a_position_set_before_the_radios_leaves_the_file_to_the_setup(
    box, monkeypatch, allow_edit
):
    """The map asks where the box stands. Written into the packaged example, that made
    the example count as somebody's own file, and its radios stayed for good. Without
    --allow-edit the radios of the example appeared until the next start."""
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(box.dir / "location.yaml"))
    manager = Manager(firstrun.blank(cfg.load(box.stations)), SimulatedBackend([]))
    options = SimpleNamespace(
        first_run=True, allow_edit=allow_edit, config=str(box.stations), backup_dir=str(box.dir)
    )
    fast = FastAPI()
    rfmap.make_extension(options, manager.config, manager).routes(fast)
    c = TestClient(fast)
    r = c.put("/api/location", json={"lat": 46.2, "lon": 6.14})
    assert r.status_code == 200 and r.json()["location"] == {"lat": 46.2, "lon": 6.14}
    assert firstrun.pending(box.stations)
    assert not manager.config.devices and not manager.config.stations


def test_serve_on_a_configured_box_is_as_before(box, monkeypatch, tmp_path):
    (box.dir / ".configured").write_text("")
    c, out = serve(box, monkeypatch, tmp_path)
    assert "No radios" not in out
    assert "airspy" in c.get("/api/config").json()["devices"]
    assert c.get("/api/firstrun").json() == {"pending": False}


# -- Windows: no service, so the button runs the setup itself --------------------


@pytest.fixture
def windows(box, monkeypatch):
    monkeypatch.setattr(firstrun, "WINDOWS", True)
    monkeypatch.setattr(wizard, "WINDOWS", True)
    monkeypatch.setattr(firstrun.windrivers, "missing_note", lambda: "")
    started = []
    monkeypatch.setattr(firstrun, "start_over", started.append)
    monkeypatch.setattr(
        firstrun.threading,
        "Timer",
        lambda _s, call, args: SimpleNamespace(start=lambda: call(*args)),
    )
    return SimpleNamespace(**vars(box), started=started)


def test_windows_sets_up_and_starts_over(windows):
    c, _ = app([STICK], config=str(windows.stations))
    r = c.post("/api/firstrun/find").json()
    assert r["queued"] and r["found"] == ["Some stick"] and "window" in r["help"]
    assert len(windows.started) == 1 and not firstrun.REQUEST_FILE.exists()
    conf = cfg.load(windows.stations)
    assert [d.match["driver"] for d in conf.devices.values()] == ["rtlsdr"]
    assert not firstrun.pending(windows.stations)
    assert c.post("/api/firstrun/find").status_code == 429


def test_windows_names_a_radio_without_its_driver(windows, monkeypatch):
    c, _ = app(config=str(windows.stations))
    r = c.post("/api/firstrun/find").json()
    assert "Radio drivers" in r["message"] and "lsusb" not in r["message"]
    monkeypatch.setattr(firstrun.windrivers, "missing_note", lambda: "RTL-SDR 77 needs it")
    assert c.post("/api/firstrun/find").json()["message"] == "RTL-SDR 77 needs it"
    assert not windows.started


def test_windows_setup_that_fails_is_told(windows, monkeypatch):
    def full(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(wizard.os, "replace", full)
    c, _ = app([STICK], config=str(windows.stations))
    r = c.post("/api/firstrun/find")
    assert r.status_code == 409 and "disk full" in r.json()["detail"]
    assert not windows.started and firstrun.pending(windows.stations)


# The whole way in a process of its own: the server ends and serves again, on the
# same port, with the stations the setup wrote.
PROGRAM = """
import sys
from pathlib import Path
from sdrbox import cli, config, firstrun, wizard
home = Path(sys.argv[1])
config.DEFAULT_PATH = home / "stations.yaml"
wizard.PRISTINE, wizard.MARKER = home / "pristine.yaml", home / ".configured"
firstrun.WINDOWS = wizard.WINDOWS = True
sys.exit(cli.main(["--config", str(config.DEFAULT_PATH), *sys.argv[2:]]))
"""


def test_the_dashboard_comes_back_with_the_new_stations(box):
    import socket
    import subprocess
    import sys
    import time
    import urllib.request

    radios = box.dir / "radios.yaml"
    radios.write_text(json.dumps([STICK]))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    argv = [sys.executable, "-c", PROGRAM, str(box.dir), "--simulate", str(radios), "serve"]
    argv += ["--host", "127.0.0.1", "--port", str(port), "--no-store", "--demo-jobs"]
    argv += ["--token-file", str(box.dir / "token")]  # none: no login
    server = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    page = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def ask(path, **kw):
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", **kw)
        return json.load(page.open(request, timeout=10))

    def until(good):
        end = time.monotonic() + 40
        while time.monotonic() < end and server.poll() is None:
            try:
                if good(ask("/api/firstrun")):
                    return True
            except OSError:
                pass
            time.sleep(0.2)
        return False

    try:
        assert until(lambda r: r["pending"])
        r = ask("/api/firstrun/find", data=b"", method="POST", headers={"X-Sdrbox": "1"})
        assert r["queued"]
        assert until(lambda r: not r["pending"])
        assert [s["name"] for s in ask("/api/status")["stations"]] == [
            *("ism", "adsb", "ships", "aprs")
        ]
        assert server.poll() is None
    finally:
        server.kill()
        said = server.communicate(timeout=20)[0]
    assert "Starting over with the new stations" in said, said
