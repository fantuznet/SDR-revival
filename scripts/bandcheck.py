"""How much does one radio with its antenna hear on 17 bands? Receive only, Linux and Windows.

usage: python bandcheck.py RADIO [RATE]     e.g. python bandcheck.py rtlsdr 2400000
       run it where `python -m sdrdsp` works; the radio must be free

For each band: `sdrdsp autotune` picks the gain, `sdrdsp record` takes 3 seconds, and every signal
that stands more than 10 dB over the quiet part of the band is counted. A HackRF is recorded with
its amplifier off and without autotune (issue 428)."""

import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile

import numpy as np

BANDS = [
    ("CB 27", 27.3),
    ("6 m", 50.5),
    ("FM radio", 98.5),
    ("airband", 127.0),
    ("weather satellites", 137.5),
    ("2 m amateur", 145.0),
    ("ships and marine", 161.0),
    ("DAB+ low", 178.3),
    ("DAB+ high", 222.0),
    ("TETRA", 392.0),
    ("433 MHz sensors", 433.9),
    ("70 cm amateur, DMR", 438.8),
    ("DMR company", 462.0),
    ("LTE 800", 798.0),
    ("868 sensors", 868.5),
    ("mobile 900", 942.0),
    ("aircraft 1090", 1090.0),
]
BIN = 1250.0


def sdrdsp(*args, env=None):
    return subprocess.run(
        [sys.executable, "-m", "sdrdsp", *args],
        capture_output=True,
        text=True,
        timeout=90,
        env={**os.environ, **(env or {})},
    )


def spectrum(path, rate):
    n = round(rate / BIN)
    x = np.memmap(path, dtype="<i2", mode="r").reshape(-1, 2)
    clip = float((abs(x[::7].astype(np.int32)) > 32000).mean())
    rows = []
    for i in range(0, len(x) - n * 64 + 1, n * 64):
        z = x[i : i + n * 64].astype(np.float32) / 32768
        z = (z[:, 0] + 1j * z[:, 1]).reshape(-1, n)
        rows.append((abs(np.fft.fft((z - z.mean()) * np.hanning(n), axis=1)) ** 2).mean(0))
    return (np.arange(n) - n // 2) * BIN, np.fft.fftshift(np.array(rows), axes=1), clip


def main():
    radio, kind = sys.argv[1], sys.argv[1].partition(":")[0]
    rate = (
        float(sys.argv[2])
        if len(sys.argv) > 2
        else {"rtlsdr": 2.4e6, "airspy": 2.5e6, "hackrf": 4e6}.get(kind, 5e6)
    )
    for name, mhz in BANDS:
        env, gain, label = {}, [], ""
        if kind == "hackrf":
            env = {
                "SDRDSP_GAIN_ELEMENTS": "AMP=0,LNA=16,VGA=20"
                if name == "FM radio"
                else "AMP=0,LNA=40,VGA=30"
            }
            label = env["SDRDSP_GAIN_ELEMENTS"]
        else:
            r = sdrdsp("autotune", radio, f"{mhz}M", "--rate", str(int(rate)))
            try:
                best = json.loads([x for x in r.stdout.splitlines() if x.startswith("{")][-1])[
                    "best"
                ]
            except (IndexError, KeyError, ValueError):
                print(
                    f"{name} ({mhz} MHz): cannot be tuned: {(r.stderr or r.stdout).strip()[-150:]}",
                    flush=True,
                )
                continue
            label = str(best.get("label") or best.get("gain"))
            if best.get("elements"):
                env = {
                    "SDRDSP_GAIN_ELEMENTS": ",".join(
                        f"{k}={v}" for k, v in best["elements"].items()
                    )
                }
            elif best.get("gain") is not None:
                gain = ["--gain", str(best["gain"])]
        folder = tempfile.mkdtemp(prefix="bandcheck-")
        try:
            r = sdrdsp(
                "record",
                radio,
                f"{mhz}M",
                "--rate",
                str(int(rate)),
                *gain,
                "--seconds",
                "3",
                "--format",
                "ci16_le",
                "--out",
                folder,
                env=env,
            )
            files = glob.glob(os.path.join(folder, "*.sigmf-data"))
            if not files:
                print(f"{name} ({mhz} MHz): no recording: {r.stderr.strip()[-150:]}", flush=True)
                continue
            f, p, clip = spectrum(files[0], rate)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        use = (abs(f) < 0.4 * rate) & (abs(f) > 12e3)
        burst = any(w in name for w in ("airband", "amateur", "sensors", "aircraft"))
        level = 10 * np.log10(
            np.convolve(p.max(0) if burst else p.mean(0), np.ones(5) / 5, "same")
            / np.percentile(p.mean(0)[use], 15)
        )
        left, found = use.copy(), []
        while len(found) < 12:
            i = int(np.argmax(np.where(left, level, -99)))
            if level[i] < 10:
                break
            found.append(level[i])
            left[max(0, i - 25) : i + 26] = False
        print(
            f"{name} ({mhz} MHz): {len(found)}{' or more' if len(found) == 12 else ''} signals over 10 dB, best {max(found, default=0):.1f} dB, gain {label}, clipped {clip:.1e}",
            flush=True,
        )


if __name__ == "__main__":
    main()
