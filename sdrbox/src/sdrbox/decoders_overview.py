"""One glance at the digital decoders, at the top of the Decoders page.

The Decoders page grew a panel per tool — the message log, TETRA, DMR, the
networks across radios, the station watch, the decoder test. This is the
summary that sits above them: for each digital network system, how many
networks are known and how many channels are heard right now, how many radios
are on them and when one was last heard, plus how many watched stations are on
the air or gone quiet. It reads the same views those panels do (receive only),
so it adds no work of its own; it is a map of the page, with a link into each
tool.
"""

from __future__ import annotations

from typing import Any

from .extensions import Extension


class DecodersOverview(Extension):
    name = "decoders_overview"
    script = "decoders_overview.js"
    page = "decode"


def make_extension(args: Any, config: Any, manager: Any) -> DecodersOverview:
    return DecodersOverview()
