"""The Si5351A signal generator, against chips that are played here: the generator by its
registers, the USB adapter by its 64-byte reports."""

import io
import os
import random
import signal
import socket
import threading
import time
from fractions import Fraction
from types import SimpleNamespace

import pytest
from sdrbox.siggen import (
    ADDRESS,
    CRYSTAL,
    HIGHEST,
    LOWEST,
    NONE,
    VCO,
    Generator,
    SiggenError,
    SimulatedBus,
    UsbBus,
    _divider,
    attenuator,
    cmd_siggen,
    connect,
    crystal_ppm,
    find,
    ratio,
    tone,
    tune,
)
from sdrbox.userdata import JsonFile

from sdrbox import bench, cli, siggen


class Chip(SimulatedBus):
    """Registers, and what comes out of them. Keeps every frequency that was ever on."""

    def __init__(self, locks=True):
        super().__init__()
        self.locks, self.heard, self.broken = locks, [], False

    def write(self, data):
        if self.broken:
            raise SiggenError("gone")
        super().write(data)
        self.r[0] = 0 if self.locks else 0x20
        if self.output():
            self.heard.append(self.output())

    def output(self):
        if self.r[3] & 1 or self.r[16] & 0x80:
            return None
        return Generator(self, lambda s: None).state()["hertz"]


@pytest.fixture
def chip(monkeypatch, tmp_path):
    c = Chip()
    monkeypatch.setattr(siggen, "connect", lambda path=None: c)
    file = JsonFile(tmp_path / "siggen.json")
    monkeypatch.setattr(siggen, "_file", lambda command=True: file)
    c.file = file
    return c


# -- the arithmetic -------------------------------------------------------------------


@pytest.mark.parametrize(
    "hertz",
    [8_000, 32_768, 137_000, 292_969, 500_000, 1e6, 7.1e6, 10e6, 27.12e6, 99_999_999, 112.5e6,
     112_500_001, 144.3e6, 150e6, 150_000_001, 160e6, *random.Random(3).sample(range(8000, 160_000_000), 300)],
)  # fmt: skip
def test_every_frequency_comes_out_within_the_rules_of_the_chip(hertz):
    t = tune(hertz)
    assert abs(t.hertz - hertz) / hertz < 4e-8  # far below what its crystal is off
    vco = t.pll * CRYSTAL
    assert VCO[0] <= vco * (1 + Fraction(1, 10**6)) and vco <= VCO[1] * (1 + Fraction(1, 10**6))
    assert 15 <= t.pll <= 90 and t.pll.denominator <= 1_048_575
    assert t.divider in (4, 6) or (8 <= t.divider <= 2048 and t.divider % 2 == 0)
    assert 0 <= t.r <= 7
    c = Chip()
    Generator(c, lambda s: None).on(t)
    assert c.output() == pytest.approx(t.hertz, rel=1e-12)


def test_what_it_cannot_make():
    for hertz in (0, LOWEST - 1, HIGHEST + 1, 1e9, float("nan")):
        with pytest.raises(SiggenError):
            tune(hertz)
    with pytest.raises(SiggenError):
        tune(1e6, ppm=5000)


def test_the_registers_of_the_application_note():
    """AN619: P1 = 128 a + floor(128 b/c) - 512, P2 = 128 b - c floor(128 b/c), P3 = c."""
    a, b, c = 35, 17, 1000
    r = _divider(Fraction(a) + Fraction(b, c))
    p1, p2 = 128 * a + 128 * b // c - 512, 128 * b - c * (128 * b // c)
    assert r == bytes((c >> 8, c & 255, p1 >> 16, p1 >> 8 & 255, p1 & 255, 0, p2 >> 8, p2 & 255))
    assert ratio(r) == Fraction(a) + Fraction(b, c)
    assert _divider(Fraction(4), 0, True) == bytes((0, 1, 0x0C, 0, 0, 0, 0, 0))


def test_a_crystal_that_is_off_is_corrected():
    t = tune(144e6, ppm=25)  # its loop turns 25 ppm faster than its registers say
    assert t.hertz == pytest.approx(144e6, abs=0.1)
    nominal = float(t.pll * CRYSTAL / t.divider)
    assert nominal * (1 + 25e-6) == pytest.approx(144e6, abs=0.1)


