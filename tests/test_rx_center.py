"""One channel is received beside the constant of the radio, not under it (issue 625)."""

from types import SimpleNamespace

import pytest

from sdrdsp.__main__ import _center
from sdrdsp.devices import parse_spec


class Opened(Exception):
    pass


def center(device, freq=98.9e6, rate=None, width=200e3, told=None):
    return _center(SimpleNamespace(center=told), parse_spec(device), freq, rate, width)


@pytest.mark.parametrize("device", ["hackrf", "bladerf"])
@pytest.mark.parametrize("width", [9e3, 13e3, 200e3])
def test_the_constant_stays_outside_the_channel(device, width):
    away = abs(center(device, width=width) - 98.9e6)
    assert width / 2 < away < 1e6


def test_a_radio_without_a_constant_and_a_recording_stay_on_the_frequency():
    assert center("airspy") == 98.9e6
    assert center("file:x.sigmf-meta") == 98.9e6


def test_what_was_asked_for_wins():
    assert center("hackrf", told="98.5M") == 98.5e6


@pytest.mark.parametrize(
    "command", [["rx", "hackrf", "98.9M", "wbfm"], ["iq", "hackrf", "98.9M", "--channel", "200k"]]
)
def test_the_commands_open_the_radio_there(command, monkeypatch):
    pytest.importorskip("gnuradio")
    from sdrdsp import __main__, sources

    asked = {}

    def open_source(spec, **options):
        asked.update(options)
        raise Opened

    monkeypatch.setattr(sources, "open_source", open_source)
    monkeypatch.setattr("sdrdsp.sinks.fd_number", lambda out: 1)
    monkeypatch.setattr("sdrdsp.sinks.sample_fd", lambda fd: fd)
    with pytest.raises(Opened):
        __main__.main(command)
    assert asked["freq"] == 99.1e6
    assert asked["used"] == 600e3  # the channel and the way to it, both sides
