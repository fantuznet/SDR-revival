"""Decoders built from source: which of them this release would build again."""

from __future__ import annotations

import io
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from sdrbox import cli, system
from sdrbox import components as comp
from sdrbox import decoderpins as dp

ROOT = Path(__file__).resolve().parents[2]
linux_only = pytest.mark.skipif(os.name == "nt", reason="a stand-in program and bash")
READSB, AIS = dp.pin("readsb"), dp.pin("AIS-catcher")


@pytest.fixture
def local(tmp_path):
    """A stand-in /usr/local: `local(name, says="", stamp=None)` installs a program."""

    def add(name, says="", stamp=None):
        prog = tmp_path / "bin" / name
        prog.parent.mkdir(exist_ok=True)
        prog.write_text(f"#!/bin/sh\necho '{says}'\n", encoding="utf-8")
        prog.chmod(0o755)
        if stamp is not None:
            f = tmp_path / "share/sdr-box" / dp.pin(name).stamp
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(stamp + "\n", encoding="utf-8")
        return tmp_path

    add.root = tmp_path
    return add


def test_the_table_names_every_program_built_from_source():
    assert {p.program for p in dp.load()} == {
        "readsb",
        "airspy_adsb",
        "bladeRF_adsb",
        "AIS-catcher",
        "acarsdec",
        "libacars",
        "SoapyAirspyHF",
        "SoapySDRPlay3",
    }
    ids = {c.id for c in comp.load()}
    for p in dp.load():
        assert p.component in ids
        assert re.fullmatch(r"[0-9a-f]{40}", p.commit) or p.program == "airspy_adsb", p


def test_nothing_installed_is_not_an_update(tmp_path):
    assert dp.outdated(prefix=tmp_path) == []


@linux_only
def test_a_stamp_of_this_release_is_current(local):
    local("AIS-catcher", stamp=AIS.commit)
    local("acarsdec", stamp=f"{dp.pin('acarsdec').commit}-{dp.pin('libacars').commit}")
    local("airspy_adsb", stamp=dp.pin("airspy_adsb").values[1])
    local("readsb", stamp=READSB.commit)
    assert dp.outdated(prefix=local.root) == []


@linux_only
def test_another_stamp_is_an_update(local):
    local("AIS-catcher", stamp="b" * 40)
    local("acarsdec", stamp=f"{dp.pin('acarsdec').commit}-{'c' * 40}")  # only libacars moved
    got = dp.outdated(prefix=local.root)
    assert [(u.program, u.component) for u in got] == [
        ("AIS-catcher", "ais-acars"),
        ("acarsdec", "ais-acars"),
    ]
    assert got[0].installed == "bbbbbbb" and got[0].pinned == AIS.version
    assert dp.outdated("adsb", prefix=local.root) == []


@linux_only
@pytest.mark.parametrize(
    "says, outdated",
    [
        ("readsb version: 3.16.9 wiedehopf git: abc", "3.16.9"),
        (f"readsb version: {READSB.version.lstrip('v')} wiedehopf git: abc", ""),
        ("readsb version: 99.1 wiedehopf git: abc", ""),  # built by hand, newer: left alone
        ("no such option", "unknown version"),
    ],
)
def test_readsb_without_a_stamp_is_asked(local, says, outdated):
    local("readsb", says)
    got = dp.outdated(prefix=local.root)
    assert [u.installed for u in got] == ([outdated] if outdated else [])


@linux_only
def test_a_program_from_before_the_stamps_is_built_again(local):
    local("bladeRF_adsb")
    assert [u.installed for u in dp.outdated(prefix=local.root)] == ["unknown version"]


def test_a_driver_module_is_known_by_its_stamp_alone(tmp_path):
    """It is a library for SoapySDR: there is no program in bin."""
    hf = dp.pin("SoapyAirspyHF")
    stamp = tmp_path / "share/sdr-box" / hf.stamp
    stamp.parent.mkdir(parents=True)
    stamp.write_text(hf.commit + "\n", encoding="utf-8")
    assert dp.outdated(prefix=tmp_path) == []
    stamp.write_text("b" * 40 + "\n", encoding="utf-8")
    assert [u.program for u in dp.outdated("airspy-hf", prefix=tmp_path)] == ["SoapyAirspyHF"]


