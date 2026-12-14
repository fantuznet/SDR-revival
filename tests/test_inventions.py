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
    for bad in ("J", "JN1", "ZZ99"):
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
    assert aprs._mic_e("SHORT", "`abc") is None
    assert aprs._mic_e("AB!DEF", "`" + "x" * 8) is None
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
