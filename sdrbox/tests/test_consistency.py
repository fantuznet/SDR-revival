"""Consistency: the docs, the help texts, the examples and the code agree.

A command renamed in the code but not in docs/, an example that no longer
parses, a version bumped in one place only: each is caught here instead of
by someone following the docs on a fresh box.
"""

from __future__ import annotations

import importlib.util
import re
import tomllib
from pathlib import Path

import pytest
import yaml

from sdrbox import __version__, cli
from sdrbox import config as cfg

pytestmark = pytest.mark.consistency

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("folder", ["openwebrx", "adsb"])
def test_receiver_container_logs_rotate(folder):
    compose = yaml.safe_load((ROOT / folder / "docker-compose.yml").read_text())
    assert compose["services"]
    for service in compose["services"].values():
        assert service["logging"] == {
            "driver": "json-file",
            "options": {"max-size": "10m", "max-file": "3"},
        }


def _cli_docs():
    spec = importlib.util.spec_from_file_location("cli_docs", ROOT / "scripts/ci/cli_docs.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_docs_show_every_sdrbox_command_and_only_real_ones():
    problems = _cli_docs().differences("sdrbox", cli.build_parser())
    assert problems == [], "\n".join(problems)


def test_every_sdrbox_subcommand_has_help_that_renders():
    problems = _cli_docs().help_problems("sdrbox", cli.build_parser())
    assert problems == [], "\n".join(problems)


def _yaml_blocks():
    for path in _cli_docs().markdown_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r"^```ya?ml\n(.*?)^```", text, re.M | re.S):
            block = m.group(1)
            if re.search(r"^devices:", block, re.M) and re.search(r"^stations:", block, re.M):
                yield pytest.param(
                    block, id=f"{path.relative_to(ROOT)}:{text[: m.start()].count(chr(10)) + 1}"
                )


@pytest.mark.parametrize("block", list(_yaml_blocks()))
def test_stations_files_in_the_docs_parse(block):
    """A complete Linux stations file shown in the docs is one sdrbox accepts, on Windows
    too, where /etc/sdrbox is a folder of its own (paths.native)."""
    cfg.parse(yaml.safe_load(block))


def test_example_stations_file_is_valid_and_complete():
    conf = cfg.load(ROOT / "sdrbox/examples/stations.yaml")
    assert conf.devices and conf.stations
    # Every run type is shown once, so the example teaches all of them.
    assert {s.run for s in conf.stations.values()} >= {"openwebrx", "decoder", "recorder"}


def test_versions_agree():
    """pyproject, the sdrbox and sdrdsp packages and the build script read
    the same version (build-debs.sh takes it from sdrbox/__init__.py)."""
    py = tomllib.loads((ROOT / "sdrbox/pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    dsp = re.search(
        r'__version__ = "([^"]+)"',
        (ROOT / "sdrdsp/__init__.py").read_text(encoding="utf-8"),
    )[1]
    assert py == __version__ == dsp
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    released = re.findall(r"^## \[(\d+\.\d+\.\d+)\]", changelog, re.M)
    assert released and released[0] == __version__, (released[:1], __version__)


def test_the_two_aprs_parsers_are_one_file():
    """sdrbox and sdrdsp each ship aprsparse.py so neither needs the other:
    the copies must stay byte for byte the same (edit one, copy it over)."""
    ours = (ROOT / "sdrbox/src/sdrbox/aprsparse.py").read_bytes()
    theirs = (ROOT / "sdrdsp/aprsparse.py").read_bytes()
    assert ours == theirs, "cp sdrdsp/aprsparse.py sdrbox/src/sdrbox/aprsparse.py"


def test_pytest_markers_are_documented():
    """Every marker registered in pyproject.toml is explained in docs/testing.md."""
    conf = tomllib.loads((ROOT / "sdrbox/pyproject.toml").read_text(encoding="utf-8"))
    markers = [m.split(":")[0] for m in conf["tool"]["pytest"]["ini_options"]["markers"]]
    testing = (ROOT / "docs/testing.md").read_text(encoding="utf-8")
    assert [m for m in markers if f"`{m}`" not in testing] == []


def test_every_data_file_is_in_the_package():
    """A file that the list leaves out is missing after `pip install`, not in a checkout (#603)."""
    here = Path(__file__).resolve().parents[1]
    listed = tomllib.loads((here / "pyproject.toml").read_text(encoding="utf-8"))
    patterns = listed["tool"]["setuptools"]["package-data"]["sdrbox"]
    package = here / "src" / "sdrbox"
    data = {
        p.relative_to(package).as_posix()
        for p in package.rglob("*")
        if p.is_file() and p.suffix != ".py" and "__pycache__" not in p.parts
    }
    packed = {p.relative_to(package).as_posix() for g in patterns for p in package.glob(g)}
    assert data - packed == set()
    assert all(any(package.glob(g)) for g in patterns), "a pattern that matches nothing"
