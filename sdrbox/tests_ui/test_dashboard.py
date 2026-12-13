"""The dashboard in a real browser, against `sdrbox serve --simulate demo`.

Run: pip install -r ../.github/ui-requirements.txt && python -m playwright install chromium
     pytest -q tests_ui
SDRBOX_CHROMIUM=/path/to/chromium uses an installed browser instead.
"""

import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
import yaml

playwright = pytest.importorskip("playwright.sync_api")
expect = playwright.expect

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "stations.yaml"
TOKEN = "ui-test-token-123456"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("ui")
    stations = tmp / "stations.yaml"
    shutil.copy(EXAMPLE, stations)
    (tmp / "backups").mkdir()
    (tmp / "token").write_text(TOKEN + "\n")
    port = free_port()
    # The server's output goes to a file, not a pipe: nobody reads a pipe while
    # the tests run, and once its buffer is full the server blocks on its next
    # log line, so every request (and the live updates) stalls.
    log = tmp / "server.log"
    log_fh = log.open("w")
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "sdrbox.cli",
            "--config",
            str(stations),
            "--simulate",
            "demo",
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--allow-edit",
            "--backup-dir",
            str(tmp / "backups"),
            "--token-file",
            str(tmp / "token"),
            "--health-log",
            str(tmp / "health.log"),
            "--data-dir",
            str(tmp / "data"),
            "--db",
            str(tmp / "messages.db"),
        ],
        stdout=log_fh,
        stderr=subprocess.STDOUT,
        text=True,
        # The capture browser's waterfall: sdrdsp from this checkout, numpy only.
        env={
            **os.environ,
            "SDRBOX_SDRDSP_PYTHON": sys.executable,
            "SDRBOX_SDRDSP_DIR": str(Path(__file__).resolve().parents[2]),
        },
    )
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(url + "/api/auth", timeout=1)
            break
        except OSError:
            if proc.poll() is not None:
                pytest.fail(log.read_text())
            time.sleep(0.1)
    yield {"url": url, "stations": stations, "backups": tmp / "backups", "data": tmp / "data"}
    proc.terminate()
    proc.wait(10)
    log_fh.close()
    print(log.read_text()[-4000:])  # shown by pytest when a test failed


@pytest.fixture
def page(server, request):
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("SDRBOX_CHROMIUM") or None)
        pg = browser.new_page()
        errors = []
        pg.on("console", lambda m: m.type == "error" and errors.append(m.text))
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(server["url"])
        yield pg
        # Kept for the CI artifact when a test fails.
        pg.screenshot(path=f"/tmp/sdrbox-ui-{request.node.name}.png", full_page=True)
        browser.close()
        # 401 before login and 422 for a refused edit are expected; anything else is a bug.
        expected = ("status of 401", "status of 422")
        assert [e for e in errors if not any(x in e for x in expected)] == []


def log_in(page):
    expect(page.locator("#login")).to_be_visible()
    page.fill("#login-token", "wrong")
    page.click("#login button[type=submit]")
    expect(page.locator("#login-err")).to_have_text("wrong token")
    page.fill("#login-token", TOKEN)
    page.click("#login button[type=submit]")
    expect(page.locator("#login")).to_be_hidden()


def test_login_then_live_dashboard(page):
    log_in(page)
    # The event stream opens after the first status poll; on a busy CI runner
    # that has taken longer than the default 5 s (one flaky run, PR 23).
    expect(page.locator("#live")).to_have_text("live", timeout=15000)
    expect(page.locator("#devices .card")).to_have_count(6)
    expect(page.locator("#summary")).to_contain_text("6/6 receivers present")
    expect(page.locator("#feed .msg").first).to_be_visible(timeout=15000)
    expect(page.locator("#logout")).to_be_visible()


