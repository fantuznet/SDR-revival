#!/usr/bin/env python3
"""Render the example pictures in docs/images/examples/ from the real code.

Everything is synthetic (no radio): the figures say so in their titles.
    python3 tools/make_doc_images.py
"""

import sys
import tempfile
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.colors import LinearSegmentedColormap

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "docs" / "images" / "examples"

INK, INK2, SERIES = "#191919", "#666666", "#257de0"
# One-hue sequential ramp (light = weak, dark = strong).
BLUES = LinearSegmentedColormap.from_list(
    "seq", ["#ffffff", "#cce3fd", "#84b9f3", "#338ced", "#1b64be", "#0e3d7e"]
)

plt.rcParams.update(
    {
        "font.size": 10,
        "text.color": INK,
        "axes.labelcolor": INK2,
        "axes.edgecolor": "#cccccc",
        "xtick.color": INK2,
        "ytick.color": INK2,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.grid": True,
        "grid.color": "#eeeeee",
        "grid.linewidth": 0.8,
        "axes.titlesize": 11,
        "axes.titleweight": "bold",
        "axes.titlelocation": "left",
    }
)


def psd_db(x, rate, nfft=4096):
    segs = len(x) // nfft
    w = np.hanning(nfft)
    spec = np.mean(
        [
            np.abs(np.fft.fftshift(np.fft.fft(x[i * nfft : (i + 1) * nfft] * w))) ** 2
            for i in range(segs)
        ],
        axis=0,
    )
    f = np.fft.fftshift(np.fft.fftfreq(nfft, 1 / rate))
    return f, 10 * np.log10(spec / spec.max() + 1e-12)


def waterfall_2m():
    """Three NBFM stations in a 2.5 MHz slice of 2 m, one of them keyed on and off."""
    rate, secs, center = 2.5e6, 2.0, 145.0e6
    n = int(rate * secs)
    t = np.arange(n) / rate
    rng = np.random.default_rng(3)
    x = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.02
    for f, tone, keyed, amp in (
        (145.500e6, 700, False, 0.3),
        (144.800e6, 1200, True, 0.15),
        (145.6875e6, 1000, False, 0.08),
    ):
        ph = 2 * np.pi * 2.5e3 * np.cumsum(np.sin(2 * np.pi * tone * t)) / rate
        sig = amp * np.exp(1j * (ph + 2 * np.pi * (f - center) * t))
        if keyed:  # APRS-style bursts
            sig *= (t % 0.8) < 0.35
        x += sig
    nfft, rows = 2048, 200
    hop = n // rows
    w = np.hanning(nfft)
    img = np.array(
        [
            20
            * np.log10(np.abs(np.fft.fftshift(np.fft.fft(x[i * hop : i * hop + nfft] * w))) + 1e-9)
            for i in range(rows)
        ]
    )
    img -= img.max()
    fig, ax = plt.subplots(figsize=(8, 3.6), dpi=110)
    ax.imshow(
        img,
        aspect="auto",
        cmap=BLUES,
        vmin=-70,
        vmax=0,
        origin="upper",
        extent=[(center - rate / 2) / 1e6, (center + rate / 2) / 1e6, secs, 0],
    )
    ax.grid(False)
    ax.set_xlabel("Frequency (MHz)")
    ax.set_ylabel("Time (s)")
    ax.set_title("One Airspy, three 2 m channels: what sdrdsp multi listens to (synthetic)")
    for f, label, ha in (
        (145.5, "S20 calling ", "right"),
        (144.8, " APRS bursts", "left"),
        (145.6875, " repeater", "left"),
    ):
        ax.text(
            f,
            0.08,
            label,
            ha=ha,
            va="top",
            fontsize=9,
            color=INK,
            bbox={"boxstyle": "round,pad=0.2", "fc": "white", "ec": "none", "alpha": 0.85},
        )
    ax.axvline(center / 1e6, color=INK2, lw=0.8, ls=(0, (3, 3)))
    ax.text(
        center / 1e6,
        1.92,
        " radio tuned here (keep channels off the DC spike)",
        ha="left",
        fontsize=8,
        color=INK2,
        bbox={"boxstyle": "round,pad=0.2", "fc": "white", "ec": "none", "alpha": 0.85},
    )
    ax.set_title("One Airspy, three 2 m channels: what sdrdsp multi listens to (synthetic)", pad=10)
    fig.tight_layout()
    fig.savefig(OUT / "waterfall_2m_synthetic.png")
    plt.close(fig)


