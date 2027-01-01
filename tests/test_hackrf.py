"""A HackRF at a low rate: its filter, and what must not fold in (issue 444)."""

import sys
from types import SimpleNamespace

import numpy as np
import pytest

from sdrdsp import hackrf, streamloss
from sdrdsp.devices import parse_spec

# Level behind the radio's own filter in dB, by distance from the middle over the filter's
# width: measured on a HackRF One, 26 December 2026 (hackrf.py has the table).
AT = (0.0, 0.46, 0.54, 0.64, 0.76, 0.96, 1.06, 1.2, 1.4, 2.0)
DB = (0.0, 0.0, -2.0, -5.0, -12.0, -24.0, -29.0, -34.0, -40.0, -70.0)


class Radio:
    """A HackRF that hears steady carriers this far from the middle, in odd pieces."""

    def __init__(self, *offsets, piece=5001):
        self.offsets, self.piece, self.log = offsets, piece, []
        self.rate = self.width = 0.0
        self.count, self.answers = 0, []

    def __getattr__(self, name):  # everything not spelt out: remember the call
        return lambda *a: self.log.append((name, *a))

    def setSampleRate(self, d, c, rate):
        self.rate = rate
        self.width = max((f for f in hackrf.FILTERS_HZ if f < rate), default=1.75e6)

    def getSampleRate(self, d, c):
        return self.rate

    def setBandwidth(self, d, c, width):
        self.width = width

    def hasFrequencyCorrection(self, d, c):
        return False

    def listGains(self, d, c):
        return ["LNA", "VGA", "AMP"]

    def getStreamMTU(self, stream):
        return 8192

    def samples(self, n):
        t = (self.count + np.arange(n)) / self.rate
        self.count += n
        x = np.zeros(n, np.complex64)
        for hz in self.offsets:
            level = 10 ** (np.interp(abs(hz) / self.width, AT, DB) / 20)
            x += (level * np.exp(2j * np.pi * hz * t)).astype(np.complex64)
        return x

    def readStream(self, stream, buffs, n, timeoutUs=0):
        if self.answers:
            return self.answers.pop(0)
        n = min(n, self.piece)
        buffs[0][:n] = self.samples(n)
        return SimpleNamespace(ret=n, flags=0)


def level(x, rate, hz):
    return 20 * np.log10(abs(np.mean(x * np.exp(-2j * np.pi * hz * np.arange(len(x)) / rate))))


@pytest.fixture
def module(monkeypatch):
    """Put a made-up radio in the place of SoapySDR."""

    def put(radio):
        mod = SimpleNamespace(Device=lambda args: radio, SOAPY_SDR_RX=0, SOAPY_SDR_CF32="CF32")
        monkeypatch.setitem(sys.modules, "SoapySDR", mod)
        return radio

    return put


@pytest.mark.parametrize(
    ("rate", "used", "want"),
    [
        (2e6, 0.52e6, (2, 1.75e6)),  # one channel, tuned a little beside it
        (4e6, 0.52e6, (1, 1.75e6)),
        (8e6, 0.2e6, (1, 1.75e6)),  # nothing strong beside the channel reaches the converter
        (4e6, 2e6, (1, 2.5e6)),  # aircraft
        (4e6, 3.2e6, (2, 3.5e6)),  # a slice of the network watch
        (4e6, None, (2, 5e6)),
        (2e6, None, (2, 2.5e6)),
        (1.024e6, None, (4, 1.75e6)),
        (8e6, None, (1, 0.0)),  # the filter that comes with the rate
        (10e6, None, (1, 0.0)),
        (20e6, 30e6, (1, 0.0)),
    ],
)
def test_the_plan_for_a_rate(rate, used, want):
    assert hackrf.plan(rate, used) == want


@pytest.mark.parametrize("used", [None, 0.1, 0.4, 0.8, 0.95])
@pytest.mark.parametrize("rate", [1e6, 1.024e6, 2e6, 2.4e6, 3e6, 4e6])
def test_no_plan_lets_a_neighbour_fold_into_what_is_used(rate, used):
    need = rate * (used or 1.0)
    times, width = hackrf.plan(rate, used and need)
    width = width or max(f for f in hackrf.FILTERS_HZ if f < times * rate)
    assert width >= min(need, 1.75e6)
    folds_from = times * rate - need / 2  # the nearest that lands inside
    assert np.interp(folds_from / width, AT, DB) <= -34


def test_the_two_forms_of_the_filter_are_one():
    x = np.random.default_rng(1).normal(size=(2, 4096)).astype(np.float32)
    raw = (x[0] + 1j * x[1]).astype(np.complex64)
    want = np.convolve(raw, hackrf.half_taps(), "valid")[::2]
    assert np.allclose(hackrf.halve(raw), want[: len(hackrf.halve(raw))], atol=1e-5)
    assert sum(hackrf.half_taps()) == pytest.approx(1.0)


