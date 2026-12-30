"""Official transmitter registers and OpenStreetMap: what is read, kept and drawn."""

import csv
import gzip
import io
import json
import math
import urllib.error
import zipfile
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import broadcastbands, panel, rds
from sdrdsp.rfmap import cli, model, registers, sources, store, xlsx

LAT, LON = 46.9511, 7.4386  # Bern, the origin of the Swiss grid


class Reply(io.BytesIO):
    def __init__(self, data, **headers):
        super().__init__(data)
        self.headers = {k.replace("_", "-"): v for k, v in headers.items()}
        self.status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def feature(e, n, **props):
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [e, n]},
            "properties": props}  # fmt: skip


def broadcast(**kw):
    return dict(
        name="Made-up Hill", code="MADE", power="9.9 kW", service="DAB+,RADIO,RADIO,TV",
        program="K-A,One,Two,Mux", freqchan="12A,106 MHz,96.5 MHz,34", id=1,
    ) | kw  # fmt: skip


def mobile(**kw):
    return dict(
        station="X1", typ_en="Outdoor > 6 Werp", power_en="Power class : low (up to 500 W)",
        techno_en="Technology 4G,5G",
    ) | kw  # fmt: skip


def geojson(*features):
    return json.dumps(
        {"type": "FeatureCollection", "crs": {"properties": {"name": "EPSG:2056"}},
         "features": list(features)}
    ).encode()  # fmt: skip


def opener(data, **headers):
    return lambda req, timeout=0: Reply(data, **headers)


# --- the registers ----------------------------------------------------------


def test_swiss_grid_to_degrees():
    assert registers.lv95(2_600_000, 1_200_000) == pytest.approx((46.95108, 7.43864), abs=2e-5)
    # The worked example in swisstopo's paper on these formulas: 46 02 38.87, 8 43 49.79.
    assert registers.lv95(2_700_000, 1_100_000) == pytest.approx((46.04413, 8.73050), abs=2e-5)
    for bad in ((7.4, 46.9), (float("nan"), 1_200_000), (2_600_000, 0)):
        assert registers.lv95(*bad) is None


def test_a_broadcast_site_becomes_one_emitter_per_service_on_its_channels():
    fm, dab, tv = sorted(
        registers.broadcast(broadcast(), LAT, LON),
        key=lambda e: ["fm", "dab", "tv"].index(e["kind"]),
    )
    assert fm["bands"] == [[105.85e6, 106.15e6], [96.35e6, 96.65e6]]
    assert dab["bands"] == [
        [pytest.approx(223.936e6 - 0.768e6), pytest.approx(223.936e6 + 0.768e6)]
    ]
    assert tv["bands"] == [[574e6, 582e6]]  # channel 34
    # 9.9 kW ERP is 2.15 dB more as EIRP.
    assert fm["eirp_dbm"] == pytest.approx(10 * math.log10(9.9e6) + 2.15, abs=0.1)
    assert fm["name"] == "Made-up Hill" and "106 MHz" in fm["info"] and "12A" in dab["info"]


@pytest.mark.parametrize(
    ("change", "kinds"),
    [
        ({"power": "130 W"}, ["dab", "fm", "tv"]),
        ({"power": ""}, []),
        ({"power": "lots"}, []),
        ({"freqchan": "nonsense"}, []),
        ({"freqchan": None}, []),
        ({"freqchan": "12A,,99999 MHz,900"}, ["dab"]),
    ],
)
def test_odd_broadcast_records(change, kinds):
    got = registers.broadcast(broadcast(**change), LAT, LON)
    assert sorted(e["kind"] for e in got) == kinds


def test_a_mobile_site_is_as_strong_as_its_class_and_indoor_ones_are_left_out():
    (low,) = registers.mobile(mobile(), LAT, LON)
    (high,) = registers.mobile(mobile(power_en="Power class : high (over 5000 W)"), LAT, LON)
    (tiny,) = registers.mobile(
        mobile(power_en=None, power_de="Leistungsklasse : sehr klein (bis 6 W)"), LAT, LON
    )
    assert low["kind"] == "mobile" and "bands" not in low
    assert tiny["eirp_dbm"] < low["eirp_dbm"] < high["eirp_dbm"]
    assert low["eirp_dbm"] <= 10 * math.log10(500e3) + 2.15
    assert low["info"] == "4G, 5G"
    for kind in ("Indoor", "Tunnel"):
        assert registers.mobile(mobile(typ_en=kind), LAT, LON) == []


def test_fm_stations_keep_their_names_for_the_station_finder():
    got = {e["kind"]: e for e in registers.broadcast(broadcast(), LAT, LON)}
    assert got["fm"]["stations"] == [[106_000_000, "One", None], [96_500_000, "Two", None]]
    assert "stations" not in got["dab"] and "stations" not in got["tv"]
    # Lists of unequal length cannot be matched up.
    (fm, *_) = registers.broadcast(broadcast(program="One"), LAT, LON)[1:]
    assert fm["kind"] == "fm" and "stations" not in fm


def austrian(**kw):
    return dict(
        programm_typ="Hörfunk", programm_liste="Radio Made-up", funkst_name="MADE-UP 1",
        funkst_standort="Hill", funkst_ost="013E12 30", funkst_nord="47N48 00",
        funkst_frequenz=101.5, funkst_channel=None, funkst_leistung_kw=2.5, funkst_rds="A3E1",
    ) | kw  # fmt: skip


def test_austrian_records():
    (fm,) = registers.austria(austrian())
    assert (fm["kind"], fm["lat"], fm["lon"]) == ("fm", 47.8, 13.20833)
    assert fm["bands"] == [[101.35e6, 101.65e6]] and fm["name"] == "MADE-UP 1"
    assert fm["eirp_dbm"] == pytest.approx(10 * math.log10(2.5e6) + 2.15, abs=0.1)
    assert fm["stations"] == [[101_500_000, "Radio Made-up", "A3E1"]]
    # Degrees and numbers as text, a digital channel, and one named by its frequency only.
    (dab,) = registers.austria(
        austrian(funkst_ost="13,2083", funkst_nord="47.8", funkst_channel="12A", funkst_frequenz="223,936",
                 funkst_leistung_kw="10,0")
    )  # fmt: skip
    assert dab["kind"] == "dab" and dab["lon"] == 13.2083 and "12A" in dab["info"]
    (tv,) = registers.austria(austrian(funkst_channel=None, funkst_frequenz=578.0))
    assert tv["kind"] == "tv" and tv["bands"] == [[574e6, 582e6]]
    for odd in (
        {"funkst_ost": None}, {"funkst_nord": "north"}, {"funkst_leistung_kw": 0},
        {"funkst_frequenz": 10.0}, {"funkst_nord": 7.0}, {"funkst_ost": True},
    ):  # fmt: skip
        assert registers.austria(austrian(**odd)) == []


def test_austrian_station_has_one_name():
    (e,) = registers.austria(austrian(programm_liste="Radio Berg|Radio Berg Partner"))
    assert e["stations"][0][1] == "Radio Berg" and e["info"].startswith("Radio Berg, ")


def test_austrian_register_is_a_table_not_geojson(tmp_path):
    data = json.dumps({"status": 200, "message": "ok", "data": [austrian(), austrian(), {}, None]})
    got = registers.fetch(tmp_path, "at-broadcast", opener(data.encode()))
    assert got["emitters"] == 2
    here = [r["id"] for r in registers.status(tmp_path, 47.8, 13.2) if r["here"]]
    assert here == ["at-broadcast"]


# Ofcom's tables: one row per station (FM) or multiplex (DAB+) and site.
FM_ROW = {
    "Date": "28/03/2017", "Station": "Made-up FM", "Area": "Coast", "Site": "Race Course",
    "Licence": "CR1", "Frequency": "101.4", "NGR": "TQ33000499", "RDS PS": "MADE UP",
    "RDS PI": "C0AC", "In-UseERP/HP": "0.025,000", "In-Use ERP/VP": "0.075,000", "0": "0",
    "Lat": "50.8287", "Long": "-0.1131",
}  # fmt: skip
DAB_ROW = {
    "Date": "31/07/2026", "Ensemble": "Made-up Mux", "Site": "Farm", "Freq.": "195.936",
    "Block": "8A", "Longitude/Latitude": "000W58 52 51N10 04", "In-Use ERP Total": "1.189,800",
    "Lat": "51.167766", "Long": "-0.981178",
}  # fmt: skip


def quoted(*rows):
    out = io.StringIO()
    w = csv.DictWriter(out, rows[0])
    w.writeheader()
    w.writerows(rows)
    return out.getvalue().encode("cp1252")


def served(files):
    """Answers by the end of the address, and notes what was asked."""
    asked = []

    def answer(req, timeout=0):
        asked.append(req.full_url)
        for end, data in files.items():
            if req.full_url.endswith(end):
                return Reply(data)
        raise urllib.error.HTTPError(req.full_url, 404, "gone", {}, None)

    answer.asked = asked
    return answer


