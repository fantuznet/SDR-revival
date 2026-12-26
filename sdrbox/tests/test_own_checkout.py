"""The tests use the code of their own checkout, also where an older SDR box is installed (#385)."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.checkout
ROOT = Path(__file__).resolve().parents[2]


def test_an_installed_copy_is_not_what_is_tested(tmp_path):
    """tests/test_basemap.py loaded it, and tests/test_hamlocal.py failed behind it."""
    for package in ("sdrdsp", "sdrbox"):
        (tmp_path / package).mkdir()
        (tmp_path / package / "__init__.py").write_text("__version__ = 'old'\n")
        (tmp_path / package / "__main__.py").write_text("print('old')\n")
    env = {**os.environ, "PYTHONPATH": str(tmp_path), "SDRBOX_SDRDSP_DIR": str(tmp_path)}
    here = "tests/test_own_checkout.py::test_which_code"
    argv = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", here]
    done = subprocess.run(
        argv, cwd=ROOT / "sdrbox", env=env, capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_which_code(tmp_path):
    from sdrbox.sdrdsp_jobs import default_repo_dir

    import sdrbox
    import sdrdsp

    assert Path(sdrdsp.__file__).parent == ROOT / "sdrdsp"
    assert Path(sdrbox.__file__).parent == ROOT / "sdrbox/src/sdrbox"
    assert default_repo_dir() == ROOT
    # The programs that a test starts, wherever it starts them.
    code = "import sdrdsp, sdrbox; print(sdrdsp.__file__, sdrbox.__file__, sep='\\n')"
    argv = [sys.executable, "-c", code]
    done = subprocess.run(argv, cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert [Path(x).parent for x in done.stdout.splitlines()] == [
        ROOT / "sdrdsp",
        ROOT / "sdrbox/src/sdrbox",
    ], done.stderr
