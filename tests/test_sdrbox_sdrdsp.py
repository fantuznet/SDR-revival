"""End to end: sdrbox supervises an sdrdsp receiver fed from a recorded signal.

A synthetic SigMF recording holds an NBFM carrier keyed in Morse. A station
`run: sdrdsp` with `source: file:...` makes sdrbox start the real
`python3 -m sdrdsp rx ... --events`, whose JSON lines the supervisor turns
into decoded messages: the Morse text (or the key-down events) must show up
in manager.feed. Needs GNU Radio; skipped cleanly without it.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

gr = pytest.importorskip("gnuradio.gr")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "sdrbox" / "src"))

from sdrbox.commands import Settings
from sdrbox.inventory import SimulatedBackend
from sdrbox.manager import Manager

from sdrbox import config as cfg
from sdrdsp import morse
from sdrdsp.testsignal import write_test_recording

TEXT = "CQ DE HB9GUS"
WPM = 20
EVENTS = ["--out", "null", "--events", "morse"]


def wait_for(cond, timeout=60.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def recording(tmp):
    return write_test_recording(
        tmp / "cw",
        "nbfm",
        seconds=1.0,
        rate=2.4e6,
        center=145.0e6,
        offset=250e3,
        morse=TEXT,
        wpm=WPM,
    )


def manager_for(station: dict, data_dir: Path) -> Manager:
    conf = cfg.parse(
        {
            "devices": {"nesdr": {"match": {"driver": "rtlsdr", "serial": "00000002"}}},
            "stations": {"cw": {"device": "nesdr", "run": "sdrdsp", **station}},
        }
    )
    settings = Settings(data_dir=data_dir, sdrdsp_dir=ROOT, sdrdsp_python=sys.executable)
    backend = SimulatedBackend([{"driver": "rtlsdr", "serial": "00000002"}])
    return Manager(conf, backend, settings)


def test_cli_prints_morse_event(tmp, recording):
    out = subprocess.run(
        [sys.executable, "-m", "sdrdsp", "rx", f"file:{recording}", "145.25M", "nbfm", *EVENTS],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    events = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
    assert events == [
        {
            "event": "morse",
            "freq": 145250000,
            "text": TEXT,
            "wpm": pytest.approx(WPM, rel=0.1),
            "t": pytest.approx(0.3, abs=0.02),
            "duration_s": pytest.approx(morse.duration(TEXT, WPM), abs=0.05),
            "peak_db": pytest.approx(-10.5, abs=1.5),
        }
    ]


def test_sdrbox_station_decodes_morse_from_recording(tmp, recording):
    mgr = manager_for(
        {"command": "rx", "freq": "145.25M", "mode": "nbfm", "events": "morse"}
        | {"source": f"file:{recording}"},
        tmp,
    )
    try:
        job = mgr.start_station("cw")
        assert job.argv[3:6] == ["-m", "sdrdsp", "rx"]
        assert wait_for(lambda: any(m["data"].get("event") == "morse" for m in mgr.feed))
        msg = next(m for m in mgr.feed if m["data"].get("event") == "morse")
        assert msg["station"] == "cw"
        assert msg["data"]["text"] == TEXT
        # A replay ends by itself and is not restarted.
        assert wait_for(lambda: job.state == "finished"), list(job.log)
        assert job.restarts == 0
    finally:
        mgr.shutdown()


def test_sdrbox_station_reports_signal_events(tmp, recording):
    # A relative source path is taken from the data directory.
    mgr = manager_for(
        {"command": "rx", "freq": "145.25M", "mode": "nbfm", "squelch": -40}
        | {"source": "file:" + Path(recording).name},
        Path(recording).parent,
    )
    try:
        job = mgr.start_station("cw")
        assert wait_for(lambda: job.state in ("finished", "failed")), list(job.log)
        assert job.state == "finished", list(job.log)
        events = [m["data"] for m in mgr.feed]
        opens = [e for e in events if e["state"] == "open"]
        closes = [e for e in events if e["state"] == "close"]
        marks = sum(1 for on, _ in morse.units(TEXT) if on)
        assert len(opens) == len(closes) == marks
        assert all(e["event"] == "signal" and e["freq"] == 145250000 for e in events)
        dot = 1.2 / WPM
        durations = sorted(e["duration_s"] for e in closes)
        assert durations[0] == pytest.approx(dot, abs=0.02)
        assert durations[-1] == pytest.approx(3 * dot, abs=0.02)
    finally:
        mgr.shutdown()


def test_wrong_channel_gives_no_events(tmp, recording):
    mgr = manager_for(
        {"command": "rx", "freq": "144.75M", "mode": "nbfm", "squelch": -40}
        | {"source": f"file:{recording}"},
        tmp,
    )
    try:
        job = mgr.start_station("cw")
        assert wait_for(lambda: job.state in ("finished", "failed"))
        assert job.state == "finished", list(job.log)
        assert list(mgr.feed) == []
    finally:
        mgr.shutdown()


def test_record_job_writes_sigmf_and_reports_it(tmp, recording):
    mgr = manager_for(
        {"command": "record", "freq": "145.25M", "channel": "48k", "format": "cf32_le"}
        | {"source": f"file:{recording}"},
        tmp / "data",
    )
    try:
        job = mgr.start_station("cw")
        assert wait_for(lambda: job.state in ("finished", "failed")), list(job.log)
        assert job.state == "finished", list(job.log)
        done = [m["data"] for m in mgr.feed if m["data"].get("state") == "done"]
        assert len(done) == 1 and done[0]["event"] == "recording"
        path = Path(done[0]["path"])
        assert path.parent == tmp / "data" / "recordings" / "cw"
        assert path.with_suffix(".sigmf-meta").exists()
        assert done[0]["rate"] == 48000
        assert done[0]["seconds"] > 3
    finally:
        mgr.shutdown()


@pytest.fixture(scope="module")
def aprs_meta(tmp_path_factory):
    base = tmp_path_factory.mktemp("aprs-station") / "aprs"
    write_test_recording(base, "nbfm", rate=1.2e6, center=144.6e6, offset=200e3, snr_db=25, aprs=8)
    return f"{base}.sigmf-meta"


@pytest.mark.parametrize(
    ("decoder", "tool", "extra", "needle"),
    [
        ("direwolf", "direwolf", {}, "N0CALL-9>APRS"),
        ("multimon", "multimon-ng", {"modes": ["AFSK1200"]}, "sdrbox perf test packet"),
    ],
)
@pytest.mark.parametrize("driver", ["airspy", "hackrf"])
def test_fm_decoder_station_on_a_non_rtl_radio_decodes(
    aprs_meta, decoder, tool, extra, needle, driver
):
    """The exact command sdrbox runs for an APRS / pager station on an Airspy or
    HackRF (sdrdsp rx nbfm -> fd 3 -> the decoder), fed from a recording."""
    import shutil

    from sdrbox.inventory import Device

    from sdrbox import commands

    if not shutil.which(tool):
        pytest.skip(f"{tool} not installed")
    if tool == "direwolf" and sys.platform == "win32":
        pytest.skip("Dire Wolf on Windows needs a sound card; CI runners have none")
    conf = cfg.parse(
        {
            "devices": {"r": {"match": {"driver": driver}}},
            "stations": {
                "aprs": {
                    "device": "r",
                    "run": "decoder",
                    "decoder": decoder,
                    "freq": "144.8M",
                    "source": f"file:{aprs_meta}",
                    **extra,
                }
            },
        }
    )
    s = Settings(scripts_dir=ROOT / "scripts", sdrdsp_dir=ROOT, sdrdsp_python=sys.executable)
    argv = commands.build(conf.stations["aprs"], Device(driver, "a7"), conf.devices["r"], s)
    assert argv[0] == "sh" and "rtl_fm" not in argv[2]
    p = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=300)
    if decoder == "multimon":
        assert p.stdout.count(needle) == 8, p.stderr[-2000:]
    else:
        got = {line.split(":>")[-1] for line in p.stdout.splitlines() if needle in line}
        assert len(got) == 8, p.stdout[-2000:] + p.stderr[-2000:]


def test_direwolf_hears_a_normal_packet_at_a_normal_level(tmp):
    """sdrdsp's own APRS signal (dry run, no radio) through the station's command.

    At full volume Dire Wolf read 172 here, called every packet too loud and
    printed that between the level and the packet (#313). Around 50 is ideal."""
    import re
    import shutil

    from sdrbox.inventory import Device

    from sdrbox import commands

    if not shutil.which("direwolf") or sys.platform == "win32":
        pytest.skip("needs Dire Wolf reading standard input")
    subprocess.run(
        [sys.executable, "-m", "sdrdsp", "tx-test", "hackrf", "144.8M", "aprs", "--callsign",
         "HB9XYZ-7", "--aprs-text", ">level", "--packets", "3", "--dry-run", tmp / "aprs"],
        cwd=ROOT, check=True, capture_output=True, timeout=120,
    )  # fmt: skip
    station = {"device": "r", "run": "decoder", "decoder": "direwolf", "freq": "144.8M",
               "source": f"file:{tmp}/aprs.sigmf-meta"}  # fmt: skip
    conf = cfg.parse(
        {"devices": {"r": {"match": {"driver": "hackrf"}}}, "stations": {"aprs": station}}
    )
    s = Settings(scripts_dir=ROOT / "scripts", sdrdsp_dir=ROOT, sdrdsp_python=sys.executable)
    argv = commands.build(conf.stations["aprs"], Device("hackrf", "a7"), conf.devices["r"], s)
    p = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=120)
    levels = [int(x) for x in re.findall(r"audio level = ([0-9]+)", p.stdout)]
    assert len(levels) == 3, p.stdout[-2000:] + p.stderr[-2000:]
    assert all(25 <= level <= 80 for level in levels), levels
    assert "too high" not in p.stdout


