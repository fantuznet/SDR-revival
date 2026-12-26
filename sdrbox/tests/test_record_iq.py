"""scripts/record-iq.sh on stand-ins for bladeRF-cli and airspy_rx."""

import json
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts" / "record-iq.sh"
INFO = {
    "x115": "  Board:                    Nuand bladeRF (bladerf1)\n  FPGA size:                115 KLE",
    "x40": "  Board:                    Nuand bladeRF (bladerf1)\n  FPGA size:                40 KLE",
    "micro": "  Board:                    Nuand bladeRF 2.0 (bladerf2)\n"
    "  FPGA size:                49 KLE",
}
CAL = "  RX DC I: Value = -12, Error = 0.250\n  RX DC Q: Value =  31, Error = -1.125"
FAKE = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "$FAKE_DIR/calls"
case "$*" in
  *"-e info"*) cat "$FAKE_DIR/info" ;;
  *"cal dc"*) cat "$FAKE_DIR/cal"; exit "$(cat "$FAKE_DIR/cal-exit")" ;;
  *"rx config file="*)
    line="$*"; out=${line#*file=}; n=${line##*n=}
    head -c "$(( ${n%%;*} * 4 ))" /dev/zero > "${out%% *}" ;;
esac
"""


@pytest.fixture
def record(tmp_path):
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "bladeRF-cli").write_text(FAKE)
    (fake / "bladeRF-cli").chmod(0o755)

    def run(board, cal=CAL, cal_exit=0):
        for name, text in (("info", INFO.get(board, board)), ("cal", cal), ("cal-exit", cal_exit)):
            (fake / name).write_text(f"{text}\n")
        (fake / "calls").write_text("")
        env = {
            **os.environ,
            "PATH": f"{fake}:{os.environ['PATH']}",
            "FAKE_DIR": str(fake),
            "SDR_DATA": str(tmp_path / "data"),
            "SDRBOX_CONF": str(tmp_path / "none.conf"),
            "SDRBOX_LOG_DIR": str(tmp_path),
            "MIN_FREE_GB": "0",
        }
        cmd = [str(SCRIPT), "bladerf:0123456789abcdef", "433.92M", "1M", "1", "35"]
        res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30, check=False)
        assert res.returncode == 0, res.stderr
        metas = sorted((tmp_path / "data").rglob("*.sigmf-meta"))
        assert metas[-1].with_suffix(".sigmf-data").stat().st_size == 4_000_000
        about = json.loads(metas[-1].read_text())["global"]["core:description"]
        return (fake / "calls").read_text().splitlines(), res.stdout + res.stderr, about

    return run


@pytest.mark.parametrize("board", ["x115", "x40"])
def test_a_bladerf_1_removes_its_dc_offset_first(record, board):
    calls, text, about = record(board)
    assert [("info" in c, "cal dc rx" in c, "rx start" in c) for c in calls] == [
        (True, False, False),
        (False, True, False),
        (False, False, True),
    ]
    assert all("-d *:serial=0123456789abcdef" in c for c in calls)
    # The correction holds for one frequency and gain: the recording's own.
    tuned = "set frequency rx 433920000; set samplerate rx 1000000; set gain rx 35"
    assert tuned in calls[1] and tuned in calls[2]
    # `cal lms`, `cal dc tx` and `cal dc rxtx` transmit.
    assert "tx" not in calls[1].replace("rxtx", "tx") and "lms" not in calls[1]
    assert "DC offset removed" in text and "DC offset removed" in about


def test_other_bladerfs_are_not_calibrated(record):
    for board in ("micro", "  Board:   something new"):
        calls, text, about = record(board)
        assert len(calls) == 2 and not any("cal" in c.split() for c in calls)
        assert "DC offset" not in text + about


@pytest.mark.parametrize("cal, code", [("Error: timed out", 0), (CAL, 1), ("", 0)])
def test_a_failed_calibration_never_stops_the_recording(record, cal, code):
    calls, text, about = record("x115", cal, code)
    assert "rx start" in calls[-1]
    assert "DC offset stays at the centre" in text and "DC offset" not in about


# airspy_rx reads a serial number in base 10 unless it starts with 0x, as this does.
AIRSPY = r"""#!/usr/bin/env bash
while getopts s:r:f:a:t:g:n:b: o; do
  case $o in s) s=$OPTARG ;; r) out=$OPTARG ;; g) g=$OPTARG ;; n) n=$OPTARG ;; *) ;; esac
