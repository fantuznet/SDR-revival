"""One radio on several DMR and TETRA slices (sdrdsp netwatch), and what a control
channel says about the channels it hands out, without who is sent there."""

import json
import os
import subprocess
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from sdrdsp import netwatch, netwatch_sim
from sdrdsp.__main__ import main
from sdrdsp.dmr import coding, link
from sdrdsp.netwatch import Captures, News, RadioError, Slice, WatchError, visits, watch
from sdrdsp.tetra import coding as tetra_coding
from sdrdsp.tetra import mac, mle

HF = {"settings": {}, "upconverter": 0.0}


# --- channels a control channel hands out -----------------------------------


def _grant(opcode=49, channel=206, fid=0):
    block = np.random.default_rng(3).integers(0, 2, 80).astype(np.uint8)
    block[:28] = coding.int_bits(((1 << 7 | opcode) << 8 | fid) << 12 | channel, 28)
    return block


def test_dmr_grant_gives_the_channel_and_nobody():
    for opcode in link.GRANTS:
        block = _grant(opcode)
        got = link.parse_csbk(block)
        assert got["kind"] == "channel grant" and got["granted"] == 206
        block[29:] ^= 1  # flags and both addresses
        assert link.parse_csbk(block) == got
        block[28] ^= 1
        assert link.parse_csbk(block) == {**got, "slot": 3 - got["slot"]}
    assert link.parse_csbk(_grant(channel=0))["granted"] is None
    later = link.parse_csbk(_grant(channel=link.FOLLOWS))  # number and frequency in a second block
    assert later["granted"] is None and later["channel_follows"]
    assert "granted" not in link.parse_csbk(_grant(fid=0x10))


@pytest.mark.parametrize("to", range(1, 8))
def test_tetra_allocation_is_read_behind_any_address_but_not_the_address(to):
    bits = tetra_coding.SCH_F.n_type1
    seen = []
    for fill in (0, 1):
        pdu = mac.resource_header(0, length_ind=33, address_type=to)
        pdu += [fill] * mle.ADDRESS_BITS[to] + [0, 0, 1] + mle.allocation(1069, band=4, offset=3)
        a = mle.Assembler()
        assert a.push(1, 0, pdu + [0] * (bits - len(pdu))) == []
        seen.append(dict(a.granted))
    assert seen[0] == seen[1] == {(1069, 4, 3): 1}


def test_tetra_allocation_of_an_encrypted_pdu_is_left_alone():
    pdu = mac.resource_header(2, length_ind=33) + [0] * 24 + [0, 0, 1] + mle.allocation(1069)
    a = mle.Assembler()
    a.push(1, 0, pdu + [0] * (268 - len(pdu)))
    assert not a.granted


def test_tetra_pdu_cut_short_does_not_hide_the_next_one():
    a = mle.Assembler()
    short = mac.resource_header(0, length_ind=3, address_type=2) + [0] * 8
    near = mle.resource(mle.sdu(mle.Broadcast(neighbours=[mle.Neighbour(1, 900)])), 268 - 24)
    (got,) = a.push(1, 0, short + near)
    assert got.neighbours[0].main_carrier == 900


# --- the plan of one radio --------------------------------------------------


def test_slices_are_read_and_written():
    s = Slice.parse("dmr+tetra:460M")
    assert s == Slice(("tetra", "dmr"), 460e6) and str(s) == "tetra+dmr:460M"
    assert str(Slice.parse("tetra:420.1125M")) == "tetra:420.1125M"
    for bad in ("420M", "p25:420M", "tetra:lots", "tetra:20M", "tetra:2.4G", "tetra+x:420M", ""):
        with pytest.raises(WatchError):
            Slice.parse(bad)


def test_a_round_visits_every_slice_and_one_to_search():
    a, b, x, y = (Slice(("dmr",), f * 1e6) for f in (440, 441, 450, 451))
    got = list(visits([a, b], [x, y], dwell=5.0, rounds=3))
    assert [s for s, _ in got[::2]] == [a, b, x, a, b, y, a, b, x]
    assert got[::2] == got[1::2]  # 5 s are two blocks
    assert [searching for _, searching in got[:6]] == [False] * 4 + [True] * 2
    assert list(visits([], [x, y], dwell=1.0, rounds=2)) == [(x, True), (y, True)]


