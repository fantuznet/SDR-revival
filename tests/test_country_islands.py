"""Islands belong to their country, and are allowed only where a text covers them.

Towns and lighthouses by hand, most of them on islands, because an outline of the
mainland alone looks complete on a map of Europe.
"""

import re

import pytest

from sdrdsp import bands, countries
from sdrdsp.countries.where import locate

# Code: name, latitude, longitude; ...
PLACES = """
AU: Hobart -42.88 147.33; King Island -39.93 143.85; Flinders -40.12 148; Lord Howe -31.55 159.08;
Thursday Island -10.58 142.22; Kingscote -35.655 137.64; Macquarie -54.5 158.94; Rottnest -32
115.52
AX: Mariehamn 60.1 19.935
BQ: Kralendijk 12.15 -68.27
BR: Fernando de Noronha -3.84 -32.41
CA: Victoria 48.43 -123.37; Haida Gwaii 53.25 -132.09; Iqaluit 63.75 -68.52; Charlottetown 46.238
-63.13; St Johns 47.56 -52.71; Sable Island 43.93 -59.91; Iles de la Madeleine 47.38 -61.87;
Resolute 74.7 -94.83
CC: Cocos -12.19 96.83
CL: Easter -27.15 -109.43
CO: San Andres 12.58 -81.7
CW: Willemstad 12.11 -68.93
CX: Christmas -10.42 105.68
CY: Nicosia 35.17 33.36; Limassol 34.68 33.04
DE: Helgoland 54.182 7.887; Sylt 54.907 8.31; Borkum 53.588 6.67; Ruegen 54.418 13.433; Fehmarn
54.437 11.193; Hiddensee 54.58 13.11; Pellworm 54.517 8.65; Juist 53.68 7; Amrum 54.65 8.35
DK: Ronne 55.1 14.706; Christianso 55.32 15.187; Odense 55.4 10.39; Copenhagen 55.676 12.568;
Nykobing F 54.765 11.87; Laeso 57.27 11; Anholt 56.71 11.52; Samso 55.87 10.6; Aero 54.89
10.41; Fano 55.44 8.4; Hesselo 56.198 11.71
EA: Ceuta 35.888 -5.316; Melilla 35.293 -2.938; Chafarinas 35.18 -2.43
EC: Galapagos -0.9 -89.6
EE: Kuressaare 58.253 22.485; Ruhnu 57.8 23.25
ES: Palma 39.57 2.65; Mahon 39.888 4.262; Ciutadella 40 3.838; Ibiza 38.908 1.432; Formentera
38.706 1.43; Cabrera 39.145 2.94; Alboran 35.939 -3.035; Tabarca 38.166 -0.475; Ons 42.38 -8.93
FO: Torshavn 62.01 -6.77; Suduroy 61.55 -6.8
FR: Ajaccio 41.927 8.737; Bastia 42.697 9.45; Bonifacio 41.387 9.16; Ouessant 48.457 -5.096;
Belle-Ile 47.347 -3.152; Groix 47.639 -3.453; Sein 48.037 -4.85; Yeu 46.727 -2.347;
Porquerolles 43 6.202; Le Levant 43.03 6.46; Molene 48.397 -4.957; Re 46.203 -1.367; Oleron
45.888 -1.2; Chausey 48.87 -1.82; Hoedic 47.34 -2.877
GB: Lerwick 60.155 -1.145; Unst 60.755 -0.88; Fair Isle 59.54 -1.63; Foula 60.135 -2.07; Kirkwall
58.981 -2.96; North Ronaldsay 59.37 -2.42; Stornoway 58.209 -6.387; Barra 56.956 -7.487; St
Kilda 57.812 -8.57; Tobermory 56.62 -6.07; Portree 57.413 -6.194; Tiree 56.505 -6.88; Islay
55.757 -6.288; North Rona 59.12 -5.82; Scilly 49.914 -6.315; Lundy 51.176 -4.668; Newport IoW
50.7 -1.294; Holyhead 53.309 -4.633; Rathlin 55.292 -6.195; Lindisfarne 55.67 -1.8; Benbecula
57.44 -7.36
GF: Cayenne 4.93 -52.33
GG: St Peter Port 49.455 -2.537; Alderney 49.714 -2.205; Sark 49.433 -2.361; Herm 49.471 -2.449
GR: Heraklion 35.339 25.133; Rhodes 36.44 28.22; Corfu 39.62 19.92; Mytilene 39.107 26.555; Chios
38.37 26.136; Samos 37.755 26.977; Kos 36.893 27.288; Kastellorizo 36.15 29.59; Santorini
36.417 25.432; Mykonos 37.446 25.328; Gavdos 34.84 24.085; Zakynthos 37.79 20.9; Skyros 38.905
24.565; Lemnos 39.875 25.06; Symi 36.616 27.837; Kasos 35.42 26.92; Karpathos 35.51 27.21;
Agios Efstratios 39.54 24.99
HR: Zadar 44.12 15.23; Hvar 43.17 16.44; Vis 43.06 16.18; Lastovo 42.77 16.9; Palagruza 42.393
16.258; Pag 44.445 15.05; Cres 44.96 14.408; Losinj 44.53 14.47; Korcula 42.96 17.135;
Dubrovnik 42.65 18.09
IC: Las Palmas 28.124 -15.43; Santa Cruz de Tenerife 28.467 -16.25; Arrecife 28.963 -13.548; Puerto
del Rosario 28.5 -13.862; La Gomera 28.092 -17.11; Valverde 27.81 -17.915; La Palma 28.683
-17.765; La Graciosa 29.23 -13.503
IE: Inishmore 53.12 -9.67; Achill 53.96 -10; Tory 55.264 -8.22; Cape Clear 51.44 -9.5
IM: Douglas 54.15 -4.482
IN: Port Blair 11.67 92.74; Kavaratti 10.57 72.64
IS: Reykjavik 64.147 -21.94; Vestmannaeyjar 63.44 -20.27; Grimsey 66.54 -18.01
IT: Palermo 38.116 13.361; Catania 37.502 15.087; Cagliari 39.223 9.121; Sassari 40.727 8.56; La
Maddalena 41.214 9.408; Lampedusa 35.502 12.609; Linosa 35.865 12.866; Pantelleria 36.83
11.945; Lipari 38.467 14.953; Ustica 38.708 13.193; Capri 40.551 14.243; Ponza 40.895 12.96;
Elba 42.814 10.32; Giglio 42.36 10.918; Tremiti 42.123 15.51; Capraia 43.05 9.84; Favignana
37.931 12.327; Marettimo 37.968 12.073; Stromboli 38.805 15.235; Pianosa 42.585 10.095;
Montecristo 42.33 10.29; Ventotene 40.797 13.43; Asinara 41.06 8.26
JE: St Helier 49.187 -2.107
JP: Naha 26.21 127.68; Ogasawara 27.09 142.19; Ishigaki 24.34 124.16; Yonaguni 24.46 122.98;
Hachijo 33.11 139.79; Minamidaito 25.83 131.23
KR: Jeju 33.5 126.53; Ulleungdo 37.48 130.9
MQ: Fort-de-France 14.6 -61.07
MT: Valletta 35.898 14.514; Gozo 36.044 14.239
NC: Noumea -22.27 166.45
NF: Norfolk -29.05 167.96
NL: Texel 53.055 4.798; Terschelling 53.36 5.22; Schiermonnikoog 53.48 6.165; Ameland 53.45 5.77;
Vlieland 53.296 5.07; Middelburg 51.5 3.61; Lelystad 52.51 5.475
NO: Tromso 69.65 18.956; Svolvaer 68.234 14.568; Rost 67.52 12.1; Utsira 59.307 4.88; Vardo 70.37
31.11
NZ: Chatham -43.95 -176.56; Stewart -46.9 168.13
PF: Papeete -17.54 -149.57
PL: Hel 54.608 18.8; Swinoujscie 53.91 14.247
PM: Miquelon 46.78 -56.18
PR: San Juan 18.466 -66.106; Vieques 18.147 -65.44; Culebra 18.303 -65.3; Mona 18.087 -67.89
PT: Ponta Delgada 37.74 -25.67; Angra 38.655 -27.22; Horta 38.532 -28.626; Santa Cruz das Flores
39.453 -31.13; Vila do Corvo 39.672 -31.113; Vila do Porto 36.95 -25.145; Funchal 32.65 -16.91;
Porto Santo 33.06 -16.335; Selvagem 30.142 -15.868; Berlengas 39.415 -9.508
RE: Reunion -20.88 55.45
SE: Visby 57.64 18.296; Oland 56.88 16.65
SJ: Longyearbyen 78.22 15.64; Ny-Alesund 78.925 11.93; Bjornoya 74.5 19; Jan Mayen 70.99 -8.5
TR: Bozcaada 39.835 26.07; Gokceada 40.2 25.9
US: Honolulu 21.307 -157.858; Hilo 19.72 -155.08; Lihue 21.975 -159.37; Kaunakakai 21.09 -157.02;
Kahului 20.889 -156.47; Niihau 21.9 -160.15; French Frigate 23.75 -166.15; Kodiak 57.79
-152.407; Unalaska 53.874 -166.54; Adak 51.88 -176.658; Attu 52.9 172.9; St Paul 57.122
-170.28; Nome 64.5 -165.4; Gambell 63.78 -171.74; Sitka 57.053 -135.33; Shemya 52.72 174.11;
Little Diomede 65.755 -168.93; Atka 52.2 -174.2; Key West 24.555 -81.78; Dry Tortugas 24.628
-82.873; Nantucket 41.283 -70.1; Block Island 41.17 -71.58; Avalon 33.343 -118.327; San Nicolas
33.25 -119.5; Farallon 37.698 -123; Friday Harbor 48.535 -123.015; Isle Royale 48 -88.85; Point
Roberts 48.985 -123.06
VI: Charlotte Amalie 18.342 -64.93; Christiansted 17.746 -64.703
YT: Mayotte -12.78 45.23
"""
MAX_OUTLINES = 1_300_000  # bytes of borders.json


