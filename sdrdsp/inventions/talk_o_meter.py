"""Talk-o-meter: how much does your FM station talk, and how much music does it play?

Speech and music look different even without understanding a word.
Speech comes in syllables, four or five a second, with short pauses
between words: its loudness swings deeply at 2-8 Hz and many 20 ms
frames are nearly silent. Music is denser: its loudness changes more
slowly and is rarely silent. The module demodulates an FM broadcast
(any station, 87.5-108 MHz, with an Airspy R2 or a HackRF), measures
those two things every two seconds, and keeps score: the share of talk,
the longest monologue, the number of times the presenter interrupted the
music. Then it gives the station a chattiness verdict, from "wall-to-wall
music" to "the DJ cannot stop talking".

Receive only: a public broadcast, and only loudness statistics are kept.
"""

from __future__ import annotations

import itertools
import math
import wave
from pathlib import Path

import numpy as np

from ._common import read_iq, rng

META = {
    "name": "talk-o-meter",
    "title": "Talk-o-meter: speech versus music on an FM station",
    "hardware": "Airspy R2 or HackRF, an FM broadcast antenna (or a WAV of the audio)",
    "input": "SigMF recording of an FM station (250 kS/s or more), or a WAV file",
    "inventiveness": 3,
    "usefulness": 2,
    "difficulty": 1,
    "summary": "Score a radio station's chattiness from the rhythm of its loudness",
    "references": [
        (
            "Speech/music discrimination (Wikipedia: Audio classification)",
            "https://en.wikipedia.org/wiki/Sound_recognition",
        ),
        ("Syllable rate (Wikipedia: Speech tempo)", "https://en.wikipedia.org/wiki/Speech_tempo"),
    ],
}

AUDIO_RATE = 16000
FRAME_S = 0.02
WINDOW_S = 2.0


