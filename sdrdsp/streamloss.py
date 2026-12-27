"""Samples a radio lost on their way to the program: how often, and how much.

A radio keeps sending at its sample rate. When the computer or the USB link
cannot keep up, samples are thrown away and the next ones follow without a
seam: a spectrum or a decoder shows nothing odd, only less. Two signs tell:

    overflows   the driver's word. SoapySDR's readStream returns
                SOAPY_SDR_OVERFLOW, or gives samples with SOAPY_SDR_END_ABRUPT,
                "an overflow at the end of these". One report covers everything
                lost since the last read, so it counts events, never samples.
    lost_s      the clock's word: the seconds of signal that never arrived.
                Not every driver reports every loss (docs/monitoring.md).

The delay between the radio and the reader goes up and down with every buffer,
and a program that was late catches up. So the clock looks at the shortest
delay of each few seconds, and of the time behind each overflow: only a loss
raises that for good. An ordinary crystal error (100 ppm, half a millisecond in
five seconds) stays far below the limit. Losses too short for one look add up:
the delay since the start counts too, once it grows faster than any clock is off.

Nothing here is called per block of samples, except for the blocks that say
something was lost, and for a short capture that must be whole (Whole).
"""

from __future__ import annotations

import math
import sys
import time

# Fixed numbers of SoapySDR's API (Errors.h, Constants.h): named here, because
# the reader must also work where the Python module is a stand-in.
TIMEOUT = -1
OVERFLOW = -4
HAS_TIME = 1 << 2
END_ABRUPT = 1 << 3

MAX_ERRORS = 100  # stream errors in a row, without a sample between them: the radio is gone
WINDOW_S = 5.0  # the shortest delay of this long is compared with the one before
WINDOW_LOOKS = 20  # and of at least so many looks
LEAST_S = 0.05  # a longer delay counts as a loss of its own from here
CREEP = 1e-3  # and one that adds up, beyond what clocks do: 200 ppm of the radio, and 500 ppm
# while the system sets its clock right. One buffer of 6.5 ms in 6.5 s is as much
BLOCK = 131072  # samples in one buffer of SoapyRTLSDR and SoapyHackRF, the largest of the four
SAY_S = 10.0  # one line on stderr at most this often

# For a short capture (Whole):
STEP_S = 0.005  # a delay this much longer to the end is a loss. SoapyAirspy's buffer is 6.5 ms
CRYSTAL = 200e-6  # no radio's clock is further off
STAMP_SAMPLES = 2  # the time stamps are exact, but for their rounding
STAMP_RATE = 1e-6  # and for that of the rate they are made with
CATCH_UP_S = 1.0  # so much signal is read on, to see whether the reader was only late
GIVE_UP_S = 5.0  # and never for longer than this


def ms(seconds: float) -> str:
    """A length for a message: "0.15 ms", "6.6 ms", "820 ms"."""
    return f"{seconds * 1e3:.{'2g' if seconds < 0.01 else '0f'}} ms"


def told(sr) -> bool:
    """Does this answer of readStream say that samples were lost?"""
    return sr.ret == OVERFLOW or bool(sr.ret > 0 and getattr(sr, "flags", 0) & END_ABRUPT)


class Loss:
    """What one stream lost since it started. Times are seconds since then."""

    __slots__ = (
        "_base", "_least", "_looks", "_low", "_settled", "_since", "_told", "_until",
        "first", "last", "overflows", "rate",
    )  # fmt: skip

    def __init__(self, rate: float = 0.0, block: int = BLOCK):
        """rate: the radio's own. block: samples the driver hands over at once,
        because their delay goes up and down by as much without any loss."""
        self.rate = rate
        self._least = max(LEAST_S, 2 * block / rate) if rate else LEAST_S
        self.overflows = 0
        self.first: float | None = None
        self.last: float | None = None
        self._settled = 0.0
        self._base: float | None = None  # the shortest delay before
        self._told = False  # an overflow began this stretch
        self._since: tuple[float, float] | None = None  # when it began to add up, and from where
        self._stretch(0.0)

    @property
    def any(self) -> bool:
        return self.first is not None

    def _at(self, t: float) -> None:
        if self.first is None:
            self.first = t
        self.last = t

    def _stretch(self, t: float) -> None:
        self._low, self._looks, self._until = math.inf, 0, t + WINDOW_S

    def overflow(self, t: float, times: int = 1) -> None:
        """The driver says that samples were lost just before now."""
        self.overflows += times
        self._at(t)
        if self._base is None and self._looks:
            self._base = self._low
        self._told = True
        self._stretch(t)

    def progress(self, t: float, samples: int) -> None:
        """So many samples have come in t seconds. Call it a few times a second."""
        self._low = min(self._low, t - samples / self.rate)
        self._looks += 1
        if t < self._until or self._looks < WINDOW_LOOKS:
            return
        later = self._low - self._base if self._base is not None else 0.0
        if later > self._least and not self._told:
            self._at(t)
        if self._since is None:
            self._since = (t, self._low)
        began, low = self._since
        if self._told or abs(later) > self._least:
            self._settled = max(0.0, self._settled + later)
            self._since = (began, low + later)
        creep = self._low - self._since[1]
        if abs(creep) > self._least + CREEP * (t - began):
            self._settled = max(0.0, self._settled + creep)
            self._since = (t, self._low)
            if creep > 0:
                self._at(t)
        if self._settled < 0.001 and not self.overflows:
            self.first = self.last = None  # it was only late, and has caught up
        self._base, self._told = self._low, False
        self._stretch(t)

    @property
    def lost_s(self) -> float:
        """Seconds of signal missing, as far as the clock can tell by now."""
        now = self._low - self._base if self._told and self._looks and self._base is not None else 0
        return max(0.0, self._settled + now)

    def counts(self) -> dict:
        """For a result line: the overflows, and the seconds lost once they are known."""
        out: dict = {"overflows": self.overflows}
        if lost := round(self.lost_s, 2):
            out["lost_s"] = lost
        return out

    def text(self) -> str:
        what = []
        if self.overflows:
            what.append(f"{self.overflows} overflow{'' if self.overflows == 1 else 's'}")
        if lost := round(self.lost_s, 1):
            what.append(f"about {lost:g} s of signal missing")
        silent = "" if self.overflows else " The radio's driver did not report it."
        return (
            f"sdrdsp: lost samples: {', '.join(what) or 'some'} since the start.{silent} "
            "A lower sample rate or another USB port helps."
        )


