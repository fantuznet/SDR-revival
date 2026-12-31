import os
import sys
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, settings
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor
from sdrbox.web import create_app

from sdrbox import accounts, cli, components, oscompat, regions
from sdrbox import config as cfg

# Property tests: fixed examples in pull requests (a red build is never luck),
# many random ones in the nightly workflow (HYPOTHESIS_PROFILE=nightly).
settings.register_profile(
    "ci",
    max_examples=100,
    derandomize=True,
    deadline=None,  # shared CI runners stall; speed is not what these test
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
    print_blob=True,
)
settings.register_profile(
    "nightly",
    parent=settings.get_profile("ci"),
    max_examples=int(os.environ.get("HYPOTHESIS_MAX_EXAMPLES", "3000")),
    derandomize=False,
)
settings.register_profile("dev", parent=settings.get_profile("ci"), max_examples=20)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))

# The position set from the dashboard (/var/lib/sdrbox/location.yaml) and the stations
# file that sdrdsp reads (/etc/sdrbox/stations.yaml) must not leak into tests run on a
# real box; tests that set one point these elsewhere.
os.environ["SDRBOX_LOCATION_FILE"] = "/nonexistent/sdrbox-tests/location.yaml"
os.environ["SDRBOX_STATIONS"] = "/nonexistent/sdrbox-tests/stations.yaml"
# Clock readings (clockref.py) kept by `sdrbox firmware status` and the dashboard:
# a throwaway file, never the box's /var/lib/sdrbox/clockref.json.
os.environ["SDRBOX_CLOCKREF_CACHE"] = os.path.join(
    tempfile.mkdtemp(prefix="sdrbox-tests-"), "clockref.json"
)

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "stations.yaml"


@pytest.fixture(autouse=True)
def _not_this_computers_box():
    """On a computer where SDR box is installed, no test sees its stations or login."""
    # Not the monkeypatch fixture: it would then be undone after `client` ends.
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(cfg, "DEFAULT_PATH", Path("/nonexistent/sdrbox-tests/stations.yaml"))
        mp.setattr(cli, "DEFAULT_TOKEN_FILE", Path("/nonexistent/sdrbox-tests/token"))
        there = Path("/nonexistent/sdrbox-tests")
        mp.setattr(accounts, "default_file", lambda: there / "accounts.json")
        mp.setattr(accounts, "TRANSMITTERS", there / "transmitters.json")
        # sdrdsp.site.saved() gives these overrides priority over both files.
        mp.delenv("SDRBOX_LAT", raising=False)
        mp.delenv("SDRBOX_LON", raising=False)
        # `sdrbox --config FILE` sets it for its jobs: not for the tests that follow.
        mp.setenv("SDRBOX_STATIONS", os.environ["SDRBOX_STATIONS"])
        yield


@pytest.fixture(autouse=True)
def places(monkeypatch):
    """Which country a position is in (regions.country_at): {(lat, lon): code}, for a test
    to fill. No test starts sdrdsp for it, and none sees what another one asked."""
    known: dict[tuple[float, float], str] = {}
    monkeypatch.setattr(regions, "_countries", {})
    monkeypatch.setattr(regions, "_ask", known.get)
    return known


@pytest.fixture
def example_config_path() -> Path:
    return EXAMPLE


