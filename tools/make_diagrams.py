#!/usr/bin/env python3
"""Draw the explanatory diagrams in docs/img/ (plain SVG, no tools needed):

- architecture.svg   radios -> sdrbox -> jobs -> dashboard, the big picture
- tdoa-principle.svg how time differences become a position
- demo-site.svg      how the demo website is built from the repo's own code

    python3 tools/make_diagrams.py
"""

from __future__ import annotations

import math
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "docs" / "img"
INK, MUTED, LINE, FILL, ACCENT, RF, OK, WARN, FIX = (
    "#1d2330",
    "#667085",
    "#c9ced6",
    "#f6f7f9",
    "#2457c5",
    "#257de0",
    "#12805c",
    "#b54708",
    "#d62728",
)
FONT = "font-family='Inter, Helvetica, Arial, sans-serif'"


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def text(x, y, s, size=13, color=INK, weight="normal", anchor="middle"):
    return (
        f"<text x='{x:.1f}' y='{y:.1f}' font-size='{size}' fill='{color}' font-weight='{weight}' "
        f"text-anchor='{anchor}' {FONT}>{esc(s)}</text>"
    )


def box(x, y, w, h, title, lines=(), color=INK, fill="white", size=14):
    out = [
        f"<rect x='{x}' y='{y}' width='{w}' height='{h}' rx='10' fill='{fill}' stroke='{color}' stroke-width='1.6'/>",
        text(x + w / 2, y + 22, title, size, color, "bold"),
    ]
    for i, ln in enumerate(lines):
        out.append(text(x + w / 2, y + 42 + 17 * i, ln, 12, MUTED))
    return "".join(out)


def arrow(x1, y1, x2, y2, color=MUTED, label="", dashed=False):
    a = math.atan2(y2 - y1, x2 - x1)
    hx, hy = x2 - 9 * math.cos(a), y2 - 9 * math.sin(a)
    left = (hx + 5 * math.sin(a), hy - 5 * math.cos(a))
    right = (hx - 5 * math.sin(a), hy + 5 * math.cos(a))
    dash = " stroke-dasharray='5 4'" if dashed else ""
    out = (
        f"<line x1='{x1:.1f}' y1='{y1:.1f}' x2='{hx:.1f}' y2='{hy:.1f}' stroke='{color}' stroke-width='1.6'{dash}/>"
        f"<polygon points='{x2:.1f},{y2:.1f} {left[0]:.1f},{left[1]:.1f} {right[0]:.1f},{right[1]:.1f}' fill='{color}'/>"
    )
    if label:
        out += text((x1 + x2) / 2, (y1 + y2) / 2 - 6, label, 11, MUTED)
    return out


def svg(w, h, body, title):
    return (
        f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {w} {h}' width='{w}' height='{h}' role='img'>"
        f"<title>{esc(title)}</title><rect width='{w}' height='{h}' fill='{FILL}' rx='12'/>{body}</svg>\n"
    )


def architecture() -> str:
    b = [text(490, 34, "SDR box: one PC, several receivers, one page", 18, INK, "bold")]
    radios = [
        ("RTL-SDR ×3", "ADS-B, ISM, APRS"),
        ("Airspy R2", "HF (upconverter), sats"),
        ("bladeRF", "VHF/UHF in OpenWebRX+"),
        ("HackRF", "free for SDR++ / GNU Radio"),
    ]
    for i, (name, use) in enumerate(radios):
        y = 64 + 82 * i
        b.append(box(24, y, 200, 62, name, [use], RF))
        b.append(arrow(224, y + 31, 330, 200, RF, "USB" if i == 0 else ""))
    b.append(
        box(
            330,
            120,
            250,
            170,
            "sdrbox",
            [
                "finds radios by serial",
                "leases each to one job",
                "stations.yaml, schedules",
                "health checks, restarts",
                "TDOA hunts, calibration",
                "transmits only if allowed",
            ],
            ACCENT,
        )
    )
    jobs = [
        ("Decoders", "readsb, rtl_433, direwolf"),
        ("OpenWebRX+", "listen in a browser"),
        ("sdrdsp", "GNU Radio receivers, recorders"),
        ("Free", "SDR++, GNU Radio by hand"),
    ]
    for i, (name, what) in enumerate(jobs):
        y = 64 + 82 * i
        b.append(box(680, y, 260, 62, name, [what], OK))
        b.append(arrow(580, 205, 680, y + 31, OK))
    b.append(
        box(
            330,
            340,
            250,
            70,
            "Dashboard :8080",
            ["receivers, stations, decodes,", "maps, workbench"],
            WARN,
        )
    )
    b.append(arrow(455, 290, 455, 340, WARN))
    b.append(box(680, 400, 260, 52, "Message store, captures", [], MUTED, size=13))
    b.append(arrow(810, 370, 810, 400, MUTED))
    b.append(arrow(680, 426, 580, 390, MUTED, dashed=True))
    b.append(text(24 + 100, 420, "TX is off by default: licensed bands,", 11, MUTED))
    b.append(text(24 + 100, 436, "by hand, with a guard and a time limit", 11, MUTED))
    return svg(980, 470, "".join(b), "SDR box architecture")


