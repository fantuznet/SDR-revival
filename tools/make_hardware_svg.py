#!/usr/bin/env python3
"""Draw docs/images/hardware/*.svg: original line illustrations of the five
radios and the bench layout. Drawn here (not photos) so the repo carries no
third-party images; see docs/hardware.md for links to the makers' photos.

    python3 tools/make_hardware_svg.py
"""

from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "docs" / "images" / "hardware"
INK, INK2, LINE, FILL, RF, USB, WARN = (
    "#191919",
    "#666666",
    "#9a9a9a",
    "#f6f7f9",
    "#257de0",
    "#555555",
    "#c2410c",
)
FONT = "font-family='Inter, Helvetica, Arial, sans-serif'"


def text(x, y, s, size=12, color=INK, weight="normal", anchor="start"):
    s = s.replace("&", "&amp;").replace("<", "&lt;")
    return (
        f"<text x='{x}' y='{y}' font-size='{size}' fill='{color}' font-weight='{weight}' "
        f"text-anchor='{anchor}' {FONT}>{s}</text>"
    )


def sma(x, y, label, color=RF, side="top"):
    """An SMA jack drawn as a hex nut with a label."""
    pts = " ".join(
        f"{x + 9 * dx},{y + 9 * dy}"
        for dx, dy in ((1, 0), (0.5, 0.87), (-0.5, 0.87), (-1, 0), (-0.5, -0.87), (0.5, -0.87))
    )
    ly = y - 16 if side == "top" else y + 24
    return (
        f"<polygon points='{pts}' fill='white' stroke='{color}' stroke-width='2'/>"
        f"<circle cx='{x}' cy='{y}' r='3' fill='{color}'/>"
        + text(x, ly, label, 10, color, "bold", "middle")
    )


def usb(x, y, label, w=26):
    return (
        f"<rect x='{x - w / 2}' y='{y - 5}' width='{w}' height='10' rx='3' fill='white' "
        f"stroke='{USB}' stroke-width='2'/>" + text(x, y + 22, label, 10, USB, "bold", "middle")
    )


def card(x, title, subtitle, body, facts):
    out = [
        f"<g transform='translate({x},0)'>",
        "<rect x='0' y='0' width='228' height='430' rx='14' fill='white' stroke='#e2e2e2'/>",
        text(16, 30, title, 15, INK, "bold"),
        text(16, 48, subtitle, 11, INK2),
    ]
    out += body
    yy = 300
    for f in facts:
        out.append(text(16, yy, f, 11, INK))
        yy += 18
    out.append("</g>")
    return out


