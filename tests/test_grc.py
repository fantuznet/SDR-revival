"""Every .grc must compile with grcc; the playback one must also run (headless,
no sound card) and the TX ones must refuse before touching a radio."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FLOWGRAPHS = sorted((ROOT / "gnuradio" / "flowgraphs").glob("*.grc"))
GRCC = shutil.which("grcc")

pytestmark = pytest.mark.skipif(GRCC is None, reason="grcc (GNU Radio Companion) not installed")


def env():
    e = dict(os.environ, PYTHONPATH=str(ROOT), QT_QPA_PLATFORM="offscreen")
    return e


@pytest.fixture(scope="module")
def compiled(tmp_path_factory):
    out = tmp_path_factory.mktemp("grc")
    for grc in FLOWGRAPHS:
        r = subprocess.run(
            [sys.executable, GRCC, "-o", str(out), str(grc)],
            capture_output=True,
            text=True,
            env=env(),
            timeout=120,
        )
        assert r.returncode == 0, f"{grc.name}:\n{r.stdout}\n{r.stderr}"
    return out


def test_all_flowgraphs_compile(compiled):
    built = {p.stem for p in compiled.glob("*.py")}
    assert built == {g.stem for g in FLOWGRAPHS}
    assert len(built) >= 9


def test_playback_flowgraph_runs_headless(compiled, tmp_path):
    from sdrdsp.testsignal import write_test_recording

    write_test_recording(tmp_path / "t", "nbfm", seconds=0.5, rate=2.4e6, offset=250e3)
    # Cross the end of the repeating recording, even on a busy runner.
    samples = 1_200_000
    stage = tmp_path / "stage"
    stage.write_text("starting Python")
    runner = tmp_path / "run.py"
    runner.write_text(f"""
import sys
from pathlib import Path
stage = Path({str(stage)!r})
stage.write_text("importing GNU Radio and Qt")
from gnuradio import audio, blocks, gr
audio.sink = lambda *a, **k: blocks.null_sink(gr.sizeof_float)   # no sound card here
sys.path.insert(0, {str(compiled)!r})
import play_sigmf_nbfm as m
from PyQt5 import Qt
stage.write_text("building the Qt playback graph")
app = Qt.QApplication([])
tb = m.play_sigmf_nbfm(infile={str(tmp_path / "t.sigmf-data")!r}, samp_rate=2.4e6, center=145e6)
def check_progress():
    if tb.realtime.nitems_written(0) > {samples}:
        app.quit()

timer = Qt.QTimer()
timer.timeout.connect(check_progress)
stage.write_text("starting the graph")
tb.start()
try:
    stage.write_text("waiting for samples")
    timer.start(100)
    Qt.QTimer.singleShot(10_000, app.quit)
    app.exec_()
finally:
    timer.stop()
    stage.write_text("stopping the graph")
    tb.stop()
    stage.write_text("waiting for graph shutdown")
    tb.wait()
stage.write_text(str(tb.realtime.nitems_written(0)))
""")
    # The unpacked Windows bundle can exceed 60 s (#121). Leave stdout and
    # stderr with pytest so native diagnostics survive a forced termination.
    timeout = 120 if sys.platform == "win32" else 60
    try:
        r = subprocess.run([sys.executable, str(runner)], env=env(), timeout=timeout)
    except subprocess.TimeoutExpired:
        pytest.fail(
            f"Playback timed out after {timeout}s. Last stage or count: {stage.read_text()}"
        )
    result = stage.read_text()
    assert r.returncode == 0 and result.isdecimal(), f"Playback failed at {result}"
    assert int(result) > samples, f"Only {result} samples played in 10 s"


@pytest.mark.parametrize("name", ["tx_hackrf_nbfm_test", "tx_bladerf_cw_test"])
def test_tx_flowgraph_guards(compiled, name):
    py = compiled / f"{name}.py"
    r = subprocess.run(
        [sys.executable, str(py), "--freq", "98.5e6", "--dummy-load", "yes"],
        capture_output=True,
        text=True,
        env=env(),
        timeout=60,
    )
    assert r.returncode != 0 and "TxNotAllowed" in r.stderr
    r = subprocess.run(
        [sys.executable, str(py)], capture_output=True, text=True, env=env(), timeout=60
    )
    assert r.returncode != 0 and "dummy load" in r.stderr
