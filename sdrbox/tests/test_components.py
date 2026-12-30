"""The shared component table (components.txt), `sdrbox extras`, and the
promise behind it: every platform installs from the same list, and every
radio's menu says what is missing instead of failing."""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from sdrbox import capabilities as caps
from sdrbox import cli
from sdrbox import components as comp

ROOT = Path(__file__).resolve().parents[2]
linux_only = pytest.mark.skipif(os.name == "nt", reason="runs scripts/lib.sh in bash")


def fake_which(present):
    return lambda prog: f"/usr/bin/{prog}" if prog in present else None


def test_table_parses_and_every_platform_has_a_level():
    table = comp.load()
    ids = [c.id for c in table]
    assert {"sdrdsp", "decoders", "adsb", "ais-acars", "kiosk"} <= set(ids)
    for c in table:
        assert set(c.levels) == set(comp.PLATFORMS)
        assert c.proves and c.label


@pytest.mark.parametrize(
    "line, err",
    [
        ("x | base | base | base | no | a | apt:a", "columns"),
        ("x | yes | base | base | no | a | apt:a | l", "level"),
        ("x | base | base | base | no |  | apt:a | l", "empty"),
    ],
)
def test_table_rejects_bad_lines(line, err):
    with pytest.raises(ValueError, match=err):
        comp.parse(line)


def test_duplicate_ids_are_refused():
    line = "x | base | base | base | no | a | apt:a | l\n"
    with pytest.raises(ValueError, match="duplicate"):
        comp.parse(line * 2)


def test_state_first_program_decides():
    c = comp.by_id("ais-acars")
    assert comp.state(c, fake_which({"AIS-catcher", "acarsdec"})) == ("installed", [])
    assert comp.state(c, fake_which({"AIS-catcher"})) == ("partial", ["acarsdec"])
    assert comp.state(c, fake_which({"acarsdec"}))[0] == "missing"


@linux_only
def test_a_soapy_module_proves_a_driver(monkeypatch, tmp_path):
    """The distribution and our own build put the module in different folders."""
    c = comp.by_id("airspy-hf")
    assert c.proves[0] == "soapy:airspyhf"
    monkeypatch.setattr(comp, "LIB_DIRS", (tmp_path / "usr/lib", tmp_path / "usr/local/lib"))
    monkeypatch.setattr(comp.shutil, "which", lambda prog: f"/usr/bin/{prog}")
    assert comp.state(c, comp.shutil.which)[0] == "missing"
    for folder in ("usr/lib/x86_64-linux-gnu", "usr/local/lib"):
        module = tmp_path / folder / "SoapySDR/modules0.8/libairspyhfSupport.so"
        module.parent.mkdir(parents=True)
        module.touch()
        assert comp.state(c, comp.shutil.which) == ("installed", [])
        module.unlink()


@pytest.mark.usefixtures("as_linux")
def test_problems_list_only_missing_defaults():
    everything = {p for c in comp.load() for p in c.proves}
    assert comp.problems("pi", fake_which(everything)) == []
    bad = comp.problems("pi", fake_which(everything - {"readsb", "satdump", "wsjtx"}))
    # adsb is a Pi default; more-decoders is optional on the Pi.
    assert [b.split(":")[0] for b in bad] == ["adsb"]
    assert comp.problems("pi", fake_which(everything - {"readsb"}), skip=("adsb",)) == []


def test_windows_is_its_own_platform(monkeypatch):
    monkeypatch.delenv("SDRBOX_PLATFORM", raising=False)
    monkeypatch.setattr(comp, "_windows", lambda: True)
    assert comp.detect_platform() == "win"
    rc, text = run_cli("extras", "install", "adsb")
    assert rc == 1 and "nothing is added after the installation" in text


@pytest.mark.checkout
def test_windows_zip_carries_its_base_components():
    """The win column matches what packaging/windows builds."""
    base = {c.id for c in comp.load() if c.level("win") == "base"}
    assert base == {"sdrdsp", "decoders", "adsb", "ais-acars", "airspy-hf"}
    pins = json.loads((ROOT / "packaging/windows/decoders.json").read_text(encoding="utf-8"))
    exes = {d["exe"].removesuffix(".exe") for d in pins["decoders"]}
    for cid in base - {"sdrdsp", "airspy-hf"}:
        assert comp.WINDOWS_PROVES.get(cid, comp.by_id(cid).proves)[0] in {*exes, "sdrdsp"}, cid