@pytest.mark.parametrize("piece", [1, 7, 5001, 1 << 17])
def test_the_reader_has_no_seams(piece):
    radio = Radio(0.3e6, piece=piece)
    radio.setSampleRate(0, 0, 8e6)
    read = hackrf.reader(radio, 4)
    n, got = 400 if piece < 100 else 100_000, []
    while sum(map(len, got)) < n:
        buf = np.zeros(3000, np.complex64)
        got.append(buf[: read.readStream("s", [buf], len(buf)).ret])
    x = np.concatenate(got)[:n]
    # A steady carrier turns by the same angle from each sample to the next.
    turn = np.angle(x[1:] * np.conj(x[:-1]))
    assert np.allclose(turn, 2 * np.pi * 0.3e6 / 2e6, atol=1e-3)
    assert np.allclose(abs(x), 1, atol=0.01)


def test_the_reader_passes_on_what_the_driver_says():
    radio = Radio(0.3e6)
    radio.setSampleRate(0, 0, 4e6)
    read, buf = hackrf.reader(radio, 2), np.zeros(1000, np.complex64)
    lost = SimpleNamespace(ret=10, flags=streamloss.END_ABRUPT)
    radio.answers = [SimpleNamespace(ret=streamloss.TIMEOUT), lost]
    assert read.readStream("s", [buf], 1000).ret == streamloss.TIMEOUT
    assert streamloss.told(read.readStream("s", [buf], 1000))
    assert not streamloss.told(read.readStream("s", [buf], 1000))
    assert hackrf.reader(radio, 1) is radio


def test_the_spectrum_shows_no_station_that_is_not_there(module):
    from sdrdsp import spectrum

    radio = module(Radio(0.5e6, 2.4e6))
    rows = spectrum.radio("hackrf", 145e6, 4e6, 20, 1 << 16, 10)
    _t, x = next(rows)
    rows.close()
    assert radio.rate == 8e6 and radio.width == 5e6
    assert abs(level(x, 4e6, 0.5e6)) < 0.2
    assert level(x, 4e6, -1.6e6) < -40  # 2.4 MHz less the rate


def test_a_gadget_hears_no_station_that_is_not_there(module):
    from sdrdsp.gadgets import common

    radio = module(Radio(0.1e6, 1.9e6))
    blocks = common.radio_blocks("hackrf", 433.9e6, 1.024e6, 20, 1 << 16)
    _at, x = next(blocks)
    blocks.close()
    assert radio.rate == 4.096e6 and radio.width == 1.75e6
    assert abs(level(x, 1.024e6, 0.1e6)) < 0.2
    assert level(x, 1.024e6, 1.9e6 - 2.048e6) < -50


def test_the_gain_search_hears_no_station_that_is_not_there(module):
    from sdrdsp import autotune

    radio = module(Radio(0.3e6, 1.9e6))
    search = autotune.SoapyCapture("hackrf", 98.5e6, 2.4e6, {})
    x = search.grab(0.02)
    assert radio.rate == 4.8e6 and radio.width == 2.5e6 and search.rate == 2.4e6
    assert abs(level(x, 2.4e6, 0.3e6)) < 0.2
    assert level(x, 2.4e6, 1.9e6 - 2.4e6) < -40


def test_the_gain_search_sees_a_full_converter_behind_the_filter(module):
    """Two stations at -3 dBFS each fill the converter; the filter takes one of them away."""
    from sdrdsp import autotune

    class Loud(Radio):
        def samples(self, n):
            return np.float32(0.7) * super().samples(n)

    module(Loud(0.3e6, 1.5e6))
    search = autotune.SoapyCapture("hackrf", 98.5e6, 2.4e6, {})
    behind = autotune.full_scale(search.grab(0.02))
    assert behind["clip_pct"] == 0 and behind["top_dbfs"] < -2
    assert search.full_scale()["top_dbfs"] > 1 and search.full_scale()["clip_pct"] > 1
    ladder = [{"total": 0, "gain_db": 0}]
    row = autotune.run(search, ladder, [98.5e6], dwell=0.02)["steps"][0]
    assert "clips" in row["why"]


def test_other_radios_run_as_before(module):
    from sdrdsp import spectrum

    radio = module(Radio(0.5e6))
    rows = spectrum.radio("rtlsdr", 145e6, 2e6, 20, 1024, 10)
    next(rows)
    rows.close()
    assert radio.rate == 2e6 and radio.width == 1.75e6  # nobody set a filter


# --- GNU Radio's side --------------------------------------------------------------