def fm_audio(iq: np.ndarray, rate: float) -> tuple[np.ndarray, float]:
    """FM demodulation to audio at about 16 kHz (a boxcar decimator is enough here)."""
    iq = np.asarray(iq, np.complex64)
    d = np.angle(iq[1:] * np.conj(iq[:-1])).astype(np.float32)
    k = max(1, int(rate // AUDIO_RATE))
    n = len(d) // k * k
    return d[:n].reshape(-1, k).mean(axis=1), rate / k


def features(audio: np.ndarray, rate: float) -> list[dict]:
    """Per 2 s window: syllable-rate modulation share and low-energy frame share."""
    f = max(1, int(rate * FRAME_S))
    frames = len(audio) // f
    if frames < int(WINDOW_S / FRAME_S):
        raise ValueError(
            f"audio too short ({len(audio) / rate:.1f} s): need {WINDOW_S:g} s or more"
        )
    a = audio[: frames * f].reshape(frames, f).astype(np.float64)
    a = a - a.mean(axis=1, keepdims=True)
    energy = np.sqrt((a**2).mean(axis=1)) + 1e-12
    per = int(WINDOW_S / FRAME_S)
    out = []
    fr = np.fft.rfftfreq(per, FRAME_S)
    band = (fr >= 2) & (fr <= 8)
    for w in range(frames // per):
        e = energy[w * per : (w + 1) * per]
        env = np.log(e)
        env = env - env.mean()
        spec = np.abs(np.fft.rfft(env * np.hanning(per))) ** 2
        mod = float(spec[band].sum() / max(spec[1:].sum(), 1e-12))
        low = float(np.mean(e < 0.5 * e.mean()))
        out.append(
            {"t": w * WINDOW_S, "mod": mod, "low": low, "level_db": float(20 * np.log10(e.mean()))}
        )
    return out


def classify(feats: list[dict], low_th: float = 0.18) -> list[str]:
    """Pauses decide: many near-silent frames is talk. (The 2-8 Hz share is
    reported too, but a song's drum beat can have as much.)"""
    raw = ["talk" if f["low"] > low_th else "music" for f in feats]
    # Majority over 5 windows (10 s): a song's quiet bar is not a talk show.
    out = []
    for i in range(len(raw)):
        win = raw[max(0, i - 2) : i + 3]
        out.append("talk" if win.count("talk") * 2 > len(win) else "music")
    return out


def verdict(talk_share: float) -> str:
    if talk_share < 0.1:
        return "wall-to-wall music"
    if talk_share < 0.3:
        return "a music station with a chatty DJ"
    if talk_share < 0.6:
        return "talk and tunes, half and half"
    if talk_share < 0.9:
        return "the DJ cannot stop talking"
    return "a talk station (news, sport or a phone-in)"


def score(audio: np.ndarray, rate: float, low_th: float = 0.18) -> dict:
    feats = features(audio, rate)
    labels = classify(feats, low_th)
    talk = labels.count("talk") / len(labels)
    segs = []
    for i, lab in enumerate(labels):
        if segs and segs[-1]["kind"] == lab:
            segs[-1]["end_s"] = (i + 1) * WINDOW_S
        else:
            segs.append({"kind": lab, "start_s": i * WINDOW_S, "end_s": (i + 1) * WINDOW_S})
    talks = [s["end_s"] - s["start_s"] for s in segs if s["kind"] == "talk"]
    return {
        "seconds": len(labels) * WINDOW_S,
        "talk_percent": 100 * talk,
        "music_percent": 100 * (1 - talk),
        "longest_talk_s": max(talks) if talks else 0.0,
        "interruptions": sum(
            1 for a, b in itertools.pairwise(segs) if a["kind"] == "music" and b["kind"] == "talk"
        ),
        "segments": segs,
        "verdict": verdict(talk),
    }


def read_wav(path: str) -> tuple[np.ndarray, float]:
    with wave.open(str(path), "rb") as w:
        ch, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
        raw = w.readframes(w.getnframes())
    if width not in (1, 2, 4):
        raise ValueError(f"unsupported WAV sample width {width} bytes")
    dt = {1: np.uint8, 2: "<i2", 4: "<i4"}[width]
    x = np.frombuffer(raw, dtype=dt).astype(np.float64)
    if ch > 1:
        x = x[: len(x) // ch * ch].reshape(-1, ch).mean(axis=1)
    return x, float(rate)


# -- simulation ---------------------------------------------------------------


def _speech(r, seconds: float, rate: float) -> np.ndarray:
    n = int(seconds * rate)
    env = np.zeros(n)
    t = 0.0
    while t < seconds:
        if r.random() < 0.18:  # a pause between phrases
            t += r.uniform(0.15, 0.5)
            continue
        dur = r.uniform(0.12, 0.28)  # one syllable
        i, j = int(t * rate), min(n, int((t + dur) * rate))
        env[i:j] = np.sin(np.linspace(0, np.pi, j - i)) * r.uniform(0.5, 1.0)
        t += dur + r.uniform(0.02, 0.08)
    noise = r.normal(0, 1, n)
    spec = np.fft.rfft(noise)
    f = np.fft.rfftfreq(n, 1 / rate)
    spec[(f < 200) | (f > 3500)] = 0
    voice = np.fft.irfft(spec, n)
    return 0.5 * env * voice / (np.std(voice) + 1e-12)


def _music(r, seconds: float, rate: float) -> np.ndarray:
    n = int(seconds * rate)
    t = np.arange(n) / rate
    x = np.zeros(n)
    note = 0.5
    for k in range(int(seconds / note) + 1):
        i, j = int(k * note * rate), min(n, int((k + 1) * note * rate))
        root = 220 * 2 ** (r.integers(0, 12) / 12)
        for h, a in ((1, 1.0), (1.25, 0.6), (1.5, 0.5), (2, 0.3)):
            x[i:j] += a * np.sin(2 * np.pi * root * h * t[i:j])
    beat = 1 + 0.15 * np.sin(2 * np.pi * 2.0 * t)  # a gentle pulse
    return 0.25 * x * beat / 2


def simulate(seed=1, rate=64000.0, dev=20000.0, plan=(("music", 24), ("talk", 20), ("music", 16))):
    """FM IQ of a programme: music, a presenter, music."""
    r = rng(seed)
    parts = [(_music if k == "music" else _speech)(r, s, AUDIO_RATE) for k, s in plan]
    audio = np.concatenate(parts)
    up = int(rate // AUDIO_RATE)
    a = np.repeat(audio, up)
    phase = 2 * np.pi * dev * np.cumsum(np.clip(a, -1, 1)) / rate
    iq = np.exp(1j * phase).astype(np.complex64)
    iq += (r.normal(0, 0.05, len(iq)) + 1j * r.normal(0, 0.05, len(iq))).astype(np.complex64)
    talk = sum(s for k, s in plan if k == "talk") / sum(s for _, s in plan)
    return iq, rate, {"talk_percent": 100 * talk}


def demo(seed: int = 1) -> dict:
    iq, rate, truth = simulate(seed)
    audio, arate = fm_audio(iq, rate)
    res = score(audio, arate)
    res["truth"] = truth
    res["ok"] = bool(
        abs(res["talk_percent"] - truth["talk_percent"]) < 12 and res["interruptions"] == 1
    )
    return res


def run(path: str, opts: dict) -> dict:
    if str(path).lower().endswith(".wav"):
        audio, rate = read_wav(path)
    else:
        seconds = float(opts.get("seconds", 600))
        if not 0 < seconds <= 86400:
            raise ValueError(f"seconds={seconds:g}: give how much of the recording to score")
        from .. import sigmf_io

        meta = sigmf_io.read_meta(path)
        iq, rate, _ = read_iq(path, int(seconds * meta["sample_rate"]))
        if rate < 150e3:
            raise ValueError(
                f"sample rate {rate:g} S/s is too low for broadcast FM (record 250k or more)"
            )
        audio, rate = fm_audio(iq, rate)
    if not len(audio) or not math.isfinite(float(np.mean(audio[: 1 << 16]))):
        raise ValueError(f"{Path(path).name}: no usable audio")
    return score(audio, rate, float(opts.get("pauses", 0.18)))
