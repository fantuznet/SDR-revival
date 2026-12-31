"""Build the voice decoders on Windows, as `scripts/13-voice-codecs.sh` does on Linux.

The same sources with the same checksums, built on the owner's own computer once the owner
has read who may use them. Windows has no compiler, so one is fetched for the build and
deleted after it: Zig, whose package on PyPI holds a complete C compiler for Windows.

`check` turns a made-up call into sound and compares every sample with what the decoder
built on Linux makes of it.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path

import numpy as np

from ..boxpaths import WINDOWS, replace
from . import sound, tchs

MBELIB_COMMIT = "9a04ed5c78176a9965f3d43f7aa1b1f5330e771f"  # as in the script for Linux
MBELIB_URL = f"https://raw.githubusercontent.com/szechyjs/mbelib/{MBELIB_COMMIT}/"
MBELIB = {
    "COPYRIGHT": "59df7c481fca54d6ccab5ef36fe1ae6a8217b7f5e13ee4d18f63684a29871b8b",
    "ambe3600x2400.c": "30fc8c891bd0e2971115381d85bda874a5fdf549b295db66dec6f43efcb70ca1",
    "ambe3600x2400_const.h": "27dd645e468c3ba1f0d2e420cc784ea5f8850cc973ce4a4f8519c4055c1511a1",
    "ambe3600x2450.c": "677f1542021011d91e79b5ee7dfe2579e6f02fd173dbbfb4e69c6eba859465e0",
    "ambe3600x2450_const.h": "cb02e200baa88e7cda37b9dc57085fd942a9f2911e9707e5c5f998de57f2361a",
    "ecc.c": "ea2dfd7d7b2f00ac640e2b0b215ddcf97425c4a822b74811120c7ae7a7fef88a",
    "ecc_const.h": "8bd6b61dce5684e92dfbe3f5e4ddfce522dc5be3e3387a99361e645f9e60f153",
    "imbe7100x4400.c": "3309d18dccee7e9893f84ac38ae954bb0673eed2edd2f56de8b5addefef74a42",
    "imbe7200x4400.c": "da185a5cdcaf2dd2d03a6ea2524bdeea339f97a9d5985efc0fc3a0ad41f172b9",
    "imbe7200x4400_const.h": "62982451d7c23d3d6d255bf1dff34c4bdcf9c40e0aa04b7f5f40393705924737",
    "mbelib.c": "f51242d7d23693870af503c7614a886ed6f119c5f215a1841fa81714b7f425ed",
    "mbelib.h": "be480617bb4750d2a6ed493b24a80c9e958c60ff3dd58c928fc348b5a46d312e",
    "mbelib_const.h": "656718c330e5170b2fa5979d9b28bfb96f970f5af7211f29b450481afbe4d07d",
}
ETSI_URL = "https://www.etsi.org/deliver/etsi_en/300300_300399/30039502/01.03.01_60/en_30039502v010301p0.zip"
ETSI_SHA256 = "1fe18c4773c8ccb52ef23ca5b4a0b0841b38d54ddd5d9c7d86eb8b060f132f39"
ZIG_URL = "https://files.pythonhosted.org/packages/c8/6c/2013114fa780f0cf490cdc98bdd5bf7dce706a5dbd86e50ec4132cf7d4b1/ziglang-0.17.1-py3-none-win_amd64.whl"
ZIG_SHA256 = "69c3dfc3aff6a297ec4017aa904782c0e450eb988982d7f675d83edce27526fb"
ZIG_MB = 102
UNPACKED = 600 * 1024**2  # more than Zig unpacked
BUILD_S = 900

NAMES = {"dmr": "mbelib 1.3.0", "tetra": "ETSI's TETRA speech decoder"}
SOURCES = {
    "dmr": f"{MBELIB_COMMIT} from https://github.com/szechyjs/mbelib",
    "tetra": f"sha256 {ETSI_SHA256} from {ETSI_URL}",
}
VERSIONS = {"dmr": MBELIB_COMMIT, "tetra": ETSI_SHA256}
KEPT = {  # beside the decoder itself
    "dmr": ("mbelib.version", "mbelib.COPYRIGHT"),
    "tetra": ("tetra-sdecoder.version",),
}
NOTES = {
    "dmr": """About patents
  AMBE+2 is a speech code of Digital Voice Systems, Inc. (DVSI). As far as
  Google Patents shows, the European patent on the rate that DMR uses
  (EP1465158) ended in March 2024, and the one in the USA (US 8359197) runs
  until May 2028. Elsewhere, and for anything you sell, ask somebody who knows.
  mbelib's authors give no licence to patents and offer it for study.
  This is no legal advice. What you may listen to is another question:
  docs/clear-traffic.md.""",
    "tetra": """About the copyright
  ETSI publishes this code, from 1995, as part of the standard EN 300 395-2 and
  keeps the copyright. The file comes with no licence of its own: use what is
  built here on this box, and do not pass on the code or the program. Patents
  that their owners declared for TETRA are in ETSI's list SR 000 314.
  This is no legal advice. What you may listen to is another question:
  docs/clear-traffic.md.""",
}

# In front of each file of mbelib, here and in the script for Linux. The noise in a voice
# comes from rand(), which is another one in every C library, and cosf() and powf() differ
# in the last bit. With this the same call has the same samples everywhere.
SAME_H = """\
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
/* rand() of the GNU C library, for the seed 1 that nobody changes. */
static inline int same_rand(void) {
  static uint32_t r[31];
  static int at = -1;
  if (at < 0) {
    int64_t v = 1;
    for (int i = 0; i < 31; i++, v = 16807 * v % 2147483647) r[i] = (uint32_t) v;
    at = 3;
    for (int i = 0; i < 310; i++, at = (at + 1) % 31) r[at] += r[(at + 28) % 31];
  }
  uint32_t v = r[at] += r[(at + 28) % 31];
  at = (at + 1) % 31;
  return (int) (v >> 1);
}
#undef RAND_MAX
#define RAND_MAX 2147483647
#define rand same_rand
#define cosf(x) ((float) cos((double) (x)))
#define powf(x, y) ((float) pow((double) (x), (double) (y)))
"""
# ETSI's program opens its files as text, which Windows then changes.
BINARY_H = """\
#include <stdio.h>
#include <string.h>
static inline FILE *open_binary(const char *name, const char *mode) {
  char full[8] = {0};
  strncpy(full, mode, 4);
  if (!strchr(full, 'b')) strcat(full, "b");
  return fopen(name, full);
}
#define fopen open_binary
"""
FLAGS = ["-O2", "-fstack-protector-strong", "-ffp-contract=off", "-fwrapv"]

# What the made-up call of `check` sounds like, by the decoders that the script builds on
# Linux (tests/test_calls_codecs.py): SHA-256 of its samples.
KNOWN = {
    "dmr": "69910bb507b0f39f506fe15219b7a92704cde8567eb059a58765db724b2d09e3",
    "tetra": "016e2d3ea68efb045857d78ee603bc9e0cf468cfad432ff56048ce2bb0382a08",
}

Say = Callable[[str], None]


class BuildError(RuntimeError):
    pass


def folder() -> Path:
    return Path(os.environ.get("SDRDSP_VOICE_CODECS") or sound.FOLDER)


def _right(data: bytes, sha256: str, name: str) -> bytes:
    if hashlib.sha256(data).hexdigest() != sha256:
        raise BuildError(f"{name} is not the file it should be; not building")
    return data


def fetch(url: str, sha256: str, most: int = 8 * 1024**2) -> bytes:
    name = url.rsplit("/", 1)[1]
    request = urllib.request.Request(url, headers={"User-Agent": "sdr-box"})
    try:
        with urllib.request.urlopen(request, timeout=60) as r:
            data = r.read(most + 1)
    except OSError as exc:
        raise BuildError(f"could not get {url}: {exc}") from None
    return _right(data, sha256, name)


def _zig(home: Path) -> list[str]:
    """The compiler, unpacked below `home`."""
    data = fetch(ZIG_URL, ZIG_SHA256, 2 * ZIG_MB * 10**6)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if sum(i.file_size for i in z.infolist()) > UNPACKED:
            raise BuildError("the compiler is larger than it should be; not building")
        z.extractall(home / "zig")
    return [str(home / "zig" / "ziglang" / "zig.exe"), "cc", "-target", "x86_64-windows-gnu"]


def compiler(home: Path, say: Say) -> list[str]:
    if not WINDOWS:
        return ["gcc"]
    say(f"Fetching a compiler ({ZIG_MB} MB, deleted after the build)")
    return _zig(home)


def _run(argv: list[str], home: Path) -> None:
    env = {**os.environ, "ZIG_GLOBAL_CACHE_DIR": str(home / "c"), "ZIG_LOCAL_CACHE_DIR": str(home / "c")}  # fmt: skip
    try:
        done = subprocess.run(argv, cwd=home, env=env, capture_output=True, text=True,
                              errors="replace", timeout=BUILD_S)  # fmt: skip
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BuildError(f"the compiler gave up: {type(exc).__name__}") from None
    if done.returncode:
        raise BuildError("the compiler says: " + "\n".join(done.stderr.splitlines()[-20:]))


def _dmr(home: Path, cc: list[str], archive: Path | None, say: Say) -> Path:
    say("Fetching mbelib")
    for name, sha256 in MBELIB.items():
        (home / name).write_bytes(fetch(MBELIB_URL + name, sha256))
    (home / "same.h").write_text(SAME_H)
    out = sound.PROGRAMS["dmr"]
    more = [] if WINDOWS else ["-fPIC"]
    sources = sorted(n for n in MBELIB if n.endswith(".c"))
    say("Building it")
    _run([*cc, *FLAGS, *more, "-shared", "-include", "same.h", *sources, "-o", out, "-lm"], home)
    return home / out


def objects(makefile: str, program: str) -> list[str]:
    """The C files that a program is made of, by its makefile."""
    lines = makefile.replace("\r", "").replace("\\\n", " ").splitlines()
    known = dict(re.findall(r"^(\w+)[ \t]*=[ \t]*(.*)$", "\n".join(lines), re.M))
    at = next((i for i, x in enumerate(lines) if re.match(rf"{program}\s*:", x)), len(lines))
    # ETSI's names them in the command and not as what the program depends on.
    needs = " ".join([x.split(":", 1)[1] for x in lines[at : at + 1]])
    for x in lines[at + 1 :]:
        if not x.startswith("\t"):
            break
        needs += " " + x
    for _ in range(5):
        needs = re.sub(r"\$[({](\w+)[)}]", lambda m: known.get(m[1], ""), needs)
    names = [w[:-2] + ".c" for w in needs.lower().split() if w.endswith((".o", ".c"))]
    return list(dict.fromkeys(names))


def _tetra(home: Path, cc: list[str], archive: Path | None, say: Say) -> Path:
    if archive:
        data = _right(archive.read_bytes(), ETSI_SHA256, archive.name)
    else:
        say("Fetching ETSI's file")
        try:
            data = fetch(ETSI_URL, ETSI_SHA256)
        except BuildError as exc:
            raise BuildError(
                f"{exc}. A copy from another computer can be named with --zip"
            ) from None
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            where = info.filename.lower().replace("\\", "/").split("/")
            if info.is_dir() or "c-code" not in where or info.file_size > 4 * 1024**2:
                continue
            text = z.read(info).rstrip(b"\x1a")
            if where[-1].endswith(".h"):  # from when a long had 32 bits
                text = re.sub(rb"(?m)^(typedef\s+)long(\s+Word32;)", rb"\1int\2", text)
            (home / where[-1]).write_bytes(text)  # the names in its code are in small letters
    try:
        sources = objects((home / "makefile").read_text("latin-1"), "sdecoder")
    except OSError:
        sources = []
    if not sources:
        raise BuildError("ETSI's file has no list of what its decoder is made of; not building")
    (home / "binary.h").write_text(BINARY_H)
    out = sound.PROGRAMS["tetra"]
    # C had no round() of its own then.
    old = ["-std=gnu89", "-w", "-fno-builtin", "-Dround=etsi_round", "-I."]
    say("Building it")
    _run([*cc, *FLAGS, *old, "-include", "binary.h", *sources, "-o", out, "-lm"], home)
    return home / out


def there(system: str) -> bool:
    try:
        said = (folder() / KEPT[system][0]).read_text().strip()
    except OSError:
        return False
    return said == VERSIONS[system] and sound.installed(system) is not None


def build(system: str, archive: Path | None = None, say: Say = lambda _: None) -> Path:
    """Get the source, build it, and put the decoder where `sound` looks for it."""
    out = folder()
    # A short name: the compiler writes long ones below it.
    with tempfile.TemporaryDirectory(prefix="sdrv", ignore_cleanup_errors=True) as tmp:
        home, tools = Path(tmp) / "s", Path(tmp) / "t"
        home.mkdir()
        tools.mkdir()
        made = {"dmr": _dmr, "tetra": _tetra}[system](home, compiler(tools, say), archive, say)
        out.mkdir(parents=True, exist_ok=True)
        for source in (made, *([home / "COPYRIGHT"] if system == "dmr" else [])):
            name = made.name if source == made else "mbelib.COPYRIGHT"
            new = out / f".new-{name}"
            shutil.copy(source, new)
            replace(new, out / name)
    (out / KEPT[system][0]).write_text(VERSIONS[system] + "\n")
    return out / made.name


def remove() -> list[str]:
    gone = []
    for system, name in sound.PROGRAMS.items():
        for path in (folder() / n for n in (name, *KEPT[system])):
            if path.is_file():
                path.unlink()
                gone.append(path.name)
    if folder().is_dir() and not any(folder().iterdir()):
        folder().rmdir()
    return gone


# --- the same samples as on Linux ----------------------------------------------------------------


def _numbers() -> Iterator[int]:
    """Bytes that are the same with every version of everything."""
    block = 0
    while True:
        yield from hashlib.sha256(b"sdr-box voice %d" % block).digest()
        block += 1


def made_up(system: str) -> list[bytes | None]:
    """A call of some seconds with a voice, wrong bits, noise and a gap."""
    r = _numbers()
    if system == "tetra":
        size = tchs.SPEECH_BITS
        out: list[bytes | None] = []
        for i in range(120):
            bits = np.array([next(r) & 1 for _ in range(size)], np.uint8)
            out.append(bytes([i % 10 != 9]) + np.packbits(bits).tobytes())
        return [*out[:60], None, *out[60:]]
    from . import dmr_voice as voice

    frames = [voice.frame(pitch, 0, 14, 100, 30, 5, 5, 5, 3) for pitch in range(8, 120, 4)]
    frames = [f for f in frames for _ in range(9)]
    for _ in range(240):
        most = (voice.SILENCE - 4, *(2 ** len(p) for p in voice.PLACES[1:]))
        frames.append(voice.frame(*((next(r) << 8 | next(r)) % n for n in most)))
    bits = np.concatenate(frames)
    wrong = np.array([next(r) < 5 for _ in range(len(bits))], np.uint8)  # 2 %
    wrong[: len(bits) // 4] = 0
    bursts = [np.packbits(b).tobytes() for b in (bits ^ wrong).reshape(-1, 216)]
    return [*bursts[:100], None, *bursts[100:]]


def heard(system: str) -> str:
    """The made-up call through the decoder that is installed. Runs in the helper process."""
    samples = sound.DECODERS[system]().sound(made_up(system))
    return hashlib.sha256(samples.astype("<i2").tobytes()).hexdigest()


def check(system: str) -> dict:
    said = sound.helper(["codecs", system, "--here"])
    return {"system": system, "same_as_on_linux": said["sha256"] == KNOWN[system], **said}


# --- by hand ------------------------------------------------------------------------------------


def run(args) -> dict:
    """`sdrdsp calls codecs`"""

    def say(text: str) -> None:
        print(text, file=sys.stderr, flush=True)

    what = args.what
    if args.here:
        return {"sha256": heard(what)}
    if what == "check":
        found = [s for s, yes in sound.decoders().items() if yes]
        if not found:
            raise sound.NoDecoder(sound.missing(sound.PROGRAMS))
        return {"checked": [check(s) for s in found]}
    if not WINDOWS:
        raise BuildError(f"on Linux type: sudo scripts/13-voice-codecs.sh {what}")
    if what == "remove":
        return {"removed": remove()}
    say(NOTES[what])
    if args.dry_run:
        return {"would_build": f"{NAMES[what]} ({SOURCES[what]})", "in": str(folder())}
    if not args.yes:
        if not sys.stdin.isatty():
            raise BuildError("read the note above, then type this again with --yes")
        say("May you use it where you are? Type yes to build it:")
        if input().strip().lower() != "yes":
            raise BuildError("nothing was changed")
    if there(what):
        say(f"{NAMES[what]} is already there")
    else:
        build(what, args.zip, say)
        say("Comparing its sound with that of a Linux box")
    return {"decoder": str(sound.installed(what)), **check(what)}
