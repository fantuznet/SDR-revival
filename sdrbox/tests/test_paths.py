"""Every file of sdrbox stays in its data folder on Windows.

Found on a real PC: the message database was in C:\\var\\lib\\sdrbox, which the
uninstaller does not know, and stations could not be edited because nothing
had made the folder for the backups.
"""

import re
from pathlib import Path

import pytest

import sdrbox
from sdrbox import paths, remotes

HERE = Path(sdrbox.__file__).parent
SDRDSP = Path(__file__).resolve().parents[2] / "sdrdsp"
FIXED = re.compile(r"""Path\(\s*["']/(?:var|srv|etc/(?:sdr|sdrbox|sdrdsp))\b""")
# Not in the Windows download, or only read on Linux.
LINUX_ONLY = {
    "archive_bridge.py",
    "backup.py",
    "components.py",
    "openwebrx.py",
    "paths.py",  # where the older databases were
    "profile.py",
    "wear.py",  # /var/log/journal
    "perf.py",  # sdrdsp's VOLK measurements
    "volk.py",
    "boxdirs.py",  # ownership after sudo
    "boxconf.py",  # native() where it is read
}


def test_no_fixed_linux_folder_reaches_windows():
    files = [*HERE.glob("*.py"), *SDRDSP.rglob("*.py")]
    assert len(files) > 150
    wrong = [
        f"{f.name}: {line.strip()}"
        for f in files
        if f.name not in LINUX_ONLY
        for line in f.read_text(encoding="utf-8").splitlines()
        if FIXED.search(line)
    ]
    assert not wrong, "use paths.native() (sdrbox) or boxpaths.native() (sdrdsp)"


@pytest.fixture
def pc(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "WINDOWS", True)
    monkeypatch.setenv("SDRBOX_ROOT", str(tmp_path / "data"))
    return tmp_path


def test_a_path_in_a_settings_file_moves_with_the_folder(pc, monkeypatch):
    """The key of a paired box stood there with its drive letter: `fleet join` on a USB
    stick, and the next computer calls the stick E: instead of D:."""
    key = paths.native("/etc/sdrbox/fleet/attic.key")
    written = paths.portable(key)
    assert written == "/etc/sdrbox/fleet/attic.key"
    monkeypatch.setenv("SDRBOX_ROOT", str(pc / "elsewhere"))
    moved = pc / "elsewhere" / "etc" / "sdrbox" / "fleet" / "attic.key"
    assert paths.native(written) == moved
    found = remotes.parse({"attic": {"host": "attic-pi.local", "key_file": written}})[0]
    assert found.key_file == str(moved)
    assert paths.portable(pc / "own.key") == str(pc / "own.key")  # outside of it


def test_the_start_makes_the_folders(pc):
    backups = paths.native("/var/lib/sdrbox/backups")
    paths.prepare(backups, paths.native("/srv/sdr"), old=pc / "none")
    assert backups == pc / "data" / "var" / "lib" / "sdrbox" / "backups" and backups.is_dir()
    assert (pc / "data" / "srv" / "sdr").is_dir()


def test_databases_of_an_older_version_move_in_once(pc):
    old = pc / "var" / "lib" / "sdrbox"
    old.mkdir(parents=True)
    (old / "messages.db").write_text("old")
    (old / "messages.db-wal").write_text("log")
    paths.prepare(old=old)
    new = paths.native("/var/lib/sdrbox")
    assert (new / "messages.db").read_text() == "old"
    assert (new / "messages.db-wal").read_text() == "log"
    assert not (pc / "var").exists()
    # another copy never replaces what is in use, and stays where it is
    old.mkdir(parents=True)
    (old / "messages.db").write_text("other")
    paths.prepare(old=old)
    assert (new / "messages.db").read_text() == "old" and (old / "messages.db").exists()


def test_a_folder_with_other_files_stays(pc):
    old = pc / "var" / "lib" / "sdrbox"
    old.mkdir(parents=True)
    (old / "reception.db").write_text("r")
    (pc / "var" / "mine.txt").write_text("mine")
    paths.prepare(old=old)
    assert (paths.native("/var/lib/sdrbox") / "reception.db").exists()
    assert (pc / "var" / "mine.txt").exists() and not (pc / "var" / "lib").exists()


def test_linux_folders_belong_to_the_package(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "WINDOWS", False)
    paths.prepare(tmp_path / "backups", old=tmp_path / "old")
    assert not (tmp_path / "backups").exists()


def test_a_linux_path_in_the_stations_file_is_in_the_folder_too(pc):
    """The example that comes with sdrbox names /var/lib/sdrbox/tle."""
    from sdrbox import config, scheduler, store

    state = pc / "data" / "var" / "lib" / "sdrbox"
    example = Path(__file__).resolve().parents[1] / "examples" / "stations.yaml"
    assert scheduler.element_source(config.load(example)).cache_dir == state / "tle"
    named = config.parse(
        {
            "store": {"path": "/var/lib/sdrbox/other.db"},
            "satellites": {"tle_file": "/etc/sdrbox/weather.tle"},
        }
    )
    assert store.default_path(named) == state / "other.db"
    source = scheduler.element_source(named)
    assert Path(source.file) == pc / "data" / "etc" / "sdrbox" / "weather.tle"