def test_windows_aircraft_come_with_sdrdsp(monkeypatch):
    aircraft = comp.by_id("adsb")
    monkeypatch.setattr(comp, "_windows", lambda: True)
    assert comp.state(aircraft, fake_which({"sdrdsp"})) == ("installed", [])
    assert comp.state(aircraft, fake_which({"readsb"})) == ("missing", ["sdrdsp"])
    monkeypatch.setattr(comp, "_windows", lambda: False)
    assert comp.state(aircraft, fake_which({"sdrdsp"}))[0] == "missing"


def test_platform_detection(monkeypatch, tmp_path):
    if os.name == "nt":
        pytest.skip("Windows is always the win platform")
    monkeypatch.setenv("SDRBOX_PLATFORM", "live")
    assert comp.detect_platform() == "live"
    monkeypatch.delenv("SDRBOX_PLATFORM")
    marker = tmp_path / "platform"
    marker.write_text("pi\n", encoding="utf-8")
    monkeypatch.setattr(comp, "PLATFORM_FILE", marker)
    assert comp.detect_platform() == "pi"
    marker.write_text("nonsense", encoding="utf-8")
    monkeypatch.setenv("SDRBOX_BOARD", "pi4")
    assert comp.detect_platform() == "pi"
    monkeypatch.setenv("SDRBOX_BOARD", "pc")
    assert comp.detect_platform() == "pc"


def run_cli(*argv):
    out = io.StringIO()
    rc = cli.main(list(argv), out=out)
    return rc, out.getvalue()


def test_extras_list_and_check(monkeypatch):
    monkeypatch.setattr(comp, "_have", lambda prog, which: prog in {"readsb", "sdrdsp"})
    rc, text = run_cli("extras", "--platform", "pi")
    assert rc == 0 and "Platform: pi" in text and "adsb" in text
    rc, text = run_cli("extras", "list", "--json", "--platform", "live")
    assert rc == 0 and '"platform": "live"' in text
    rc, text = run_cli("extras", "check", "--platform", "pi")
    assert rc == 1 and "MISSING decoders" in text and "MISSING adsb" not in text
    rc, text = run_cli("extras", "check", "--platform", "pi", "--skip", "decoders,ais-acars")
    assert "MISSING decoders" not in text


def test_extras_install_refuses_unknown_and_dry_runs(monkeypatch):
    rc, text = run_cli("extras", "install", "warp-drive")
    assert rc == 2 and "unknown" in text
    calls = []
    monkeypatch.setattr(comp.subprocess, "call", lambda argv, cwd: calls.append(argv) or 0)
    monkeypatch.setattr(comp, "source_dir", lambda: ROOT)
    rc, text = run_cli("extras", "install", "--dry-run", "adsb")
    assert rc == 0 and calls[0][-3:] == ["install", "--dry-run", "adsb"]
    monkeypatch.setattr(comp, "source_dir", lambda: None)
    rc, text = run_cli("extras", "install", "adsb")
    assert rc == 1 and "git clone" in text


def test_every_menu_feature_names_a_real_component():
    ids = {c.id for c in comp.load()}
    for f in caps.FEATURES:
        if f.component():
            assert f.component() in ids, f.id
    decoders = {f.fields.get("decoder") for f in caps.FEATURES if f.run == "decoder"}
    assert all(f.needs for f in caps.FEATURES if f.run == "decoder"), decoders


def test_menu_says_what_to_install(client_factory):
    m = client_factory(demo=False)
    m_have = caps.installed_checker(m)
    assert callable(m_have)
    why = caps._why(
        next(f for f in caps.FEATURES if f.id == "ais"),
        "rtlsdr",
        caps.ranges("rtlsdr", {}),
        "",
        True,
        have=lambda c: c != "ais-acars",
    )
    assert why == "not installed on this box: sudo sdrbox extras install ais-acars"


def test_demo_mode_counts_everything_installed(client_factory):
    m = client_factory(demo=True)
    assert caps.installed_checker(m)("ais-acars") is True


@pytest.fixture
def client_factory(example_config_path):
    from sdrbox.commands import Settings
    from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
    from sdrbox.manager import Manager

    from sdrbox import config as cfg

    made = []

    def make(demo):
        m = Manager(
            cfg.load(example_config_path), SimulatedBackend(DEMO_DEVICES), Settings(demo=demo)
        )
        made.append(m)
        return m

    yield make
    for m in made:
        m.shutdown()


# --- the platforms really follow the table (needs the repository) ----------


