#!/usr/bin/env python3
"""Draw docs/img/helix-*.svg for docs/helix-antenna.md: a helix for 1.7 GHz in three
levels, the same design at other frequencies, and two templates in real size (A4).

    python3 tools/make_helix_drawings.py

All sizes come from the constants here, in millimetres. The helix is a normal screw
(right-handed); its axis points to the right in the side views.
"""

import itertools
import math
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "docs" / "img"
C = 299792.458  # mm times MHz
PITCH = 28.0  # from turn to turn
FLAT = 3 / 16  # of the first turn stays low above the plate and matches the cable
BASE = 3.5  # the climb of levels 2 and 3 starts here: it gives the holes in the boards
STRIP = 5.0  # under side of the copper strip above the plate, levels 2 and 3
LOW = STRIP + 1.75  # so the middle of the wire there is held this high
PIPE = 50.0  # outside of a DN50 drain pipe
MID = 57.0  # diameter in the middle of the wire, levels 2 and 3
BOARD = (70.0, 6.0)
WIRE, BACK, PLATE, WOOD, PLASTIC = "#b8651b", "#e0b98f", "#9aa3b2", "#d9b27c", "#dfe5ee"
STYLE = (
    "text{font-family:Inter,Helvetica,Arial,sans-serif;font-size:14px;fill:#1d2330}"
    ".s{font-size:12.5px;fill:#5b6472}.h{font-weight:bold;font-size:17px}"
    ".b{font-weight:bold}.d{stroke:#5b6472;fill:none;stroke-width:1.2}"
)
ARROW = (
    '<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" '
    'markerHeight="8" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" '
    'fill="#5b6472"/></marker><marker id="b" viewBox="0 0 10 10" refX="9" refY="5" '
    'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
    '<path d="M0,0 L10,5 L0,10 z" fill="#1f5fd0"/></marker></defs>'
)


def height(turn: float, low: float = BASE, pitch: float = PITCH) -> float:
    """Of the middle of the wire above the plate, `turn` turns after its start."""
    return low if turn <= FLAT else low + pitch * (turn - FLAT)


def wire_mm(turns: float, across: float, pitch: float = PITCH) -> float:
    return turns * math.hypot(math.pi * across, pitch)


def text(x, y, s, cls="", anchor="start"):
    s = s.replace("&", "&amp;").replace("<", "&lt;")
    return f'<text x="{x:g}" y="{y:g}" class="{cls}" text-anchor="{anchor}">{s}</text>'


def lines(x, y, rows, cls="", step=19):
    return "".join(text(x, y + i * step, r, cls) for i, r in enumerate(rows))


def rect(x, y, w, h, fill, more=""):
    return f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" fill="{fill}" {more}/>'


def line(x1, y1, x2, y2, more='class="d"'):
    return f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" {more}/>'


def size(x1, y1, x2, y2, label, dx=0.0, dy=-6.0, anchor="middle"):
    """A dimension: a line with two arrows and its text."""
    ends = 'class="d" marker-start="url(#a)" marker-end="url(#a)"'
    return line(x1, y1, x2, y2, ends) + text(
        (x1 + x2) / 2 + dx, (y1 + y2) / 2 + dy, label, "b", anchor
    )


def page(name, title, w, h, body):
    (OUT / name).write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" '
        f'height="{h}" role="img"><title>{title}</title><style>{STYLE}</style>\n{ARROW}'
        f'<rect width="{w}" height="{h}" rx="12" fill="#f6f7f9"/>\n'
        + "\n".join(body)
        + "\n</svg>\n",
        encoding="utf-8",
    )


def strands(x0, y0, k, turns, across, thick, front, low=BASE, pitch=PITCH, least=0.0):
    """The half turns towards the viewer (front) or away from them, as polylines."""
    out = []
    steps = 24
    for half in range(round(turns * 2)):
        if (half % 2 == 0) != front:
            continue
        pts = []
        for i in range(steps + 1):
            t = half / 2 + i / steps / 2
            y = y0 - k * across / 2 * math.cos(2 * math.pi * t)
            pts.append(f"{x0 + k * max(least, height(t, low, pitch)):.1f},{y:.1f}")
        out.append(
            f'<polyline points="{" ".join(pts)}" fill="none" stroke="{WIRE if front else BACK}" '
            f'stroke-width="{max(1.5, thick * k):.1f}" stroke-linecap="round"/>'
        )
    return "".join(out)


