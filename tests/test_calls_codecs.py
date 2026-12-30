"""The voice decoders that are built on Windows: nothing is downloaded or built here.

The real thing runs on GitHub: packaging/windows/smoke.ps1, scripts/ci/voice-codecs.sh and
scripts/ci/tetra-reference.sh."""

import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from sdrdsp.calls import cage, codecs, sound

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / "scripts" / "13-voice-codecs.sh").read_text(encoding="utf-8")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("SDRDSP_VOICE_CODECS", str(tmp_path / "codecs"))
    return tmp_path / "codecs"


def test_the_same_sources_and_notes_as_on_linux():
    for said in (codecs.MBELIB_COMMIT, codecs.ETSI_SHA256, codecs.ETSI_URL, *codecs.NOTES.values()):
        assert said in SCRIPT
    assert re.search(r"<<'SAME'\n(.*?)SAME\n", SCRIPT, re.S)[1] == codecs.SAME_H


def test_what_etsis_decoder_is_made_of():
    makefile = (
        "# comment\r\nCC = cc\r\nOBJ = Sdecoder.o \\\r\n  sub_dsp.o $(MORE)\r\nMORE = tetra_op.o\r\n"
        "scoder: scoder.o sub_dsp.o\r\n\tcc -o scoder\r\nsdecoder : $(OBJ) source.h\r\n\tcc\r\n"
    )
    assert codecs.objects(makefile, "sdecoder") == ["sdecoder.c", "sub_dsp.c", "tetra_op.c"]
    assert codecs.objects(makefile, "ccoder") == []
    # ETSI's own way: no dependencies, the C files in the command.
    makefile = (
        "CFLAGS\t=\t-I.\r\n\r\nSRCS1\t\t=\tscoder.c\t\tsub_dsp.c\r\n\r\n"
        "SRCS3\t\t=\tsdecoder.c\t\tsdec_tet.c\t\\\r\n\t\t\ttetra_op.c\r\n\r\n"
        "all:\t\tscoder\tsdecoder\r\n\r\nscoder:\r\n\t$(CC) $(SRCS1) $(CFLAGS) -o scoder\r\n\r\n"
        "sdecoder:\r\n\t$(CC) $(SRCS3) $(CFLAGS) -o sdecoder\r\n\r\nclean:\r\n\trm -f core *.o\r\n"
    )
    assert codecs.objects(makefile, "sdecoder") == ["sdecoder.c", "sdec_tet.c", "tetra_op.c"]


def test_only_the_right_file_is_built(home, tmp_path, monkeypatch):
    class Answer(io.BytesIO):
        pass

    monkeypatch.setattr(codecs.urllib.request, "urlopen", lambda *a, **k: Answer(b"other"))
    monkeypatch.setattr(codecs, "compiler", lambda *a: ["none"])
    for system in ("dmr", "tetra"):
        with pytest.raises(codecs.BuildError, match="not the file it should be"):
            codecs.build(system)
    (tmp_path / "x.zip").write_bytes(b"other")
    with pytest.raises(codecs.BuildError, match=r"x\.zip is not the file"):
        codecs.build("tetra", tmp_path / "x.zip")

    def refused(*a, **k):
        raise OSError("no internet")

    monkeypatch.setattr(codecs.urllib.request, "urlopen", refused)
    with pytest.raises(codecs.BuildError, match=r"no internet.*--zip"):
        codecs.build("tetra")
    assert not home.exists()