@pytest.mark.checkout
def test_install_column_points_at_real_things():
    for c in comp.load():
        inst = c.install
        if inst.startswith("apt:@"):
            assert (ROOT / "config/packages" / f"{inst[5:]}.list").is_file(), c.id
        elif inst.startswith("apt:"):
            assert all(re.fullmatch(r"[a-z0-9.+-]+", p) for p in inst[4:].split(",")), c.id
        else:
            assert (ROOT / inst.split()[0]).is_file(), c.id


@pytest.mark.checkout
@pytest.mark.parametrize(
    "script, platform",
    [
        ("scripts/01-install.sh", "$PLATFORM"),
        ("image/live/chroot-setup.sh", "live"),
        ("image/pi/chroot-setup.sh", "pi"),
    ],
)
def test_every_platform_installs_from_the_table(script, platform):
    text = (ROOT / script).read_text(encoding="utf-8")
    assert re.search(rf'components\.sh"? install-defaults .*"?{re.escape(platform)}"?', text), (
        script
    )


@pytest.mark.checkout
@pytest.mark.parametrize("script", ["image/live/chroot-setup.sh", "image/pi/chroot-setup.sh"])
def test_images_fail_when_a_default_is_missing(script):
    text = (ROOT / script).read_text(encoding="utf-8")
    assert "sdrbox extras check --platform" in text