class Whole:
    """Did a short capture come whole? For one that is worth nothing with a gap in it.

    Loss needs some seconds to tell, and leaves out what is short. This looks at
    every read of a capture of a second or so, in two ways:

        the clock    The delay between the radio and the reader goes up when
                     something holds the reader up, and comes back when it has
                     caught up. It stays up only when samples are missing.
        time stamps  Some drivers say when the first sample of a block was taken
                     (SoapyRTLSDR and SoapyBladeRF, also through SoapyRemote). A
                     stamp counts the samples that never came too, so it shows even
                     one lost datagram.

    How long the radio took to start does not matter: the shortest delay of the
    capture itself is what counts, not that since the start."""

    def __init__(self, rate: float):
        self.rate = rate
        self.samples = 0
        self._low = math.inf  # the shortest delay so far
        self._up = 0.0  # how much longer the last one was
        self._least = STEP_S
        self._stamp: tuple[int, int] | None = None  # the first time stamp, and its sample
        self._early = 0.0  # the stamp that was furthest behind the samples
        self._ahead = 0.0  # how far the last one is ahead of that one
        self._exact = 0.0

    def came(self, sr, t: float) -> None:
        """After every read that brought samples. t: a clock in seconds, now."""
        if getattr(sr, "flags", 0) & HAS_TIME:
            if self._stamp is None:
                self._stamp = (sr.timeNs, self.samples)
            seconds = (self.samples - self._stamp[1]) / self.rate
            off = (sr.timeNs - self._stamp[0]) / 1e9 - seconds
            self._early = min(self._early, off)
            self._ahead = off - self._early
            self._exact = STAMP_SAMPLES / self.rate + STAMP_RATE * seconds
        self.samples += sr.ret
        delay = t - self.samples / self.rate
        self._low = min(self._low, delay)
        self._up = delay - self._low
        self._least = STEP_S + CRYSTAL * self.samples / self.rate

    @property
    def late(self) -> bool:
        """The last read came later than it should: a loss, or the reader was held up."""
        return self._up > self._least

    def catch_up(self, read, clock=time.monotonic) -> None:
        """Read on for a moment if the capture ended late, to know which of the two.

        The moment is measured in signal, not in time: a computer that stands still
        for a second right here would use up the time without reading anything. A
        reader that was held up gets twice as much as it was behind."""
        began = clock()
        least = worst = self._up
        since = self.samples
        while self.late and clock() - began < GIVE_UP_S:
            if (self.samples - since) / self.rate >= max(CATCH_UP_S, 2 * worst):
                break
            sr = read()
            if sr.ret > 0:
                self.came(sr, clock())
                least = min(least, self._up)
                if self._up > worst:
                    worst, since = self._up, self.samples
            if told(sr) or sr.ret < 0:
                return  # the delay says no more from here on
        self._up = min(self._up, least)  # what came later than that was only late

    @property
    def lost_s(self) -> float:
        """Seconds missing in what was read, 0 when it is whole. Ask after catch_up()."""
        if self._ahead > self._exact:
            return self._ahead
        return self._up if self.late else 0.0

    def text(self) -> str:
        by = "its time stamps jump" if self._ahead > self._exact else "it came too late"
        return (
            f"about {ms(self.lost_s)} of signal missing, which the radio's driver "
            f"did not report ({by})"
        )


class Teller:
    """Says on stderr what a stream lost, at most every SAY_S seconds.

    SoapySDR and gr-soapy write an "O" for each overflow and never end the
    line. It would grow until sdrbox stops the job for one line of 32 KB, and
    it spoils whatever is printed next, so tell() ends it."""

    def __init__(self, loss: Loss, out=None):
        self.loss, self.out = loss, out
        self._ended = 0  # overflows whose marks have been ended
        self._said = (0, 0.0)
        self._next = float("-inf")

    def tell(self, now: float | None = None, last: bool = False) -> None:
        """Call it about once a second; last: at the end, whatever was said."""
        loss = self.loss
        state = (loss.overflows, round(loss.lost_s, 1))
        if not loss.any or state == self._said:
            return
        now = time.monotonic() if now is None else now
        if now >= self._next or last:
            self._print(loss.text())
            self._said, self._next = state, now + SAY_S
        elif loss.overflows != self._ended:
            self._print("")
        self._ended = loss.overflows

    def _print(self, line: str) -> None:
        print(line, file=self.out or sys.stderr, flush=True)