done
[[ $s =~ ^(0x[0-9a-fA-F]+|[0-9]+)$ ]] || { echo "argument error: '-s $s'"; exit 1; }
printf '%s %s\n' "$s" "$g" > "$FAKE_DIR/calls"
head -c "$((n * 4))" /dev/zero > "$out"
"""


@pytest.mark.parametrize("serial", ["a74068c82f531693", "0xa74068c82f531693"])
def test_an_airspy_is_opened_by_its_serial_number(tmp_path, serial):
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "airspy_rx").write_text(AIRSPY)
    (fake / "airspy_rx").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{fake}:{os.environ['PATH']}",
        "FAKE_DIR": str(fake),
        "SDR_DATA": str(tmp_path / "data"),
        "SDRBOX_CONF": str(tmp_path / "none.conf"),
        "SDRBOX_LOG_DIR": str(tmp_path),
        "MIN_FREE_GB": "0",
    }
    cmd = [str(SCRIPT), f"airspy:{serial}", "137.9M", "2.5M", "1", "17", "pass"]
    res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stdout + res.stderr
    assert (fake / "calls").read_text() == "0xa74068c82f531693 17\n"
    meta = next((tmp_path / "data").rglob("*.sigmf-meta"))
    assert meta.with_suffix(".sigmf-data").stat().st_size == 10_000_000
    # The gain is a step of the Airspy's linearity table, not dB.
    about = json.loads(meta.read_text())["global"]["core:description"]
    assert "gain step 17" in about and "gain step 17" in res.stdout
    assert "dB" not in about + res.stdout


# Records until it is told to stop, as airspy_rx does with a long pass.
SLOW = r"""#!/usr/bin/env bash
while getopts s:r:f:a:t:g:n:b: o; do case $o in r) out=$OPTARG ;; *) ;; esac; done
[[ -e "$FAKE_DIR/broken" ]] && { echo "AIRSPY_ERROR_NOT_FOUND"; exit 1; }
trap 'exit 1' TERM
head -c 4000 /dev/zero > "$out"
touch "$FAKE_DIR/started"
while :; do sleep 0.05; done
"""


@pytest.fixture
def slow(tmp_path):
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "airspy_rx").write_text(SLOW)
    (fake / "airspy_rx").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{fake}:{os.environ['PATH']}",
        "FAKE_DIR": str(fake),
        "SDR_DATA": str(tmp_path / "data"),
        "SDRBOX_CONF": str(tmp_path / "none.conf"),
        "SDRBOX_LOG_DIR": str(tmp_path),
        "MIN_FREE_GB": "0",
    }
    cmd = [str(SCRIPT), "airspy", "137.9M", "2.5M", "900", "17", "meteor-m2-4"]
    return fake, lambda **kw: subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, **kw)


def test_a_recording_stopped_early_keeps_its_description(slow, tmp_path):
    """The scheduler stops the recorder when the satellite sets, often before
    the last second of the recording."""
    fake, start = slow
    proc = start(start_new_session=True)
    until = time.monotonic() + 20
    while not (fake / "started").exists() and time.monotonic() < until:
        time.sleep(0.02)
    os.killpg(proc.pid, signal.SIGTERM)
    proc.wait(20)
    (meta,) = (tmp_path / "data").rglob("*.sigmf-meta")
    doc = json.loads(meta.read_text())
    assert doc["global"]["core:sample_rate"] == 2.5e6
    assert doc["captures"][0]["core:frequency"] == 137.9e6
    assert meta.with_suffix(".sigmf-data").stat().st_size == 4000


def test_a_radio_that_does_not_open_leaves_no_description(slow, tmp_path):
    fake, start = slow
    (fake / "broken").touch()
    assert start().wait(20) != 0
    assert not list((tmp_path / "data").rglob("*.sigmf-*"))
