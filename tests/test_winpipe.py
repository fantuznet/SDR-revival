"""Samples to a Windows decoder through a named pipe (sdrdsp/winpipe.py)."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from sdrdsp import winpipe

ROOT = Path(__file__).resolve().parent.parent
WINDOWS_ONLY = pytest.mark.skipif(sys.platform != "win32", reason="Windows named pipes")
# Every byte value, and the two that a text stream loses: 0x1A (its end) and 0x0D 0x0A.
SAMPLES = bytes(range(256)) * 4096 + b"\x1a\r\n" * 1000


def test_the_name_goes_where_the_decoder_wants_its_file():
    argv = ["rtl_433", "-r", "cs16:@samples@", "-s", "250000"]
    assert winpipe.command_line(argv, "//./pipe/x")[2] == "cs16://./pipe/x"


@pytest.mark.parametrize("argv", [["rtl_433", "-r", "cs16:-"], ["x", "@samples@", "@samples@"], []])
def test_a_command_without_one_place_for_the_samples_is_refused(argv):
    with pytest.raises(ValueError, match="@samples@"):
        winpipe.command_line(argv, "//./pipe/x")


def test_the_name_holds_nothing_rtl_433_reads_as_a_format_or_a_frequency():
    names = {winpipe.pipe_name() for _ in range(50)}
    assert len(names) == 50
    for name in names:
        word = name.removeprefix("//./pipe/")
        assert word.isalnum() and word.startswith("sdrboxsamples") and "\\" not in name


def test_copy_passes_every_byte_and_ends_with_the_source(tmp_path):
    (tmp_path / "in").write_bytes(SAMPLES)
    binary = getattr(os, "O_BINARY", 0)
    source = os.open(tmp_path / "in", os.O_RDONLY | binary)
    sink = os.open(tmp_path / "out", os.O_WRONLY | os.O_CREAT | binary)
    try:
        assert winpipe.copy(source, sink) == len(SAMPLES)
    finally:
        os.close(source)
        os.close(sink)
    assert (tmp_path / "out").read_bytes() == SAMPLES


def test_copy_stops_when_the_reader_is_gone():
    source, feed = os.pipe()
    reader, sink = os.pipe()
    os.write(feed, b"x" * 100)
    os.close(reader)
    try:
        assert winpipe.copy(source, sink) == 0
    finally:
        for fd in (source, feed, sink):
            os.close(fd)


@pytest.mark.skipif(sys.platform == "win32", reason="refused everywhere else")
def test_elsewhere_it_says_a_plain_pipe_works(capsys):
    assert winpipe.main(["rtl_433", "-r", "cs16:@samples@"]) == 2
    assert "Windows" in capsys.readouterr().err


def _through(code: str, data: bytes = b"", **kw) -> subprocess.CompletedProcess:
    """`data | winpipe python -c code <name>`: python stands in for the decoder."""
    argv = [sys.executable, "-m", "sdrdsp.winpipe", sys.executable, "-c", code, "@samples@"]
    return subprocess.run(argv, input=data, capture_output=True, cwd=ROOT, timeout=60, **kw)


@WINDOWS_ONLY
def test_every_byte_arrives_and_the_end_too():
    code = (
        "import hashlib, sys; d = open(sys.argv[1], 'rb').read(); "
        "print(len(d), hashlib.sha256(d).hexdigest())"
    )
    import hashlib

    p = _through(code, SAMPLES)
    assert p.returncode == 0, p.stderr
    assert p.stdout.decode().split() == [str(len(SAMPLES)), hashlib.sha256(SAMPLES).hexdigest()]


@WINDOWS_ONLY
def test_the_decoders_exit_code_comes_back_even_if_it_never_reads():
    assert _through("import sys; sys.exit(7)").returncode == 7
    # and when it stops in the middle of the samples
    p = _through("import sys; open(sys.argv[1], 'rb').read(10); sys.exit(5)", SAMPLES * 4)
    assert p.returncode == 5, p.stderr


@WINDOWS_ONLY
def test_a_missing_decoder_is_named():
    argv = [sys.executable, "-m", "sdrdsp.winpipe", "no-such-decoder.exe", "@samples@"]
    p = subprocess.run(argv, input=b"", capture_output=True, cwd=ROOT, timeout=60)
    assert p.returncode == 127 and b"no-such-decoder.exe" in p.stderr


def test_the_runtime_is_told_that_output_goes_to_a_screen():
    files = winpipe.open_files([4, 8, 12])
    assert files[:4] == b"\x03\0\0\0" and len(files) == 4 + 3 + 3 * 8
    assert [bool(f & winpipe.FDEV) for f in files[4:7]] == [False, True, True]
    assert all(f & winpipe.FOPEN for f in files[4:7])
    assert files[7:] == b"".join(h.to_bytes(8, "little") for h in (4, 8, 12))


@WINDOWS_ONLY
def test_a_line_arrives_while_the_decoder_still_runs():
    """Dire Wolf kept a packet back until 4 KB had come together."""
    code = "import sys; print('packet'); d = sys.stdin.buffer.read(); print(len(d)); sys.exit(3)"
    argv = [sys.executable, "-m", "sdrdsp.winpipe", "--lines", sys.executable, "-c", code]
    p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=ROOT)
    try:
        # Its input is still open here, so without the screen this would wait.
        assert p.stdout.readline().split() == [b"packet"]
        rest, _ = p.communicate(b"\x1a\r\n" * 1000, timeout=60)
        assert rest.split() == [b"3000"] and p.returncode == 3
    finally:
        p.kill()


@WINDOWS_ONLY
def test_a_missing_decoder_is_named_with_lines_too():
    argv = [sys.executable, "-m", "sdrdsp.winpipe", "--lines", "no-such-decoder.exe"]
    p = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, cwd=ROOT, timeout=60)
    assert p.returncode == 127 and b"no-such-decoder.exe" in p.stderr
