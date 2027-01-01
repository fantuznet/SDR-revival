import io
import re
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient
from sdrbox.cli import main
from sdrbox.web import create_app

from sdrbox import callprefixes, capabilities, hamwx, openwebrx, pagers, regions, survey, tetra
from sdrbox import config as cfg

REPO = Path(__file__).resolve().parents[2]
COUNTRIES = ("AT", "CH", "DE", "ES", "FR", "GB", "IT", "US")


def conf(**sections):
    return cfg.parse({"devices": {}, "stations": {}, **sections})


def test_builtin_regions_load():
    known = regions.known([regions.BUILTIN_DIR])
    assert set(known) == {*COUNTRIES, "ITU2", "ITU3"}
    ch = known["CH"]
    assert ch.itu_region == 1 and ch.links and ch.notes and ch.tx
    assert "radiosonde" in ch.profiles and "dcf77" in ch.profiles
    assert "als162" in known["FR"].profiles
    assert any("2G" in n for n in ch.notes)
    # Every built-in profile is a valid OpenWebRX+ profile.
    for r in known.values():
        openwebrx.parse_section(None, r.profiles)
        assert set(r.without) <= set(openwebrx.CATALOGUE)
        assert set(r.features) <= {f.id for f in capabilities.FEATURES}


@pytest.mark.parametrize("code", COUNTRIES)
def test_every_country_says_the_rules(code):
    r = regions.known([regions.BUILTIN_DIR])[code]
    assert r.itu_region == r.iaru_region == callprefixes.itu_region(code)
    assert "radiosonde" in r.profiles and r.links and r.presets
    assert all(url.startswith("https://") for _, _, url in r.links)
    # The Pagers and TETRA panels show what the country says about secrecy.
    assert pagers.region_notes(conf(regions=[code])) and tetra.region_notes(conf(regions=[code]))
    text = " ".join([*r.notes, r.tx])
    assert "\u2014" not in text and "\u2013" not in text


@pytest.mark.checkout
@pytest.mark.parametrize("code", COUNTRIES)
def test_tx_note_agrees_with_the_country_file(code):
    """The words about visitors, against the data sdrdsp decides with."""
    data = tomllib.loads(
        (REPO / f"sdrdsp/countries/data/{code.lower()}.toml").read_text(encoding="utf-8")
    )
    tx = regions.known([regions.BUILTIN_DIR])[code].tx
    visitors = {v["cept"]: v for v in data["visitor"]}
    for v in visitors.values():
        prefixes = [v["prefix"], *v.get("areas", {}).values()]
        if v.get("needs_digit"):
            assert v["prefix"] == "W" and "the digit of the district" in tx
            prefixes = prefixes[1:]
        assert all(re.search(rf"\b{p}/", tx) for p in prefixes), (code, prefixes)
    if "novice" in visitors:
        assert "novice licence" in tx and "not accepted" not in tx
    else:
        assert re.search("novice licen[cs]es? (are|is) not (accepted|recognised)", tx) or (
            code == "ES" and "novice licence needs a temporary authorisation" in tx
        )
    assert "home licence" in tx and "both allow" in tx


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


def test_region_1_changes_nothing():
    """No regions, Swiss, French or any other Region 1 country: the built-in plan."""
    for c in (
        conf(),
        conf(regions=["CH", "FR"]),
        conf(licence={"country": "CH"}),
        conf(licence={"country": "PL", "callsign": "SP1ABC"}),
        conf(licence="broken"),
    ):
        got = openwebrx.section_for(c).profiles
        assert {k: got[k] for k in openwebrx.CATALOGUE} == openwebrx.CATALOGUE
        assert capabilities.features_for(c) is capabilities.FEATURES
        assert hamwx.bands_for(c) is hamwx.BANDS
        assert survey.local_bands(c) is survey.NOISE_BANDS
        assert survey.job_labels(c) == survey.JOB_LABELS
        assert survey.job_band("aprs", c) == survey.JOB_BAND["aprs"]
        assert regions.aprs_hz(c) == 144_800_000