def rx_chain_stages():
    """Spectrum at each stage of a Receiver: 2.5 MS/s in, 48 kS/s channel, 48 kHz audio."""
    from gnuradio import blocks, gr
    from sdrdsp.chains import Channelizer, Demodulator
    from sdrdsp.testsignal import make_iq

    rate = 2.5e6
    iq = make_iq("nbfm", 1.0, rate, offset=500e3, tone=1000, snr_db=25)
    tb = gr.top_block()
    src = blocks.vector_source_c(iq.tolist(), False)
    ch = Channelizer(rate, 500e3, 48000, 6.5e3)
    dm = Demodulator("nbfm")
    s_ch, s_au = blocks.vector_sink_c(), blocks.vector_sink_f()
    tb.connect(src, ch, dm, s_au)
    tb.connect(ch, s_ch)
    tb.run()
    chan = np.array(s_ch.data())[4800:]
    audio = np.array(s_au.data())[4800:]

    fig, axes = plt.subplots(1, 3, figsize=(10, 3.0), dpi=150)
    f, p = psd_db(iq, rate)
    axes[0].plot(f / 1e3, p, color=SERIES, lw=1)
    axes[0].set_title("1  Radio: 2.5 MS/s")
    axes[0].set_xlabel("Offset from tuning (kHz)")
    axes[0].annotate(
        "wanted channel\n+500 kHz",
        (500, -3),
        xytext=(150, -25),
        fontsize=8,
        color=INK,
        arrowprops={"arrowstyle": "-", "color": INK2, "lw": 0.8},
    )
    f, p = psd_db(chan, 48000, 1024)
    axes[1].plot(f / 1e3, p, color=SERIES, lw=1)
    axes[1].set_title("2  Channelizer: 48 kS/s")
    axes[1].set_xlabel("Offset from channel (kHz)")
    spec = np.abs(np.fft.rfft(audio[:48000] * np.hanning(len(audio[:48000]))))
    fa = np.fft.rfftfreq(len(audio[:48000]), 1 / 48000)
    axes[2].plot(fa / 1e3, 20 * np.log10(spec / spec.max() + 1e-9), color=SERIES, lw=1)
    axes[2].set_xlim(0, 6)
    axes[2].set_title("3  NBFM demod: audio")
    axes[2].set_xlabel("Audio frequency (kHz)")
    axes[2].annotate(
        "1 kHz test tone",
        (1.0, 0),
        xytext=(2.0, -10),
        fontsize=8,
        color=INK,
        arrowprops={"arrowstyle": "-", "color": INK2, "lw": 0.8},
    )
    for ax in axes:
        ax.set_ylim(-90, 5)
    axes[0].set_ylabel("Level (dB)")
    fig.suptitle(
        "Inside sdrdsp rx: the same 1 kHz tone at each stage (synthetic signal)",
        x=0.01,
        ha="left",
        fontsize=11,
        fontweight="bold",
    )
    fig.tight_layout()
    fig.savefig(OUT / "rx_chain_stages.png")
    plt.close(fig)


def tx_cw_envelope():
    """The keying the CW test sends before its carrier."""
    from sdrdsp import morse

    rate = 1000
    pad = np.zeros(int(0.2 * rate))
    env = np.concatenate([pad, morse.envelope("VVV DE HB9GUS", 18, rate), pad])
    t = np.arange(env.size) / rate - 0.2
    fig, ax = plt.subplots(figsize=(10, 2.2), dpi=150)
    ax.fill_between(t, env, color=SERIES, alpha=0.25, lw=0)
    ax.plot(t, env, color=SERIES, lw=1.2)
    ax.set_yticks([0, 1], ["off", "on"])
    ax.set_xlabel("Time (s)")
    ax.set_title("CW test ID at 18 wpm, sent before the steady carrier")
    # Label each word at its start.
    pos = 0.0
    for word in ["VVV", "DE", "HB9GUS"]:
        ax.text(pos, 1.12, word, fontsize=9, color=INK)
        pos += morse.duration(word, 18) + 7 * 1.2 / 18
    ax.set_ylim(-0.05, 1.35)
    ax.grid(False)
    fig.tight_layout()
    fig.savefig(OUT / "tx_cw_envelope.png")
    plt.close(fig)