def imported(tmp_path, name, data, kind="ofcom", **kw):
    path = tmp_path / name
    path.write_bytes(data)
    return store.import_file(tmp_path / "rfmap", kind, path, **kw)


def test_british_radio_comes_from_two_tables(tmp_path):
    fm = quoted(
        FM_ROW,
        FM_ROW | {"Station": "Radio nan Gàidheal", "RDS PI": ""},
        FM_ROW | {"In-UseERP/HP": "0.000,000", "In-Use ERP/VP": ""},  # not on the air
        FM_ROW | {"Lat": "", "Long": ""},
    )
    assert imported(tmp_path, "TxParamsVHF.csv", fm)["added"] == 2
    got = imported(tmp_path, "TxParamsDAB.csv", quoted(DAB_ROW))
    assert (got["added"], got["total"]) == (1, 3)
    # A newer file takes the place of the same half only.
    assert imported(tmp_path, "newer.csv", fm)["total"] == 3
    dab, one, two = registers.emitters(tmp_path / "rfmap")
    assert (one["kind"], one["lat"], one["lon"], one["name"]) == (
        "fm", 50.8287, -0.1131, "Race Course",
    )  # fmt: skip
    assert one["eirp_dbm"] == pytest.approx(50 + 2.15, abs=0.1)  # 100 W in both polarisations
    assert one["stations"] == [[101_400_000, "Made-up FM", "C0AC"]]
    assert two["stations"] == [[101_400_000, "Radio nan Gàidheal", None]]
    assert dab["kind"] == "dab" and dab["info"] == "Made-up Mux, 8A"
    assert dab["eirp_dbm"] == pytest.approx(60.75 + 2.15, abs=0.1)
    assert dab["bands"] == [[195_936_000 - 768_000, 195_936_000 + 768_000]]
    (kept,) = [r for r in registers.status(tmp_path / "rfmap", 51.5, -0.1) if r["here"]]
    assert kept["id"] == "gb-radio" and kept["by_hand"] == "ofcom" and kept["sites"] == 3


def test_a_dab_transmitter_has_a_code_of_its_own(tmp_path):
    row = DAB_ROW | {"TII Main Id (Hex)": "1A", "TII Sub Id (Hex)": "0B"}
    imported(tmp_path, "TxParamsDAB.csv", quoted(row, row | {"TII Sub Id (Hex)": "", "Site": "B"}))
    assert [e.get("tii") for e in registers.emitters(tmp_path / "rfmap")] == ["26-11", None]
    assert registers.tii_code("70", "1") is None and registers.tii_code("1", "0") is None
    (own,) = sources.parse_transmitters(
        "name,lat,lon,freq_mhz,erp_kw,kind,tii\nHill,50.1,8.4,227.36,10,dab,12-03\n"
    )
    assert own["tii"] == "12-3"


def test_ofcoms_site_is_for_people(tmp_path):
    def never(*a, **kw):
        raise AssertionError("no program may ask it")

    with pytest.raises(ValueError, match="import ofcom"):
        registers.fetch(tmp_path, "gb-radio", never)


@pytest.mark.parametrize("data", [b"a,b\r\n1,2\r\n", b"x" * 400_000, b"", b"name,lat,lon\n"])
def test_a_file_that_is_not_ofcoms_changes_nothing(tmp_path, data):
    with pytest.raises(ValueError, match="neither"):
        imported(tmp_path, "x.csv", data)
    assert not (tmp_path / "rfmap").exists()


# Ofcom's spreadsheet of the TV network: a block of columns per multiplex, and names
# that take two rows. Only what its page says about the columns is known for certain.
TV_HEAD = (
    ["", "", "", "", "", "", "PSB1", "", "", "PSB2", "", ""],
    ["ITV Region", "Site Name", "GBNGRX", "GBNGRY", "IrishGRX", "IrishGRY",
     "Channel", "Offset", "ERP", "Channel", "Offset", "ERP"],
)  # fmt: skip
TV_ROWS = (
    ["Made-up", "Water Tower", 651410, 313177, "", "", 41, "+", 20, 44, "", "10"],
    ["Made-up", "Black Hill", "", "", 328590, 374650, 27, "", 0.002, "", "", ""],
    ["Made-up", "Not on the air", 500000, 300000, "", "", 30, "", "", "", "", ""],
    ["Made-up", "Not in Britain", 1, 1, "", "", 30, "", 1, "", "", ""],
)


def xlsx_file(*sheets, extra=None):
    """An Excel file with texts shared, as Excel writes them, and empty cells left out."""
    texts, out = [], io.BytesIO()

    def cell(i, j, value):
        place = f"{chr(65 + j)}{i + 1}"
        if isinstance(value, str):
            texts.append(value)
            return f'<c r="{place}" t="s"><v>{len(texts) - 1}</v></c>'
        return f'<c r="{place}"><v>{value}</v></c>'

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for n, rows in enumerate(sheets, 1):
            body = "".join(
                f'<row r="{i + 1}">'
                + "".join(cell(i, j, v) for j, v in enumerate(row) if v != "")
                + "</row>"
                for i, row in enumerate(rows)
            )
            z.writestr(
                f"xl/worksheets/sheet{n}.xml",
                f'<?xml version="1.0"?><worksheet><sheetData>{body}</sheetData></worksheet>',
            )
        shared = "".join(f"<si><r><t>{t[:3]}</t></r><r><t>{t[3:]}</t></r></si>" for t in texts)
        z.writestr("xl/sharedStrings.xml", f'<?xml version="1.0"?><sst>{shared}</sst>')
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return out.getvalue()


def test_british_tv_comes_from_a_spreadsheet(tmp_path):
    imported(tmp_path, "TxParamsDAB.csv", quoted(DAB_ROW))
    book = xlsx_file([["About this file"]], [["TV transmitters"], *TV_HEAD, *TV_ROWS])
    got = imported(tmp_path, "700-plan-clearance.xlsx", book)
    assert (got["added"], got["total"]) == (2, 3)
    _, tower, hill = registers.emitters(tmp_path / "rfmap")
    # The Ordnance Survey's worked example, seen by GPS: 52 39 28.72 N, 1 42 57.79 E.
    assert (tower["lat"], tower["lon"]) == pytest.approx((52.65798, 1.71605), abs=2e-5)
    assert tower["kind"] == "tv" and tower["name"] == "Water Tower"
    assert tower["bands"] == [[630e6, 638e6], [654e6, 662e6]]
    assert tower["info"] == "channel 41, channel 44"
    assert tower["eirp_dbm"] == pytest.approx(10 * math.log10(20e6) + 2.15, abs=0.1)
    # Northern Ireland has its own grid.
    assert (hill["lat"], hill["lon"]) == pytest.approx((54.604, -6.011), abs=0.002)
    assert hill["eirp_dbm"] == pytest.approx(33 + 2.15, abs=0.1)
    # A newer spreadsheet takes the place of the TV sites only.
    assert imported(tmp_path, "newer.xlsx", book)["total"] == 3


def test_all_the_columns_that_ofcom_describes(tmp_path):
    """The names that Ofcom's page lists for its spreadsheet of October 2024. Its own
    layout was not seen. The first row names a region like a column: Channel Islands."""
    head = ["ITV Region", "ITV Regional News Service", "BBC Region", "Transmitter Group",
            "Site Number", "Site Name", "Alternative Form", "GBNGR", "GBNGRX", "GBNGRY", "IrishGR",
            "IrishGRX", "IrishGRY", "Site Height", "Average Antenna Height", "Channel", "Offset",
            "ERP (kW)", "Aerial Group", "Polarisation"]  # fmt: skip
    rows = [["Channel Islands", "Channel TV", "South West", "Group ERP", "101.00", name, "", "TG514131",
             651410, 313177, "", "", "", 10, 50, channel, "+", erp, "K", "H"]
            for name, channel, erp in (("Water Tower", 41, 20), ("Water Tower", 44, 10))]  # fmt: skip
    assert imported(tmp_path, "tv.xlsx", xlsx_file([head, *rows]))["added"] == 1
    (tower,) = registers.emitters(tmp_path / "rfmap")
    assert tower["info"] == "channel 41, channel 44" and tower["name"] == "Water Tower"
    assert tower["eirp_dbm"] == pytest.approx(10 * math.log10(20e6) + 2.15, abs=0.1)


