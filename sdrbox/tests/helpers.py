import os
import sys
import tempfile
import time

PY = sys.executable


def py(code: str) -> list[str]:
    return [PY, "-c", code]


def next_file_tick() -> None:
    """Wait until a change made now gets a later change time than one made before.

    Older kernels (Debian 13's 6.12, for one) stamp files in steps of a few
    milliseconds: two quick writes of the same size can look like one."""
    if os.utime not in os.supports_fd:  # Windows, whose st_ctime is the creation time
        time.sleep(0.02)
        return
    with tempfile.TemporaryFile() as probe:
        os.utime(probe.fileno())
        start = os.fstat(probe.fileno()).st_ctime_ns
        while os.fstat(probe.fileno()).st_ctime_ns - start < 1_000_000:
            time.sleep(0.001)
            os.utime(probe.fileno())


def wait_for(cond, timeout=5.0, step=0.02):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(step)
    return False