@pytest.fixture
def client(example_config_path, tmp_path):
    m = Manager(
        cfg.load(example_config_path),
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    app = create_app(
        m, health_interval=3600, health_log=tmp_path / "health.log", openwebrx_url="http://box:8073"
    )
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:
        c.manager = m
        c.log = tmp_path / "health.log"
        yield c


@pytest.fixture
def as_linux(monkeypatch):
    """Station commands and components as on Linux: Windows starts sdrdsp for
    aircraft and puts a named pipe before some decoders."""
    monkeypatch.setattr(oscompat, "WINDOWS", False)
    monkeypatch.setattr(components, "_windows", lambda: False)


# -- Windows ---------------------------------------------------------------
# The Windows bundle (docs/windows.md) runs jobs, the dashboard, the store and
# sdrdsp. These tests cover Linux system integration that the bundle does not
# ship, or check Linux-only details (file modes, POSIX path strings in argv,
# /proc, sh scripts that trap signals). Everything else runs on Windows too.
WINDOWS_SKIP_MODULES = {
    "test_storage.py": "data disks: lsblk, mount, udisks",
    "test_profile.py": "box profiles write /etc of a Linux system",
    "test_wear.py": "SD-card wear offload: Linux block devices",
    "test_doctor.py": "sdrbox doctor reads /etc, /proc and systemd",
    "test_gpu_tune.py": "GPU installer and sdrbox tune: Linux only",
    "test_openwebrx.py": "OpenWebRX+ is not in the Windows bundle",
    "test_adsb.py": "readsb has no Windows build",
    "test_backup.py": "backup and restore keep Linux owners and modes",
    "test_integrity.py": "backup archives keep Linux owners and modes",
    "test_faults.py": "sh children that trap signals, /proc/self/fd",
    "test_record_iq.py": "record-iq.sh is a bash script; Windows records with sdrdsp",
    "test_tdoa_node.py": "fixtures write Windows paths into TOML strings",
}
WINDOWS_SKIP_TESTS = {
    # "bash" on a Windows runner is WSL (UTF-16 output, no Linux pipelines)
    "test_supervisor.py::test_program_missing_inside_a_shell_pipeline_is_not_restarted": "bash is WSL",
    # argv and paths compared as POSIX strings ("/srv/sdr/...")
    "test_commands.py::test_readsb": "POSIX path strings",
    "test_commands.py::test_readsb_on_a_bladerf_runs_the_adsb_fpga_into_readsb": "readsb",
    "test_commands.py::test_readsb_on_an_airspy_runs_airspy_adsb_into_readsb": "readsb",
    "test_commands.py::test_direwolf_pipe": "POSIX path strings",
    "test_commands.py::test_direwolf_on_an_airspy_goes_through_sdrdsp": "POSIX path strings",
    "test_commands.py::test_recorder_and_extra_args": "POSIX path strings",
    "test_commands.py::test_multimon_on_hackrf_and_bladerf_tunes_off_the_dc_spike": "fd:3 pipes",
    "test_commands.py::test_ais_catcher_on_a_bladerf_reads_an_sdrdsp_slice": "fd:3 pipes",
    "test_commands.py::test_acarsdec_native_and_through_sdrdsp": "fd:3 pipes",
    "test_sdrdsp_jobs.py::test_rx_rtl": "POSIX path strings",
    "test_sdrdsp_jobs.py::test_rx_wav_out_goes_to_data_dir": "POSIX path strings",
    "test_sdrdsp_jobs.py::test_file_source_replaces_device": "POSIX path strings",
    "test_sdrdsp_jobs.py::test_record": "POSIX path strings",
    "test_sdrdsp_jobs.py::test_multi": "POSIX path strings",
    "test_sdrdsp_jobs.py::test_hunt": "POSIX path strings",
    "test_sdrdsp_jobs.py::test_invent_live": "POSIX path strings",
    "test_spectrum.py::test_plan_for_radios_recordings_and_simulation": "POSIX path strings",
    "test_workbench.py::test_replay_plans": "POSIX path strings",
    "test_store.py::test_make_extension": "HOME vs USERPROFILE",
    "test_perf.py::test_save_load_list": "an unwritable /proc folder",
    # the Linux installer (bash scripts/components.sh); Windows refuses installs
    "test_components.py::test_shell_and_python_read_the_same_table": "bash installer",
    "test_components.py::test_extras_install_openwebrx_runs_only_its_own_step": "bash installer",
    # differential test against scripts/lib.sh run in bash
    "test_boxconf.py::test_values_match_lib_sh_exactly": "bash is WSL",
    "test_components.py::test_install_defaults_dry_run_skips_and_lists": "bash installer",
    "test_components.py::test_extras_install_refuses_unknown_and_dry_runs": "no installs",
    # file modes (0640, 0600) and Linux health sources
    "test_doctor.py::test_token_command_and_reading": "file modes",
    "test_gadgets_panel.py::test_panel_shows_bestiary_and_catches": "file modes",
    "test_manager_health.py::test_health": "file modes",
    "test_metrics.py::test_health_warns_once_per_new_problem": "/proc and USB counters",
    "test_metrics.py::test_health_disk_levels": "os.major (block devices)",
    "test_metrics.py::test_process_group_usage_reads_proc": "/proc",
}


def pytest_collection_modifyitems(config, items):
    if sys.platform != "win32":
        return
    for item in items:
        module = item.path.name
        key = f"{module}::{item.originalname}"
        reason = WINDOWS_SKIP_MODULES.get(module) or WINDOWS_SKIP_TESTS.get(key)
        if reason:
            item.add_marker(pytest.mark.skip(reason=f"not on Windows: {reason}"))
