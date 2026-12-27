"""The two launchers a station starts through load their own module only (sdrbox/__main__.py)."""

import json
import os
import subprocess
import sys

import pytest

from sdrbox import biastee, cli

# Runs `python -m sdrbox ...`, then tells what of sdrbox it loaded.
TELL = """
import json, runpy, sys
sys.argv = ["sdrbox", *sys.argv[1:]]
try:
    runpy.run_module("sdrbox", run_name="__main__")
except SystemExit as exc:
    print(json.dumps([exc.code, sorted(m for m in sys.modules if m.startswith("sdrbox."))]))
"""
RADIO = """
class Device:
    def __init__(self, args):
        print("opened", args, flush=True)
    def writeSetting(self, key, value):
        print(key, value, flush=True)
    def readSetting(self, key):
        return "false"
"""


@pytest.mark.parametrize("words", [["bias-tee", "launch"], ["gain", "launch"]])
def test_a_launcher_loads_nothing_but_itself(words, capsys):
    argv = [sys.executable, "-c", TELL, *words, "--help"]
    out = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=True).stdout
    shown, _, last = out.strip().rpartition("\n")
    code, loaded = json.loads(last)
    assert code == 0
    for module in ("cli", "manager", "web", "firmware", "openwebrx"):
        assert f"sdrbox.{module}" not in loaded
    with pytest.raises(SystemExit):
        cli.main([*words, "--help"])
    assert shown.split() == capsys.readouterr().out.split()  # the same options


def test_the_other_commands_are_all_there():
    argv = [sys.executable, "-m", "sdrbox", "bias-tee", "info"]
    done = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and "rtlsdr" in done.stdout


def test_the_program_gets_its_own_options_and_ends_with_its_own_code(tmp_path):
    (tmp_path / "SoapySDR.py").write_text(RADIO)
    path = os.pathsep.join(p for p in (str(tmp_path), os.environ.get("PYTHONPATH")) if p)
    program = "import sys; print(sys.argv[1:]); sys.exit(7)"
    argv = biastee.launch_argv(
        sys.executable, "driver=rtlsdr,serial=00000001", "rtlsdr", False,
        [sys.executable, "-c", program, "--state", "on"],
    )  # fmt: skip
    env = {**os.environ, "PYTHONPATH": path}
    done = subprocess.run(argv, capture_output=True, text=True, timeout=60, env=env)
    assert done.returncode == 7, done.stderr
    key = biastee.SOAPY_KEY["rtlsdr"]
    assert done.stdout.splitlines() == [
        "opened driver=rtlsdr,serial=00000001", f"{key} false", "['--state', 'on']",
    ]  # fmt: skip
