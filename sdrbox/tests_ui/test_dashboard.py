"""The dashboard in a real browser, against `sdrbox serve --simulate demo`.

Run: pip install -r ../.github/ui-requirements.txt && python -m playwright install chromium
     pytest -q tests_ui
SDRBOX_CHROMIUM=/path/to/chromium uses an installed browser instead.
"""

import contextlib
import json
import math
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import yaml
from sdrbox.extensions import PAGES

playwright = pytest.importorskip("playwright.sync_api")
expect = playwright.expect
# GitHub's slower computers need twice as long as the usual ones; Playwright's own limit is 5 s.
# It counts for every file that takes `expect` from here or from Playwright in the same run.
expect.set_options(timeout=15_000)

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "stations.yaml"
TOKEN = "ui-test-token-123456"
FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("ui")
    stations = tmp / "stations.yaml"
    data = yaml.safe_load(EXAMPLE.read_text())
    # Tests drive stations by hand. Neither a Meteor pass nor the evening
    # airband schedule may take a receiver while a browser is using it.
    for schedule in data["schedules"].values():
        schedule["enabled"] = False
    # The scheduler and Ham panel otherwise fetch live orbital elements.
    # Their shutdown waits can together exceed the server's teardown budget.
    data["satellites"] = {"tle_file": str(EXAMPLE.parents[1] / "tests" / "data" / "sats.tle")}
    data["licence"] = {"country": "CH", "callsign": "HB9GUS"}  # the TX page needs it
    data["tx_console"] = {
        "allow_amp": True,  # exercise the opt-in HackRF amplifier control
        "beacon": {"hours": 3, "unattended": "OFCOM notification made up for this test"},
    }
    nodes = EXAMPLE.parents[2] / "config" / "tdoa-nodes.example.toml"
    data["tdoa"] = {"nodes": str(nodes), "freq": "227.0M", "rate": "2.4M", "seconds": 1}
    # Edge nodes for the RF map: one at the box's own spot, one with no place
    # yet (nothing listens there: --simulate never opens them).
    data["remotes"] = {
        "pi4": {"host": "127.0.0.1", "port": 9, "location": {"lat": 47.37, "lon": 8.54}},
        "pi3": {"host": "127.0.0.1", "port": 9},
    }
    stations.write_text(yaml.safe_dump(data, sort_keys=False))
    (tmp / "backups").mkdir()
    (tmp / "tiles").mkdir()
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
            "--allow-tx",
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
            "--survey-dir",
            str(tmp / "survey"),
            "--rfmap-dir",
            str(tmp / "rfmap"),
            "--tdoa-fixes",
            str(tmp / "fixes.jsonl"),
            # Exercise offline maps. The overlay test supplies synthetic tiles.
            "--map-tiles",
            str(tmp / "tiles"),
            "--map-attribution",
            "Test tile credit",
            "--spacewx-dir",
            str(tmp / "spacewx"),
            "--spacewx-from-dir",
            str(Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "spacewx"),
            "--sensor-names",
            str(tmp / "sensors.json"),
            "--callsign-notes",
            str(tmp / "callsigns.json"),
        ],
        stdout=log_fh,
        stderr=subprocess.STDOUT,
        text=True,
        # The capture browser's waterfall: sdrdsp from this checkout, numpy only.
        env={
            **os.environ,
            "SDRBOX_SDRDSP_PYTHON": sys.executable,
            "SDRBOX_SDRDSP_DIR": str(Path(__file__).resolve().parents[2]),
            "SDRDSP_DEM": str(tmp / "dem"),
            "SDRBOX_LOCATION_FILE": str(tmp / "location.yaml"),
        },
    )
    url = f"http://127.0.0.1:{port}"
    log_fh.close()
    try:
        for _ in range(100):
            try:
                with urllib.request.urlopen(url + "/api/auth", timeout=1):
                    break
            except OSError:
                if proc.poll() is not None:
                    pytest.fail("dashboard exited during startup")
                time.sleep(0.1)
        else:
            pytest.fail("dashboard did not become ready")
        yield {"url": url, "stations": stations, "backups": tmp / "backups", "data": tmp / "data"}
    finally:
        try:
            proc.terminate()
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(5)
            pytest.fail("dashboard did not shut down within 10 s")
        finally:
            print(log.read_text()[-4000:])  # captured if startup or shutdown failed


# What was pressed on the row of tabs, where the row stood and how wide it was: a press that is
# lost now and then on GitHub's computers (issue 592) leaves a trace this way.
PRESSES = """window.testPresses = [];
for (const kind of ["pointerdown", "pointerup", "click", "scroll", "resize"]) {
  addEventListener(kind, (e) => {
    const row = document.getElementById("pages"), at = e.target.closest?.("#navigation");
    if (!row || !(at || kind === "resize")) return;
    window.testPresses.push([kind, e.target.dataset?.page || e.target.id || "", row.scrollLeft,
                             row.clientWidth, Math.round(performance.now())].join(" "));
    if (window.testPresses.length > 40) window.testPresses.shift();
  }, true);
}"""


@pytest.fixture
def page(server, request):
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("SDRBOX_CHROMIUM") or None)
        pg = browser.new_page()
        errors = []
        pg.on("console", lambda m: m.type == "error" and errors.append(m.text))
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.add_init_script(PRESSES)
        pg.goto(server["url"])
        yield pg
        with contextlib.suppress(playwright.Error):  # shown when the test failed
            print("On the row of tabs of the last page:", pg.evaluate("window.testPresses"))
        # Kept for the CI artifact when a test fails. A busy computer may not manage it in time:
        # what the test found counts.
        with contextlib.suppress(playwright.Error):
            pg.screenshot(
                path=f"/tmp/sdrbox-ui-{request.node.name}.png", full_page=True, timeout=10_000
            )
        browser.close()
        # 401 before login and 422 for a refused edit are expected; anything else is a bug.
        expected = ("status of 401", "status of 422")
        assert [e for e in errors if not any(x in e for x in expected)] == []


def log_in(page):
    expect(page.locator("#login")).to_be_visible()
    page.fill("#login-token", "wrong")
    page.click("#login button[type=submit]")
    expect(page.locator("#login-err")).to_contain_text("Wrong token")
    page.fill("#login-token", TOKEN)
    page.click("#login button[type=submit]")
    expect(page.locator("#login")).to_be_hidden()


def go(page, name):
    """Open another dashboard page with its tab in the top row (static/nav.js)
    and wait until it is live again: each page shows only its own panels."""
    page.locator(f'#pages a[data-page="{name}"]').click()
    expect(page.locator(f'#pages a[data-page="{name}"]')).to_have_attribute("aria-current", "page")
    expect(page.locator("#live")).to_have_text("live", timeout=15000)


def hover_centre(page, selector):
    """Hover the middle of an element, placed where it is when the mouse
    moves (panels above it may still be growing as they draw)."""
    el = page.locator(selector)
    el.scroll_into_view_if_needed()
    size = el.evaluate("(e) => [e.clientWidth, e.clientHeight]")
    el.hover(position={"x": size[0] / 2, "y": size[1] / 2})


# Whether the page has seen that the panel around this element is near the window, and has begun
# to draw it. It notices with the next picture. Other pages than the dashboard have no such panels.
NOTICED = """async (el) => {
  if (typeof panelBox === "undefined") return true;
  const box = [...panelBox.values()].find((b) => b?.contains(el));
  if (!box || box.classList.contains("folded")) return true;
  const picture = () => new Promise((done) => { requestAnimationFrame(done); setTimeout(done, 1000); });
  await picture(); await picture();
  return near.has(box) && begun.has(box);
}"""


def show(page, selector):
    """Panels render only near the viewport (and fetch their data then): scroll there.

    The panels above may fill up in that moment and push this one away before the page has
    noticed it. It then stays empty for good: look for it again, as a reader would."""
    el = (page.locator(selector) if isinstance(selector, str) else selector).first
    for _ in range(40):
        el.scroll_into_view_if_needed()
        if el.evaluate(NOTICED):
            return
        page.wait_for_timeout(250)
    raise AssertionError(f"the page does not draw the panel of {selector}")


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
    expect(row).to_contain_text("ready")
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


def test_failed_station_controls(page, server):
    # Replay the failed state and inspect the buttons in the same browser
    # turn, before the next simulated status event can replace the row.
    log_in(page)
    expect(page.locator("#stations tr").first).to_be_visible()
    assert page.evaluate("""() => {
        const status = structuredClone(lastStatus);
        status.stations.find(x => x.name === "airband").state = "failed";
        render(status);
        return [...document.querySelectorAll('#stations [data-station="airband"]')]
            .map(b => b.dataset.action).filter(a => a === "start" || a === "stop");
    }""") == ["start", "stop"]
    for control in (1, 0):
        open_kiosk(page, server, f"idle=0&control={control}")
        buttons = page.evaluate("""() => {
            S.status.stations.find(x => x.name === "airband").state = "failed";
            renderReceivers();
            return [...document.querySelectorAll('#receivers [data-name="airband"]')]
                .map(b => b.dataset.act);
        }""")
        assert buttons == (["start", "stop"] if control else [])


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


def test_what_did_not_follow_an_edit_is_said(page, server):
    """The change is saved, so the dialog closes; the rest stands on the page."""
    log_in(page)
    row = page.locator("#stations tr", has_text="watch-2m")

    def answer(route):
        got = route.fetch()
        results = {"watch-2m": "error: hackrf is busy"}
        route.fulfill(json=got.json() | {"results": results, "note": "Its comments are gone."})

    page.route("**/api/stations/watch-2m", answer)
    row.get_by_role("button", name="Edit").click()
    page.fill("#f-freq", "145.575M")
    page.get_by_role("button", name="Save").click()
    expect(page.locator("#edit-dlg")).to_be_hidden()
    notice = page.locator("#notice")
    expect(notice).to_contain_text("Saved, but watch-2m did not take it · hackrf is busy")
    expect(notice).to_contain_text("Its comments are gone.")
    expect(row).to_contain_text("145.575 MHz")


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
    # Delete asks once more on the button itself; the second click deletes.
    page.click("#edit-delete")
    expect(page.locator("#edit-delete")).to_have_text("Delete pmr? Click again")
    expect(page.locator("#edit-dlg")).to_be_visible()
    page.click("#edit-delete")
    expect(page.locator("#stations tr", has_text="pmr")).to_have_count(0)