def test_the_multiplexes_of_a_site_can_stand_below_each_other():
    head = ["Site Name", "Multiplex", "GBNGRX", "GBNGRY", "Channel", "ERP (kW)"]
    rows = [head, ["Hill", "PSB1", "500000", "300000", "30", "1"]]
    other = [head, ["Hill", "Local", "500000", "300000", "31", "2"]]
    (site,) = registers._british_tv(iter([rows, other]))
    assert site["info"] == "channel 30, channel 31"
    assert site["eirp_dbm"] == pytest.approx(63 + 2.15, abs=0.1)
    # The other way round: the places are named above the multiplexes' own columns.
    rows = [["Site Name", "GBNGRX", "GBNGRY", "PSB1", ""], ["", "", "", "Channel", "ERP"],
            ["Hill", "500000", "300000", "30", "1"]]  # fmt: skip
    (site,) = registers._british_tv(iter([rows]))
    assert site["name"] == "Hill" and site["info"] == "channel 30"


@pytest.mark.parametrize(
    ("data", "says"),
    [
        (b"PK\x03\x04 not a zip", "damaged"),
        (xlsx_file([["a", "b"], [1, 2]]), "no usable"),
        (xlsx_file(extra={"other.txt": "x"}), "not an Excel file"),
        (xlsx_file(extra={"xl/worksheets/sheet1.xml": "<worksheet><sheetData><row>"}), "damaged"),
        (xlsx_file(extra={"xl/worksheets/sheet1.xml": '<!DOCTYPE a [<!ENTITY b "c">]><a>&b;</a>'}),
         "not a plain"),
    ],
    ids=["zip", "columns", "other", "cut", "doctype"],  # the files differ from run to run
)  # fmt: skip
def test_a_spreadsheet_that_is_not_ofcoms_changes_nothing(tmp_path, data, says):
    with pytest.raises(ValueError, match=says):
        imported(tmp_path, "x.xlsx", data)
    assert not (tmp_path / "rfmap").exists()


def test_a_spreadsheet_has_size_limits(monkeypatch):
    book = xlsx_file([[str(i), "x" * 1000] for i in range(20)])
    ((first, *_),) = xlsx.sheets(book)
    assert first == ["0", "x" * xlsx.MAX_TEXT]
    for name, most, says in (
        ("MAX_UNPACKED", 1000, "usual size"), ("MAX_ROWS", 10, "more than 10 rows"),
        ("MAX_TEXTS", 10, "too many texts"),
    ):  # fmt: skip
        with monkeypatch.context() as m:
            m.setattr(xlsx, name, most)
            with pytest.raises(ValueError, match=says):
                list(xlsx.sheets(book))


# AGCOM's register as the city of Milan publishes its part of it (CC BY 4.0): power
# in dBW, a comma in the frequency, two dashes for nothing. These sites are made up.
ITALIAN = """OPERATORE;ID IMPIANTO;TIPO;UBICAZIONE;ALTITUDINE;CANALE;BOUQUET;ERP MAX H;ERP MAX V;\
FREQ. CENTRALE/PORTANTE;CAP;LONG_X_4326;LAT_Y_4326;Location
RADIO S.R.L.;CNF1;FM;TORRE - MILANO;117;;RADIO PROVA;;37;92,4;20122;9.1905555556;45.4597222222;x
RADIO S.R.L.;CNF2;RD;TORRE - MILANO;117;9C;MUX DAB;--;16;0206,352;20122;9.1955555556;45.4772222222;x
TV S.R.L.;CNF3;TD;TORRE - MILANO;117;36;MUX TV;27;--;594,000;20122;9.1994444444;45.4802777778;x
TV S.R.L.;CNF4;TD;SPENTA;117;36;MUX TV;--;--;594,000;20122;9.1994444444;45.4802777778;x
TV S.R.L.;CNF5;TD;ALTROVE;117;36;MUX TV;27;--;594,000;20122;45.4;9.1;x
""".replace("\\\n", "")


def test_italian_transmitters_come_from_an_export(tmp_path):
    assert imported(tmp_path, "agcom.csv", ITALIAN.encode(), "agcom")["added"] == 3
    fm, dab, tv = registers.emitters(tmp_path / "rfmap")
    assert (fm["kind"], fm["lat"], fm["lon"], fm["name"]) == (
        "fm", 45.45972, 9.19056, "TORRE - MILANO",
    )  # fmt: skip
    assert fm["stations"] == [[92_400_000, "RADIO PROVA", None]] and fm["source"] == "it-broadcast"
    assert fm["eirp_dbm"] == pytest.approx(37 + 30 + 2.15, abs=0.1)
    assert dab["kind"] == "dab" and dab["info"] == "MUX DAB, 9C"
    assert tv["bands"] == [[590e6, 598e6]] and tv["info"] == "MUX TV, channel 36"


def test_exports_of_other_provinces_add_up(tmp_path):
    imported(tmp_path, "one.csv", ITALIAN.encode(), "agcom")
    # The same again, with one more site, short column names, commas and a stronger signal.
    more = (
        b"TIPO,UBICAZIONE,CANALE,BOUQUET,ERP MAX H,ERP MAX V,FREQUENZA,LAT.,LONG.\n"
        b'FM,TORRE,,RADIO PROVA,,40,"92,4",45.4597222222,9.1905555556\n'
        b"FM,MONTE,,RADIO PROVA,30,,95.1,45N46 00,009E30 00\n"
    )
    got = imported(tmp_path, "two.csv", more, "agcom")
    assert (got["added"], got["total"]) == (2, 4)
    fm = [e for e in registers.emitters(tmp_path / "rfmap") if e["kind"] == "fm"]
    assert [e["eirp_dbm"] for e in fm] == pytest.approx([72.15, 62.15], abs=0.1)
    assert fm[1]["lat"] == pytest.approx(45.7667, abs=1e-4) and fm[1]["lon"] == 9.5
    assert imported(tmp_path, "two.csv", more, "agcom", replace=True)["total"] == 2
    assert registers._degrees("45N2735") == pytest.approx(45.4597, abs=1e-4)
    with pytest.raises(ValueError, match="AGCOM"):
        imported(tmp_path, "x.csv", b"a;b\n1;2\n", "agcom")
    with pytest.raises(ValueError, match="no program can download"):
        registers.fetch(tmp_path, "it-broadcast", lambda *a, **kw: pytest.fail("asked"))


def test_an_export_with_the_columns_that_agcom_describes(tmp_path):
    """AGCOM's guide (guida_0.pdf, 2024) shows its list with one column for both
    coordinates and one for the power. The export itself was not seen: made up."""
    head = ["OPERATORE", "ID IMPIANTO", "TIPO", "UBICAZIONE", "PROV", "LAT. / LONG.", "ALTITUDINE",
            "CANALE", "FREQUENZA", "BOUQUET", "ERP MAX"]  # fmt: skip
    rows = [
        ["RADIO S.R.L.", "1", "FM", "TORRE", "MI", "45N2735 / 009E1126", 117, "", "92,4", "", "37"],
        ["TV S.R.L.", "2", "TD(T2)", "TORRE", "MI", "45N2735\n009E1126", 117, "36", "594", "MUX", "27 H\n24 V"],
        ["TV S.R.L.", "3", "TD", "SPENTA", "MI", "45N2735 009E1126", 117, "36", "594", "MUX", "--"],
        ["RADIO S.R.L.", "4", "FM", "MONTE", "MI", "45,50 / 9,20", 117, "", "95,1", "RADIO PROVA", "30"],
    ]  # fmt: skip
    assert imported(tmp_path, "x.xlsx", xlsx_file([head, *rows]), "agcom")["added"] == 3
    fm, tv, hill = registers.emitters(tmp_path / "rfmap")
    assert (fm["lat"], fm["lon"]) == (45.45972, 9.19056)
    assert fm["stations"] == [[92_400_000, "RADIO S.R.L.", None]]  # no programme: its operator
    assert fm["eirp_dbm"] == pytest.approx(67 + 2.15, abs=0.1)
    assert tv["info"] == "MUX, channel 36"
    assert tv["eirp_dbm"] == pytest.approx(10 * math.log10(10**5.7 + 10**5.4) + 2.15, abs=0.1)
    assert (hill["lat"], hill["lon"]) == (45.5, 9.2) and hill["stations"][0][1] == "RADIO PROVA"
    text = "\n".join(";".join(str(c).replace("\n", " ") for c in row) for row in [head, *rows])
    assert imported(tmp_path, "x.csv", text.encode(), "agcom", replace=True)["added"] == 3


# The FCC's text lists: the fields of its key, with bars around them. All made up.
def american(call="WTST-FM", mhz="101.5  MHz", service="FM", channel="268", status="LIC",
             city="TESTVILLE", state="NY", country="US", power=("6.     kW ", "6.     kW "),
             place="N |40 |42 |46.0 |W |74 |0 |47.0"):  # fmt: skip
    return (
        f"|{call}      |{mhz} |{service} |{channel}  |DA  |H  |A  |- |{status}   |{city}   |{state} "
        f"|{country} |BLH-19990101AAA   |{power[0]}|{power[1]}|100.0 |100.0 |12345  |{place} "
        "|MADE-UP BROADCASTING, INC.  |   0.00 km |   0.00 mi |  0.00 deg |123.   m|123.   m|- |0.  "
        "|1234567  |92.   |1  |abc |\r\n"
    )


