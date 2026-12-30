"""Temperature, humidity and pressure from a Bosch BME280, with the formulas of its data
sheet (floating point). It measures once when asked and sleeps in between, so it does not
warm itself."""

import struct
import time

CHIP = 0x60
ID, RESET, CTRL_HUM, STATUS, CTRL_MEAS, CONFIG, DATA = 0xD0, 0xE0, 0xF2, 0xF3, 0xF4, 0xF5, 0xF7
ONCE = 0x25  # temperature and pressure once each, then sleep


class BME280:
    """`read(register, count)` gives bytes, `write(register, value)` writes one."""

    def __init__(self, read, write, wait=time.sleep):
        self.read, self.write, self.wait = read, write, wait
        if read(ID, 1)[0] != CHIP:
            raise RuntimeError("this is not a BME280 (a BMP280 has no humidity)")
        write(RESET, 0xB6)
        wait(0.01)
        self.t = struct.unpack("<Hhh", read(0x88, 6))
        self.p = struct.unpack("<Hhhhhhhhh", read(0x8E, 18))
        e = read(0xE1, 7)
        h2, h3 = struct.unpack("<hB", e[:3])
        h4 = struct.unpack("b", e[3:4])[0] * 16 + (e[4] & 15)
        h5 = struct.unpack("b", e[5:6])[0] * 16 + (e[4] >> 4)
        self.h = (read(0xA1, 1)[0], h2, h3, h4, h5, struct.unpack("b", e[6:7])[0])

    def measure(self):
        """(degrees Celsius, percent, hectopascal)"""
        self.write(CTRL_HUM, 1)
        self.write(CONFIG, 0)
        self.write(CTRL_MEAS, ONCE)
        for _ in range(20):
            self.wait(0.005)
            if not self.read(STATUS, 1)[0] & 8:
                break
        else:
            raise RuntimeError("the BME280 does not finish measuring")
        d = self.read(DATA, 8)
        pressure = d[0] << 12 | d[1] << 4 | d[2] >> 4
        temperature = d[3] << 12 | d[4] << 4 | d[5] >> 4
        if pressure == 0x80000 or temperature == 0x80000:
            raise RuntimeError("the BME280 has not measured")
        return self.convert(temperature, d[6] << 8 | d[7], pressure)

    def convert(self, raw_t, raw_h, raw_p):
        t, p, h = self.t, self.p, self.h
        a = (raw_t / 16384 - t[0] / 1024) * t[1]
        a += (raw_t / 131072 - t[0] / 8192) ** 2 * t[2]
        v = a / 2 - 64000
        w = v * v * p[5] / 32768 + v * p[4] * 2
        w = w / 4 + p[3] * 65536
        v = (1 + (p[2] * v * v / 524288 + p[1] * v) / 524288 / 32768) * p[0]
        pascal = 0
        if v:
            pascal = (1048576 - raw_p - w / 4096) * 6250 / v
            pascal += (p[8] * pascal * pascal / 2147483648 + pascal * p[7] / 32768 + p[6]) / 16
        u = a - 76800
        u = (raw_h - (h[3] * 64 + h[4] / 16384 * u)) * (
            h[1] / 65536 * (1 + h[5] / 67108864 * u * (1 + h[2] / 67108864 * u))
        )
        u *= 1 - h[0] * u / 524288
        return a / 5120, min(100, max(0, u)), pascal / 100