class FakeRadio:
    """Says which frequency each sample was taken at."""

    rate = 10.0

    def __init__(self, fail_at=None):
        self.hz, self.tuned, self.skipped, self.closed, self.reads = 0.0, [], 0, False, 0
        self.fail_at = fail_at

    def tune(self, hz):
        self.hz = hz
        self.tuned.append(hz)

    def read(self, n):
        self.reads += 1
        if self.reads == self.fail_at:
            raise OSError("unplugged")
        return np.full(n, self.hz, np.complex64)

    def skip(self, n):
        self.skipped += n

    def close(self):
        self.closed = True


def test_captures_tune_only_when_the_slice_changes_and_drop_old_samples():
    a, b = Slice(("dmr",), 440e6), Slice(("dmr",), 441e6)
    radio = FakeRadio()
    radio.rate = 100.0
    got = [(s, x) for s, _, x, _ in Captures(radio, visits([a, b], [], 5.0, rounds=2))]
    assert radio.tuned == [440e6, 441e6, 440e6, 441e6]
    assert len(got) == 8 and all((x == s.hz).all() and len(x) == 250 for s, x in got)
    assert radio.skipped >= 4 * int(netwatch.SETTLE_S * 100) and radio.closed


def test_captures_wait_for_the_decoders_and_stop_with_them():
    radio = FakeRadio()
    it = iter(Captures(radio, visits([Slice(("dmr",), 440e6)], [], 2.5)))
    next(it)
    for _ in range(200):
        if radio.skipped > 1 << 16:
            break
        netwatch.time.sleep(0.01)
    # One block waits, one is in the thread's hand, and the rest is thrown away.
    assert radio.reads <= 3 and radio.skipped > 1 << 16
    it.close()
    assert radio.closed


def test_a_radio_that_goes_away_ends_the_job():
    radio = FakeRadio(fail_at=2)
    with pytest.raises(OSError, match="unplugged"):
        list(Captures(radio, visits([Slice(("dmr",), 440e6)], [], 2.5)))
    assert radio.closed


# --- which blocks are printed -----------------------------------------------


def _tetra(hz=420_112_500, **more):
    row = dict.fromkeys(("location_area", "cell_hz", "encryption", "security", "radio_error_ppm"))
    row |= {"frequency_hz": hz, "tetra": True, "network": "901-1", "neighbours": [], "granted": []}
    return {"carriers": [row | more]}


def _dmr(voice=0, hz=438_700_000, **more):
    slot = {"slot": "1", "voice_bursts": voice, "data_bursts": 0, "encryption": None}
    row = {"frequency_hz": hz, "type": "conventional", "colour_code": 1, "system": None}
    row |= {"trunking": None, "makers": [], "encryption": None, "slots": [slot]}
    return {"channels": [row | more]}


def test_only_news_calls_and_a_sign_of_life_are_printed():
    now = [100.0]
    news, s = News(lambda: now[0]), Slice(("tetra", "dmr"), 420e6)
    grant = {"granted": [{"carrier_hz": 421_500_000, "times": 2}]}
    said = []
    for step, (system, result) in enumerate([
        ("tetra", _tetra()), ("tetra", _tetra()), ("tetra", _tetra(**grant)), ("tetra", _tetra(**grant)),
        ("dmr", _dmr()), ("dmr", _dmr()), ("dmr", _dmr(voice=3)), ("dmr", _dmr(voice=3)),
    ]):  # fmt: skip
        now[0] += 2.5
        if news.worth(s, system, result):
            said.append(step)
    assert said == [0, 2, 4, 6, 7]  # every block with a call: its seconds are added up
    now[0] += netwatch.QUIET_S
    assert news.worth(s, "tetra", _tetra()) and not news.worth(s, "tetra", _tetra())
    empty = Slice(("tetra",), 412e6)
    assert news.worth(empty, "tetra", {"carriers": []})
    assert not news.worth(empty, "tetra", {"carriers": []})


