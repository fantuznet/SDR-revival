"""A box starts with the last stations file that worked when the present one is damaged."""

import io
import os
import shutil
import stat
from pathlib import Path

import pytest
from sdrbox.config import ConfigError, load
from sdrbox.editor import EditError, StationsFile

from sdrbox import cli, goodcopy, web

pytestmark = pytest.mark.integrity


@pytest.fixture
def box(example_config_path, tmp_path, monkeypatch):
    """`box()` is `sdrbox serve`: its exit code, what it said and the app it made."""
    import uvicorn

    path, backups = tmp_path / "stations.yaml", tmp_path / "backups"
    shutil.copy(example_config_path, path)
    backups.mkdir()
    monkeypatch.setenv("SDRBOX_STATIONS", str(path))
    ran, make = [], web.create_app
    monkeypatch.setattr(uvicorn, "run", lambda app, **_: ran.append(app))
    monkeypatch.setattr(web, "create_app", lambda m, **kw: (make(m, **kw), m, kw))

    def serve(*more):
        out = io.StringIO()
        ran.clear()
        code = cli.main(
            ["--config", str(path), "--simulate", "demo", "serve", "--no-autostart",
             "--backup-dir", str(backups), "--data-dir", str(tmp_path / "data"),
             "--db", str(tmp_path / "m.db"), *more], out=out,
        )  # fmt: skip
        return code, out.getvalue(), ran[0] if ran else None

    serve.path, serve.good = path, backups / "stations.yaml.good"
    return serve


def told(manager):
    found = [r for check in manager.health_checks for r in check() if r.check == "stations file"]
    return found[0] if found else None


@pytest.mark.parametrize(
    "broken",
    [b"\0" * 4096, b"", b"devices: {a: [", b"\xff\xfe\x00", b"devices: 5\n", b"[" * 5000],
    ids=["zeros", "empty", "cut", "not text", "nonsense", "deep"],
)
def test_a_damaged_file_does_not_silence_the_box(box, broken):
    code, _said, (_app, manager, _) = box()
    assert not code and told(manager) is None
    text = box.path.read_text()
    stations = set(manager.config.stations)
    box.path.write_bytes(broken)
    code, said, (_app, manager, kw) = box("--allow-edit")
    assert not code and "runs with the last file that worked" in said
    assert set(manager.config.stations) == stations
    assert told(manager).status == "FAIL" and str(box.path) in told(manager).detail
    assert kw["stations_file"] is None  # no edit into a file that nobody can read
    assert os.environ["SDRBOX_STATIONS"] == str(box.good)
    assert load(box.good).stations  # the jobs can read it
    assert box.path.read_bytes() == broken  # whoever repairs it finds it as it was
    box.path.write_text(text)
    assert told(manager).status == "WARN" and "restart" in told(manager).detail


@pytest.mark.parametrize("end", [b"\n", b"\r\n"], ids=["linux", "windows"])
def test_a_file_that_was_cut_off_but_loads_is_damaged(box, end):
    whole = end.join(box.path.read_bytes().splitlines()) + end
    box.path.write_bytes(whole)
    box()
    assert goodcopy.damage(box.path, box.good.parent) is None
    lines = whole.split(end)
    cut = end.join(lines[:-3]) + end + lines[-3][:7]
    box.path.write_bytes(cut)
    assert goodcopy.damage(box.path, box.good.parent) == "its end is missing"
    # A person who deletes the last lines leaves whole lines.
    box.path.write_bytes(end.join(lines[:-3]) + end)
    assert goodcopy.damage(box.path, box.good.parent) is None
    box.path.write_bytes(end.join(lines[:-3]))
    assert goodcopy.damage(box.path, box.good.parent) is None
    box.path.write_bytes(whole.rstrip(b"\r\n"))
    assert goodcopy.damage(box.path, box.good.parent) is None


def test_a_file_without_radios_is_respected(box):
    box()
    kept = box.good.read_bytes()
    box.path.write_text("devices: {}\nstations: {}\n")
    code, said, (_app, manager, _) = box()
    assert not code and "no radios and no stations" in said
    assert not manager.config.stations and told(manager) is None
    assert box.good.read_bytes() == kept


def test_transmitting_is_off_on_a_copy(box, tmp_path):
    token = tmp_path / "token"
    token.write_text("a-token-that-is-long-enough-for-a-test\n")
    os.chmod(token, 0o600)
    box("--allow-tx", "--token-file", str(token))
    box.path.write_text("devices: [")
    parsed = []
    real = cli.extensions.build

    def build(args, conf, manager):
        parsed.append((args.allow_tx, args.allow_edit))
        return real(args, conf, manager)

    with pytest.MonkeyPatch.context() as m:
        m.setattr(cli.extensions, "build", build)
        box("--allow-tx", "--allow-edit", "--token-file", str(token))
    assert parsed == [(False, False)]


def test_the_copy_of_another_file_is_never_used(box, tmp_path):
    box()
    other = tmp_path / "other" / "stations.yaml"
    other.parent.mkdir()
    other.write_text("devices: [")
    assert goodcopy.GoodCopy(other, box.good.parent, "x").load() is None
    assert goodcopy.GoodCopy(box.path, box.good.parent, "x").load() is not None


def test_a_file_that_is_not_there_is_an_error_as_before(box):
    box()
    box.path.unlink()
    code, said, app = box()
    assert code == 2 and "not found" in said and app is None


def test_an_edit_updates_the_copy(box):
    sf = StationsFile(box.path, box.good.parent)
    sf.set_location(46.2, 6.14)
    assert goodcopy.text_of(box.path, box.good.parent) == box.path.read_text()
    if os.name != "nt":
        assert stat.S_IMODE(box.good.stat().st_mode) == 0o600


def test_a_folder_that_is_full_or_read_only_changes_nothing(box, monkeypatch):
    def full(*_a, **_k):
        raise OSError(28, "No space left on device")

    sf = StationsFile(box.path, box.good.parent)
    before = box.path.read_bytes()
    with monkeypatch.context() as m:
        m.setattr(goodcopy.os, "fsync", full)
        goodcopy.keep(box.path, box.good.parent, "x: 1\n")
    assert not box.good.exists()
    monkeypatch.setattr(shutil, "copy2", full)
    with pytest.raises(EditError, match="No space left"):
        sf.set_location(46.2, 6.14)
    assert box.path.read_bytes() == before


def test_editing_a_damaged_file_is_refused_with_a_reason(tmp_path):
    path = Path(tmp_path / "stations.yaml")
    sf = StationsFile(path)
    path.write_text("devices: [")
    with pytest.raises(EditError, match="not valid YAML"):
        sf.raw()
    path.write_bytes(b"\xff\xfe")
    with pytest.raises(EditError, match="cannot read"):
        sf.raw()
    with pytest.raises(ConfigError, match="not UTF-8"):
        load(path)
