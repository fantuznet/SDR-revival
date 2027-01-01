"""scripts/record-iq.sh on stand-ins for rtl_sdr, airspy_rx, hackrf_transfer and bladeRF-cli."""

import json
import os
import random
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from sdrbox import metrics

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


@pytest.mark.usefixtures("radio")  # its stand-ins
def test_a_station_with_a_slash_in_its_name_records(tmp_path):
    env = {
        **os.environ,
        "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
        "FAKE_DIR": str(tmp_path / "bin"),
        "SDR_DATA": str(tmp_path / "data"),
        "SDRBOX_CONF": str(tmp_path / "none.conf"),
        "SDRBOX_LOG_DIR": str(tmp_path),
        "MIN_FREE_GB": "0",
    }
    cmd = [str(SCRIPT), "airspy", "137.9M", "2.5M", "1", "17", "roof/watch"]
    res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stdout + res.stderr
    (meta,) = (tmp_path / "data").rglob("*.sigmf-meta")
    assert meta.name.endswith("_137.9000MHz_roof-watch.sigmf-meta")
    assert "roof/watch" in json.loads(meta.read_text())["global"]["core:description"]


# -- lost samples ----------------------------------------------------------------

# In place of the four programs: samples in blocks at the set rate, by the clock.
# LOSE is what never arrives, "after this many blocks:so many": the programs write
# as many samples as they were asked for all the same, only later. STOP: blocks
# after which the radio is gone. SAY: lines for stderr.
RADIO = r"""#!{python}
import os, re, sys, time

name, words = os.path.basename(sys.argv[0]), sys.argv[1:]
with open(os.path.join(os.environ["FAKE_DIR"], "calls"), "a") as f:
    print(name, *words, file=f)
if words == ["-h"]:
    sys.exit(print(os.environ.get("HELP", "")))
if name == "bladeRF-cli":
    if "file=" not in words[-1] and not any("file=" in w for w in words):
        sys.exit(print("FPGA size: 49 KLE"))
    line = next(w for w in words if "file=" in w)
    out, n = re.search(r"file=(\S+)", line)[1], int(re.search(r"n=(\d+)", line)[1])
    rate, size = int(re.search(r"samplerate rx (\d+)", line)[1]), 4
else:
    flag = dict(zip(words, words[1:]))
    out, n = flag.get("-r") or words[-1], int(flag["-n"])
    rate, size = int(flag["-a" if name == "airspy_rx" else "-s"]), 4 if name == "airspy_rx" else 2
BLOCK = 65536
lose = dict(map(int, x.split(":")) for x in os.environ.get("LOSE", "").split())
stop = int(os.environ.get("STOP", 0))
due, block = time.monotonic(), 0
with open(out, "wb", 0) as f:
    while n > 0 and not (stop and block >= stop):
        block += 1
        due += (1 + lose.get(block, 0)) * BLOCK / rate
        time.sleep(max(0.0, due - time.monotonic()))
        f.write(bytes(min(n, BLOCK) * size))
        n -= BLOCK
sys.stderr.write(os.environ.get("SAY", ""))
sys.exit(int(os.environ.get("CODE", 0)))
"""


@pytest.fixture
def radio(tmp_path):
    fake = tmp_path / "bin"
    fake.mkdir()
    for name in ("rtl_sdr", "airspy_rx", "hackrf_transfer", "bladeRF-cli"):
        (fake / name).write_text(RADIO.replace("{python}", sys.executable))
        (fake / name).chmod(0o755)

    def run(device, rate, seconds, code=0, freq="137.9M", gain="", **say):
        env = {
            **os.environ,
            "PATH": f"{fake}:{os.environ['PATH']}",
            "FAKE_DIR": str(fake),
            "SDR_DATA": str(tmp_path / "data"),
            "SDRBOX_CONF": str(tmp_path / "none.conf"),
            "SDRBOX_LOG_DIR": str(tmp_path),
            "TMPDIR": str(tmp_path),
            "MIN_FREE_GB": "0",
            "CODE": str(code),
            **say,
        }
        cmd = [str(SCRIPT), device, freq, rate, str(seconds), gain]
        res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60, check=False)
        assert res.returncode == code, res.stdout + res.stderr
        metas = list((tmp_path / "data").rglob("*.sigmf-meta"))
        about = json.loads(metas[0].read_text())["global"] if metas else {}
        assert not list(tmp_path.glob("tmp.*"))
        return about, res.stdout, res.stderr, (fake / "calls").read_text()

    return run


@pytest.mark.parametrize("device", ["rtlsdr", "airspy"])
def test_a_gap_that_no_program_reports_is_in_the_metadata_and_warned_of(radio, device):
    # 65536 samples in 26 ms: half a second is gone in the middle, and the file is whole.
    about, out, _, _ = radio(device, "2.5M", 3, LOSE="50:20")
    assert about["sdrbox:lost_s"] == pytest.approx(20 * 65536 / 2.5e6, abs=0.15)
    assert "sdrbox:overflows" not in about and about["core:extensions"][0]["name"] == "sdrbox"
    assert "[WARN] Samples lost: about 0." in out and "ended" not in out
    # A recorder station is one lost event for sdrbox, not one for each line.
    assert sum(bool(metrics.OVERFLOW_RE.search(line)) for line in out.splitlines()) == 1


