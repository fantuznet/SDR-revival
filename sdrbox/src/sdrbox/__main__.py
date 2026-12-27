"""``python -m sdrbox``: the same as the ``sdrbox`` command (used by the Windows bundle).

A station with a bias tee setting or automatic gain starts through `bias-tee launch` and
`gain launch`. These two load their own module only: all of sdrbox takes a second on a small
computer, and on Windows they stay in memory until the station ends.
"""

import argparse
import importlib
import sys

LAUNCHERS = {"bias-tee": "biastee", "gain": "gain"}


def main() -> int:
    module = LAUNCHERS.get(sys.argv[1]) if sys.argv[2:3] == ["launch"] else None
    if module is None:
        from .cli import main as everything

        return everything()
    parser = argparse.ArgumentParser(prog="sdrbox")
    importlib.import_module(f"sdrbox.{module}").add_commands(parser.add_subparsers())
    args = parser.parse_args()
    try:
        return args.func(args, sys.stdout)
    except KeyboardInterrupt:
        return 130  # as cli.main


sys.exit(main())