@pytest.fixture
def source(monkeypatch):
    """GNU Radio's soapy source with a made-up HackRF behind it."""
    gr = pytest.importorskip("gnuradio.gr")
    soapy = pytest.importorskip("gnuradio.soapy")
    import pmt

    kept = []

    def make(*_):
        radio = Radio(0.2e6, 1.8e6)

        class Source(gr.sync_block):
            def __init__(self):
                gr.sync_block.__init__(self, "made-up HackRF", None, [np.complex64])
                self.radio = radio

            def work(self, _inputs, outputs):
                at, n = self.nitems_written(0), len(outputs[0])
                for lost in (0, 100_000):  # what gr-soapy tags: the start, and each overflow
                    if at <= lost < at + n:
                        rate = pmt.from_double(radio.rate)
                        self.add_item_tag(0, lost, pmt.intern("rx_rate"), rate)
                outputs[0][:] = radio.samples(n)
                return n

            def set_sample_rate(self, c, rate):
                radio.setSampleRate(0, c, rate)

            def set_bandwidth(self, c, width):
                radio.setBandwidth(0, c, width)

            def has_frequency_correction(self, c):
                return False

            def has_gain_mode(self, c):
                return False

            def write_setting(self, *a): ...
            def set_frequency(self, *a): ...
            def set_gain(self, *a): ...

        kept.append(Source())  # GNU Radio holds no Python reference
        return kept[-1]

    monkeypatch.setattr(soapy, "source", make)
    return kept


def _run(info, n=100_000):
    from gnuradio import blocks, gr

    tb = gr.top_block()
    head, sink = blocks.head(gr.sizeof_gr_complex, n), blocks.vector_sink_c()
    tb.connect(info.block, head, sink)
    tb.run()
    return np.array(sink.data())[1000:]


def test_a_source_at_2_ms_gives_the_channel_and_not_its_neighbour(source):
    from sdrdsp import sources

    info = sources.open_source(parse_spec("hackrf"), freq=145e6, rate=2e6, used=0.5e6)
    assert info.sample_rate == 2e6
    assert info.description.endswith("(the radio at 4 MS/s, filter 1.75 MHz)")
    assert (source[0].radio.rate, source[0].radio.width) == (4e6, 1.75e6)
    x = _run(info)
    assert abs(level(x, 2e6, 0.2e6)) < 0.2
    assert level(x, 2e6, -0.2e6) < -50  # 1.8 MHz less the rate: 23 dB down before


def test_the_start_names_a_filter_also_without_a_faster_radio(source):
    """On a real HackRF the line said nothing where the filter alone was enough."""
    from sdrdsp import sources

    def line(rate, used):
        return sources.open_source(
            parse_spec("hackrf"), freq=392e6, rate=rate, used=used
        ).description

    start = "68 dB (AMP 0, LNA 40, VGA 28)"
    assert line(4e6, 0.6e6).endswith(f"4 MS/s, gain {start} (filter 1.75 MHz)")
    assert line(10e6, None).endswith(f"10 MS/s, gain {start}")  # the one that comes with the rate


def test_a_loss_is_counted_behind_the_halving(source):
    from gnuradio import blocks, gr
    from sdrdsp import sources

    info = sources.open_source(parse_spec("hackrf"), freq=145e6, rate=2e6)
    now, n, tb = [0.0], 200_000, gr.top_block()
    head = blocks.head(gr.sizeof_gr_complex, n)
    watch = sources.LossWatch(tb, info, after=head, clock=lambda: now[0])
    tb.connect(info.block, head)
    watch.tick()
    tb.run()
    now[0] = n / info.sample_rate
    watch.tick()
    assert watch.loss.overflows == 1  # and no time missing: 200,000 at 2 MS/s are 0.1 s


class Opened(Exception):
    """What a tool asked open_source for."""


@pytest.mark.parametrize(
    ("argv", "used", "radio"),
    [
        # tuned 200 kHz beside the channel, or as far as the channel is wide (#487, #625)
        ("rx hackrf 145M nbfm --rate 2M", 413e3, (2, 1.75e6)),
        ("rx hackrf 145M nbfm --center 146M --rate 4M", 2.013e6, (2, 2.5e6)),
        ("iq hackrf 145M --rate 2M --channel 250k --out fd:3", 750e3, (2, 1.75e6)),
        ("iq hackrf 145M --center 145.25M --channel 250k --out fd:3", 750e3, (1, 1.75e6)),
        ("record hackrf 145M --rate 4M --seconds 1", None, (2, 5e6)),
        ("record hackrf 145M --channel 48k --seconds 1", 448e3, (1, 1.75e6)),
        ("adsb hackrf", 2e6, (1, 2.5e6)),
        ("invent live meteors hackrf --seconds 1", 508e3, (2, 1.75e6)),
        ("invent live band-music hackrf --seconds 1", None, (2, 5e6)),
    ],
)
def test_each_tool_says_how_much_of_the_band_it_uses(monkeypatch, argv, used, radio):
    pytest.importorskip("gnuradio.gr")
    from sdrdsp import __main__, sinks, sources

    def opened(spec, freq=None, rate=None, used=None, **_):
        raise Opened(rate or spec.device.default_rate, used)

    monkeypatch.setattr(sources, "open_source", opened)
    monkeypatch.setattr(sinks, "sample_fd", lambda fd: fd)
    with pytest.raises(Opened) as got:
        __main__.main(argv.split())
    rate, asked = got.value.args
    assert asked == (used and pytest.approx(used))
    assert hackrf.plan(rate, asked) == radio


