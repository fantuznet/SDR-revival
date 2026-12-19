"""sdrdsp gps: ephemeris, satellites, clock error, GNSS-SDR wrapper, CLI (no radio)."""

import json
import math
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import sigmf_io
from sdrdsp.gnss import acquire, clock, ephemeris, plan, receiver, simulate
from sdrdsp.gnss import cli as gcli

FIX = Path(__file__).parent / "fixtures" / "gps"
NAV = FIX / "cttc-2013-04-04.26N"  # written by GNSS-SDR from its public CTTC recording
CTTC = (41.274854, 1.987693, 75.0)
WHEN = datetime(2013, 4, 4, 6, 23, 48, tzinfo=UTC)
# The receiver's own NMEA at that time: PRN -> (elevation, azimuth).
GSV = {1: (64, 103), 11: (43, 136), 17: (39, 299), 20: (76, 333), 32: (57, 47)}


def test_gps_time():
    # 2013-04-04 06:23:48 UTC = GPS week 1734, 16 leap seconds.
    t = ephemeris.gps_seconds(WHEN)
    assert int(t // ephemeris.WEEK_S) == 1734
    assert t % ephemeris.WEEK_S == pytest.approx(4 * 86400 + 6 * 3600 + 23 * 60 + 48 + 16)
    assert ephemeris.utc_of(t) == WHEN
    assert ephemeris.leap_seconds(datetime(2026, 1, 1, tzinfo=UTC)) == 18
    assert ephemeris.leap_seconds(datetime(2001, 1, 1, tzinfo=UTC)) == 13
    assert ephemeris.gps_seconds(WHEN.replace(tzinfo=None)) == t


def test_rinex3_from_gnss_sdr_and_sky_matches_its_nmea():
    ephs = ephemeris.parse_rinex_nav(NAV.read_text())
    assert {e.prn for e in ephs} >= {1, 11, 20, 32}
    e = ephs[0]
    assert 26_000e3 < np.linalg.norm(e.position(e.toe)) < 27_000e3
    assert 2_500 < np.linalg.norm(e.velocity(e.toe)) < 4_500
    sky = {p["prn"]: p for p in ephemeris.predict(ephs, WHEN, *CTTC)}
    for prn, (el, az) in GSV.items():
        if prn in sky:
            assert abs(sky[prn]["elevation"] - el) < 1.5
            assert abs((sky[prn]["azimuth"] - az + 180) % 360 - 180) < 2.5
            assert abs(sky[prn]["doppler_hz"]) < 5000


def test_rinex2_and_skips_other_systems():
    ephs = simulate.constellation(WHEN)[:2]
    v3 = simulate.rinex_nav(ephs)
    # The same records as RINEX 2.11: 2-digit PRN and year, 3-space indent.
    lines = ["     2.11           N: GPS NAV DATA                         RINEX VERSION / TYPE",
             "                                                            END OF HEADER"]  # fmt: skip
    for ln in v3.splitlines()[4:]:
        if ln.startswith("G"):
            prn, y, mo, d, h, mi, s = (
                ln[1:3],
                ln[6:8],
                ln[9:11],
                ln[12:14],
                ln[15:17],
                ln[18:20],
                ln[21:23],
            )
            lines.append(f"{int(prn):2d} {y} {mo} {d} {h} {mi} {float(s):4.1f}" + ln[23:])
        else:
            lines.append("   " + ln[4:])
    back = ephemeris.parse_rinex_nav("\n".join(lines))
    assert [e.prn for e in back] == [1, 2]
    assert back[0].sqrt_a == pytest.approx(ephs[0].sqrt_a)
    assert back[0].toe == pytest.approx(ephs[0].toe)
    # A Galileo record (and a GLONASS one) in a mixed RINEX 3 file is skipped.
    mixed = v3.splitlines()
    gal = ["E05" + mixed[4][3:], *mixed[5:12]]
    glo = ["R07" + mixed[4][3:], *mixed[5:8]]
    back = ephemeris.parse_rinex_nav("\n".join([*mixed[:4], *gal, *glo, *mixed[4:]]))
    assert [e.prn for e in back] == [1, 2]
    with pytest.raises(ValueError):
        ephemeris.parse_rinex_nav("no header here")


def test_load_nav_and_best(tmp_path):
    (tmp_path / "bad.26N").write_text("garbage")
    ephs = ephemeris.load_nav([NAV, tmp_path / "bad.26N", tmp_path / "missing.rnx"])
    assert ephs
    sick = ephs[0].__class__(**{**ephs[0].__dict__, "health": 1, "prn": 99})
    assert 99 not in ephemeris.best([*ephs, sick], ephs[0].toe)


def test_simulated_recording_gives_the_clock_back(tmp_path):
    when = datetime(2026, 12, 16, 15, 10, tzinfo=UTC)
    nav = simulate.constellation(when)
    meta, truth = simulate.recording(tmp_path / "rec", when, clock_ppm=-7.3, seconds=0.6, nav=nav)
    assert len(truth) >= 4
    (tmp_path / "nav.rnx").write_text(simulate.rinex_nav(nav))
    res = gcli.satellites(
        meta, [tmp_path / "nav.rnx"], 46.5, 7.0, 500, ppm_spread=10, fine_seconds=0.4
    )
    assert {s["prn"] for s in res["satellites"] if not s["weak"]} == {t["prn"] for t in truth}
    c = res["clock"]
    assert c["method"] == "ephemeris" and c["satellites"] == len(truth)
    assert c["ppm"] == pytest.approx(-7.3, abs=0.002)
    assert {s["prn"] for s in res["sky"] if s["heard"]} == {t["prn"] for t in truth}
    # Fine Doppler: each satellite to well under a hertz.
    got = {s["prn"]: s["doppler_hz"] for s in res["satellites"]}
    for t in truth:
        assert got[t["prn"]] == pytest.approx(t["doppler_hz"], abs=1.0)
    # No ephemeris: the median gives a rough value.
    rough = gcli.satellites(meta, [], ppm_spread=10, fine_seconds=0.4)
    assert rough["clock"]["method"] == "doppler-median"
    assert abs(rough["clock"]["ppm"] + 7.3) < 2.0
    # Made with a correction: the result is the radio's whole error.
    again = clock.estimate(res["satellites"], None, applied_ppm=1.0)
    assert again["ppm"] == pytest.approx(1.0 + rough["clock"]["residual_ppm"], abs=0.01)


def test_clock_estimate_edges():
    pred = [{"prn": p, "doppler_hz": 100.0 * p, "elevation": 30.0} for p in range(1, 6)]
    found = [{"prn": p, "doppler_hz": 100.0 * p + 1575.42, "weak": False} for p in range(1, 6)]
    found.append({"prn": 6, "doppler_hz": 999.0, "weak": False})  # no ephemeris
    found[0]["doppler_hz"] += 900  # a wrong one: dropped
    c = clock.estimate(found, pred)
    assert c["ppm"] == pytest.approx(-1.0) and c["dropped"] == 1 and c["satellites"] == 4
    assert clock.estimate(found[:1], None)["ppm"] is None
    below = [dict(p, elevation=-20.0) for p in pred]
    assert clock.estimate(found, below)["method"] == "doppler-median"


def test_acquire_needs_enough_iq():
    x = np.zeros(2000, complex)
    with pytest.raises(ValueError):
        acquire.fine(x, 2.5e6, 1, 0.0, 0.0)


def test_plan_table():
    assert set(plan.CAPABLE) == {"airspy", "hackrf", "bladerf", "rtlsdr"}
    h = plan.plan_for("hackrf")
    assert h.out_rate() == 2.5e6 and h.bias == {"bias_tx": "true"}
    assert h.search_hz() > 30_000 > h.search_hz(calibrated=True)
    assert plan.PLANS["bladerf"].bias == {}  # the x115 has no bias tee
    assert plan.plan_for("airspy").as_dict()["out_rate"] == 2.5e6
    with pytest.raises(ValueError):
        plan.plan_for("sdrplay")


def test_gnss_sdr_config():
    c = receiver.config(Path("/x.sigmf-data"), "ci16_le", 2.5e6, Path("/out"), 40_000)
    assert "SignalSource.item_type=ishort" in c and "Ishort_To_Complex" in c
    assert "Resampler.implementation=Pass_Through" in c and "internal_fs_sps=2500000" in c
    assert "Acquisition_1C.doppler_max=40000" in c and f"PVT.output_path={Path('/out')}" in c
    c = receiver.config(Path("/x"), "cf32_le", 10e6, Path("/o"))
    assert "Direct_Resampler" in c and "sample_freq_out=2500000" in c
    assert "SignalSource.item_type=gr_complex" in c
    assert "ibyte" in receiver.config(Path("/x"), "ci8", 4e6, Path("/o"))
    with pytest.raises(receiver.ReceiverError):
        receiver.config(Path("/x"), "cu8", 2.4e6, Path("/o"))
    with pytest.raises(receiver.ReceiverError):
        receiver.config(Path("/x"), "ci16_le", 1e6, Path("/o"))
    assert receiver.internal_rate(8e6) == (8e6 / 3, True)  # 2.0 MS/s is under 2.046
    assert receiver.internal_rate(5e6) == (2.5e6, True)


OUTPUT = """Initializing GNSS-SDR v0.0.19 ... Please wait.
Tracking of GPS L1 C/A signal started on channel 0 for satellite GPS PRN 01 (Block IIF)
Tracking of GPS L1 C/A signal started on channel 1 for satellite GPS PRN 32 (Block IIF)
New GPS NAV message received in channel 4: subframe 5 from satellite GPS PRN 20 (Block IIR) with CN0=45 dB-Hz
\x1b[1m\x1b[32mPosition at 2032-Nov-18 06:24:42.000000 UTC using 5 observations is Lat = 41.274854 [deg], Long = 1.987693 [deg], Height = 75.10 [m]\x1b[0m
Position at 2032-Nov-18 06:24:43.000000 UTC using 5 observations is Lat = 41.274859 [deg], Long = 1.987698 [deg], Height = 69.74 [m]
"""


def test_parse_and_summarise():
    p = receiver.parse_output(OUTPUT)
    assert p["tracked"] == [1, 32] and p["cn0"] == {20: 45}
    assert len(p["fixes"]) == 2
    s = receiver.summarise(p["fixes"])
    assert s["lat"] == pytest.approx(41.2748565) and s["sats"] == 5 and s["spread_m"] < 2
    assert receiver.summarise([]) is None
    many = [dict(p["fixes"][0], lat=41.27 + i * 1e-6) for i in range(20)]
    assert receiver.summarise(many)["fixes"] == 20


def test_nmea_satellites(tmp_path):
    sats = receiver.nmea_satellites(FIX / "cttc-2013-04-04.nmea")
    assert [s["prn"] for s in sats] == [1, 11, 17, 20, 32]
    assert sats[0]["elevation"] == 64 and sats[-1]["azimuth"] == 47
    assert receiver.nmea_satellites(tmp_path / "missing.nmea") == []


def nmea(payload):
    checksum = 0
    for c in payload.encode("ascii"):
        checksum ^= c
    return f"${payload}*{checksum:02X}\r\n"


def test_nmea_rejects_invalid_sentences_and_keeps_last_complete_sky(tmp_path, monkeypatch):
    path = tmp_path / "test.nmea"
    good = "GNGGA,140102.20,3445.000,S,05830.000,W,1,05,1.3,12.7,M,-5.0,M,,"
    bad = [
        good.replace(",S,", ",NORTH,"),
        good.replace("3445", "9060"),
        good.replace("05830", "18001"),
        good.replace("3445", "3460"),
        good.replace("140102", "250000"),
        good.replace(",1,05", ",0,05"),
        good.replace(",1,05", ",6,05"),
        good.replace(",1,05", ",1,03"),
        good.replace("12.7", "NaN"),
        good.replace("1.3", "inf"),
        good.replace("-5.0,M", "-5.0,F"),
    ]
    first = nmea("GPGSV,2,1,05,01,64,103,52,11,43,136,49,17,39,299,49,20,76,333,48")
    path.write_bytes(
        (
            nmea(good)
            + nmea(good).replace("3445", "3446")  # bad checksum
            + "".join(nmea(line) for line in bad)
            + nmea("GPGSV,1,1,01,23,40,120,41")
            + first
            + nmea("GNGSV,2,2,05,32,57,047,48")  # different talker
            + first
            + nmea("GPGSV,2,2,05,32,57,047,48").replace("48*", "46*")
        ).encode("ascii")
    )
    fixes, satellites = receiver.read_nmea(path)
    assert len(fixes) == 1
    assert fixes[0]["lat"] == -34.75 and fixes[0]["lon"] == -58.5
    assert fixes[0]["alt"] == pytest.approx(7.7)
    assert [s["prn"] for s in satellites] == [23]
    monkeypatch.setattr(receiver, "NMEA_MAX_BYTES", path.stat().st_size - 1)
    assert receiver.read_nmea(path) == ([], [])


def test_gnss_invalid_positions_ignored_and_antimeridian_spread():
    good = receiver.parse_output(OUTPUT)["fixes"]
    assert receiver.parse_output(OUTPUT.replace("41.27", "91.27"))["fixes"] == []
    assert receiver.parse_output(OUTPUT.replace("41.27", ".."))["fixes"] == []
    assert receiver.parse_output(OUTPUT.replace("5 observations", "2 observations"))["fixes"] == []
    summary = receiver.summarise([dict(good[0], lon=x) for x in (179.999999, -179.999999)])
    assert abs(summary["lon"]) == 180 and summary["spread_m"] < 1


def test_nmea_bounded_tail_and_input_lines(tmp_path, monkeypatch):
    path = tmp_path / "test.nmea"
    sentence = "GPGGA,110000.0,4100.0,N,00230.0,E,1,07,0.9,22.3,M,19.4,M,,"
    lines = [nmea(sentence.replace("110000", f"1100{i:02d}")) for i in range(5)]
    lines.append(nmea(sentence + "x" * receiver.NMEA_MAX_LINE))
    path.write_bytes("".join(lines).encode("ascii"))
    monkeypatch.setattr(receiver, "NMEA_MAX_FIXES", 2)
    fixes, _ = receiver.read_nmea(path)
    assert [f["when"] for f in fixes] == ["110003.0", "110004.0"]


FAKE_GNSS_SDR = r"""#!{py}
import sys, pathlib
conf = [a for a in sys.argv if a.startswith("--config_file=")][0].split("=", 1)[1]
lines = dict(l.split("=", 1) for l in open(conf).read().splitlines() if "=" in l and not l.startswith(";"))
out = pathlib.Path(lines["PVT.output_path"])
if "{mode}" == "nofix":
    print("Tracking of GPS L1 C/A signal started on channel 0 for satellite GPS PRN 07 (Block IIR-M)")
    sys.exit(0)
(out / lines["PVT.nmea_dump_filename"]).write_text(open("{nmea}").read())
(out / "GSDR1.26N").write_text(open("{nav}").read())
if "{mode}" == "nmea":
    sys.exit(0)
if "{mode}" == "failed":
    sys.exit(5)
for i in range(12):
    print(f"Position at 2026-Dec-16 15:00:{{i:02d}}.000000 UTC using 6 observations is "
          f"Lat = 46.50000{{i % 3}} [deg], Long = 7.000000 [deg], Height = 480.0 [m]")
"""


def fake_binary(tmp_path, mode="fix"):
    b = tmp_path / f"gnss-sdr-{mode}"
    b.write_text(
        FAKE_GNSS_SDR.format(
            py=sys.executable, mode=mode, nmea=FIX / "cttc-2013-04-04.nmea", nav=NAV
        )
    )
    b.chmod(b.stat().st_mode | stat.S_IEXEC)
    return str(b)


def l1_recording(tmp_path, seconds=0.05, freq=1575.42e6, name="r"):
    x = np.zeros(int(2.5e6 * seconds), np.complex64)
    return sigmf_io.write_samples(tmp_path / name, x, 2.5e6, freq, datatype="ci16_le")


@pytest.mark.skipif(sys.platform == "win32", reason="stand-in gnss-sdr is a POSIX script")
def test_fix_with_a_stand_in_gnss_sdr(tmp_path):
    meta = l1_recording(tmp_path)
    res = receiver.fix(meta, tmp_path / "w", binary=fake_binary(tmp_path))
    assert res["ok"] and res["position"]["lat"] == pytest.approx(46.500001, abs=2e-6)
    assert res["position"]["fixes"] == 12 and len(res["satellites"]) == 5
    assert res["position"]["source"] == "console"
    assert res["nav_files"] and (tmp_path / "w" / "gnss-sdr.conf").exists()
    res = receiver.fix(meta, tmp_path / "w2", binary=fake_binary(tmp_path, "nofix"))
    assert not res["ok"] and "40 s" in res["why"]  # 0.05 s of signal
    with pytest.raises(receiver.ReceiverError, match="centred"):
        receiver.fix(l1_recording(tmp_path, freq=1.2e9, name="off"), tmp_path / "w3", binary="x")


@pytest.mark.skipif(sys.platform == "win32", reason="stand-in gnss-sdr is a POSIX script")
def test_fix_from_checksummed_nmea_only_and_no_stale_reuse(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    meta = l1_recording(tmp_path)
    result = receiver.fix(meta, "relative", binary=fake_binary(tmp_path, "nmea"))
    assert result["ok"]
    pos = result["position"]
    assert pos["source"] == "nmea-gga"
    assert pos["lat"] == pytest.approx(41.27474, abs=1e-5)
    assert pos["lon"] == pytest.approx(1.98749, abs=1e-5)
    assert pos["sats"] == 5 and pos["hdop"] == 4.4
    assert pos["fixes"] == 3 and len(result["satellites"]) == 5
    nofix = receiver.fix(meta, "relative", binary=fake_binary(tmp_path, "nofix"))
    assert not nofix["ok"] and not nofix["satellites"]
    failed = receiver.fix(meta, "relative", binary=fake_binary(tmp_path, "failed"))
    assert not failed["ok"] and "status 5" in failed["why"]


@pytest.mark.skipif(sys.platform == "win32", reason="stand-in gnss-sdr is a POSIX script")
def test_fix_reasons(tmp_path, monkeypatch):
    monkeypatch.setattr(receiver, "find_gnss_sdr", lambda: None)
    with pytest.raises(receiver.ReceiverError, match="not installed"):
        receiver.fix(l1_recording(tmp_path), tmp_path / "w")
    monkeypatch.setattr(receiver, "FIRST_FIX_S", 0.0)
    res = receiver.fix(
        l1_recording(tmp_path), tmp_path / "w", binary=fake_binary(tmp_path, "nofix")
    )
    assert "only 1 satellites" in res["why"]


def run_cli(args, capsys):
    from sdrdsp.__main__ import main

    try:
        main(args)
        code = 0
    except SystemExit as exc:
        code = exc.code
    out = capsys.readouterr().out.strip().splitlines()
    return code, json.loads(out[-1]) if out else None


def test_cli_radios_simulate_snap_wrap(tmp_path, capsys):
    code, doc = run_cli(["gps", "radios"], capsys)
    assert code == 0 and doc["radios"]["hackrf"]["bias"] == {"bias_tx": "true"}
    code, doc = run_cli(["gps", "simulate", str(tmp_path / "sim"), "--clock-ppm", "2", "--seconds", "0.4",
                         "--time", "2026-12-16T15:00:00Z"], capsys)  # fmt: skip
    assert code == 0 and Path(doc["nav"]).exists()
    code, doc = run_cli(["gps", "satellites", doc["path"], "--nav", doc["nav"], "--lat", "46.5",
                         "--lon", "7.0", "--ppm-spread", "3", "--fine-seconds", "0.25"], capsys)  # fmt: skip
    assert code == 0 and doc["clock"]["ppm"] == pytest.approx(2.0, abs=0.005)
    code, doc = run_cli(["gps", "snap", "hackrf", "--out", str(tmp_path / "snap"), "--simulate", "--ppm", "1.5",
                         "--fix-seconds", "60", "--seconds", "0.4"], capsys)  # fmt: skip
    assert code == 0 and doc["simulated"] and doc["recording"] is None
    assert doc["snapshot"]["clock"]["ppm"] == pytest.approx(3.1, abs=0.01)
    assert doc["fix"]["ok"] and doc["fix"]["simulated"]
    assert list((tmp_path / "snap").iterdir()) == []  # run folder (made-up ephemeris too) gone
    code, doc = run_cli(["gps", "snap", "rtlsdr", "--out", str(tmp_path / "keep"), "--simulate",
                         "--seconds", "0.3", "--keep-iq"], capsys)  # fmt: skip
    kept = Path(doc["recording"])
    assert kept.parent == tmp_path / "keep" and kept.exists()
    assert sorted(p.suffix for p in kept.parent.iterdir()) == [".sigmf-data", ".sigmf-meta"]
    raw = tmp_path / "cap.dat"
    (np.zeros(2000, "<i2")).tofile(raw)
    code, doc = run_cli(
        ["gps", "wrap", str(raw), "--rate", "4M", "--time", "2013-04-04T06:23:07Z"], capsys
    )
    meta = sigmf_io.read_meta(doc["path"])
    assert meta["sample_rate"] == 4e6 and meta["frequency"] == 1575.42e6
    assert gcli.recording_time(meta) == datetime(2013, 4, 4, 6, 23, 7, tzinfo=UTC)


def test_cli_errors_are_json(tmp_path, capsys):
    meta = l1_recording(tmp_path, freq=100e6)
    code, doc = run_cli(["gps", "satellites", str(meta)], capsys)
    assert code != 0
    code, doc = run_cli(["gps", "fix", str(meta), "--workdir", str(tmp_path / "w")], capsys)
    assert code == 2 and "centred" in doc["error"]


def test_record_builds_the_sdrdsp_command(tmp_path, monkeypatch):
    seen = {}

    class Done:
        returncode = 0
        stderr = ""
        stdout = json.dumps({"event": "recording", "path": str(tmp_path / "x.sigmf-data")}) + "\n"

    def fake_run(argv, **kw):
        seen["argv"] = argv
        return Done()

    monkeypatch.setattr(gcli.procio, "run_bounded", fake_run)
    meta = gcli.record("hackrf:serial=1", tmp_path, 1.0, ppm=2.5, meta=["station=gps@h"])
    assert meta == tmp_path / "x.sigmf-meta"
    a = seen["argv"]
    assert a[3:6] == ["record", "hackrf:serial=1", "1575420000"]
    assert a[a.index("--channel") + 1] == "2500000" and a[a.index("--ppm") + 1] == "2.5"
    assert "bias_tx=true" in a and "station=gps@h" in a
    gcli.record("bladerf", tmp_path, 1.0, bias_tee=False)
    assert "--setting" not in seen["argv"]
    gcli.record("rtlsdr:serial=r1", tmp_path, 1.0)
    assert "--setting" not in seen["argv"] and "bias_tee=false" in seen["argv"]
    gcli.record("rtlsdr:serial=r1", tmp_path, 1.0, settings=["biastee=true"])
    assert seen["argv"].count("biastee=true") == 1 and "bias_tee=true" in seen["argv"]
    gcli.record("rtlsdr:serial=r1", tmp_path, 1.0, bias_tee=False, settings=["biastee=false"])
    assert "biastee=false" in seen["argv"] and "bias_tee=false" in seen["argv"]
    for radio, allow, settings in [
        ("rtlsdr", True, ["biastee=true"]),
        ("rtlsdr:serial=r1", False, ["biastee=true"]),
        ("rtlsdr:serial=r1", True, ["biastee=true", "biastee=false"]),
        ("bladerf", True, ["biastee_rx=true"]),
    ]:
        with pytest.raises(ValueError):
            gcli.record(radio, tmp_path, 1.0, bias_tee=allow, settings=settings)
    Done.returncode = 1
    with pytest.raises(RuntimeError, match="record failed"):
        gcli.record("airspy", tmp_path, 1.0)


def test_snapshot_centres_search_without_applying_driver_ppm(tmp_path, monkeypatch, capsys):
    """A driver that ignores or rounds corrections must not bias the saved clock."""
    from types import SimpleNamespace

    when = datetime(2026, 12, 16, 15, 10, tzinfo=UTC)
    nav = simulate.constellation(when)
    nav_file = tmp_path / "sky.rnx"
    nav_file.write_text(simulate.rinex_nav(nav))
    hint, true_ppm = -12.1, -12.3
    spans = []

    def record(argv, **kwargs):
        assert "--ppm" not in argv  # Neither corrected nor rounded by the radio.
        fields = dict(a.split("=", 1) for i, a in enumerate(argv) if argv[i - 1] == "--meta")
        assert float(fields["gps_ppm_hint"]) == hint
        path = Path(argv[argv.index("--out") + 1]) / "test"
        meta, _ = simulate.recording(path, when, clock_ppm=true_ppm, seconds=0.4, nav=nav)
        doc = json.loads(meta.read_text())
        doc["global"].update(sigmf_io.namespaced({**fields, "driver": "hackrf", "ppm": 0.0}))
        meta.write_text(json.dumps(doc))
        event = {"event": "recording", "path": str(meta)}
        return SimpleNamespace(returncode=0, stdout=json.dumps(event), stderr="")

    def fix(meta, work, width, timeout=None):
        spans.append(width)
        return {"ok": True}

    monkeypatch.setattr(gcli.procio, "run_bounded", record)
    monkeypatch.setattr(receiver, "fix", fix)
    code, doc = run_cli(
        [
            "gps", "snap", "hackrf", "--out", str(tmp_path), "--ppm", str(hint), "--keep-iq",
            "--nav", str(nav_file), "--lat", "46.5", "--lon", "7.0", "--alt", "500",
            "--fix-seconds", "60",
        ],
        capsys,
    )  # fmt: skip
    assert code == 0 and doc["fix"]["ok"]
    snap = doc["snapshot"]
    assert snap["clock"]["method"] == "ephemeris"
    assert snap["clock"]["ppm"] == pytest.approx(true_ppm, abs=0.005)
    assert snap["clock"]["applied_ppm"] == 0
    assert snap["search_centre_hz"] == round(-hint * plan.L1 / 1e6)
    assert snap["search_hz"] == round(plan.PLANS["hackrf"].search_hz(calibrated=True))
    replay = gcli.satellites(doc["recording"], [nav_file], 46.5, 7.0, 500)
    assert replay["clock"] == snap["clock"]
    assert run_cli(["gps", "fix", doc["recording"]], capsys)[0] == 0
    assert len(spans) == 2
    for span in spans:
        assert span == pytest.approx(snap["search_hz"] + abs(snap["search_centre_hz"]), abs=1)


def test_snapshot_refuses_invalid_search_hint_before_capture(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(gcli, "record", lambda *a, **kw: pytest.fail("unexpected radio access"))
    for hint in ("nan", "201"):
        code, doc = run_cli(
            ["gps", "snap", "hackrf", "--out", str(tmp_path), "--ppm", hint], capsys
        )
        assert code == 2 and "clock estimate" in doc["error"]


def test_simulated_fix_needs_four():
    assert not gcli.simulated_fix({"sky": []}, 46.5, 7.0, 0, 60)["ok"]
    sky = [{"prn": p, "elevation": 30.0, "azimuth": 0.0, "heard": True} for p in range(5)]
    f = gcli.simulated_fix({"sky": sky}, 46.5, 7.0, 0, 60)
    assert f["ok"] and math.isclose(f["position"]["lat"], 46.5, abs_tol=0.001)
