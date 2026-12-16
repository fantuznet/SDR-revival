import os
import sys
import wave
from pathlib import Path

import numpy as np
import pytest
from hypothesis import HealthCheck, settings

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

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


# The position set from the dashboard (/var/lib/sdrbox/location.yaml) must not
# leak into tests run on a real box; tests that set one point this elsewhere.
os.environ["SDRBOX_LOCATION_FILE"] = "/nonexistent/sdrbox-tests/location.yaml"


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
