"""Turn a recorded call into sound, with a voice decoder that the box's owner installed.

DMR sends speech in AMBE+2, a code that its maker holds patents on. In Europe the
one for this rate has run out, in the USA it has not. TETRA has a code of its own;
ETSI publishes a decoder for it, and does not let others pass it on. The box therefore
ships neither: `scripts/13-voice-codecs.sh` builds mbelib for DMR and ETSI's decoder
for TETRA on the box itself, for those who may use them. Without them calls are still
recorded and measured, and can be turned into sound later.

Both read what came over the air, so they run in a process of their own with a
limit on time and memory (`make`), and never inside a job that holds a radio.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import wave
from collections.abc import Iterable
from pathlib import Path

import numpy as np

from ..boxpaths import WINDOWS, native
from . import store, tchs

FOLDER = native("/usr/local/lib/sdr-box-codecs")
PROGRAMS = {  # by system: what the script puts there
    "dmr": "mbe.dll" if WINDOWS else "libmbe.so",
    "tetra": "tetra-sdecoder.exe" if WINDOWS else "tetra-sdecoder",
}
SAMPLE_RATE = 8000
FRAME = 160  # samples in 20 ms
TIMEOUT_S = 120
MEMORY = 1024**3
QUALITY = 3  # mbelib's effort for unvoiced sounds, 1 to 64: its own programs use 3


class NoDecoder(RuntimeError):
    pass


class _Parameters(ctypes.Structure):
    """mbe_parms of mbelib 1.3."""

    _fields_ = (
        ("w0", ctypes.c_float), ("L", ctypes.c_int), ("K", ctypes.c_int),
        ("Vl", ctypes.c_int * 57), ("Ml", ctypes.c_float * 57),
        ("log2Ml", ctypes.c_float * 57), ("PHIl", ctypes.c_float * 57),
        ("PSIl", ctypes.c_float * 57), ("gamma", ctypes.c_float),
        ("un", ctypes.c_int), ("repeat", ctypes.c_int),
    )  # fmt: skip


def installed(system: str) -> Path | None:
    """The voice decoder's file, if the owner installed one."""
    path = Path(os.environ.get("SDRDSP_VOICE_CODECS") or FOLDER) / PROGRAMS[system]
    return path if path.is_file() else None


def decoders() -> dict[str, bool]:
    return {system: installed(system) is not None for system in PROGRAMS}


def missing(systems: Iterable[str]) -> str:
    """Why the calls of these systems will not be heard on this box, or nothing."""
    without = [s.upper() for s in PROGRAMS if s in systems and installed(s) is None]
    if not without:
        return ""
    if WINDOWS:
        return (
            "there is no voice decoder for Windows yet: calls are recorded and measured, not heard"
        )
    return (
        f"no voice decoder for {' and '.join(without)} is installed: calls are recorded and "
        "measured, not heard. See scripts/13-voice-codecs.sh and docs/clear-traffic.md"
    )


def _needed(system: str) -> Path:
    path = installed(system)
    if path is None:
        raise NoDecoder(missing([system]))
    return path


# Where the 72 bits of a speech frame go in the four codewords that mbelib takes. The first
# bits of each symbol fill codeword 0 and then 1, the second ones the end of 1, 2 and 3.
def _layout() -> list[tuple[int, int]]:
    where = [(0, k) for k in range(23, -1, -1)] + [(1, k) for k in range(22, -1, -1)]
    where += [(2, k) for k in range(10, -1, -1)] + [(3, k) for k in range(13, -1, -1)]
    order = [i for first in range(4) for i in range(first, 72, 4)]
    out: list = [None] * 72
    for place, at in zip(where, order, strict=True):
        out[at] = place
    return out


LAYOUT = _layout()


class Decoder:
    """The speech of one DMR call, frame by frame."""

    def __init__(self, path: Path | None = None):
        path = path or _needed("dmr")
        try:
            self.lib = ctypes.CDLL(str(path))
            self.frame = self.lib.mbe_processAmbe3600x2450Frame
            version = ctypes.create_string_buffer(64)
            self.lib.mbe_printVersion(version)
        except (OSError, AttributeError) as exc:
            raise NoDecoder(f"{path} is not a usable voice decoder: {exc}") from None
        if not version.value.startswith(b"1.3"):  # the layout above is that of 1.3
            raise NoDecoder(f"{path} is version {version.value.decode(errors='replace')}, not 1.3")
        self.state = [_Parameters() for _ in range(3)]
        self.lib.mbe_initMbeParms(*map(ctypes.byref, self.state))
        self.bad = self.frames = 0
        self.data = b""  # the 49 bits of the last frame, one per byte, after its correction

    def _one(self, bits: np.ndarray) -> np.ndarray:
        frame = ((ctypes.c_char * 24) * 4)()
        for (row, column), bit in zip(LAYOUT, bits, strict=True):
            frame[row][column] = int(bit)
        sound = (ctypes.c_short * FRAME)()
        wrong, all_wrong = ctypes.c_int(), ctypes.c_int()
        note, data = ctypes.create_string_buffer(256), ctypes.create_string_buffer(49)
        self.frame(sound, ctypes.byref(wrong), ctypes.byref(all_wrong), note, frame, data,
                   *map(ctypes.byref, self.state), QUALITY)  # fmt: skip
        self.frames += 1
        self.data = data.raw
        self.bad += b"R" in note.value or b"M" in note.value  # repeated or muted
        return np.ctypeslib.as_array(sound).copy()

    def burst(self, speech: bytes | None) -> np.ndarray:
        """60 ms of sound. A burst that was missed is silence."""
        if speech is None:
            return np.zeros(3 * FRAME, np.int16)
        bits = np.unpackbits(np.frombuffer(speech, np.uint8)).reshape(3, 72)
        return np.concatenate([self._one(frame) for frame in bits])

    def sound(self, bursts: list[bytes | None]) -> np.ndarray:
        return np.concatenate([self.burst(b) for b in bursts])


