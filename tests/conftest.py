import os
import sys
import wave
from pathlib import Path

import numpy as np
import pytest
from hypothesis import HealthCheck, settings

# These tests use the code of their own checkout, sdrdsp and sdrbox, also where an
# older SDR box is installed, and in the programs they start. sdrbox/conftest.py
# does the same for sdrbox's tests. A copy of a test outside a checkout uses what
# is installed (scripts/ci/vulkan-test.sh).
ROOT = Path(__file__).resolve().parent.parent
OWN = [
    str(folder)
    for folder, package in ((ROOT, "sdrdsp"), (ROOT / "sdrbox" / "src", "sdrbox"))
    if (folder / package / "__init__.py").is_file()
]
if OWN:
    sys.path[:0] = OWN
    inherited = [os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else []
    os.environ["PYTHONPATH"] = os.pathsep.join([*OWN, *inherited])
    # The Windows bundle names its own copy here. Without it sdrbox takes the folder it is in.
    os.environ.pop("SDRBOX_SDRDSP_DIR", None)

# Property tests: fixed examples in pull requests, many random ones nightly
# (HYPOTHESIS_PROFILE=nightly). Same profiles as sdrbox/tests/conftest.py.
settings.register_profile(
    "ci",
    max_examples=100,
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
    print_blob=True,
)
settings.register_profile(
    "nightly",
    parent=settings.get_profile("ci"),
    max_examples=int(os.environ.get("HYPOTHESIS_MAX_EXAMPLES", "3000")),
    derandomize=False,
)
settings.register_profile("dev", parent=settings.get_profile("ci"), max_examples=20)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))


# The position set from the dashboard (/var/lib/sdrbox/location.yaml) and the stations
# file (/etc/sdrbox/stations.yaml) must not leak into tests run on a real box; tests
# that set one point these elsewhere.
os.environ["SDRBOX_LOCATION_FILE"] = "/nonexistent/sdrbox-tests/location.yaml"
os.environ["SDRBOX_STATIONS"] = "/nonexistent/sdrbox-tests/stations.yaml"


@pytest.fixture(autouse=True)
def _keep_the_stations_file():
    """`sdrbox --config FILE` names FILE to its jobs in the environment. A test that runs
    sdrbox's main() in its own process must not hand it to the tests that follow."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("SDRBOX_STATIONS", os.environ["SDRBOX_STATIONS"])
        yield


def read_wav(path):
    with wave.open(str(path)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(float) / 32768


def peak_hz(x, rate=48000):
    x = x - x.mean()
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    return np.fft.rfftfreq(len(x), 1 / rate)[spec.argmax()]


@pytest.fixture
def tmp(tmp_path):
    return tmp_path


def sensor_iq(rate: float, amplitude: float, noise: float) -> np.ndarray:
    """A made-up thermometer: 36 bits, on-off keyed, twelve times over, as Nexus
    sensors send them (a 0.5 ms pulse, then 1 ms for a 0 and 2 ms for a 1)."""
    house, channel, tenths, humidity = 0x5A, 1, 215, 48
    bits = f"{house:08b}10{channel - 1:02b}{tenths:012b}1111{humidity:08b}"
    gaps = [2.0 if b == "1" else 1.0 for b in bits] + [4.0]
    burst = [part for gap in gaps for part in ((1, 0.5), (0, gap))]
    keyed = [(0, 1200.0), *burst * 12, (0, 300.0)]
    key = np.concatenate([np.full(int(ms * rate / 1000), on, np.float32) for on, ms in keyed])
    r = np.random.default_rng(1)
    hiss = r.normal(0, noise, (key.size, 2)) @ [1, 1j]
    return (amplitude * key * np.exp(2j * np.pi * 20e3 / rate * np.arange(key.size)) + hiss).astype(
        np.complex64
    )