STATS = ", 14336 bytes free in buffer, {} overruns, longest 4096 bytes\n"


def test_the_hackrfs_own_count_is_kept_and_not_shown(radio):
    line = "40.1 MB / 1.000 sec = 40.1 MB/second, average power -20.1 dBfs"
    end = "Transfer statistics:\n8 bytes transferred by M0\n8 bytes transferred by M4\n"
    said = line + STATS.format(0) + line + STATS.format(2) + "Exiting...\n" + end
    said += "3 overruns, longest 9999 bytes\nno end"  # one more, because nobody reads any longer
    about, out, err, calls = radio("hackrf", "8M", 1, HELP="\t[-B] # Print", SAY=said)
    assert " -B" in calls.splitlines()[-1]
    assert about["sdrbox:overflows"] == 2 and "sdrbox:lost_s" not in about
    assert err == f"{line}\n{line}\nExiting...\nno end"
    assert "WARN" not in out and "less than 0.1 s" in out and "2 overrun" in out


@pytest.mark.parametrize(
    ("freq", "gain", "lna", "vga"),
    [("433.92M", "", 40, 28), ("98M", "", 40, 16), ("433.92M", "24", 24, 20)],
)
def test_a_hackrf_records_with_the_gain_the_box_starts_at(radio, freq, gain, lna, vga):
    about, out, _, calls = radio("hackrf", "8M", 1, HELP="[-B]", freq=freq, gain=gain)
    assert f" -l {lna} -g {vga} " in calls.splitlines()[-1]
    assert f"gain LNA {lna} dB, VGA {vga} dB" in about["core:description"] and "gain LNA" in out


def test_a_clean_hackrf_recording_is_no_loss_for_sdrbox(radio):
    said = "40.1 MB / 1.000 sec" + STATS.format(0) + "1 overruns, longest 9999 bytes\n"
    about, out, err, calls = radio("hackrf", "8M", 1, HELP="[-B]", SAY=said)
    assert "sdrbox:overflows" not in about and "core:extensions" not in about
    assert not metrics.OVERFLOW_RE.search(out + err)
    # hackrf_transfer before 2022 has no -B, and firmware as old has no answer to it.
    old = "\nhackrf_get_m0_state() failed: feature not supported by installed firmware (-1005)\n"
    _, _, err, calls = radio("hackrf", "8M", 1, HELP="[-w]", SAY=old * 3)
    assert " -B" not in calls.splitlines()[-1] and err.count("m0_state") == 1


def test_libbladerfs_debug_lines_are_counted_and_not_shown(radio):
    over = "[DEBUG @ host/libraries/libbladeRF/src/streaming/sync_worker.c:223] RX overrun @ buffer {}\r\n"
    said = "[INFO @ x] Waiting\n" + over.format(1) + "[DEBUG @ x] else\n" + over.format(2)
    about, out, err, calls = radio("bladerf", "8M", 1, SAY=said)
    assert "-v debug" in calls.splitlines()[-1]
    assert about["sdrbox:overflows"] == 2 and "2 overrun" in out
    assert err == "[INFO @ x] Waiting\n"


def test_a_recording_that_ended_early_says_by_how_much(radio):
    about, out, _, _ = radio("rtlsdr", "2.4M", 1, STOP="33")  # 97 % would have passed as whole
    assert "[WARN] The recording ended 0.10 s early" in out and "sdrbox:lost_s" not in about


def test_a_program_that_fails_is_heard(radio):
    about, out, err, _ = radio("rtlsdr", "2.4M", 1, code=3, STOP="1", SAY="Device is gone\n")
    assert err == "Device is gone\n" and "Saved" not in out
    assert about["core:sample_rate"] == 2.4e6  # what came before can still be read


def test_rtl_sdr_gets_a_number_of_samples_it_can_stop_at(radio):
    *_, calls = radio("rtlsdr", "2.048M", 8, STOP="1")  # 125 of its buffers, to the last byte
    assert "-n 16383999 " in calls
    _, out, _, calls = radio("rtlsdr", "2.4M", 900, code=1)
    assert "894 s at this rate at most" in out and len(calls.splitlines()) == 1


# The watcher in the script, on a made-up clock.
WATCH = re.search(r"WATCH <<'PY' .*?\n(.*?)\nPY\n", SCRIPT.read_text(encoding="utf-8"), re.S)[1]


