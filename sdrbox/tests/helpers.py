import json
import os
import sys
import tempfile
import threading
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


def orbit_elements(name: str, number: int, k: int, epoch) -> dict:
    """Made-up elements (OMM JSON) of a satellite 600 km up, the k-th of many."""
    return {
        "OBJECT_NAME": name, "OBJECT_ID": "2023-001A", "NORAD_CAT_ID": number,
        "EPOCH": epoch.strftime("%Y-%m-%dT%H:%M:%S.000000"), "MEAN_MOTION": 15.0,
        "ECCENTRICITY": 0.001, "INCLINATION": 97.5, "RA_OF_ASC_NODE": k * 47.0 % 360,
        "ARG_OF_PERICENTER": 90.0, "MEAN_ANOMALY": k * 83.0 % 360, "BSTAR": 0.0001,
        "MEAN_MOTION_DOT": 0.0, "MEAN_MOTION_DDOT": 0.0, "EPHEMERIS_TYPE": 0,
        "CLASSIFICATION_TYPE": "U", "ELEMENT_SET_NO": 999, "REV_AT_EPOCH": 1,
    }  # fmt: skip


def amateur_sky(path, epoch):
    """An element file with every satellite of the built-in list, on made-up orbits."""
    from sdrbox import satcatalog

    rows = [
        orbit_elements(s.name, s.norad, k, epoch)
        for k, s in enumerate(satcatalog.builtin().satellites)
    ]
    path.write_text(json.dumps(rows))
    return path


def readers_gone(timeout=10.0):
    """Whether the threads that read a program's output have ended.

    processio waits for them for a limited time only, so on a computer that stood still
    for a moment they can end a little later than the call (#618). None may stay."""
    return wait_for(
        lambda: not [t for t in threading.enumerate() if t.name.startswith("child-")], timeout
    )
