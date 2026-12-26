"""A made-up SoapySDR module with one radio that loses samples. Tests only.

Put this folder on PYTHONPATH and `sdrdsp spectrum --source rtlsdr:serial=1`
opens it like a real one. It keeps to its sample rate by the clock and hands
over 16384 samples at a time: a carrier and a little noise. LOSSY_RADIO says
what it loses: "10:2" throws 2 buffers away after every 10 and reports one
overflow, as SoapyRTLSDR does; "10:2:silent" reports nothing, as a loss that
the driver never learns of.
"""

import os
import time

import numpy as np

SOAPY_SDR_RX = 1
SOAPY_SDR_CF32 = "CF32"
SOAPY_SDR_TIMEOUT = -1
SOAPY_SDR_OVERFLOW = -4
BUFFER = 16384


class _Read:
    def __init__(self, ret):
        self.ret, self.flags, self.timeNs = ret, 0, 0


class Device:
    def __init__(self, args=""):
        every, count, *how = (os.environ.get("LOSSY_RADIO") or "0:0").split(":")
        self.every, self.count, self.silent = int(every), int(count), how == ["silent"]
        self.rate, self.left, self.buffers, self.told = 2.4e6, 0, 0, False
        rng = np.random.default_rng(1)
        noise = rng.standard_normal(BUFFER) + 1j * rng.standard_normal(BUFFER)
        k = np.arange(BUFFER)
        self.samples = (0.1 * np.exp(2j * np.pi * k / 16) + 0.001 * noise).astype(np.complex64)

    def __getattr__(self, name):  # settings, gains and the like: taken, and nothing happens
        return lambda *a, **k: None

    def setSampleRate(self, direction, channel, rate):
        self.rate = rate

    def getSampleRate(self, direction, channel):
        return self.rate

    def hasFrequencyCorrection(self, direction, channel):
        return False

    def listGains(self, direction, channel):
        return ["TUNER"]

    def setupStream(self, direction, fmt):
        return "stream"

    def getStreamMTU(self, stream):
        return BUFFER

    def activateStream(self, stream):
        self.due = time.monotonic()

    def readStream(self, stream, buffs, n, timeoutUs=0):
        if not self.left:
            if self.told:
                self.told = False
                return _Read(SOAPY_SDR_OVERFLOW)
            self.due += BUFFER / self.rate
            self.buffers += 1
            if self.every and self.buffers % self.every == 0:
                self.due += self.count * BUFFER / self.rate
                self.told = not self.silent
            time.sleep(max(0.0, self.due - time.monotonic()))
            self.left = BUFFER
        n = min(n, self.left)
        at = BUFFER - self.left
        buffs[0][:n] = self.samples[at : at + n]
        self.left -= n
        return _Read(n)
