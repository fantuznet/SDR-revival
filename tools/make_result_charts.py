#!/usr/bin/env python3
"""Draw the README's charts of real results: docs/img/real-*.svg, light and dark.

The numbers come from site/assets/measured.json, which quotes the docs, so the
README, the website and the docs cannot say different things (a test compares).

    python3 tools/make_result_charts.py
"""

from __future__ import annotations

import json
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "img"
WIDTH, HEIGHT, LEFT, RIGHT = 480, 290, 104, 66
FONT = "system-ui, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"
# The website's colours (site/assets/site.css): text, second text, lines, surface, two series.
THEMES = {
    "": ("#1d2330", "#667085", "#e3e6eb", "#ffffff", "#257de0", "#f47230"),
    "-dark": ("#e6e9ef", "#98a2b3", "#2b313c", "#1b2029", "#338ced", "#e76624"),
}


def words(x: float, y: float, text: str, fill: str, size: int = 13, anchor: str = "start", more=""):
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" '
        f'text-anchor="{anchor}"{more}>{escape(text)}</text>'
    )


def frame(title: str, about: str, body: list[str], theme: tuple) -> str:
    ink, second, line, surface, *_ = theme
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" '
        f'width="{WIDTH}" height="{HEIGHT}" role="img" font-family="{FONT}">\n'
        f"<title>{escape(title)}</title>\n"
        f'<rect x="0.5" y="0.5" width="{WIDTH - 1}" height="{HEIGHT - 1}" rx="10" '
        f'fill="{surface}" stroke="{line}"/>\n'
        + words(18, 30, title, ink, 16, more=' font-weight="600"')
        + "\n"
        + words(18, 49, about, second)
        + "\n"
        + "\n".join(body)
        + "\n</svg>\n"
    )


def bars(rows, series, top, ticks, unit, theme) -> list[str]:
    """Groups of horizontal bars. series: (key, name), in the order of the colours."""
    ink, second, line, _, *colours = theme
    first, last, thick = 88, HEIGHT - 42, 16

    def x(value):
        return LEFT + value / top * (WIDTH - LEFT - RIGHT)

    out, at = [], 18.0
    for (_, name), colour in zip(series, colours, strict=True):
        out.append(f'<rect x="{at:.1f}" y="62" width="11" height="11" rx="2" fill="{colour}"/>')
        out.append(words(at + 17, 72, name, ink))
        at += 17 + 7.0 * len(name) + 18
    for tick in ticks:
        out.append(f'<path d="M{x(tick):.1f} {first}V{last}" stroke="{line}"/>')
        out.append(words(x(tick), last + 16, f"{tick:,}", second, 12, "middle"))
    out.append(words((x(0) + x(top)) / 2, last + 32, unit, second, 12, "middle"))
    step = (last - first) / len(rows)
    for i, row in enumerate(rows):
        y = first + i * step + (step - len(series) * (thick + 2) + 2) / 2
        out.append(
            words(LEFT - 10, y + len(series) * (thick + 2) / 2 + 3, row["name"], ink, 13, "end")
        )
        for k, (key, _) in enumerate(series):
            w, r, by = x(row[key]) - LEFT, 4, y + k * (thick + 2)
            r = min(r, w / 2)
            out.append(
                f'<path fill="{colours[k]}" d="M{LEFT} {by:.1f}h{w - r:.1f}q{r:.1f} 0 {r:.1f} {r:.1f}'
                f'v{thick - 2 * r:.1f}q0 {r:.1f} {-r:.1f} {r:.1f}h{r - w:.1f}z"/>'
            )
            out.append(words(LEFT + w + 6, by + 13, f"{row[key]:,}", ink))
    return out


def signed(value: float) -> str:
    return ("+" if value > 0 else "\N{MINUS SIGN}" if value < 0 else "") + f"{abs(value):.3f}"


def clocks(rows, theme) -> list[str]:
    ink, second, line, surface, *colours = theme
    first, last, low, high = 74, HEIGHT - 42, -0.3, 0.1

    def x(value):
        return LEFT + 14 + (value - low) / (high - low) * (WIDTH - LEFT - 48)

    out = []
    for tick in (-0.3, -0.2, -0.1, 0, 0.1):
        colour = second if tick == 0 else line
        out.append(f'<path d="M{x(tick):.1f} {first}V{last}" stroke="{colour}"/>')
        label = f"{tick:g}".replace("-", "\N{MINUS SIGN}")
        out.append(words(x(tick), last + 16, label, second, 12, "middle"))
    out.append(words((x(low) + x(high)) / 2, last + 32, "ppm; 0 is GPS time", second, 12, "middle"))
    step = (last - first) / len(rows)
    for i, row in enumerate(rows):
        y = first + (i + 0.5) * step
        out.append(words(18, y - 2, row["radio"], ink))
        out.append(words(18, y + 14, row["clock"], second, 12))
        colour = colours[0 if row["clock"] == "GPS clock" else 1]
        out += [
            f'<circle cx="{x(v):.1f}" cy="{y:.1f}" r="6" fill="{colour}" stroke="{surface}" '
            'stroke-width="2"/>'
            for v in row["ppm"]
        ]
        near, text = row["ppm"][-1], " and ".join(signed(v) for v in row["ppm"])
        left = near > -0.05
        out.append(
            words(x(near) + (-14 if left else 14), y + 4, text, ink, 13, "end" if left else "start")
        )
    return out


def charts() -> dict[str, str]:
    """File name to SVG text."""
    data = json.loads((ROOT / "site" / "assets" / "measured.json").read_text(encoding="utf-8"))
    out = {}
    for suffix, theme in THEMES.items():
        out[f"real-decoder{suffix}.svg"] = frame(
            "More aircraft messages from the same signal",
            "Three recordings of a minute each, RTL-SDR",
            bars(
                data["decoder"]["rows"],
                [("own", "SDR box's own decoder"), ("other", "dump1090x")],
                13000,
                (0, 6000, 12000),
                "messages read",
                theme,
            ),
            theme,
        )
        out[f"real-offset{suffix}.svg"] = frame(
            "An offset that hid most aircraft",
            "bladeRF x115, at three gain settings",
            bars(
                data["offset"]["rows"],
                [("after", "offset measured away"), ("before", "left in")],
                800,
                (0, 400, 800),
                "messages in 9 seconds",
                theme,
            ),
            theme,
        )
        out[f"real-clocks{suffix}.svg"] = frame(
            "Two radios on one GPS clock",
            "Clock error, checked against digital radio (DAB+)",
            clocks(data["clocks"]["rows"], theme),
            theme,
        )
    return out


def main() -> None:
    for name, svg in charts().items():
        (OUT / name).write_text(svg, encoding="utf-8")
        print(OUT / name)


if __name__ == "__main__":
    main()