def american_tv(**kw):
    kw = dict(call="KTST-TV", mhz="-", service="DTV", channel="26", power=("1000.  kW ", "- ")) | kw
    return american(**kw)


def test_american_stations_come_in_parts_of_the_band(tmp_path):
    fm = american() + american(
        call="K215ZZ", service="FX", mhz="90.9  MHz", power=("0.25   kW ", "- ")
    )
    others = [
        american(call=call, mhz=mhz)
        for call, mhz in (("WTSA", "92.1  MHz"), ("WTSB", "98.1  MHz"), ("WTSC", "103.1  MHz"))
    ]
    parts = dict(zip(registers.FCC_PARTS, (
        [fm], [american(status="CP"), others[0], american()], [american(service="FS"), others[1]],
        [american(country="CA"), others[2]], [american_tv(channel="7")],
        [american_tv(), american_tv(channel="99"), "<html>\r\n"],
    ), strict=True))  # fmt: skip
    files = served({part: "".join(rows).encode() for part, rows in parts.items()})
    got = registers.fetch(tmp_path, "us-broadcast", files)
    assert got["emitters"] == 7 and len(files.asked) == len(registers.FCC_PARTS)
    assert all(u.startswith("https://transition.fcc.gov/") for u in files.asked)
    main, relay, *more, vhf, uhf = registers.emitters(tmp_path)
    assert [e["info"][:4] for e in more] == ["WTSA", "WTSB", "WTSC"]  # each station once
    assert (main["lat"], main["lon"]) == (40.71278, -74.01306)
    assert main["name"] == "Testville, NY" and main["info"] == "WTST-FM, 101.5 MHz"
    assert main["bands"] == [[101.35e6, 101.65e6]]
    assert main["eirp_dbm"] == pytest.approx(10 * math.log10(12e6) + 2.15, abs=0.1)
    assert main["stations"] == [[101_500_000, "WTST-FM", rds.call_code("WTST")]]
    assert relay["stations"] == [[90_900_000, "K215ZZ", None]]
    assert vhf["bands"] == [[174e6, 180e6]] and vhf["info"] == "KTST-TV, channel 7"
    assert uhf["kind"] == "tv" and uhf["bands"] == [[542e6, 548e6]]
    # A register with a hole in the band would call that part quiet.
    files = served({part: b"" if "102.9" in part else "".join(rows).encode()
                    for part, rows in parts.items()})  # fmt: skip
    with pytest.raises(ValueError, match="part of the band"):
        registers.fetch(tmp_path, "us-broadcast", files)
    assert len(registers.emitters(tmp_path)) == 7


@pytest.mark.parametrize(
    "line",
    ["", "|||||||||||||||||", american(place="N |91 |0 |0 |W |74 |0 |0"), american(power=("- ", "- ")),
     american(place="N |40 | |46.0 |W |74 |0 |47.0"), american(place="S |40 |42 |46.0 |W |74 |0 |47.0"),
     american(mhz="1010  kHz", service="AM", channel="")],
)  # fmt: skip
def test_odd_american_lines(line):
    assert registers._american(line) == []


def test_a_list_saved_with_a_browser_counts_too(tmp_path):
    page = ("<pre>\n" + american() + american_tv()).encode()
    assert imported(tmp_path, "fmq.txt", page, "fcc")["total"] == 2
    more = american(mhz="88.1  MHz").encode()
    assert imported(tmp_path, "more.txt", more, "fcc")["total"] == 3

    def refused(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 403, "no", {}, None)

    with pytest.raises(ValueError, match=r"HTTP 403.*rfmap import fcc"):
        registers.fetch(tmp_path / "rfmap", "us-broadcast", refused)
    assert len(registers.emitters(tmp_path / "rfmap")) == 3


def test_american_channels():
    edges = {n: registers._american_channel(n) for n in (2, 4, 5, 6, 7, 13, 14, 36)}
    assert [low / 1e6 for low, _ in edges.values()] == [54, 66, 76, 82, 174, 210, 470, 602]
    assert registers._american_channel(37) is None and registers._american_channel(1) is None


# A row of ISED's table has 61 columns and no names.
def canadian(**kw):
    cells = [""] * 61
    row = dict(way="TX", mhz="98.1", erp_dbw="0", site="TESTVILLE, ON", call="CTST-FM",
               lat="43.6425", lon="-79.3872", state="OP", across="20000", upright="20000") | kw  # fmt: skip
    for name, value in row.items():
        cells[registers.CANADIAN_COLUMNS[name] - 1] = value
    return cells


def canadian_zip(*rows, name="TAFL_Broadcast.csv"):
    text, out = io.StringIO(), io.BytesIO()
    csv.writer(text).writerows(rows)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, text.getvalue().encode("cp1252"))
    return out.getvalue()


def test_canadian_stations(tmp_path):
    data = canadian_zip(
        canadian(),
        canadian(call="CTST-DT", mhz="545", across="", upright="", erp_dbw="50"),
        canadian(call="CBFT-DT", mhz="174", site="MONTRÉAL, QC", lat="45.505", lon="73.592"),
        canadian(way="RX"), canadian(state="PC"), canadian(mhz="950.5"), canadian(lat="51.5", lon="0"),
        canadian(across="", upright=""),  # no power known
        ["too", "short"],
    )  # fmt: skip
    got = registers.fetch(tmp_path, "ca-broadcast", opener(data))
    assert got["emitters"] == 3 and [p.name for p in tmp_path.iterdir()] == [
        "register_ca-broadcast.json"
    ]
    fm, uhf, vhf = registers.emitters(tmp_path)
    assert fm["stations"] == [[98_100_000, "CTST-FM", None]] and fm["name"] == "TESTVILLE, ON"
    assert fm["eirp_dbm"] == pytest.approx(10 * math.log10(40e6) + 2.15, abs=0.1)
    assert uhf["bands"] == [[542e6, 548e6]] and uhf["info"] == "CTST-DT, channel 26"
    assert uhf["eirp_dbm"] == pytest.approx(80 + 2.15, abs=0.1)
    assert vhf["bands"] == [[174e6, 180e6]] and vhf["lon"] == -73.592
    assert vhf["name"] == "MONTRÉAL, QC"
    # The station's code follows from its call sign (rds.call_code).
    (known,) = registers._canadian(canadian(call="CJOC-FM"))
    assert known["stations"] == [[98_100_000, "CJOC-FM", "CAC1"]]
    for bad in (b"PK not a zip", canadian_zip(canadian(), name="readme.txt")):
        with pytest.raises(ValueError, match="not the register"):
            registers.fetch(tmp_path, "ca-broadcast", opener(bad))


def test_the_dashboard_knows_every_file_for_a_register():
    static = Path(__file__).parents[1] / "sdrbox" / "src" / "sdrbox"
    panel_js = (static / "static" / "rfmap.js").read_text(encoding="utf-8")
    route = (static / "rfmap.py").read_text(encoding="utf-8")
    for kind, (ident, *_) in registers.BY_HAND.items():
        assert f'<option value="{kind}">' in panel_js and f'"{kind}"' in route
        assert registers.REGISTERS[ident]["by_hand"] == kind


def test_no_download_tells_where_the_box_is(tmp_path):
    """Every register is one question for a whole country, the same from everywhere."""
    for ident, r in registers.REGISTERS.items():
        if "url" in r and ident != "fr-transmitters":  # that one asks twice, see below
            files = served({})
            with pytest.raises(ValueError, match="HTTP 404"):
                registers.fetch(tmp_path, ident, files)
            first = registers.FCC_PARTS[0] if ident == "us-broadcast" else ""
            second = [registers.ACMA_DATA] if ident == "au-broadcast" else []
            assert files.asked == [r["url"] + first, *second]


