"""sdrdsp side of the benchmarks and the capture workbench: perf, synthetic
APRS, waterfall, rich SigMF metadata, and replaying a recording into the
real decoders (multimon-ng, Dire Wolf) through `--out fd:3`."""

import base64
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import afsk, perf, sigmf_io, waterfall
from sdrdsp.__main__ import main
from sdrdsp.testsignal import write_test_recording

ROOT = Path(__file__).resolve().parent.parent
DIREWOLF_CONF = ROOT / "scripts" / "direwolf-rx.conf"
# Dire Wolf for Windows must open a sound card for output ("null" is Linux
# only); CI runners have none. The bundle's config names device 0.
WIN_DIREWOLF = "Dire Wolf on Windows needs a sound card; CI runners have none"


def test_ax25_frame_has_a_valid_fcs():
    frame = afsk.ax25_frame("N0CALL-9", "APRS", ">hi")
    body, fcs = frame[:-2], frame[-2:]
    assert afsk._crc_x25(body) == fcs[0] | fcs[1] << 8
    # Addresses are shifted left one bit; the last one has the end bit set.
    assert bytes(b >> 1 for b in frame[:6]) == b"APRS  "
    assert frame[13] & 1 == 1 and frame[6] & 1 == 0
    assert frame[14:16] == b"\x03\xf0"


def test_hdlc_bit_stuffing():
    bits = afsk._hdlc_bits(b"\xff", flags=1)
    payload = bits[8:-24]
    assert payload == [1, 1, 1, 1, 1, 0, 1, 1, 1]  # a 0 after five 1s


def test_afsk_audio_shape():
    audio = afsk.afsk1200(afsk.aprs_frames(2), 48000)
    assert audio.dtype == np.dtype("<i2") and audio.size > 48000 * 0.3
    assert np.abs(audio).max() > 10000


def test_to_complex_scales():
    raw = np.array([255, 0, 127, 128], dtype=np.uint8)
    c = perf.to_complex(raw, "cu8")
    assert c.dtype == np.complex64 and c.size == 2
    assert c[0].real == pytest.approx(1.0) and c[0].imag == pytest.approx(-1.0)
    assert perf.to_complex(np.array([-128, 64], dtype=np.int8), "ci8")[0] == pytest.approx(
        -1 + 0.5j
    )
    assert perf.to_complex(np.array([2048, 0], dtype=np.int16), "ci16_le")[0] == pytest.approx(1)


def test_quick_run_every_area(capsys):
    report = perf.run(quick=True, log=lambda _m: None)
    names = {(r["area"], r["name"]) for r in report["results"]}
    assert {"stream", "dsp", "scans", "decoders", "tx", "memory"} == {a for a, _ in names}
    errors = [r for r in report["results"] if r.get("error")]
    assert not errors, errors
    rx = [r for r in report["results"] if r["name"].startswith("NBFM receiver at 2.4")]
    assert rx and rx[0]["realtime_x"] > 0
    morse = next(r for r in report["results"] if "morse" in r["name"])
    assert morse["correct"] is True
    for r in report["results"]:
        if "decoded" in r:  # multimon-ng / atest when installed
            assert r["decoded"] == r["expected"], r
    assert report["env"]["gnuradio"]
    assert report["env"]["speed_index"] > 0
    assert any(r["name"].startswith("peak memory") and r["value"] > 10 for r in report["results"])


def test_scans_of_a_band_are_timed_and_find_everything(tmp_path):
    rows = {r["name"].split(",")[0]: r for r in perf.bench_scans(0.2, tmp_path)}
    assert set(rows) == {"FM stations", "DMR networks", "TETRA networks"}
    for name, r in rows.items():
        assert r["area"] == "scans" and r["unit"] == "s"
        assert r["realtime_x"] > 0.2, name
        # A faster scan that misses a sender is no gain: the guard holds both.
        assert r["decoded"] == r["expected"] >= 4, name
        assert r["guard"]["decoded"] == {"kind": "min"}
        assert r["guard"]["realtime_x"]["kind"] == "min"


def test_a_scan_that_misses_a_sender_shows_in_its_row(tmp_path, monkeypatch):
    from sdrdsp import fmscan

    real = fmscan.survey
    monkeypatch.setattr(fmscan, "survey", lambda path, **kw: real(path, max_stations=2))
    row = next(r for r in perf.bench_scans(0.2, tmp_path) if r["name"].startswith("FM"))
    assert row["decoded"] < row["expected"]


