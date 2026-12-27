"""The inventions catalogue: every demo finds what it simulated, every run() reads real-format input."""

import json
import math
import re
import wave
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import sigmf_io
from sdrdsp.inventions import (
    aircraft_weather,
    clocks,
    doppler_pass,
    hydrogen,
    ism_census,
    meteors,
    navaids,
    passive_radar,
    presence,
    registry,
    remote_id,
    score,
    sferics,
    sid,
    spectrum_watch,
    wifi_census,
)
from sdrdsp.inventions._common import read_csv2, rounded
from sdrdsp.inventions.cli import _opts, cmd_invent

ROOT = Path(__file__).resolve().parent.parent
REG = registry()


@pytest.mark.parametrize("name", list(REG))
@pytest.mark.parametrize("seed", [1, 2])
def test_demo_finds_what_it_simulated(name, seed):
    res = REG[name].demo(seed)
    assert res["ok"], json.dumps(rounded(res))[:2000]
    json.dumps(rounded(res))  # JSON-safe after rounding


@pytest.mark.parametrize("name", list(REG))
def test_meta_is_complete(name):
    meta = REG[name].META
    for key in ("name", "title", "hardware", "input", "summary"):
        assert meta[key]
    for key in ("inventiveness", "usefulness", "difficulty"):
        assert 1 <= meta[key] <= 5
    assert REG[name].__doc__


def test_docs_table_matches_the_ratings():
    text = (ROOT / "docs" / "inventions.md").read_text()
    for name, mod in REG.items():
        m = mod.META
        row = re.search(rf"^\|[^\n]*`{name}`[^\n]*$", text, re.M)
        assert row, f"{name} missing from docs/inventions.md table"
        cells = [c.strip() for c in row.group(0).strip("|").split("|")]
        assert [m["inventiveness"], m["usefulness"], m["difficulty"], score(m)] == [
            int(c) for c in cells[2:6]
        ], name
        assert f'id="{name}"' in text or f"({name})" in text


# ------------------------------------------------------------------ run() inputs


def _sigmf(tmp, name, x, rate, freq=100e6):
    base = tmp / name
    sigmf_io.write_samples(base, np.asarray(x, np.complex64), rate, freq)
    return str(base) + ".sigmf-meta"


def test_passive_radar_run_from_two_recordings(tmp):
    ref, surv = passive_radar.simulate(3, n=1 << 16, delay=11, doppler=-25.0)
    a = _sigmf(tmp, "ref", ref, 200e3, 195.936e6)
    b = _sigmf(tmp, "surv", surv, 200e3, 195.936e6)
    res = passive_radar.run(a, {"surv": b, "max_delay": 32})
    assert res["delay_samples"] == 11
    assert res["doppler_hz"] == pytest.approx(-25, abs=4)
    assert res["bistatic_speed_ms"] > 0  # closing in: negative Doppler is positive speed here
    c = _sigmf(tmp, "other", surv, 100e3)
    with pytest.raises(ValueError):
        passive_radar.run(a, {"surv": c})


def test_presence_from_iq_and_csv(tmp):
    rate, n = 2000.0, 2000 * 120
    t = np.arange(n) / rate
    level = 1 + 0.5 * (t > 60) * np.sin(2 * np.pi * 1.3 * t + 3 * np.sin(2 * np.pi * 0.4 * t))
    iq = level * np.exp(2j * np.pi * 300 * t)
    res = presence.run(_sigmf(tmp, "pres", iq, rate), {"offset": 300, "window": 30, "calib": 60})
    assert [w["label"] for w in res["windows"]][-2:] == ["motion", "motion"]
    csv = tmp / "level.csv"
    lv = presence.simulate(4)
    csv.write_text("t,db\n" + "\n".join(f"{i / 10},{v}" for i, v in enumerate(lv)))
    labels = [w["label"] for w in presence.run(str(csv), {})["windows"]]
    assert labels[0] == "empty" and labels[-1] == "still"