def api(server, path, method="GET"):
    req = urllib.request.Request(
        server["url"] + path,
        method=method,
        headers={"Authorization": f"Bearer {TOKEN}", "X-Sdrbox": "1"},
    )
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


def stop_replays(server):
    """Demo replays never end on their own; a repeated test would hit the cap."""
    for run in api(server, "/api/runs?kind=replay")["items"]:
        with contextlib.suppress(urllib.error.HTTPError):
            api(server, f"/api/runs/{run['id']}/stop", "POST")


def test_captures_replay_and_compare(page, server):
    stop_replays(server)
    before = len(api(server, "/api/runs?kind=replay")["items"])
    try:
        _captures_replay_and_compare(page, server, before)
    finally:
        stop_replays(server)


def _captures_replay_and_compare(page, server, before):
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
    go(page, "lab")
    row = page.locator("#wb-caps tr[data-id]").first
    expect(row).to_contain_text("145.5 MHz", timeout=15000)
    row.click()
    expect(page.locator("#wb-axis")).to_contain_text("145.6200 MHz", timeout=30000)
    expect(page.locator("#wb-station option:not([disabled])")).to_contain_text(["watch-2m"])
    # The waterfall measures: hover reads out frequency, time and level; a
    # dragged box gives its time, bandwidth and symbol rate; zoom recomputes it.
    wf = page.locator("#wb-wf")
    wf.scroll_into_view_if_needed()
    box = wf.bounding_box()
    page.mouse.move(box["x"] + box["width"] * 0.25, box["y"] + box["height"] * 0.2)
    expect(page.locator("#wb-cursor")).to_contain_text("MHz")
    expect(page.locator("#wb-cursor")).to_contain_text("dB")
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.6, steps=4)
    page.mouse.up()
    expect(page.locator("#wb-measure")).to_contain_text("Δt")
    page.fill("#wb-syms", "4")
    expect(page.locator("#wb-measure")).to_contain_text("4 symbols")
    page.click("#wb-zoomsel")
    expect(page.locator("#wb-axis")).to_contain_text("of 1.000 s", timeout=30000)
    page.click("#wb-full")
    expect(page.locator("#wb-axis")).not_to_contain_text("of 1.000 s", timeout=30000)
    for _ in range(2):  # demo mode: the stand-in job prints sample decodes
        page.click("#wb-replay")
        expect(page.locator("#wb-err")).to_contain_text("started")
    page.wait_for_timeout(1000)
    runs = page.locator("#wb-runs tr", has=page.locator("span.tag", has_text="replay")).locator(
        "input[data-run]"
    )
    expect(runs).to_have_count(before + 2, timeout=15000)
    runs.nth(0).check()
    runs.nth(1).check()
    page.click("#wb-compare")
    expect(page.locator("#wb-out")).to_contain_text("Decodes")
    # A finished replay of the open recording can be written into it.
    newest = page.locator("#wb-runs a[data-show]").first
    # Demo replays print three lines 1-4 s apart (up to 12 s) and the Runs
    # list refreshes about every 10 s, so allow well over 22 s.
    expect(page.locator("#wb-runs button[data-stop]")).to_have_count(0, timeout=45000)
    newest.click()
    page.click("#wb-ann")
    expect(page.locator("#wb-ann-msg")).to_contain_text("in the file", timeout=15000)
    page.click("#wb-ann-rm")
    expect(page.locator("#wb-ann-msg")).to_contain_text("removed")
    show(page, "#perf-host")
    expect(page.locator("#perf-host")).to_contain_text("This machine")


def test_live_spectrum(page):
    log_in(page)
    go(page, "spectrum")
    expect(page.locator("#sp-source option[value='device:rtl-3']")).to_be_attached(timeout=15000)
    page.select_option("#sp-source", "device:rtl-3")
    expect(page.locator("#sp-freq")).to_have_value("144.800")
    page.click("#sp-go")
    expect(page.locator("#sp-info")).to_contain_text("simulated band", timeout=15000)
    expect(page.locator("#sp-axis")).to_contain_text("144.800 MHz")
    # Rows arrive and are drawn: the waterfall's top row is no longer black.
    page.wait_for_function(
        """() => { const c = document.getElementById("sp-wf").getContext("2d");
                  return c.getImageData(0, 0, c.canvas.width, 1).data.some((v, i) => i % 4 < 3 && v > 0); }""",
        timeout=15000,
    )
    # Measuring: marker 1 on the strongest bin (the simulated beacon at
    # -0.31 x rate), the floor, a channel power around it, then a CSV.
    page.select_option("#sp-mode", "4")
    page.click("#sp-pk")
    meas = page.locator("#sp-meas")
    expect(meas).to_contain_text("M1 144.05", timeout=5000)
    expect(meas).to_contain_text("dBFS/Hz")
    expect(meas).to_contain_text("S/N")
    page.click("#sp-trace", position={"x": 600, "y": 80}, modifiers=["Shift"])
    expect(meas).to_contain_text("M2")
    expect(meas).to_contain_text("Δ")
    page.check("#sp-peak")
    page.check("#sp-min")
    with page.expect_download() as dl:
        page.click("#sp-csv")
    lines = Path(dl.value.path()).read_text().splitlines()
    assert lines[0] == "freq_hz,level_dbfs,max_hold,min_hold"
    assert len(lines) == 1 + 1024
    # Bin 0 is the lowest frequency, half the rate under the centre.
    assert int(lines[1].split(",")[0]) == 144_800_000 - 1_200_000
    page.fill("#sp-freq", "145.5")
    page.press("#sp-freq", "Enter")
    expect(page.locator("#sp-info")).to_contain_text("145.500 MHz", timeout=15000)
    expect(meas).to_contain_text("M1 144.05")  # markers stay at their frequency
    expect(meas).to_contain_text("out of span", timeout=5000)
    page.click("#sp-stop")
    expect(page.locator("#sp-info")).to_have_text("Stopped.")


def test_live_spectrum_measurement_maths(page):
    """Bin frequencies, channel power and S/N, checked against known spectra."""
    log_in(page)
    go(page, "spectrum")
    page.wait_for_function("() => window.sdrbox && sdrbox.spectrumMath", timeout=15000)
    r = page.evaluate(
        """() => {
      const m = sdrbox.spectrumMath, h = {frequency: 100e6, sample_rate: 1.024e6};
      const n = 1024, noise = -100, enbw = 1.5;
      const flat = new Float32Array(n).fill(noise);
      const tone = flat.slice(); tone[612] = -40;
      const all = m.bandPower(flat, 0, n - 1, enbw);
      const ch = m.channel(h, tone, m.binFreq(h, 612, n), 10e3, enbw);
      const quiet = m.channel(h, flat, 100e6, 10e3, enbw);
      return {first: m.binFreq(h, 0, n), centre: m.binFreq(h, 512, n),
              back: m.nearestBin(h, m.freqAt(h, m.xOf(h, 100.1e6, 800, n), 800, n), n),
              all, ch, quiet, floor: m.floor(tone), peak: m.peak(tone),
              perHz: m.perHz(noise, h, n, enbw)};
    }"""
    )
    assert r["first"] == 100e6 - 0.512e6 and r["centre"] == 100e6
    assert r["back"] == 612  # 100.1 MHz is 100 kHz = 100 bins over the centre
    # 1024 bins of -100 dB noise at ENBW 1.5: -100 + 10 log10(1024 / 1.5).
    assert abs(r["all"] - (-100 + 10 * math.log10(1024 / 1.5))) < 0.01
    assert r["peak"] == 612 and r["floor"] == -100
    assert r["ch"]["bins"] == 9 and r["ch"]["width"] == 9000
    assert abs(r["ch"]["power"] - (-40 - 10 * math.log10(1.5))) < 0.05
    # The tone over the noise of the 9 bins: -41.76 - (-100 + 10 log10(9 / 1.5)).
    assert abs(r["ch"]["snr"] - 50.46) < 0.05
    assert r["quiet"]["snr"] is None
    assert abs(r["perHz"] - (-100 - 10 * math.log10(1500))) < 0.01


# -- the touch kiosk (/kiosk, docs/kiosk.md) -----------------------------


def open_kiosk(page, server, query="idle=0", cards=True):
    # The kiosk service passes the token in the fragment; the page logs in
    # with it and drops it from the address.
    page.set_viewport_size({"width": 800, "height": 480})
    page.goto(f"{server['url']}/kiosk?{query}#token={TOKEN}")
    if cards:
        expect(page.locator("#receivers .card")).to_have_count(6, timeout=15000)
    expect(page.locator("#login")).to_be_hidden()
    page.wait_for_function("() => !location.hash")


def test_kiosk_tabs(page, server):
    open_kiosk(page, server)
    expect(page.locator("#login")).to_be_hidden()
    expect(page.locator("#summary")).to_contain_text("6/6 receivers")
    page.click("#tabs button[data-tab=decodes]")
    expect(page.locator("#decodes .msg").first).to_be_visible(timeout=15000)
    page.click("#tabs button[data-tab=map]")
    # The demo's aircraft; the antenna is in the stations file.
    expect(page.locator("#map [data-id^='adsb:']").first).to_be_attached(timeout=15000)
    expect(page.locator("#map-legend")).to_contain_text("adsb")
    page.click("#tabs button[data-tab=system]")
    expect(page.locator("#sys")).to_contain_text("Host")
    expect(page.locator("#health tr").first).to_be_visible()


def test_kiosk_live_spectrum(page, server):
    open_kiosk(page, server)
    page.click("#tabs button[data-tab=spectrum]")
    expect(page.locator("#live-card")).to_be_visible(timeout=15000)
    page.locator("#lv-radios button", has_text="rtl-3").click()
    expect(page.locator("#lv-info")).to_contain_text("simulated", timeout=15000)
    expect(page.locator("#lv-axis")).to_contain_text("144.8 MHz")
    page.click("#lv-up")
    expect(page.locator("#lv-axis")).to_contain_text("145.4 MHz", timeout=15000)
    # Leaving the tab lets go of the radio.
    page.click("#tabs button[data-tab=receivers]")
    expect(page.locator("#lv-stop")).to_be_disabled()


def test_kiosk_start_stop_by_touch(page, server):
    open_kiosk(page, server)
    card = page.locator("#receivers .card", has_text="nesdr")
    row = card.locator(".st", has_text="airband")
    row.get_by_role("button", name="Start").click()
    expect(row).to_contain_text("ready")
    row.get_by_role("button", name="Stop").click()
    expect(row).to_contain_text("stopped")


