"""A Linux peer may collect one fixed slice but cannot command the transmitter."""

import os
import select
import socket
import struct
import subprocess
import sys
import time
from argparse import Namespace

import pytest

from sdrdsp import edge_iq as edge
from sdrdsp.__main__ import build_parser

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or sys.byteorder != "little", reason="Linux edge nodes"
)


def args(**kwargs):
    return Namespace(
        **{
            "device": "rtlsdr:serial=007",
            "freq": 162e6,
            "channel": 48e3,
            "seconds": 1,
            "ppm": 0,
            "simulate": False,
            "station": "test",
            "reader_uid": os.geteuid(),
            **kwargs,
        }
    )


def test_tone_cli_exits_reuses_slot_and_carries_only_iq(monkeypatch):
    command = [sys.executable, "-m", "sdrdsp", "edge-iq"]
    uid = str(os.geteuid())
    name = f"test{os.getpid()}"
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "ignored remote arguments")
    with subprocess.Popen(
        [
            *command,
            "serve",
            name,
            "--simulate",
            "--reader-uid",
            uid,
            "--freq",
            "162M",
            "--channel",
            "48k",
            "--seconds",
            "1",
        ],
        stdout=subprocess.PIPE,
    ) as proc:
        try:
            assert select.select([proc.stdout], [], [], 10)[0]
            assert b"Waiting" in proc.stdout.readline()
            with pytest.raises(OSError):
                edge.serve(args(station="second", simulate=True))
            stream = subprocess.run(
                [*command, "read", name, "--owner-uid", uid],
                capture_output=True,
                check=True,
                timeout=12,
            )
            assert (
                stream.stdout == struct.pack("<8h", 8192, 0, 0, 8192, -8192, 0, 0, -8192) * 12_000
            )
            assert b"48000 S/s" in stream.stderr
            assert proc.wait(timeout=4) == 0
        finally:
            if proc.poll() is None:
                proc.kill()
    monkeypatch.setattr(edge, "CONNECT_SECONDS", 0.02)
    with pytest.raises(TimeoutError):
        edge.serve(args(station=name, simulate=True))


def test_reader_uid_is_checked_before_starting_capture(monkeypatch):
    monkeypatch.setattr(edge, "MAX_CONNECTIONS", 1)
    monkeypatch.setattr(edge, "_peer", lambda _: os.geteuid() + 1)
    monkeypatch.setattr(edge, "_samples", lambda *_: pytest.fail("opened producer"))
    accept = socket.socket.accept
    with socket.socket(socket.AF_UNIX) as peer:

        def connect(listener):
            peer.connect(listener.getsockname())
            return accept(listener)

        monkeypatch.setattr(socket.socket, "accept", connect)
        with pytest.raises(ValueError, match="reader UID"):
            edge.serve(args())
        assert peer.recv(32) == b""


def test_station_uid_checked_before_writing_samples(monkeypatch):
    with socket.socket(socket.AF_UNIX) as listener:
        uid = os.geteuid() + 1
        name = f"test{os.getpid()}"
        listener.bind(edge._address(uid, name))
        listener.listen(1)
        monkeypatch.setattr(os, "isatty", lambda _: False)
        with pytest.raises(ValueError, match="station owner"):
            edge.read(Namespace(station=name, owner_uid=uid))


def test_reader_refuses_settings_and_missing_uid():
    parser = build_parser()
    for words in (
        [],
        ["--owner-uid", "42", "--freq", "1M"],
        ["--owner-uid", "42", "--device", "rtlsdr"],
    ):
        with pytest.raises(SystemExit):
            parser.parse_args(["edge-iq", "read", "test", *words])


@pytest.mark.parametrize(
    "device",
    [
        "airspy",
        "file:serial=123",
        "rtlsdr:serial=7,remote=host",
        "remote:serial=7",
        "hackrf:serial=a=b",
    ],
)
def test_exact_local_selector(device):
    with pytest.raises(ValueError):
        edge._worker_args(args(device=device), 9)


def test_worker_is_a_fixed_receive_command():
    for family, key in (("airspy", "biastee"), ("hackrf", "bias_tx")):
        cmd = edge._worker_args(args(device=f"{family}:serial=008"), 9)
        assert cmd[:5] == [sys.executable, "-m", "sdrdsp", "iq", f"{family}:serial=008"]
        assert "--out" in cmd and "fd:9" in cmd
        assert cmd[-2:] == ["--setting", key + "=false"]
        assert cmd[cmd.index("--rate") + 1] == ("native" if family == "airspy" else "2000000")
    with pytest.raises(ValueError):
        edge._worker_args(args(ppm=float("nan")), 3)


