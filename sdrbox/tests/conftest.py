import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, settings
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor
from sdrbox.web import create_app

from sdrbox import config as cfg

# Property tests: fixed examples in pull requests (a red build is never luck),
# many random ones in the nightly workflow (HYPOTHESIS_PROFILE=nightly).
settings.register_profile(
    "ci",
    max_examples=100,
    derandomize=True,
    deadline=None,  # shared CI runners stall; speed is not what these test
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

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "stations.yaml"


@pytest.fixture
def example_config_path() -> Path:
    return EXAMPLE


@pytest.fixture
def client(example_config_path, tmp_path):
    m = Manager(
        cfg.load(example_config_path),
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    app = create_app(
        m, health_interval=3600, health_log=tmp_path / "health.log", openwebrx_url="http://box:8073"
    )
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:
        c.manager = m
        c.log = tmp_path / "health.log"
        yield c
