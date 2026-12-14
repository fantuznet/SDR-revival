"""The touch kiosk: /kiosk page and /api/kiosk."""

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor
from sdrbox.web import create_app

from sdrbox import config as cfg
from sdrbox import kiosk


def test_kiosk_page_is_served_and_open_before_login(example_config_path):
    m = Manager(
        cfg.load(example_config_path),
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    ext = kiosk.make_extension(SimpleNamespace(), m.config, m)
    app = create_app(
        m, autostart=False, health_interval=3600, token="s3cret-token", extensions=[ext]
    )
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:
        r = c.get("/kiosk?mode=screensaver")
        assert r.status_code == 200 and "<title>sdrbox kiosk</title>" in r.text
        # The page needs nothing from outside the box.
        assert "https://" not in r.text.split("<script>")[1]
        assert c.get("/api/kiosk").status_code == 401
        c.post("/api/login", json={"token": "s3cret-token"})
        info = c.get("/api/kiosk").json()
    assert info["location"] == {"lat": 47.37, "lon": 8.54}
    assert info["version"] and info["host"]
    assert set(info["system"]) >= {"temp_c", "load", "memory", "uptime_s", "disk", "addresses"}


def test_kiosk_info_without_location(example_config_path, tmp_path):
    conf = SimpleNamespace(sections={})
    out = kiosk.info(conf, tmp_path)
    assert out["location"] is None
    assert out["system"]["disk"]["path"] == str(tmp_path)


def test_cpu_temp_reads_first_valid_zone(tmp_path):
    (tmp_path / "thermal_zone0").mkdir()
    (tmp_path / "thermal_zone0" / "temp").write_text("garbage\n")
    (tmp_path / "thermal_zone1").mkdir()
    (tmp_path / "thermal_zone1" / "temp").write_text("48312\n")
    assert kiosk.cpu_temp(tmp_path) == 48.3
    assert kiosk.cpu_temp(tmp_path / "missing") is None


def test_meminfo_and_uptime(tmp_path):
    (tmp_path / "meminfo").write_text(
        "MemTotal:  1000 kB\nMemFree: 100 kB\nMemAvailable:  600 kB\n"
    )
    (tmp_path / "uptime").write_text("1234.56 999.0\n")
    assert kiosk.meminfo(tmp_path) == {"total": 1024000, "available": 614400}
    assert kiosk.uptime(tmp_path) == 1234.56
    empty = tmp_path / "none"
    empty.mkdir()
    assert kiosk.meminfo(empty) is None and kiosk.uptime(empty) is None


def test_extension_route():
    conf = SimpleNamespace(sections={"location": {"lat": 46.0, "lon": 7.5}})
    manager = SimpleNamespace(config=conf)
    app = FastAPI()
    kiosk.make_extension(SimpleNamespace(data_dir=None), conf, manager).routes(app)
    with TestClient(app) as c:
        assert c.get("/api/kiosk").json()["location"] == {"lat": 46.0, "lon": 7.5}
