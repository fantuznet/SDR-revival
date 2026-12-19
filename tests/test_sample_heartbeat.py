"""Sample progress is independent of channel power, messages and meter refreshes."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from sdrdsp import __main__ as cli


def test_heartbeat_requires_all_channels_to_advance(capsys):
    a, b = SimpleNamespace(), SimpleNamespace()
    a.level = SimpleNamespace(nitems_read=lambda port: a.count)
    b.level = SimpleNamespace(nitems_read=lambda port: b.count)
    refreshes = []
    report = cli._with_heartbeat([a, b], lambda: refreshes.append(True))
    for a.count, b.count in ((0, 0), (1000, 50), (2000, 50), (3000, 50), (4000, 70)):
        report()
    out = capsys.readouterr()
    assert not out.out
    assert out.err.splitlines() == ["sdrdsp: sample progress"] * 2
    assert len(refreshes) == 5


def test_failed_probe_cannot_claim_progress(capsys):
    cli._with_heartbeat([SimpleNamespace()], None)()
    assert not capsys.readouterr().err


def test_rx_heartbeat_opt_in():
    parser = cli.build_parser()
    args = ["rx", "rtlsdr", "145M", "nbfm"]
    assert not parser.parse_args(args).heartbeat
    assert parser.parse_args([*args, "--heartbeat"]).heartbeat


@pytest.mark.parametrize("device,count", [("file:example.sigmf-meta", 1), ("rtlsdr", 65)])
def test_multi_heartbeat_rejects_replay_and_large_jobs(tmp_path, device, count):
    path = tmp_path / "receivers.toml"
    path.write_text(f'[[receiver]]\ndevice="{device}"\n' + "[[receiver.channel]]\n" * count)
    args = cli.build_parser().parse_args(["multi", str(path), "--heartbeat"])
    with pytest.raises(ValueError, match="heartbeat"):
        cli.cmd_multi(args)


def test_realtime_receiver_progress_without_decodes(tmp_path):
    pytest.importorskip("gnuradio.gr")
    from sdrdsp.testsignal import write_test_recording

    recording = write_test_recording(
        tmp_path / "rx", seconds=2.4, rate=240e3, center=145e6, offset=25e3
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "sdrdsp",
            "rx",
            f"file:{recording}",
            "145.025M",
            "nbfm",
            "--realtime",
            "--heartbeat",
            "--out",
            "null",
        ],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert "sdrdsp: sample progress" in result.stderr.splitlines()
    assert "sample progress" not in result.stdout