def test_a_line_stands_for_the_blocks_before_it(monkeypatch):
    """The share of traffic of all blocks: a line comes twice a minute, calls in between."""
    now, x = [0.0], np.zeros(100, np.complex64)
    monkeypatch.setattr(netwatch.time, "monotonic", lambda: now[0])
    shares = iter([0.0, 0.5, 1.0, 0.5, 0.0])
    monkeypatch.setattr(
        netwatch,
        "_decoders",
        lambda: {"tetra": SimpleNamespace(run=lambda *a: _tetra(traffic_share=next(shares)))},
    )
    monkeypatch.setattr(netwatch.News.__init__, "__defaults__", (lambda: now[0],))

    def captures():
        for k in range(5):
            now[0] = 10.0 * k
            yield Slice(("tetra",), 420e6), False, x, now[0]

    lines: list[dict] = []
    watch(captures(), 1e6, lines.append)
    assert [m["watch"]["blocks"] for m in lines] == [1, 3]
    assert [m["result"]["carriers"][0]["looks"] for m in lines] == [
        {"blocks": 1, "traffic_share": 0.0},
        {"blocks": 3, "traffic_share": 0.667},
    ]


def test_a_line_tells_when_nothing_happened():
    """A number handed out without a call after it counts against a match, also when the
    silent blocks were not printed."""
    news, dmr, other = netwatch.News(lambda: 0.0), Slice(("dmr",), 438e6), Slice(("dmr",), 440e6)
    empty = {"channels": []}
    for end in (100.0, 102.6, 105.1):  # one visit
        news.heard(dmr, "dmr", empty, end)
    news.heard(other, "dmr", empty, 108.0)
    for end in (118.0, 120.5):  # the next one
        news.heard(dmr, "dmr", empty, end)
    assert news.told(dmr, "dmr", empty) == {
        "blocks": 5, "silent": [[-23.0, -15.4], [-5.0, -2.5]],
    }  # fmt: skip
    assert news.told(other, "dmr", empty) == {"blocks": 1, "silent": []}
    news.heard(dmr, "dmr", empty, 123.0)
    assert news.told(dmr, "dmr", empty) == {"blocks": 1, "silent": []}
    for k in range(500):
        news.heard(dmr, "dmr", empty, 200.0 + 10 * k)
    told = news.told(dmr, "dmr", empty)
    assert told["blocks"] == 500 and len(told["silent"]) == netwatch.MAX_SILENT - 1


def test_every_grant_is_printed():
    now = [100.0]
    news, s = News(lambda: now[0]), Slice(("dmr",), 456e6)
    grant = _dmr(granted=[{"channel": 206, "times": 1}])
    assert all(news.worth(s, "dmr", grant) for _ in range(3))
    assert not news.worth(s, "dmr", _dmr(granted=[]))