def test_higher_frequencies_are_odd_multiples():
    assert tone(144e6) == (144e6, 1)
    assert tone(432.9e6) == (pytest.approx(144.3e6), 3)
    assert tone(1090e6) == (pytest.approx(155.714e6, abs=1e3), 7)
    with pytest.raises(SiggenError):
        tone(1.5e9)
    with pytest.raises(SiggenError):
        tone(5e3)


# -- the generator --------------------------------------------------------------------


def test_only_the_first_output_is_opened_and_off_is_off():
    c = Chip()
    g = Generator(c, lambda s: None)
    g.on(tune(10e6), 8)
    assert c.r[3] == 0xFE and [v & 0x80 for v in c.r[16:24]] == [0] + [0x80] * 7
    assert g.state() == {"on": True, "hertz": 10e6, "milliamperes": 8, "locked": True}
    g.off()
    assert c.r[3] == 0xFF and all(v == 0x80 for v in c.r[16:24])
    assert g.state() == {"on": False}


def test_a_loop_without_lock_is_switched_off():
    c = Chip(locks=False)
    with pytest.raises(SiggenError, match="lock"):
        Generator(c, lambda s: None).on(tune(10e6))
    assert c.output() is None


def test_a_chip_that_never_starts():
    c = Chip()
    c.read = lambda register, count: b"\x80" * count
    with pytest.raises(SiggenError, match="start"):
        Generator(c, lambda s: None).on(tune(10e6))
    assert not c.heard


# -- the USB adapter ------------------------------------------------------------------


class Adapter(threading.Thread):
    """An MCP2221A with a chip on its cable, on the other end of a socket pair."""

    def __init__(self, chip=None, busy=0, late=False):
        super().__init__(daemon=True)
        self.chip, self.busy, self.late = chip, busy, late
        self.ours, self.theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.fd = os.dup(self.theirs.fileno())
        self.theirs.close()
        self.nack, self.pointer, self.fetch, self.speed = False, 0, b"", None
        if late:  # an answer that an earlier program did not wait for
            self.ours.send(b"\x90".ljust(64, b"\0"))
        self.start()

    def run(self):
        while data := self.ours.recv(100):
            assert len(data) == 65 and data[0] == 0
            self.ours.send(self.answer(data[1:]))

    def answer(self, c):
        out = bytearray(64)
        out[0] = c[0]
        if c[0] == 0x10:
            if c[2] == 0x10:
                self.nack = False
            if c[3] == 0x20:
                self.speed = c[4]
            out[8], out[20] = (0x25, 0x40) if self.nack else (0, 0)
        elif c[0] in (0x90, 0x91):
            if self.busy:
                self.busy -= 1
                out[1] = 1
                return bytes(out)
            n = c[1] | c[2] << 8
            if self.chip is None or c[3] != ADDRESS << 1:
                self.nack = True
            elif c[0] == 0x91:
                self.fetch = self.chip.read(self.pointer, n)
            else:
                self.pointer = c[4]
                if n > 1:
                    self.chip.write(bytes(c[4 : 4 + n]))
        elif c[0] == 0x40:
            out[3] = len(self.fetch)
            out[4 : 4 + len(self.fetch)] = self.fetch
        return bytes(out)


pytestmark_unix = pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="needs Linux")


@pytestmark_unix
@pytest.mark.parametrize("how", [{}, {"busy": 2}, {"late": True}])
def test_the_chip_behind_the_adapter(how):
    a = Adapter(Chip(), **how)
    bus = UsbBus("x", a.fd)
    g = Generator(bus)
    g.on(tune(14.2e6), 4)
    assert g.state()["hertz"] == pytest.approx(14.2e6)
    assert a.chip.output() == pytest.approx(14.2e6)
    g.off()
    assert a.chip.output() is None and a.speed == 117
    bus.close()


@pytestmark_unix
def test_an_adapter_without_the_board():
    bus = UsbBus("x", Adapter(None).fd)
    with pytest.raises(SiggenError, match="no Si5351A answers"):
        Generator(bus).state()
    with pytest.raises(SiggenError, match="busy"):
        UsbBus("x", Adapter(Chip(), busy=99).fd).write(b"\x03\xff")


@pytestmark_unix
def test_an_adapter_that_is_pulled_out():
    a = Adapter(Chip())
    bus = UsbBus("x", a.fd)
    a.ours.shutdown(socket.SHUT_RDWR)
    with pytest.raises(SiggenError):
        bus.read(0, 1)


