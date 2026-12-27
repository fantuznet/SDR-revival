"""Lost samples reach the status, the metrics and the page. All of them made up."""

import json
import sys
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from helpers import PY, wait_for
from sdrbox.commands import Settings
from sdrbox.flowhealth import Watch
from sdrbox.inventory import SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.metrics import MetricsExtension
from sdrbox.processio import bounded_output_lines
from sdrbox.supervisor import MAX_LOG_LINE_CHARS, Supervisor

from sdrbox import config as cfg
from sdrbox import spectrum as sp
from sdrbox import streamloss

ROOT = Path(__file__).resolve().parents[2]
CONFIG = {
    "devices": {"rtl": {"match": {"driver": "rtlsdr", "serial": "1"}}},
    "stations": {"ism": {"device": "rtl", "run": "decoder", "decoder": "rtl_433",
                         "freq": "433.92M", "autostart": False}},
}  # fmt: skip
SAID = "sdrdsp: lost samples: {}since the start. A lower sample rate or another USB port helps."


# --- marks in a job's output ----------------------------------------------------


@pytest.mark.parametrize(
    ("line", "want"),
    [
        ("OOO", (3, "")),
        ('OO{"model": "x"}', (2, '{"model": "x"}')),  # rtl_433
        ("OsOOsOsdrdsp: sample progress", (2, "sdrdsp: sample progress")),  # GNU Radio
        ("0sO0sO", (2, "")),  # a bladeRF
        ("0O", (1, "")),
        ("Opened the radio", (0, "Opened the radio")),
        ("OK", (0, "OK")),
        ("0", (0, "0")),
        ("sdrdsp: sample progress", (0, "sdrdsp: sample progress")),
        ('{"O": 1}', (0, '{"O": 1}')),
        ("SOS", (0, "SOS")),
        ("", (0, "")),
    ],
)
def test_marks_come_off_and_nothing_else(line, want):
    assert streamloss.split(line) == want


def test_what_sdrdsp_says():
    assert streamloss.said(SAID.format("12 overflows, about 0.8 s of signal missing ")) == 12
    assert streamloss.said(SAID.format("1 overflow ")) == 1
    assert streamloss.said(SAID.format("about 0.8 s of signal missing ")) == 0
    assert streamloss.said("another line") is None


def test_the_line_sdrdsp_prints_is_the_line_read_here():
    pytest.importorskip("numpy")
    from sdrdsp.streamloss import Loss

    loss = Loss(1e6)
    loss.overflow(1.0, 7)
    assert streamloss.said(loss.text()) == 7


def test_marks_are_passed_on_without_waiting_for_the_end_of_the_line():
    class Pipe:
        def __init__(self, *chunks):
            self.chunks = list(chunks)

        def read(self, size):
            return self.chunks.pop(0) if self.chunks else b""

    def lines(*chunks, **kw):
        return list(bounded_output_lines(Pipe(*chunks), maximum=8, chunk_size=6, **kw))

    marks = {"marks": streamloss.MARK_BYTES}
    assert lines(b"OsO", b"OsO", b"ok\n", **marks) == ["OsO", "OsO", "ok"]
    assert lines(b"O", b"pen\n") == ["Open"]  # only where it is asked for
    assert lines(b"0", b"1\n", **marks) == ["01"]
    # A full read can end anywhere in a line: this one is not only marks.
    assert lines(b"ab\nOOO", b"pen\n", **marks) == ["ab", "OOOpen"]


@pytest.fixture
def box(tmp_path):
    settings = Settings(data_dir=tmp_path, sdrdsp_dir=ROOT, sdrdsp_python=sys.executable)
    m = Manager(cfg.parse(CONFIG), SimulatedBackend([{"driver": "rtlsdr", "serial": "1"}]), settings,
                supervisor=Supervisor(LeaseManager(), backoff=(0.05,)))  # fmt: skip
    metrics = MetricsExtension(m, data_dir=tmp_path, kernel_cmd=None, min_free_gb=0)
    metrics.attach(m)
    yield m, metrics
    m.shutdown()


def run_job(m, code, watch=None):
    argv = [PY, "-u", "-c", code]
    return m.supervisor.start("ism", "rtlsdr:1", argv, restart=False, flow_watch=watch)


