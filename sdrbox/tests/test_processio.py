import io
import subprocess
import types

import pytest
from helpers import PY
from sdrbox.processio import OutputLineTooLong, bounded_communicate, bounded_output_lines

from sdrbox import oscompat, processio


def test_bounded_lines_handles_chunks_final_line_and_invalid_utf8():
    stream = io.BytesIO(b"one\r\ntw\xffo\nfinal")
    assert list(bounded_output_lines(stream, maximum=16, chunk_size=3)) == [
        "one",
        "tw\ufffdo",
        "final",
    ]


def test_bounded_lines_strips_only_terminal_carriage_returns():
    stream = io.BytesIO(b"progress\rupdate\r\ntail\r")
    assert list(bounded_output_lines(stream, maximum=32, chunk_size=4)) == [
        "progress\rupdate",
        "tail",
    ]


def test_bounded_lines_rejects_unterminated_input_before_it_grows():
    with pytest.raises(OutputLineTooLong, match="exceeded 8 bytes"):
        list(bounded_output_lines(io.BytesIO(b"x" * 9), maximum=8, chunk_size=4))


def test_bounded_communicate_drains_both_pipes():
    code = "import os\nos.write(1, b'o' * 100000 + b'\\xff')\nos.write(2, b'e' * 100000)\n"
    proc = subprocess.Popen(
        [PY, "-c", code],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **oscompat.GROUP,
    )
    result = bounded_communicate(
        proc,
        5,
        stdout_limit=100_001,
        stderr_limit=100_000,
        stop=lambda: oscompat.signal_group(proc.pid, oscompat.SIGKILL),
    )
    assert result.returncode == 0 and result.error is None
    assert len(result.stdout) == 100_001 and result.stdout.endswith("\ufffd")
    assert result.stderr == "e" * 100_000


def test_bounded_communicate_kills_an_output_flood():
    proc = subprocess.Popen(
        [PY, "-c", "import os,time; os.write(1,b'x'*65536); time.sleep(60)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **oscompat.GROUP,
    )
    result = bounded_communicate(
        proc,
        5,
        stdout_limit=1024,
        stderr_limit=1024,
        stop=lambda: oscompat.signal_group(proc.pid, oscompat.SIGKILL),
    )
    assert result.error == "child stdout exceeded 1024 bytes"
    assert len(result.stdout.encode()) == 1024
    assert proc.poll() is not None


@pytest.mark.parametrize("stop_takes", [0, 10])
@pytest.mark.parametrize(
    ("limits", "said"),
    [
        ({"timeout": 0.1}, "child exceeded the 0.1-second limit"),
        ({"timeout": 0.1, "idle_timeout": 5}, "child exceeded the 0.1-second limit"),
        ({"timeout": None, "idle_timeout": 0.1}, "child wrote nothing for 0.1 seconds"),
        ({"timeout": 5, "idle_timeout": 0.1}, "child wrote nothing for 0.1 seconds"),
    ],
)
def test_the_limit_that_ran_out_is_named(monkeypatch, limits, said, stop_takes):
    """On Windows the clock moves in steps of 1/64 s, so a wait can end before it shows the limit."""
    now, stopped = 100.0, False

    class Silent:
        def wait(self, timeout):
            nonlocal now
            if stopped:
                return -9
            now += timeout
            raise subprocess.TimeoutExpired("silent", timeout)

    def stop():
        nonlocal now, stopped
        now, stopped = now + stop_takes, True

    clock = types.SimpleNamespace(monotonic=lambda: now // (1 / 64) / 64)
    monkeypatch.setattr(processio, "time", clock)
    result = bounded_communicate(Silent(), stdout_limit=1, stderr_limit=1, stop=stop, **limits)
    assert result.timed_out and result.returncode == -9
    assert result.error == said