def test_known_facts_stay_bounded(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(netwatch, "FACTS_MAX", 50)
    news = News(lambda: now[0])
    for k in range(400):
        now[0] += 2.5
        news.worth(Slice(("tetra",), 420e6), "tetra", _tetra(420e6 + k * 25e3))
    assert len(news.known) <= 60


def test_radio_error_moves_dmr_channels_until_it_is_old():
    now = [0.0]
    e = RadioError(lambda: now[0])
    fresh = _dmr(hz=438_700_877)
    e.correct(fresh)
    assert "radio_error_ppm" not in fresh
    e.learn(_tetra(radio_error_ppm=2.0))
    e.learn(_tetra())  # a block without a main carrier keeps it
    e.correct(fresh)
    assert fresh["channels"][0]["frequency_hz"] == 438_700_000 and fresh["radio_error_ppm"] == 2.0
    # A TETRA slice with traffic carriers only, and one that knows the error itself:
    alone = {"carriers": [{"frequency_hz": 420_000_840}], "radio_error_ppm": None}
    e.correct(alone)
    assert alone["carriers"][0]["frequency_hz"] == 420_000_000
    known = {"carriers": [{"frequency_hz": 420_000_840}], "radio_error_ppm": 0.1}
    e.correct(known)
    assert known["carriers"][0]["frequency_hz"] == 420_000_840
    now[0] = netwatch.ERROR_VALID_S + 1
    late = _dmr(hz=438_700_877)
    e.correct(late)
    assert late["channels"][0]["frequency_hz"] == 438_700_877


def _sites(*channels, trunked=True):
    """A DMR slice: (frequency, how far off the radio is in ppm) per channel."""
    site = {"model": "small", "net": 31, "site": 5}
    rows = [
        _dmr(hz=round(hz * (1 + ppm * 1e-6)), system=site if trunked else None)["channels"][0]
        for hz, ppm in channels
    ]
    heard = [row["frequency_hz"] for row in rows]
    return {"channels": rows, "networks": [{"channels": heard, "control_channels": heard[:1]}]}


def test_trunked_dmr_sites_tell_the_radio_error_too():
    now = [0.0]
    e = RadioError(lambda: now[0])
    places = 440_012_500, 444_987_500, 448_500_000
    hour = _sites(*zip(places, (1.35, 1.26, 1.39), strict=True))
    e.correct(hour, e.learn_grid("dmr", hour))
    assert hour["radio_error_ppm"] == pytest.approx(1.35, abs=0.02)
    found = [c["frequency_hz"] for c in hour["channels"]]
    assert found == pytest.approx(places, abs=60)
    # The networks of the slice list the same channels:
    assert hour["networks"] == [{"channels": found, "control_channels": found[:1]}]
    # It follows a radio that warms up, one other network does not change that, and a slice
    # with conventional channels gets what was learned.
    warm = [(places[0], 1.6), (places[1], 1.62), (places[1] + 25_000, 1.58), (places[2], 0.4)]
    e.learn_grid("dmr", _sites(*warm))
    assert e.ppm == pytest.approx(1.6, abs=0.02)
    e.learn_grid("dmr", _sites((places[0], 0.3), (places[1], 0.3), trunked=False))
    assert e.ppm == pytest.approx(1.6, abs=0.02)


def test_tetrapol_carriers_tell_it_as_well():
    e = RadioError(lambda: 0.0)
    places = 391_050_000, 391_250_000, 391_350_000
    off = [round(hz * (1 - 0.8e-6)) for hz in places]
    radio = {"frequency_hz": 381_051_000, "direction": "from the radios"}
    slice_ = {"carriers": [{"frequency_hz": hz} for hz in off] + [radio]}
    e.correct(slice_, e.learn_grid("tetrapol", slice_))
    assert slice_["radio_error_ppm"] == pytest.approx(-0.8, abs=0.02)
    assert [c["frequency_hz"] for c in slice_["carriers"][:3]] == pytest.approx(places, abs=10)
    # A network on steps of 12.5 kHz has only some carriers on that grid, and says nothing.
    e = RadioError(lambda: 0.0)
    other = {"carriers": [{"frequency_hz": 392_012_500 + k * 12_500} for k in (0, 1, 3, 5)]}
    e.learn_grid("tetrapol", other)
    assert e.ppm in (None, 0.0)
    # Nor do carriers that nobody can read: they may be another system.
    e = RadioError(lambda: 0.0)
    unread = [{"frequency_hz": round(hz * (1 + 2e-6)), "repeats": True} for hz in places]
    assert e.learn_grid("tetrapol", {"carriers": unread}) is None and e.ppm is None


def test_the_slice_itself_knows_its_error_best():
    """A tuner's steps differ by some tenths of a ppm. Two sites move the rest half the way."""
    e = RadioError(lambda: 0.0)
    e.learn_grid("dmr", _sites((440_012_500, 1.3), (444_987_500, 1.3), (448_500_000, 1.3)))
    other = _sites((441_112_500, 0.9), (441_312_500, 0.9))
    e.correct(other, e.learn_grid("dmr", other))
    assert other["radio_error_ppm"] == pytest.approx(0.9, abs=0.02)
    assert e.ppm == pytest.approx(1.1, abs=0.02)


@pytest.mark.parametrize(
    "channels",
    [
        [(440_012_500, 1.3)],  # one alone can be off itself
        [(440_012_500, 1.3), (444_987_500, 0.2)],  # they do not agree
        [(440_012_500, 12.0), (444_987_500, 12.0)],  # so far off, the next channel may be meant
        [(155_752_500, 0.1), (155_760_000, 0.1)],  # a raster of 7.5 kHz
        [],
    ],
)
def test_dmr_sites_that_say_nothing_about_the_radio(channels):
    e = RadioError(lambda: 0.0)
    e.learn_grid("dmr", _sites(*channels))
    assert e.ppm is None


def test_tetra_has_the_last_word_about_the_radio_error():
    now = [0.0]
    e = RadioError(lambda: now[0])
    e.learn(_tetra(radio_error_ppm=5.0))
    e.learn_grid("dmr", _sites((440_012_500, 1.3), (444_987_500, 1.3)))
    assert e.ppm == 5.0
    now[0] = netwatch.ERROR_VALID_S + 1  # that was long ago
    e.learn_grid("dmr", _sites((440_012_500, 1.3), (444_987_500, 1.3)))
    assert e.ppm == pytest.approx(1.3, abs=0.02)


def test_watch_pauses_near_a_transmission_and_survives_a_bad_block(monkeypatch):
    def run(path, opts):
        raise ValueError("broken block")

    both = Slice(("tetra", "dmr"), 420e6)
    good = {"run": lambda path, opts: {"carriers": []}}
    monkeypatch.setattr(
        netwatch,
        "_decoders",
        lambda: {"tetra": SimpleNamespace(**good), "dmr": SimpleNamespace(run=run)},
    )
    x = np.zeros(100, np.complex64)
    lines: list[dict] = []
    why = iter(["we transmit", None])
    n = watch(
        [(both, False, x, 1.0), (both, True, x, 2.0)], 1e6, lines.append, lambda hz: next(why)
    )
    assert n == 1
    assert [(m["name"], m.get("why") or m.get("error")) for m in lines] == [
        ("tetra", "we transmit"), ("dmr", "we transmit"), ("tetra", None), ("dmr", "broken block"),
    ]  # fmt: skip
    here = {"slice": "tetra+dmr:420M", "search": True, "blocks": 1, "silent": []}
    assert lines[2]["watch"] == here
    assert lines[2]["freq"] == 420e6 and lines[2]["rate"] == 1e6


# --- a real radio, as far as a fake SoapySDR goes ---------------------------


class FakeSoapy:
    SOAPY_SDR_RX, SOAPY_SDR_CF32 = 0, "CF32"

    def __init__(self, rates=(), ret=None):
        self.log, self.ret, outer = [], ret, self

        class Device:
            def __init__(self, args):
                self.rate = 0.0

            def __getattr__(self, name):  # everything not spelt out: remember the call
                return lambda *a: outer.log.append((name, *a))

            def listSampleRates(self, d, c):
                return rates

            def setSampleRate(self, d, c, r):
                self.rate = r

            def getSampleRate(self, d, c):
                return self.rate

            def hasGainMode(self, d, c):
                return False

            def hasFrequencyCorrection(self, d, c):
                return True

            def listGains(self, d, c):
                return ["LNA"]

            def readStream(self, s, bufs, n, timeoutUs=0):
                bufs[0][:n] = 1
                return SimpleNamespace(ret=min(n, 1000) if outer.ret is None else outer.ret)

        self.Device = Device


def _spec(kind):
    return SimpleNamespace(kind=kind, args="", soapy_args=lambda: f"driver={kind}")


@pytest.mark.parametrize(
    ("kind", "offered", "rate"),
    [("rtlsdr", (), 2.4e6), ("hackrf", (), 4e6), ("bladerf", (), 5e6),
     ("airspy", (10e6, 2.5e6), 2.5e6), ("airspy", (6e6, 3e6), 3e6)],
)  # fmt: skip
def test_radio_rate_tuning_and_reading(kind, offered, rate):
    soapy = FakeSoapy(offered)
    radio = netwatch.SoapyRadio(_spec(kind), 438.8e6, {**HF, "ppm": 1.5}, soapy=soapy)
    assert radio.rate == rate
    radio.tune(440e6)
    tuned = [c[-1] for c in soapy.log if c[0] == "setFrequency"]
    assert tuned == [438.8e6, 440e6]
    assert ("setFrequencyCorrection", 0, 0, 1.5) in soapy.log
    assert np.allclose(radio.read(2500), 1)
    radio.skip(70_000)
    radio.close()
    assert soapy.log[-1][0] == "closeStream"


def test_an_rtl_sdr_keeps_its_correction_when_it_is_tuned_again():
    """SoapySDR's driver takes the correction for a part of the frequency: `setFrequency` alone
    sets it to 0. On a real stick every slice was 28 kHz off."""
    soapy, now = FakeSoapy(), {}

    class Device(soapy.Device):
        def setFrequency(self, d, c, hz):
            now.update(hz=hz, ppm=0.0)

        def setFrequencyCorrection(self, d, c, ppm):
            now["ppm"] = ppm

    soapy.Device = Device
    radio = netwatch.SoapyRadio(_spec("rtlsdr"), 438.8e6, {**HF, "ppm": 67.0}, soapy=soapy)
    assert now == {"hz": 438.8e6, "ppm": 67.0}
    radio.tune(425e6)
    assert now == {"hz": 425e6, "ppm": 67.0}


def _carriers(soapy, *offsets):
    """A fake radio that hears steady carriers this far from the middle, and counts its samples."""
    count = [0]

    class Device(soapy.Device):
        def readStream(self, s, bufs, n, timeoutUs=0):
            n = min(n, 5001)
            t = (count[0] + np.arange(n)) / self.rate
            bufs[0][:n] = sum(np.exp(2j * np.pi * hz * t) for hz in offsets)
            count[0] += n
            return SimpleNamespace(ret=n)

    soapy.Device = Device
    return count


def _level(x, rate, hz):
    return 20 * np.log10(abs(np.mean(x * np.exp(-2j * np.pi * hz * np.arange(len(x)) / rate))))


def test_a_strong_station_beside_the_slice_does_not_fold_into_a_hackrf():
    """At 4 MS/s its own filter let a station 2.4 MHz off through, 8 dB weaker, 4 MHz away
    from where it is: the watch followed channels that do not exist."""
    soapy = FakeSoapy()
    count = _carriers(soapy, 1.6e6, 2.4e6, -2.7e6)
    radio = netwatch.SoapyRadio(_spec("hackrf"), 438.8e6, dict(HF), soapy=soapy)
    assert radio.rate == 4e6 and radio.dev.rate == 8e6
    assert ("setBandwidth", 0, 0, 3.5e6) in soapy.log
    x = radio.read(200_000)  # several reads long: no seam between them
    assert x.dtype == np.complex64 and len(x) == 200_000
    assert abs(_level(x, 4e6, 1.6e6)) < 0.1
    assert _level(x, 4e6, -1.6e6) < -40 and _level(x, 4e6, 1.3e6) < -60
    assert np.ptp(abs(x)) < 0.05
    before = count[0]
    radio.skip(100_000)
    assert count[0] - before == 200_000


def test_a_hackrf_at_a_rate_somebody_chose_gets_a_narrower_filter():
    """For a computer that cannot take 8 MS/s. The filter is the radio's own, so less is kept out."""
    soapy = FakeSoapy()
    radio = netwatch.SoapyRadio(_spec("hackrf"), 438.8e6, {**HF, "rate": 4e6}, soapy=soapy)
    assert radio.rate == radio.dev.rate == 4e6
    assert ("setBandwidth", 0, 0, 2.5e6) in soapy.log
    other = FakeSoapy()
    netwatch.SoapyRadio(_spec("rtlsdr"), 438.8e6, dict(HF), soapy=other)
    assert "setBandwidth" not in [c[0] for c in other.log]


def test_a_stopped_job_does_not_wait_for_the_rest_of_a_block(monkeypatch):
    monkeypatch.setattr(netwatch, "NO_SAMPLES_S", 60.0)
    radio = netwatch.SoapyRadio(_spec("hackrf"), 438.8e6, dict(HF), soapy=FakeSoapy())
    captures = Captures(radio, visits([Slice(("dmr",), 438.8e6)], [], 2.5))
    it = iter(captures)
    next(it)
    radio.dev.readStream = lambda *a, **kw: SimpleNamespace(ret=0)  # no more samples come
    it.close()
    assert not captures.thread.is_alive()


def test_radio_refuses_what_it_cannot_do(monkeypatch):
    with pytest.raises(ValueError, match=r"2\.5 or 10"):
        netwatch.SoapyRadio(
            _spec("airspy"), 440e6, {**HF, "rate": 6e6}, soapy=FakeSoapy((2.5e6, 10e6))
        )
    with pytest.raises(ValueError, match="at most 10"):
        netwatch.SoapyRadio(_spec("hackrf"), 440e6, {**HF, "rate": 20e6}, soapy=FakeSoapy())
    with pytest.raises(ValueError, match="outside"):
        netwatch.SoapyRadio(_spec("bladerf"), 145e6, HF, soapy=FakeSoapy())
    monkeypatch.setattr(netwatch, "NO_SAMPLES_S", 0.05)
    silent = netwatch.SoapyRadio(_spec("rtlsdr"), 440e6, HF, soapy=FakeSoapy(ret=-1))
    with pytest.raises(WatchError, match="no samples"):
        silent.read(10)


# --- the command ------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "why"),
    [
        (["sim"], "say what to watch"),
        (["sim", "--slice", "tetra"], "bad slice"),
        (["sim", "--slice", "dmr:440M", "--dwell", "1"], "--dwell"),
        (["sim:loud=1", "--slice", "dmr:440M"], "sim takes"),
        (["file:x.sigmf-meta", "--slice", "dmr:440M"], "a recording has one slice"),
        (["bladerf", "--slice", "dmr:160M"], "outside"),
        (["sim", *["--slice", "dmr:440M"] * 65], "at most 64"),
    ],
)
def test_command_refuses(args, why, capsys):
    with pytest.raises(SystemExit) as stop:
        main(["netwatch", *args])
    assert stop.value.code == 2 and why in capsys.readouterr().err