# ACMA's tables of the transmitters in Australia. Their real columns could not be seen:
# these are the names of its stations book, and others the reader takes. All made up.
ACMA_FM = (
    ["Broadcast transmitters"],
    ["Callsign", "Area Served", "Frequency(MHz)", "Purpose", "Polarisation", "Antenna Height",
     "Antenna Pattern", "Maximum ERP(W)", "Licence Area", "Licence Number", "Site Id", "Site Name",
     "Latitude", "Longitude", "State", "BSL"],
    ["2TST", "TESTVILLE", 101.7, "National", "V", 80, "OD", 20000, "Test RA1", "1234567", 9001,
     "Broadcast Site MT MADE UP", -33.82, 151.18, "NSW", 1],
    ["2BAD", "ELSEWHERE", 101.7, "National", "V", 80, "OD", 20000, "", "", "", "In Europe", 47, 8, "", ""],
    ["2OFF", "TESTVILLE", 103.3, "National", "V", 80, "OD", "", "", "", "", "No power", -33.8, 151, "", ""],
    ["2DAB", "TESTVILLE", 202.928, "", "V", 80, "OD", "5k", "", "", "", "Tower", -33.82, 151.18, "", ""],
)  # fmt: skip
ACMA_TV = (
    ["Callsign", "Area Served", "Frequency (MHz)", "Chnl", "Purpose", "Pol", "Pattern", "Power (W)",
     "Latitude", "Longitude", "Licence Number"],
    ["TST2", "TESTVILLE", 226.5, 12, "National", "H", "OD", 50000, "-33 49 12", "151 10 48", ""],
    ["TST46", "TESTVILLE", 655.5, "46", "", "H", "OD", "1,250", -33.82, 151.18, ""],
    ["TST9A", "TESTVILLE", 205.5, "9A", "", "H", "OD", "100", -33.82, 151.18, ""],
    ["TSTX", "TESTVILLE", 500, "46", "", "H", "OD", "100", -33.82, 151.18, ""],  # not channel 46
    ["TST1", "TESTVILLE", 57, "1", "", "H", "OD", "100", -33.82, 151.18, ""],  # none today
)  # fmt: skip
ACMA_AM = (
    ["Callsign", "Area Served", "Frequency(kHz)", "Maximum CMF", "Power (W)", "Latitude", "Longitude"],
    ["2AMM", "TESTVILLE", 702, 1, 50000, -33.8, 151.0],
)  # fmt: skip
ACMA_ZIP = "https://www.acma.gov.au/sites/default/files/2026-01/BroadcastTransmitterExcel.zip"


def acma_zip(**books):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in books.items():
            z.writestr(name.replace("_", "."), data)
    return out.getvalue()


def acma_files():
    return acma_zip(
        FM_xlsx=xlsx_file([["Notes"]], ACMA_FM, extra={"xl/workbook.xml": "<workbook/>"}),
        TV_xlsx=xlsx_file(ACMA_TV), AM_xlsx=xlsx_file(ACMA_AM), readme_txt="made up",
    )  # fmt: skip


def test_australian_transmitters(tmp_path):
    page = (
        '<a href="/sites/default/files/2025-10/BroadcastTransmitterExcel.zip">old</a>'
        '<a href="/sites/default/files/2026-01/BroadcastTransmitterExcel.zip">new</a>'
        '<a href="/sites/default/files/2026-02/BroadcastTransmitterAccess.zip">Access</a>'
    )
    files = served({registers.ACMA: page.encode(), ACMA_ZIP: acma_files()})
    got = registers.fetch(tmp_path, "au-broadcast", files)
    assert files.asked == [registers.ACMA, ACMA_ZIP] and got["emitters"] == 5
    fm, dab, vhf, uhf, old = registers.emitters(tmp_path)
    assert (fm["kind"], fm["name"], fm["lat"], fm["lon"]) == (
        "fm", "Broadcast Site MT MADE UP", -33.82, 151.18,
    )  # fmt: skip
    assert fm["stations"] == [[101_700_000, "2TST", None]] and fm["source"] == "au-broadcast"
    assert fm["info"] == "2TST, 101.7 MHz, TESTVILLE"
    assert fm["eirp_dbm"] == pytest.approx(73 + 2.15, abs=0.1)
    assert dab["kind"] == "dab" and "9A" in dab["info"]
    assert dab["eirp_dbm"] == pytest.approx(67 + 2.15, abs=0.1)
    # Channels of 7 MHz: 12 is 223 to 230, 46 is 652 to 659. 9A was TV before it was DAB+.
    assert [e["bands"] for e in (vhf, uhf, old)] == [
        [[223e6, 230e6]], [[652e6, 659e6]], [[202e6, 209e6]],
    ]  # fmt: skip
    assert (vhf["lat"], vhf["lon"]) == (-33.82, 151.18)
    assert vhf["name"] == "TESTVILLE"  # no name of the site in that table
    assert uhf["eirp_dbm"] == pytest.approx(10 * math.log10(1250e3) + 2.15, abs=0.1)
    # The licence asks for the name of who made the data, wherever it is shown.
    assert "CC BY" in registers.REGISTERS["au-broadcast"]["credit"]


def test_the_australian_data_site_helps_when_acma_refuses(tmp_path):
    listed = json.dumps({"result": {"resources": [{"url": ACMA_ZIP}]}}).encode()
    files = served({registers.ACMA_DATA: listed, ACMA_ZIP: acma_files()})
    assert registers.fetch(tmp_path, "au-broadcast", files)["emitters"] == 5
    assert files.asked == [registers.ACMA, registers.ACMA_DATA, ACMA_ZIP]
    # A link to another site is not followed, and an old copy stays.
    other = ACMA_ZIP.replace("www.acma.gov.au", "example.org").replace("sites/default", "x")
    files = served({registers.ACMA: other.encode(), registers.ACMA_DATA: b"{}"})
    with pytest.raises(ValueError, match="no current file"):
        registers.fetch(tmp_path, "au-broadcast", files)
    with pytest.raises(ValueError, match=r"HTTP 404.*rfmap import acma"):
        registers.fetch(tmp_path, "au-broadcast", served({}))
    assert len(registers.emitters(tmp_path)) == 5


def test_an_australian_file_comes_by_hand_too(tmp_path):
    assert imported(tmp_path, "BroadcastTransmitterExcel.zip", acma_files(), "acma")["added"] == 5
    # One of its spreadsheets takes the place of that service only.
    names, first, *_ = ACMA_FM[1:]
    rows = [names, ["2NEW", *first[1:]], ["2TOO", *first[1:]]]
    book = xlsx_file(rows, extra={"xl/workbook.xml": "<workbook/>"})
    got = imported(tmp_path, "FM.xlsx", book, "acma")
    assert (got["added"], got["total"]) == (2, 6)
    calls = [e["info"][:4] for e in registers.emitters(tmp_path / "rfmap") if e["kind"] == "fm"]
    assert calls == ["2NEW", "2TOO"]


def test_other_australian_tables_say_what_they_hold(tmp_path, monkeypatch):
    """The real file was never seen here: whoever tries it first learns its columns."""
    head = [["Call", "Freq", "Max. Power"], ["2TST", "101.7", "20"]]
    book = xlsx_file(head, extra={"xl/workbook.xml": "<workbook/>"})
    with pytest.raises(registers.OtherFormat, match=r"columns: Call, Freq, Max\. Power"):
        imported(tmp_path, "x.xlsx", book, "acma")
    with pytest.raises(registers.OtherFormat, match=r"It holds FM\.xls"):
        imported(tmp_path, "x.zip", acma_zip(FM_xls=b"\xd0\xcf\x11\xe0"), "acma")
    for data, says in ((b"\xd0\xcf\x11\xe0 old", "save it as .xlsx"), (b"PK no zip", "not ACMA's")):
        with pytest.raises(ValueError, match=says):
            imported(tmp_path, "x.xls", data, "acma")
    monkeypatch.setattr(registers, "MAX_BOOKS", 2)
    with pytest.raises(ValueError, match="more than 2 spreadsheets"):
        imported(tmp_path, "x.zip", acma_files(), "acma")
    assert not (tmp_path / "rfmap").exists()


FR = "https://static.data.gouv.fr/resources/installations/9e/20261206-083024/"


def french_index(*names):
    return json.dumps({"id": "551d", "resources": [{"title": n, "url": FR + n} for n in names]})


def french_zip(bands, supports, folder=""):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        head = "STA_NM_ANFR;BAN_ID;EMR_ID;BAN_NB_F_DEB;BAN_NB_F_FIN;BAN_FG_UNITE\r\n"
        rows = [
            f"{sta};{i};{i};{lo};{hi};{unit}\r\n" for i, (sta, lo, hi, unit) in enumerate(bands)
        ]
        z.writestr(folder + "SUP_BANDE.txt", head + "".join(rows))
        head = (
            "SUP_ID;STA_NM_ANFR;NAT_ID;COR_NB_DG_LAT;COR_NB_MN_LAT;COR_NB_SC_LAT;COR_CD_NS_LAT;"
            "COR_NB_DG_LON;COR_NB_MN_LON;COR_NB_SC_LON;COR_CD_EW_LON;SUP_NM_HAUT;TPO_ID;"
            "ADR_LB_LIEU;ADR_LB_ADD1\r\n"
        )
        rows = [
            f"{i};{sta};23;{place};{high};1;{name};\r\n"
            for i, (sta, place, high, name) in enumerate(supports)
        ]
        z.writestr(folder + "SUP_SUPPORT.txt", (head + "".join(rows)).encode("latin-1"))
        z.writestr(folder + "SUP_STATION.txt", "not needed")
    return out.getvalue()


HILL, TOWN = "46;9;1;N;6;10;50;E", "48;51;30;N;2;17;40;W"


