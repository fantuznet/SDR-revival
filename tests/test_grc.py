"""Every .grc must compile with grcc; the playback one must also run (headless,
no sound card) and the TX ones must refuse before touching a radio."""

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FLOWGRAPHS = sorted((ROOT / "gnuradio" / "flowgraphs").glob("*.grc"))
GRCC = shutil.which("grcc")

needs_grcc = pytest.mark.skipif(GRCC is None, reason="grcc (GNU Radio Companion) not installed")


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


@needs_grcc
def test_all_flowgraphs_compile(compiled):
    built = {p.stem for p in compiled.glob("*.py")}
    assert built == {g.stem for g in FLOWGRAPHS}
    assert len(built) >= 9


# Budgets for the playback run (#121). Starting the interpreter, importing
# GNU Radio, numpy and PyQt5 and creating the Qt application (platform plugin,
# fonts) is cold-start work: on a freshly unpacked Windows bundle every DLL is
# loaded, and scanned, for the first time. One hosted-runner run exceeded a
# 60 s limit for the whole child that streamed for only 1.5 s, before stage
# timing existed. Running the graph is bounded by the graph itself (it quits
# after 10 s at most) plus stop/wait, so it gets a tight budget that still
# catches a hang in GNU Radio or Qt shutdown. A failure prints the timeline.
STARTUP_BUDGET = 300 if sys.platform == "win32" else 120
RUN_BUDGET = 60
STARTUP_STAGES = ("starting Python", "importing GNU Radio and Qt", "building the Qt playback graph")


def _stages(path):
    """Complete lines the playback child appended so far (it writes whole lines)."""
    text = path.read_text() if path.exists() else ""
    return [line for line in text.split("\n")[:-1] if line]


def run_with_stage_budgets(cmd, stage, startup_budget=None, run_budget=None):
    """Run cmd, which appends one line per stage to the file stage; fail the test
    when it stays too long in startup or in the run. Returns [(stage, seconds)]
    with the final line last. The child never outlives this call."""
    startup_budget = STARTUP_BUDGET if startup_budget is None else startup_budget
    run_budget = RUN_BUDGET if run_budget is None else run_budget
    t0 = time.monotonic()
    seen = [("starting Python", 0.0)]
    # stdout and stderr stay with pytest so native diagnostics survive a kill.
    proc = subprocess.Popen(cmd, env=env())
    try:
        while True:
            done = proc.poll() is not None
            now = time.monotonic() - t0
            for line in _stages(stage)[len(seen) - 1 :]:
                seen.append((line, now))
            if done:
                break
            current, since = seen[-1]
            if current in STARTUP_STAGES:
                over = now > startup_budget
            else:
                run_start = next(t for s, t in seen if s not in STARTUP_STAGES)
                over = now - run_start > run_budget
            if over:
                timeline = ", ".join(f"{s} at {t:.1f}s" for s, t in seen)
                pytest.fail(
                    f"Playback stalled in '{current}' for {now - since:.0f}s "
                    f"(startup budget {startup_budget}s, run budget {run_budget}s). "
                    f"Timeline: {timeline}"
                )
            time.sleep(0.2)
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=30)
    if proc.returncode != 0:
        seen.append((f"exit code {proc.returncode}", time.monotonic() - t0))
    return seen


@needs_grcc
def test_playback_flowgraph_runs_headless(compiled, tmp_path):
    from sdrdsp.testsignal import write_test_recording

    write_test_recording(tmp_path / "t", "nbfm", seconds=0.5, rate=2.4e6, offset=250e3)
    # Cross the end of the repeating recording (1.2 M samples), even on a busy
    # runner. The throttle paces the graph, so this is about 0.5 s of streaming.
    samples = 1_200_000
    stage = tmp_path / "stage"
    runner = tmp_path / "run.py"
    runner.write_text(f"""
import sys
def mark(text):
    with open({str(stage)!r}, "a") as f:
        f.write(text + "\\n")
mark("importing GNU Radio and Qt")
from gnuradio import audio, blocks, gr
audio.sink = lambda *a, **k: blocks.null_sink(gr.sizeof_float)   # no sound card here
sys.path.insert(0, {str(compiled)!r})
import play_sigmf_nbfm as m
from PyQt5 import Qt
mark("building the Qt playback graph")
app = Qt.QApplication([])
tb = m.play_sigmf_nbfm(infile={str(tmp_path / "t.sigmf-data")!r}, samp_rate=2.4e6, center=145e6)
def check_progress():
    if tb.realtime.nitems_written(0) > {samples}:
        app.quit()

timer = Qt.QTimer()
timer.timeout.connect(check_progress)
mark("starting the graph")
tb.start()
try:
    mark("waiting for samples")
    timer.start(100)
    Qt.QTimer.singleShot(10_000, app.quit)
    app.exec_()
finally:
    timer.stop()
    mark("stopping the graph")
    tb.stop()
    mark("waiting for graph shutdown")
    tb.wait()
mark(str(tb.realtime.nitems_written(0)))
""")
    seen = run_with_stage_budgets([sys.executable, str(runner)], stage)
    timeline = ", ".join(f"{s} at {t:.1f}s" for s, t in seen)
    result = seen[-1][0]
    assert result.isdecimal(), f"Playback failed: {timeline}"
    assert int(result) > samples, f"Only {result} samples played in 10 s: {timeline}"


@needs_grcc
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


