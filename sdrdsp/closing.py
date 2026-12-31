"""A radio that does not close must not keep its program, and itself, busy for ever.

One run on Windows never ended after it had closed its radio, and kept it for 17 minutes
(issue 421). The cause is not proven, so this is the way out and the evidence at once:
after LIMIT_S the program writes where each of its threads stands and ends itself. Python's
faulthandler does it from a thread of its own, also when a driver holds the interpreter.
"""

from __future__ import annotations

import contextlib
import faulthandler
import sys
import threading
from collections.abc import Iterator

# Closing takes about half a second. A recording may have to wait for a slow disk.
LIMIT_S = 60.0

_lock = threading.Lock()
_open = 0


@contextlib.contextmanager
def limited(what: str = "the radio") -> Iterator[None]:
    """Around stopping a flowgraph and waiting for it."""
    global _open
    # The real one: a test or a caller may have put something without a file in its place.
    err = sys.__stderr__
    note = threading.Timer(LIMIT_S / 4, _tell, (what,))
    note.daemon = True
    with _lock:
        _open += 1
        armed = False
        with contextlib.suppress(AttributeError, OSError, ValueError, RuntimeError):
            faulthandler.dump_traceback_later(LIMIT_S, exit=True, file=err)
            armed = True
    if armed:
        note.start()
    try:
        yield
    finally:
        note.cancel()
        with _lock:
            _open -= 1
            if not _open:  # another radio may still be closing
                faulthandler.cancel_dump_traceback_later()


def _tell(what: str) -> None:
    print(
        f"{what} does not close. This program ends itself in {LIMIT_S * 3 / 4:.0f} s and says"
        " where it stood (please add that to issue 421)",
        file=sys.stderr,
        flush=True,
    )