def tdoa_principle() -> str:
    w, h = 980, 470
    b = [text(w / 2, 34, "TDOA: where the time differences cross", 18, INK, "bold")]
    nodes = {"pc": (210, 300), "pi-north": (260, 120), "pi-east": (440, 270)}
    tx = (380, 190)
    # Rings of the wavefront spreading from the transmitter.
    for r in (40, 80, 120, 160):
        b.append(
            f"<circle cx='{tx[0]}' cy='{tx[1]}' r='{r}' fill='none' stroke='{FIX}' stroke-opacity='{0.5 - r / 400:.2f}'/>"
        )
    # Hyperbolas: points whose distance difference to two nodes is constant
    # (x = a cosh t, y = b sinh t around the foci's midpoint).
    for pa, pb in ((nodes["pc"], nodes["pi-north"]), (nodes["pc"], nodes["pi-east"])):
        d0 = math.dist(tx, pa) - math.dist(tx, pb)
        c = math.dist(pa, pb) / 2
        ax = d0 / 2  # signed: the branch on the transmitter's side
        bx = math.sqrt(c * c - ax * ax)
        mx, my = (pa[0] + pb[0]) / 2, (pa[1] + pb[1]) / 2
        ux, uy = (pb[0] - pa[0]) / (2 * c), (pb[1] - pa[1]) / (2 * c)
        pts = []
        for i in range(-60, 61):
            t = i / 25
            x, y = ax * math.cosh(t), bx * math.sinh(t)
            px, py = mx + x * ux - y * uy, my + x * uy + y * ux
            if 40 < px < 600 and 50 < py < 440:
                pts.append(f"{px:.1f},{py:.1f}")
        b.append(
            f"<polyline points='{' '.join(pts)}' fill='none' stroke='#9467bd' stroke-width='2'/>"
        )
    for name, (x, y) in nodes.items():
        b.append(f"<circle cx='{x}' cy='{y}' r='7' fill='{INK}'/>")
        b.append(text(x + 12, y + 5, name, 13, INK, "bold", "start"))
    b.append(f"<circle cx='{tx[0]}' cy='{tx[1]}' r='7' fill='{FIX}'/>")
    b.append(text(tx[0] + 12, tx[1] - 10, "transmitter", 13, FIX, "bold", "start"))
    b.append(
        "<path d='M80,80 l12,22 h-24 z' fill='#ff7f0e'/>"
        + text(100, 98, "DAB+ reference (known place)", 12, "#ff7f0e", "normal", "start")
    )
    steps = [
        "1. All nodes record the same moment of the band.",
        "2. Cross-correlation measures each node's delay",
        "    against pc, to a few nanoseconds.",
        "3. The reference's known position removes",
        "    each node's own start offset.",
        "4. Each delay × speed of light = a path difference:",
        "    the transmitter lies on that hyperbola.",
        "5. Two hyperbolas cross at the fix; a third",
        "    node removes ambiguity, more nodes add accuracy.",
        "",
        "Rule of thumb: 1 µs = 300 m, 10 ns = 3 m.",
        "Nodes km apart: metres. One site: a bearing only.",
    ]
    for i, s in enumerate(steps):
        lead = s[:1].isdigit()
        b.append(
            text(
                620 if lead or not s else 636,
                130 + 22 * i,
                s.strip(),
                13,
                INK if lead else MUTED,
                "normal",
                "start",
            )
        )
    return svg(w, h, "".join(b), "TDOA principle")


def demo_site() -> str:
    w, h = 980, 300
    b = [text(w / 2, 34, "How the demo website is built (on every push to main)", 18, INK, "bold")]
    b.append(
        box(
            24,
            70,
            210,
            150,
            "This repository",
            [
                "sdrdsp: tdoa, modes,",
                "testsignal, waterfall,",
                "invent demo",
                "sdrbox --simulate demo",
                "site/ pages, real captures",
            ],
            INK,
        )
    )
    b.append(
        box(
            300,
            70,
            230,
            150,
            "tools/make_site.py",
            [
                "runs that code on",
                "synthetic signals and",
                "made-up places,",
                "records the dashboard,",
                "takes the pictures",
            ],
            ACCENT,
        )
    )
    b.append(
        box(
            596,
            70,
            160,
            150,
            "pages.yml",
            ["CI builds _site,", "browser test,", "deploys to", "GitHub Pages"],
            OK,
        )
    )
    b.append(
        box(
            820,
            70,
            136,
            150,
            "Your browser",
            ["replays it:", "maps, waterfall,", "dashboard"],
            WARN,
        )
    )
    b.append(arrow(234, 145, 300, 145))
    b.append(arrow(530, 145, 596, 145))
    b.append(arrow(756, 145, 820, 145))
    b.append(
        text(
            w / 2,
            262,
            "When the code changes, the demos and their pictures change with it.",
            13,
            MUTED,
        )
    )
    return svg(w, h, "".join(b), "Demo website build")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, fn in (
        ("architecture.svg", architecture),
        ("tdoa-principle.svg", tdoa_principle),
        ("demo-site.svg", demo_site),
    ):
        (OUT / name).write_text(fn())
        print(OUT / name)


if __name__ == "__main__":
    main()