def test_command_follows_a_grant_to_another_slice(capsys):
    main(["netwatch", "sim:rate=1.024M", "--slice", "dmr:456.4M", "--search", "dmr:460.4M",
          "--dwell", "2.5", "--rounds", "1"])  # fmt: skip
    first, second = map(json.loads, capsys.readouterr().out.splitlines())
    assert first["event"] == "invent" and first["name"] == "dmr" and not first["watch"]["search"]
    (control,) = first["result"]["channels"]
    assert control["control_channel"] and control["granted"][0]["channel"] == 206
    plan = {p["channel"]: p["frequency_hz"] for p in control["channel_plan"]}
    (told,) = second["result"]["channels"]
    assert abs(told["frequency_hz"] - plan[206]) < 100 and told["encryption"] == "encrypted"
    here = {"slice": "dmr:460.4M", "search": True, "blocks": 1, "silent": []}
    assert second["watch"] == here
    assert "source" not in json.dumps(first) and "target" not in json.dumps(first)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows stops a job with Ctrl-Break")
def test_a_stopped_job_leaves_no_samples_behind(tmp_path):
    """Its last block, 50 to 80 MB, stayed in the temporary folder: memory on Debian 13."""
    cmd = [sys.executable, "-m", "sdrdsp", "netwatch", "sim:rate=1.024M,realtime=1"]
    cmd += ["--slice", "dmr:456.4M", "--dwell", "2.5", "--all"]
    env = {**os.environ, "TMPDIR": str(tmp_path)}
    with subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as job:
        assert b"invent" in job.stdout.readline()
        assert list(tmp_path.glob("netwatch-*/block*"))
        job.terminate()
        assert job.wait(20) == 143
        assert b"Traceback" not in job.stderr.read()
    assert not list(tmp_path.glob("netwatch-*"))


def test_self_test():
    res = netwatch_sim.demo()
    assert res["ok"], res["checks"]


def test_failed_activation_closes_the_configured_receiver():
    soapy = FakeSoapy((3e6, 6e6))
    soapy.Device.activateStream = lambda self, stream: -2
    with pytest.raises(netwatch.WatchError, match="activate"):
        netwatch.SoapyRadio(_spec("airspy"), lambda rate: 438e6, HF, soapy=soapy)
    assert [line[0] for line in soapy.log].count("closeStream") == 1