@pytest.mark.parametrize(
    "fields",
    [
        (0, 48000, 1),
        (144e6, 192001, 1),
        (144e6, 48000, 0),
        (144e6, 48000, 301),
        (144e6, 576000, 117),
    ],
)
def test_budget(fields):
    with pytest.raises(ValueError):
        edge._budget(*fields)


def test_partial_stream_and_stalled_output_are_errors(monkeypatch):
    left, right = socket.socketpair()
    r, w = os.pipe()
    try:
        with left, right:
            left.sendall(edge.HEADER.pack(edge.MAGIC, 144_800_000, 48_000, 1) + b"short")
            left.shutdown(socket.SHUT_WR)
            with pytest.raises(ValueError, match="incomplete"):
                edge._copy(right, w)
        os.set_blocking(w, False)
        with pytest.raises(BlockingIOError):
            while True:
                os.write(w, bytes(4096))
        os.set_blocking(w, True)
        monkeypatch.setattr(edge, "STALL_SECONDS", 0.025)
        left, right = socket.socketpair()
        with left, right:
            left.sendall(edge.HEADER.pack(edge.MAGIC, 144_800_000, 48_000, 1) + b"sample")
            with pytest.raises(TimeoutError, match="output stalled"):
                edge._copy(right, w)
        assert os.get_blocking(w)
    finally:
        os.close(r)
        os.close(w)


@pytest.mark.parametrize("fault", ["short", "overflow", "stall", "disconnect", "ok"])
def test_producer_error_and_cancellation_reap_worker(fault, monkeypatch):
    started = []
    popen = subprocess.Popen

    def worker(cmd, **kwargs):
        fd = kwargs["pass_fds"][0]
        assert cmd[3] == "iq"
        count = {"short": 3, "overflow": 5, "ok": 4}.get(fault)
        script = (
            f"import os; os.write({fd}, bytes({count}))" if count else "import time; time.sleep(20)"
        )
        p = popen([sys.executable, "-c", script], **kwargs)
        started.append(p)
        return p

    monkeypatch.setattr(subprocess, "Popen", worker)
    if fault == "stall":
        monkeypatch.setattr(edge, "FIRST_SECONDS", 0.05)
    left, right = socket.socketpair()
    with left, right:
        if fault == "disconnect":
            left.close()
        blocks = edge._samples(args(), right, 4, time.monotonic() + 5)
        if fault == "ok":
            assert b"".join(blocks) == bytes(4)
        else:
            with pytest.raises(TimeoutError if fault == "stall" else ValueError):
                list(blocks)
        assert started[0].poll() is not None


def test_exact_size_without_completion_marker_is_failure(monkeypatch):
    monkeypatch.setattr(edge, "_budget", lambda *args: 8)
    left, right = socket.socketpair()
    with left, right, open(os.devnull, "wb") as sink:
        header = edge.HEADER.pack(edge.MAGIC, 162_000_000, 48_000, 1)
        left.sendall(header + bytes(8))
        left.shutdown(socket.SHUT_WR)
        with pytest.raises(ValueError, match="did not confirm"):
            edge._copy(right, sink.fileno())


def test_real_iq_worker_pipe_on_generated_recording(tmp_path, monkeypatch):
    pytest.importorskip("gnuradio.gr")
    from sdrdsp import sigmf_io

    base = tmp_path / "tone"
    sigmf_io.write_meta(base, "ci16_le", 48_000, 162_000_000)
    data = struct.pack("<8h", 8192, 0, 0, 8192, -8192, 0, 0, -8192) * 12_000
    sigmf_io.paths(base)[0].write_bytes(data)
    argv = edge._worker_args

    def replay(settings, fd):
        cmd = argv(settings, fd)
        cmd[4] = f"file:{base}"
        return cmd

    monkeypatch.setattr(edge, "_worker_args", replay)
    left, right = socket.socketpair()
    with left, right:
        raw = b"".join(edge._samples(args(), right, len(data), time.monotonic() + 20))
        assert len(raw) == len(data)
        assert struct.unpack("<h", raw[:2])[0] > 8000