def test_great_britain_has_23_cm_up_to_1325_mhz():
    p = openwebrx.section_for(conf(regions=["GB"])).profiles["23cm"]
    assert (p.low, p.high, p.start_freq) == (1_240_000_000, 1_325_000_000, 1_297_500_000)


@pytest.mark.parametrize("sections", [{"licence": {"country": "ca"}}, {"regions": ["US"]}])
def test_region_2_band_plan(sections):
    c = conf(**sections)
    p = openwebrx.section_for(c).profiles
    edges = {k: (p[k].low / 1e6, p[k].high / 1e6) for k in ("80m", "40m", "6m", "2m", "70cm")}
    assert edges == {"80m": (3.5, 4), "40m": (7, 7.3), "6m": (50, 54), "2m": (144, 148),
                     "70cm": (420, 450)}  # fmt: skip
    assert p["33cm"].low == 902_000_000 and p["1.25m"].high == 225_000_000
    assert p["aprs"].start_freq == 144_390_000 and p["aprs"].name == "APRS 144.390"
    assert p["mw"].tuning_step == 10_000 and p["airband"].tuning_step == 25_000
    assert not {"pmr446", "ism868", "4m", "75m", "dab", "lw"} & set(p)
    for prof in p.values():
        assert prof.low <= prof.start_freq <= prof.high, prof.id
    jobs = {f.id: f for f in capabilities.features_for(c)}
    assert jobs["aprs"].freq == 144.39e6 and "144.390" in jobs["aprs"].label
    assert jobs["ism915"].freq == 915e6 and "ism868" not in jobs
    assert jobs["hunt-915"].fields == {"command": "hunt", "band": "915"}
    assert len(jobs) == len(capabilities.FEATURES) - 1  # no packet radio on CB
    assert "915" in capabilities.names(c)["ism915"]["label"]


@pytest.mark.parametrize(
    "country, pid, low, high, hz",
    [
        ("AU", "ism915", 915, 928, 921.5),
        ("JP", "ism915", 920.5, 923.5, 922),
        ("KR", "ism915", 917, 923.5, 920.25),
        ("IN", "ism868", 865, 868, 866.5),
        ("CN", "ism868", 868, 868.6, 868.3),
    ],
)
def test_sensors_in_region_3(country, pid, low, high, hz):
    c = conf(licence={"country": country})
    p = openwebrx.section_for(c).profiles
    assert {k for k in p if k in ("ism868", "ism915")} == {pid}
    assert (p[pid].low, p[pid].high, p[pid].start_freq) == (low * 1e6, high * 1e6, hz * 1e6)
    assert survey.local_bands(c)[pid][2:] == (low * 1e6, high * 1e6)
    jobs = {f.id: f for f in capabilities.features_for(c)}
    hunt = jobs["hunt-" + pid[3:]]
    assert jobs[pid].freq == hunt.freq == hz * 1e6 and f"{hz:g} MHz" in jobs[pid].label
    assert hunt.fields == {"command": "hunt", "band": pid[3:]}
    assert jobs["ism"].freq == 433.92e6
    assert {f.id for f in capabilities.FEATURES} - set(jobs) >= {"watch-cb", "cb-packet"}
    assert len(jobs) == len(capabilities.FEATURES) - 2  # CB is another band there


@pytest.mark.parametrize("sections", [{"licence": {"country": "TH"}}, {"regions": ["ITU3"]}])
def test_no_sensors_without_a_source(sections):
    """868 MHz is Europe's: a country nobody has read the rules of gets no guess."""
    c = conf(**sections)
    assert not {"ism868", "ism915"} & set(openwebrx.section_for(c).profiles)
    jobs = {f.id for f in capabilities.features_for(c)}
    assert "ism" in jobs and not {j for j in jobs if j.endswith(("868", "915"))}


