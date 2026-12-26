#!/usr/bin/env python3
"""CI: the real WSJT-X writes ALL.TXT, and the box must read the same stations out of it.

    PYTHONPATH=sdrbox/src:. python3 scripts/ci/wsjtx_log.py [--keep DIR]

WSJT-X's own simulators make FT8 and FT4 recordings with made-up callsigns.
The real program then opens them in a virtual screen, as a person would with
File > Open, and writes its log to the two places docs/traffic-map.md
describes. Its decodes also come as UDP messages: each of them that carries a
locator must be a spot on the box's map, and nothing else may be one.
wsprsim and wsprd do the same for the WSPR log.

Needs wsjtx, xvfb, xdotool and numpy. No radio and no sound card.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import wave
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from sdrbox.radiolog import tail_lines

from sdrbox import trafficmap

RATE = 12_000
WAIT_S = 60.0  # for a window or for one recording to be decoded
PERIOD_S = {"FT8": 15.0, "FT4": 7.5}
QUIET_S = 4.0  # it decodes a recording in three rounds
CLOSE_S = 20.0  # for the program or a window to close
MAGIC = 0xADBCCBDA  # of WSJT-X's UDP messages
MAIN_WINDOW = "WSJT-X +v[0-9]"  # the main window's title
OPEN_WINDOW = "^Open File$"

# (message, dB, the station and square it puts on the map)
FT8 = [
    [
        ("CQ K1ABC FN42", -6, ("K1ABC", "FN42")),
        ("CQ DL1ZZ JO62", 3, ("DL1ZZ", "JO62")),
        ("CQ TEST W9XYZ EN37", -8, ("W9XYZ", "EN37")),
        ("CQ G4ABC/P IO91", -3, ("G4ABC/P", "IO91")),
        ("CQ PJ4/K1ABC", -5, None),
        ("CQ DX JA1XYZ PM95", -9, ("JA1XYZ", "PM95")),
        ("CQ 290 PA3XYZ JO22", -7, ("PA3XYZ", "JO22")),
    ],
    [
        ("K1ABC HB9XYZ JN47", -3, ("HB9XYZ", "JN47")),
        ("W9XYZ K1ABC R FN42", -7, ("K1ABC", "FN42")),
        ("<PJ4/K1ABC> VK3ABC QF22", -6, ("VK3ABC", "QF22")),
        ("HB9XYZ DL1ZZ R-12", -8, None),
        ("<DL1ZZ> <G4ABC/P> R 570007 IO91NP", -2, ("G4ABC/P", "IO91")),
        ("TNX BOB 73 GL", -1, None),
    ],
    [
        ("HB9XYZ K1ABC RR73", -5, None),
        ("K1ABC RR73; W9XYZ <KH1/KH7Z> -11", -5, None),
        ("W9XYZ <PJ4/K1ABC> -11", 0, None),
        ("HB9XYZ K1ABC 73", -9, None),
    ],
]
FT4 = [
    [
        ("CQ K1ABC FN42", -3, ("K1ABC", "FN42")),
        ("CQ OE1ZZZ JN88", 2, ("OE1ZZZ", "JN88")),
        ("K1ABC HB9XYZ JN47", -4, ("HB9XYZ", "JN47")),
        ("CQ TEST W9XYZ EN37", -2, ("W9XYZ", "EN37")),
    ],
    [
        ("HB9XYZ K1ABC RR73", -2, None),
        ("W9XYZ K1ABC R FN42", -4, ("K1ABC", "FN42")),
        ("CQ PJ4/K1ABC", 0, None),
    ],
]
WSPR = [
    ("K1ABC FN42 33", ("K1ABC", "FN42")),
    ("PJ4/K1ABC 37", None),
    ("<PJ4/K1ABC> FK52UD 37", ("PJ4/K1ABC", "FK52ud")),
]


def fail(text: str) -> None:
    raise SystemExit(f"FAIL: {text}")


# -- recordings -----------------------------------------------------------


def ft8_recordings(folder: Path) -> None:
    """ft8sim writes one message a file: they are added up, with noise under them."""
    rng = np.random.default_rng(337)
    for i, messages in enumerate(FT8):
        mix = rng.normal(size=15 * RATE)
        for k, (text, snr, _) in enumerate(messages):
            with tempfile.TemporaryDirectory() as tmp:
                subprocess.run(
                    ["ft8sim", text, str(400 + 280 * k), "0.2", "0", "0", "1", "99"],
                    cwd=tmp, check=True, stdout=subprocess.DEVNULL, timeout=30,
                )  # fmt: skip
                with wave.open(f"{tmp}/000000_000001.wav") as wav:
                    clean = np.frombuffer(wav.readframes(15 * RATE), "<i2") / 32767
            # Noise of 1 over 6 kHz, the signal's strength against 2.5 kHz of it.
            mix += np.sqrt(2 * 2500 / 6000) * 10 ** (snr / 20) * clean
        with wave.open(str(folder / f"261226_1200{15 * i:02}.wav"), "wb") as wav:
            wav.setparams((1, 2, RATE, 0, "NONE", ""))
            wav.writeframes(np.clip(100 * mix, -32767, 32767).astype("<i2").tobytes())


def ft4_recordings(folder: Path) -> None:
    lines = []
    for i, messages in enumerate(FT4, 1):
        lines.append(f"File{i:2}")
        for k, (text, snr, _) in enumerate(messages):
            lines.append(f"{'':34}{snr:3}{0.1:5.1f}{400 + 300 * k:5} {text:<37}")
    lines.append(f"File{len(FT4) + 1:2}")
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "messages.txt").write_text("\n".join(lines) + "\n")
        subprocess.run(
            ["ft4sim_mult", "9", str(len(FT4))],
            cwd=tmp, check=True, stdout=subprocess.DEVNULL, timeout=30,
        )  # fmt: skip
        for i in range(len(FT4)):
            made = Path(tmp, f"000000_{i + 1:06}.wav")
            (folder / f"261226_1300{int(7.5 * i):02}.wav").write_bytes(made.read_bytes())


# -- the real program -----------------------------------------------------


def told(data: bytes) -> str | bool | None:
    """What a UDP message of WSJT-X says: a decoded text, or whether its decoder is busy."""
    if len(data) < 12 or struct.unpack_from(">I", data)[0] != MAGIC:
        return None
    kind, at = struct.unpack_from(">I", data, 8)[0], 12

    def text() -> str:
        nonlocal at
        (n,) = struct.unpack_from(">I", data, at)
        start, at = at + 4, at + 4 + (0 if n == 0xFFFFFFFF else n)
        return data[start:at].decode()

    text()  # who sends it
    if kind == 2:  # Decode: new, time, SNR, time offset, audio frequency, mode, message
        at += struct.calcsize(">?IidI")
        text()
        return text()
    if kind == 1:  # Status: frequency, four texts, sending enabled, sending, decoding
        at += 8
        for _ in range(4):
            text()
        return bool(data[at + 2])
    return None


class Wsjtx:
    """WSJT-X in a virtual screen of its own, driven by its keys."""

    def __init__(self, home: Path, mode: str, settings: dict[str, str]):
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", 0))
        self.sender: tuple[str, int] | None = None
        (home / ".config").mkdir(parents=True, exist_ok=True)
        (home / "run").mkdir(mode=0o700)
        common = "".join(f"{k}={v}\n" for k, v in settings.items())
        (home / ".config/WSJT-X.ini").write_text(
            f"[Common]\nMode={mode}\nNDepth=3\n{common}"
            "[Configuration]\nMyCall=HB9XYZ\nMyGrid=JN47\nPSKReporter=false\n"
            # The European VHF contest: WSJT-X 3 hides its messages otherwise.
            "SpecialOpActivity=true\nSelectedActivity=2\n"
            f"UDPServer=127.0.0.1\nUDPServerPort={self.udp.getsockname()[1]}\n"
            "AcceptUDPRequests=true\n"  # see close()
            "[WideGraph]\nBinsPerPixel=4\n"  # decode up to 4 kHz
        )
        seen, shown = os.pipe()
        self.screen = subprocess.Popen(
            ["Xvfb", "-displayfd", str(shown), "-screen", "0", "1400x900x24", "-nolisten", "tcp"],
            pass_fds=[shown], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        os.close(shown)
        with os.fdopen(seen) as line:
            display = ":" + line.readline().strip()
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(home), "DISPLAY": display,
            "XDG_RUNTIME_DIR": str(home / "run"), "TMPDIR": str(home / "run"),
            "LC_ALL": "C.UTF-8",
        }  # fmt: skip
        self.log = (home / "wsjtx.log").open("w")
        self.program = subprocess.Popen(
            ["wsjtx"], env=self.env, stdout=self.log, stderr=self.log, start_new_session=True
        )
        try:
            self.window = self.find(MAIN_WINDOW)
        except BaseException:
            self.close()
            raise
        # For 0.6 of a period after a change of band, and so after its start, it writes
        # the frequency of before, and version 3 sends no decodes.
        time.sleep(0.6 * PERIOD_S[mode] + 2)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def close(self) -> None:
        """End it as its own menu would: killed, it leaves its decoder and shared memory behind.

        The next start can meet that memory again and then refuses to run.
        """
        if not self.sender:  # its first message says where it listens
            self.udp.settimeout(2)
            with contextlib.suppress(TimeoutError):
                self.sender = self.udp.recvfrom(65_535)[1]
        if self.sender:
            name = b"WSJT-X"
            message = struct.pack(">IIII", MAGIC, 2, 6, len(name)) + name
            self.udp.sendto(message, self.sender)
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.program.wait(CLOSE_S)
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self.program.pid, signal.SIGKILL)  # and jt9, its decoder
        self.program.wait()
        self.screen.terminate()
        self.screen.wait()
        self.log.close()
        self.udp.close()

    def xdotool(self, *words: str) -> str:
        done = subprocess.run(
            ["xdotool", *words], env=self.env, capture_output=True, text=True, timeout=30
        )
        return done.stdout

    def find(self, title: str) -> str:
        until = time.monotonic() + WAIT_S
        while time.monotonic() < until:
            if self.program.poll() is not None:
                fail(f"WSJT-X ended with status {self.program.returncode}")
            if found := self.xdotool("search", "--onlyvisible", "--name", title).split():
                return found[0]
            time.sleep(0.3)
        fail(f"no window with the title {title} within {WAIT_S:.0f} s")
        return ""

    def press(self, window: str, key: str) -> None:
        # A real key press: xdotool's --window sends a message to the window instead, and
        # after a Ctrl+O like that the next "o" of a real press was lost from the file name.
        self.xdotool("windowfocus", "--sync", window)
        self.xdotool("key", key)

    def decodes(self) -> list[str]:
        """What it says it decoded, until its decoder has been quiet for some seconds."""
        out: list[str] = []
        busy = worked = False
        now = time.monotonic()
        until = quiet = now + WAIT_S
        while now < (until if busy else min(quiet, until)):
            self.udp.settimeout(0.5)
            with contextlib.suppress(TimeoutError):
                data, self.sender = self.udp.recvfrom(65_535)
                news = told(data)
                if isinstance(news, bool):
                    busy, worked = news, worked or news
                elif news is not None:
                    out.append(news)
                if worked or out:
                    quiet = time.monotonic() + QUIET_S
            now = time.monotonic()
        return out

    def open(self, recordings: list[Path]) -> list[str]:
        self.press(self.window, "ctrl+o")
        dialog = self.find(OPEN_WINDOW)
        self.xdotool("windowfocus", "--sync", dialog)
        self.xdotool("type", "--delay", "10", str(recordings[0]))
        self.press(dialog, "Return")
        until = time.monotonic() + CLOSE_S
        while self.xdotool("search", "--onlyvisible", "--name", OPEN_WINDOW):
            if time.monotonic() > until:
                fail(f"WSJT-X did not take the file name {recordings[0]}")
            time.sleep(0.3)
        out = self.decodes()
        for _ in recordings[1:]:
            self.press(self.window, "F6")  # Open next in directory
            out += self.decodes()
        return out


# -- comparison -----------------------------------------------------------


def compare(mode: str, table: list, heard: list[str], logs: list[Path]) -> None:
    lines = [line for log in logs for line in tail_lines(log)]
    print(*lines, sep="\n")
    truth = {text: station for messages in table for text, _, station in messages}
    missing = [text for text in truth if text not in heard]
    # The hash of a call stands for "<...>" where WSJT-X never heard the call in full.
    strangers = [text for text in heard if text not in truth and "<" not in text]
    if missing and not (len(missing) == 1 and "<KH1/KH7Z>" in missing[0]):
        fail(f"{mode}: WSJT-X did not decode {missing}")
    if strangers:
        fail(f"{mode}: WSJT-X decoded what nobody sent: {strangers}")
    if len(lines) != len(heard):
        fail(f"{mode}: {len(heard)} decodes, but {len(lines)} lines in the log")
    want = sorted({truth[text] for text in heard if truth.get(text)})
    spots = trafficmap.ft8_spots(lines, 0, 4e9)
    got = sorted({(s["call"], s["locator"]) for s in spots})
    if got != want or {(s["mode"], s["band"]) for s in spots} != {(mode, "20m")}:
        fail(f"{mode}: WSJT-X heard {want}, the box shows {got}")
    print(f"PASS {mode}: {len(heard)} messages, {len(got)} stations with a locator\n")


def check_ft8(tmp: Path) -> None:
    """One log for all time: ALL.TXT is a link to the box's folder."""
    home, box, wavs = tmp / "ft8", tmp / "box-ft8", tmp / "wav-ft8"
    data = home / ".local/share/WSJT-X"
    for folder in (data, box, wavs):
        folder.mkdir(parents=True)
    (data / "ALL.TXT").symlink_to(box / "ALL.TXT")
    ft8_recordings(wavs)
    with Wsjtx(home, "FT8", {}) as wsjtx:
        heard = wsjtx.open(sorted(wavs.iterdir()))
    compare("FT8", FT8, heard, trafficmap.ft8_files(box))


