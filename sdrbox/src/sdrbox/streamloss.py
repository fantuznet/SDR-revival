"""What a job prints when its radio loses samples (docs/monitoring.md).

SoapySDR's drivers, GNU Radio's source and rtl_433 write a mark on stderr for
each overflow, `O`, `sO` or (a bladeRF) `0`, and never end that line. A
station's stderr and stdout are one pipe here, so the marks end up in front of
whatever comes next: a decode in JSON, or the heartbeat of a watched receiver.

sdrdsp says it in words too, with the overflows since its start:

    sdrdsp: lost samples: 3 overflows, about 0.8 s of signal missing since ...
"""

from __future__ import annotations

import re

MARK_BYTES = b"Os0"
_MARKS = re.compile(r"(?=[s0]*O)(?:s?O|0)+(?=$|\{|sdrdsp: )")
_SAID = re.compile(r"sdrdsp: lost samples: (?:(\d{1,12}) overflow)?")


def split(line: str) -> tuple[int, str]:
    """(overflows, rest): the marks in front of a line, and the line without them."""
    if line[:1] not in ("O", "s", "0") or not (m := _MARKS.match(line)):
        return 0, line
    marks = m[0]
    # GNU Radio adds its own "sO" to the driver's mark: one overflow, two marks.
    return marks.count("sO") or marks.count("O"), line[m.end() :]


def said(line: str) -> int | None:
    """The overflows since its start that sdrdsp names in this line, 0 for a
    loss the radio's driver did not report, None for any other line."""
    m = _SAID.match(line)
    return int(m[1] or 0) if m else None
