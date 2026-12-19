"""/etc/sdr-box.conf is read by scripts/lib.sh and by the controller alike."""

import shutil
import subprocess
from pathlib import Path

import pytest
from sdrbox.paths import native

from sdrbox import boxconf, clean, storage, wear

LIB_SH = Path(__file__).resolve().parents[2] / "scripts" / "lib.sh"

# raw value text after '=' -> what lib.sh makes of it (None: lib.sh refuses it)
VALUES = [
    ("/data", "/data"),
    ("  /data  ", "/data"),
    ("/data   # big disk", "/data"),
    ("/data\t#tab comment", "/data"),
    ("/da#ta", "/da#ta"),
    ("/data#x # y", "/data#x"),
    ("", ""),
    ("   ", ""),
    ("'/my data'", "/my data"),
    ('"/my data"  # note', "/my data"),
    ('"a#b"#c', "a#b"),
    ("'it\"s'", 'it"s'),
    ("''", ""),
    ("'/x' trailing", None),
    ("'unterminated", None),
    ("/my data", None),
    ("/a #b #c", None),
    ("ab'c", None),
    ("$(reboot)", None),
    ("'${HOME}'", None),
    ("`id`", None),
    ("$[1+1]", None),
    ("$HOME", "$HOME"),
]


def _python(raw):
    try:
        return boxconf.parse_value(raw)
    except ValueError:
        return None


@pytest.mark.parametrize("raw, expected", VALUES)
def test_value_grammar(raw, expected):
    assert _python(raw) == expected


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_values_match_lib_sh_exactly():
    """The table above is what lib.sh itself returns (differential check)."""
    for raw, expected in VALUES:
        res = subprocess.run(
            ["bash", "-c", 'source "$1"; _sdr_box_conf_value f 1 "$2"', "_", str(LIB_SH), raw],
            capture_output=True,
            text=True,
            check=False,
        )
        got = res.stdout if res.returncode == 0 else None
        assert got == expected == _python(raw), raw


def test_lines_and_last_one_wins():
    text = (
        "# comment\n"
        "\n"
        "   # indented comment\n"
        "SDR_DATA = /first\r\n"
        "MIN_FREE_GB=5\n"
        "SDR_DATA=/second   # wins\n"
    )
    assert boxconf.parse(text) == {"SDR_DATA": "/second", "MIN_FREE_GB": "5"}


@pytest.mark.parametrize("line", ["lower=1", "1ABC=2", "NOEQUALS", "export SDR_DATA=/x"])
def test_bad_names_are_refused(line):
    with pytest.raises(boxconf.ConfError, match=":1: expected NAME=value"):
        boxconf.parse(line + "\n", "c")


def test_reader_skips_only_bad_lines(tmp_path):
    conf = tmp_path / "sdr-box.conf"
    conf.write_text("SDR_DATA=/data   # big disk\nSDR_OFFLOAD=$(x)\nbad line\nMIN_FREE_GB=3\n")
    assert boxconf.values(conf) == {"SDR_DATA": "/data", "MIN_FREE_GB": "3"}
    assert boxconf.values(tmp_path / "missing") == {}


def test_oversized_file_is_ignored(tmp_path):
    conf = tmp_path / "sdr-box.conf"
    conf.write_text("SDR_DATA=/data\n" + "#" * boxconf.MAX_CONF_BYTES)
    assert boxconf.values(conf) == {}


def test_storage_and_wear_use_the_same_parser(tmp_path):
    conf = tmp_path / "sdr-box.conf"
    # Before: storage took the first value with its comment, wear needed KEY= without spaces.
    conf.write_text(
        "SDR_DATA=/old\nSDR_DATA=/data   # big disk\nSDR_OFFLOAD = 0\nMIN_FREE_GB = 2 # small\n"
    )
    assert storage.data_dir(conf) == native("/data")
    assert wear.conf_value("SDR_OFFLOAD", "auto", conf) == "0"
    assert wear.offload_enabled("sd", conf) is False
    assert clean.min_free_bytes(10**12, conf) == 2 * 10**9


@pytest.mark.parametrize("raw", ["relative", "'/with space'", "/bad*char", ""])
def test_data_dir_needs_the_path_lib_sh_accepts(tmp_path, raw):
    conf = tmp_path / "sdr-box.conf"
    conf.write_text(f"SDR_DATA={raw}\n")
    assert boxconf.data_dir(conf) == native(boxconf.DEFAULT_DATA)


@pytest.mark.parametrize("raw", ["2.5", "-1", "+3", "nan", "2e1", "１２", ""])
def test_invalid_min_free_gb_ignores_only_the_bad_line(tmp_path, raw):
    conf = tmp_path / "sdr-box.conf"
    conf.write_text(f"MIN_FREE_GB=3\nMIN_FREE_GB={raw}\n", encoding="utf-8")
    with pytest.raises(boxconf.ConfError, match="MIN_FREE_GB must be a non-negative integer"):
        boxconf.parse(conf.read_text(encoding="utf-8"))
    assert clean.min_free_bytes(10**12, conf) == 3 * 10**9


def test_defaults_follow_sdr_data(tmp_path, monkeypatch):
    """Stations, health and the tools write where SDR_DATA points, not /srv/sdr."""
    import argparse

    from sdrbox import commands, metrics, tdoa

    conf = tmp_path / "sdr-box.conf"
    conf.write_text("SDR_DATA=/mnt/big   # the USB disk\n")
    monkeypatch.setattr(boxconf, "BOX_CONF", conf)
    assert commands.Settings().data_dir == native("/mnt/big")
    assert commands.Settings(data_dir=tmp_path).data_dir == tmp_path  # explicit wins
    assert metrics.MetricsExtension(None, kernel_cmd=None).data_dir == native("/mnt/big")
    assert metrics.MetricsExtension(None, data_dir=tmp_path, kernel_cmd=None).data_dir == tmp_path

    class M:
        settings = commands.Settings(data_dir=tmp_path / "from-settings")

    ext = metrics.make_extension(argparse.Namespace(kernel_log_cmd=""), None, M())
    assert ext.data_dir == tmp_path / "from-settings"
    ext = metrics.make_extension(argparse.Namespace(kernel_log_cmd=""), None, object())
    assert ext.data_dir == native("/mnt/big")
    p = argparse.ArgumentParser()
    tdoa.add_commands(p.add_subparsers())
    assert p.parse_args(["tdoa", "run"]).data_dir is None  # resolved from SDR_DATA when run
    # Nothing reads the file at import time: a later change is seen.
    conf.write_text("SDR_DATA=/mnt/other\n")
    assert commands.Settings().data_dir == native("/mnt/other")