def test_a_shared_radio_uses_what_its_channels_take():
    from sdrdsp import multi

    channels = [{"freq": "144.8M", "mode": "nbfm"}, {"freq": 145_500_000, "mode": "wbfm"}]
    assert multi._used(145e6, channels) == pytest.approx(1.2e6)
    assert multi._used(None, channels) is None


class Library:
    """The maker's library with one radio, as far as restore_mixer uses it."""

    def __init__(self, opens=0, fails_at=None):
        self.opens, self.fails_at = opens, fails_at
        self.calls, self.written = [], []

    def hackrf_init(self):
        self.calls.append("init")
        return 0

    def hackrf_open_by_serial(self, serial, radio):
        self.calls.append(("open", serial))
        return self.opens

    def hackrf_rffc5071_read(self, radio, n, value):
        value._obj.value = 1000 + n.value
        return 0

    def hackrf_rffc5071_write(self, radio, n, value):
        self.written.append((n.value, value.value))
        return -1 if n.value == self.fails_at else 0

    def hackrf_close(self, radio):
        self.calls.append("close")
        return 0


def test_the_mixer_gets_back_what_the_firmware_knows():
    """Issue 508: the chip had lost one of its settings, and its firmware did not know."""
    lib = Library()
    assert hackrf.restore_mixer("abc", lib=lib) is True
    assert lib.written == [(n, 1000 + n) for n in range(31)]
    # hackrf_exit would take the library away from the SoapySDR driver in the same process.
    assert lib.calls == ["init", ("open", b"abc"), "close"]


def test_a_mixer_that_cannot_be_written_is_reported(monkeypatch):
    busy = Library(opens=-1000)
    assert hackrf.restore_mixer(lib=busy) is False and not busy.written
    assert busy.calls == ["init", ("open", None)]
    broken = Library(fails_at=17)
    assert hackrf.restore_mixer(lib=broken) is False and broken.calls[-1] == "close"
    monkeypatch.setattr(hackrf.ctypes.util, "find_library", lambda name: None)
    assert hackrf.restore_mixer() is False


class Sink:
    """SoapyHackRF: takes an AMP gain in only while the stream runs, and says nothing."""

    def __init__(self):
        self.asked, self.amp, self.log = 0, 0.0, []

    def __getattr__(self, name):
        return lambda *a: self.log.append((name, *a))

    def nitems_read(self, _port):
        self.asked += 1
        return 0 if self.asked < 4 else 4096

    def set_gain(self, _channel, name, value=None):
        self.log.append((name, value))
        if name == "AMP" and self.asked >= 4:
            self.amp = value


@pytest.mark.parametrize(
    ("kind", "allowed", "amp"),
    [("hackrf", True, 14.0), ("hackrf", False, 0.0), ("bladerf", True, 0.0)],
)
def test_the_transmit_amplifier_comes_on_once_the_radio_sends(monkeypatch, kind, allowed, amp):
    from sdrdsp import __main__ as cli
    from sdrdsp import txplan

    monkeypatch.setattr(cli.signal, "signal", lambda *_args: None)  # not for the test run itself
    monkeypatch.setattr(txplan, "allowed_now", lambda *_args: lambda: None)
    sink, log = Sink(), []
    radio = SimpleNamespace(
        start=lambda: log.append("start"),
        wait=lambda: None,
        stop=lambda: None,
        connect=lambda *_a: None,
    )
    args = SimpleNamespace(allow_amp=allowed, setting=None, max_seconds=9.0, mode="aprs")
    plan = {
        "freq": 144.8e6,
        "lo": 144.7e6,
        "occupied_bw": 12e3,
        "ppm": 20,
        "tx_rate": 2e6,
        "seconds": 1.0,
    }
    spec = SimpleNamespace(kind=kind, soapy_args=lambda: "driver=" + kind)
    cli._transmit(args, spec, radio, None, plan, 0, SimpleNamespace(sink=lambda *_a: sink), None)
    assert log == ["start"] and sink.amp == amp


def test_a_radio_that_takes_no_samples_keeps_its_amplifier_off(capsys):
    from sdrdsp import __main__ as cli

    sink = Sink()
    sink.nitems_read = lambda _port: 0
    cli._amp_on(sink, wait=0.02)
    assert sink.log == [] and "stays off" in capsys.readouterr().err