def devices():
    W, H = 5 * 236 + 16, 470
    parts = [
        f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {W} {H}' width='{W}' height='{H}'>",
        f"<rect width='{W}' height='{H}' fill='#fafafa'/>",
        "<g transform='translate(8,8)'>",
    ]

    # RTL-SDR Blog V3: aluminium stick, SMA one end, USB-A plug other end.
    rtl = [
        f"<rect x='44' y='110' width='140' height='54' rx='8' fill='{FILL}' stroke='{LINE}' stroke-width='2'/>",
        "".join(
            f"<line x1='{60 + i * 12}' y1='114' x2='{60 + i * 12}' y2='160' stroke='#e4e6ea'/>"
            for i in range(10)
        ),
        sma(30, 137, "ANT", side="top"),
        f"<rect x='184' y='122' width='26' height='30' rx='2' fill='white' stroke='{USB}' stroke-width='2'/>",
        text(197, 175, "USB-A", 10, USB, "bold", "middle"),
        text(114, 200, "R820T2 + RTL2832U, TCXO", 10, INK2, "normal", "middle"),
        text(114, 216, "bias tee 4.5 V (software)", 10, INK2, "normal", "middle"),
    ]
    parts += card(
        0,
        "RTL-SDR Blog V3",
        "receive only",
        rtl,
        [
            "24 MHz – 1.766 GHz",
            "HF 0.5–28.8 MHz: direct sampling",
            "8-bit, 2.4 MS/s stable",
            "Role: ADS-B 1090 MHz",
            "Soapy: driver=rtlsdr",
        ],
    )

    # NESDR: smaller stick.
    ne = [
        f"<rect x='54' y='114' width='118' height='46' rx='10' fill='{FILL}' stroke='{LINE}' stroke-width='2'/>",
        sma(40, 137, "ANT"),
        f"<rect x='172' y='124' width='24' height='26' rx='2' fill='white' stroke='{USB}' stroke-width='2'/>",
        text(184, 175, "USB-A", 10, USB, "bold", "middle"),
        text(114, 200, "R820T2 + RTL2832U", 10, INK2, "normal", "middle"),
        text(114, 216, "SMA or MCX, by model", 10, INK2, "normal", "middle"),
    ]
    parts += card(
        236,
        "NooElec NESDR",
        "receive only",
        ne,
        [
            "25 MHz – 1.75 GHz",
            "8-bit, 2.4 MS/s stable",
            "Role: airband or marine VHF",
            "Give it its own serial:",
            "rtl_eeprom -s 00000002",
        ],
    )

    # Airspy R2 + SpyVerter.
    asp = [
        f"<rect x='40' y='96' width='104' height='72' rx='6' fill='{FILL}' stroke='{LINE}' stroke-width='2'/>",
        text(92, 137, "Airspy R2", 11, INK, "bold", "middle"),
        sma(40, 132, "ANT"),
        usb(158, 132, "µUSB", 18),
        f"<rect x='40' y='206' width='104' height='44' rx='6' fill='white' stroke='{LINE}' stroke-width='2' stroke-dasharray='5 3'/>",
        text(92, 233, "SpyVerter R2", 11, INK, "bold", "middle"),
        sma(40, 228, "HF", side="bottom"),
        f"<path d='M 144 228 C 190 228 190 132 150 112' fill='none' stroke='{RF}' stroke-width='2'/>",
        text(204, 186, "+120", 10, RF, "bold", "middle"),
        text(204, 200, "MHz", 10, RF, "bold", "middle"),
    ]
    parts += card(
        472,
        "Airspy R2 + SpyVerter",
        "receive only",
        asp,
        [
            "24 MHz – 1.8 GHz; HF via SpyVerter",
            "12-bit, 10 or 2.5 MS/s",
            "Role: HF, or 2 m / 70 cm",
            "--upconverter 120M",
            "--setting biastee=true",
        ],
    )

    # bladeRF x115 + XB-200.
    bl = [
        f"<rect x='28' y='92' width='172' height='92' rx='6' fill='{FILL}' stroke='{LINE}' stroke-width='2'/>",
        f"<rect x='92' y='112' width='44' height='44' rx='3' fill='white' stroke='{LINE}'/>",
        text(114, 138, "FPGA", 9, INK2, "normal", "middle"),
        sma(54, 92, "RX"),
        sma(174, 92, "TX", color=WARN),
        usb(114, 184, "USB 3", 30),
        f"<rect x='28' y='224' width='172' height='34' rx='6' fill='white' stroke='{LINE}' stroke-width='2' stroke-dasharray='5 3'/>",
        text(114, 246, "XB-200: 60 kHz–300 MHz", 10, INK, "bold", "middle"),
    ]
    parts += card(
        708,
        "bladeRF x115",
        "RX + TX, full duplex",
        bl,
        [
            "300 MHz – 3.8 GHz (XB-200 below)",
            "12-bit, up to 40 MS/s",
            "XB-300: PA + LNA board",
            "Role: 6 m / 2 m, TX bench",
            "--setting xb200=auto",
        ],
    )

    # HackRF One with PortaPack.
    hk = [
        f"<rect x='34' y='86' width='160' height='118' rx='10' fill='{FILL}' stroke='{LINE}' stroke-width='2'/>",
        "<rect x='52' y='100' width='82' height='90' rx='3' fill='#1f2a37'/>",
        text(93, 150, "PortaPack", 9, "#d8dee6", "normal", "middle"),
        text(93, 164, "Mayhem", 9, "#d8dee6", "normal", "middle"),
        f"<circle cx='166' cy='146' r='18' fill='white' stroke='{LINE}' stroke-width='2'/>",
        f"<circle cx='166' cy='146' r='6' fill='white' stroke='{LINE}'/>",
        sma(68, 86, "ANT", color=WARN),
        sma(116, 86, "CLK", color=LINE),
        usb(114, 204, "µUSB", 18),
    ]
    parts += card(
        944,
        "HackRF One",
        "RX or TX, half duplex",
        hk,
        [
            "1 MHz – 6 GHz",
            "8-bit, 2–20 MS/s",
            "TX roughly −10…+15 dBm",
            "Role: exploring, GNU Radio TX",
            "Keep Mayhem: see docs/firmware.md",
        ],
    )

    parts += [
        "</g>",
        text(
            16,
            H - 6,
            "Illustrations, not to scale. Blue: receive port. Orange: port that can transmit.",
            10,
            INK2,
        ),
        "</svg>",
    ]
    (OUT / "devices.svg").write_text("\n".join(parts) + "\n")


def bench():
    """How a TX test is wired, so nothing radiates by accident."""
    W, H = 1000, 250
    box = lambda x, y, w, label, sub, stroke=LINE: (
        f"<rect x='{x}' y='{y}' width='{w}' height='64' rx='10' fill='white' stroke='{stroke}' stroke-width='2'/>"
        + text(x + w / 2, y + 28, label, 13, INK, "bold", "middle")
        + text(x + w / 2, y + 46, sub, 10, INK2, "normal", "middle")
    )
    arrow = lambda x1, x2, y, c=RF: (
        f"<line x1='{x1}' y1='{y}' x2='{x2 - 6}' y2='{y}' stroke='{c}' stroke-width='2.5'/>"
        f"<polygon points='{x2},{y} {x2 - 9},{y - 5} {x2 - 9},{y + 5}' fill='{c}'/>"
    )
    p = [
        f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {W} {H}' width='{W}' height='{H}'>",
        f"<rect width='{W}' height='{H}' fill='#fafafa'/>",
        text(
            20,
            30,
            "TX test bench: first runs go into a dummy load, never an antenna",
            15,
            INK,
            "bold",
        ),
        box(20, 70, 150, "HackRF / bladeRF", "sdrdsp tx-test", WARN),
        arrow(170, 220, 102, WARN),
        box(220, 70, 150, "Band-pass filter", "2 m or 70 cm"),
        arrow(370, 420, 102, WARN),
        box(420, 70, 150, "Attenuator", "30–40 dB"),
        arrow(570, 620, 102, WARN),
        box(620, 70, 150, "Dummy load", "50 Ω, rated power"),
        f"<path d='M 495 134 L 495 180' stroke='{RF}' stroke-width='2' stroke-dasharray='4 3'/>",
        box(420, 180, 150, "Second SDR", "listens at a safe level", RF),
        text(800, 92, "The guard refuses any", 11, INK2),
        text(800, 108, "frequency outside", 11, INK2),
        text(800, 124, "config/tx-bands.toml", 11, INK2),
        text(
            20,
            236,
            "Harmonics are strong on both radios: the filter stays in line even with an antenna.",
            10,
            INK2,
        ),
        "</svg>",
    ]
    (OUT / "tx-bench.svg").write_text("\n".join(p) + "\n")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    devices()
    bench()
    print(*sorted(OUT.glob("*.svg")), sep="\n")