def _archive(path: Path) -> Path:
    """A file laid out like ETSI's, with a program that writes 240 samples for each frame."""
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("C-CODE/MAKEFILE", "sdecoder: sdecoder.o\r\n\tcc\r\n\x1a")
        z.writestr("C-CODE/SOURCE.H", "typedef long int Other;\r\ntypedef long   Word32;\r\n")
        z.writestr("../C-CODE/../EVIL.H", "x")
        z.writestr(
            "C-CODE/SDECODER.C",
            """#include <stdio.h>
#include "source.h"
double round(x) double x; { return 0; }
int main(argc, argv) int argc; char **argv; {
  FILE *in = fopen(argv[1], "r"), *out = fopen(argv[2], "w");
  short word[138], sound[240]; int i;
  while (fread(word, 2, 138, in) == 138) {
    for (i = 0; i < 240; i++) sound[i] = sizeof(Word32) * 10 + word[0];
    fwrite(sound, 2, 240, out);
  }
  return fclose(out);
}""",
        )
    return path


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("gcc"), reason="needs gcc")
def test_a_program_is_built_put_in_its_place_and_removed(home, tmp_path, monkeypatch):
    archive = _archive(tmp_path / "etsi.zip")
    monkeypatch.setattr(codecs, "ETSI_SHA256", hashlib.sha256(archive.read_bytes()).hexdigest())
    monkeypatch.setitem(codecs.VERSIONS, "tetra", codecs.ETSI_SHA256)
    assert not codecs.there("tetra")
    said = []
    assert codecs.build("tetra", archive, said.append) == home / "tetra-sdecoder"
    assert codecs.there("tetra") and said == ["Building it"]
    assert not list(tmp_path.rglob("evil.h"))
    samples = sound.TetraDecoder().sound(codecs.made_up("tetra"))
    # A Word32 has four bytes, bad frames say so, and the gap of 60 ms is silent.
    assert samples[0] == 40 and samples[9 * 480] == 41
    assert not samples[60 * 480 : 61 * 480].any() and len(samples) == 121 * 480
    assert codecs.check("tetra")["same_as_on_linux"] is False
    assert sorted(codecs.remove()) == ["tetra-sdecoder", "tetra-sdecoder.version"]
    assert not home.exists() and codecs.remove() == []


def test_the_made_up_calls_never_change():
    """The known sums of the samples hang on them."""
    for system, size, whole in (("dmr", 27, 164), ("tetra", 36, 120)):
        call = codecs.made_up(system)
        assert {len(b) for b in call if b} == {size} and len(call) == whole + 1
        assert codecs.made_up(system) == call and call.count(None) == 1


def _asked(monkeypatch, capsys, what, **more):
    args = SimpleNamespace(what=what, yes=False, dry_run=False, zip=None, here=False)
    args.__dict__.update(more)
    try:
        return codecs.run(args), capsys.readouterr().err
    except RuntimeError as exc:
        return str(exc), capsys.readouterr().err


def test_the_owner_is_asked_first(home, monkeypatch, capsys):
    monkeypatch.setattr(codecs, "WINDOWS", False)
    assert "sudo scripts/13-voice-codecs.sh dmr" in _asked(monkeypatch, capsys, "dmr")[0]
    monkeypatch.setattr(codecs, "WINDOWS", True)
    built = []
    monkeypatch.setattr(codecs, "build", lambda *a: built.append(a[0]))
    monkeypatch.setattr(codecs, "check", lambda s: {"same_as_on_linux": True})
    monkeypatch.setattr(sys, "stdin", io.StringIO("yes\n"))  # nobody sits there
    said, note = _asked(monkeypatch, capsys, "dmr")
    assert "--yes" in said and "US 8359197" in note and not built
    said, note = _asked(monkeypatch, capsys, "tetra", dry_run=True)
    assert codecs.ETSI_URL in said["would_build"] and "keeps the copyright" in note and not built
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda: "no")
    assert _asked(monkeypatch, capsys, "dmr")[0] == "nothing was changed" and not built
    assert _asked(monkeypatch, capsys, "dmr", yes=True)[0]["same_as_on_linux"]
    assert built == ["dmr"]
    assert "is installed" in _asked(monkeypatch, capsys, "check")[0]


def test_a_process_with_too_much_memory_ends():
    """On Linux and on Windows, with everything that it starts."""
    code = "import subprocess, sys; print('in', flush=True); x = bytearray(%d); print('out')"
    for size, words in ((10**6, ["in", "out"]), (10**9, ["in"])):
        argv = [sys.executable, "-c", code % size]
        with cage.Popen(argv, 400 * 1024**2, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as p:  # fmt: skip
            out, _ = p.communicate(timeout=60)
        assert out.split() == words and (p.returncode == 0) == (len(words) == 2)
    with pytest.raises(OSError):
        cage.Popen(["/no/such/program"], 10**9)


@pytest.mark.skipif(not os.environ.get("SDRDSP_TEST_VOICE_CODECS"), reason="needs a voice decoder")
def test_the_real_decoder_has_the_samples_that_are_known(monkeypatch):
    monkeypatch.setenv("SDRDSP_VOICE_CODECS", os.environ["SDRDSP_TEST_VOICE_CODECS"])
    for system in (s for s, there in sound.decoders().items() if there):
        assert codecs.check(system)["same_as_on_linux"], codecs.check(system)