def test_kiosk_look_only(page, server):
    open_kiosk(page, server, "idle=0&control=0")
    expect(page.locator("#receivers .st").first).to_be_visible()
    expect(page.locator("#receivers button")).to_have_count(0)


def test_kiosk_screensaver_cycles_and_wakes(page, server):
    open_kiosk(page, server, "idle=2&slide=3&slides=overview,decodes,system")
    saver = page.locator("#saver")
    expect(saver).to_be_visible(timeout=10000)
    first = page.locator("#stage .slide.on").get_attribute("data-slide")
    page.wait_for_function(
        "(s) => { const e = document.querySelector('#stage .slide.on'); return e && e.dataset.slide !== s; }",
        arg=first,
        timeout=10000,
    )
    expect(page.locator("#pips span")).to_have_count(3)
    # The tap that wakes the screen only wakes it.
    saver.click()
    expect(saver).to_be_hidden()
    expect(page.locator("#receivers .card")).to_have_count(6)


def test_kiosk_screensaver_only(page, server):
    open_kiosk(page, server, "mode=screensaver&slide=3", cards=False)
    saver = page.locator("#saver")
    expect(saver).to_be_visible()
    expect(page.locator("#stage .slide.on .big-clock")).to_be_visible()
    saver.click()
    expect(saver).to_be_visible()  # a display, not a control panel


def _noise_recording(folder: Path, name: str, rate: float = 8000.0, seconds: float = 4.0) -> None:
    import json

    import numpy as np

    folder.mkdir(parents=True, exist_ok=True)
    meta = {
        "global": {"core:datatype": "ci16_le", "core:sample_rate": rate, "core:version": "1.0.0"},
        "captures": [{"core:sample_start": 0, "core:frequency": 143.049e6}],
        "annotations": [],
    }
    (folder / f"{name}.sigmf-meta").write_text(json.dumps(meta))
    noise = np.random.default_rng(1).normal(0, 300, int(2 * rate * seconds)).astype("<i2")
    (folder / f"{name}.sigmf-data").write_bytes(noise.tobytes())


def test_invent_catalogue_demo_and_run(page, server):
    _noise_recording(server["data"] / "recordings" / "invent", "night")
    log_in(page)
    go(page, "lab")
    show(page, "#iv-card")
    rows = page.locator("#iv-list tr[data-name]")
    expect(rows.first).to_be_attached(timeout=20000)
    assert rows.count() >= 20
    page.fill("#iv-filter", "meteor")
    expect(rows).to_have_count(1)
    rows.first.click()
    expect(page.locator("#iv-title")).to_contain_text("Meteor scatter")
    expect(page.locator("#iv-meta")).to_contain_text("inventive 4/5")
    # Demo: the simulated scene checks its own answer; the result is plotted.
    page.click("#iv-demo")
    expect(page.locator("#iv-result")).to_contain_text("demo: ok", timeout=30000)
    expect(page.locator("#iv-chart svg")).to_be_visible()
    page.locator("#iv-chart select").select_option(index=1)
    expect(page.locator("#iv-chart svg")).to_be_visible()
    # Run on a recording from the data folder (noise: no pings, still a result).
    expect(page.locator("#iv-file option", has_text="night.sigmf-meta")).to_be_attached(
        timeout=15000
    )
    page.select_option(
        "#iv-file", label=page.locator("#iv-file option", has_text="night.sigmf-meta").inner_text()
    )
    page.fill("#iv-opts", "snr=20")
    page.click("#iv-run")
    expect(page.locator("#iv-result")).to_contain_text(
        "on recordings/invent/night.sigmf-meta", timeout=30000
    )
    expect(page.locator("#iv-result pre")).to_contain_text('"count"', use_inner_text=False)
    # A bad option is refused before it is sent.
    page.fill("#iv-opts", "nonsense")
    page.click("#iv-run")
    expect(page.locator("#iv-err")).to_contain_text("expected key=value")
    # Sorting and the live-only filter keep the list usable while updates arrive.
    page.fill("#iv-filter", "")
    page.select_option("#iv-sort", "name")
    expect(rows.first).to_have_attribute("data-name", "aircraft-weather")
    page.wait_for_timeout(2500)  # live updates run; the picks stay
    expect(page.locator("#iv-sort")).to_have_value("name")


def test_rfmap_panel(page):
    log_in(page)
    go(page, "spectrum")
    show(page, "#rm-card")
    # No open data and no readings: no map, nothing made up, said plainly.
    expect(page.locator("#rm-note")).to_contain_text("Nothing known about this area", timeout=30000)
    expect(page.locator("#rm-sites")).to_contain_text("No map yet")
    expect(page.locator("#rm-summary")).to_contain_text("no map yet")
    # The made-up town only on purpose.
    page.check("#rm-demo")
    expect(page.locator("#rm-sites tr[data-site]")).to_have_count(5, timeout=30000)
    expect(page.locator("#rm-note")).to_contain_text("demo")
    expect(page.locator("#rm-summary")).to_contain_text("145 MHz")
    expect(page.locator("#rm-strip")).to_contain_text("ADS-B")
    expect(page.locator("#rm-legend")).to_contain_text("Quietness")
    page.select_option("#rm-layer", "category")
    expect(page.locator("#rm-legend")).to_contain_text("quiet rural")
    page.select_option("#rm-layer", "noise_db")
    expect(page.locator("#rm-legend")).to_contain_text("dB")
    # Hover: every layer at that spot.
    page.locator("#rm-canvas").hover()
    expect(page.locator("#rm-tip")).to_contain_text("Score")
    # Another band recomputes the map.
    page.select_option("#rm-band", "7.1M")
    expect(page.locator("#rm-summary")).to_contain_text("7.1 MHz", timeout=30000)
    page.locator("#rm-sites tr[data-site]").first.click()
    page.fill("#rm-freq", "99G")
    page.click("#rm-go")
    expect(page.locator("#rm-err")).to_contain_text("between 9 kHz and 6 GHz")
    expect(page.locator("#rm-summary")).to_be_empty()
    expect(page.locator("#rm-legend")).to_be_empty()
    expect(page.locator("#rm-fetch")).to_be_disabled()
    expect(page.locator("#rm-terrain-fetch")).to_be_disabled()
    assert page.locator("#rm-query").get_attribute("href") is None
    page.fill("#rm-freq", "145M")
    page.select_option("#rm-band", "145M")
    page.uncheck("#rm-demo")
    expect(page.locator("#rm-note")).to_contain_text("Nothing known", timeout=30000)


def _blue_png() -> bytes:
    import zlib

    def chunk(kind, data):
        body = kind + data
        return len(data).to_bytes(4, "big") + body + zlib.crc32(body).to_bytes(4, "big")

    rows = b"".join(b"\x00" + bytes((0, 0, 255)) * 256 for _ in range(256))
    ihdr = (256).to_bytes(4, "big") * 2 + b"\x08\x02\x00\x00\x00"
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def _pixel(page, x, y):
    return page.evaluate(
        f"Array.from(document.getElementById('rm-canvas').getContext('2d').getImageData({x}, {y}, 1, 1).data)"
    )


def test_rfmap_real_map_and_position(page, server):
    """The real map over / under the RF layer, and setting the box's position.
    Tiles come from a stand-in (all blue) so the test needs no internet; the
    map is marked as real data, since the demo town never gets a map."""
    tiles = []
    blue = _blue_png()

    def tile(route):
        tiles.append(route.request.url)
        route.fulfill(status=200, content_type="image/png", body=blue)

    def real(route):
        import json as _json

        # The demo town's layers, moved to the box: a map with real tiles.
        body = _json.loads(route.fetch(url=route.request.url + "&demo=1").text())
        body["source"], body["note"] = "store", ""
        # Moved to the stations file's location, where the stations are.
        dlat, dlon = 47.37 - body["centre"][0], 8.54 - body["centre"][1]
        body["centre"] = [47.37, 8.54]
        for k in ("north", "south"):
            body["bounds"][k] += dlat
        for k in ("west", "east"):
            body["bounds"][k] += dlon
        route.fulfill(status=200, content_type="application/json", body=_json.dumps(body))

    page.route(re.compile(r".*/api/basemap/\d+/\d+/\d+$"), tile)
    page.route(re.compile(r".*/api/rfmap\?.*"), real)
    log_in(page)
    go(page, "spectrum")
    show(page, "#rm-card")
    expect(page.locator("#rm-sites tr[data-site]")).to_have_count(5, timeout=30000)
    page.uncheck("#rm-overlay")
    # Default: the real map above the heatmap, blended in, credited.
    expect(page.locator("#rm-map")).to_have_value("over")
    expect(page.locator("#rm-attrib")).to_contain_text("Test tile credit")
    page.wait_for_function("() => document.getElementById('rm-map-note').textContent === ''")
    assert tiles and all("/api/basemap/" in u for u in tiles)
    expect(page.locator("#rm-map-pct")).to_have_text("60 %")
    expect(page.locator("#rm-heat-pct")).to_have_text("100 %")
    blended = _pixel(page, 60, 60)
    page.select_option("#rm-map", "off")
    expect(page.locator("#rm-attrib")).to_have_text("")
    expect(page.locator("#rm-map-opacity")).to_be_disabled()
    heat = _pixel(page, 60, 60)
    assert heat[:3] != [0, 0, 255]
    # Multiplied in at 60 %: red and green drop to 40 %, blue stays.
    assert abs(blended[0] - 0.4 * heat[0]) < 4 and abs(blended[1] - 0.4 * heat[1]) < 4, (
        blended,
        heat,
    )
    assert abs(blended[2] - heat[2]) < 4, (blended, heat)
    # Below the heatmap: its own pair of opacities (map solid, heatmap 55 %).
    page.select_option("#rm-map", "under")
    expect(page.locator("#rm-map-pct")).to_have_text("100 %")
    expect(page.locator("#rm-heat-pct")).to_have_text("55 %")
    page.fill("#rm-heat-opacity", "0")
    page.wait_for_timeout(200)
    assert _pixel(page, 60, 60)[:3] == [0, 0, 255]  # the map alone
    page.fill("#rm-map-opacity", "0")
    page.fill("#rm-heat-opacity", "100")
    page.wait_for_timeout(200)
    assert _pixel(page, 60, 60)[:3] == heat[:3]  # the heatmap alone, as before
    # Swap goes to the other side with that side's own values; both are kept.
    page.click("#rm-swap")
    expect(page.locator("#rm-map")).to_have_value("over")
    expect(page.locator("#rm-map-pct")).to_have_text("60 %")
    kept = page.evaluate("JSON.parse(localStorage.getItem('sdrbox.rfmap.basemap'))")
    assert kept["mode"] == "over" and kept["under"] == {"map": 0, "heat": 100}
    page.click("#rm-swap")
    page.fill("#rm-map-opacity", "100")
    page.fill("#rm-heat-opacity", "55")
    page.select_option("#rm-map", "over")

    # Set the box's position: click puts the marker, typing sets it exactly.
    page.click("#rm-locate")
    expect(page.locator("#rm-pick")).to_be_visible()
    expect(page.locator("#rm-lat")).to_have_value("47.37")  # from the stations file
    page.locator("#rm-canvas").click(position={"x": 100, "y": 100})
    expect(page.locator("#rm-lat")).not_to_have_value("47.37")
    page.locator("#rm-canvas").hover()
    expect(page.locator("#rm-tip")).to_be_hidden()  # no RF tooltips while picking
    page.fill("#rm-lat", "47.37")
    page.fill("#rm-lon", "8.54")
    page.locator("#rm-lon").dispatch_event("change")
    page.click("#rm-save")
    expect(page.locator("#rm-pick")).to_be_hidden()
    expect(page.locator("#rm-sites tr[data-site]")).to_have_count(5, timeout=30000)
    expect(page.locator("#rm-spot")).to_be_hidden()
    saved = yaml.safe_load(server["stations"].read_text())["location"]
    assert saved["lat"] == 47.37 and saved["lon"] == 8.54 and saved["alt"] == 410

    # Overlapping stations: pi4 sits on the box; both stay visible and the
    # hover lists both. Place pi3 too.
    page.click("#rm-locate")
    expect(page.locator("#rm-who-l")).to_be_visible()
    page.select_option("#rm-who", "pi3")
    expect(page.locator("#rm-lat")).to_have_value("")
    page.fill("#rm-lat", "47.4")
    page.fill("#rm-lon", "8.5")
    page.locator("#rm-lon").dispatch_event("change")
    page.click("#rm-save")
    expect(page.locator("#rm-pick")).to_be_hidden()
    pi3 = yaml.safe_load(server["stations"].read_text())["remotes"]["pi3"]
    assert pi3["location"] == {"lat": 47.4, "lon": 8.5}
    page.check("#rm-overlay")
    # The box's spot is the canvas centre: hover there lists both stations.
    show(page, "#rm-canvas")
    hover_centre(page, "#rm-canvas")
    expect(page.locator("#rm-tip")).to_contain_text("2 stations here")
    expect(page.locator("#rm-tip")).to_contain_text("pi4")
    expect(page.locator("#rm-tip")).to_contain_text("this box")
    page.unroute_all(behavior="ignoreErrors")