def test_a_decode_behind_the_marks_is_not_lost(box):
    m, metrics = box
    job = run_job(m, "import sys, time\nw = sys.stderr.write\n"
                  "for _ in range(3): w('O'); sys.stderr.flush(); time.sleep(0.02)\n"
                  "print('{\"model\": \"door\"}')\n"
                  "w('OO'); sys.stderr.flush(); print('{\"model\": \"window\"}')\n")  # fmt: skip
    assert wait_for(lambda: job.state in ("finished", "failed"))
    assert [i["data"]["model"] for i in list(m.feed)] == ["door", "window"]
    assert metrics.overflows == {"ism": 5}
    log = ["mark" if x.startswith("O") else x for x in job.log]
    assert log.count("mark") <= 2  # a run of them is in the log once, however it was read


def test_a_long_run_of_marks_does_not_stop_the_decoder(box):
    m, metrics = box
    job = run_job(m, "import sys, time\n"
                  "for _ in range(20): sys.stderr.write('O' * 4000); sys.stderr.flush(); time.sleep(0.005)\n"
                  "print('{\"model\": \"door\"}')\n")  # fmt: skip
    assert wait_for(lambda: job.state in ("finished", "failed"))
    assert job.exit_code == 0 and len(m.feed) == 1 and metrics.overflows == {"ism": 80_000}


def test_marks_in_the_log_have_the_length_of_any_line(box):
    m, _ = box
    job = run_job(m, "import sys\nprint('O' * 20000)\nprint('done')\nprint('O' * 30000)\n")
    assert wait_for(lambda: job.state in ("finished", "failed"))
    assert "done" in job.log and max(map(len, job.log)) <= MAX_LOG_LINE_CHARS


def test_lost_samples_do_not_hide_the_heartbeat(box):
    m, metrics = box
    job = run_job(m, "import sys, time\n"
                  "for _ in range(16):\n"
                  "    sys.stderr.write('OsOsdrdsp: sample progress\\n'); time.sleep(0.25)\n",
                  Watch(3.0))  # fmt: skip
    assert wait_for(lambda: job.state in ("finished", "failed"), 20)
    assert not job.stalls and job.exit_code == 0 and metrics.overflows == {"ism": 16}


# --- counting ---------------------------------------------------------------------


def test_marks_and_words_about_the_same_loss_count_once(box):
    m, metrics = box

    def line(text):
        m.emit("line", station="ism", received=0.0, line=text)

    m.emit("lost", station="ism", count=2)
    line(SAID.format("2 overflows "))
    assert metrics.overflows == {"ism": 2}
    line(SAID.format("5 overflows "))  # a radio on another box: its marks stay there
    assert metrics.overflows == {"ism": 5}
    m.emit("lost", station="ism", count=1)
    line(SAID.format("1 overflow "))  # started again
    assert metrics.overflows == {"ism": 6}
    line(SAID.format("about 0.8 s of signal missing "))  # nobody counted it
    assert metrics.overflows == {"ism": 7}


def test_the_network_watch_counts_only_what_its_blocks_lost(box):
    """It throws samples away while it changes slices, and a mark from there costs nothing."""
    m, metrics = box

    def slice_with(overflows):
        m.publish("watch", {"watch": {"slice": "dmr:462M"}, "overflows": overflows})

    m.emit("lost", station="watch", count=2)  # before the first line nobody knows yet
    slice_with(1)
    assert metrics.overflows == {"watch": 2}
    m.emit("lost", station="watch", count=1)
    slice_with(1)
    assert metrics.overflows == {"watch": 2}  # between two blocks
    m.emit("lost", station="watch", count=1)
    m.emit("line", station="watch", received=0.0, line=SAID.format("2 overflows "))
    slice_with(1)  # its count is from before the block was decoded
    slice_with(2)
    assert metrics.overflows == {"watch": 3}
    slice_with(0)  # started again
    slice_with(1)
    assert metrics.overflows == {"watch": 4}
    m.publish("other", {"watch": "me", "overflows": 5})  # no line of the watch
    assert metrics.overflows == {"watch": 4}


# --- the live spectrum -----------------------------------------------------------


@pytest.fixture
def lossy(box, monkeypatch):
    """The real `sdrdsp spectrum` on a made-up radio that loses 0.41 s after each 0.41 s."""
    m, metrics = box
    monkeypatch.setenv("LOSSY_RADIO", "60:60")
    ext = sp.SpectrumExtension(m, linger=0.2, simulate=False)
    monkeypatch.setattr(ext, "_base", lambda: [PY, "-c", LAUNCH, "spectrum"])
    ext.attach(m)
    yield m, metrics, ext
    ext.stop()


