"""Channel metering and stale readings with a simulated GNU Radio probe."""

from types import SimpleNamespace

from sdrdsp.__main__ import _rx_meter


def test_meter_is_on_stderr_and_requires_new_samples(capsys):
    probe = SimpleNamespace(nitems_read=lambda port: probe.count)
    report = _rx_meter(SimpleNamespace(level=probe, level_db=lambda: probe.value))
    for count, value in (
        (0, -10),
        (100, -30.46),
        (100, -30.46),
        (200, -200),
        (300, float("nan")),
        (400, 0),
    ):
        probe.count, probe.value = count, value
        report()
    out = capsys.readouterr()
    assert not out.out
    assert out.err.splitlines() == [
        "  level unavailable",
        "  level  -30.5 dBFS",
        "  level unavailable",
        "  level unavailable",
        "  level unavailable",
        "  level    0.0 dBFS",
    ]


def test_missing_probe_does_not_interrupt_audio(capsys):
    _rx_meter(SimpleNamespace())()
    assert capsys.readouterr().err == "  level unavailable\n"