def test_hydrogen_helpers_and_runs(tmp):
    assert hydrogen.photons_per_second(-100) == pytest.approx(1.06e11, rel=0.01)
    assert hydrogen.noise_power_dbm(290, 1) == pytest.approx(-174, abs=0.1)
    assert hydrogen.y_factor_tsys(2.0, 1.0, 290, 10) == pytest.approx(270)
    iq = hydrogen.simulate(5, frames=8000)
    res = hydrogen.run(_sigmf(tmp, "hi", iq, 2.4e6, hydrogen.F_HI + 200e3), {"nfft": 256})
    assert res["detected"] and res["radial_velocity_kms"] == pytest.approx(25, abs=3)
    t = np.arange(0, 1200, 4.0)
    p = 1 + 3 * np.exp(-0.5 * ((t - 600) / 120) ** 2)
    csv = tmp / "drift.csv"
    csv.write_text("\n".join(f"{a},{b}" for a, b in zip(t, p, strict=True)))
    beam = hydrogen.run(str(csv), {"dec": 0})
    assert beam["fwhm_s"] == pytest.approx(2.3548 * 120, rel=0.02)


def test_meteors_run_and_hourly(tmp):
    x, _ = meteors.simulate(7, seconds=60, count=3)
    res = meteors.run(_sigmf(tmp, "graves", x, 8000.0, 143.049e6), {"t0": 1765670400})
    assert res["count"] == 3
    assert res["per_hour"] == {"00": 3}


