"""These tests use the code of their own checkout, whatever SDR box is installed (#385)."""

import importlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WHERE = "import sdrdsp, sdrbox; print(sdrdsp.__file__, sdrbox.__file__, sep='\\n')"


def run_pytest(folder, *more, **env):
    argv = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *more]
    return subprocess.run(
        argv, cwd=folder, env={**os.environ, **env}, capture_output=True, text=True, timeout=60
    )


def installed(folder, *packages):
    for package in packages:
        (folder / package).mkdir(parents=True)
        (folder / package / "__init__.py").write_text("__version__ = 'old'\n")
    return str(folder)


def test_the_folder_sdrbox_is_not_the_package():
    """Python takes the folder sdrbox/ for an empty package when it finds no other one.

    pytest.importorskip("sdrbox.commands") left that behind, and the next test
    that wanted sdrbox.cli failed."""
    assert importlib.import_module("sdrbox").__file__
    assert Path(sys.modules["sdrbox"].__file__).parent == ROOT / "sdrbox/src/sdrbox"


def test_an_installed_copy_is_not_what_is_tested(tmp_path):
    old = installed(tmp_path, "sdrdsp", "sdrbox")
    done = run_pytest(ROOT, f"{Path(__file__)}::test_which_code", PYTHONPATH=old)
    assert done.returncode == 0, done.stdout + done.stderr


def test_which_code(tmp_path):
    import sdrbox
    import sdrdsp

    own = [ROOT / "sdrdsp", ROOT / "sdrbox/src/sdrbox"]
    assert [Path(p.__file__).parent for p in (sdrdsp, sdrbox)] == own
    # The programs that a test starts, wherever it starts them.
    argv = [sys.executable, "-c", WHERE]
    done = subprocess.run(argv, cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert [Path(x).parent for x in done.stdout.splitlines()] == own, done.stderr


def test_a_copy_outside_a_checkout_uses_what_is_installed(tmp_path):
    """As scripts/ci/vulkan-test.sh runs one against the installed package."""
    old = installed(tmp_path / "installed", "sdrdsp", "sdrbox")
    copy = tmp_path / "box" / "tests"
    copy.mkdir(parents=True)
    shutil.copy(ROOT / "tests/conftest.py", copy)
    (copy / "test_one.py").write_text(
        "import sdrdsp\ndef test_one():\n    assert sdrdsp.__version__ == 'old'\n"
    )
    done = run_pytest(copy, PYTHONPATH=old)
    assert done.returncode == 0, done.stdout + done.stderr