def check_ft4(tmp: Path) -> None:
    """A log per month: the names of the coming months are links to the box's folder."""
    home, box, wavs = tmp / "ft4", tmp / "box-ft4", tmp / "wav-ft4"
    data = home / ".local/share/WSJT-X"
    for folder in (data, box, wavs):
        folder.mkdir(parents=True)
    year = datetime.now(UTC).year
    # A recording has no date on the air: its log has no month in its name.
    names = ["-ALL.TXT"]
    names += [f"{y}-{month:02}-ALL.TXT" for y in (year, year + 1) for month in range(1, 13)]
    for name in names:
        (data / name).symlink_to(box / name)
    ft4_recordings(wavs)
    with Wsjtx(home, "FT4", {"splitAllTxtMonthly": "true"}) as wsjtx:
        heard = wsjtx.open(sorted(wavs.iterdir()))
    logs = trafficmap.ft8_files(box)
    if len(logs) != 1 or logs[0].name not in names:
        fail(f"no log of the month: {sorted(p.name for p in box.iterdir())}")
    compare("FT4", FT4, heard, logs)


def check_wspr(tmp: Path) -> None:
    from sdrdsp.inventions import wspr

    folder = tmp / "wspr"
    folder.mkdir()
    for i, (text, _) in enumerate(WSPR):
        name = f"261226_12{2 * i:02}.c2"
        for argv in (["wsprsim", "-s", "-15", "-o", name, text],
                     ["wsprd", "-f", "14.0956", "-a", ".", name]):  # fmt: skip
            subprocess.run(argv, cwd=folder, stdout=subprocess.DEVNULL, timeout=60, check=False)
    lines = tail_lines(folder / "ALL_WSPR.TXT")
    print(*lines, sep="\n")
    want = [station for _, station in WSPR if station]
    for reader in (wspr, trafficmap.WsprLite):
        got = [(s["call"], s["locator"]) for s in trafficmap.wspr_spots(lines, 0, 4e9, reader)]
        if got != want:
            fail(f"WSPR: sent {want}, {reader.__name__} reads {got}")
    print(f"PASS WSPR: {len(lines)} messages, {len(want)} stations with a locator")


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--keep", type=Path, help="work in this folder and leave the files there")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        folder = args.keep or Path(tmp)
        folder.mkdir(parents=True, exist_ok=True)
        check_ft8(folder.resolve())
        check_ft4(folder.resolve())
        check_wspr(folder.resolve())
    return 0


if __name__ == "__main__":
    sys.exit(main())