def test_ism_census_run_with_nodes(tmp):
    recs, nodes, _ = ism_census.simulate(2)
    path = tmp / "ism.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in recs) + "\nnot json\n{broken\n")
    spec = ";".join(f"{k}={v[0]}:{v[1]}" for k, v in nodes.items())
    res = ism_census.run(str(path), {"nodes": spec})
    assert res["cars_estimate"] == 25
    assert any("position" in row for row in res["table"])
    assert ism_census.band({"freq": 868300000}) == "868"
    assert ism_census.band({"freq": 315.0}) == "315"
    assert ism_census.band({"freq": 144.8}) == "other"
    assert ism_census.band({}) == "433"
    assert ism_census.category({"model": "Mystery"}) == "other"
    # same device on two days: two hashes (the salt rotates daily)
    one = {"model": "Nexus-TH", "id": 1, "time": 0}
    two = {**one, "time": 86400 * 2}
    assert ism_census.census([one, two])["devices"] == 2


def test_wifi_census_parse_and_run(tmp):
    rows = wifi_census.simulate(3, minutes=12)
    text = "\n".join(f"{t}\t{m}\t{d:.0f}" for t, m, d in rows) + "\nbad\tline\n1\tx\t\n"
    p = tmp / "probes.tsv"
    p.write_text(text)
    res = wifi_census.run(str(p), {"window": 120})
    assert res["devices"] >= 5 and res["randomised_share"] == 1.0
    assert not wifi_census.randomised("00:11:22:33:44:55")
    assert wifi_census.randomised("da:a1:19:00:00:01")
    assert not wifi_census.randomised("zz:00")
    assert wifi_census.ring(wifi_census.distance_m(-40)) == "room"
    assert wifi_census.census([]) == {"windows": [], "devices": 0}


def test_spectrum_watch_run(tmp):
    p = tmp / "sweep.csv"
    p.write_text(spectrum_watch.simulate(4, sweeps=60) + "\nshort,line\n")
    res = spectrum_watch.run(str(p), {})
    assert res["by_kind"]["continuous wideband"] == 1
    assert spectrum_watch.label(2e6, 0.9).startswith("narrow, steady")


def test_remote_id_decodes_and_tracks(tmp):
    lines, truth = remote_id.simulate()
    p = tmp / "rid.txt"
    p.write_text("\n".join(lines) + "\n\n0d01\n")
    res = remote_id.run(str(p), {"home": "46.5:7.0"})
    assert {d["uas_id"] for d in res["drones"]} == set(truth["drones"])
    near = min(res["drones"], key=lambda d: d["distance_m"])
    assert near["distance_m"] == pytest.approx(math.hypot(400, 250), rel=0.02)
    assert near["operator"]["lat"] == pytest.approx(near["last"]["lat"] - 0.001, abs=1e-6)
    msg = remote_id.decode_message(remote_id.encode_location(46.2, 6.1, 120.0, 100.0, 270))
    assert msg["speed_ms"] == pytest.approx(100.0, abs=0.4)
    assert msg["direction_deg"] == 270 and msg["height_m"] == 120.0
    selfid = bytes([0x32, 0]) + b"Survey flight".ljust(23, b"\0")
    track = remote_id.track([remote_id.ble(selfid, 9)])
    assert track["drones"][0]["description"] == "Survey flight"
    assert remote_id.decode_payload("0011") is None


def test_sferics_run_wav_and_iq(tmp):
    x, _ = sferics.simulate(5, seconds=5, count=8)
    wav = tmp / "vlf.wav"
    with wave.open(str(wav), "w") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes((np.clip(x / 3, -1, 1) * 32767).astype("<i2").tobytes())
    assert abs(sferics.run(str(wav), {})["strokes"] - 8) <= 1
    res = sferics.run(_sigmf(tmp, "vlf", x + 0j, 48000.0, 10e3), {})
    assert abs(res["strokes"] - 8) <= 1


def test_aircraft_weather_from_snapshots(tmp):
    ac, home = aircraft_weather.simulate(3, count=200)
    folder = tmp / "snaps"
    folder.mkdir()
    for i in range(0, 200, 50):
        (folder / f"aircraft-{i}.json").write_text(
            json.dumps({"now": i, "aircraft": ac[i : i + 50]})
        )
    res = aircraft_weather.run(str(folder), {"home": f"{home[0]}:{home[1]}"})
    assert res["aircraft"] == 200 and len(res["coverage_km"]) >= 20
    jl = tmp / "snaps.jsonl"
    jl.write_text(json.dumps({"aircraft": ac[:10]}) + "\n\n" + json.dumps({"aircraft": ac[10:20]}))
    assert aircraft_weather.run(str(jl), {})["aircraft"] == 20
    spd, frm = aircraft_weather.wind(100, 90, 100, 90)
    assert spd == pytest.approx(0, abs=1e-9)
    spd, frm = aircraft_weather.wind(110, 0, 100, 0)  # tailwind from the south
    assert spd == pytest.approx(10) and frm == pytest.approx(180)
    assert aircraft_weather.temperature_c(661.47, 1.0) == pytest.approx(15, abs=0.5)
    low = aircraft_weather.profile([{"alt_baro": "ground"}, {"alt_baro": 500}])
    assert low == []


def test_navaids_run_vor_and_ils(tmp):
    iq, rate = navaids.simulate_vor(312.0, seed=2)
    res = navaids.run(_sigmf(tmp, "vor", iq, rate, 114.6e6), {})
    assert abs((res["radial_deg"] - 312 + 180) % 360 - 180) < 1
    iq, rate = navaids.simulate_ils(0.15, 0.25, seed=2)
    res = navaids.run(_sigmf(tmp, "ils", iq, rate, 110.3e6), {"kind": "ils"})
    assert res["side"] == "right" and res["ddm"] == pytest.approx(-0.10, abs=0.01)


def test_doppler_pass_iq_and_csv(tmp):
    rate, secs, f0 = 8000.0, 400, 145.8e6
    t = np.arange(int(rate * secs)) / rate
    rel = doppler_pass.model(np.array([f0, 200.0, 7000.0, 500e3]), t) - f0  # +-3.4 kHz
    iq = np.exp(2j * np.pi * np.cumsum(rel) / rate)
    res = doppler_pass.run(_sigmf(tmp, "pass", iq, rate, f0), {"nominal": f0})
    assert res["tca_s"] == pytest.approx(200, abs=3)
    assert res["closest_km"] == pytest.approx(500, rel=0.1)
    assert abs(res["ppm_vs_nominal"]) < 0.1
    tt, ff = doppler_pass.simulate(4)
    csv = tmp / "pass.csv"
    csv.write_text("t,f\n" + "\n".join(f"{a},{b}" for a, b in zip(tt, ff, strict=True)))
    assert doppler_pass.run(str(csv), {})["tca_s"] == pytest.approx(300, abs=3)


def test_clocks_csv_and_iq(tmp):
    y = clocks.simulate(2, seconds=600)
    csv = tmp / "f.csv"
    csv.write_text("\n".join(f"{i},{1e8 * (1 + v)}" for i, v in enumerate(y)))
    res = clocks.run(str(csv), {"nominal": 1e8})
    assert res["offset_ppm"] == pytest.approx(1.3, abs=0.01)
    rate = 8000.0
    t = np.arange(int(rate * 6)) / rate
    iq = np.exp(2j * np.pi * 1500.25 * t)
    res = clocks.run(_sigmf(tmp, "clk", iq, rate, 10e6 - 1500), {"nominal": 10e6})
    assert res["offset_ppm"] == pytest.approx(0.025, abs=0.002)


def test_sid_csv_and_iq(tmp):
    t, level, _ = sid.simulate(3)
    csv = tmp / "sid.csv"
    csv.write_text("\n".join(f"{a},{b}" for a, b in zip(t, level, strict=True)))
    assert len(sid.run(str(csv), {})["flares"]) == 2
    rate = 1000.0
    tt = np.arange(int(rate * 120)) / rate
    iq = np.exp(2j * np.pi * 100 * tt)
    res = sid.run(_sigmf(tmp, "vlf", iq, rate, 23.3e3), {"offset": 100, "step": 1})
    assert res["flares"] == []


def test_read_csv2_skips_headers(tmp):
    p = tmp / "x.csv"
    p.write_text("time,value\n# comment\n1,2\n3,4,5\n")
    a, b = read_csv2(p)
    assert list(a) == [1, 3] and list(b) == [2, 4]
    assert rounded({"x": [np.float64(1.23456), float("nan")]}) == {"x": [1.235, None]}


# ------------------------------------------------------------------------- CLI


class A:
    def __init__(self, action, name="all", input=None, set=None, seed=1):
        self.action, self.name, self.input, self.set, self.seed = action, name, input, set, seed


def test_cli_list_show_demo_run(tmp, capsys):
    assert cmd_invent(A("list")) == 0
    assert "aircraft-weather" in capsys.readouterr().out
    assert cmd_invent(A("show", "meteors")) == 0
    assert "GRAVES" in capsys.readouterr().out
    assert cmd_invent(A("demo", "navaids")) == 0
    assert '"ok": true' in capsys.readouterr().out
    assert cmd_invent(A("demo", "all")) == 0
    assert capsys.readouterr().out.count("ok ") == len(REG)
    assert cmd_invent(A("demo", "nope")) == 2
    assert cmd_invent(A("run", "remote-id")) == 2
    lines, _ = remote_id.simulate()
    p = tmp / "rid.txt"
    p.write_text("\n".join(lines))
    capsys.readouterr()
    assert cmd_invent(A("run", "remote-id", str(p), ["home=46.5:7.0"])) == 0
    assert "uas_id" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        _opts(["novalue"])


def test_cli_entry_through_main(capsys, monkeypatch):
    from sdrdsp.__main__ import main

    main(["invent", "list"])
    assert "passive-radar" in capsys.readouterr().out
    monkeypatch.setattr(meteors, "demo", lambda seed: {"ok": False})
    with pytest.raises(SystemExit) as exc:
        main(["invent", "demo", "meteors"])
    assert exc.value.code == 1


# ------------------------------------------------------------- wave 2 inventions


def test_geo_radio_locators_and_sun():
    from sdrdsp.inventions import geo_radio as g

    lat, lon = g.locator_to_latlon("JN18du")
    assert g.latlon_to_locator(lat, lon, 6) == "JN18du"
    assert g.latlon_to_locator(lat, lon, 8)[:6] == "JN18du"
    assert g.locator_to_latlon("JN18du45")[0] == pytest.approx(lat, abs=0.03)
    km, brg = g.path("JN18", "FN42")
    assert 5000 < km < 6000 and 270 < brg < 310
    # The edges of the world, and a longitude written the other way round.
    assert (
        g.latlon_to_locator(90, 180) == "AR09ax" and g.latlon_to_locator(46.2, 366.1)[:4] == "JN36"
    )
    for bad in ("J", "JN1", "ZZ99", "JNxx", "JN36zz", "JN36bfxx"):
        with pytest.raises(ValueError):
            g.locator_to_latlon(bad)
    noon = 1781870400.0  # 2026-06-19 12:00 UTC
    assert g.sun_elevation(48.85, 2.35, noon) > 60
    assert g.sun_elevation(48.85, 2.35, noon + 12 * 3600) < -15
    assert g.midpoint(0, 0, 0, 90) == pytest.approx((0, 45))


def test_wspr_parse_variants_and_files(tmp):
    from sdrdsp.inventions import wspr

    s = wspr.parse_all_wspr("261214 0102  -12  0.2   14.097104  0  K1ABC FN42 37  0  1  0")
    assert s["tx_call"] == "K1ABC" and s["snr"] == -12 and s["mhz"] == pytest.approx(14.097104)
    # As wsprd writes it: a locator of six characters comes with a hash of the call.
    line = "261226 1204 -15  0.02  10.1402000  {} FK52UD 37   0  0.65  1  1    0  0   0     1   806"
    s = wspr.parse_all_wspr(line.format("<PJ4/K1ABC>"))
    assert (s["tx_call"], s["tx_loc"], s["dbm"]) == ("PJ4/K1ABC", "FK52UD", 37)
    assert wspr.parse_all_wspr(line.format("<...>")) is None  # its call was not heard yet
    assert wspr.parse_all_wspr("261214 0102 nothing here at all") is None
    assert wspr.parse_all_wspr("too short") is None
    assert wspr.band(50.2935) == "6m" and wspr.band(1000) == "other"
    csvf = tmp / "wspr.csv"
    csvf.write_text(
        "time,band,rx_sign,rx_loc,tx_sign,tx_loc,distance,frequency,power,snr\n"
        "2026-12-14 01:02:00,14,N0CALL,JN18,K1ABC,FN42,5600,14097104,37,-12\n"
        "bad,row\n"
    )
    res = wspr.run(str(csvf), {})
    assert res["bands"]["20m"]["spots"] == 1
    jl = tmp / "wspr.jsonl"
    jl.write_text(
        json.dumps(
            {
                "time": 1765674120,
                "rx_sign": "N0CALL",
                "rx_loc": "JN18",
                "tx_sign": "VK2XYZ",
                "tx_loc": "QF56",
                "frequency": 7040100,
                "power": 30,
                "snr": -20,
            }
        )
        + "\n{broken\n"
    )
    assert wspr.run(str(jl), {})["bands"]["40m"]["farthest"]["km"] > 15000
    lines, _ = wspr.simulate(2, hours=3)
    txt = tmp / "ALL_WSPR.TXT"
    txt.write_text("\n".join(lines))
    assert wspr.run(str(txt), {"rx_loc": "JN18"})["spots"] == len(lines)
    assert wspr.run(str(txt), {})["bands"] == {}  # no receiver locator, no paths


def test_aprs_formats(tmp):
    from sdrdsp.inventions import aprs

    p = aprs.decode("N0X>APRS:!4630.00S/00700.00W-")
    assert p["lat"] == pytest.approx(-46.5) and p["lon"] == pytest.approx(-7.0)
    assert aprs.decode("N0X>APRS:!garbage")["kind"] == "unknown"
    assert aprs.decode("N0X>APRS:")["kind"] == "empty"
    assert aprs.decode("N0X>APRS:T#001,1,2,3")["kind"] == "telemetry"
    assert aprs.decode("N0X>APRS:{whatever")["kind"] == "other"
    wx = aprs.decode("N0X>APRS:_12141200c180s005g010t050h00b10150")
    assert wx["weather"]["humidity"] == 100 and wx["weather"]["temp_c"] == 10.0
    assert aprs.weather("c...s...t...") == {}
    c = aprs.decode("N0X>APRS:!" + aprs.enc_compressed(46.5, 7.0, "/>") + "hello")
    assert c["lat"] == pytest.approx(46.5, abs=1e-4) and c["comment"] == "hello"
    cs = "/" + aprs.enc_compressed(46.5, 7.0)[1:10] + "7P!"
    assert "course" in aprs.decode("N0X>APRS:!" + cs)
    # The Mic-E edge cases live with the parser: tests/test_aprsparse.py.
    log = tmp / "dw.log"
    lines, _ = aprs.simulate()
    log.write_text("\n".join(lines + lines[:1]))
    res = aprs.run(str(log), {"home": "46.5:7.0"})
    first = next(s for s in res["table"] if s["call"] == "N0CALL-9")
    assert first["packets"] == 2 and first["moved_m"] == pytest.approx(0, abs=1)
    assert aprs.run(str(log), {})["temperatures_c"] == {"N0WX": 5.0}


def test_inmarsat_runs(tmp):
    from sdrdsp.inventions import inmarsat

    t, f, truth = inmarsat.simulate_doppler(3)
    csv = tmp / "carrier.csv"
    csv.write_text("\n".join(f"{a},{b}" for a, b in zip(t, f, strict=True)))
    res = inmarsat.run(str(csv), {})
    assert res["los_speed_amplitude_ms"] == pytest.approx(truth["los_speed_amplitude_ms"], abs=0.5)
    jl = tmp / "egc.jsonl"
    jl.write_text("\n".join(json.dumps(r) for r in inmarsat.simulate_egc()))
    egc = inmarsat.run(str(jl), {})
    assert egc["private_dropped"] == 2 and len(egc["egc"]) == 3
    assert egc["egc"][0]["area"].upper().startswith("NAVAREA")
    assert inmarsat.topic("piracy attack reported") == "piracy"
    assert inmarsat.topic("hello") == "other"


def test_coax_light_run_and_errors(tmp):
    from sdrdsp.inventions import coax_light

    p = tmp / "stub.csv"
    p.write_text(coax_light.simulate(2, length_m=2.0, vf=0.83))
    res = coax_light.run(str(p), {"length": 2.0, "vf": 0.83})
    assert res["velocity_factor"] == pytest.approx(0.83, abs=0.01)
    assert "speed_of_light_ms" not in coax_light.run(str(p), {"length": 2.0})
    with pytest.raises(ValueError):
        coax_light.fit(np.array([50e6]), 1.0)


def test_crystal_tempco_run(tmp):
    from sdrdsp.inventions import crystal_tempco

    t, ppm, temp = crystal_tempco.simulate(2, kind="tcxo")
    p = tmp / "warm.csv"
    p.write_text(
        "t,ppm,temp\n" + "\n".join(f"{a},{b},{c}" for a, b, c in zip(t, ppm, temp, strict=True))
    )
    res = crystal_tempco.run(str(p), {})
    assert abs(res["tempco"]["ppm_per_c_at_25"]) < 0.01  # a TCXO barely moves
    assert res["warmup"]["tau_s"] > 0


def test_every_reference_is_in_the_docs():
    text = (ROOT / "docs" / "inventions.md").read_text()
    for name, mod in REG.items():
        refs = mod.META.get("references", [])
        assert refs, f"{name} has no references"
        for _title, url in refs:
            assert url in text, f"{name}: {url} missing from docs/inventions.md"


# ------------------------------------------------------------------ wave 3: radio systems, physics


def test_trunk_id_run_from_a_recording(tmp):
    from sdrdsp.inventions import trunk_id

    iq, rate = trunk_id.simulate("dmr", 4)
    shift = 10e3  # recorded off-centre, then moved back with offset=
    iq = iq * np.exp(2j * np.pi * shift * np.arange(len(iq)) / rate)
    res = trunk_id.run(_sigmf(tmp, "dmr", iq, rate, 460.5e6), {"offset": shift, "bw": 25e3})
    assert res["system"].startswith("DMR")
    assert res["frequency_hz"] == pytest.approx(460.51e6)
    with pytest.raises(ValueError):
        trunk_id.simulate("gsm")


@pytest.mark.parametrize(
    "kind, system",
    [
        ("dmr", "DMR"),
        ("tetra", "TETRA"),
        ("tetrapol", "TETRAPOL"),
        ("analog", "analogue FM with CTCSS 88.5"),
    ],
)
def test_trunk_id_looks_at_the_channel_and_not_at_a_wide_recording(tmp, monkeypatch, kind, system):
    """0.8 s at 2.5 MS/s took 20 s, most of it for what the filter had taken away (#458)."""
    from sdrdsp.inventions import trunk_id

    iq, _ = trunk_id.simulate(kind, 4)
    wide = np.repeat(iq, 25)  # 2.4 MS/s; its images beside the channel are filtered away
    seen = []
    identify = trunk_id.identify
    monkeypatch.setattr(trunk_id, "identify", lambda x, r: seen.append(r) or identify(x, r))
    res = trunk_id.run(_sigmf(tmp, kind, wide, 2.4e6, 460.5e6), {})
    assert res["system"].startswith(system), res
    assert seen == [96e3]
    assert trunk_id.run(_sigmf(tmp, "same", iq, 96e3, 460.5e6), {})["system"] == res["system"]


def test_trunk_stats_erlang_and_inputs(tmp):
    from sdrdsp.inventions import trunk_stats

    assert trunk_stats.erlang_b(2.0, 2) == pytest.approx(0.4)
    assert trunk_stats.erlang_b(0.0, 3) == 0.0
    assert trunk_stats.channels_for(0.01) == 1
    recs = trunk_stats.simulate(5, hours=2)
    simple = [
        {
            "talkgroup": "ops",
            "start": 1_765_670_400 + 60 * k,
            "stop": 1_765_670_430 + 60 * k,
            "source": 7,
        }
        for k in range(30)
    ]
    p = tmp / "calls.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in recs + simple) + "\nnot json\n{}\n")
    res = trunk_stats.run(str(p), {"channels": 2})
    assert res["calls"] == len(recs) + 30
    assert res["voice_channels"] == 2
    assert "ops" in {row["talkgroup"] for row in res["table"]}
    text = json.dumps(res)
    assert '"src"' not in text and "srcList" not in text  # radio IDs only as a count
    assert res["radios_seen"] >= 1
    assert trunk_stats.normalise({"talkgroup": 1}) is None


def test_pmr446_channels_csv_and_audio(tmp):
    from sdrdsp.inventions import pmr446

    assert pmr446.channel_of(446.00625e6) == 1
    assert pmr446.channel_of(446.19375e6) == 16
    assert pmr446.channel_of(446.3e6) is None
    freqs, grid, _users = pmr446.simulate(3, sweeps=200)
    p = tmp / "pmr.csv"
    p.write_text(spectrum_watch.sweep_csv(freqs, grid, float(freqs[1] - freqs[0])))
    rate = 8000
    t = np.arange(2 * rate) / rate
    audio = 0.5 * np.sin(2 * np.pi * 600 * t) + 0.2 * np.sin(2 * np.pi * 67.0 * t)
    w = tmp / "ch.wav"
    with wave.open(str(w), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes((audio * 20000).astype(np.int16).tobytes())
    res = pmr446.run(str(p), {"audio": str(w)})
    assert res["sweeps"] == 200 and len(res["channels"]) == 16
    assert res["ctcss"] == {"tone_hz": 67.0, "code": 1}
    assert 1 not in res["quietest"]
    silent = tmp / "silent.wav"
    with wave.open(str(silent), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes((np.sin(2 * np.pi * 900 * t) * 20000).astype(np.int16).tobytes())
    assert pmr446.run(str(p), {"audio": str(silent)})["ctcss"] is None


def test_sidereal_run_and_short_log(tmp):
    from sdrdsp.inventions import sidereal

    t, pw = sidereal.simulate(2)
    p = tmp / "drift.csv"
    p.write_text("t,power\n" + "\n".join(f"{a:.1f},{b:.6f}" for a, b in zip(t, pw, strict=True)))
    res = sidereal.run(str(p), {})
    assert abs(res["sidereal_day_s"] - sidereal.SIDEREAL) < 6
    assert res["sidereal_day"].startswith("23h 56m")
    assert {pair["kind"] for pair in res["pairs"]} >= {"sky", "sun"}
    one_day = t < t[0] + 86400
    short = sidereal.analyse(t[one_day], pw[one_day])
    assert "sidereal_day_s" not in short  # nothing to pair within a single day


def test_refraction_run_and_needs_home(tmp):
    from sdrdsp.inventions import refraction

    assert refraction.horizon_km(10000, 0, 4 / 3) == pytest.approx(412.2, abs=0.5)
    assert refraction.condition(1.33).startswith("standard")
    assert refraction.condition(5).startswith("ducting")
    ac, home, rx_alt, mast = refraction.simulate(4)
    p = tmp / "snaps.jsonl"
    snaps: dict[int, list] = {}
    for a in ac:
        snaps.setdefault(int(a["now"]) // 60, []).append({k: v for k, v in a.items() if k != "now"})
    p.write_text("\n".join(json.dumps({"now": k * 60, "aircraft": v}) for k, v in snaps.items()))
    res = refraction.run(str(p), {"home": f"{home[0]}:{home[1]}", "alt": rx_alt, "mast": mast})
    assert res["by_hours"]["00-06Z"]["k"] == pytest.approx(2.0, abs=0.2)
    assert res["by_hours"]["12-18Z"]["k"] == pytest.approx(4 / 3, abs=0.15)
    assert refraction.fit_k([], 10)["k"] is None
    with pytest.raises(SystemExit):
        refraction.run(str(p), {})


def test_soak_script(tmp, capsys):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "invent_soak", ROOT / "scripts" / "ci" / "invent_soak.py"
    )
    soak = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(soak)
    summary, out = tmp / "summary.md", tmp / "soak.json"
    assert (
        soak.main(
            ["--seeds", "2", "--only", "pmr446,aprs", "--summary", str(summary), "--json", str(out)]
        )
        == 0
    )
    assert "| pmr446 | 2 | 2 | 100.0%" in summary.read_text()
    assert [r["name"] for r in json.loads(out.read_text())] == ["pmr446", "aprs"]
    assert soak.main(["--only", "nope"]) == 2

    class Flaky:
        @staticmethod
        def demo(seed):
            if seed == 2:
                raise RuntimeError("boom")
            return {"ok": seed != 3}

    r = soak.soak("flaky", Flaky, 4, 1)
    assert r["passed"] == 2 and r["failed_seeds"] == [3] and r["errors"][0]["seed"] == 2
    assert "crash at seed 2" in soak.table([r], 0.97)


def test_soak_on_several_cores_gives_the_same_results(tmp):
    import subprocess
    import sys

    def results(jobs):
        out = tmp / f"soak{jobs}.json"
        cmd = [sys.executable, str(ROOT / "scripts" / "ci" / "invent_soak.py"), "--seeds", "6"]
        cmd += ["--only", "clocks,trunk-id", "--min-rate", "0", "--jobs", jobs, "--json", str(out)]
        subprocess.run(cmd, check=True, capture_output=True, timeout=300)
        rows = json.loads(out.read_text())
        assert all(r.pop("seconds_per_scene") > 0 for r in rows)
        return rows

    assert results("3") == results("1")


# ------------------------------------------------------------ help and hints


def test_every_invention_has_a_guide():
    from sdrdsp.inventions import guide
    from sdrdsp.inventions.live import plan

    for name, mod in REG.items():
        assert name in guide.FREQS and name in guide.GET, name
        g = guide.guide(name, mod)
        assert g["examples"][0] == f"python3 -m sdrdsp invent demo {name}"
        # The demo frequency of a live IQ experiment is the first one listed.
        lv = plan(name)
        if lv.kind == "iq" and lv.freq:
            assert guide.FREQS[name][0][0] == lv.freq, name
        assert guide.describe(name, mod).startswith(mod.META["title"])


def test_cli_hints_and_errors(tmp, capsys):
    from sdrdsp.inventions import guide

    assert cmd_invent(A("show", "meteorz")) == 2
    assert "did you mean meteors" in capsys.readouterr().err
    assert cmd_invent(A("show", "meteors")) == 0
    out = capsys.readouterr().out
    assert "143.049 MHz" in out and "Get input" in out and "tone=1000" in out
    assert cmd_invent(A("run", "meteors")) == 2
    assert "sdrdsp record" in capsys.readouterr().err
    assert cmd_invent(A("run", "meteors", str(tmp / "none.sigmf-meta"))) == 2
    assert "no such file" in capsys.readouterr().err
    p = tmp / "x.txt"
    p.write_text("hello\n")
    assert cmd_invent(A("run", "meteors", str(p))) == 2
    assert "SigMF" in capsys.readouterr().err
    # A run that fails inside says what to do, not a traceback.
    bad = tmp / "bad.jsonl"
    bad.write_text('{"model": 1\n')
    rc = cmd_invent(A("run", "trunk-stats", str(bad)))
    err = capsys.readouterr().err
    assert rc in (0, 1) and "Traceback" not in err
    assert "sdrdsp invent list" in guide.unknown("zzzzzz", REG)


def test_cli_run_verbose_warns_about_the_recording(tmp, capsys):
    import json as _json

    meta = {
        "global": {"core:datatype": "ci16_le", "core:sample_rate": 2000.0, "core:version": "1.0.0"},
        "captures": [{"core:sample_start": 0, "core:frequency": 100e6}],
    }
    (tmp / "w.sigmf-meta").write_text(_json.dumps(meta))
    np.random.default_rng(1).normal(0, 300, 2 * 2000 * 5).astype("<i2").tofile(tmp / "w.sigmf-data")
    a = A("run", "meteors", str(tmp / "w.sigmf-meta"), ["tonee=3"])
    a.verbose = True
    assert cmd_invent(a) == 0
    err = capsys.readouterr().err
    assert "sample rate 2000 S/s is low" in err
    assert "listens at 143.049 MHz" in err
    assert "did you mean tone" in err
    assert "5.0 s of ci16_le" in err and "done in" in err
