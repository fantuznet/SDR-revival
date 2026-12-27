"""Other processes that read aircraft for `sdrdsp adsb`.

One Python process uses one core. In dense traffic a small computer needs most of one for the
weakest aircraft, so any other program on it costs samples. Blocks of samples hardly depend on
each other: two helpers read them in turn, and the results come back in order. They start when
the decoder needs more than half a core, because each takes some 40 MB (:class:`Later`).

They talk through their standard input and output, so a helper ends by itself when the
process that started it is gone, whatever ended that one.
"""

from __future__ import annotations

import contextlib
import os
import pickle
import signal
import subprocess
import sys
import threading
from collections import deque
from collections.abc import Callable
from pathlib import Path

COUNT = 2
CORES = 4  # not on smaller computers: they have no core left for it


class HelperGone(RuntimeError):
    pass


class Helpers:
    def __init__(self, count: int = COUNT):
        self.count = count
        self._busy: deque[subprocess.Popen] = deque()
        self._free: deque[subprocess.Popen] = deque()
        package = str(Path(__file__).resolve().parents[1])
        path = os.pathsep.join(p for p in (package, os.environ.get("PYTHONPATH")) if p)
        one = {"OPENBLAS_NUM_THREADS": "1", "SDRDSP_FFT_THREADS": "1", "PYTHONPATH": path}
        try:
            for _ in range(count):
                self._free.append(
                    subprocess.Popen(
                        [sys.executable, "-m", "sdrdsp.helpers"],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        env={**os.environ, **one},
                    )
                )
            for helper in self._free:  # they load their libraries at the same time
                self._result(helper)
        except (HelperGone, OSError) as exc:
            self.close()
            raise HelperGone(str(exc)) from exc
        except BaseException:
            self.close()
            raise

    @property
    def free(self) -> bool:
        return bool(self._free)

    @staticmethod
    def _result(helper: subprocess.Popen):
        try:
            return pickle.load(helper.stdout)
        except (EOFError, OSError, pickle.UnpicklingError) as exc:
            raise HelperGone("a helper ended") from exc

    def give(self, job: tuple) -> None:
        """Arguments of `adsb.frames`, for a helper that is free."""
        helper = self._free[0]
        try:
            pickle.dump(job, helper.stdin, protocol=5)
            helper.stdin.flush()
        except OSError as exc:
            raise HelperGone("a helper ended") from exc
        self._busy.append(self._free.popleft())

    def take(self) -> list:
        """The frames of the oldest job."""
        out = self._result(self._busy[0])
        self._free.append(self._busy.popleft())
        return out

    def close(self) -> None:
        everyone = [*self._busy, *self._free]
        self._busy.clear()
        self._free.clear()
        for helper in everyone:
            with contextlib.suppress(OSError):
                helper.stdin.close()
        for helper in everyone:
            try:
                helper.wait(2)
            except subprocess.TimeoutExpired:
                helper.kill()
                helper.wait()
            helper.stdout.close()

    def __enter__(self) -> Helpers:
        return self

    def __exit__(self, *_) -> None:
        self.close()


def for_this_computer() -> Helpers | None:
    if (os.cpu_count() or 1) < CORES:
        return None
    try:
        return Helpers()
    except HelperGone as exc:
        print(f"adsb: reads on one core ({exc})", file=sys.stderr, flush=True)
        return None


class Later:
    """Helpers that start when somebody asks for them, beside the work that goes on."""

    def __init__(self, start: Callable[[], Helpers | None] = for_this_computer):
        self._start = start
        self._thread: threading.Thread | None = None
        self._helpers: Helpers | None = None

    def ask(self) -> bool:
        """True if they start now, False if they were asked for before."""
        if self._thread:
            return False
        self._thread = threading.Thread(target=self._begin, daemon=True)
        self._thread.start()
        return True

    def _begin(self) -> None:
        self._helpers = self._start()

    def ready(self) -> Helpers | None:
        """The helpers once they are ready, to each caller the same."""
        return self._helpers

    def close(self) -> None:
        if self._thread:
            self._thread.join(10)
        if self._helpers:
            self._helpers.close()


def main() -> None:
    # A stop reaches all processes of a station. The first one ends the helpers.
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.SIG_IGN)
    import numpy as np

    from .adsb import frames

    jobs, results = sys.stdin.buffer, sys.stdout.buffer
    sys.stdout = sys.stderr  # nothing else may get between the results
    noise = np.random.default_rng(1).normal(size=(24_000, 2)).astype(np.float32)
    ready = frames(noise.view(np.complex64)[:, 0], 2_400_000)  # loads what it needs later
    while True:
        try:
            pickle.dump(ready, results, protocol=5)
            results.flush()
            ready = frames(*pickle.load(jobs))
        except (EOFError, OSError):
            return


if __name__ == "__main__":
    main()