def handle(x, y, k, long):
    """A piece of broomstick behind the plate, drawn with a break in it."""
    r = 12 * k
    return (
        rect(x - 120, y - r, 120, 2 * r, WOOD, 'stroke="#8a6d3b"')
        + f'<path d="M{x - 66:.1f},{y - r - 4:.1f} l-8,{r / 2 + 2:.1f} l8,{r / 2 + 2:.1f} '
        f"l-8,{r / 2 + 2:.1f} l8,{r / 2 + 2:.1f} h9 l-8,-{r / 2 + 2:.1f} l8,-{r / 2 + 2:.1f} "
        f'l-8,-{r / 2 + 2:.1f} l8,-{r / 2 + 2:.1f} z" fill="#f6f7f9"/>'
        + text(x - 62, y + r + 18, f"handle, {long} cm", "s", "middle")
    )


def behind(cx, cy, k, across, plate, square):
    """The plate from the side of the handle: where the hole is, and which way it winds."""
    p = plate * k / 2
    shape = (
        rect(cx - p, cy - p, 2 * p, 2 * p, "#e5e8ee", f'stroke="{PLATE}" stroke-width="3"')
        if square
        else f'<circle cx="{cx}" cy="{cy}" r="{p:.1f}" fill="#e5e8ee" stroke="{PLATE}" '
        'stroke-width="3"/>'
    )
    r = across * k / 2
    q = r * 1.75
    return (
        shape
        + f'<circle cx="{cx}" cy="{cy}" r="{r:.1f}" fill="none" stroke="{BACK}" stroke-width="5" '
        'stroke-dasharray="7 4"/>'
        + f'<circle cx="{cx}" cy="{cy - r:.1f}" r="6" fill="#c9a227" stroke="#7a621a"/>'
        + f'<path d="M{cx + 0.5 * q:.1f},{cy + 0.87 * q:.1f} A{q:.1f},{q:.1f} 0 0 1 '
        f'{cx - 0.94 * q:.1f},{cy - 0.34 * q:.1f}" fill="none" stroke="#1f5fd0" stroke-width="3" '
        'marker-end="url(#b)"/>'
        + f'<circle cx="{cx}" cy="{cy}" r="2.5" fill="#1d2330"/>'
        + line(cx, cy, cx + p + 26, cy, 'class="d" stroke-dasharray="3 3"')
        + line(cx, cy - r, cx + p + 26, cy - r, 'class="d" stroke-dasharray="3 3"')
        + size(cx + p + 18, cy - r, cx + p + 18, cy, f"{round(across) / 2:g} mm", 8, 5, "start")
    )