LAUNCH = (
    f"import sys; sys.path[:0] = [{str(ROOT)!r}, {str(ROOT / 'tests/fixtures/lossy_radio')!r}]; "
    "from sdrdsp.__main__ import main; main()"
)


def test_a_lossy_radio_from_the_driver_to_the_status(lossy):
    pytest.importorskip("numpy")
    _m, metrics, ext = lossy
    began = time.time()
    feed, viewer = ext.open("device:rtl", {"freq": "100M", "rate": "2.4M"})
    assert wait_for(lambda: feed.lost.get("overflows", 0) >= 2, 30), feed.done
    now = ext.status()["feeds"][0]
    assert now["overflows"] >= 2 and 0.3 < now["lost_s"] < 0.6 * now["overflows"]
    assert began < now["lost_since"] < now["lost_last"] <= time.time() + 0.2
    rows = []
    while item := viewer.get(0):
        rows.append(json.loads(item[1]))
    assert rows[-1]["overflows"] >= 2 and rows[-1]["lost_first_t"] < rows[-1]["lost_last_t"]
    assert wait_for(lambda: metrics.overflows.get("spectrum view", 0) >= 2)
    assert metrics.status()["overflows"].keys() == {"spectrum view"}
    warned = next(r for r in metrics.health() if r.check == "dropped samples")
    assert (warned.device, warned.status) == ("spectrum view", "WARN")
    assert 'sdrbox_stream_overflows_total{station="spectrum view"}' in metrics.render()
    ext.close(feed, viewer)


def fake_feed(box, rows, after=None):
    """A feed whose child prints these rows, once the file `after` is there."""
    lines = [{"type": "start", "frequency": 1e8, "sample_rate": 2.4e6, "bins": 4, "fps": 10}]
    lines += [{"type": "row", "min_db": -90, "max_db": -20, "data": "AAAA", **r} for r in rows]
    text = "\n".join(map(json.dumps, lines))
    ext = sp.SpectrumExtension(box[0], linger=0.2, simulate=False)
    child = (
        f"import os, time\nwhile {after and str(after)!r} and not os.path.exists({str(after)!r}):"
    )
    child += f" time.sleep(0.01)\nprint({text!r}, flush=True)\ntime.sleep(30)"
    ext._base = lambda: [PY, "-c", child]
    return ext


def test_the_stream_and_the_status_say_what_was_lost(box, tmp_path):
    ext = fake_feed(box, [{"t": 1.0, "overflows": 0}, {"t": 2.0, "overflows": 3, "lost_s": 1.25,
                                                       "lost_first_t": 1.2, "lost_last_t": 1.9}],
                    tmp_path / "go")  # fmt: skip
    app = FastAPI()
    ext.routes(app)
    try:
        with TestClient(app) as client:
            feed, viewer = ext.open("device:rtl", {})
            (tmp_path / "go").touch()  # a page that comes later misses the rows before it
            assert wait_for(lambda: feed.rows == 2)
            status = client.get("/api/spectrum").json()["feeds"][0]
            assert status["overflows"] == 3 and status["lost_s"] == 1.25
            assert status["lost_last"] - status["lost_since"] == pytest.approx(0.7, abs=0.11)
            seen = [viewer.get(1) for _ in range(3)]
            assert json.loads(seen[2][1])["overflows"] == 3
            assert box[1].overflows == {"spectrum view": 3}
            ext.close(feed, viewer)
    finally:
        ext.stop()


@pytest.mark.parametrize(
    "row",
    [{"overflows": None}, {"overflows": -1}, {"overflows": "7"}, {"overflows": True},
     {"overflows": 2, "lost_first_t": "x"}, {"overflows": 2, "lost_first_t": 1e999}, {}],
)  # fmt: skip
def test_a_row_that_says_nonsense_ends_nothing(box, row):
    ext = fake_feed(box, [{"t": 1.0, **row}, {"t": 2.0}])
    try:
        feed, viewer = ext.open("device:rtl", {})
        assert wait_for(lambda: feed.rows == 2) and feed.done is None
        assert feed.lost in ({}, {"overflows": 2})
        json.dumps(ext.status(), allow_nan=False)
        ext.close(feed, viewer)
    finally:
        ext.stop()