def french_files():
    data = french_zip(
        [
            # Radio and TV: one line per transmitter, always with the whole band.
            ("0740000001", "87,5", "108", "M"),
            ("0740000001", "87,5", "108", "M"),
            ("0740000001", "470", "790", "M"),
            ("0740000001", "174", "223", "M"),
            ("0750000002", "935", "939.9", "M"),
            ("0750000002", "890", "894.9", "M"),  # what the phones send
            ("0750000002", "791", "801", "M"),
            ("0750000003", "796", "811", "M"),
            ("0750000003", "3,49", "3,57", "G"),
            ("0750000003", "703", "708", "M"),  # phones again, once a TV channel
            ("0750000004", "23", "23.1", "G"),  # a fixed link
            ("9740000005", "87,5", "108", "M"),
        ],
        [
            ("0740000001", HILL, 80, "MONT DÉMO"),
            ("0740000001", TOWN, 20, "a second mast of the same station"),
            ("0750000002", TOWN, 20, ""),
            ("0750000003", TOWN, 20, ""),
            ("0750000004", TOWN, 20, ""),
            ("9740000005", "20;52;0;S;55;27;0;E", 60, "far away"),
        ],
    )
    index = french_index(
        "20261031-export-etalab-data.zip", "20261130-export-etalab-ref.zip",
        "20261130-export-etalab-data.zip", "20260930-export-etalab-data.zip",
    )  # fmt: skip
    return {
        "/datasets/551d4ff3c751df55da0cd89f/": index.encode(),
        "20261130-export-etalab-data.zip": data,
    }


def test_the_newest_french_register_is_found_and_read(tmp_path):
    files = served(french_files())
    got = registers.fetch(tmp_path, "fr-transmitters", files)
    assert files.asked[-1] == FR + "20261130-export-etalab-data.zip" and len(files.asked) == 2
    assert got["sites"] == 2
    assert [p.name for p in tmp_path.iterdir()] == ["register_fr-transmitters.json"]
    by = {e["kind"]: e for e in registers.emitters(tmp_path)}
    assert set(by) == {"fm", "dab", "tv", "mobile"}
    assert (by["fm"]["lat"], by["fm"]["lon"]) == (46.15028, 6.18056)
    assert by["fm"]["name"] == "MONT DÉMO"
    assert all(by[k]["bands"] == sources.BANDS[k] for k in ("fm", "dab", "tv"))
    assert by["fm"]["info"] == "2 FM transmitters" and "stations" not in by["fm"]
    assert by["tv"]["info"] == "1 TV transmitter" and by["dab"]["info"] == "1 DAB transmitter"
    town = by["mobile"]
    assert (town["lat"], town["lon"]) == (48.85833, -2.29444)
    assert town["bands"] == [[791e6, 811e6], [935e6, 939.9e6], [3490e6, 3570e6]]
    assert town["info"] == "800, 900, 3500 MHz"
    # The register has no power. Two operators on one mast send twice as much as one.
    assert town["eirp_dbm"] == sources.EIRP_DBM["mobile"] + 3.0
    assert by["fm"]["eirp_dbm"] == sources.EIRP_DBM["fm"]


def test_a_low_french_mast_is_taken_as_a_small_transmitter(tmp_path):
    data = french_zip([("1", "87,5", "108", "M")], [("1", HILL, 30, "")], folder="export/")
    files = french_files() | {"20261130-export-etalab-data.zip": data}
    registers.fetch(tmp_path, "fr-transmitters", served(files))
    (fm,) = registers.emitters(tmp_path)
    assert fm["eirp_dbm"] == sources.EIRP_DBM["fm"] - 10


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"cd89f/": b'{"resources": []}'}, "no current file"),
        ({"cd89f/": b"<html>"}, "not the register"),
        ({"cd89f/": french_index("20261130-export-etalab-data.zip")
            .replace("static.data.gouv.fr", "static.data.gouv.fr.example").encode()}, "no current file"),
        ({"etalab-data.zip": b"PK not a zip"}, "not the register"),
        ({"etalab-data.zip": french_zip([], [])}, "no usable"),
    ],
    ids=["none", "page", "elsewhere", "zip", "empty"],
)  # fmt: skip
def test_a_bad_french_answer_leaves_no_trace(tmp_path, change, says):
    with pytest.raises(ValueError, match=says):
        registers.fetch(tmp_path, "fr-transmitters", served(change | french_files()))
    assert list(tmp_path.iterdir()) == []


def test_a_french_file_has_size_limits(tmp_path, monkeypatch):
    monkeypatch.setattr(registers, "MAX_BYTES", 300)
    with pytest.raises(ValueError, match="larger than"):
        registers.fetch(tmp_path, "fr-transmitters", served(french_files()))
    monkeypatch.undo()
    monkeypatch.setattr(registers, "MAX_TABLE", 200)
    with pytest.raises(ValueError, match="larger than"):
        registers.fetch(tmp_path, "fr-transmitters", served(french_files()))


def test_only_the_transmitters_asked_for_are_kept_in_memory(tmp_path):
    registers.fetch(tmp_path, "fr-transmitters", served(french_files()))
    near = registers.emitters(tmp_path, lambda e: e["lat"] < 47)
    assert {e["kind"] for e in near} == {"fm", "dab", "tv"}


def test_a_damaged_copy_is_no_register(tmp_path):
    registers.fetch(tmp_path, "fr-transmitters", served(french_files()))
    path = tmp_path / "register_fr-transmitters.json"
    path.write_text(path.read_text()[:-40])
    assert registers.emitters(tmp_path) == []
    path.write_text("[]")
    assert not any(r["kept"] for r in registers.status(tmp_path))


@pytest.mark.parametrize(
    ("place", "offered"),
    [
        ((46.2, 6.15), {"ch-broadcast", "ch-mobile", "fr-transmitters"}),  # Geneva
        ((48.86, 2.35), {"fr-transmitters"}),
        ((42.0, 9.1), {"fr-transmitters"}),  # Corsica
        ((51.5, -0.1), {"gb-radio"}),
        ((57.5, -7.3), {"gb-radio"}),
        ((53.35, -6.26), set()),  # Dublin
        ((45.07, 7.95), {"it-broadcast"}),  # Turin, a little to the east
        ((46.67, 11.35), {"at-broadcast", "it-broadcast"}),  # South Tyrol
        ((38.1, 13.4), {"it-broadcast"}),
        ((46.02, 7.75), {"ch-broadcast", "ch-mobile"}),  # Zermatt
        ((40.42, -3.7), set()),  # Madrid
        ((52.52, 13.4), set()),  # Berlin
        ((40.75, -73.99), {"us-broadcast"}),
        ((21.3, -157.86), {"us-broadcast"}),  # Honolulu
        ((43.65, -79.38), {"ca-broadcast"}),  # Toronto
        ((45.5, -73.57), {"ca-broadcast"}),  # Montreal
        ((49.28, -123.12), {"ca-broadcast"}),  # Vancouver
        ((42.33, -83.05), {"us-broadcast", "ca-broadcast"}),  # Detroit, beside Windsor
        ((19.43, -99.13), set()),  # Mexico City
    ],
)
def test_each_country_is_offered_its_own_registers(tmp_path, place, offered):
    assert {r["id"] for r in registers.status(tmp_path, *place) if r["here"]} == offered


def test_download_keeps_a_compact_copy(tmp_path):
    data = geojson(
        feature(2_600_000, 1_200_000, **broadcast()),
        feature(7.4, 46.9, **broadcast()),  # not the Swiss grid
        {"type": "Feature", "geometry": None, "properties": {}},
    )
    got = registers.fetch(tmp_path, "ch-broadcast", opener(data), now=1000.0)
    assert got["sites"] == 1 and got["emitters"] == 3
    (info,) = [r for r in registers.status(tmp_path, now=1000.0 + 86400) if r["kept"]]
    assert info["id"] == "ch-broadcast" and info["age_days"] == 1.0 and "OFCOM" in info["credit"]
    assert info["link"].startswith("https://")
    # The same bytes packed by the server.
    packed = registers.fetch(
        tmp_path, "ch-broadcast", opener(gzip.compress(data), Content_Encoding="gzip")
    )
    assert packed["sites"] == 1
    assert registers.forget(tmp_path, "ch-broadcast")
    assert not any(r["kept"] for r in registers.status(tmp_path))


def test_features_split_anywhere_are_read_whole():
    rows = [feature(2_600_000 + i, 1_200_000, name=f'Zürich {i} }}{{ "q"') for i in range(50)]

    class Dribble(io.BytesIO):
        def read(self, n=-1):
            return super().read(7)

    got = list(registers.features(Dribble(b"\xef\xbb\xbf" + geojson(*rows))))
    assert [f["properties"]["name"] for f in got] == [r["properties"]["name"] for r in rows]