def feed(x, y, kind, low):
    """The start of the wire, ten times enlarged: plate, hole, strip and gap."""
    k = 9.0
    strip = kind != "cable"
    top = y - k * (low + (1.5 if strip else 0))  # middle of the wire
    edge = y - k * low  # what the gap is measured to
    out = [rect(x - 110, y, 340, 9, PLATE)]
    if kind == "cable":
        out += [
            rect(x - 21, y - 1, 42, 78, "#fbfbfb", 'stroke="#5b6472"'),
            rect(x - 32, y + 22, 11, 55, "#c9ced8", 'stroke="#5b6472"'),
            rect(x + 21, y + 22, 11, 55, "#c9ced8", 'stroke="#5b6472"'),
            rect(x - 42, y + 32, 10, 45, "#3b4252"),
            rect(x + 32, y + 32, 10, 45, "#3b4252"),
            f'<path d="M{x - 70},{y + 10} h49 v12 h-11 q-6,-6 -38,-6 z '
            f'M{x + 70},{y + 10} h-49 v12 h11 q6,-6 38,-6 z" fill="#c9ced8" stroke="#5b6472"/>',
            rect(x - 5, top, 10, y + 77 - top, WIRE),
            text(x + 84, y + 34, "shield spread flat and", "s"),
            text(x + 84, y + 50, "soldered all around", "s"),
        ]
    else:
        out += [
            rect(x - 21, y - 1, 42, 11, "#fbfbfb", 'stroke="#5b6472"'),
            rect(x - 58, y + 10, 116, 13, "#d9b64a", 'stroke="#7a621a"'),
            rect(x - 26, y + 23, 52, 46, "#d9b64a", 'stroke="#7a621a"'),
            rect(x - 5, top, 10, y + 10 - top, WIRE),
            text(x + 70, y + 40, f"{kind} socket,", "s"),
            text(x + 70, y + 56, "screwed to the plate", "s"),
            rect(x - 8, edge - 5, 200, 5, "#c9a227", 'stroke="#7a621a" stroke-width="0.8"'),
            text(x + 200, edge + 4, "strip", "s"),
        ]
    w = 9 if kind == "cable" else 13
    out.append(
        f'<path d="M{x},{top:.1f} H{x + 190} l45,-26" fill="none" stroke="{WIRE}" '
        f'stroke-width="{w}" stroke-linecap="round" stroke-linejoin="round"/>'
    )
    out.append(size(x - 60, edge, x - 60, y, "", 0, 0))
    out.append(line(x - 74, edge, x - 8, edge, 'class="d" stroke-dasharray="3 3"'))
    out.append(text(x - 70, (edge + y) / 2 + 2, f"{low:g} mm", "b", "end"))
    out.append(size(x, top - 24, x + 190, top - 24, f"first {35 if strip else 30} mm stay low"))
    return "".join(out)


def side(turns, across, low, k, x0, y0):
    end = height(turns, low)
    first, second = height(5.0, low), height(6.0, low)
    foot = y0 + 108 * k
    return [
        line(x0 + k * first, y0 - k * across / 2 - 8, x0 + k * first, y0 - k * 48),
        line(x0 + k * second, y0 - k * across / 2 - 8, x0 + k * second, y0 - k * 48),
        size(x0 + k * first, y0 - k * 45, x0 + k * second, y0 - k * 45, f"{PITCH:g} mm"),
        line(x0 + k * end, y0 + 4, x0 + k * end, foot + 6, 'class="d" stroke-dasharray="3 3"'),
        size(x0, foot, x0 + k * end, foot, f"{turns} turns, {round(end)} mm"),
    ]


def rimmed(x0, y0, k, plate, rim):
    p = plate * k / 2
    out = rect(x0 - 6, y0 - p, 6, 2 * p, PLATE)
    if rim:
        out += rect(x0 - 6, y0 - p, rim * k + 6, 5, PLATE) + rect(
            x0 - 6, y0 + p - 5, rim * k + 6, 5, PLATE
        )
    return out


def level1():
    turns, across, low = 9, PIPE + 1.8, 2.0
    k, x0, y0 = 1.9, 190, 245
    dims = side(turns, across, low, k, x0, y0)
    pipe = 270 * k
    body = [
        text(30, 34, "Level 1: drain pipe and biscuit tin, one evening", "h"),
        handle(x0 - 6, y0, k, 25),
        rimmed(x0, y0, k, 200, 30),
        strands(x0, y0, k, turns, across, 1.8, False, low),
        rect(x0, y0 - k * 25, pipe, k * 50, PLASTIC, 'stroke="#9aa3b2" fill-opacity="0.8"'),
        rect(x0, y0 - k * 22, 25 * k, k * 44, WOOD, 'stroke="#8a6d3b" opacity="0.55"'),
        strands(x0, y0, k, turns, across, 1.8, True, low),
        *dims,
        size(x0 + pipe + 16, y0 - k * 25, x0 + pipe + 16, y0 + k * 25, "50 mm", 8, 5, "start"),
        text(x0 + 66, y0 + k * 25 + 20, "drain pipe DN50, 270 mm long", "s"),
        text(x0 + 66, y0 + k * 25 + 37, "wooden block inside, 25 mm, holds pipe and handle", "s"),
        text(
            x0 + 66, y0 - 100 * k + 12, "lid of a biscuit tin, 17 to 20 cm, rim to the front", "s"
        ),
        text(30, 494, "From behind", "h"),
        behind(125, 612, 0.95, across, 200, False),
        text(330, 494, "The start of the wire, enlarged", "h"),
        feed(450, 600, "cable", low),
        text(330, 710, "No strip needed: this low, the wire fits", "s"),
        text(330, 727, "a 75 ohm television cable by itself.", "s"),
        text(730, 494, "You need", "h"),
        lines(
            730,
            520,
            [
                "1.7 m house wire 2.5 mm²,",
                "   stripped bare (1.8 mm thick)",
                "270 mm of drain pipe DN50 (HT)",
                "tin lid, 17 cm or wider, not alu",
                "25 cm of broomstick, 2 screws",
                "wooden block, 46 mm round",
                "television cable with an F plug",
                "adapter F to SMA",
                "clear tape, solder",
            ],
        ),
        text(20, 727, "Going away from you, the wire turns clockwise.", "s"),
    ]
    page("helix-level-1.svg", "Helix, level 1: on a drain pipe with a tin lid", 1000, 745, body)