def test_rfmap_open_data_import_and_survey_spot(page, server):
    """Map a spot to survey (not the box), import its open data from a file,
    see the map turn real, list the kept area, forget it, back to the box."""
    log_in(page)
    go(page, "spectrum")
    show(page, "#rm-card")
    expect(page.locator("#rm-note")).to_contain_text("Nothing known", timeout=30000)
    page.click("#rm-locate")
    page.fill("#rm-lat", "46.51")
    page.fill("#rm-lon", "7.0")
    page.locator("#rm-lon").dispatch_event("change")
    page.click("#rm-spot-go")
    expect(page.locator("#rm-pick")).to_be_hidden()
    expect(page.locator("#rm-spot")).to_contain_text("46.51000, 7.00000")
    expect(page.locator("#rm-note")).to_contain_text("Nothing known about this area", timeout=30000)
    expect(page.locator("#rm-note")).to_have_class(re.compile("warn"))
    expect(page.locator("#rm-data-text")).to_contain_text("none for this map")
    expect(page.locator("#rm-fetch")).to_have_text("Get open data for this area")
    expect(page.locator("#rm-query")).to_have_attribute("href", re.compile(r"lat=46\.51&lon=7"))
    page.click("#rm-import-open")
    page.select_option("#rm-import-kind", "overpass")
    page.click("#rm-import-go")
    expect(page.locator("#rm-data-err")).to_have_text("Choose a file first.")
    page.set_input_files("#rm-import-file", str(FIXTURES / "rfmap" / "overpass.json"))
    page.click("#rm-import-go")
    expect(page.locator("#rm-import")).to_be_hidden(timeout=30000)
    expect(page.locator("#rm-summary")).to_contain_text("3 built-up areas", timeout=30000)
    expect(page.locator("#rm-data-text")).to_contain_text("1 area")
    page.click("#rm-areas-open")
    expect(page.locator("#rm-areas")).to_contain_text("imported file")
    page.select_option("#rm-radius", "10k")
    expect(page.locator("#rm-data-text")).to_contain_text("covers this map", timeout=30000)
    expect(page.locator("#rm-fetch")).to_have_text("Refresh this area")
    page.locator("#rm-areas button[data-forget]").first.click()
    expect(page.locator("#rm-areas")).to_contain_text("No areas kept yet", timeout=30000)
    expect(page.locator("#rm-note")).to_contain_text("Nothing known", timeout=30000)
    page.click("#rm-spot-back")
    expect(page.locator("#rm-spot")).to_be_hidden()
    page.select_option("#rm-radius", "15k")
    expect(page.locator("#rm-sites")).to_contain_text("No map yet", timeout=30000)


def test_rfmap_measured_points_build_the_map(page, server):
    """A survey with --simulate: readings where clicked and at the box make a
    map from measurements alone, dots on it, a hover per reading, a CSV, and
    forgetting them asks twice."""
    log_in(page)
    go(page, "spectrum")
    show(page, "#rm-card")
    expect(page.locator("#rm-note")).to_contain_text("Nothing known", timeout=30000)
    # Keep an idle simulated radio throughout the repeated readings.
    api(server, "/api/devices/hackrf/free", "POST")
    page.click("#rm-m-refresh")
    expect(page.locator('#rm-m-radio option[value="hackrf"]')).to_contain_text("free")
    page.select_option("#rm-m-radio", "hackrf")
    expect(page.locator("#rm-m-radio option:not([disabled])").first).to_be_attached(timeout=15000)
    page.select_option("#rm-m-where", "click")
    for x, y in ((180, 160), (380, 400), (280, 280)):
        page.click("#rm-m-go")
        expect(page.locator("#rm-m-status")).to_contain_text("Click the map")
        page.locator("#rm-canvas").click(position={"x": x, "y": y})
        page.wait_for_function(
            "() => document.getElementById('rm-m-status').textContent.includes('simulated') || document.getElementById('rm-m-err').textContent",
            timeout=30000,
        )
        assert not page.locator("#rm-m-err").text_content(), page.locator(
            "#rm-m-err"
        ).text_content()
    page.select_option("#rm-m-where", "box")
    page.click("#rm-m-go")
    expect(page.locator("#rm-m-status")).to_contain_text("4 readings", timeout=30000)
    expect(page.locator("#rm-m-status")).to_contain_text("box")
    expect(page.locator("#rm-note")).to_contain_text("4 measured points only", timeout=30000)
    expect(page.locator("#rm-summary")).to_contain_text("4 measured points")
    expect(page.locator("#rm-legend")).to_contain_text("Dots: measured readings")
    page.select_option("#rm-layer", "measured_db")
    expect(page.locator("#rm-legend")).to_contain_text("survey's median")
    # Hover the reading at the box (the canvas centre).
    hover_centre(page, "#rm-canvas")
    expect(page.locator("#rm-tip")).to_contain_text("Measured")
    expect(page.locator("#rm-tip")).to_contain_text("dBFS")
    csv = page.evaluate("fetch('/api/rfmap/measurements.csv').then((r) => r.text())")
    assert csv.startswith("time,lat,lon,freq_mhz,floor_db") and csv.count("\n") == 5
    page.click("#rm-areas-open")
    forget = page.locator("#rm-areas button[data-forget=measurements]")
    expect(page.locator("#rm-areas")).to_contain_text("4 points")
    forget.click()
    expect(forget).to_contain_text("Sure?")
    forget.click()
    expect(page.locator("#rm-note")).to_contain_text("Nothing known", timeout=30000)
    page.select_option("#rm-layer", "score")


