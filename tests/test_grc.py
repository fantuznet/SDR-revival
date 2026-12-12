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
    sys.path.insert(0, str(ROOT))
    from sdrdsp.testsignal import write_test_recording

    write_test_recording(tmp_path / "t", "nbfm", seconds=0.5, rate=2.4e6, offset=250e3)
    runner = tmp_path / "run.py"
    runner.write_text(f"""
import sys, threading
from gnuradio import audio, blocks, gr
audio.sink = lambda *a, **k: blocks.null_sink(gr.sizeof_float)   # no sound card here
sys.path.insert(0, {str(compiled)!r})
import play_sigmf_nbfm as m
from PyQt5 import Qt
app = Qt.QApplication([])
tb = m.play_sigmf_nbfm(infile={str(tmp_path / "t.sigmf-data")!r}, samp_rate=2.4e6, center=145e6)
tb.start()
Qt.QTimer.singleShot(1500, app.quit)
app.exec_()
tb.stop(); tb.wait()
print("ran", tb.realtime.nitems_written(0))
""")
    r = subprocess.run(
        [sys.executable, str(runner)], capture_output=True, text=True, env=env(), timeout=60
    )
    assert r.returncode == 0, r.stderr
    ran = int(r.stdout.split("ran")[1])
    assert ran > 1e6  # about 1.5 s of samples at 2.4 MS/s went through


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