class TetraDecoder:
    """The speech of one TETRA call, through ETSI's `sdecoder`: a file in, a file out.

    It takes 138 words of 16 bits for each 30 ms: one that says "this frame is bad", and
    the 137 bits. For a bad frame it goes on with the last good one and fades out."""

    WORDS = 138
    FRAME = 240  # samples in 30 ms

    def __init__(self, path: Path | None = None):
        self.path = path or _needed("tetra")
        self.frames = self.bad = 0

    def words(self, bursts: list[bytes | None]) -> np.ndarray:
        out = np.zeros((2 * len(bursts), self.WORDS), np.int16)
        out[:, 0] = 1
        for i, b in enumerate(bursts):
            if b:
                bits = np.unpackbits(np.frombuffer(b, np.uint8)[1:])[: tchs.SPEECH_BITS]
                out[2 * i : 2 * i + 2, 0] = not b[0]
                out[2 * i : 2 * i + 2, 1:] = bits.reshape(2, tchs.FRAME_BITS)
        return out

    def sound(self, bursts: list[bytes | None]) -> np.ndarray:
        words = self.words(bursts)
        heard = np.repeat([b is not None for b in bursts], 2)
        self.frames, self.bad = int(heard.sum()), int((words[heard, 0] == 1).sum())
        with tempfile.TemporaryDirectory(prefix="sdr-tetra-") as home:
            speech, made = Path(home) / "speech", Path(home) / "sound"
            speech.write_bytes(words.tobytes())
            try:
                subprocess.run([str(self.path), str(speech), str(made)], check=True, cwd=home,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=TIMEOUT_S)  # fmt: skip
                sound = np.fromfile(made, np.int16)
            except (OSError, subprocess.SubprocessError) as exc:
                raise NoDecoder(f"{self.path} is not a usable voice decoder: {exc}") from None
        if len(sound) != len(words) * self.FRAME:
            raise NoDecoder(f"{self.path} made {len(sound)} samples of {len(words)} frames")
        sound[~np.repeat(heard, self.FRAME)] = 0
        return sound


DECODERS = {"dmr": Decoder, "tetra": TetraDecoder}


def write_wav(path: Path, call: Path) -> dict:
    """Decode the call behind this .json into a WAV file. Runs in the helper process."""
    system = _system(call)
    decoder = DECODERS[system]()
    sound = decoder.sound(store.speech(call, system))
    new = path.with_name(f".new-{path.name}")
    try:
        with wave.open(str(new), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(SAMPLE_RATE)
            out.writeframes(sound.astype("<i2").tobytes())
        if not WINDOWS:
            new.chmod(0o640)
        new.replace(path)
    finally:
        new.unlink(missing_ok=True)
    return {"frames": decoder.frames, "bad_frames": decoder.bad}


def _system(call: Path) -> str:
    about = store.read(call)
    if about is None or store.past(about):
        raise store.StoreError("no such call")
    if about.get("kind") == "text":
        raise store.StoreError("this is a text message: there is nothing to hear")
    return about["system"]


def _limits() -> None:  # pragma: no cover - in the child
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def make(folder: Path, call_id: str, *, cancel: threading.Event | None = None) -> dict:
    """The sound of a recorded call, made in a process of its own."""
    call = store.find(folder, call_id)
    _needed(_system(call))
    argv = [sys.executable, "-m", "sdrdsp", "calls", "sound", call_id, "--here"]
    argv += ["--folder", str(folder)]
    more = {} if WINDOWS else {"preexec_fn": _limits}
    root = Path(__file__).resolve().parents[2]
    env = {**os.environ, "OPENBLAS_NUM_THREADS": "1", "PYTHONPATH": str(root)}
    try:
        with subprocess.Popen(
            argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env, **more
        ) as child:
            deadline = time.monotonic() + TIMEOUT_S
            try:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise NoDecoder("sound deferred at shutdown")
                    try:
                        output, _ = child.communicate(
                            timeout=0.2 if cancel is not None else TIMEOUT_S
                        )
                        break
                    except subprocess.TimeoutExpired:
                        if time.monotonic() >= deadline:
                            raise
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()
        answer = json.loads(output or "{}")
    except (subprocess.TimeoutExpired, ValueError, OSError) as exc:
        raise NoDecoder(f"the voice decoder gave up: {type(exc).__name__}") from None
    if child.returncode or "error" in answer:
        raise NoDecoder(str(answer.get("error") or "the voice decoder gave up")[:300])
    return {"id": call_id, "sound": str(call.with_suffix(".wav")), **answer}