def test_transmit_page_arm_confirm_stop(page, server):
    """TX page with the --simulate stand-in: refused outside the bands, then
    arm, confirm with the callsign, on air (the dashboard shows it), STOP."""
    log_in(page)
    expect(page.locator("#tx-link")).to_be_visible(timeout=15000)
    page.click("#tx-link")
    expect(page).to_have_url(re.compile(r"/tx$"))
    expect(page.locator("#who")).to_contain_text("HB9GUS")
    expect(page.locator("#sim")).to_be_visible()
    expect(page.locator("#off")).to_be_hidden()
    expect(page.locator("#t-bands")).to_contain_text("70 cm")
    page.select_option("#t-device", "hackrf")
    expect(page.locator("#t-amp")).to_be_visible()
    page.check("#t-amp")
    page.fill("#t-freq", "50.1")  # a chip for 100 MHz and up
    expect(page.locator("#t-amp")).to_be_disabled()
    expect(page.locator("#t-amp-why")).to_contain_text("stays off below 100 MHz")
    page.fill("#t-freq", "145")
    expect(page.locator("#t-amp")).to_be_enabled()
    expect(page.locator("#t-amp-why")).to_be_empty()
    page.select_option("#t-mode", "cw")
    page.fill("#t-freq", "98.5M")
    expect(page.locator("#t-freq-hint")).to_contain_text("outside the allowed bands")
    page.check("#t-dummy")
    page.click("#arm")
    expect(page.locator("#arm-err")).to_contain_text("not inside one allowed band", timeout=15000)

    # 9 kHz of FM fit here, but a HackRF can be 2.9 kHz off and a bladeRF 0.3 kHz.
    page.select_option("#t-mode", "nbfm")
    page.fill("#t-freq", "145.993")
    expect(page.locator("#t-freq-hint")).to_contain_text("2.9 kHz for the radio's own error")
    page.select_option("#t-device", "bladerf")
    expect(page.locator("#t-freq-hint")).to_contain_text("145.993 MHz · 2 m")
    expect(page.locator("#placement-range")).to_contain_text("may be 292 Hz off")
    page.select_option("#t-device", "hackrf")
    expect(page.locator("#t-freq-hint")).to_contain_text("move away from the band edge")
    page.select_option("#t-mode", "cw")

    page.fill("#t-freq", "432.5")  # a plain number is MHz
    expect(page.locator("#t-freq-hint")).to_contain_text("432.5 MHz · 70 cm")
    page.fill("#t-text", "test")
    page.click("#arm")
    expect(page.locator("#armed")).to_be_visible(timeout=15000)
    expect(page.locator("#plan")).to_contain_text("70 cm")
    expect(page.locator("#plan")).to_contain_text("+ amp")
    # Editing after Arm drops the armed request: only what was checked can go out.
    page.fill("#t-text", "test2")
    page.locator("#t-text").dispatch_event("change")
    expect(page.locator("#armed")).to_be_hidden(timeout=5000)
    expect(page.locator("#arm-err")).to_contain_text("press Arm again")
    page.click("#arm")
    expect(page.locator("#armed")).to_be_visible(timeout=15000)
    # No blur or change event. The first edit immediately revokes confirmation.
    page.fill("#t-confirm", "HB9GUS")
    expect(page.locator("#fire")).to_be_enabled()
    page.fill("#t-freq", "432.6")
    expect(page.locator("#t-freq")).to_be_focused()
    expect(page.locator("#fire")).to_be_disabled()
    expect(page.locator("#armed")).to_be_hidden()
    expect(page.locator("#arm-err")).to_contain_text("press Arm again")
    page.click("#arm")
    expect(page.locator("#plan")).to_contain_text("432.6 MHz", timeout=15000)
    expect(page.locator("#t-confirm")).to_have_value("")
    page.fill("#t-confirm", "HB9XXX")
    expect(page.locator("#fire")).to_be_disabled()  # only the right callsign enables it
    page.press("#t-confirm", "Enter")  # the server refuses too
    expect(page.locator("#fire-err")).to_contain_text("callsign exactly")
    page.fill("#t-confirm", "HB9GUS")
    page.click("#fire")
    expect(page.locator("#onair-text")).to_contain_text("ON AIR", timeout=10000)
    expect(page.locator("#stop")).to_be_enabled()

    # The main dashboard shows it too; back on the TX page, STOP ends it.
    page.goto(server["url"])
    expect(page.locator("#tx-link")).to_contain_text("ON AIR", timeout=15000)
    page.click("#tx-link")
    expect(page.locator("#stop")).to_be_enabled(timeout=10000)
    page.click("#stop")
    expect(page.locator("#onair-text")).to_contain_text("stopped by hand", timeout=10000)
    expect(page.locator("#stop")).to_be_disabled()
    expect(page.locator("#audit")).to_contain_text("ended")
    expect(page.locator("#audit")).to_contain_text("fire")


def test_device_menu_lists_every_feature(page):
    log_in(page)
    airspy = page.locator("#devices .card", has_text="AirSpy")
    sel = airspy.locator("select")
    # Its own stations, then everything the radio can do, then its hardware.
    expect(sel.locator("optgroup[label='Stations'] option").first).to_be_attached()
    expect(sel.locator("option[value='feature:explore']")).to_be_enabled()
    expect(sel.locator("option[value='feature:invent-meteors']")).to_be_enabled()
    # Names and groups come once for all radios, `ok` and `why` per radio.
    expect(sel.locator("optgroup[label='Decode'] option[value='feature:adsb']")).to_contain_text(
        "Aircraft (ADS-B"
    )
    expect(sel).not_to_contain_text("undefined")
    expect(sel.locator("option[value='feature:tx']")).to_be_disabled()
    expect(sel.locator("option[value='feature:tx']")).to_contain_text("receive-only")
    expect(sel.locator("optgroup[label='About this radio'] option").first).to_contain_text("Airspy")
    # bladeRF: 2 m is out of range only without the XB-200 (the example has it fitted).
    blade = page.locator("#devices .card", has_text="bladerf").locator("select")
    expect(blade.locator("option[value='feature:aprs']")).to_be_attached()
    # Start a feature from the menu: it runs as a "menu" station.
    sel.select_option("feature:invent-meteors")
    airspy.get_by_role("button", name="Start").click()
    row = page.locator("#stations tr", has_text="invent-meteors@airspy")
    expect(row).to_contain_text("running", timeout=10000)
    expect(row).to_contain_text("menu")
    expect(airspy).to_contain_text("sdrdsp invent live: meteors")
    airspy.get_by_role("button", name="Free").click()
    expect(page.locator("#stations tr", has_text="invent-meteors@airspy")).to_have_count(0)


# -- live updates must not tear down what the user is holding --------------
# Every status event (about once a second in the demo) used to rebuild the
# device cards and station table with innerHTML: an open <select> closed, its
# value snapped back, and a click whose press and release straddled an update
# landed on a node that no longer existed.


def wait_for_updates(page, n=3):
    """Let at least n live status events reach the page."""
    page.evaluate(
        """(n) => new Promise((done) => {
            let seen = 0;
            const tick = () => (++seen >= n ? done() : setTimeout(tick, 1100));
            setTimeout(tick, 1100);
        })""",
        n,
    )


def press_slowly(page, button):
    """Press, hold across two live updates (a slow click, or a touch), release."""
    button.scroll_into_view_if_needed()
    button.evaluate("(el) => { el.__probe = true; }")
    box = button.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    wait_for_updates(page, 2)
    assert button.evaluate("(el) => el.__probe === true"), "a live update replaced the button"
    page.mouse.up()


def test_device_select_survives_live_updates(page):
    log_in(page)
    expect(page.locator("#live")).to_have_text("live", timeout=15000)
    # The NESDR card offers two stations (airband, ism).
    sel = page.locator("#devices .card", has_text="nesdr").locator("select")
    expect(sel).to_be_visible()
    sel.focus()  # what clicking it to open the menu does
    sel.evaluate("(el) => { el.__probe = true; }")
    # A simulated decoder can sleep for four seconds between messages.
    # Wait for a rendered change across the next server snapshot as well.
    feed = page.locator("#feed")
    expect(feed).not_to_have_text(feed.inner_text(), use_inner_text=True, timeout=15000)
    # Same element, still focused, so a native menu would still be open.
    assert sel.evaluate(
        "(el) => el.isConnected && el.__probe === true && document.activeElement === el"
    )
    # A value picked while updates keep coming stays picked.
    values = sel.evaluate("(el) => [...el.options].filter((o) => !o.disabled).map((o) => o.value)")
    assert len(values) > 1
    sel.select_option(values[-1])
    sel.blur()
    expect(feed).not_to_have_text(feed.inner_text(), use_inner_text=True, timeout=15000)
    assert sel.input_value() == values[-1]


def test_click_survives_live_update_between_press_and_release(page):
    log_in(page)
    expect(page.locator("#live")).to_have_text("live", timeout=15000)
    row = page.locator("#stations tr", has_text="airband")
    button = row.get_by_role("button", name="Start")
    press_slowly(page, button)
    expect(row).to_contain_text("ready")
    row.get_by_role("button", name="Stop").click()
    expect(row).to_contain_text("stopped")


def test_kiosk_tap_survives_live_update(page, server):
    open_kiosk(page, server)
    card = page.locator("#receivers .card", has_text="nesdr").locator(".st", has_text="airband")
    button = card.get_by_role("button", name="Start")
    expect(button).to_be_visible()
    press_slowly(page, button)
    expect(card).to_contain_text("ready", timeout=10000)
    card.get_by_role("button", name="Stop").click()
    expect(card).to_contain_text("stopped", timeout=10000)


# A live update may only touch what changed. Every status event (about once
# a second) re-renders the cards, tables and side panels; nodes added or
# removed per update are counted across the whole page. A panel that goes
# back to innerHTML replaces its whole subtree every second and blows far
# past this ceiling (the OpenWebRX+ panel did: 58 nodes every update). New
# decodes in the feed add a few nodes; the message log reloads every 30 s.
CHURN = """
(() => {
  window.__updates = 0; window.__churn = [];
  const ES = window.EventSource;
  window.EventSource = class extends ES {
    constructor(...a) {
      super(...a);
      if (String(a[0]).includes("/api/events")) {
        super.addEventListener("status", () => { window.__updates++; });
        super.addEventListener("delta", () => { window.__updates++; });
      }
    }
  };
  const size = (n) => n.nodeType === 1 ? 1 + n.getElementsByTagName("*").length : 0;
  new MutationObserver((ms) => {
    for (const m of ms) {
      let n = 0;
      m.addedNodes.forEach((x) => { n += size(x); });
      m.removedNodes.forEach((x) => { n += size(x); });
      const at = m.target.closest ? m.target.closest("[id]") : null;
      if (n) window.__churn.push([window.__updates, at ? at.id : m.target.nodeName, n]);
    }
  }).observe(document, {childList: true, subtree: true});
})();
"""
# Most element nodes one live update may add or remove outside the feed and
# the message log (which grow with new decodes): a state change adds a tag.
CHURN_CEILING = 12
GROWING = ("feed", "msg-table", "msg-list")


def test_live_updates_patch_only_what_changed(server):
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("SDRBOX_CHROMIUM") or None)
        pg = browser.new_page()
        pg.add_init_script(CHURN)
        pg.goto(server["url"])
        log_in(pg)
        expect(pg.locator("#live")).to_have_text("live", timeout=15000)
        wait_for_updates(pg, 3)  # first renders and panel loads are done
        pg.evaluate("() => { window.__churn = []; window.__from = window.__updates; }")
        wait_for_updates(pg, 8)
        first, last, churn = pg.evaluate("() => [window.__from, window.__updates, window.__churn]")
        browser.close()
    assert last - first >= 2, "too few live updates arrived"
    per_update: dict[int, dict[str, int]] = {}
    for update, where, n in churn:
        if where not in GROWING:
            per_update.setdefault(update, {}).setdefault(where, 0)
            per_update[update][where] += n
    worst = max((sum(v.values()) for v in per_update.values()), default=0)
    assert worst <= CHURN_CEILING, f"live updates rebuilt page parts: {per_update}"


