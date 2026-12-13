import io
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient
from sdrbox.cli import main
from sdrbox.web import create_app

from sdrbox import config as cfg
from sdrbox import openwebrx, regions


def conf(**sections):
    return cfg.parse({"devices": {}, "stations": {}, **sections})


def test_builtin_regions_load():
    known = regions.known([regions.BUILTIN_DIR])
    assert {"CH", "FR"} <= set(known)
    ch = known["CH"]
    assert ch.itu_region == 1 and ch.links and ch.notes and ch.tx
    assert "radiosonde" in ch.profiles and "dcf77" in ch.profiles
    assert "als162" in known["FR"].profiles
    assert any("2G" in n for n in ch.notes)
    # Every built-in profile is a valid OpenWebRX+ profile.
    for r in known.values():
        openwebrx.parse_section(None, r.profiles)


def test_active_and_profiles_merge(tmp_path):
    c = conf(regions=["ch", "FR"])
    assert [r.code for r in regions.active(c)] == ["CH", "FR"]
    profs = regions.profiles(c)
    assert {"radiosonde", "dcf77", "als162"} <= set(profs)
    assert "France" in profs["radiosonde"]["name"] or "Meteo" in profs["radiosonde"]["name"]
    assert regions.active(conf(regions="CH"))[0].code == "CH"
    assert regions.active(conf()) == [] and regions.profiles(conf()) == {}
    with pytest.raises(cfg.ConfigError, match="unknown region 'XX'"):
        regions.active(conf(regions=["XX"]))
    with pytest.raises(cfg.ConfigError, match="list of region codes"):
        regions.active(conf(regions={"CH": 1}))


def test_openwebrx_sees_region_profiles():
    c = conf(regions=["FR"], openwebrx={"profiles": {"als162": {"start_freq": "162k"}}})
    bridge = openwebrx.section_for(c)
    assert bridge.profiles["als162"].low == 150_000
    assert bridge.profiles["2m"].low == 144_000_000  # catalogue kept
    assert "als162" not in openwebrx.section_for(conf()).profiles


def test_local_region_files_add_and_override(tmp_path, monkeypatch):
    (tmp_path / "de.yaml").write_text(
        yaml.safe_dump({"code": "de", "name": "Germany", "itu_region": 1, "iaru_region": 1})
    )
    (tmp_path / "ch.yaml").write_text(yaml.safe_dump({"code": "CH", "name": "Local Swiss"}))
    monkeypatch.setenv("SDRBOX_REGIONS_DIR", str(tmp_path))
    known = regions.known()
    assert known["DE"].name == "Germany" and known["CH"].name == "Local Swiss"
    assert regions.active(conf(regions=["DE"]))[0].source.endswith("de.yaml")


@pytest.mark.parametrize(
    "text,msg",
    [
        ("code: X", "needs at least code and name"),
        ("code: X\nname: Y\nlinks: [[a]]", "malformed"),
        ("code: X\nname: Y\nitu_region: one", "malformed"),
        ("code: [", "while parsing|expected"),
    ],
)
def test_bad_region_files(tmp_path, text, msg):
    (tmp_path / "x.yaml").write_text(text)
    with pytest.raises(cfg.ConfigError, match=msg):
        regions.known([tmp_path])


def test_licence():
    assert regions.licence(conf()) is None
    assert regions.licence(conf(licence={"country": "CH", "callsign": "HB9GUS"}))["callsign"] == (
        "HB9GUS"
    )
    with pytest.raises(cfg.ConfigError, match="licence"):
        regions.licence(conf(licence={"callsign": "X"}))


def test_describe_has_everything():
    text = regions.describe(regions.known()["FR"])
    for word in ("ANFR", "226-15", "T/R 61-01", "als162", "Suggested stations", "Allouis"):
        assert word in text


def test_extension_and_api():
    c = conf(regions=["CH", "FR"], licence={"country": "CH"})
    ext = regions.make_extension(None, c, None)
    assert ext.status() == {"active": ["CH", "FR"], "licence": {"country": "CH"}}
    assert regions.make_extension(None, conf(), None) is None

    class M:  # the smallest manager create_app needs
        def __init__(self):
            self.feed = []
            self.config = c
            self.health_checks = []

        def snapshot(self):
            return {"devices": [], "stations": [], "unnamed": []}

        def autostart(self):
            pass

        def shutdown(self):
            pass

        def refresh(self):
            pass

    from sdrbox import health

    orig = health.check
    health.check = lambda m: []
    try:
        app = create_app(M(), autostart=False, health_interval=3600, extensions=[ext])
        with TestClient(app) as client:
            data = client.get("/api/regions").json()
    finally:
        health.check = orig
    assert [r["code"] for r in data["active"]] == ["CH", "FR"]
    assert data["active"][1]["links"][0]["name"] == "ANFR"


def test_cli(tmp_path, example_config_path):
    out = io.StringIO()
    assert main(["--config", str(example_config_path), "regions"], out) == 0
    assert "* CH  Switzerland" in out.getvalue() and "* FR  France" in out.getvalue()
    out = io.StringIO()
    assert main(["--config", str(example_config_path), "regions", "ch"], out) == 0
    assert "OFCOM" in out.getvalue()
    assert main(["--config", str(example_config_path), "regions", "zz"], io.StringIO()) == 2
    out = io.StringIO()
    assert main(["--config", str(example_config_path), "check"], out) == 0
    assert "regions CH FR" in out.getvalue()
    bad = tmp_path / "bad.yaml"
    bad.write_text("devices: {}\nstations: {}\nregions: [ZZ]\n")
    out = io.StringIO()
    assert main(["--config", str(bad), "check"], out) == 2
    out = io.StringIO()
    assert main(["--config", str(bad), "regions"], out) == 0
    assert "note: regions: unknown region" in out.getvalue()
    lic = tmp_path / "lic.yaml"
    lic.write_text("devices: {}\nstations: {}\nlicence: {country: CH, callsign: HB9GUS}\n")
    out = io.StringIO()
    assert main(["--config", str(lic), "regions"], out) == 0
    assert "Licence: HB9GUS CH" in out.getvalue()


def test_cli_reports_broken_region_files(tmp_path, monkeypatch, example_config_path):
    (tmp_path / "x.yaml").write_text("code: X")
    monkeypatch.setenv("SDRBOX_REGIONS_DIR", str(tmp_path))
    out = io.StringIO()
    args = SimpleNamespace(config=str(example_config_path), codes=[])
    assert regions.cmd_regions(args, out) == 2
