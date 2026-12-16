"""Keep sdrbox's state folder owned by the service user after `sudo sdrdsp`.

/var/lib/sdrbox belongs to the user `sdr` (sdrbox runs as it). When sdrdsp
runs as root (``sudo sdrdsp rfmap ...``) it still caches there (dem/,
context/, spacewx/), and every folder and file it creates is root's: the
service can no longer add to those caches afterwards. When the command ends,
anything root created there is handed to the folder's owner.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

BOX = Path("/var/lib/sdrbox")


def hand_back(box: Path = BOX) -> int:
    """chown root-owned entries under ``box`` to box's owner. Returns how many."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return 0
    try:
        st = box.stat()
    except OSError:
        return 0
    uid, gid = st.st_uid, st.st_gid
    if uid == 0:  # nothing to hand back to
        return 0
    fixed = 0
    for root, dirs, files in os.walk(box):
        for name in dirs + files:
            p = os.path.join(root, name)
            with contextlib.suppress(OSError):
                if os.lstat(p).st_uid == 0:
                    os.lchown(p, uid, gid)
                    fixed += 1
    return fixed


def at_exit(box: Path = BOX) -> None:
    """Register hand_back for the end of this process when it runs as root."""
    if hasattr(os, "geteuid") and os.geteuid() == 0 and box.is_dir():
        import atexit

        atexit.register(hand_back, box)
