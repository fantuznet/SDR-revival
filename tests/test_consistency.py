"""Consistency for sdrdsp: the docs show every command and only real ones,
and every --help renders. (sdrbox's side: sdrbox/tests/test_consistency.py.)
"""

import importlib.util
from pathlib import Path

import pytest

from sdrdsp.__main__ import build_parser

pytestmark = pytest.mark.consistency

ROOT = Path(__file__).resolve().parent.parent


def _cli_docs():
    spec = importlib.util.spec_from_file_location("cli_docs", ROOT / "scripts/ci/cli_docs.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_docs_show_every_sdrdsp_command_and_only_real_ones():
    problems = _cli_docs().differences("sdrdsp", build_parser())
    assert problems == [], "\n".join(problems)


def test_every_sdrdsp_subcommand_has_help_that_renders():
    problems = _cli_docs().help_problems("sdrdsp", build_parser())
    assert problems == [], "\n".join(problems)


@pytest.mark.parametrize("name", ["openwebrx", "adsb"])
def test_every_container_has_a_log_limit(name):
    """Docker's default keeps a container's log without any limit (issue 259)."""
    yaml = pytest.importorskip("yaml")
    compose = yaml.safe_load((ROOT / name / "docker-compose.yml").read_text())
    for service in compose["services"].values():
        options = service["logging"]["options"]
        assert service["logging"]["driver"] == "json-file"
        assert options["max-size"] == "10m" and options["max-file"] == "3"
