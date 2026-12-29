"""Run the normal CLI against the test radio without host scheduling jitter."""

import runpy

import SoapySDR

from sdrdsp import bench


class SampleClock:
    def __init__(self):
        self.now = 100.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


if __name__ == "__main__":
    # The radio advances one clock by the time of both delivered and lost
    # buffers. Leave the rest of Python and the subprocess timeout on real time.
    if not hasattr(SoapySDR, "BUFFER"):
        raise RuntimeError("expected the simulated receiver")
    SoapySDR.time = bench.time = SampleClock()
    runpy.run_module("sdrdsp", run_name="__main__")
