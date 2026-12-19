"""Signal events as JSON lines: what a supervisor (sdrbox) reads from stdout.

    channel IQ ──► LevelTracker ──► open/close ──► EventDecoder ──► {"event": ...}
                   5 ms windows     with           signal: every open/close
                   dBFS levels      hysteresis     morse:  decoded text per transmission

Pure numpy, so the logic is tested without GNU Radio; sdrdsp.eventprobe
wraps it in a GNU Radio block. Times ("t") count seconds of stream from the
start, so a recording replayed faster than real time gives the same events.
"""

import json
import math
import os
import signal
import sys
import threading

import numpy as np

from . import morse

KINDS = ("signal", "morse")
MAX_MORSE_MARKS = 1024  # also bound uninterrupted keying on an unattended station

_print_lock = threading.Lock()


def emit(event: dict, out=None) -> None:
    """One JSON object per line, flushed at once so a supervisor sees it live."""
    line = json.dumps(event, separators=(",", ":"))
    with _print_lock:
        stream = out or sys.stdout
        try:
            stream.write(line + "\n")
            stream.flush()
        except BrokenPipeError:
            # The reader went away (supervisor gone, `| head`): stop like Ctrl-C would.
            # This runs on a GNU Radio thread, where an exception would only be logged.
            os.kill(os.getpid(), signal.SIGTERM)


class LevelTracker:
    """Complex samples in, ("open"|"close", t, level) transitions out.

    Opens when a window's mean power rises above threshold_db and closes when
    it falls below threshold_db - hysteresis_db, so noise near the threshold
    does not chatter.
    """

    def __init__(self, rate, threshold_db=-40.0, hysteresis_db=3.0, window_s=0.005):
        self.rate = float(rate)
        self.threshold = float(threshold_db)
        self.release = self.threshold - float(hysteresis_db)
        self.window = max(1, round(self.rate * window_s))
        self.samples = 0  # samples consumed in whole windows
        self._rest = np.zeros(0, dtype=np.complex64)
        self.open_at = None
        self.peak = -math.inf

    @property
    def now(self) -> float:
        return self.samples / self.rate

    def feed(self, x) -> list:
        x = np.concatenate((self._rest, np.asarray(x, dtype=np.complex64)))
        n = len(x) // self.window * self.window
        self._rest = x[n:]
        if n == 0:
            return []
        power = np.mean(np.abs(x[:n].reshape(-1, self.window)) ** 2, axis=1)
        levels = 10 * np.log10(np.maximum(power, 1e-20))
        out = []
        for i, level in enumerate(levels):
            t = (self.samples + i * self.window) / self.rate  # window start
            if self.open_at is None:
                if level > self.threshold:
                    self.open_at, self.peak = t, float(level)
                    out.append(("open", t, float(level)))
            elif level < self.release:
                out.append(("close", t, self.peak))
                self.open_at, self.peak = None, -math.inf
            else:
                self.peak = max(self.peak, float(level))
        self.samples += n
        return out

    def finish(self) -> list:
        if self.open_at is None:
            return []
        out = [("close", self.now, self.peak)]
        self.open_at, self.peak = None, -math.inf
        return out


class EventDecoder:
    """Turns level transitions into the JSON events of one channel.

    kind "signal": {"event": "signal", "state": "open"|"close", ...} per transition.
    kind "morse":  {"event": "morse", "text": "CQ DE ...", "wpm": ...} once a
                   transmission ends (a long silence, or the end of the stream).
    """

    def __init__(self, kind, rate, threshold_db=-40.0, freq=None, name=None, flush_s=1.0):
        if kind not in KINDS:
            raise ValueError(f"unknown event kind {kind!r} (use one of {', '.join(KINDS)})")
        self.kind = kind
        self.tracker = LevelTracker(rate, threshold_db)
        self.base = {}
        if name:
            self.base["channel"] = name
        if freq is not None:
            self.base["freq"] = round(float(freq))
        self.flush_s = flush_s
        self._marks = []  # (start, end) key-down times of the current transmission
        self._peak = -math.inf
        self._open = None

    def _ev(self, **kw) -> dict:
        return {"event": self.kind, **self.base, **kw}

    def feed(self, x) -> list:
        out = []
        for state, t, level in self.tracker.feed(x):
            out += self._transition(state, t, level)
        idle = self.kind == "morse" and self._marks and self._open is None
        if idle and self.tracker.now - self._marks[-1][1] > self._flush_after():
            out += self._flush()
        return out

    def finish(self) -> list:
        out = []
        for state, t, level in self.tracker.finish():
            out += self._transition(state, t, level)
        if self.kind == "morse":
            out += self._flush()
        return out

    def _transition(self, state, t, level) -> list:
        if state == "open":
            self._open = t
            if self.kind == "signal":
                return [self._ev(state="open", t=round(t, 3), level_db=round(level, 1))]
            return []
        start, self._open = self._open, None
        if self.kind == "signal":
            return [
                self._ev(
                    state="close",
                    t=round(t, 3),
                    duration_s=round(t - start, 3),
                    peak_db=round(level, 1),
                )
            ]
        self._marks.append((start, t))
        self._peak = max(self._peak, level)
        return self._flush() if len(self._marks) >= MAX_MORSE_MARKS else []

    def _flush_after(self) -> float:
        # Seven dot units separate words; wait for twice that, at least flush_s.
        unit = morse.timing_unit(self._marks)
        return max(self.flush_s, 14 * unit) if unit else self.flush_s

    def _flush(self) -> list:
        if not self._marks:
            return []
        text, wpm = morse.decode_marks(self._marks)
        ev = self._ev(
            text=text,
            wpm=round(wpm, 1),
            t=round(self._marks[0][0], 3),
            duration_s=round(self._marks[-1][1] - self._marks[0][0], 3),
            peak_db=round(self._peak, 1),
        )
        self._marks, self._peak = [], -math.inf
        return [ev]
