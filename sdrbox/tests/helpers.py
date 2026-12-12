import sys
import time

PY = sys.executable


def py(code: str) -> list[str]:
    return [PY, "-c", code]


def wait_for(cond, timeout=5.0, step=0.02):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(step)
    return False
