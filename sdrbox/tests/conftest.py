from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor
from sdrbox.web import create_app

from sdrbox import config as cfg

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
