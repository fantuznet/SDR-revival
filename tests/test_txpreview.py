"""What a transmission looks like before it goes out: measured on the samples themselves."""

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import txplan, txpreview

ROOT = Path(__file__).resolve().parent.parent
RATE, OFFSET = 1_000_000, 100_000


def tone(hz, level_db, seconds=1.0, rate=RATE):
    t = np.arange(int(seconds * rate)) / rate
    return (10 ** (level_db / 20) * np.exp(2j * np.pi * hz * t)).astype(np.complex64)


def measure(x, width=4_000.0, rate=RATE, offset=OFFSET, piece=77_777):
    meter = txpreview.Meter(rate, offset, width, x.size)
    for at in range(0, x.size, piece):
        meter.feed(x[at : at + piece])
    return meter.result()


def test_level_and_width_of_a_plain_carrier():
    got = measure(tone(OFFSET, -6))
    assert got["seconds"] == pytest.approx(1.0)
    assert got["peak_dbfs"] == pytest.approx(-6, abs=0.1)
    assert got["mean_dbfs"] == pytest.approx(-6, abs=0.1)
    assert got["occupied_hz"] < 300
    assert got["outside_db"] < -70
    low, step, db = (got["spectrum"][k] for k in ("from_hz", "step_hz", "db"))
    assert low + step * db.index(max(db)) == pytest.approx(0, abs=step)  # around the signal
    assert max(db) == 0


def test_what_lies_outside_the_planned_width_is_named():
    got = measure(tone(OFFSET, -3) + tone(-240_000, -53))
    assert got["outside_db"] == pytest.approx(-50, abs=0.3)
    assert got["strongest_outside_hz"] == pytest.approx(-340_000, abs=50)
    # The same line inside the planned width is part of the signal.
    assert measure(tone(OFFSET, -3) + tone(OFFSET + 1_500, -53))["outside_db"] < -70


def test_occupied_width_holds_99_percent_of_the_power():
    got = measure(sum(tone(OFFSET + k * 500, -20) for k in range(-3, 4)))
    assert got["occupied_hz"] == pytest.approx(3_000, abs=200)


def test_the_waterfall_shows_when_the_signal_is_there():
    x = tone(OFFSET, -3, 2.0)
    x[: x.size // 2] = 0
    rows = measure(x)["waterfall"]
    assert len(rows) <= txpreview.ROWS and {len(r) for r in rows} == {txpreview.BINS}
    loud = [max(r) for r in rows]
    assert max(loud[: len(rows) // 2 - 1]) == txpreview.FLOOR_DB and loud[-1] > -10


def test_silence_and_a_short_transmission_have_an_answer():
    silent = measure(np.zeros(RATE // 10, np.complex64))
    assert silent["peak_dbfs"] is None and silent["outside_db"] is None
    json.dumps(silent, allow_nan=False)
    assert measure(tone(OFFSET, -3, 0.001))["peak_dbfs"] == pytest.approx(-3, abs=0.1)


# --- the real chain (GNU Radio) ----------------------------------------------


def chain(mode, tx_rate, offset):
    pytest.importorskip("gnuradio.gr")
    from sdrdsp import tx

    if mode == "aprs":
        message = tx.aprs_message("N0CALL", ">test", 1)
        return tx.TxBaseband(mode, message, tx_rate, offset, deviation=tx.APRS_DEVIATION)
    return tx.TxBaseband(mode, tx.baseband_message(mode, "N0CALL", 1.0), tx_rate, offset)


@pytest.mark.parametrize("tx_rate", [2e6, 2.4e6, 8e6])
@pytest.mark.parametrize("mode", ["cw", "nbfm", "aprs"])
def test_resampling_leaves_no_images_that_the_band_check_would_miss(mode, tx_rate):
    offset = txplan.DEFAULT_LO_OFFSET
    got = txpreview.run(
        chain(mode, tx_rate, offset), tx_rate, offset, txplan.occupied_bw(mode), 1.5
    )
    # Images would sit around multiples of 48 and 240 kHz from the signal.
    assert got["images_db"] < -80
    assert got["peak_dbfs"] == pytest.approx(-3.1, abs=0.2)


def test_a_gadget_leaves_no_images_either():
    pytest.importorskip("gnuradio.gr")
    from sdrdsp.gadgets import txpath

    t = np.arange(txpath.RATE) / txpath.RATE
    phase = 2 * np.pi * np.cumsum(4_500 * np.sin(2 * np.pi * 600 * t)) / txpath.RATE
    iq = np.exp(1j * phase).astype(np.complex64)
    got = txpreview.run(txpath.tx_baseband(iq, 2e6, 100e3), 2e6, 100e3, 13e3, 0.8)
    assert got["images_db"] < -80


def test_command_line_preview_needs_no_radio_and_keeps_the_guard():
    pytest.importorskip("gnuradio.gr")

    def run(freq):
        return subprocess.run(
            [sys.executable, "-m", "sdrdsp", "tx-test", "hackrf", freq, "nbfm",
             "--callsign", "N0CALL", "--preview"],
            cwd=ROOT, capture_output=True, text=True, timeout=120,
        )  # fmt: skip

    ok = run("433.5M")
    assert ok.returncode == 0, ok.stderr
    got = json.loads(ok.stdout.splitlines()[-1])
    assert got["ok"] and got["freq"] == 433.5e6 and got["preview"]["outside_db"] < -30
    assert len(ok.stdout) < 60_000
    refused = run("98M")
    assert refused.returncode != 0 and "refused" in refused.stderr