@linux_only
def test_the_module_runs_without_the_package(local):
    """scripts/components.sh calls it before sdrbox is installed."""
    local("AIS-catcher", stamp="b" * 40)
    run = subprocess.run(
        [sys.executable, "-I", dp.__file__, "ais-acars"],
        env={**os.environ, "SDRBOX_LOCAL_PREFIX": str(local.root)},
        capture_output=True,
        text=True,
        check=True,
    )
    assert run.stdout == f"AIS-catcher bbbbbbb -> {AIS.version}\n"


# --- `sdrbox extras` and the Host panel --------------------------------------


@linux_only
def test_extras_names_the_update(local, monkeypatch):
    local("AIS-catcher", stamp="b" * 40)
    monkeypatch.setenv("SDRBOX_LOCAL_PREFIX", str(local.root))
    monkeypatch.setattr(comp, "_have", lambda prog, which: True)
    out = io.StringIO()
    assert cli.main(["extras", "--platform", "pc"], out=out) == 0
    text = out.getvalue()
    assert re.search(r"^  ais-acars +update ", text, re.M)
    assert f"AIS-catcher bbbbbbb -> {AIS.version}" in text
    assert "sudo sdrbox extras install ais-acars" in text
    row = next(r for r in comp.rows("pc") if r["id"] == "ais-acars")
    assert row["state"] == "installed" and len(row["updates"]) == 1


def test_host_report_lists_updates(monkeypatch):
    update = dp.Update("readsb", "adsb", "3.16.9", "v3.16.22")
    monkeypatch.setattr(dp, "outdated", lambda *a, **k: [update])
    assert system.decoder_updates(True) == []  # simulated radios: this PC does not matter
    assert system.decoder_updates(False) == [
        {
            "program": "readsb",
            "installed": "3.16.9",
            "pinned": "v3.16.22",
            "command": "sudo sdrbox extras install adsb",
        }
    ]


# --- the installer ------------------------------------------------------------


@pytest.mark.checkout
@linux_only
@pytest.mark.parametrize(
    "platform, flags, rebuilt",
    [
        ("pc", [], True),
        ("live", [], True),
        ("pc", ["--no-rebuild"], False),
        ("pi", [], False),  # takes too long there to happen unasked
        ("pi", ["--rebuild"], True),
    ],
)
def test_an_update_rebuilds_what_is_outdated(local, platform, flags, rebuilt):
    local("AIS-catcher", stamp="b" * 40)
    local("acarsdec", stamp=f"{dp.pin('acarsdec').commit}-{dp.pin('libacars').commit}")
    table = local.root / "table"
    table.write_text(
        "ais-acars | base | base | base | base | AIS-catcher,acarsdec"
        " | scripts/10-ais-acars.sh | Ships\n",
        encoding="utf-8",
    )
    run = subprocess.run(
        [
            "bash",
            str(ROOT / "scripts/components.sh"),
            "install-defaults",
            "--dry-run",
            *flags,
            platform,
        ],
        env={
            **os.environ,
            "SDRBOX_COMPONENTS": str(table),
            "SDRBOX_LOCAL_PREFIX": str(local.root),
            "PATH": f"{local.root / 'bin'}:{os.environ['PATH']}",
        },
        capture_output=True,
        text=True,
        check=True,
    )
    assert ("+ bash" in run.stdout and "10-ais-acars.sh" in run.stdout) == rebuilt, run.stdout
    assert f"AIS-catcher bbbbbbb -> {AIS.version}" in run.stdout
    if not rebuilt:
        assert "sudo sdrbox extras install ais-acars" in run.stdout


@pytest.mark.checkout
@linux_only
@pytest.mark.parametrize("script", ["06-adsb.sh", "10-ais-acars.sh"])
def test_the_build_scripts_use_the_same_table(script):
    text = (ROOT / "scripts" / script).read_text(encoding="utf-8")
    assert not re.search(
        r"\b[0-9a-f]{40}\b", text.replace("7f07ea95311cceb7eb37cbaf965b65faae5551bd", "")
    )
    run = subprocess.run(
        ["bash", str(ROOT / "scripts" / script), "--dry-run"],
        capture_output=True,
        text=True,
        check=True,
    )
    for p in dp.load():
        if p.component == ("adsb" if script == "06-adsb.sh" else "ais-acars"):
            assert p.program == "airspy_adsb" or p.commit in run.stdout, p.program