def test_finding_it(tmp_path):
    i2c, hid = tmp_path / "i2c-dev", tmp_path / "hidraw"
    for name, text in (("i2c-0", "SMBus I801 adapter"), ("i2c-7", "MCP2221 usb-i2c bridge")):
        (i2c / name).mkdir(parents=True)
        (i2c / name / "name").write_text(text + "\n")
    for name, text in (("hidraw0", "046D:0000C52B"), ("hidraw3", "04D8:000000DD")):
        (hid / name / "device").mkdir(parents=True)
        (hid / name / "device" / "uevent").write_text(f"DRIVER=x\nHID_ID=0003:0000{text}\n")
    assert find(i2c, hid, tmp_path) == [
        ("kernel", str(tmp_path / "i2c-7")),
        ("usb", str(tmp_path / "hidraw3")),
    ]
    assert find(tmp_path / "no", tmp_path / "no") == []


def test_choosing_it(monkeypatch):
    monkeypatch.setattr(siggen.sys, "platform", "linux")
    monkeypatch.setattr(siggen, "find", lambda: [])
    with pytest.raises(SiggenError) as e:
        connect()
    assert str(e.value) == NONE
    monkeypatch.setattr(siggen, "find", lambda: [("usb", "/dev/hidraw1"), ("usb", "/dev/hidraw2")])
    with pytest.raises(SiggenError, match="choose with --bus"):
        connect()
    pytest.importorskip("fcntl")
    with pytest.raises(SiggenError, match="cannot open /nowhere"):
        connect("/nowhere")


# -- the commands ---------------------------------------------------------------------


STATIONS = """
devices:
  rtl: {match: {driver: rtlsdr, serial: "00000001"}}
  hackrf: {match: {driver: hackrf}, clock: external}
stations: {}
"""


@pytest.fixture
def run(tmp_path, chip, monkeypatch):
    conf = tmp_path / "stations.yaml"
    conf.write_text(STATIONS)

    def command(*argv, runner=None, simulate="demo"):
        if runner:
            monkeypatch.setattr(bench, "run", runner)
        monkeypatch.setattr(siggen, "SimulatedBus", lambda: chip)
        args = cli.build_parser().parse_args(
            ["--config", str(conf), "--simulate", simulate, "siggen", *argv]
        )
        out = io.StringIO()
        code = cmd_siggen(args, out)
        return SimpleNamespace(code=code, text=out.getvalue())

    return command


@pytest.mark.parametrize("db", ["0", "10", "29.9", "-40", "none", "nan", "500"])
def test_nothing_goes_on_without_enough_attenuation(run, chip, db):
    for command in (("on", "10M"), ("check", "rtl", "10M"), ("calibrate", "hackrf")):
        got = run(*command, f"--attenuator={db}")
        assert got.code == 1 and "at least 30 dB" in got.text
    assert not chip.heard


def test_the_attenuator_has_to_be_named(run, capsys):
    with pytest.raises(SystemExit):
        run("on", "10M")
    assert "--attenuator" in capsys.readouterr().err
    assert attenuator("40 dB") == 40


def test_on_for_a_time(run, chip):
    got = run("on", "432.9M", "--attenuator", "60", "--time", "0.05s")
    assert got.code == 0, got.text
    assert chip.heard and chip.output() is None
    assert chip.heard[-1] == pytest.approx(144.3e6)
    assert "3 times 144.3 MHz" in got.text and got.text.endswith("off\n")
    assert "at most -56 dBm at the radio" in got.text


@pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="needs Linux")
def test_a_killed_program_leaves_silence(run, chip):
    before = signal.getsignal(signal.SIGTERM)

    def kill():  # once the signal is on: before, it would end the tests themselves
        until = time.monotonic() + 30
        while not chip.heard and time.monotonic() < until:
            time.sleep(0.01)
        if signal.getsignal(signal.SIGTERM) != before:
            os.kill(os.getpid(), signal.SIGTERM)

    killer = threading.Thread(target=kill, daemon=True)
    killer.start()
    got = run("on", "10M", "--attenuator", "60", "--time", "60s")
    killer.join(5)
    assert got.code == 0 and chip.heard and chip.output() is None
    assert signal.getsignal(signal.SIGTERM) == before