def holes(turns, low=BASE):
    """Middle of each hole above the plate: the row of the socket, and the row opposite."""
    return (
        [height(t, low) for t in range(1, turns + 1)],
        [height(t + 0.5, low) for t in range(turns)],
    )


def board(x0, y0, k, turns, long, drill):
    near, far = holes(turns)
    w = BOARD[0]
    notch = f"M{x0},{y0 + k * w / 2:.1f} V{y0 - k * 15:.1f} h{14 * k:.1f} V{y0 - k * w / 2:.1f} "
    out = (
        f'<path d="{notch}H{x0 + long * k:.1f} V{y0 + k * w / 2:.1f} z" fill="{PLASTIC}" '
        'fill-opacity="0.85" stroke="#9aa3b2"/>'
    )
    for row, sign in ((near, -1), (far, 1)):
        for z in row:
            out += (
                f'<circle cx="{x0 + k * z:.1f}" cy="{y0 + sign * k * MID / 2:.1f}" r="{drill / 2 * k:.1f}" '
                'fill="#fff" stroke="#5b6472"/>'
            )
    return out


def level2():
    turns, long = 10, 290
    k, x0, y0 = 1.9, 190, 245
    dims = side(turns, MID, BASE, k, x0, y0)
    end = x0 + long * k
    body = [
        text(30, 34, "Level 2: open wire on a kitchen cutting board, one afternoon", "h"),
        handle(x0 - 6, y0, k, 25),
        rimmed(x0, y0, k, 200, 30),
        strands(x0, y0, k, turns, MID, 2.5, False, least=LOW),
        board(x0, y0, k, turns, long, 4),
        rect(x0, y0 - 12.5 * k, 15 * k, 25 * k, WOOD, 'stroke="#8a6d3b"'),
        strands(x0, y0, k, turns, MID, 2.5, True, least=LOW),
        *dims,
        size(end + 14, y0 - k * 35, end + 14, y0 + k * 35, "70 mm", 7, -14, "start"),
        text(
            x0 + 66,
            y0 + k * 35 + 20,
            "plastic board 70 x 290 mm, 5 to 6 mm thick, a hole of 4 mm every half turn",
            "s",
        ),
        text(
            x0 + 66,
            y0 + k * 35 + 37,
            "a small wooden block on each side holds it to the plate",
            "s",
        ),
        text(x0 + 66, y0 - 100 * k + 12, "metal plate or cake tin, 20 cm, rim 3 cm high", "s"),
        text(30, 494, "From behind", "h"),
        behind(125, 612, 0.95, MID, 200, True),
        text(330, 494, "The start of the wire, enlarged", "h"),
        feed(450, 600, "SMA", STRIP),
        text(330, 710, "Copper strip, 10 mm wide and 35 mm long, soldered", "s"),
        text(330, 727, "under the wire. Bend it up or down to tune.", "s"),
        text(730, 494, "You need", "h"),
        lines(
            730,
            520,
            [
                "2.0 m of bare copper wire, 2.5 mm",
                "   (or 4 mm² earth wire, stripped)",
                "cutting board of plastic (PE, PP)",
                "metal plate, 20 x 20 cm",
                "SMA socket with flange, long pin",
                "copper strip, 10 x 35 mm",
                "2 wooden blocks 15 x 15 x 25 mm",
                "25 cm of broomstick, 6 screws",
                "50 ohm cable with SMA plugs",
            ],
        ),
        text(20, 727, "Going away from you, the wire turns clockwise.", "s"),
    ]
    page("helix-level-2.svg", "Helix, level 2: open wire on a plastic board", 1000, 745, body)