@pytest.mark.parametrize(
    ("data", "says"),
    [
        (b"<html>busy</html>", "not the register"),
        (geojson(), "no usable"),
        (geojson(feature(2_600_000, 1_200_000, **broadcast()))[:-30], "incomplete"),
        (b'{"features": [' + b'{"a": "' + b"x" * 400_000, "too large"),
    ],
)
def test_a_bad_download_changes_nothing(tmp_path, data, says):
    good = geojson(feature(2_600_000, 1_200_000, **broadcast()))
    registers.fetch(tmp_path, "ch-broadcast", opener(good))
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    with pytest.raises(ValueError, match=says):
        registers.fetch(tmp_path, "ch-broadcast", opener(data))
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_a_download_has_a_size_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(registers, "MAX_BYTES", 2000)
    data = geojson(*[feature(2_600_000, 1_200_000, **broadcast()) for _ in range(20)])
    with pytest.raises(ValueError, match="larger than"):
        registers.fetch(tmp_path, "ch-broadcast", opener(data))


def test_a_kept_register_follows_the_band_plan_of_this_version(tmp_path, monkeypatch):
    registers.fetch(
        tmp_path, "ch-mobile", opener(geojson(feature(2_600_000, 1_200_000, **mobile())))
    )
    monkeypatch.setitem(sources.BANDS, "mobile", [[1.0, 2.0]])
    assert registers.emitters(tmp_path)[0]["bands"] == [[1.0, 2.0]]


def test_download_sends_no_position(tmp_path):
    asked = []

    def spy(req, timeout=0):
        asked.append(req)
        return Reply(geojson(feature(2_600_000, 1_200_000, **mobile())))

    registers.fetch(tmp_path, "ch-mobile", spy)
    assert asked[0].full_url == registers.REGISTERS["ch-mobile"]["url"]
    assert asked[0].data is None and "?" not in asked[0].full_url


def test_registers_are_offered_only_where_they_apply(tmp_path):
    assert [r["id"] for r in registers.status(tmp_path, LAT, LON) if r["here"]] == [
        "ch-broadcast",
        "ch-mobile",
    ]
    assert not any(r["here"] for r in registers.status(tmp_path, 52.5, 13.4))
    assert registers.status(tmp_path)[0]["here"] is None


def test_the_official_record_replaces_guesses_at_the_same_site(tmp_path):
    registers.fetch(
        tmp_path, "ch-mobile", opener(geojson(feature(2_600_000, 1_200_000, **mobile())))
    )
    near, far = LAT + 0.0005, LAT + 0.02
    store._write(
        tmp_path / "areas" / "a.json",
        {"elements": [
            {"type": "node", "id": 1, "lat": near, "lon": LON,
             "tags": {"man_made": "mast", "tower:type": "communication"}},
            {"type": "node", "id": 2, "lat": far, "lon": LON,
             "tags": {"man_made": "mast", "tower:type": "communication"}},
            {"type": "node", "id": 3, "lat": near, "lon": LON,
             "tags": {"man_made": "mast", "communication:radio": "fm"}}]},
    )  # fmt: skip
    store._write(
        tmp_path / "areas" / "a.meta.json",
        {"id": "a", "south": 46.8, "north": 47.1, "west": 7.3, "east": 7.6, "fetched": 1.0},
    )
    got = sorted((e["kind"], e["source"]) for e in cli.load_scene(tmp_path).emitters)
    # The FM mast stays: the mobile register says nothing about broadcasting.
    assert got == [("comms", "osm"), ("fm", "osm"), ("mobile", "ch-mobile")]


def test_panel_downloads_and_forgets_a_register(tmp_path, monkeypatch, capsys):
    data = geojson(feature(2_600_000, 1_200_000, **broadcast()))
    monkeypatch.setattr(sources.urllib.request, "urlopen", opener(data))
    here = ["--lat", str(LAT), "--lon", str(LON), "--dir", str(tmp_path)]

    def run(*argv):
        rc = panel.main(list(argv))
        return rc, json.loads(capsys.readouterr().out)

    rc, res = run("rfmap-register", "ch-broadcast", "--dir", str(tmp_path))
    assert rc == 0 and res["register"]["sites"] == 1
    rc, res = run("rfmap-data", *here)
    assert {r["id"]: r["kept"] for r in res["registers"]} == {
        "ch-broadcast": True,
        "ch-mobile": False,
        "at-broadcast": False,
        "fr-transmitters": False,
        "gb-radio": False,
        "it-broadcast": False,
        "us-broadcast": False,
        "ca-broadcast": False,
        "au-broadcast": False,
    }
    rc, res = run("rfmap", *here, "--freq", "106M", "--cells", "21", "--radius", "5k")
    assert res["emitters"][0]["inband"] and "106 MHz" in res["emitters"][0]["info"]
    assert "OFCOM" in " ".join(res["credits"])
    rc, res = run("rfmap-forget", "ch-broadcast", "--dir", str(tmp_path))
    assert res["removed"]
    rc, res = run("rfmap-register", "nope", "--dir", str(tmp_path))
    assert rc != 0 and "nope" in res["error"]


# --- the map ----------------------------------------------------------------


def emitter(kind, lat=LAT, lon=LON, eirp=60.0):
    return {"kind": kind, "lat": lat, "lon": lon, "name": "", "eirp_dbm": eirp,
            "bands": sources.BANDS[kind]}  # fmt: skip


def test_a_mobile_site_fades_faster_than_a_hilltop_transmitter():
    def edge(kind):
        e = emitter(kind) | {"bands": sources.BANDS["mobile"]}
        m = model.build(model.Scene(emitters=[e]), LAT, LON, 800e6, 5000, 21)
        return m.inband_dbm[10, 0]

    assert edge("mobile") < edge("comms") - 15


def test_far_weak_transmitters_are_left_out_of_the_work():
    weak = emitter("fm", lat=LAT + 0.9, eirp=45.0)
    strong = emitter("fm", lat=LAT + 0.9, eirp=80.0)
    assert model.relevant(model.Scene(emitters=[weak, strong]), LAT, LON, 10_000, 145e6) == [strong]
    # ... unless it is on the very frequency of the map.
    assert len(model.relevant(model.Scene(emitters=[weak]), LAT, LON, 10_000, 100e6)) == 1


def test_thousands_of_mobile_sites_leave_the_terrain_budget_alone():
    scene = model.Scene(
        emitters=[emitter("mobile", lat=LAT + i / 1e4, lon=LON + i / 1e4) for i in range(500)]
        + [emitter("fm")]
    )
    model.check_visibility(scene, LAT, LON, 25_000, [(61, (145e6,)), (21, (800e6,))])


def test_a_base_station_matters_to_its_surroundings_only():
    def seen(km):
        far = emitter("mobile", lat=LAT + (10 + km) / 111.0)
        return model.relevant(model.Scene(emitters=[far]), LAT, LON, 10_000, 800e6)

    assert seen(3) and not seen(8)
    # Right under the mast its beam passes overhead: no more than 100 m away gives.
    m = model.build(model.Scene(emitters=[emitter("mobile")]), LAT, LON, 800e6, 1000, 101)
    assert m.inband_dbm.max() == pytest.approx(m.inband_dbm[50, 54], abs=0.1)


class Hill:
    """A ridge across the way from the north, and a count of what was read."""

    def __init__(self):
        self.read = 0

    def height(self, lat, lon, missing=0.0):
        self.read += np.size(lat)
        return np.where(np.abs(np.atleast_1d(lat) - (LAT + 0.3)) < 0.01, 4000.0, 400.0)


def test_shadows_of_a_far_transmitter_are_worked_out_coarsely_and_once():
    hill = Hill()
    cache = model.VisibilityCache(hill)
    far = emitter("fm", lat=LAT + 0.6, eirp=80.0)
    near = emitter("fm", lat=LAT, lon=LON + 0.01, eirp=60.0)
    scene = model.Scene(emitters=[far])
    lit = model.build(scene, LAT, LON, 100e6, 10_000, 61)
    dark = model.build(scene, LAT, LON, 100e6, 10_000, 61, hill, visibility=cache)
    assert lit.inband_dbm - dark.inband_dbm == pytest.approx(np.full((61, 61), 25.0))
    once = hill.read
    model.build(scene, LAT, LON, 100e6, 10_000, 21, hill, visibility=cache)
    model.build(scene, LAT, LON, 145e6, 10_000, 101, hill, visibility=cache)
    assert hill.read == once
    # The same distance priced beforehand as spent.
    budget = model.VisibilityBudget().remaining - cache.budget.remaining
    assert (
        model.check_visibility(scene, LAT, LON, 10_000, [(61, (100e6,)), (21, (145e6,))]) == budget
    )
    # A site on the map keeps the map's own detail.
    model.build(model.Scene(emitters=[near]), LAT, LON, 100e6, 10_000, 61, hill, visibility=cache)
    assert cache._masks[(near["lat"], near["lon"], 30.0), (LAT, LON, 10_000, 61), 5.0].shape == (
        61,
        61,
    )


