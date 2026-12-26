"""Lost samples reach the status, the metrics and the page. All of them made up."""

import sys
from pathlib import Path

import pytest
from helpers import PY, wait_for
from sdrbox.commands import Settings
from sdrbox.flowhealth import Watch
from sdrbox.inventory import SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.metrics import MetricsExtension
from sdrbox.processio import bounded_output_lines
from sdrbox.supervisor import Supervisor

from sdrbox import config as cfg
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
    sys.path.insert(0, str(ROOT))
    try:
        from sdrdsp.streamloss import Loss
    finally:
        sys.path.remove(str(ROOT))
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
