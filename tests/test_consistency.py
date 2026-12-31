"""Consistency for sdrdsp: the docs show every command and only real ones,
and every --help renders. (sdrbox's side: sdrbox/tests/test_consistency.py.)
"""

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from sdrdsp import inventions
from sdrdsp.__main__ import build_parser, main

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


def _commands(parser):
    return parser._subparsers._group_actions[0].choices


def test_a_command_alone_is_the_same_as_among_all():
    """`sdrdsp adsb` builds the command line without the other modules' commands. A module
    listed under another command's name would be missing there."""
    for name, command in _commands(build_parser()).items():
        alone = _commands(build_parser(name))
        assert name in alone, f"sdrdsp {name}: wrong name in build_parser"
        assert alone[name].format_help() == command.format_help()


def test_a_station_does_not_load_the_other_commands():
    """A radio opened seconds later on a Windows PC, because all of them were read first."""
    code = (
        "import sys; from sdrdsp.__main__ import parse; parse(['adsb', 'rtlsdr']); "
        "print(*(m for m in sys.modules if m.startswith('sdrdsp.')))"
    )
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
    loaded = r.stdout.split()
    assert "sdrdsp.adsb" in loaded and "sdrdsp.netwatch" not in loaded, r.stderr
    assert len(loaded) < 40


def test_a_mistake_in_sdrdsp_still_names_all_commands(capsys):
    for argv in (["nonsense"], ["adsb", "rtlsdr", "--no-such-option"], []):
        with pytest.raises(SystemExit) as end:
            main(argv)
        assert end.value.code == 2
        told = capsys.readouterr().err
        assert not argv or ("netwatch" in told and "tx-bands" in told)


def test_the_list_of_guides_names_every_page():
    """Nine guides were missing from it on 2026-12-31: nobody finds a page that no list names."""
    index = (ROOT / "docs/README.md").read_text(encoding="utf-8")
    pages = sorted(p.name for p in (ROOT / "docs").glob("*.md") if p.name != "README.md")
    missing = [name for name in pages if f"]({name}" not in index]
    assert missing == [], f"add a row to docs/README.md for: {', '.join(missing)}"


@pytest.mark.parametrize(
    ("page", "pattern"),
    [
        ("docs/README.md", r"(\d+) receive-only experiments"),
        ("site/index.html", r'id="experiments">(\d+)<'),
    ],
)
def test_the_number_of_experiments_is_right(page, pattern):
    found = re.findall(pattern, (ROOT / page).read_text(encoding="utf-8"))
    assert found == [str(len(inventions.MODULES))]