def test_invent_live_on_a_radio(page):
    log_in(page)
    go(page, "lab")
    show(page, "#iv-card")
    rows = page.locator("#iv-list tr[data-name]")
    expect(rows.first).to_be_attached(timeout=20000)
    page.check("#iv-liveonly")
    page.locator("#iv-list tr[data-name='meteors']").click()
    # The guide: where to listen and how to get input, also for the CLI.
    expect(page.locator("#iv-guide")).to_contain_text("143.049 MHz")
    expect(page.locator("#iv-guide")).to_contain_text("sdrdsp record")
    expect(page.locator("#iv-livehint")).to_contain_text("60 s blocks")
    # A radio that cannot do it is greyed out with the reason.
    expect(page.locator("#iv-radio option[value='airspy']")).to_be_enabled(timeout=15000)
    page.select_option("#iv-radio", "airspy")
    # With the wide station running on the Airspy, the first click only warns.
    page.evaluate("sdrbox.post('/api/stations/wide/start')")
    expect(page.locator("#iv-livewhy")).to_contain_text("starting replaces it", timeout=10000)
    page.click("#iv-start")
    expect(page.locator("#iv-start")).to_have_text("Replace and start")
    page.click("#iv-start")
    expect(page.locator("#iv-live")).to_contain_text("invent-meteors@airspy", timeout=15000)
    # The stand-in job prints a result every 5 s: table and plot fill in.
    expect(page.locator("#iv-livetable tr")).to_have_count(2, timeout=20000)
    expect(page.locator("#iv-livechart svg")).to_be_visible()
    page.click("#iv-stop")
    expect(page.locator("#iv-stop")).to_be_disabled(timeout=10000)
    # The Overview's stations table shows the run that was started from the panel.
    go(page, "home")
    expect(page.locator("#stations tr", has_text="invent-meteors@airspy")).to_contain_text(
        "stopped"
    )


def test_ham_info_panel(page):
    log_in(page)
    go(page, "ham")
    card = page.locator("#hw-card")
    show(page, "#hw-card")
    # Saved SWPC responses, no network: the indices, warnings and band grid.
    expect(page.locator("#hw-body .tile").first).to_be_visible(timeout=30000)
    expect(card).to_contain_text("Solar flux")
    expect(card).to_contain_text("152")
    expect(card).to_contain_text("Radio blackout R1")
    expect(card).to_contain_text("Band outlook")
    expect(card).to_contain_text("NOAA 3-day forecast")
    expect(card).to_contain_text("Grey line")
    expect(card).to_contain_text("This box, last 24 h")
    expect(page.locator("#hw-status")).to_contain_text("Space weather")
    # Every reference opens in a new tab, and there are a good number of them.
    links = page.locator("#hw-refs a")
    assert links.count() >= 15
    assert all(links.nth(i).get_attribute("target") == "_blank" for i in range(links.count()))
    # A forced refresh is queued at once and the panel says so (the API test
    # covers the once-a-minute limit).
    page.click("#hw-refresh")
    expect(page.locator("#hw-status")).to_contain_text("Fetching", timeout=5000)


def test_ham_info_magnetic_field_weather_and_position(page, server):
    log_in(page)
    go(page, "ham")
    card = page.locator("#hw-card")
    show(page, "#hw-card")
    expect(page.locator("#hw-body .tile").first).to_be_visible(timeout=30000)
    # The model, the nearest observatory, the indices and the weather (saved replies).
    expect(card).to_contain_text("Magnetic field here")
    expect(card).to_contain_text("Declination")
    expect(card).to_contain_text("Observatory FUR")
    expect(card).to_contain_text("Hp30")
    expect(card).to_contain_text("Bz (GSM)")
    expect(card).to_contain_text("Weather here")
    expect(card).to_contain_text("Open-Meteo")
    expect(page.locator("#hw-pos")).to_contain_text("47.3700, 8.5400 (JN47")
    expect(page.locator("#hw-pos-src")).to_contain_text("stations file")
    # A locator fills latitude and longitude; Save moves the box (this server
    # runs with --allow-edit, so into the stations file).
    page.click("#hw-move summary")
    page.fill("#hw-loc", "JN36dm")
    expect(page.locator("#hw-lat")).to_have_value("46.52083")
    expect(page.locator("#hw-lon")).to_have_value("6.29167")
    page.click("#hw-save")
    expect(page.locator("#hw-pos")).to_contain_text("46.5208, 6.2917 (JN36dm)", timeout=10000)
    expect(page.locator("#hw-where-msg")).to_contain_text("Saved")
    saved = yaml.safe_load(server["stations"].read_text())["location"]
    assert (saved["lat"], saved["lon"], saved["alt"]) == (46.52083, 6.29167, 410)
    # No restart unit in a checkout: the button shows, off, and says why.
    btn = page.locator("#hw-restart")
    expect(btn).to_be_visible()
    expect(btn).to_be_disabled()
    assert "by hand" in btn.get_attribute("title")
    # Bad input is refused in the browser, then the old place goes back.
    page.click("#hw-move summary")
    page.fill("#hw-lat", "north")
    page.click("#hw-save")
    expect(page.locator("#hw-where-msg")).to_contain_text("Enter latitude")
    page.fill("#hw-lat", "47.37")
    page.fill("#hw-lon", "8.54")
    page.click("#hw-save")
    expect(page.locator("#hw-pos")).to_contain_text("47.3700, 8.5400", timeout=10000)


def test_pagers_panel_self_test_listen_and_pages(page):
    log_in(page)
    go(page, "decode")
    show(page, "#pg-card")
    # The decoder proves itself: made-up pages at every speed, read back.
    page.click("#pg-demo")
    expect(page.locator("#pg-demores")).to_contain_text("Decoder works", timeout=30000)
    expect(page.locator("#pg-decoded")).to_contain_text("DAPNET test via HB9 box")
    # Listen on a radio: the simulated multimon-ng prints a page, the store keeps it.
    expect(page.locator("#pg-freq")).to_have_value("439.9875M")
    expect(page.locator("#pg-radio option[value=nesdr]")).to_be_attached()
    page.select_option("#pg-radio", "nesdr")
    page.click("#pg-start")
    expect(page.locator("#pg-live")).to_contain_text("pager@nesdr", timeout=15000)
    expect(page.locator("#pg-pages")).to_contain_text("1234567", timeout=40000)
    expect(page.locator("#pg-rics")).to_contain_text("TEST")
    page.click("#pg-stop")
    expect(page.locator("#pg-live")).not_to_contain_text("running", timeout=15000)


def test_tetra_panel_self_test_and_monitor(page):
    log_in(page)
    go(page, "decode")
    show(page, "#tt-card")
    page.click("#tt-demo")
    expect(page.locator("#tt-demores")).to_contain_text("Decoder works", timeout=60000)
    expect(page.locator("#tt-result")).to_contain_text("901-1")
    expect(page.locator("#tt-result")).to_contain_text("signalling encrypted")
    expect(page.locator("#tt-result")).to_contain_text("2, 1 of them heard here")
    expect(page.locator("#tt-freq")).to_have_value("420M")
    page.select_option("#tt-radio", "hackrf")
    page.click("#tt-start")
    expect(page.locator("#tt-live")).to_contain_text("invent-tetra@hackrf", timeout=15000)
    page.click("#tt-stop")
    expect(page.locator("#tt-live")).not_to_contain_text("running", timeout=15000)


# -- page budget ---------------------------------------------------------------
# What the page costs a browser on a busy box, against perf/dashboard-budget.json:
# the first load (transferred, gzip), the live events, the requests panels make
# on their own, the time each update takes to draw, main-thread time per second,
# DOM size and memory growth. The numbers go to the CI job summary.
BUDGET = Path(__file__).resolve().parents[2] / "perf" / "dashboard-budget.json"
MEASURE = """
(() => {
  window.__ev = {status: [], delta: []};
  const ES = window.EventSource;
  window.EventSource = class extends ES {
    constructor(...a) {
      super(...a);
      if (String(a[0]).includes("/api/events")) for (const k of ["status", "delta"])
        super.addEventListener(k, (e) => window.__ev[k].push(e.data.length));
    }
  };
  window.__draws = [];
  const hook = () => {
    if (typeof window.flush !== "function" || window.flush.__timed) return setTimeout(hook, 50);
    const orig = window.flush;
    window.flush = async function () { const t = performance.now(); await orig(); window.__draws.push(performance.now() - t); };
    window.flush.__timed = true;
  };
  document.addEventListener("DOMContentLoaded", hook);
})();
"""


def test_sensors_callsigns_and_cleanup_panels(page, server):
    day = server["data"] / "iq" / "2026-01-01"
    day.mkdir(parents=True, exist_ok=True)
    old, fresh = day / "old.cu8", day / "fresh.cu8"
    old.write_bytes(b"\0" * 4096)
    fresh.write_bytes(b"\0" * 4096)
    os.utime(old, (time.time() - 40 * 86400,) * 2)
    page.reload()  # the panels may have loaded before these files existed
    log_in(page)
    # Sensors: the demo rtl_433 station's thermometer, named from its card.
    go(page, "decode")
    page.check("#sn-all")
    show(page, "#sn-grid")
    card = page.locator(".sn-card", has_text="Acurite-Tower")
    expect(card).to_contain_text(re.compile(r"\d\.\d°C"), timeout=30000)
    expect(card).to_contain_text("Humidity")
    card.locator("button[data-edit]").click()
    page.fill("#sn-name", "Garden")
    page.locator("#sn-grid button[data-save]").click()
    expect(page.locator(".sn-card", has_text="Garden")).to_be_visible()
    # Callsign log: the demo APRS station, a note on it.
    go(page, "ham")
    show(page, "#cs-table")
    row = page.locator("#cs-table tr[data-call='HB9XYZ-9']")
    expect(row).to_contain_text("Switzerland", timeout=30000)
    row.click()
    page.fill("#cs-note", "demo station")
    page.click("#cs-save")
    expect(page.locator("#cs-table")).to_contain_text("demo station")
    # Clean up recordings: an old IQ file goes after preview and confirmation,
    # one still being written stays.
    go(page, "lab")
    show(page, "#rc-folders")
    expect(page.locator("#rc-folders")).to_contain_text("iq", timeout=30000)
    page.click("#rc-preview")
    expect(page.locator("#rc-plan")).to_contain_text("old.cu8")
    expect(page.locator("#rc-plan")).not_to_contain_text("fresh.cu8")
    expect(page.locator("#rc-delete")).to_be_disabled()
    page.check("#rc-sure")
    page.click("#rc-delete")
    expect(page.locator("#rc-plan")).to_contain_text("Deleted 1 recordings")
    assert not old.exists() and fresh.exists()