def level3():
    turns, long = 11, 320
    k, x0, y0 = 1.9, 190, 245
    dims = side(turns, MID, BASE, k, x0, y0)
    tube = 335 * k
    body = [
        text(30, 34, "Level 3: for outdoors, with cross, cover and amplifier", "h"),
        rect(x0 - 118, y0 - 78, 100, 46, "#fff", 'stroke="#1f5fd0" stroke-width="2"'),
        text(x0 - 68, y0 - 58, "filter and", "s", "middle"),
        text(x0 - 68, y0 - 42, "amplifier", "s", "middle"),
        rect(x0 - 18, y0 - 59, 12, 10, "#d9b64a", 'stroke="#7a621a"'),
        rect(x0 - 76, y0 - 12, 70, 24, "#6b7280"),
        f'<path d="M{x0 - 58},{y0 + 12} h20 l22,110 h-14 l-18,-80 l-18,80 h-14 z" fill="#6b7280"/>',
        text(x0 - 48, y0 + 142, "camera tripod", "s", "middle"),
        rimmed(x0, y0, k, 200, 30),
        rect(x0, y0 - k * 37.5, tube, k * 75, "#ffffff", 'stroke="#5b6472" stroke-dasharray="6 4"'),
        rect(x0 + tube - 6, y0 - k * 40, 10, k * 80, "#9aa3b2"),
        strands(x0, y0, k, turns, MID, 3, False, least=LOW),
        board(x0, y0, k, turns, long, 4.5),
        rect(x0, y0 - 3 * k, long * k, 6 * k, "#c5cedb", 'stroke="#9aa3b2"'),
        strands(x0, y0, k, turns, MID, 3, True, least=LOW),
        *dims,
        text(
            x0 + 66,
            y0 + k * 37.5 + 19,
            "cover: drain pipe DN75, 335 mm and its socket for the plug, sealed at the plate",
            "s",
        ),
        text(
            x0 + 66,
            y0 + k * 37.5 + 36,
            "two boards 70 x 320 mm, slotted into a cross: four holes in each turn",
            "s",
        ),
        text(x0 + 66, y0 - 100 * k + 12, "aluminium or copper, 20 cm, rim 3 cm high", "s"),
        text(30, 494, "From behind", "h"),
        behind(125, 612, 0.95, MID, 200, False),
        text(330, 494, "The start of the wire, enlarged", "h"),
        feed(450, 600, "N", STRIP),
        text(330, 710, "Strip as in level 2. Tune it with the cover on,", "s"),
        text(330, 727, "on a network analyser, 1690 to 1710 MHz.", "s"),
        text(730, 494, "You need", "h"),
        lines(
            730,
            520,
            [
                "2.2 m of copper wire, 3 mm",
                "2 boards of PE or PTFE, 6 mm",
                "4 wooden cubes of 12 mm, screws",
                "round plate with rim, 20 cm",
                "N socket, copper strip 10 x 35 mm",
                "filter and amplifier for 1.69 GHz",
                "drain pipe DN75, plug, silicone",
                "bracket with a 1/4 inch nut (tripod)",
                "Ultraflex 10 or similar cable",
            ],
        ),
        text(20, 727, "Going away from you, the wire turns clockwise.", "s"),
    ]
    page("helix-level-3.svg", "Helix, level 3: with cross, cover and amplifier", 1000, 745, body)


