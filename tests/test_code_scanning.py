"""CodeQL has to be able to read all of our Python.

A file it cannot read is left out with a warning, and the check stays green.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = ("sdrdsp", "sdrbox/src/sdrbox", "scripts", "tools")
# It takes "coding:" in the first two lines for the name of an encoding, in a
# docstring too, where Python itself wants a comment (PEP 263).
COOKIE = re.compile(r"coding[:=]\s*([-\w.]+)")


def test_no_first_line_reads_as_an_unknown_encoding():
    for folder in FOLDERS:
        for path in (ROOT / folder).rglob("*.py"):
            for line in path.read_text(encoding="utf-8").splitlines()[:2]:
                if found := COOKIE.search(line):
                    assert found[1].lower() in ("utf-8", "utf8"), f"{path}: {line}"


def test_every_folder_of_sdrdsp_is_a_package():
    """Without an __init__.py CodeQL does not follow an import into the folder."""
    folders = {path.parent for path in (ROOT / "sdrdsp").rglob("*.py")}
    assert [str(f) for f in sorted(folders) if not (f / "__init__.py").is_file()] == []