def test_the_drawn_transmitters_are_the_ones_that_matter(tmp_path, monkeypatch):
    monkeypatch.setattr(panel, "MAX_EMITTERS", 3)
    rows = [emitter("mobile", lat=LAT + i / 1e4) for i in range(5)]
    rows += [emitter("fm", eirp=75.0), emitter("paging", eirp=40.0)]
    (tmp_path / "transmitters.json").write_text(json.dumps(rows))
    m = panel.rfmap(150e6, LAT, LON, 5000, 21, 3, 250, tmp_path, False)
    assert [e["kind"] for e in m["emitters"]] == ["paging", "fm", "mobile"]
    assert m["emitters_left_out"] == 4


# --- OpenStreetMap ----------------------------------------------------------


def way(ident, tags):
    return {"type": "way", "id": ident, "tags": tags,
            "geometry": [{"lat": LAT, "lon": LON}, {"lat": LAT + 0.01, "lon": LON}]}  # fmt: skip


def node(ident, tags):
    return {"type": "node", "id": ident, "lat": LAT, "lon": LON, "tags": tags}


def test_every_electrified_line_counts_but_not_in_a_tunnel():
    rail = {"electrified": "contact_line"}
    got = sources.parse_overpass({"elements": [
        way(1, {"railway": "narrow_gauge", "voltage": "11000", **rail}),
        way(2, {"railway": "tram", "voltage": "600", **rail}),
        way(3, {"railway": "rail", "tunnel": "yes", **rail}),
        way(4, {"highway": "primary", "trolley_wire": "yes"}),
        way(5, {"railway": "rail", "electrified": "no"}),
        node(6, {"power": "generator", "generator:source": "wind"}),
        node(7, {"power": "plant", "plant:source": "solar"}),
        node(8, {"power": "plant", "plant:source": "hydro"}),
    ]})  # fmt: skip
    assert [ln["kind"] for ln in got["lines"]] == [
        "railway", "railway", "railway", "wind_turbine", "solar_plant",
    ]  # fmt: skip
    assert got["lines"][1]["kv"] == pytest.approx(0.6)
    assert model.line_noise_db("solar_plant", 20, 30, 7e6) > 0
    for part in ("narrow_gauge", "trolley_wire", "tunnel", "wind", "solar"):
        assert part in sources.overpass_query(46.4, 6.9, 46.6, 7.1)


def test_towers_that_carry_no_antennas_are_not_transmitters():
    def kinds(tags):
        got = sources.parse_overpass({"elements": [node(1, tags)]})
        return [e["kind"] for e in got["emitters"]]

    for silent in ("lighting", "bell_tower", "observation", "cooling", "lightning_protection"):
        assert kinds({"man_made": "tower", "tower:type": silent}) == []
    assert kinds({"man_made": "tower"}) == []  # a castle ruin as likely as a relay
    assert kinds({"man_made": "mast"}) == ["comms"]
    assert kinds({"man_made": "tower", "tower:type": "observation",
                  "communication:television": "dvb-t2"}) == ["tv"]  # fmt: skip
    assert kinds({"man_made": "mast", "communication:lte": "yes"}) == ["mobile"]
    assert kinds({"man_made": "mast", "communication:mobile_phone": "no"}) == ["comms"]
    assert kinds({"man_made": "monitoring_station", "monitoring:water_level": "yes"}) == []


def test_mapped_frequencies_of_a_broadcast_mast_are_its_channels():
    def one(tags, lat=LAT, lon=LON):
        element = node(1, {"man_made": "mast", **tags}) | {"lat": lat, "lon": lon}
        (e,) = sources.parse_overpass({"elements": [element]})["emitters"]
        return e

    radio = {"communication:radio": "fm"}
    fm = one(radio | {"frequency": "101.2 MHz;88500000;144.8 MHz"})
    assert fm["bands"] == [[88.35e6, 88.65e6], [101.05e6, 101.35e6]]
    assert fm["info"] == "88.5, 101.2 MHz"
    # Without a unit it would be 101 Hz: nothing is made of it.
    assert one(radio | {"frequency": "101.2"})["bands"] == sources.BANDS["fm"]
    assert "info" not in one(radio)
    tv = {"communication:television": "yes", "frequency": "545 MHz"}
    assert one(tv)["bands"] == [[541e6, 549e6]]
    assert one(tv, 40.7, -74.0)["bands"] == [[542e6, 548e6]]
    # What a mast is for other uses says nothing about broadcasting.
    other = one({"communication:mobile_phone": "yes", "frequency": "806 MHz"})
    assert other["bands"] == sources.BANDS["mobile"]


def test_base_stations_and_tv_use_other_bands_in_north_america():
    cells = "LTE,310,1,1,1,0,-74.0,40.7\nLTE,228,1,1,1,0,7.44,46.95\n"
    new_york, bern = sources.parse_opencellid(cells)
    assert bern["bands"] == sources.BANDS["mobile"]
    assert new_york["bands"] == broadcastbands.mobile("US")
    # The phones' own halves of the bands stay free.
    assert not any(lo < 835e6 < hi or lo < 1880e6 < hi for lo, hi in new_york["bands"])
    assert sources.bands_at("fm", 40.7, -74.0) == sources.BANDS["fm"]


def test_a_query_that_ran_out_of_time_is_not_an_empty_area(tmp_path):
    late = {"elements": [], "remark": 'runtime error: Query timed out in "query" at line 3'}
    with pytest.raises(ValueError, match="smaller"):
        store.fetch_area(tmp_path, LAT, LON, 15_000, lambda box: late)
    assert store.areas(tmp_path) == []


def test_a_busy_server_is_followed_by_another_one(monkeypatch):
    monkeypatch.delenv("SDRDSP_OVERPASS", raising=False)
    asked = []

    def flaky(req, timeout=0):
        asked.append(req.full_url)
        if len(asked) == 1:
            raise urllib.error.HTTPError(req.full_url, 504, "busy", {}, None)
        if len(asked) == 2:
            raise urllib.error.URLError("Network is unreachable")
        if len(asked) == 3:
            return Reply(b'{"elements": [], "remark": "runtime error: timed out"}')
        return Reply(b'{"elements": [1]}')

    got = sources.fetch_overpass((0, 0, 1, 1), flaky, pause=0)
    assert got == {"elements": [1]} and asked == [*sources.OVERPASS_SERVERS] * 2
    assert got.server == "overpass.private.coffee"


def test_your_own_overpass_server_is_the_only_one_asked(monkeypatch):
    monkeypatch.setenv("SDRDSP_OVERPASS", "https://overpass.example/api/interpreter")
    asked = []

    def down(req, timeout=0):
        asked.append(req.full_url)
        raise urllib.error.URLError("down")

    with pytest.raises(OSError):
        sources.fetch_overpass((0, 0, 1, 1), down, pause=0)
    assert set(asked) == {"https://overpass.example/api/interpreter"}


def test_overpass_answers_are_bounded(monkeypatch):
    monkeypatch.setattr(sources, "MAX_OVERPASS_BYTES", 100)
    with pytest.raises(ValueError, match="smaller"):
        sources.fetch_overpass((0, 0, 1, 1), lambda r, timeout=0: Reply(b" " * 200), pause=0)


def test_retries_end_before_the_dashboard_gives_up():
    clock = [0.0]

    def slow(req, timeout=0):
        clock[0] += timeout
        raise TimeoutError

    with pytest.raises(OSError):
        sources.fetch_overpass(
            (0, 0, 1, 1), slow, pause=1, clock=lambda: clock[0],
            sleep=lambda s: clock.__setitem__(0, clock[0] + s),
        )  # fmt: skip
    assert clock[0] <= 280  # sdrbox stops the worker at 300 s


def test_an_offline_box_is_told_at_once(monkeypatch):
    monkeypatch.delenv("SDRDSP_OVERPASS", raising=False)
    asked = []

    def offline(req, timeout=0):
        asked.append(req.full_url)
        raise urllib.error.URLError(OSError("Network is unreachable"))

    with pytest.raises(OSError, match="unreachable"):
        sources.fetch_overpass((0, 0, 1, 1), offline, sleep=lambda s: pytest.fail("waited"))
    assert asked == [*sources.OVERPASS_SERVERS]


def test_shadow_detail_follows_the_size_of_a_cell():
    def step(radius, cells, site=(LAT, LON)):
        return model._shadow_step(site, (LAT, LON, radius, cells))

    assert step(2_000, 41) == 60  # no finer than the terrain itself
    assert step(40_000, 61) == pytest.approx(40_000 * 2 / 60 / 8)
    assert step(2_000, 41, (LAT + 0.5, LON)) == 200  # far away: only large ridges count