def test_page_budget(server):
    import json

    budget = json.loads(BUDGET.read_text())
    secs = 30
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("SDRBOX_CHROMIUM") or None)
        pg = browser.new_page(viewport={"width": 1400, "height": 900})
        pg.add_init_script(MEASURE)
        loads = []
        pg.on("requestfinished", lambda r: loads.append((time.monotonic(), r)))
        pg.goto(server["url"])
        log_in(pg)
        expect(pg.locator("#live")).to_have_text("live", timeout=15000)
        wait_for_updates(pg, 3)  # first renders and panel loads are done
        first = [r for _, r in loads if "/api/events" not in r.url]
        first_kb = sum(r.sizes()["responseBodySize"] for r in first) / 1024
        cdp = pg.context.new_cdp_session(pg)
        cdp.send("Performance.enable")

        def metrics():
            cdp.send("HeapProfiler.collectGarbage")
            return {m["name"]: m["value"] for m in cdp.send("Performance.getMetrics")["metrics"]}

        m0, t0 = metrics(), time.monotonic()
        pg.evaluate("() => { window.__draws = []; window.__ev.delta = []; }")
        pg.wait_for_timeout(secs * 1000)
        m1 = metrics()
        draws, ev = pg.evaluate("() => [window.__draws, window.__ev]")
        later = [r for t, r in loads if t >= t0 and "/api/events" not in r.url]
        browser.close()
    busy = (m1["TaskDuration"] - m0["TaskDuration"]) * 1000 / secs
    got = {
        "first_load_kb": round(first_kb, 1),
        "first_load_requests": len(first),
        "status_event_kb": round(max(ev["status"] or [0]) / 1024, 1),
        "delta_event_kb": round(sum(ev["delta"]) / max(1, len(ev["delta"])) / 1024, 2),
        "requests_per_minute": round(len(later) * 60 / secs, 1),
        "update_ms_mean": round(sum(draws) / max(1, len(draws)), 1),
        "busy_ms_per_s": round(busy, 1),
        "dom_nodes": int(m1["Nodes"]),
        "heap_growth_mb": round((m1["JSHeapUsedSize"] - m0["JSHeapUsedSize"]) / 2**20, 2),
    }
    rows = [
        f"| {k} | {v} | {budget[k]} | {'ok' if v <= budget[k] else 'OVER'} |"
        for k, v in got.items()
    ]
    report = "\n".join(
        [
            "### Dashboard page budget",
            "",
            "| Measure | Now | Budget | |",
            "| --- | --- | --- | --- |",
            *rows,
        ]
    )
    print(report)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
            fh.write(report + "\n")
    assert ev["delta"], "no change events arrived"
    assert draws, "the page drew no updates"
    over = {k: (v, budget[k]) for k, v in got.items() if v > budget[k]}
    assert not over, f"over the page budget (now, budget): {over}\n{report}"


def test_gps_panel(page):
    log_in(page)
    go(page, "track")
    show(page, "#gps-radios")
    # Simulated radios: a made-up constellation, a made-up clock error.
    row = page.locator("#gps-radios tr", has_text="bladerf")
    expect(row.locator("button", has_text="Measure clock")).to_be_enabled(timeout=15000)
    row.locator("button", has_text="Measure clock").click()
    expect(row).to_contain_text("+3.100", timeout=60000)
    expect(page.locator("#gps-sky svg circle.heard").first).to_be_visible()
    # Simulated: nothing to write into the stations file.
    expect(row.locator("button", has_text="Apply")).to_have_count(0)
    row.locator("button", has_text="Get position").click()
    expect(page.locator("#gps-fix")).to_contain_text("simulated", timeout=60000)
    expect(page.locator("#gps-fix button", has_text="Use as station location")).to_have_count(0)
    expect(page.locator("#gps-note")).to_contain_text("Ephemeris")


def test_antenna_survey_panel(page):
    """Demo traffic: answer the wizard for two radios, listen, finish early,
    read the coverage per antenna, then show it on the RF map as wedges."""
    log_in(page)
    go(page, "spectrum")
    show(page, "#sv-card")
    expect(page.locator("#sv-radios tr[data-dev]")).to_have_count(6, timeout=15000)
    rows = page.locator("#sv-radios tr[data-dev]")
    for k in range(6):
        row = rows.nth(k)
        dev = row.get_attribute("data-dev")
        use = row.locator(".sv-use")
        if dev in ("hackrf", "bladerf"):
            use.check()
            row.locator(".sv-job").select_option("adsb" if dev == "hackrf" else "gps")
            if row.locator(".sv-take").count():
                row.locator(".sv-take").check()
        else:
            use.uncheck()
    # A directional antenna needs its heading: the server says so.
    hack = page.locator('#sv-radios tr[data-dev="hackrf"]')
    hack.locator(".sv-type").select_option("yagi")
    expect(hack.locator(".sv-dir")).to_be_visible()
    page.click("#sv-start")
    expect(page.locator("#sv-err")).to_contain_text("heading")
    hack.locator(".sv-heading").fill("90")
    page.fill("#sv-name", "UI survey")
    # Noise check: a preset band and extra bands typed in plain MHz.
    page.click("#sv-presets-box summary")
    page.check('.sv-preset[value="wx137"]')
    expect(page.locator("#sv-presets-count")).to_have_text("(1 picked)")
    page.fill("#sv-bands", "144:146, 430-440")
    page.click("#sv-start")
    expect(page.locator("#sv-progress")).to_contain_text("listening", timeout=15000)
    expect(page.locator("#sv-legend")).to_contain_text("hackrf", timeout=15000)
    page.click("#sv-finish")
    expect(page.locator("#sv-list")).to_contain_text("km²", timeout=30000)
    expect(page.locator("#sv-title")).to_have_text("UI survey", timeout=15000)
    expect(page.locator("#sv-result")).to_contain_text("bladerf · GPS sky view")
    expect(page.locator("#sv-result")).to_contain_text("noise 137.0-138.0 MHz")
    expect(page.locator("#sv-result")).to_contain_text("noise 430.0-440.0 MHz")
    # The made-up yagi points 25° off what the answers say.
    expect(page.locator("#sv-result")).to_contain_text("right (clockwise) of the 90°")
    page.locator("#sv-canvas").hover()
    expect(page.locator("#sv-tip")).to_contain_text("hackrf")
    show(page, "#rm-card")
    expect(page.locator("#rm-summary")).not_to_be_empty(timeout=30000)
    page.check("#rm-survey")
    page.wait_for_timeout(500)


def test_antenna_survey_with_every_source_in_turn(page):
    """One radio goes round: which sources, what runs now, and the result band by band."""
    log_in(page)
    go(page, "spectrum")
    show(page, "#sv-card")
    rows = page.locator("#sv-radios tr[data-dev]")
    expect(rows).to_have_count(6, timeout=15000)
    for k in range(6):
        rows.nth(k).locator(".sv-use").set_checked(
            rows.nth(k).get_attribute("data-dev") == "hackrf"
        )
    hack = page.locator('#sv-radios tr[data-dev="hackrf"]')
    turns = hack.locator(".sv-turns")
    expect(turns).to_be_hidden()  # a question for the radio that goes round only
    hack.locator(".sv-job").select_option("all")
    expect(turns.locator("summary")).to_have_text("12 of 18 sources")
    turns.locator("summary").click()
    # Polycom and the like only for whoever ticks it.
    expect(turns.locator('[value="tetrapol"]')).not_to_be_checked()
    for source in ("sonde", "acars", "ships", "gps"):
        turns.locator(f'[value="{source}"]').uncheck()
    expect(turns.locator("summary")).to_have_text("8 of 18 sources")
    hack.locator(".sv-path summary").click()
    hack.locator(".sv-path-input").fill("Roof A")
    hack.locator(".sv-path-filter").fill("<b>1090 MHz</b>")
    hack.locator(".sv-path-gain_db").fill("0")
    if hack.locator(".sv-take").count():
        hack.locator(".sv-take").check()
    page.fill("#sv-name", "Round")
    page.uncheck("#sv-noise")
    page.select_option("#sv-dur", "300")
    page.click("#sv-start")
    progress = page.locator("#sv-progress")
    expect(progress).to_contain_text("hackrf: now aircraft", timeout=15000)
    expect(progress).to_be_in_viewport()
    expect(progress).to_contain_text("Listened so far: aircraft")
    page.click("#sv-finish")
    each = page.locator("#sv-each")
    # The heading also appears while the band analysis is still running.
    # Give the expected aircraft chart the full analysis window.
    aircraft = each.locator('[data-band="1090"]')
    expect(aircraft.locator('svg[role="img"]')).to_have_count(1, timeout=60000)
    expect(each).to_contain_text("Band by band")
    expect(aircraft).to_contain_text("hackrf")
    expect(page.locator("#sv-result")).to_contain_text("Input / port: Roof A")
    expect(page.locator("#sv-result")).to_contain_text("Filter: <b>1090 MHz</b>")
    expect(page.locator("#sv-result")).to_contain_text("External gain (dB): 0")
    # It was finished before the other sources had their turn.
    expect(each.locator("[data-band]")).to_have_count(1)
    expect(each).to_contain_text("Made up")
    page.locator("#sv-list [data-del]").first.click()
    expect(each).to_be_hidden()


def test_traffic_map_page(page, server):
    """Map page: the demo's made-up traffic on every layer, the list, details
    for a station, a layer off, replaying the window and back to live."""
    log_in(page)
    page.click("#map-link")
    expect(page).to_have_url(re.compile(r"/map"))
    expect(page.locator("#demo-tag")).to_be_visible(timeout=15000)
    layers = page.locator("#layers")
    for name in ("APRS stations", "Aircraft (ADS-B)", "Ships (AIS)", "WSPR spots", "Satellites"):
        expect(layers).to_contain_text(name)
    expect(page.locator("#list-body tr", has_text="HB9DMO-9")).to_have_count(1)
    # The satellites come in an answer of their own, after the list.
    page.wait_for_function("() => sdrmap.state().counts.sats > 0")
    counts = page.evaluate("sdrmap.state().counts")
    assert counts["aprs"] >= 2 and counts["adsb"] >= 3 and counts["ais"] >= 2
    assert counts["wspr"] > 0 and counts["ft8"] > 0 and counts["sats"] == 1
    # The car's details: distance from the box, heard direct.
    page.locator("#list-body tr", has_text="HB9DMO-9").click()
    detail = page.locator("#detail")
    expect(detail).to_contain_text("From the box")
    expect(detail).to_contain_text("direct")
    page.fill("#filter", "HB9BAL")
    expect(page.locator("#list-body tr")).to_have_count(1)
    page.fill("#filter", "")
    # Ships off: they leave the list; the choice is kept for the next visit.
    page.locator("input[data-layer=ais]").uncheck()
    expect(page.locator("#list-body tr", has_text="269000777")).to_have_count(0)
    page.reload()
    expect(page.locator("input[data-layer=ais]")).not_to_be_checked(timeout=15000)
    page.locator("input[data-layer=ais]").check()
    # Replay: half-way back in the window, then live again.
    page.locator("#time").fill("500")
    expect(page.locator("#live")).to_be_visible()
    assert page.evaluate("sdrmap.state().replay") is not None
    page.click("#live")
    expect(page.locator("#time-label")).to_have_text("live")
    # Hovering the box shows what it is; the corner shows place and locator.
    box = page.locator("#map").bounding_box()
    home = page.evaluate("sdrmap.state().view")
    assert home["z"] > 2
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    expect(page.locator("#where")).to_contain_text("JN")


