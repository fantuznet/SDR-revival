from pathlib import Path

import pytest

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "stations.yaml"


@pytest.fixture
def example_config_path() -> Path:
    return EXAMPLE
