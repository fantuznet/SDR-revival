"""The program of the 868 MHz weather sensor (firmware/weather-868), without the board.

The radio chip is played by `Chip`: it keeps the registers and makes the signal they ask for,
by the data sheet. The real rtl_433 then has to read the message from it."""

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

BOARD = Path(__file__).resolve().parents[1] / "firmware" / "weather-868" / "CIRCUITPY"


def load(name):
    spec = importlib.util.spec_from_file_location(name, BOARD / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


wh25, rfm, bme = load("wh25"), load("rfm69fsk"), load("bme280")


class Chip:
    """The registers of an SX1231H, and what it puts on the air."""

    def __init__(self):
        self.r = bytearray(0x80)
        self.r[0x10] = 0x24
        self.fifo, self.sent, self.modes = b"", [], []
        self.works = True

    def read(self, register):
        return self.r[register]

    def write(self, register, data):
        assert isinstance(data, bytes) and data
        if register == 0:  # the FIFO does not count on
            assert self.r[1] == 0x04, "filled in standby"
            self.fifo = data
            return
        self.r[register : register + len(data)] = data
        if register == 1:
            self.modes.append(data[0])
            self.r[0x28] = 0
            if data[0] == 0x0C and self.works:
                self.sent.append(self.bits())
                self.r[0x28] = 0x08

    def number(self, register, count):
        return int.from_bytes(self.r[register : register + count], "big")

    def bits(self):
        assert self.r[0x02] == 0 and self.r[0x37] == 0 and self.r[0x3D] & 1 == 0
        assert self.r[0x38] == len(self.fifo)
        sync = self.r[0x2E]
        assert sync & 0x80
        whole = b"\xaa" * self.number(0x2C, 2)
        whole += bytes(self.r[0x2F : 0x2F + (sync >> 3 & 7) + 1]) + self.fifo
        return np.unpackbits(np.frombuffer(whole, np.uint8))

    def signal(self, rate, centre):
        """Complex samples of the last message, with silence around it."""
        step = 32e6 / 2**19
        bits = self.sent[-1]
        n = int(len(bits) * self.number(3, 2) / 32e6 * rate)
        at = (np.arange(n) / rate * 32e6 / self.number(3, 2)).astype(int)
        f = self.number(7, 3) * step - centre + (2.0 * bits[at] - 1) * self.number(5, 2) * step
        wave = np.exp(2j * np.pi * np.cumsum(f) / rate)
        quiet = np.zeros(int(rate * 0.05), complex)
        return np.concatenate([quiet, wave, quiet])


def radio(hertz=868_350_000, dbm=10):
    chip = Chip()
    r = rfm.Radio(chip.read, chip.write)
    r.setup(hertz, dbm, wh25.SYNC, wh25.PREAMBLE_BYTES, 8)
    return chip, r


def rtl_433(iq, tmp_path, rate):
    noise = np.random.default_rng(1).normal(size=(len(iq), 2)) @ [1, 1j]
    iq = 0.3 * iq + 0.02 * noise
    raw = np.empty(2 * len(iq), np.uint8)
    raw[0::2] = np.clip(iq.real * 127.5 + 127.5, 0, 255)
    raw[1::2] = np.clip(iq.imag * 127.5 + 127.5, 0, 255)
    file = tmp_path / "weather_868.3M_1024k.cu8"
    raw.tofile(file)
    out = subprocess.run(
        ["rtl_433", "-r", str(file), "-s", str(rate), "-F", "json"],
        capture_output=True, text=True, timeout=60, check=True,
    ).stdout  # fmt: skip
    return [json.loads(line) for line in out.splitlines() if line.startswith("{")]


@pytest.mark.skipif(not shutil.which("rtl_433"), reason="needs rtl_433")
@pytest.mark.parametrize(
    ("number", "reading", "low"),
    [
        (25, (21.4, 45, 965.3), False),
        (255, (-12.7, 100, 1031.0), True),
        (0, (0.0, 0, 870.1), False),
        (170, (62.3, 85, 1013.2), False),
    ],
)
def test_rtl_433_reads_what_the_board_sends(tmp_path, number, reading, low):
    rate = 1_024_000
    chip, r = radio()
    r.send(wh25.message(number, *reading, low), wait=lambda s: None)
    (got,) = rtl_433(chip.signal(rate, 868.3e6), tmp_path, rate)
    assert got["model"] == "Fineoffset-WH25"
    assert got["id"] == number
    assert got["battery_ok"] == (0 if low else 1)
    assert (got["temperature_C"], got["humidity"], got["pressure_hPa"]) == pytest.approx(reading)


def test_the_message():
    m = wh25.message(0x5A, 21.4, 45.4, 965.34)
    assert m.hex() == "e5a2662d25b5f4c9"
    assert 440 <= wh25.BITS <= 510


def test_readings_that_do_not_fit_stop_at_the_edge():
    assert wh25.message(1, -99, -3, 1e6)[:6] == wh25.message(1, -40, 0, 6553.4)[:6]
    assert wh25.message(1, 99, 130, 0)[:6] == wh25.message(1, 62.3, 100, 0)[:6]


def test_the_radio_stays_in_its_band_and_below_its_power():
    chip, _ = radio()
    step = 32e6 / 2**19
    assert chip.number(7, 3) * step == pytest.approx(868.35e6, abs=step)
    assert chip.r[0x11] == 0x40 | 28  # PA1 alone, -18 + 28 = 10 dBm
    assert (chip.r[0x5A], chip.r[0x5C]) == (0x55, 0x70)  # not the 100 mW mode
    for hertz, dbm in ((868_000_000, 10), (868_600_000, 10), (915_000_000, 10), (433_920_000, 0),
                       (868_350_000, 14), (868_350_000, 20), (868_350_000, -3)):  # fmt: skip
        with pytest.raises(ValueError):
            radio(hertz, dbm)
    airtime = wh25.BITS / rfm.BITRATE
    assert airtime / 10 < 0.01  # at the shortest interval that code.py allows
    assert "SHORTEST = 10 " in (BOARD / "code.py").read_text()


def test_the_transmitter_is_off_after_a_message_and_after_a_fault():
    chip, r = radio()
    r.send(wh25.message(1, 20, 50, 960), wait=lambda s: None)
    assert chip.modes[-3:] == [0x0C, 0x04, 0x00]
    chip.works = False
    with pytest.raises(RuntimeError, match="did not finish"):
        r.send(wh25.message(1, 20, 50, 960), wait=lambda s: None)
    assert chip.modes[-3:] == [0x0C, 0x04, 0x00]


def test_a_radio_that_does_not_answer():
    with pytest.raises(RuntimeError, match="does not answer"):
        rfm.Radio(lambda register: 0, lambda register, data: None)


class Bosch:
    """A BME280 with the example values of Bosch's data sheet for temperature and pressure
    (BMP280, table 3.12: 25.08 degrees, 100653 pascal)."""

    def __init__(self, chip=0x60, busy=2):
        import struct

        self.chip, self.busy, self.asked = chip, busy, False
        t = struct.pack("<Hhh", 27504, 26435, -1000)
        p = struct.pack("<Hhhhhhhhh", 36477, -10685, 3024, 2855, 140, -7, 15500, -14600, 6000)
        h4, h5 = 324, 50
        self.r = {0x88: t, 0x8E: p, 0xA1: b"\x4b", 0xD0: bytes((chip,))}
        self.r[0xE1] = struct.pack("<hB", 362, 0) + bytes(
            (h4 >> 4, (h5 & 15) << 4 | h4 & 15, h5 >> 4, 30)
        )
        up, ut, uh = 415148, 519888, 30000
        self.data = bytes((up >> 12, up >> 4 & 255, (up & 15) << 4, ut >> 12, ut >> 4 & 255,
                           (ut & 15) << 4, uh >> 8, uh & 255))  # fmt: skip

    def read(self, register, count):
        if register == 0xF3:
            self.busy -= 1
            return bytes((8 if self.busy > 0 else 0,))
        if register == 0xF7:
            return self.data if self.asked else b"\x80\0\0\x80\0\0\x80\0"
        assert len(self.r[register]) == count
        return self.r[register]

    def write(self, register, value):
        self.asked = self.asked or (register, value) == (0xF4, 0x25)


def test_the_sensor():
    chip = Bosch()
    got = bme.BME280(chip.read, chip.write, lambda s: None).measure()
    # The humidity was compared with Adafruit's library for the same registers.
    assert got == pytest.approx((25.0825, 51.083, 1006.533), abs=0.001)


def test_a_sensor_that_cannot_measure():
    with pytest.raises(RuntimeError, match="BMP280"):
        bme.BME280(Bosch(chip=0x58).read, lambda *a: None, lambda s: None)
    stuck = Bosch(busy=1000)
    with pytest.raises(RuntimeError, match="finish"):
        bme.BME280(stuck.read, stuck.write, lambda s: None).measure()
    deaf = Bosch()
    with pytest.raises(RuntimeError, match="not measured"):
        bme.BME280(deaf.read, lambda *a: None, lambda s: None).measure()


@pytest.mark.skipif(not shutil.which("micropython"), reason="needs micropython")
def test_the_small_python_of_the_board_gives_the_same():
    code = (
        "import sys; sys.path.append(sys.argv[1]); import wh25, rfm69fsk, bme280\n"
        "r = {16: b'\\x24', 40: b'\\x08'}\n"
        "w = []\n"
        "x = rfm69fsk.Radio(lambda a: r[a][0], lambda a, d: w.append((a, d)))\n"
        "x.setup(868350000, 10, wh25.SYNC, wh25.PREAMBLE_BYTES, 8)\n"
        "x.send(wh25.message(90, 21.4, 45.4, 965.34))\n"
        "print(','.join('%02x' % a + ''.join('%02x' % v for v in d) for a, d in w))\n"
    )
    out = subprocess.run(
        ["micropython", "-c", code, str(BOARD)], capture_output=True, text=True, check=False
    )
    seen = []
    r = rfm.Radio({16: 0x24, 40: 8}.get, lambda a, d: seen.append(f"{a:02x}{d.hex()}"))
    r.setup(868_350_000, 10, wh25.SYNC, wh25.PREAMBLE_BYTES, 8)
    r.send(wh25.message(90, 21.4, 45.4, 965.34), wait=lambda s: None)
    assert out.stdout.strip() == ",".join(seen), out.stderr


def test_the_main_program(monkeypatch):
    """code.py against made-up pins: it sends, survives a sensor that comes loose, goes on."""
    import types

    chip, bosch = Chip(), Bosch()
    state = {"select": True, "command": None, "loose": False, "slept": []}

    class Pin:
        def __init__(self, name):
            self.name, self._value = name, False

        def switch_to_output(self, value):
            self.value = value

        @property
        def value(self):
            return self._value

        @value.setter
        def value(self, v):
            self._value = v

    class SPI:
        def __init__(self, *a, **k):
            pass

        def try_lock(self):
            return True

        configure = __init__

        def write(self, data):
            if data[0] & 0x80:
                chip.write(data[0] & 0x7F, bytes(data[1:]))
            else:
                state["command"] = data[0]

        def readinto(self, buffer):
            buffer[0] = chip.read(state["command"])

    class I2C(SPI):
        def scan(self):
            return [] if state["loose"] else [0x44, 0x77]

        def writeto(self, address, data):
            assert address == 0x77
            bosch.write(*data)

        def writeto_then_readfrom(self, address, out, into):
            if state["loose"]:
                raise OSError("no device")
            into[:] = bosch.read(out[0], len(into))

    class Enough(Exception):
        pass

    def sleep(seconds):
        if seconds >= 10:
            state["slept"].append((seconds, len(chip.sent)))
            state["loose"] = len(state["slept"]) == 1
            if len(state["slept"]) == 4:
                raise Enough

    names = ("LED", "RFM_RST", "RFM_CS", "SCK", "MOSI", "MISO")
    fakes = {
        "board": types.SimpleNamespace(STEMMA_I2C=I2C, **{n: n for n in names}),
        "busio": types.SimpleNamespace(SPI=SPI),
        "digitalio": types.SimpleNamespace(DigitalInOut=Pin),
        "microcontroller": types.SimpleNamespace(cpu=types.SimpleNamespace(uid=b"\x01\x02\xff")),
        "wh25": wh25,
        "bme280": bme,
        "rfm69fsk": rfm,
        "time": types.SimpleNamespace(sleep=sleep),
    }
    for name, fake in fakes.items():
        monkeypatch.setitem(sys.modules, name, fake)
    monkeypatch.setattr(rfm.time, "sleep", lambda s: None)
    monkeypatch.setenv("EVERY_SECONDS", "1")
    monkeypatch.setenv("POWER_DBM", "much")
    with pytest.raises(Enough):
        exec(compile((BOARD / "code.py").read_text(), "code.py", "exec"), {"__name__": "__main__"})
    assert state["slept"] == [(10, 1), (10, 1), (10, 2), (10, 3)]
    number = np.packbits(chip.sent[0])[52:54]
    assert bytes(number).hex() == "e0" + "2" + f"{(400 + 251) >> 8:x}"  # 1 + 2 + 255 = 258: 2
    assert chip.modes[-1] == 0  # the radio sleeps