def test_cli_prints_only_json_on_stdout(tmp_path):
    out = tmp_path / "r.json"
    p = subprocess.run(
        [sys.executable, "-m", "sdrdsp", "perf", "--quick", "--areas", "dsp", "--json", str(out)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert p.returncode == 0, p.stderr
    report = json.loads(p.stdout)  # GNU Radio's own prints went to stderr
    assert json.loads(out.read_text()) == report
    assert {r["area"] for r in report["results"]} == {"dsp"}
    # One area per process: its peak memory is that area's own.
    assert any(r["name"] == "peak memory" for r in report["results"])
    multi = [r for r in report["results"] if "channels" in r["name"] and "realtime_x" in r]
    assert multi and all(r["cpu_per_channel"] > 0 for r in multi)
    plan = next(r for r in report["results"] if r["name"].startswith("GPU memory"))
    assert 1 < plan["value"] < 64 and plan["guard"]["value"]["kind"] == "max"


def test_cli_rejects_unknown_area():
    with pytest.raises(SystemExit, match="unknown area"):
        main(["perf", "--areas", "gpu"])


def test_skipped_decoders_without_tools(monkeypatch, tmp_path):
    monkeypatch.setattr(perf.shutil, "which", lambda _n: None)
    assert perf.bench_multimon(0.1, tmp_path)[0]["skipped"] is True
    assert perf.bench_atest(0.1, tmp_path)[0]["skipped"] is True


def test_broken_benchmark_is_reported_not_fatal(monkeypatch):
    def boom(_s):
        raise RuntimeError("no luck")

    monkeypatch.setattr(perf, "bench_fft", boom)
    report = perf.run(["dsp"], quick=True, log=lambda _m: None)
    assert any(r.get("error") == "RuntimeError: no luck" for r in report["results"])


def test_waterfall_finds_the_signal(tmp_path):
    base = tmp_path / "t"
    write_test_recording(base, "nbfm", seconds=1.0, rate=240e3, offset=60e3, datatype="ci16_le")
    wf = waterfall.compute(str(base) + ".sigmf-meta", rows=10, bins=256)
    q = np.frombuffer(base64.b64decode(wf["data"]), np.uint8).reshape(10, 256)
    peak_bin = int(np.median(q.argmax(axis=1)))
    expected = 128 + 60e3 / 240e3 * 256
    assert abs(peak_bin - expected) <= 3
    assert wf["seconds"] == pytest.approx(1.0, abs=0.01)
    part = waterfall.compute(str(base) + ".sigmf-meta", rows=4, bins=64, start_s=0.5, seconds=0.25)
    assert part["start_s"] == pytest.approx(0.5) and part["seconds"] == pytest.approx(0.25)


@pytest.mark.parametrize("datatype", ["cu8", "ci8", "cf32_le"])
def test_waterfall_reads_every_datatype(tmp_path, datatype, capsys):
    base = tmp_path / "t"
    write_test_recording(base, "am", seconds=0.2, rate=48e3, offset=10e3, datatype=datatype)
    main(["waterfall", str(base) + ".sigmf-meta", "--rows", "4", "--bins", "32"])
    res = json.loads(capsys.readouterr().out)
    assert res["rows"] == 4 and len(res["data"]) > 0


def test_sigmf_extension_fields_and_annotations(tmp_path):
    base = tmp_path / "x"
    sigmf_io.write_meta(base, "cf32_le", 1e6, 100e6, extra=sigmf_io.namespaced({"gain": 30}))
    raw = json.loads((tmp_path / "x.sigmf-meta").read_text())
    assert raw["global"]["sdrbox:gain"] == 30
    assert raw["global"]["core:extensions"][0]["name"] == "sdrbox"
    ann = {"core:sample_start": 10, "core:label": "a", "sdrbox:source": "run:1"}
    assert sigmf_io.add_annotations(base, [ann]) == 1
    assert sigmf_io.add_annotations(base, [ann], replace_source="run:1") == 1
    assert sigmf_io.add_annotations(base, [{**ann, "sdrbox:source": "run:2"}]) == 2
    fields = sigmf_io.host_fields()
    assert fields["sdrbox:arch"] and fields["sdrbox:os"]


def test_record_writes_rich_metadata(tmp_path):
    src = tmp_path / "src"
    write_test_recording(src, "nbfm", seconds=0.5, rate=240e3, center=145e6, offset=20e3)
    main([
        "record", f"file:{src}.sigmf-meta", "145.02M", "--channel", "48k", "--seconds", "0.2",
        "--out", str(tmp_path / "out"), "--label", "aprs",
        "--meta", "station=aprs", "--meta", "serial=00000001", "--gain", "30",
    ])  # fmt: skip
    (meta,) = (tmp_path / "out").glob("*.sigmf-meta")
    g = json.loads(meta.read_text())["global"]
    assert g["sdrbox:station"] == "aprs" and g["sdrbox:serial"] == "00000001"
    assert g["sdrbox:gain_db"] == 30 and g["sdrbox:channel_hz"] == 48000
    assert g["sdrbox:replayed_from"].endswith("src.sigmf-meta")
    assert g["sdrbox:os"] and g["core:extensions"]
    with pytest.raises(SystemExit, match="key=value"):
        main(["record", f"file:{src}.sigmf-meta", "145.02M", "--out", str(tmp_path),
              "--meta", "novalue"])  # fmt: skip


@pytest.fixture(scope="module")
def aprs_recording(tmp_path_factory):
    base = tmp_path_factory.mktemp("aprs") / "aprs"
    write_test_recording(base, "nbfm", rate=1.2e6, center=144.6e6, offset=200e3, snr_db=25, aprs=8)
    return f"{base}.sigmf-meta"


def _replay(recording, rate, consumer):
    # As sdrbox pipes it (sdrbox.oscompat): samples on fd 3 on Linux, on fd 1
    # on Windows where a native program inherits only fds 0-2.
    fd, redirect = (1, "") if sys.platform == "win32" else (3, " 3>&1 1>&2")
    out = f"fd:{fd}" + (f":{rate}" if rate else "")
    rx = shlex.join([sys.executable, "-m", "sdrdsp", "rx", f"file:{recording}", "144.8M", "nbfm"])
    cmd = f"{rx} --out {out}{redirect} | dd bs=4096 iflag=fullblock status=none | {consumer}"
    return subprocess.run(["sh", "-c", cmd], cwd=ROOT, capture_output=True, text=True, timeout=300)


@pytest.mark.skipif(not shutil.which("multimon-ng"), reason="multimon-ng not installed")
def test_replay_into_multimon(aprs_recording):
    p = _replay(aprs_recording, 22050, "multimon-ng -q -t raw -a AFSK1200 -")
    assert p.stdout.count("sdrbox perf test packet") == 8, p.stderr[-2000:]


@pytest.mark.skipif(not shutil.which("direwolf"), reason="direwolf not installed")
@pytest.mark.skipif(sys.platform == "win32", reason=WIN_DIREWOLF)
def test_replay_into_direwolf(aprs_recording):
    p = _replay(
        aprs_recording, None, f"direwolf -c {shlex.quote(DIREWOLF_CONF.as_posix())} -r 48000 -t 0 -"
    )
    got = {line.split(":>")[-1] for line in p.stdout.splitlines() if "N0CALL-9>APRS" in line}
    assert len(got) == 8, p.stdout[-2000:] + p.stderr[-2000:]


@pytest.mark.parametrize("rate", [48000, 22050])
def test_a_second_of_silence_ends_a_recording(tmp_path, rate):
    """Dire Wolf leaves in the middle of the packet it prints when its input ends (#467)."""
    write_test_recording(tmp_path / "a", "nbfm", seconds=0.5, rate=48e3, offset=0)
    source = f"file:{tmp_path / 'a'}.sigmf-meta"

    def audio(*more):
        out = "fd:1" + ("" if rate == 48000 else f":{rate}")
        cmd = [sys.executable, "-m", "sdrdsp", "rx", source, "145M", "nbfm", "--out", out, *more]
        got = subprocess.run(cmd, cwd=ROOT, capture_output=True, timeout=60, check=True).stdout
        return np.frombuffer(got, "<i2")

    sound = audio()
    assert not sound[-rate:].any() and sound[: len(sound) - rate].any()
    assert 0.4 * rate < len(sound) - rate <= 0.5 * rate + 1
    # Stopped by us, long before the recording ends, also on a slow computer.
    write_test_recording(tmp_path / "a", "nbfm", seconds=20, rate=48e3, offset=0)
    stopped = audio("--realtime", "--seconds", "0.2")
    assert len(stopped) < 20 * rate and (len(stopped) < rate or stopped[-rate:].any())


def test_silence_for_a_decoder_that_has_gone():
    from sdrdsp import sinks

    r, w = os.pipe()
    os.close(r)
    try:
        sinks.end_with_silence(f"fd:{w}:8000")  # no error
    finally:
        os.close(w)


def test_fd_sink_rejects_bad_target():
    from sdrdsp.sinks import audio_sink

    with pytest.raises(ValueError, match="file descriptor"):
        audio_sink("fd:x")