def test_weather_for_aircraft_on_hf():
    """The start of the profile is a frequency of the station that is suggested,
    and the suggestion says when to listen and when the list was checked."""
    for sections, name, mhz in (
        ({"regions": ["US"]}, "New York", 10.051),
        ({"licence": {"country": "CA"}}, "New York", 10.051),
        ({"licence": {"country": "HK"}}, "Hong Kong", 8.828),
    ):
        c = conf(**sections)
        p = openwebrx.section_for(c).profiles["hf-aero"]
        assert name in p.name and p.start_freq == mhz * 1e6 and p.start_mod == "usb"
        for r in regions.plan(c).layers:
            (tip,) = [x for x in r.presets if x["name"].startswith("VOLMET")]
            assert name in tip["name"] and tip["freq"] == f"{mhz:.3f}M"
            assert "minute" in tip["note"] and re.search(r"checked 20\d\d-\d\d-\d\d$", tip["note"])
    here = openwebrx.section_for(conf(licence={"country": "CH"})).profiles["hf-aero"]
    assert here == openwebrx.CATALOGUE["hf-aero"] and here.start_freq == 8_957_000


def test_experiments_that_make_no_sense_there():
    def jobs(country):
        c = conf(licence={"country": country})
        return {f.id: f for f in capabilities.features_for(c)}, c

    us, c = jobs("US")
    assert {n for n in us if us[n].never} - {n for n in jobs("CH")[0] if jobs("CH")[0][n].never} \
        == {"invent-pmr446", "invent-meteors", "invent-echo-tof"}  # fmt: skip
    assert regions.experiment_hz(c, "aprs") == 144.39e6
    assert regions.experiment_hz(c, "trunk-id") == 462.5625e6
    assert regions.experiment_hz(c, "wspr") == 14.0956e6
    assert regions.experiment_hz(c, "pmr446") is None  # a sweep
    assert "UHF CB" in jobs("AU")[0]["invent-pmr446"].never
    assert not jobs("IN")[0]["invent-pmr446"].never  # India has PMR446
    assert regions.experiment_hz(conf(), "aprs") == 144.8e6


def test_mistakes_in_the_sensor_and_country_tables(tmp_path):
    base = "code: XX\nname: x\n"
    for text, why in (
        ("sensors: {JP: {low: 920M, high: 923M, freq: 868M}}", "sensors"),
        ("sensors: {JP: {low: 920M}}", "high"),
        ("countries: {JP: {aprs: {frequency: 1M}}}", "unknown keys"),
    ):
        (tmp_path / "xx.yaml").write_text(base + text + "\n")
        with pytest.raises(regions.ConfigError, match=why):
            regions.known([tmp_path])


def test_us_extras_and_what_the_dashboard_calls_them():
    c = conf(regions=["US"])
    p = openwebrx.section_for(c).profiles
    assert {"wxradio", "wwvb", "wwv", "chu", "frs", "murs", "srd315"} <= set(p)
    assert "9cm" not in p and p["1.25m"].low == 222_000_000
    table = hamwx.bands_for(c)
    want = {147e6: "2 m", 223e6: "1.25 m", 915e6: "ISM 915", 162.55e6: "Weather radio",
            7.25e6: "40 m", 446.1e6: "70 cm", 868e6: "other"}  # fmt: skip
    assert {f: hamwx.band_of(f, table) for f in want} == want
    bands = survey.local_bands(c)
    assert bands["2m"] == ("Amateur", "2 m 144-148 MHz", 144e6, 148e6)
    assert bands["ism915"][0] == "Utility and ISM" and "pmr446" not in bands
    assert all(len(re.findall(r"[0-9]-[0-9.]+ ", b[1] + " ")) == 1 for b in bands.values())
    assert bands["wxradio"][1] == "NOAA Weather Radio 162.39-162.56 MHz"
    assert survey.parse_bands("2m", bands) == [(144e6, 148e6)]
    assert survey.job_band("aprs", c) == (144.29e6, 144.49e6)