def test_start_stop_and_log(page):
    log_in(page)
    row = page.locator("#stations tr", has_text="airband")
    row.get_by_role("button", name="Start").click()
    expect(row).to_contain_text("held")
    row.get_by_role("button", name="Stop").click()
    expect(row).to_contain_text("stopped")
    # (airband shares the NESDR with ism, which it stopped; adsb has its own stick.)
    adsb = page.locator("#stations tr", has_text="adsb")
    adsb.get_by_role("button", name="Log").click()
    expect(page.locator("#log-dlg")).to_be_visible()
    expect(page.locator("#log-text")).not_to_have_text("", timeout=10000)
    expect(page.locator("#log-cmd")).to_contain_text("running")
    page.get_by_role("button", name="Close").click()
    expect(page.locator("#log-dlg")).to_be_hidden()


def test_edit_station(page, server):
    log_in(page)
    row = page.locator("#stations tr", has_text="watch-2m")
    row.get_by_role("button", name="Edit").click()
    expect(page.locator("#edit-dlg")).to_be_visible()
    expect(page.locator("#f-more")).to_have_value(re.compile("mode: nbfm"))
    page.fill("#f-freq", "145.55M")
    page.get_by_role("button", name="Save").click()
    expect(page.locator("#edit-dlg")).to_be_hidden()
    expect(row).to_contain_text("145.55 MHz")
    data = yaml.safe_load(server["stations"].read_text())
    assert data["stations"]["watch-2m"]["freq"] == "145.55M"
    assert list(server["backups"].iterdir())

    # A change the checker refuses keeps the dialog open with the reason.
    row.get_by_role("button", name="Edit").click()
    page.select_option("#f-run", "decoder")
    page.fill("#f-decoder", "")
    page.get_by_role("button", name="Save").click()
    expect(page.locator("#edit-err")).to_contain_text("decoder")
    page.get_by_role("button", name="Cancel").click()


def test_add_and_delete_station(page, server):
    log_in(page)
    page.click("#add-station")
    page.fill("#f-name", "pmr")
    page.select_option("#f-device", "nesdr")
    page.select_option("#f-run", "recorder")
    page.fill("#f-freq", "446.1M")
    page.uncheck("#f-autostart")
    page.get_by_role("button", name="Save").click()
    row = page.locator("#stations tr", has_text="pmr")
    expect(row).to_contain_text("Recording 446.1 MHz")
    row.get_by_role("button", name="Edit").click()
    page.get_by_role("button", name="Delete").click()
    expect(page.locator("#stations tr", has_text="pmr")).to_have_count(0)


def test_captures_replay_and_compare(page, server):
    import json

    rec = server["data"] / "recordings" / "test"
    rec.mkdir(parents=True, exist_ok=True)
    meta = {
        "global": {"core:datatype": "ci16_le", "core:sample_rate": 240000.0,
                   "core:version": "1.0.0", "sdrbox:station": "watch-2m"},
        "captures": [{"core:sample_start": 0, "core:frequency": 145.5e6,
                      "core:datetime": "2026-12-13T10:00:00Z"}],
        "annotations": [{"core:sample_start": 24000, "core:sample_count": 24000,
                         "core:label": "test mark"}],
    }  # fmt: skip
    (rec / "cap.sigmf-meta").write_text(json.dumps(meta))
    (rec / "cap.sigmf-data").write_bytes(bytes(240000 * 4))  # one second of silence
    log_in(page)
    row = page.locator("#wb-caps tr[data-id]").first
    expect(row).to_contain_text("145.5 MHz", timeout=15000)
    row.click()
    expect(page.locator("#wb-axis")).to_contain_text("145.6200 MHz", timeout=30000)
    expect(page.locator("#wb-station option:not([disabled])")).to_contain_text(["watch-2m"])
    for _ in range(2):  # demo mode: the stand-in job prints sample decodes
        page.click("#wb-replay")
        expect(page.locator("#wb-err")).to_contain_text("started")
    page.wait_for_timeout(1000)
    runs = page.locator("#wb-runs tr", has=page.locator("span.tag", has_text="replay")).locator(
        "input[data-run]"
    )
    expect(runs).to_have_count(2, timeout=15000)
    runs.nth(0).check()
    runs.nth(1).check()
    page.click("#wb-compare")
    expect(page.locator("#wb-out")).to_contain_text("Decodes")
    expect(page.locator("#perf-host")).to_contain_text("This machine")