def _station_command(driver, extra, options=None):
    from sdrbox.inventory import Device

    from sdrbox import commands

    conf = cfg.parse(
        {
            "devices": {"r": {"match": {"driver": driver}, "options": options or {}}},
            "stations": {"s": {"device": "r", "run": "decoder", "autostart": False, **extra}},
        }
    )
    s = Settings(scripts_dir=ROOT / "scripts", sdrdsp_dir=ROOT, sdrdsp_python=sys.executable)
    return commands.build(conf.stations["s"], Device(driver, "a7"), conf.devices["r"], s)


def test_ais_station_through_sdrdsp_iq_decodes(tmp_path):
    """A bladeRF (or a radio on an edge node) has no AIS-catcher driver: the
    exact command sdrbox runs slices 162 MHz out with sdrdsp iq and pipes it
    to AIS-catcher. Fed from a recording here."""
    import shutil

    from sdrdsp import aisgen

    if not shutil.which("AIS-catcher"):
        pytest.skip("AIS-catcher not installed (scripts/10-ais-acars.sh)")
    meta = aisgen.write_recording(tmp_path / "ais", 6, rate=1.2e6)
    extra = {"decoder": "ais-catcher", "freq": "162M", "map_port": 0, "source": f"file:{meta}"}
    argv = _station_command("bladerf", extra)
    assert argv[0] == "sh" and "sdrdsp iq" in argv[2]
    p = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=300)
    mmsi = sorted(json.loads(x)["mmsi"] for x in p.stdout.splitlines() if '"mmsi"' in x)
    assert mmsi == [aisgen.TEST_MMSI + i for i in range(6)], p.stdout[-2000:] + p.stderr[-2000:]