def test_a_generator_that_goes_away_while_it_is_on(run, chip, monkeypatch):
    on = Generator.on

    def then_gone(self, *a):
        on(self, *a)
        chip.broken = True

    monkeypatch.setattr(Generator, "on", then_gone)
    got = run("on", "10M", "--attenuator", "60", "--time", "0.01s")
    assert got.code == 1 and "may still be on: unplug it" in got.text


def test_status_and_off(run, chip):
    assert "off" in run("status").text
    Generator(chip, lambda s: None).on(tune(10e6))
    got = run("status")
    assert "on, 10 MHz, 2 mA" in got.text and "not measured" in got.text
    assert run("off").text == "off\n" and chip.output() is None


def answers(chip, ppm=0.5, heard=True, seen=None):
    """A radio (sdrdsp bench) that hears the generator, whose clock is off by `ppm`."""

    def runner(argv, timeout):
        import json

        assert chip.output(), "the signal is on while the radio listens"
        carrier = float(argv[argv.index("--carrier") + 1])
        if seen is not None:
            seen.append((carrier, chip.output()))
        r = {"event": "bench", "samples": 1, "ppm": ppm if heard else None}
        return 0, json.dumps({**r, "carrier_snr_db": 48.2 if heard else 3.0})

    return runner


def test_checking_a_radio(run, chip):
    seen = []
    argv = ("check", "rtl", "100M", "432.9M", "--attenuator", "60")
    got = run(*argv, runner=answers(chip, seen=seen))
    assert got.code == 0, got.text
    assert [c for c, _ in seen] == [100e6, 432.9e6]
    assert [g for _, g in seen] == pytest.approx([100e6, 144.3e6])
    assert "3 x 144.3 MHz" in got.text and "48 dB" in got.text and "+0.50 ppm" in got.text
    assert "own crystal is not measured" in got.text
    assert chip.output() is None


def test_a_deaf_radio(run, chip):
    got = run("check", "rtl", "100M", "--attenuator", "60", runner=answers(chip, heard=False))
    assert got.code == 1 and "not heard" in got.text


def test_a_radio_that_cannot_be_read(run, chip):
    got = run("check", "rtl", "100M", "--attenuator", "60", runner=lambda *a: (1, "device busy"))
    assert got.code == 1 and "device busy" in got.text and chip.output() is None


def test_a_mistake_is_told_before_anything_is_on(run, chip):
    for argv in (("rtl", "100M", "9G"), ("nothing", "100M")):
        assert run("check", *argv, "--attenuator", "60").code == 1
    assert not chip.heard


def test_calibrating_the_crystal(run, chip):
    got = run("calibrate", "rtl", "--attenuator", "60")
    assert got.code == 1 and "GPS clock" in got.text and not chip.heard
    got = run("calibrate", "hackrf", "--attenuator", "60", runner=answers(chip, ppm=-12.345))
    assert (got.code == 0 and "+12.35 ppm" in got.text) or "+12.34 ppm" in got.text
    assert crystal_ppm(chip.file) == 12.345
    seen = []
    run("check", "rtl", "100M", "--attenuator", "60", runner=answers(chip, seen=seen))
    assert seen[0][1] == pytest.approx(100e6 / (1 + 12.345e-6), abs=1)  # by its registers
    assert "+12.3" in run("status").text


def test_another_signal_is_not_taken_for_the_crystal(run, chip):
    got = run("calibrate", "hackrf", "--attenuator", "60", runner=answers(chip, ppm=900))
    assert got.code == 1 and "another signal" in got.text
    assert crystal_ppm(chip.file) == 0


def test_the_sign_of_the_correction_with_the_real_measurement():
    """sdrdsp's own arithmetic: a radio without error, a generator that is 10 ppm fast."""
    ppm_error = pytest.importorskip("sdrdsp.bench").ppm_error
    f, tuned = 144.3e6, 144.2e6
    assert -ppm_error(f * (1 + 10e-6) - tuned, f - tuned, tuned) == pytest.approx(10, abs=0.01)


@pytest.mark.parametrize(
    "raw", [None, {}, {"ppm": "x"}, {"ppm": True}, {"ppm": 1e9}, {"ppm": None}]
)
def test_a_file_changed_by_hand(raw):
    assert crystal_ppm(SimpleNamespace(load=lambda: {"crystal": raw})) == 0.0