@pytest.mark.checkout
def test_shell_and_python_read_the_same_table():
    """scripts/components.sh lists the same ids and levels as components.py."""
    for platform in comp.PLATFORMS:
        out = subprocess.run(
            ["bash", str(ROOT / "scripts/components.sh"), "list", platform],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        shell = [line.split()[:2] for line in out.splitlines()]
        py = [[c.id, c.level(platform)] for c in comp.load()]
        assert shell == py, platform


@pytest.mark.checkout
def test_install_defaults_dry_run_skips_and_lists():
    out = subprocess.run(
        [
            "bash",
            str(ROOT / "scripts/components.sh"),
            "install-defaults",
            "--dry-run",
            "--skip",
            "kiosk,adsb",
            "pi",
        ],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    assert "kiosk: skipped" in out and "adsb: skipped" in out
    assert "openwebrx" not in out  # not a Pi component


def test_try_it_entries_free_the_radio_and_respect_its_range(example_config_path):
    from fastapi.testclient import TestClient
    from sdrbox.commands import Settings
    from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
    from sdrbox.leases import LeaseManager
    from sdrbox.manager import Manager
    from sdrbox.supervisor import Supervisor
    from sdrbox.web import create_app

    from sdrbox import config as cfg

    m = Manager(
        cfg.load(example_config_path),
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    app = create_app(m, health_interval=3600, extensions=[caps.FeaturesExtension(m)])
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:
        menu = caps.menu(m)
        dev = next(n for n, e in menu.items() if e["driver"] == "hackrf")
        r = c.post(f"/api/devices/{dev}/features/try-dab/start")
        assert r.status_code == 200 and "stopped" in r.json()
        blade = [n for n, e in menu.items() if e["driver"] == "bladerf"]
        for b in blade:
            item = next(x for x in menu[b]["features"] if x["id"] == "try-ft8")
            if not item["ok"]:
                r = c.post(f"/api/devices/{b}/features/try-ft8/start")
                assert r.status_code == 409 and "outside" in r.json()["detail"]
        assert c.post("/api/devices/nope/features/try-dab/start").status_code == 404
    m.shutdown()


@pytest.mark.checkout
def test_platforms_page_is_up_to_date():
    import importlib.util

    spec = importlib.util.spec_from_file_location("mpm", ROOT / "tools/make_platform_matrix.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    text = mod.DOC.read_text(encoding="utf-8")
    assert mod.render(text) == text, "run: python3 tools/make_platform_matrix.py"


def test_openwebrx_is_proven_by_its_container_not_by_docker(monkeypatch):
    """Docker alone is not OpenWebRX+: the container named openwebrx must exist."""
    c = comp.by_id("openwebrx")
    assert c.proves == ("docker:openwebrx",)
    assert c.install == "scripts/12-openwebrx.sh"
    monkeypatch.setattr(
        comp.shutil, "which", lambda p: "/usr/bin/docker" if p == "docker" else None
    )
    seen = []

    def docker_ps(argv, timeout, **kw):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, ids, "")

    monkeypatch.setattr(comp, "run_control", docker_ps)
    ids = ""
    assert comp.state(c, comp.shutil.which)[0] == "missing"
    ids = "3f2a9c\n"
    assert comp.state(c, comp.shutil.which)[0] == "installed"
    assert seen[-1] == ["/usr/bin/docker", "ps", "-aq", "--filter", "name=^openwebrx$"]


def test_docker_proof_is_false_without_docker_or_its_permission(monkeypatch):
    monkeypatch.setattr(comp.shutil, "which", lambda p: None)
    assert not comp._docker_container("openwebrx")
    monkeypatch.setattr(comp.shutil, "which", lambda p: "/usr/bin/docker")
    monkeypatch.setattr(
        comp,
        "run_control",
        lambda argv, timeout, **kw: subprocess.CompletedProcess(argv, 1, "", "permission denied"),
    )
    assert not comp._docker_container("openwebrx")

    def hangs(argv, timeout, **kw):
        raise subprocess.TimeoutExpired(argv, timeout)

    monkeypatch.setattr(comp, "run_control", hangs)
    assert not comp._docker_container("openwebrx")


@pytest.mark.checkout
def test_extras_install_openwebrx_runs_only_its_own_step():
    out = subprocess.run(
        ["bash", str(ROOT / "scripts/components.sh"), "install", "--dry-run", "openwebrx"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    assert "scripts/12-openwebrx.sh" in out and "01-install.sh" not in out
    plan = subprocess.run(
        ["bash", str(ROOT / "scripts/12-openwebrx.sh"), "--dry-run"],
        env={**os.environ, "SDRBOX_OWRX_COMPOSE": "/nonexistent"},  # not this box's own file
        capture_output=True,
        text=True,
        check=False,
    )
    assert plan.returncode == 0 and "docker compose -f" in plan.stdout
    assert "openwebrx/docker-compose.yml up -d" in plan.stdout


def openwebrx_apply(tmp_path, local=None, mode=0o644, bad=False):
    """Run lib.sh's openwebrx_apply with a stand-in docker; returns (done, docker calls)."""
    bin_dir, log, own = tmp_path / "bin", tmp_path / "calls", tmp_path / "openwebrx.yml"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(
        f"""#!/bin/bash
echo "$*" >> {log}
case "$*" in
  *"config -q"*) {"echo 'yaml: bad' >&2; exit 15" if bad else "exit 0"} ;;
  *"config --hash"*) echo "openwebrx newhash" ;;
  *"config --images"*) echo image ;;
  inspect*) echo old ;;
esac
"""
    )
    (bin_dir / "docker").chmod(0o755)
    if local is not None:
        own.write_text(local)
        own.chmod(mode)
    done = subprocess.run(
        ["bash", "-c", f"source {ROOT / 'scripts/lib.sh'}; openwebrx_apply main.yml"],
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "SDRBOX_OWRX_COMPOSE": str(own),
        },
        capture_output=True,
        text=True,
        timeout=20,
    )
    return done, log.read_text().splitlines() if log.exists() else []


@pytest.mark.checkout
@linux_only
def test_an_update_keeps_the_owners_openwebrx_settings(tmp_path):
    """/etc/sdrbox/openwebrx.yml (another image, say) survives an update (#258)."""
    done, calls = openwebrx_apply(tmp_path, "services: {}\n")
    assert done.returncode == 0, done.stderr
    both = f"compose -f main.yml -f {tmp_path / 'openwebrx.yml'} "
    compose = [c for c in calls if c.startswith("compose")]
    assert len(compose) == 4 and all(c.startswith(both) for c in compose)
    assert compose[-1].endswith("up -d --remove-orphans")
    assert "openwebrx.yml" in done.stdout


@pytest.mark.checkout
@linux_only
def test_an_update_without_owner_settings_uses_one_compose_file(tmp_path):
    done, calls = openwebrx_apply(tmp_path)
    assert done.returncode == 0, done.stderr
    assert "compose -f main.yml up -d --remove-orphans" in calls
    assert not any("openwebrx.yml" in c for c in calls)


@pytest.mark.checkout
@linux_only
def test_openwebrx_refuses_a_dangling_override_before_running_compose(tmp_path):
    (tmp_path / "openwebrx.yml").symlink_to(tmp_path / "missing.yml")
    done, calls = openwebrx_apply(tmp_path)
    assert done.returncode == 1 and "openwebrx.yml" in done.stdout + done.stderr
    assert not calls


@pytest.mark.checkout
@linux_only
@pytest.mark.parametrize("kw", [{"bad": True}, {"mode": 0o666}, {"mode": 0o664}])
def test_an_update_leaves_the_container_alone_when_the_owners_file_is_unusable(tmp_path, kw):
    done, calls = openwebrx_apply(tmp_path, "services: {}\n", **kw)
    assert done.returncode == 1 and "openwebrx.yml" in done.stdout + done.stderr
    assert not any(" up " in c for c in calls)
