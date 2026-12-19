"""RF map reuse must notice CLI and offline imports without reading their contents."""

import os
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from sdrbox import rfmap_inputs as inputs


def stamp(store=None, *, terrain=False):
    result = inputs.input_stamp(store, terrain=terrain)
    assert isinstance(result, tuple)
    hash(result)
    return result


@pytest.mark.parametrize(
    "name",
    [
        "transmitters.json",
        "opencellid.json",
        "wifi.json",
        "overpass.json",
        "measurements.json",
        "repeaters.json",
        "hearham.json",
        "areas/hill.json",
        "areas/hill.meta.json",
    ],
)
def test_older_input_replaced_and_removed(tmp_path, name):
    path = tmp_path / name
    path.parent.mkdir(exist_ok=True)
    # The newest timestamp in the store never changes.
    (tmp_path / "newest.json").write_text("[]")
    empty = stamp(tmp_path)
    path.write_text("[1]")
    os.utime(path, (100, 100))
    first = stamp(tmp_path)
    assert first != empty
    assert first == stamp(str(tmp_path))
    part = path.with_suffix(".part")
    part.write_text("[2]")
    os.utime(part, (100, 100))
    assert first == stamp(tmp_path)
    part.replace(path)
    replaced = stamp(tmp_path)
    assert replaced != first  # even the file size and mtime are identical
    path.write_text("[2, 3]")
    updated = stamp(tmp_path)
    assert updated != replaced
    path.unlink()
    assert stamp(tmp_path) != updated


@pytest.mark.parametrize("separate_interpreter", [False, True])
def test_relative_paths_use_helper_cwd(tmp_path, monkeypatch, separate_interpreter):
    if separate_interpreter:
        monkeypatch.setitem(sys.modules, "sdrdsp.context.store", None)
    else:
        monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(tmp_path))
    monkeypatch.setenv("SDRDSP_CONTEXT", "context")
    folder = tmp_path / "context" / "rfmap"
    initial = stamp()
    explicit = stamp("other")
    assert not folder.exists()
    folder.mkdir(parents=True)
    (folder / "hearham.json").write_text("[]")
    assert stamp() == stamp(folder) != initial
    assert stamp("other") == stamp(tmp_path / "other") == explicit


def test_default_paths_without_local_dsp(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "sdrdsp.context.store", None)
    monkeypatch.delenv("SDRDSP_CONTEXT", raising=False)
    monkeypatch.delenv("SDRDSP_DEM", raising=False)
    monkeypatch.setattr(os, "access", lambda *args: False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    cache = tmp_path / ".cache" / "sdrdsp"
    initial = stamp(terrain=True)
    assert initial == stamp(cache / "context" / "rfmap", terrain=True)
    (cache / "dem").mkdir(parents=True)
    (cache / "dem" / "N46E007.hgt").touch()
    assert stamp(terrain=True) != initial


@pytest.mark.parametrize("name", ["N46E007.hgt", "tile.tif", "dashboard-glo30/tile.tif"])
def test_only_terrain_views_track_tiles(tmp_path, monkeypatch, name):
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(tmp_path))
    monkeypatch.setenv("SDRDSP_DEM", "tiles")
    store = tmp_path / "rfmap"
    tile = tmp_path / "tiles" / name
    tile.parent.mkdir(parents=True)
    plain = stamp(store)
    initial = stamp(store, terrain=True)
    tile.touch()
    added = stamp(store, terrain=True)
    assert added != initial
    tile.write_bytes(b"updated")
    changed = stamp(store, terrain=True)
    assert changed != added
    assert stamp(store) == plain
    tile.unlink()
    assert stamp(store, terrain=True) != changed


def test_shared_scan_budget_counts_ignored_entries_and_does_not_recurse(tmp_path, monkeypatch):
    store = tmp_path / "rf"
    area = store / "areas"
    area.mkdir(parents=True)
    (area / "hill.json").touch()
    ignored = store / "backups"
    ignored.mkdir()
    (ignored / "other.json").touch()
    dem = tmp_path / "dem"
    dem.mkdir()
    (dem / ".incoming").touch()
    monkeypatch.setenv("SDRDSP_DEM", str(dem))
    monkeypatch.setattr(inputs, "MAX_SCAN_ENTRIES", 4)
    stamp(store, terrain=True)
    (dem / ".lock").touch()
    assert inputs.input_stamp(store, terrain=True) is None
    stamp(store)
    with monkeypatch.context() as patch:
        patch.setattr(inputs, "MAX_NAME_CHARS", len("hill.json") - 1)
        assert inputs.input_stamp(store, terrain=False) is None
    monkeypatch.setattr(inputs, "MAX_PATH_PARTS", len(store.parts))
    assert inputs.input_stamp(store, terrain=False) is None


@pytest.mark.parametrize("portable", [False, True])
def test_failed_scan_bypasses_cache_and_closes_iterator(tmp_path, monkeypatch, portable):
    if portable:
        monkeypatch.setattr(inputs.fileio, "dirfd_available", lambda: False)
    (tmp_path / "measurements.json").touch()
    expected = stamp(tmp_path)
    scandir = os.scandir
    closed = []

    @contextmanager
    def broken_scan(folder):
        with scandir(folder) as entries:

            def interrupted():
                yield next(entries)
                raise PermissionError

            try:
                yield interrupted()
            finally:
                closed.append(True)

    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", broken_scan)
        assert inputs.input_stamp(tmp_path, terrain=False) is None
    assert closed == [True]
    assert stamp(tmp_path) == expected


def test_directory_changed_mid_scan_bypasses_cache(tmp_path, monkeypatch):
    scandir = os.scandir

    @contextmanager
    def changing_scan(folder):
        with scandir(folder) as entries:
            yield entries
        (tmp_path / "repeaters.json").touch()
        os.utime(tmp_path, (100, 100))  # deterministic even on coarse clocks

    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", changing_scan)
        assert inputs.input_stamp(tmp_path, terrain=False) is None
    stamp(tmp_path)


def test_unexpected_input_types_disable_reuse(tmp_path):
    store = tmp_path / "rf"
    store.mkdir()
    (store / "wifi.json").mkdir()
    assert inputs.input_stamp(store, terrain=False) is None
    (store / "wifi.json").rmdir()
    try:
        (store / "areas").symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("cannot create symlinks")
    assert inputs.input_stamp(store, terrain=False) is None
