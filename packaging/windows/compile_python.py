"""Compile the Python code of the Windows bundle so that it is still compiled on another PC.

Python keeps compiled code beside a source file and compares the file's time. A ZIP holds
the local time of the PC that packed it, in steps of 2 seconds, so after unpacking most
files looked changed: Python compiled them again at the first start (22 s until the
dashboard answered, 6 s afterwards), and at every start in a folder it may not write to.

Compiled by content instead of time, the files fit everywhere. A source file that
conda-unpack or somebody changes later is still noticed and compiled again.

    python packaging/windows/compile_python.py FOLDER...            (build.ps1)
    python packaging/windows/compile_python.py --check FOLDER...    (smoke.ps1)
"""

from __future__ import annotations

import argparse
import compileall
import importlib.util
import py_compile
import sys
from pathlib import Path

BY_CONTENT = 0b11  # the flags of a .pyc file: by content, and compare at each import


def fits(source: Path) -> bool:
    """Whether Python uses the compiled file of ``source`` as it is, on any computer."""
    try:
        head = Path(importlib.util.cache_from_source(str(source))).read_bytes()[:16]
        found = importlib.util.source_hash(source.read_bytes())
    except OSError:
        return False
    return head == importlib.util.MAGIC_NUMBER + BY_CONTENT.to_bytes(4, "little") + found


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--check", action="store_true", help="only count what is compiled")
    p.add_argument("folders", nargs="+", type=Path)
    args = p.parse_args()
    missing = 0
    for folder in args.folders:
        if not args.check:
            # False when one file is no Python: some packages have templates called .py.
            compileall.compile_dir(
                folder,
                force=True,
                quiet=2,
                workers=0,
                invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH,
            )
        files = [f for f in folder.rglob("*.py") if f.is_file()]
        good = sum(map(fits, files))
        print(f"{folder}: {good} of {len(files)} Python files are compiled")
        # A few templates are no Python, and conda-unpack changes some files at the first start.
        missing += good < 0.95 * len(files) or not files
    return int(bool(missing))


if __name__ == "__main__":
    sys.exit(main())