def sizes():
    body = [
        text(30, 34, "The same design at other frequencies, drawn to one scale", "h"),
    ]
    k = 0.62
    rows = (
        # MHz, turns, place, wire, plate, what for
        (436, 7, 60, 300, 6, 700, "436 MHz: amateur satellites"),
        (1296, 10, 700, 160, 3, 230, "1296 MHz: 23 cm amateur band"),
        (1700, 10, 700, 350, 2.5, 200, "1525 to 1710 MHz: weather, Inmarsat, Iridium"),
        (2395, 10, 700, 515, 2, 140, "2395 MHz: television from the ISS"),
    )
    for freq, turns, x, y, thick, plate, what in rows:
        across, pitch, low = (v * 1700 / freq for v in (MID, PITCH, BASE))
        long = height(turns, low, pitch)
        top = y - plate * k / 2
        shape = (
            f"{turns} turns, {long / 10:.0f} cm long, {across / 10:.1f} cm across, "
            f"plate {plate / 10:g} cm"
        )
        body += [
            rect(x - 5, top, 5, plate * k, PLATE),
            strands(x, y, k, turns, across, thick, False, low, pitch),
            line(x, y, x + long * k, y, f'stroke="{WOOD}" stroke-width="4"'),
            strands(x, y, k, turns, across, thick, True, low, pitch),
            text(x - 5 + (17 if freq == 436 else 0), top + (24 if freq == 436 else -24), what, "b"),
            text(x - 5 + (17 if freq == 436 else 0), top + (42 if freq == 436 else -8), shape, "s"),
        ]
    body.append(line(60, 555, 60 + 200 * k, 555, 'stroke="#1d2330" stroke-width="3"'))
    body.append(text(60 + 200 * k + 10, 560, "20 cm", "s"))
    page("helix-sizes.svg", "The helix at 436, 1296, 1700 and 2395 MHz, to scale", 1120, 580, body)


def a4(name, title, body):
    style = (
        "text{font-family:Inter,Helvetica,Arial,sans-serif;font-size:3.4px;fill:#1d2330}"
        ".s{font-size:2.8px;fill:#5b6472}.h{font-weight:bold;font-size:5px}.b{font-weight:bold}"
    )
    bar = (
        line(20, 288, 120, 288, 'stroke="#000" stroke-width="0.4"')
        + line(20, 286, 20, 290, 'stroke="#000" stroke-width="0.4"')
        + line(120, 286, 120, 290, 'stroke="#000" stroke-width="0.4"')
        + text(123, 289, "100 mm long. If it is not: print at 100 %, do not fit.", "s")
    )
    (OUT / name).write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 210 297" width="210mm" '
        f'height="297mm" role="img"><title>{title}</title><style>{style}</style>\n'
        '<rect width="210" height="297" fill="#fff"/>\n' + "\n".join([*body, bar]) + "\n</svg>\n",
        encoding="utf-8",
    )


def template_pipe():
    turns, around = 9, math.pi * PIPE
    x0, foot = 20.0, 281.0
    seam = 0.25  # of a turn between the left edge and the start
    long = 253.0
    body = [
        text(20, 13, "Level 1: wrap this around the DN50 pipe", "h"),
        text(
            20,
            19,
            "Cut out along the grey line, printed side out, lower edge on the plate. The brown lines meet at the seam.",
            "s",
        ),
        text(
            20,
            23,
            "The wire lies on the brown line, 9 turns. Cut the small notch at S out of the pipe: there the cable comes through.",
            "s",
        ),
        rect(x0, foot - long, around, long, "none", 'stroke="#9aa3b2" stroke-width="0.3"'),
        rect(x0 + around, foot - long, 10, long, "#eef1f6"),
        f'<text transform="translate({x0 + around + 6:.1f},{foot - 110:.1f}) rotate(-90)" class="s">'
        "glue the other edge over this strip</text>",
    ]
    cuts = sorted({0.0, FLAT, float(turns), *(n - seam for n in range(1, turns + 1))})
    for a, b in itertools.pairwise(cuts):
        n = math.floor(a + seam + 1e-9)
        xa, xb = (a + seam - n) * around, (b + seam - n) * around
        body.append(
            line(
                x0 + xa,
                foot - height(a, 2.0),
                x0 + xb,
                foot - height(b, 2.0),
                f'stroke="{WIRE}" stroke-width="0.8" stroke-linecap="round"',
            )
        )
    s = x0 + seam * around
    body += [
        rect(s - 4, foot - 5, 8, 5, "none", 'stroke="#1f5fd0" stroke-width="0.4"'),
        text(s, foot - 7, "S, start", "b", "middle"),
        text(x0 + seam * around + 3, foot - height(turns, 2.0) + 6, "end", "b"),
        text(s + FLAT * around + 6, foot - 17, "up to here it lies low, then it climbs", "s"),
        line(
            s + FLAT * around,
            foot - 3,
            s + FLAT * around + 5,
            foot - 16,
            'stroke="#5b6472" stroke-width="0.2"',
        ),
    ]
    a4("helix-template-pipe.svg", "Template in real size for the drain pipe, level 1", body)