STAND_IN = """
import sys, threading, time
from pathlib import Path
from gnuradio import blocks, gr, soapy

class Sink(gr.hier_block2):  # a radio that takes the samples in real time and notes its settings
    def __init__(self, *_args):
        super().__init__("radio", gr.io_signature(1, 1, 8), gr.io_signature(0, 0, 0))
        self.connect(self, blocks.throttle(8, 2e6), blocks.null_sink(8))
    def __getattr__(self, name):
        if not name.startswith("set_"):
            raise AttributeError(name)
        return lambda *args: print(name, *args, flush=True)

soapy.sink = Sink
sys.path.insert(0, {folder!r})
sys.argv = [{name!r}, "--dummy-load", "yes", *{args!r}]
import {name} as flowgraph
start = flowgraph.{name}.start
def move():  # as the dashboard does it: a new file in place of the old one, never half of one
    new = Path({place!r} + ".new")
    new.write_text({then!r})
    while True:
        try:
            return new.replace({place!r})
        except PermissionError:  # Windows, while somebody reads the old one
            time.sleep(0.01)
def started(tb, *args):
    print("on the air", flush=True)
    if {then!r}:
        threading.Timer(1.0, move).start()
    start(tb, *args)
flowgraph.{name}.start = started
began = time.monotonic()
flowgraph.main()
print("ended after", time.monotonic() - began)
"""


def on_a_stand_in(compiled, tmp_path, name, *args, then=""):
    """Run a TX flowgraph with a made-up radio, with `then` as the saved position after a second."""
    place, script = tmp_path / "location.yaml", tmp_path / "run.py"
    place.write_text("lat: 46.204\nlon: 6.143\n")  # Geneva
    script.write_text(
        STAND_IN.format(folder=str(compiled), name=name, args=args, then=then, place=str(place))
    )
    e = {**env(), "SDRBOX_LOCATION_FILE": str(place)}
    return subprocess.run(
        [sys.executable, str(script)], capture_output=True, text=True, env=e, timeout=120
    )


@needs_grcc
def test_the_bladerf_flowgraph_sends_with_the_gain_it_shows(compiled, tmp_path):
    """GNU Radio's bladeRF block makes 17 dB of -20: 37 dB more than asked for."""
    r = on_a_stand_in(compiled, tmp_path, "tx_bladerf_cw_test", "--carrier-s", "0.1")
    assert r.returncode == 0, r.stderr
    before = r.stdout.partition("on the air")[0].splitlines()
    assert [x for x in before if x.startswith("set_gain")][-1] == "set_gain 0 -20.0"
    assert "set_gain" not in r.stdout.partition("on the air")[2]
    r = on_a_stand_in(compiled, tmp_path, "tx_bladerf_cw_test", "--gain", "26")
    assert r.returncode != 0 and "-35..25 dB" in r.stderr and "on the air" not in r.stdout


@needs_grcc
@pytest.mark.parametrize("name", ["tx_hackrf_nbfm_test", "tx_bladerf_cw_test"])
def test_a_tx_flowgraph_stops_when_the_box_moves(compiled, tmp_path, name):
    como = "lat: 45.808\nlon: 9.085\n"
    r = on_a_stand_in(compiled, tmp_path, name, "--carrier-s", "60", then=como)
    assert r.returncode == 0, r.stderr
    assert "stopping: the saved position has changed" in r.stderr
    assert float(r.stdout.split()[-1]) < 30, r.stdout
    r = on_a_stand_in(compiled, tmp_path, name, "--carrier-s", "301")
    assert r.returncode != 0 and "longer than the 300 s limit" in r.stderr


# The stage-budget harness itself, with a plain Python child (no GNU Radio).
def _child(tmp_path, body):
    stage = tmp_path / "stage"
    script = tmp_path / "child.py"
    script.write_text(
        "import sys, time\n"
        "def mark(text):\n"
        f"    with open({str(stage)!r}, 'a') as f:\n"
        "        f.write(text + '\\n')\n" + body
    )
    return [sys.executable, str(script)], stage


def test_stage_budgets_allow_slow_startup(tmp_path):
    cmd, stage = _child(
        tmp_path,
        "mark('importing GNU Radio and Qt')\ntime.sleep(1.5)\n"
        "mark('starting the graph')\nmark('42')\n",
    )
    seen = run_with_stage_budgets(cmd, stage, startup_budget=30, run_budget=1)
    assert [s for s, _ in seen] == [
        "starting Python",
        "importing GNU Radio and Qt",
        "starting the graph",
        "42",
    ]
    assert seen[2][1] >= 1.4


def test_stage_budgets_fail_a_stalled_run_and_kill_it(tmp_path):
    cmd, stage = _child(
        tmp_path,
        "mark('importing GNU Radio and Qt')\nmark('waiting for graph shutdown')\n"
        "time.sleep(120)\nmark('never')\n",
    )
    t0 = time.monotonic()
    with pytest.raises(pytest.fail.Exception, match="stalled in 'waiting for graph shutdown'"):
        run_with_stage_budgets(cmd, stage, startup_budget=30, run_budget=1)
    assert time.monotonic() - t0 < 30
    time.sleep(0.5)
    assert "never" not in stage.read_text()


def test_stage_budgets_fail_a_stalled_startup(tmp_path):
    cmd, stage = _child(tmp_path, "mark('importing GNU Radio and Qt')\ntime.sleep(120)\n")
    with pytest.raises(pytest.fail.Exception, match="startup budget 1s"):
        run_with_stage_budgets(cmd, stage, startup_budget=1, run_budget=30)


def test_stage_budgets_report_a_crash(tmp_path):
    cmd, stage = _child(tmp_path, "mark('starting the graph')\nsys.exit(3)\n")
    seen = run_with_stage_budgets(cmd, stage, startup_budget=30, run_budget=30)
    assert seen[-1][0] == "exit code 3"
