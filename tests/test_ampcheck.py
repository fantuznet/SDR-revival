"""sdrdsp ampcheck: does a HackRF's receive amplifier still work? (issue 428)"""

import json

import numpy as np
import pytest

from sdrdsp import ampcheck, streamloss

FM = [89e6, 91e6, 93e6]


@pytest.mark.parametrize(
    ("amp_db", "want"),
    [(11.0, "works"), (7.0, "works"), (0.0, "unclear"), (-4.0, "unclear"), (-27.0, "broken")],
)
def test_the_verdict_on_a_made_up_radio(amp_db, want):
    radio = ampcheck.SimHackRF(amp_db)
    got = ampcheck.check(radio, FM)
    assert got["verdict"] == want
    # A broken amplifier takes a signal down to the radio's own noise, not further.
    assert got["change_db"] == pytest.approx(amp_db, abs=3.0)
    assert len(got["signals"]) >= 6
    for s in got["signals"]:
        assert s["freq"] % 800_000 == 0  # where the made-up stations are
    assert radio.stages["AMP"] == 0  # never left on


def test_the_amplifier_is_off_and_on_twice_with_the_same_gain():
    radio = ampcheck.SimHackRF()
    ampcheck.listen(radio, [98e6], {"LNA": 8, "VGA": 16})
    assert [s["AMP"] for s in radio.log] == [0, 14, 0, 14]
    assert {(s["LNA"], s["VGA"]) for s in radio.log} == {(8, 16)}


def test_weak_stations_get_more_gain():
    radio = ampcheck.SimHackRF(level_db=-84.0)
    assert ampcheck.check(radio, FM)["verdict"] == "works"
    assert max(s["LNA"] for s in radio.log) > 8


def test_no_antenna_gives_no_verdict():
    got = ampcheck.check(ampcheck.SimHackRF(level_db=-200.0), FM)
    assert got["verdict"] == "unclear" and got["change_db"] is None
    assert got["text"].startswith("No verdict: only 0 steady signals")


def test_overload_with_a_good_amplifier_is_no_broken_one():
    """Signals that clip look weaker than they are."""
    radio = ampcheck.SimHackRF(level_db=-18.0)
    got = ampcheck.check(radio, FM)
    assert got["verdict"] == "unclear" and "overload" in got["text"]


def test_a_signal_that_comes_and_goes_does_not_count():
    class Burst(ampcheck.SimHackRF):
        def grab(self, seconds):
            self.level_db = -110.0 if len(self.log) == 1 else -70.0  # the first time without
            return super().grab(seconds)

    assert ampcheck.listen(Burst(-27.0), [98e6], ampcheck.GAINS[0]) == ([], 0)


@pytest.mark.parametrize("failure", ["silence", "partial", "nan", "interrupt", "overflow"])
def test_lost_samples_during_the_on_capture_cannot_condemn_the_amplifier(failure):
    class Lost(ampcheck.SimHackRF):
        def grab(self, seconds):
            samples = super().grab(seconds)
            if self.stages["AMP"]:
                if failure == "interrupt":
                    raise KeyboardInterrupt
                if failure == "overflow":
                    self.loss = streamloss.Loss()
                    self.loss.overflow(0.0)
                    return samples
                if failure == "partial":
                    return samples[:-1]
                samples[:] = 0 if failure == "silence" else np.nan
            return samples

    radio = Lost()
    with pytest.raises(KeyboardInterrupt if failure == "interrupt" else ValueError):
        ampcheck.check(radio, FM)
    assert [s["AMP"] for s in radio.log] == [0, 14, 0]


def test_failed_amplifier_shutoff_aborts_the_verdict():
    class Stuck(ampcheck.SimHackRF):
        def set(self, cand):
            if len(self.log) == 4 * len(FM):
                raise RuntimeError("lost device")
            super().set(cand)

    with pytest.raises(RuntimeError, match="amplifier off"):
        ampcheck.check(Stuck(), FM)


def test_the_power_of_a_carrier_is_its_own():
    rate, n = 2.4e6, 48_000
    x = 0.1 * np.exp(2j * np.pi * 400e3 * np.arange(n) / rate)
    hz, dbfs = ampcheck.slots(x.astype(np.complex64), rate)
    assert hz[np.argmax(dbfs)] == 400e3 and max(dbfs) == pytest.approx(-20 + 1.76, abs=0.2)
    assert len(hz) == 19 and 0 not in hz


def test_the_command(capsys):
    from sdrdsp.__main__ import main

    main(["ampcheck", "simulate", "--scenario", "broken"])
    got = json.loads(capsys.readouterr().out)
    assert got["event"] == "ampcheck" and got["verdict"] == "broken"
    assert got["text"].startswith("The receive amplifier is broken")
    with pytest.raises(SystemExit, match="only a HackRF"):
        main(["ampcheck", "airspy"])


def test_a_radio_that_does_not_open_is_an_error_line(monkeypatch, capsys):
    from sdrdsp.__main__ import main

    def busy(*_):
        raise RuntimeError("held")

    monkeypatch.setattr(ampcheck, "SoapyCapture", busy)
    with pytest.raises(SystemExit) as end:
        main(["ampcheck", "hackrf", "392M"])
    assert end.value.code == 1
    assert json.loads(capsys.readouterr().out)["error"] == "cannot open the radio: held"