@pytest.mark.parametrize(
    "country,hz",
    [
        ("US", 144_390_000),
        ("BR", 145_570_000),
        ("AR", 144_930_000),
        ("AU", 145_175_000),
        ("JP", 144_660_000),
        ("TH", 144_390_000),
        ("IN", 144_800_000),
        ("ZA", 144_800_000),
    ],
)
def test_aprs_frequency_by_country(country, hz):
    assert regions.aprs_hz(conf(licence={"country": country})) == hz
    if country not in ("US", "ZA"):  # also when the region itself is named
        itu = f"ITU{callprefixes.itu_region(country)}"
        assert regions.aprs_hz(conf(regions=[itu], licence={"country": country})) == hz


@pytest.mark.parametrize(
    "sections, want",
    [
        ({}, (None, 50)),
        ({"licence": {"country": "CH"}}, ("CH", 50)),
        ({"licence": {"country": "US"}}, ("US", 75)),
        ({"licence": {"country": "BR"}}, ("BR", 50)),
        ({"licence": {"country": "KR"}}, ("KR", 75)),
        ({"licence": {"country": "JP"}}, ("JP", 50)),
        ({"regions": ["ITU2"], "licence": {"country": "CH"}}, ("ITU2", 75)),
        ({"regions": ["ITU3"]}, ("ITU3", 50)),
        ({"regions": ["nowhere"]}, (None, 50)),
    ],
)
def test_what_the_receivers_are_told(sections, want):
    got = regions.receiving(conf(**sections))
    assert (got["country"], got["deemphasis_us"]) == want


@pytest.mark.parametrize(
    "sections, tau, rbds",
    [
        ({}, None, None),
        ({"regions": ["CH"]}, None, None),
        ({"regions": ["US"]}, 75e-6, True),
        ({"licence": {"country": "MX"}}, 75e-6, True),
        ({"licence": {"country": "UY"}}, 75e-6, None),  # the treble, not the programme types
        ({"licence": {"country": "KR"}}, 75e-6, None),
    ],
)
def test_openwebrx_gets_the_treble_and_the_rds_only_where_they_are_not_its_own(sections, tau, rbds):
    """OpenWebRX+ calls an American rock station "Education": programme type 5 is that in
    Europe and "Rock" in the USA."""
    fm = {"device": "d", "run": "openwebrx", "profiles": ["fm"]}
    raw = {"devices": {"d": {"match": {"driver": "rtlsdr"}}}, "stations": {"s": fm}}
    c = cfg.parse({**raw, **sections})
    entry, _ = openwebrx.render_device(
        c.stations["s"], c.devices["d"], None, openwebrx.section_for(c)
    )
    assert entry.get("wfm_deemphasis_tau") == tau and entry.get("wfm_rds_rbds") is rbds


def test_region_3_and_visitors():
    p = openwebrx.section_for(conf(licence={"country": "AU"})).profiles
    assert p["2m"].high == 148_000_000 and p["80m"].high == 3_900_000 and "4m" not in p
    assert "pmr446" not in p  # UHF CB there; parts of Asia have it (test_region_countries.py)
    # The first region decides, not the licence: a Swiss operator in Canada or at home.
    away = conf(regions=["ITU2"], licence={"country": "CH"})
    assert regions.plan(away).itu_region == 2 and regions.aprs_hz(away) == 144_390_000
    assert regions.plan(conf(regions=["CH", "US"])).itu_region == 1
    assert regions.plan(conf(regions=["US", "CH"])).country == "US"


def test_a_local_file_can_say_the_same(tmp_path, monkeypatch):
    (tmp_path / "be.yaml").write_text(
        "code: BE\nname: Belgium\nitu_region: 1\niaru_region: 1\nwithout: [lw]\n"
        "aprs: {default: 144.8M}\nfeatures: {watch-2m: {freq: 145.6M}}\n"
        "profiles: {2m: {start_freq: 145.6M}}\n"
    )
    monkeypatch.setenv("SDRBOX_REGIONS_DIR", str(tmp_path))
    c = conf(regions=["BE"])
    p = openwebrx.section_for(c).profiles
    assert "lw" not in p and p["2m"].start_freq == 145_600_000 and p["2m"].high == 146_000_000
    watch = next(f for f in capabilities.features_for(c) if f.id == "watch-2m")
    assert watch.freq == 145.6e6 and watch.fields["mode"] == "nbfm"
    # An edited file is read again.
    (tmp_path / "be.yaml").write_text("code: BE\nname: Belgium\nitu_region: 1\n")
    assert "lw" in openwebrx.section_for(c).profiles