def test_map_shows_who_was_heard_on_ft8(page, server):
    """The locator square of an FT8 station: who, how strong and from where."""
    log_in(page)
    page.goto(server["url"] + "/map#45.5,9.0,7")  # the middle of square JN45
    expect(page.locator("#layers")).to_contain_text("FT8 and FT4 spots")
    page.wait_for_function("() => window.sdrmap?.state().counts.ft8 > 0")
    area = page.locator("#map").bounding_box()
    # Anywhere in the square will do; it is about 180 pixels wide here.
    middle = area["x"] + area["width"] / 2 + 50, area["y"] + area["height"] / 2 + 30
    page.mouse.move(*middle)
    tip = page.locator("#tip")
    expect(tip).to_contain_text("I2ABC")
    expect(tip).to_contain_text("FT8 20m")
    expect(tip).to_contain_text("JN45")
    expect(tip).to_contain_text("-3 dB")
    page.mouse.move(area["x"] + 5, area["y"] + 5)
    page.locator("input[data-layer=ft8]").uncheck()
    page.wait_for_timeout(200)
    page.mouse.move(*middle)
    expect(tip).to_be_hidden()


def test_map_says_when_the_band_of_an_ft8_station_is_unknown(page, server):
    """JTDX notes the frequency on a line of its own, which can be out of reach."""

    def without_band(route):
        answer = route.fetch()
        traffic = answer.json()
        for spot in traffic["layers"].get("ft8", []):
            spot["band"] = spot["mhz"] = None
        traffic["notes"] = ["The band of 7 FT8 spots is unknown: <b>202612_ALL.TXT</b>"]
        route.fulfill(response=answer, json=traffic)

    page.route("**/api/map/traffic?*", without_band)
    log_in(page)
    page.goto(server["url"] + "/map#45.5,9.0,7")
    page.wait_for_function("() => window.sdrmap?.state().counts.ft8 > 0")
    expect(page.locator("#notes")).to_contain_text("is unknown: <b>202612_ALL.TXT</b>")  # as text
    area = page.locator("#map").bounding_box()
    page.mouse.move(area["x"] + area["width"] / 2 + 50, area["y"] + area["height"] / 2 + 30)
    expect(page.locator("#tip")).to_contain_text("FT8 band unknown")
    page.fill("#filter", "band unknown")
    page.wait_for_function("() => window.sdrmap.state().counts.ft8 > 0")
    page.fill("#filter", "null")
    page.wait_for_function("() => window.sdrmap.state().counts.ft8 === 0")


# What every page and panel shares (static/base.css). These catch the drift
# that crept in while panels were added one by one by different hands.
LOOK = """() => {
  const out = {panels: [], fold: [], inputs: [], links: [], h3: [], accent: getComputedStyle(document.documentElement).getPropertyValue("--accent").trim()};
  for (const box of document.querySelectorAll("#panels-main > *, #panels-side > *")) {
    const h = box.querySelector(":scope > h2");
    if (!h) continue;
    out.panels.push(box.id);
    const name = h.firstChild ? h.firstChild.textContent.trim() : h.textContent;
    const jump = [...document.querySelectorAll("#jump a")].some((a) => a.getAttribute("href") === "#" + box.id);
    if (!h.querySelector("button.fold") || !jump) out.fold.push(name);
  }
  // White fields are right on light cards only.
  const dark = matchMedia("(prefers-color-scheme: dark)").matches;
  const white = dark ? ["rgb(255, 255, 255)", "rgb(240, 240, 240)"] : [];
  for (const el of document.querySelectorAll("input, select, textarea")) {
    if (["checkbox", "radio", "range", "color", "hidden", "file"].includes(el.type) || !el.offsetParent) continue;
    const cs = getComputedStyle(el);
    if (white.includes(cs.backgroundColor) || cs.fontSize !== "13px") out.inputs.push(`${el.id || el.name || el.outerHTML.slice(0, 60)} ${cs.backgroundColor} ${cs.fontSize}`);
  }
  for (const a of document.querySelectorAll("main a")) {
    const c = getComputedStyle(a).color;
    if (c === "rgb(0, 0, 238)" || c === "rgb(85, 26, 139)") out.links.push(a.textContent.trim().slice(0, 40));
  }
  for (const h of document.querySelectorAll(".card h3:not(#iv-title)")) {
    const px = parseFloat(getComputedStyle(h).fontSize);
    if (px < 13 || px > 15) out.h3.push(`${h.textContent.trim().slice(0, 40)} ${px}px`);
  }
  return out;
}"""


@pytest.mark.parametrize("scheme", ["light", "dark", "night"])
def test_panels_share_one_look(server, scheme):
    """Every panel heading keeps its Hide button and jump link after live
    updates (two panels lost theirs when they rewrote the heading), and fields,
    links and sub-headings follow base.css in light, dark and night."""
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("SDRBOX_CHROMIUM") or None)
        pg = browser.new_page(
            viewport={"width": 1400, "height": 900},
            color_scheme="light" if scheme == "light" else "dark",
        )
        pg.add_init_script("window.SDRBOX_EAGER = true")  # every panel draws at once
        if scheme == "night":  # chosen on the page, the device knows light and dark only
            pg.add_init_script("localStorage.setItem('sdrbox.theme', 'night')")
        pg.goto(server["url"])
        log_in(pg)
        expect(pg.locator("#live")).to_have_text("live", timeout=15000)
        seen: dict[str, str] = {}
        look = None
        for name in PAGES:
            if name != "home":
                go(pg, name)
            pg.wait_for_function(
                "() => document.querySelectorAll('#panels-main > .panel, #panels-side > .panel').length > 0",
                timeout=15000,
            )
            wait_for_updates(pg, 3)
            look = pg.evaluate(LOOK)
            accents = {"light": "#2457c5", "dark": "#7aa2ff", "night": "#e4e4e4"}
            assert look["accent"] == accents[scheme]
            assert look["fold"] == [], f"{name}: panels without Hide button or jump link"
            assert look["inputs"] == [], f"{name}: fields not styled by base.css: " + "; ".join(
                look["inputs"]
            )
            assert look["links"] == [], f"{name}: links in the browser's default colours"
            assert look["h3"] == [], f"{name}: sub-headings in their own sizes"
            # Each panel lives on exactly one page.
            for box in look["panels"]:
                assert box not in seen, f"{box} on {seen[box]} and {name}"
                seen[box] = name
        assert seen.get("p-message-log") == "decode"
        assert seen.get("p-gnss-sdr") == "home", seen
        assert seen.get("p-gps") == "track", seen
        # The other pages take the same colours from the same file.
        for path in ("/map", "/point", "/tx"):
            pg.goto(server["url"] + path)
            # The same row of page tabs, with this page marked.
            expect(pg.locator("#pages a[aria-current=page]")).to_have_attribute("href", path)
            accent = pg.evaluate(
                "getComputedStyle(document.documentElement).getPropertyValue('--accent').trim()"
            )
            assert accent == look["accent"], path
            assert pg.evaluate(
                "[...document.styleSheets].some((s) => (s.href || '').endsWith('/static/base.css'))"
            ), path
        browser.close()


def test_tracks_feed_details_and_fox_hunt(page):
    log_in(page)
    # The live feed says what each decode is: the demo readsb aircraft with
    # its level, the station's radio and frequency, and a link to its track.
    row = page.locator("#feed .msg").filter(has=page.locator(".fv-id", has_text="4b1805")).first
    expect(row).to_be_visible(timeout=30000)
    expect(row).to_contain_text("dBFS")
    expect(row).to_contain_text("1090 MHz")
    expect(row).to_contain_text("ft")
    # The sender links to its track on the Tracking page, opened.
    row.locator(".fv-id").click()
    expect(page).to_have_url(re.compile(r"/track\?focus=adsb%3A4b1805#p-tracks$"))
    expect(page.locator("#tk-detail")).to_contain_text("Signal level per station", timeout=30000)
    page.click("#tk-close")
    # Tracks: the aircraft, its timeline and levels.
    show(page, "#tk-table")
    tr = page.locator("#tk-table tr[data-track='adsb:4b1805']")
    expect(tr).to_be_visible(timeout=30000)
    tr.click()
    expect(page.locator("#tk-detail")).to_contain_text("Signal level per station")
    expect(page.locator("#tk-detail")).to_contain_text("rtl-v3")
    page.click("#tk-close")
    expect(page.locator("#tk-detail")).to_be_hidden()
    # Fox hunt: the meter on a simulated radio, two bearings, a crossing.
    show(page, "#fx-go")
    expect(page.locator("#fx-radio option[value='rtl-3']")).to_be_attached(timeout=15000)
    page.select_option("#fx-radio", "rtl-3")
    page.fill("#fx-freq", "144.8")
    page.click("#fx-go")
    expect(page.locator("#fx-level")).to_contain_text(re.compile(r"-?\d+\.\d dB"), timeout=15000)
    page.fill("#fx-hunt", "uitest")
    for n, (lat, lon, bearing) in enumerate(((47.0, 8.0, 45), (47.0, 8.02, 315)), 1):
        page.fill("#fx-lat", str(lat))
        page.fill("#fx-lon", str(lon))
        page.fill("#fx-bearing", str(bearing))
        page.click("#fx-mark")
        expect(page.locator("#fx-readings tr")).to_have_count(n + 1)  # saved: header + n
        expect(page.locator("#fx-err")).to_have_text("")
    expect(page.locator("#fx-est")).to_contain_text("Fox about here")
    expect(page.locator("#fx-plot path")).to_have_count(1)
    page.click("#fx-stop")
    page.locator("#fx-readings button[data-forget='0']").click()
    expect(page.locator("#fx-readings tr")).to_have_count(2)