def coverage():
    """Which radio reaches which band, on a log frequency axis."""
    rows = [  # label, rx ranges, tx range or None
        ("RTL-SDR Blog V3", [(0.5e6, 28.8e6, "direct sampling"), (24e6, 1766e6, "")], None),
        ("NooElec NESDR", [(25e6, 1750e6, "")], None),
        ("Airspy R2 + SpyVerter", [(0.01e6, 60e6, "SpyVerter"), (24e6, 1800e6, "")], None),
        (
            "bladeRF x115 + XB-200",
            [(0.06e6, 300e6, "XB-200"), (300e6, 3800e6, "")],
            (0.06e6, 3800e6),
        ),
        ("HackRF One", [(1e6, 6000e6, "")], (1e6, 6000e6)),
    ]
    bands = [
        ("80 m", 3.5e6),
        ("20 m", 14e6),
        ("6 m", 50e6),
        ("FM", 98e6),
        ("2 m", 145e6),
        ("70 cm", 435e6),
        ("ADS-B", 1090e6),
    ]
    fig, ax = plt.subplots(figsize=(10, 4.2), dpi=150)
    ORANGE = "#f47230"
    for i, (_label, rx, tx) in enumerate(rows):
        y = len(rows) - 1 - i
        for lo, hi, note in rx:
            ax.barh(
                y + 0.1,
                hi - lo,
                left=lo,
                height=0.42,
                color=SERIES,
                alpha=0.5 if note else 1.0,
                linewidth=0,
                zorder=2,
            )
            if note:
                ax.text(
                    np.sqrt(lo * hi),
                    y + 0.1,
                    note,
                    ha="center",
                    va="center",
                    fontsize=8,
                    color=INK,
                    zorder=3,
                )
        if tx:
            ax.barh(
                y - 0.27,
                tx[1] - tx[0],
                left=tx[0],
                height=0.18,
                color=ORANGE,
                linewidth=0,
                zorder=2,
            )
    ax.set_xscale("log")
    ax.set_xlim(5e3, 8e9)
    ax.set_yticks(range(len(rows)), [r[0] for r in rows][::-1])
    ax.set_xticks(
        [1e4, 1e5, 1e6, 1e7, 1e8, 1e9], ["10 kHz", "100 kHz", "1 MHz", "10 MHz", "100 MHz", "1 GHz"]
    )
    ax.grid(axis="y", visible=False)
    for name, f in bands:
        ax.axvline(f, ymax=0.86, color="#c8c8c8", lw=0.8, ls=(0, (2, 2)), zorder=0)
        ax.text(
            f, len(rows) - 0.05, name, rotation=90, ha="center", va="bottom", fontsize=8, color=INK2
        )
    ax.set_ylim(-0.6, len(rows) + 0.7)
    from matplotlib.patches import Patch

    ax.legend(
        handles=[
            Patch(color=SERIES, label="receive"),
            Patch(color=SERIES, alpha=0.55, label="receive with converter / mode"),
            Patch(color=ORANGE, label="can transmit"),
        ],
        loc="lower left",
        fontsize=8,
        frameon=False,
        ncol=3,
        bbox_to_anchor=(0, -0.42),
    )
    ax.set_title("Frequency coverage of the five radios (makers' figures)", pad=34)
    fig.tight_layout()
    fig.savefig(OUT / "coverage.png", bbox_inches="tight", pad_inches=0.15)
    plt.close(fig)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory():
        waterfall_2m()
        rx_chain_stages()
        tx_cw_envelope()
        coverage()
    for p in sorted(OUT.glob("*.png")):
        print(p)
