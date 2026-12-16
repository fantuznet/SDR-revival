"""``python -m sdrbox``: the same as the ``sdrbox`` command (used by the Windows bundle)."""

import sys

from .cli import main

sys.exit(main())