@pytest.mark.parametrize(
    ("driver", "rate", "datatype"),
    [("airspy", 2.5e6, "ci16_le"), ("hackrf", 2e6, "ci8"), ("bladerf", 2e6, "ci16_le")],
)
def test_sensor_station_reads_a_weak_sensor(tmp_path, driver, rate, datatype):
    """The station's own command on a sensor 14 dB above the noise in 250 kHz.
    rtl_433 alone, reading all 2 to 2.5 MHz of the same recording, misses it."""
    import shutil

    import numpy as np
    from conftest import sensor_iq

    from sdrdsp.sigmf_io import write_samples

    if not shutil.which("rtl_433"):
        pytest.skip("rtl_433 not installed")
    noise = 0.02
    level = noise * np.sqrt(2 * 250e3 / rate) * 10 ** (14 / 20)
    iq = sensor_iq(rate, level, noise)
    if driver != "airspy":  # tuned beside the sensor, with the radio's constant in the middle
        iq = iq * np.exp(2j * np.pi * -250e3 / rate * np.arange(iq.size)) + 0.05
    centre = 433.92e6 + (0 if driver == "airspy" else 250e3)
    meta = write_samples(tmp_path / driver, iq, rate, centre, datatype=datatype)
    extra = {"decoder": "rtl_433", "freq": "433.92M", "source": f"file:{meta}"}
    argv = _station_command(driver, extra)
    p = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=120)
    heard = [json.loads(line) for line in p.stdout.splitlines() if line.startswith("{")]
    assert [(m["id"], m["temperature_C"], m["humidity"]) for m in heard] == [(0x5A, 21.5, 48)], (
        p.stdout[-1000:] + p.stderr[-1000:]
    )