def places():
    for row in re.split(r"\n(?=[A-Z]{2}: )", PLACES.strip()):
        code, _, towns = row.partition(": ")
        for town in towns.replace("\n", " ").split(";"):
            name, lat, lon = town.strip().rsplit(" ", 2)
            yield code, name, float(lat), float(lon)


@pytest.fixture(autouse=True)
def no_settings(monkeypatch, tmp_path):
    for name in ("SDRBOX_LAT", "SDRBOX_LON", "SDRDSP_TX_BANDS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(tmp_path / "location.yaml"))
    monkeypatch.setenv("SDRDSP_COUNTRIES_DIR", str(tmp_path / "countries"))
    monkeypatch.setenv("SDRBOX_STATIONS", str(tmp_path / "stations.yaml"))


def test_every_place_lies_in_its_country():
    wrong = {
        name: (code, got)
        for code, name, lat, lon in places()
        if (got := locate(lat, lon).code) != code
    }
    assert not wrong and len(list(places())) > 250


@pytest.mark.parametrize(
    ("position", "code", "name"),
    [
        ((37.74, -25.67), "PT", "Portugal"),
        ((32.65, -16.91), "PT", "Portugal"),
        ((78.22, 15.64), "SJ", "Svalbard and Jan Mayen"),
        ((12.15, -68.27), "BQ", "Caribbean Netherlands"),
        ((62.01, -6.77), "FO", "Faroe Islands"),
        ((35.34, 25.13), "GR", "Greece"),
        ((13.45, 144.75), "GU", "Guam"),
    ],
)
def test_an_island_without_rules_is_named_and_refused(position, code, name):
    """The box said "at sea" in the first two and in the fourth, "Norway" in the third."""
    here = locate(*position)
    assert (here.code, here.name) == (code, name)
    for licence in ("CH-HB9", "NL-F", "US-EXTRA"):
        with pytest.raises(bands.TxNotAllowed, match=f"in or next to {code}: no rules"):
            bands.limits(licence, here)


@pytest.mark.parametrize("position", [(34.59, 32.99), (35.33, 33.32)])  # Akrotiri, Kyrenia
def test_land_without_a_country_in_the_map_is_not_called_the_sea_alone(position):
    here = locate(*position)
    assert here.code is None and "or on land without a country" in here.name
    with pytest.raises(bands.TxNotAllowed, match="British bases and the north of Cyprus"):
        bands.limits("CH-HB9", here)


def test_which_islands_the_built_in_files_cover():
    """Only what the text behind a file names; docs/countries.md has the list."""
    covered = {
        c: countries.load(c).covers for c in ("ES", "FR", "GB", "IT", "NL", "US", "AU", "CA")
    }
    assert covered == {
        "ES": ("ES", "IC", "EA"), "FR": ("FR",), "GB": ("GB", "GG", "IM", "JE"), "IT": ("IT",),
        "NL": ("NL",), "US": ("US", "PR", "VI"), "AU": ("AU",), "CA": ("CA",),
    }  # fmt: skip


def test_a_file_of_ones_own_can_name_the_prefix_of_the_azores(tmp_path):
    folder = tmp_path / "countries"
    folder.mkdir()
    (folder / "pt.toml").write_text(
        """code = "PT"
name = "Portugal"
itu_region = 1
regulator = "made up"
checked = 2026-12-26
[[source]]
title = "made up"
url = "https://example.org"
[[licence]]
id = "1"
name = "made up"
cept = "full"
[[visitor]]
cept = "full"
as = "1"
prefix = "CT"
areas = {PT-20 = "Q1", PT-30 = "Q2"}
[[band]]
name = "2 m"
low = "144M"
high = "146M"
status = "primary"
power = {1 = "10 W PEP"}
""",
        encoding="utf-8",
    )
    for place, prefix in (((38.72, -9.14), "CT"), ((37.74, -25.67), "Q1"), ((32.65, -16.91), "Q2")):
        assert bands.limits("CH-HB9", locate(*place)).prefixes[0] == prefix


def test_the_outlines_stay_small():
    """Read at each start of `sdrdsp country`, and part of the package."""
    assert (countries.HERE / "borders.json").stat().st_size < MAX_OUTLINES