def test_a_wrong_region_does_not_stop_the_status_page():
    c = conf(regions=["XX"])
    assert capabilities.features_for(c) is capabilities.FEATURES
    assert regions.bands(c) == {} and regions.aprs_hz(c) == 144_800_000


@pytest.mark.parametrize(
    "text,msg",
    [
        ("code: X", "needs at least code and name"),
        ("code: X\nname: Y\nlinks: [[a]]", "malformed"),
        ("code: X\nname: Y\nitu_region: one", "malformed"),
        ("code: X\nname: Y\naprs: {default: often}", "malformed"),
        ("code: X\nname: Y\nfeatures: {ism: {colour: red}}", "malformed.*colour"),
        ("code: X\nname: Y\ndeemphasis: {default: 60}", "malformed.*50 or 75"),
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
    assert regions.licence_notes(conf(licence={"country": "AT", "class": 4})) == []
    assert regions.licence_notes(conf(licence={"country": "CH", "class": "CH-HB3"})) == []
    (note,) = regions.licence_notes(conf(licence={"country": "CH", "class": "--force"}))
    assert "class is a short name" in note
    # Any ISO code; YAML reads a bare NO as false.
    norway = conf(**yaml.safe_load("licence: {country: NO, callsign: LA1ABC}"))
    assert regions.licence(norway)["country"] == "NO"
    assert regions.licence(conf(licence={"country": "jp"}))["country"] == "JP"


@pytest.mark.parametrize(
    "sections, want",
    [
        ({}, "km"),
        ({"regions": ["US"]}, "km"),  # what it listens to says nothing about the reader
        ({"licence": {"country": "CH"}}, "km"),
        ({"licence": {"country": False}}, "km"),  # YAML's NO
        ({"licence": {"country": "us", "callsign": "W1XYZ"}}, "miles"),
        ({"licence": {"country": "GB"}}, "miles"),
        ({"licence": {"country": "PR"}}, "miles"),
        ({"licence": {"country": "IM"}}, "miles"),
        ({"licence": {"country": "CA"}}, "km"),
        ({"licence": {"country": "US"}, "units": "km"}, "km"),
        ({"licence": {"country": "CH"}, "units": "Miles"}, "miles"),
        ({"units": None}, "km"),
    ],
)
def test_units(sections, want):
    assert regions.units(conf(**sections)) == want


@pytest.mark.parametrize("bad", ["furlongs", ["km"], 5, False])
def test_wrong_units_are_refused(bad):
    with pytest.raises(cfg.ConfigError, match="units: is km or miles"):
        conf(units=bad)


@pytest.mark.checkout
def test_sdrdsp_decides_the_units_the_same_way(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(REPO))
    from sdrdsp import site

    path = tmp_path / "stations.yaml"
    choices = [{}, *({"licence": {"country": c}} for c in sorted(callprefixes.KNOWN))]
    choices += [{**c, "units": u} for c in choices[:1] + choices[-1:] for u in ("km", "miles")]
    for sections in choices:
        path.write_text(yaml.safe_dump(sections))
        assert site.units(path) == regions.units(conf(**sections)), sections


def test_licence_notes():
    def notes(**lic):
        return regions.licence_notes(conf(licence=lic))

    assert regions.licence_notes(conf()) == []
    assert notes(country="CH", callsign="HB9XYZ") == notes(country="GB", callsign="GM0ABC") == []
    assert notes(country="US", callsign="KP4ABC") == notes(country="PR", callsign="KP4ABC") == []
    assert notes(country="JP") == notes(country="CH", callsign="a club") == []
    assert "not an ISO country code" in notes(country="SUI")[0]
    assert notes(country="FR", callsign="HB9XYZ") == [
        "licence: HB9XYZ is a call from CH, but country says FR"
    ]
    (note,) = notes(country="CH", callsign="HEZ999")
    assert "data on CB" in note and "amateur bands" in note


@pytest.mark.parametrize(
    "call,country,want",
    [
        ("hb9xyz", "", {"regions": ["CH"], "licence": {"country": "CH", "callsign": "HB9XYZ"}}),
        ("F/HB9XYZ", "", {"regions": ["FR"], "licence": {"country": "CH", "callsign": "HB9XYZ"}}),
        ("GM0ABC", "", {"regions": ["GB"], "licence": {"country": "GB", "callsign": "GM0ABC"}}),
        ("KP4ABC", "", {"regions": ["US"], "licence": {"country": "US", "callsign": "KP4ABC"}}),
        ("VE3ABC", "", {"regions": ["ITU2"], "licence": {"country": "CA", "callsign": "VE3ABC"}}),
        ("SP1ABC", "", {"licence": {"country": "PL", "callsign": "SP1ABC"}}),
        # A country with transmit rules in sdrdsp and no receive region here.
        ("HB0ABC", "", {"licence": {"country": "LI", "callsign": "HB0ABC"}}),
        ("ON4ABC", "", {"licence": {"country": "BE", "callsign": "ON4ABC"}}),
        ("PA1ABC", "", {"licence": {"country": "NL", "callsign": "PA1ABC"}}),
        ("", "lu", {"licence": {"country": "LU"}}),
        ("VO1ABC", "", {"regions": ["ITU2"], "licence": {"country": "CA", "callsign": "VO1ABC"}}),
        ("VK2ABC", "", {"regions": ["ITU3"], "licence": {"country": "AU", "callsign": "VK2ABC"}}),
        ("", "jp", {"regions": ["ITU3"], "licence": {"country": "JP"}}),
        ("DL1ABC", "CH", {"regions": ["CH"], "licence": {"country": "CH", "callsign": "DL1ABC"}}),
    ],
)
def test_suggest_from_a_callsign(call, country, want):
    assert regions.suggest(call, country) == want
    assert regions.plan(conf(**want))


@pytest.mark.parametrize(
    "call,country,msg",
    [
        ("beacon", "", "does not look like"),
        ("HEZ999", "", "data on CB"),
        ("QQ1ABC", "", "--country"),
        ("", "XY", "unknown"),
    ],
)
def test_suggest_refuses(call, country, msg):
    with pytest.raises(cfg.ConfigError, match=msg):
        regions.suggest(call, country)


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
    plan = data["plan"]
    assert (plan["country"], plan["itu_region"], plan["origin"]) == ("CH", 1, "regions")
    assert "Switzerland (CH)" in plan["now"] and not plan["after_restart"]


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
    lic.write_text("devices: {}\nstations: {}\nlicence: {country: FR, callsign: HB9XYZ}\n")
    out = io.StringIO()
    assert main(["--config", str(lic), "check"], out) == 0
    assert "OK\nnote: licence: HB9XYZ is a call from CH" in out.getvalue()


def test_cli_reports_broken_region_files(tmp_path, monkeypatch, example_config_path):
    (tmp_path / "x.yaml").write_text("code: X")
    monkeypatch.setenv("SDRBOX_REGIONS_DIR", str(tmp_path))
    out = io.StringIO()
    args = SimpleNamespace(config=str(example_config_path), codes=[])
    assert regions.cmd_regions(args, out) == 2


@pytest.mark.parametrize("code", sorted(regions.known([])))
def test_every_region_has_a_note_for_the_pager_and_network_panels(code):
    """They pick the notes about private traffic by their words."""
    from sdrbox import pagers, tetra

    config = SimpleNamespace(sections={"regions": [code]})
    assert pagers.region_notes(config) and tetra.region_notes(config)