def template_board():
    near, far = holes(11)
    half, w, foot = 160.0, BOARD[0], 215.0
    body = [
        text(20, 13, "Levels 2 and 3: drill the board", "h"),
        text(
            20,
            19,
            "Two parts of one board: glue the upper part on the line A of the lower one. Drill 4 mm (level 3: 4.5 mm).",
            "s",
        ),
        text(
            20,
            23,
            "Level 2 ends after turn 10 (board 290 mm), level 3 after turn 11 (320 mm).",
            "s",
        ),
        text(
            20, 27, "Second board of level 3: the same holes, all 7 mm farther from the plate.", "s"
        ),
        text(
            20,
            31,
            "Seen from the handle, the free corner of the second board is a quarter turn clockwise from the socket.",
            "s",
        ),
        text(
            20,
            35,
            "Level 3: slots as wide as the board is thick, half its length: in one from the far end, in the other from the plate.",
            "s",
        ),
    ]
    for part, x0 in ((0, 20.0), (1, 112.0)):
        base = part * half
        long = half if part == 0 else 320 - half
        if part == 0:
            body.append(
                f'<path d="M{x0},{foot} H{x0 + w - 20} v-14 h20 V{foot - long} H{x0} z" fill="none" '
                'stroke="#5b6472" stroke-width="0.3"/>'
            )
            body.append(text(x0 + w - 19, foot - 5, "free for the", "s"))
            body.append(text(x0 + w - 19, foot - 1.5, "socket", "s"))
            body.append(text(x0 + 2, foot - 2, "this edge on the plate", "s"))
        else:
            body.append(
                rect(x0, foot - long, w, long, "none", 'stroke="#5b6472" stroke-width="0.3"')
            )
            body.append(
                line(
                    x0,
                    foot - (290 - base),
                    x0 + w,
                    foot - (290 - base),
                    'stroke="#1f5fd0" stroke-width="0.3" stroke-dasharray="2 1"',
                )
            )
            body.append(
                text(x0 + w / 2, foot - (290 - base) - 1, "level 2 ends here", "s", "middle")
            )
        edge = foot - long if part == 0 else foot
        body.append(text(x0 + w / 2, edge + 4 if part == 0 else edge - 2, "A", "b", "middle"))
        body.append(
            line(
                x0 + w / 2,
                foot,
                x0 + w / 2,
                foot - long,
                'stroke="#9aa3b2" stroke-width="0.2" stroke-dasharray="4 1 1 1"',
            )
        )
        for row, x, side_ in ((near, x0 + w / 2 + MID / 2, -1), (far, x0 + w / 2 - MID / 2, 1)):
            for z in row:
                if not base <= z < base + long:
                    continue
                y = foot - (z - base)
                body += [
                    f'<circle cx="{x}" cy="{y:.2f}" r="2" fill="none" stroke="{WIRE}" stroke-width="0.3"/>',
                    line(x - 2.5, y, x + 2.5, y, 'stroke="#1d2330" stroke-width="0.15"'),
                    line(x, y - 2.5, x, y + 2.5, 'stroke="#1d2330" stroke-width="0.15"'),
                    text(x + side_ * 4, y + 1, f"{z:.1f}", "s", "end" if side_ < 0 else "start"),
                ]
    body += [
        text(20, 226, "Numbers: millimetres from the plate to the middle of the hole."),
        text(20, 231, "The two rows are 57 mm apart."),
        text(
            20,
            239,
            "Wind the wire around a pipe of 50 mm, let it spring open, and turn it into the",
        ),
        text(20, 244, "holes like a corkscrew. The first quarter turn at the plate stays free:"),
        text(20, 249, "it becomes the low part with the copper strip."),
    ]
    a4("helix-template-board.svg", "Template in real size for the boards of levels 2 and 3", body)


def main():
    level1()
    level2()
    level3()
    sizes()
    template_pipe()
    template_board()


if __name__ == "__main__":
    main()