def test_a_tyre_sensor_of_the_real_rtl_433_is_one_for_every_panel():
    """rtl_433 names a tyre sensor after the maker or the car; only its type says TPMS.

    The bits are made up in the layout of a Schrader sensor: 230 kPa, 21 degrees C."""
    import shutil

    from sdrbox import sensors, tracks
    from sdrdsp.gadgets import bestiary
    from sdrdsp.inventions import ism_census

    if not shutil.which("rtl_433"):
        pytest.skip("rtl_433 not installed")
    p = subprocess.run(
        ["rtl_433", "-y", "{68}7f7012345675c47dc", "-F", "json"],
        capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    heard = [json.loads(line) for line in p.stdout.splitlines() if line.startswith("{")]
    tyre = next(m for m in heard if m["model"] == "Schrader")
    assert sensors.readings(tyre) == {"pressure": 2300.0, "temp": 21.0}
    for data in (tyre, tyre | {"model": "Kia"}, tyre | {"model": "TRW"}):  # other real names
        assert sensors.is_tpms(data) and tracks.is_tpms("ism", data["model"], data)
        assert bestiary.species_class(data["model"], data) == "tyre"
        assert ism_census.category(data) == "tpms"
    key = {"model": "Ford-CarRemote", "id": 1}  # a car's key, also a name of rtl_433
    assert not sensors.is_tpms(key) and ism_census.category(key) == "doorbell-remote"
    assert bestiary.species_class(key["model"], key) == "doorbell"


CHIRP_READS = """
import builtins, importlib, json, sys
builtins._ = str  # its translations
from chirp import chirp_common, directory, import_logic
from chirp.drivers import generic_csv
importlib.import_module("chirp.drivers.uv5r")
file = generic_csv.CSVRadio(sys.argv[1])
radio = directory.DRV_TO_RADIO["Baofeng_UV-5R"](None)
radio.get_memory = lambda number: chirp_common.Memory(number, True)
out = {"errors": file.errors, "file": [], "radio": []}
for m in file.memories:
    if m.empty:
        continue
    assert not file.validate_memory(m), m
    out["file"].append([m.number, m.name, m.freq, m.duplex, m.offset, m.tmode, m.rtone, m.dtcs,
                        m.dtcs_polarity, m.cross_mode, m.mode, m.comment])
    if m.mode == "FM":
        n = import_logic.import_mem(radio, file.get_features(), m)
        out["radio"].append([n.number, n.freq, n.duplex, n.offset, n.tmode, n.rtone, n.dtcs])
print(json.dumps(out))
"""


def test_the_scan_list_opens_in_chirp(tmp_path):
    """The real CHIRP's own reader, and its import into a UV-5R, as far as that goes without one.

    CI unpacks the distribution's package to /opt/chirp; it is not part of the box."""
    from sdrbox import hamlocal

    chirp = Path("/opt/chirp/usr/lib/python3/dist-packages")
    if not chirp.is_dir():
        pytest.skip("needs CHIRP unpacked in /opt/chirp")
    site = dict(name="HB9ABC", freq=145_625_000, mode="FM/DMR", km=12.3, bearing=90.0)
    rows = [
        dict(site, shift=-600_000, tone="88.5", cc=1),
        dict(site, name='=Zürich, "Üetli"', freq=438_662_500, shift=-7_600_000, tone="D023I"),
        dict(site, tone="1750"),  # no input: it must not transmit
        *(dict(site, shift=600_000, mode=mode) for mode in ("D-STAR", "C4FM", "P25", "DMR", "NFM")),
        dict(site, shift=600_000, mode="TETRA"),
        *(dict(site, shift=600_000, tone=tone) for tone in hamlocal.CHIRP_TONES.split()),
        *(dict(site, shift=600_000, tone=f"D{code}N") for code in hamlocal.CHIRP_DCS.split()),
    ]
    listed = tmp_path / "repeaters-chirp.csv"
    listed.write_text(hamlocal.chirp_csv(rows), encoding="utf-8", newline="")
    p = subprocess.run(
        [sys.executable, "-c", CHIRP_READS, listed], cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(chirp)}, capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    assert p.returncode == 0, p.stderr[-2000:]
    got = json.loads(p.stdout)
    assert not got["errors"] and len(got["file"]) == len(rows) - 1  # all but TETRA
    a, b, c, *digital = got["file"][:8]
    assert a[:7] == [1, "HB9ABC", 145_625_000, "-", 600_000, "Tone", 88.5]
    assert b[1:10] == [
        "'=Zürich, \"Üetli\"", 438_662_500, "-", 7_600_000, "Cross", 88.5, 23, "RN", "DTCS->",
    ]  # fmt: skip
    assert c[3:6] == ["off", 0, ""] and "input not listed" in c[11] and "access 1750" in c[11]
    assert [m[10] for m in digital] == ["DV", "DN", "P25", "DMR", "NFM"]
    assert got["radio"][:3] == [
        [1, 145_625_000, "-", 600_000, "Tone", 88.5, 23],
        [2, 438_662_500, "-", 7_600_000, "Cross", 88.5, 23],
        [3, 145_625_000, "off", 0, "", 88.5, 23],
    ]
    tones = [str(m[5]) for m in got["radio"][3:] if m[4] == "Tone"]
    codes = [f"{m[6]:03}" for m in got["radio"][3:] if m[4] == "Cross"]
    assert (tones, codes) == (hamlocal.CHIRP_TONES.split(), hamlocal.CHIRP_DCS.split())


def test_acars_station_through_sdrdsp_iq_runs(tmp_path):
    """acarsdec reads the sdrdsp slice on stdin and ends cleanly with it."""
    import shutil

    from sdrdsp.sigmf_io import write_samples

    if not shutil.which("acarsdec"):
        pytest.skip("acarsdec not installed (scripts/10-ais-acars.sh)")
    rng = __import__("numpy").random.default_rng(1)
    noise = (rng.standard_normal(600_000) + 1j * rng.standard_normal(600_000)) * 0.01
    meta = write_samples(tmp_path / "acars", noise, 1.2e6, 131_675_000, datatype="ci16_le")
    argv = _station_command(
        "bladerf", {"decoder": "acarsdec", "freq": "131.725M", "source": f"file:{meta}"}
    )
    p = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert p.returncode == 0 and "decoding 3 channels" in p.stderr, p.stderr[-2000:]


def test_receiver_keeps_python_probe_alive_after_construction():
    """The native scheduler needs both work() and stop() after the builder returns."""
    import gc
    import weakref

    from sdrdsp.chains import Receiver
    from sdrdsp.eventprobe import EventProbe

    probe = EventProbe("morse", 48000, freq=144700000, name="beacon")
    ref = weakref.ref(probe)
    receiver = Receiver(240000, -50000, "nbfm", probe=probe)
    del probe
    gc.collect()
    assert ref() is not None
    assert receiver.probe is ref()


@pytest.mark.parametrize("acceleration", ["off", "cpu"])
def test_two_channels_share_one_recording_and_one_lease(tmp, monkeypatch, acceleration):
    """Real channelizer and probes. Each decoder must report only its own RF slice."""
    from sdrdsp.sigmf_io import write_samples
    from sdrdsp.testsignal import make_iq

    monkeypatch.setenv("SDRDSP_ACCEL", acceleration)
    monkeypatch.setenv("PYTHONFAULTHANDLER", "1")
    rate = 240000
    iq = make_iq("nbfm", 4, rate, 50000, aprs=3, snr_db=45)
    iq += make_iq("nbfm", 4, rate, -50000, morse="CQ", snr_db=45, seed=2)
    meta = write_samples(tmp / "both", iq, rate, 144750000)
    mgr = manager_for(
        {
            "command": "multi",
            "freq": "144.75M",
            "rate": rate,
            "source": f"file:{meta}",
            "channels": [
                {"name": "beacon", "freq": "144.7M", "events": "morse"},
                {"name": "packet", "freq": "144.8M", "events": "aprs"},
            ],
        },
        tmp,
    )
    try:
        job = mgr.start_station("cw")
        assert mgr.leases.holds(job.device) == 1
        assert wait_for(lambda: job.state in ("finished", "failed")), list(job.log)
        assert job.state == "finished", (job.exit_code, list(job.log))
        assert wait_for(lambda: mgr.leases.holds(job.device) == 0)
        assert job.restarts == 0
        rows = [m["data"] for m in mgr.feed]
        assert {(r["channel"], r["freq"], r["event"]) for r in rows} == {
            ("beacon", 144700000, "morse"),
            ("packet", 144800000, "aprs"),
        }
        assert [r["text"] for r in rows if r["channel"] == "beacon"] == ["CQ"]
        assert sum(r.get("src") == "N0CALL-9" for r in rows) == 3
    finally:
        mgr.shutdown()
