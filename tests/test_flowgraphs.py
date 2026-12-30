"""End-to-end tests through real GNU Radio flowgraphs, using synthetic SigMF files
in place of the radios. Each one demodulates a known tone and checks it comes back.
"""

import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import numpy as np
import pytest

gr = pytest.importorskip("gnuradio.gr")

from conftest import peak_hz, read_wav

from sdrdsp import sigmf_io, sources
from sdrdsp.__main__ import main
from sdrdsp.chains import MODES, plan_decimation
from sdrdsp.devices import DEVICES, beside, parse_spec
from sdrdsp.testsignal import write_test_recording

ROOT = Path(__file__).resolve().parent.parent


def sdrdsp(*args, check=True):
    return subprocess.run(
        [sys.executable, "-m", "sdrdsp", *map(str, args)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=check,
        timeout=120,
    )


@pytest.mark.parametrize("dev", list(DEVICES))
@pytest.mark.parametrize("mode", list(MODES))
def test_every_device_rate_has_a_plan(dev, mode):
    out_rate = MODES[mode][0]
    assert DEVICES[dev].default_rate >= out_rate
    for rate in DEVICES[dev].rates:
        if rate < out_rate:  # 192 kS/s of an Airspy HF+ cannot hold broadcast FM
            with pytest.raises(ValueError, match="below channel rate"):
                plan_decimation(rate, out_rate)
            continue
        stages, resample = plan_decimation(rate, out_rate)
        got = rate / np.prod(stages or [1]) * float(resample)
        assert got == pytest.approx(out_rate, abs=0.5)
        assert all(d <= 64 for d in stages)


# (mode, datatype, rate) - rates and formats as each radio produces them
CASES = [
    ("wbfm", "cu8", 2.4e6),  # RTL-SDR, broadcast FM
    ("nbfm", "ci16_le", 2.5e6),  # Airspy R2, 2 m
    ("nbfm", "ci8", 8e6),  # HackRF
    ("am", "cu8", 2.048e6),  # NESDR, airband
    ("am", "ci16_le", 5e6),  # bladeRF
    ("nbfm", "cf32_le", 10e6),  # Airspy at full rate
]


@pytest.mark.parametrize("mode,datatype,rate", CASES)
def test_demodulates_tone(tmp, mode, datatype, rate):
    base = tmp / f"{mode}_{datatype}"
    write_test_recording(
        base,
        mode,
        seconds=0.6,
        rate=rate,
        center=145e6,
        offset=-300e3,
        tone=1000.0,
        datatype=datatype,
    )
    wav = tmp / "out.wav"
    sdrdsp("rx", f"file:{base}.sigmf-meta", "144.7M", mode, "--out", f"wav:{wav}")
    audio = read_wav(wav)
    assert len(audio) == pytest.approx(0.6 * 48000, rel=0.02)
    steady = audio[len(audio) // 3 :]
    assert peak_hz(steady) == pytest.approx(1000, abs=10)
    assert np.sqrt(np.mean(steady**2)) > 0.05


def test_wrong_channel_is_quiet_with_squelch(tmp):
    base = tmp / "n"
    write_test_recording(base, "nbfm", seconds=0.5, rate=2.4e6, offset=200e3)
    wav = tmp / "q.wav"
    sdrdsp(
        "rx", f"file:{base}.sigmf-meta", "144.6M", "nbfm", "--squelch", "-40", "--out", f"wav:{wav}"
    )
    assert np.abs(read_wav(wav)).max() < 0.01


def test_record_narrow_slice_then_play(tmp):
    base = tmp / "wide"
    write_test_recording(base, "nbfm", seconds=0.5, rate=2.4e6, center=145e6, offset=500e3)
    sdrdsp(
        "record",
        f"file:{base}.sigmf-meta",
        "145.5M",
        "--channel",
        "48k",
        "--out",
        tmp / "rec",
        "--label",
        "roof/slice",
    )
    metas = list((tmp / "rec").glob("*_roof-slice.sigmf-meta"))
    assert len(metas) == 1
    data = metas[0].with_suffix(".sigmf-data")
    assert data.stat().st_size == pytest.approx(0.5 * 48000 * 4, rel=0.05)  # ci16: 4 B/sample
    wav = tmp / "slice.wav"
    sdrdsp("rx", f"file:{metas[0]}", "145.5M", "nbfm", "--out", f"wav:{wav}")
    assert peak_hz(read_wav(wav)[8000:]) == pytest.approx(1000, abs=10)


@pytest.mark.parametrize(
    ("kind", "rate", "width", "shift"),
    [
        ("hackrf", 8e6, 96e3, 200e3),  # the channel ends well before the constant
        ("bladerf", 5e6, 1e6, 1e6),  # a wide one needs its own width
        ("hackrf", 2e6, 600e3, 500e3),  # the edges of the radio's filter leave less room
        ("hackrf", 4e6, 2.2e6, 0),  # no room beside it: in the middle, as before
        ("airspy", 2.5e6, 96e3, 0),  # these have no constant to speak of
        ("rtlsdr", 2.4e6, 96e3, 0),
        ("file", 2.4e6, 96e3, 0),
    ],
)
def test_one_channel_is_recorded_beside_the_radios_own_constant(kind, rate, width, shift):
    assert beside(kind, 426e6, rate, width) == 426e6 + shift


def test_record_tunes_beside_and_keeps_the_channel(tmp, monkeypatch):
    """A HackRF's constant sat in the middle of a recorded TETRA cell: no reader could read it."""
    base = tmp / "air"
    write_test_recording(base, "nbfm", seconds=0.3, rate=2e6, center=145.7e6, offset=-200e3)
    asked = []

    real = sources.open_source

    def radio(spec, **how):
        if spec.kind == "file":
            return real(spec)
        asked.append((spec.kind, how["freq"], how["rate"], how["used"]))
        return real(parse_spec(f"file:{base}.sigmf-meta"))

    monkeypatch.setattr(sources, "open_source", radio)
    out = ["--rate", "2M", "--channel", "50k", "--out", str(tmp / "rec")]
    main(["record", "hackrf", "145.5M", *out])
    # `used` sets the radio's filter (hackrf.py): it has to let the channel beside through.
    assert asked == [("hackrf", 145.7e6, 2e6, 450e3)]
    (meta,) = (tmp / "rec").glob("*_145.5000MHz.sigmf-meta")
    assert sigmf_io.read_meta(meta)["frequency"] == 145.5e6
    wav = tmp / "slice.wav"
    main(["rx", f"file:{meta}", "145.5M", "nbfm", "--out", f"wav:{wav}"])
    assert peak_hz(read_wav(wav)[4000:]) == pytest.approx(1000, abs=10)


def test_multi_receiver_config(tmp):
    write_test_recording(
        tmp / "a", "nbfm", seconds=0.5, rate=2.4e6, center=145e6, offset=-400e3, tone=700
    )
    write_test_recording(
        tmp / "b", "am", seconds=0.5, rate=2.4e6, center=125e6, offset=100e3, tone=1500
    )
    cfg = tmp / "rx.toml"
    cfg.write_text(
        textwrap.dedent(f"""
        [[receiver]]
        name = "two-metre"
        device = "file:a.sigmf-meta"
          [[receiver.channel]]
          name = "s20"
          freq = "144.6M"
          mode = "nbfm"
          out = "wav:{tmp.as_posix()}/s20.wav"
          [[receiver.channel]]
          name = "empty"
          freq = "145.2M"
          mode = "nbfm"
          squelch = -40
          out = "wav:{tmp.as_posix()}/empty.wav"
        [[receiver]]
        name = "air"
        device = "file:b.sigmf-meta"
          [[receiver.channel]]
          freq = "125.1M"
          mode = "am"
          out = "wav:{tmp.as_posix()}/air.wav"
    """)
    )
    r = sdrdsp("multi", cfg)
    assert "s20" in r.stderr
    assert peak_hz(read_wav(tmp / "s20.wav")[8000:]) == pytest.approx(700, abs=10)
    assert peak_hz(read_wav(tmp / "air.wav")[8000:]) == pytest.approx(1500, abs=10)
    assert np.abs(read_wav(tmp / "empty.wav")).max() < 0.01


def test_tx_nbfm_loopback(tmp):
    """TX baseband (dry run) -> NBFM receiver: MCW ID at 800 Hz, then the 1 kHz test tone."""
    from sdrdsp import morse

    sdrdsp(
        "tx-test",
        "hackrf",
        "432.5M",
        "nbfm",
        "--callsign",
        "HB9GUS",
        "--carrier-seconds",
        "2",
        "--dry-run",
        tmp / "tx",
    )
    wav = tmp / "tx.wav"
    sdrdsp("rx", f"file:{tmp}/tx.sigmf-meta", "432.5M", "nbfm", "--out", f"wav:{wav}")
    audio = read_wav(wav)
    head = morse.duration("VVV DE HB9GUS", 18)
    t_tone = 0.5 + head + 0.5 + 1.0  # middle of the carrier/tone part
    seg = audio[int((t_tone - 0.4) * 48000) : int((t_tone + 0.4) * 48000)]
    assert peak_hz(seg) == pytest.approx(1000, abs=10)
    first = audio[int(0.55 * 48000) : int((0.5 + head) * 48000)]
    assert peak_hz(first) == pytest.approx(800, abs=10)


def test_tx_warns_of_an_emergency_frequency(tmp):
    said = [
        sdrdsp("tx-test", "hackrf", freq, "nbfm", "--callsign", "HB9GUS", "--carrier-seconds", "1",
               "--dry-run", tmp / "sos").stderr
        for freq in ("433.5M", "433.45M")
    ]  # fmt: skip
    assert "warning: 433.500 MHz is an emergency frequency in Switzerland" in said[0]
    assert "warning" not in said[1]


def test_tx_cw_envelope_keys_the_callsign(tmp):
    from sdrdsp import morse, sigmf_io

    sdrdsp(
        "tx-test",
        "bladerf",
        "144.05M",
        "cw",
        "--callsign",
        "HB9GUS",
        "--lo-offset=-100k",
        "--carrier-seconds",
        "1",
        "--dry-run",
        tmp / "cw",
    )
    m = sigmf_io.read_meta(tmp / "cw")
    iq = np.fromfile(m["data"], np.complex64)
    env = np.abs(iq)[:: int(m["sample_rate"] // 1000)]  # 1 kHz envelope
    keyed = (env > 0.35).astype(int)
    rises = np.count_nonzero(np.diff(keyed) == 1)
    marks = sum(1 for on, _ in morse.units("VVV DE HB9GUS")) // 2 + 1
    tail = sum(1 for on, _ in morse.units("DE HB9GUS K")) // 2 + 1
    assert rises == marks + 1 + tail  # head, carrier, tail
    assert env.max() < 0.75  # headroom kept


def test_tx_refuses_outside_bands(tmp):
    # Broadcast band: refused.
    r = sdrdsp(
        "tx-test",
        "hackrf",
        "98.5M",
        "nbfm",
        "--callsign",
        "HB9GUS",
        "--dry-run",
        tmp / "x",
        check=False,
    )
    assert r.returncode != 0 and "refused" in r.stderr
    # Signal in 70 cm, LO 5 MHz away: at 2 MS/s that offset wraps past half the
    # rate (and 5 MHz below, 428.9 MHz, the LO would leak outside the band).
    r = sdrdsp(
        "tx-test",
        "hackrf",
        "433.92M",
        "cw",
        "--callsign",
        "HB9GUS",
        "--lo-offset",
        "5M",
        "--dry-run",
        tmp / "x",
        check=False,
    )
    assert r.returncode != 0 and "refused" in r.stderr
    assert not (tmp / "x.sigmf-data").exists()


@pytest.mark.skipif(not shutil.which("multimon-ng"), reason="multimon-ng not installed")
def test_tx_aprs_packets_decode(tmp):
    """APRS mode (dry run) -> NBFM receiver -> multimon-ng gets both packets back."""
    sdrdsp(
        "tx-test", "hackrf", "144.8M", "aprs", "--callsign", "HB9GUS-7",
        "--aprs-text", ">sdrbox loopback", "--packets", "2", "--dry-run", tmp / "aprs",
    )  # fmt: skip
    wav = tmp / "aprs.wav"
    sdrdsp("rx", f"file:{tmp}/aprs.sigmf-meta", "144.8M", "nbfm", "--out", f"wav:{wav}")
    audio = (read_wav(wav) * 32767).astype("<i2")
    from scipy.signal import resample_poly

    raw = resample_poly(audio.astype(float), 147, 320).astype("<i2")  # 48 k -> 22.05 k
    out = subprocess.run(
        ["multimon-ng", "-t", "raw", "-a", "AFSK1200", "-"],
        input=raw.tobytes(),
        capture_output=True,
        timeout=60,
    ).stdout.decode()
    assert out.count("fm HB9GUS-7 to APZSDR") == 2
    assert out.count(">sdrbox loopback") == 2


def test_tx_playback_sends_the_recording_between_two_ids(tmp):
    from sdrdsp import sigmf_io, txplan

    write_test_recording(tmp / "rec", "nbfm", seconds=1.0, rate=2e6, center=433e6, offset=100e3)
    sdrdsp(
        "tx-test", "hackrf", "433M", "playback", "--file", tmp / "rec.sigmf-meta",
        "--callsign", "HB9GUS", "--dry-run", tmp / "pb",
    )  # fmt: skip
    m = sigmf_io.read_meta(tmp / "pb")
    x = np.fromfile(m["data"], np.complex64)
    rate = m["sample_rate"]
    n_id = int(txplan.id_envelope("HB9GUS").size / txplan.AUDIO_RATE * rate)
    assert m["frequency"] == 433e6 and rate == 2e6
    assert len(x) == 2 * n_id + 2_000_000
    assert np.abs(x).max() == pytest.approx(0.7, abs=0.01)  # normalised, no clipping
    head = x[:n_id][np.abs(x[:n_id]) > 0.3][: 1 << 16]
    f = np.fft.fftfreq(head.size, 1 / rate)[np.argmax(np.abs(np.fft.fft(head)))]
    assert f == pytest.approx(txplan.ID_OFFSET, abs=200)
    body = x[n_id : n_id + (1 << 18)]
    f = np.fft.fftfreq(body.size, 1 / rate)[np.argmax(np.abs(np.fft.fft(body)))]
    assert f == pytest.approx(100e3, abs=5e3)


def test_a_recording_replaced_after_the_check_is_not_sent(tmp, monkeypatch):
    """Its sample rate is the width that the band check counted with."""
    from sdrdsp import __main__ as cli

    make = lambda rate: write_test_recording(  # noqa: E731
        tmp / "swap", "nbfm", seconds=0.1, rate=rate, center=433e6, offset=100e3
    )
    checked = cli._tx_summary

    def check_and_replace(args, freq):
        plan = checked(args, freq)
        make(4e6)
        return plan

    make(2e6)
    monkeypatch.setattr(cli, "_tx_summary", check_and_replace)
    argv = ["tx-test", "hackrf", "433M", "playback", "--file", str(tmp / "swap.sigmf-meta"),
            "--callsign", "HB9GUS", "--dry-run", str(tmp / "swapped")]  # fmt: skip
    with pytest.raises(SystemExit, match="replaced after the check"):
        cli.main(argv)
    assert not (tmp / "swapped.sigmf-data").exists()


def test_tx_needs_dummy_load_confirmation():
    r = sdrdsp("tx-test", "hackrf", "432.5M", "cw", "--callsign", "HB9GUS", check=False)
    assert r.returncode != 0 and "dummy-load" in r.stderr


def test_tx_refuses_when_the_tx_guard_cannot_pause_receivers():
    # Nothing listens on port 9: sdrdsp must stop before it opens the radio.
    r = sdrdsp(
        "tx-test", "hackrf", "432.5M", "cw", "--callsign", "HB9GUS", "--dummy-load",
        "--sdrbox", "http://127.0.0.1:9", check=False,
    )  # fmt: skip
    assert r.returncode != 0
    assert "TX guard" in r.stderr and "--no-guard" in r.stderr


@pytest.mark.parametrize(
    "rate,items",
    [
        (48_000, 1 << 14),  # small rates keep the floor
        (2_400_000, 1 << 16),  # 20 ms = 48k samples, rounded up to a power of two
        (10_000_000, 1 << 18),  # 200k samples, capped
        (20_000_000, 1 << 18),
    ],
)
def test_buffer_items(rate, items):
    from sdrdsp.chains import buffer_items

    assert buffer_items(rate) == items


def test_widen_sets_min_output_buffer():
    from sdrdsp.chains import buffer_items, widen

    class Block:
        size = None

        def set_min_output_buffer(self, items):
            self.size = items

    block = Block()
    assert widen(block, 10e6) is block
    assert block.size == buffer_items(10e6)