def watched(seconds, rate=2.4e6, block=131072, ppm=0.0, late=lambda t: 0.0, gaps=(), hold=0.004):
    """What the watcher finds for a file that grows by the clock.

    late: how long the data waits at a time. gaps: (after this many seconds of
    signal, seconds lost)."""
    rng = random.Random(1)
    whole, gaps = int(seconds * rate), sorted(gaps)
    grown = []  # (time, samples in the file)
    for k in range(1, whole // block + 2):
        n = min(k * block, whole)
        at = 0.7 + k * block / rate * (1 + ppm * 1e-6)  # the radio needs a moment to start
        at += sum(lost for after, lost in gaps if after <= n / rate) + rng.uniform(0, hold)
        grown.append((max(at + late(n / rate), grown[-1][0] if grown else 0), n))
    now, i = [1000.0], [0]

    def stat(_path):
        while i[0] < len(grown) and grown[i[0]][0] + 1000 <= now[0]:
            i[0] += 1
        if not i[0]:
            raise FileNotFoundError
        return SimpleNamespace(st_size=grown[i[0] - 1][1] * 2)

    def ready(*_):
        now[0] += 0.02 * rng.uniform(1, 1.5)
        ended = now[0] > grown[-1][0] + 1000.9  # the program needs a moment to end
        return [0] if ended else [], [], []

    out = []
    fake = {
        "os": SimpleNamespace(stat=stat, read=lambda *_: b"", write=lambda *_: None),
        "select": SimpleNamespace(select=ready),
        "time": SimpleNamespace(monotonic=lambda: now[0]),
        "signal": SimpleNamespace(signal=lambda *_: None, SIGINT=2, SIGTERM=15, SIG_IGN=1),
        "sys": SimpleNamespace(argv=["-c", "file", "2", str(rate), str(seconds)]),
        "re": re,
    }
    code = WATCH.replace("import os, re, select, signal, sys, time\n", "", 1)
    exec(compile(code, "WATCH", "exec"), {**fake, "print": out.append})
    lost, overruns = out[0].split()
    assert overruns == "0"
    return float(lost)


@pytest.mark.parametrize("ppm", [-150, 0, 150])
@pytest.mark.parametrize("seconds", [1, 4, 30, 900])
def test_a_whole_recording_has_no_loss(seconds, ppm):
    assert watched(seconds, ppm=ppm) == 0
    # The disk is busy for 0.7 s, again and again, and everything is written in the end.
    busy = watched(seconds, ppm=ppm, late=lambda t: max(0.0, 0.7 - t % 7) if t < seconds - 2 else 0)
    assert busy == 0


@pytest.mark.parametrize(
    ("seconds", "gaps", "lost"),
    [
        (4, [(2, 0.3)], 0.3),
        (60, [(0.5, 0.2)], 0.2),
        (60, [(58, 0.2)], 0.2),
        (900, [(100, 0.15), (700, 0.8)], 0.95),
        # What the size of the file never told: 45 s of 15 minutes, in small pieces.
        (900, [(k, 0.05) for k in range(900)], 45),
    ],
)
def test_every_loss_is_measured(seconds, gaps, lost):
    assert watched(seconds, gaps=gaps) == pytest.approx(lost, abs=max(0.03, lost / 100))


def test_a_slow_rate_with_large_buffers_is_no_loss():
    assert watched(60, rate=250e3) == 0
    assert watched(60, rate=250e3, gaps=[(20, 2.0)]) == pytest.approx(2.0, abs=0.1)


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
    # Not 900 s, a whole pass: the script refuses that with less than 10 GB free in /tmp.
    cmd = [str(SCRIPT), "airspy", "137.9M", "2.5M", "60", "17", "meteor-m2-4"]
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


@pytest.mark.usefixtures("radio")  # its stand-ins
def test_a_recording_stopped_early_still_says_what_was_lost(tmp_path):
    """Half a second goes missing, and the recorder is stopped before its time."""
    env = {
        **os.environ,
        "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
        "FAKE_DIR": str(tmp_path / "bin"),
        "SDR_DATA": str(tmp_path / "data"),
        "SDRBOX_CONF": str(tmp_path / "none.conf"),
        "SDRBOX_LOG_DIR": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "MIN_FREE_GB": "0",
        "LOSE": "100:20",
    }
    cmd = [str(SCRIPT), "airspy", "137.9M", "2.5M", "8"]
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, start_new_session=True)
    time.sleep(6)
    os.killpg(proc.pid, signal.SIGTERM)
    proc.wait(20)
    (meta,) = (tmp_path / "data").rglob("*.sigmf-meta")
    lost = json.loads(meta.read_text())["global"]["sdrbox:lost_s"]
    assert lost == pytest.approx(20 * 65536 / 2.5e6, abs=0.15)
    assert not list(tmp_path.glob("tmp.*"))


def test_a_radio_that_does_not_open_leaves_no_description(slow, tmp_path):
    fake, start = slow
    (fake / "broken").touch()
    assert start().wait(20) != 0
    assert not list((tmp_path / "data").rglob("*.sigmf-*"))
