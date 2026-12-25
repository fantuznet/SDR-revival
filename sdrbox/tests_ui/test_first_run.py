"""The dashboard of a box without radios (static/firstrun.js) in a real browser.

The page, the server, the request file and the setup wizard are the real ones.
Only systemd is played by the test: it runs the wizard when the request file
appears and restarts the server when the wizard asks for it."""

import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from test_dashboard import free_port

playwright = pytest.importorskip("playwright.sync_api")
expect = playwright.expect

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "stations.yaml"

# `sdrbox` with a box's paths moved to a folder, and radios read from a file at
# every look, so that the test can plug one in.
BOX = """
import sys, yaml
from pathlib import Path
from sdrbox import cli, config, firstrun, wizard
from sdrbox.inventory import Device

box = Path(sys.argv[1])
config.DEFAULT_PATH = box / "stations.yaml"
wizard.PRISTINE, wizard.MARKER = box / "pristine.yaml", box / ".configured"
firstrun.REQUEST_FILE, firstrun.REQUEST_UNIT = box / "find-radios", box / "unit.path"

class Radios:
    def enumerate(self):
        return [Device.from_kwargs(d) for d in yaml.safe_load((box / "radios.yaml").read_text())]

cli.make_backend = lambda *a, **kw: Radios()
sys.exit(cli.main(["--config", str(config.DEFAULT_PATH), *sys.argv[2:]]))
"""


class Box:
    def __init__(self, tmp: Path):
        self.dir, self.port, self.proc = tmp, free_port(), None
        for name in ("stations.yaml", "pristine.yaml"):
            (tmp / name).write_text(EXAMPLE.read_text())
        (tmp / "unit.path").write_text("")
        (tmp / "radios.yaml").write_text("[]\n")
        self.url = f"http://127.0.0.1:{self.port}/"

    def command(self, *args):
        return [sys.executable, "-c", BOX, str(self.dir), *args]

    def start(self):
        d = self.dir
        # A set-up box with an ADS-B station would start readsb: --no-autostart.
        serve = ["serve", "--host", "127.0.0.1", "--port", str(self.port), "--no-autostart"]
        serve += ["--token-file", str(d / "no-token"), "--no-store", "--data-dir", str(d / "data")]
        # Space weather from files: a test asks nothing of the Internet.
        weather = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "spacewx"
        serve += ["--spacewx-dir", str(d / "spacewx"), "--spacewx-from-dir", str(weather)]
        with (d / "server.log").open("a") as log:
            self.proc = subprocess.Popen(self.command(*serve), stdout=log, stderr=log)
        for _ in range(150):
            try:
                urllib.request.urlopen(self.url, timeout=2).close()
                return
            except OSError:
                time.sleep(0.2)
        raise AssertionError((d / "server.log").read_text())

    def stop(self):
        self.proc.terminate()
        self.proc.wait(timeout=30)

    def systemd(self):
        """What sdrbox-find-radios.path and sdrbox-firstboot.service do."""
        for _ in range(100):
            if (self.dir / "find-radios").exists():
                break
            time.sleep(0.1)
        # The wizard's own systemctl calls find none here; restart as it asks.
        env = {**os.environ, "PATH": str(self.dir)}
        setup = ["setup", "--firstboot", "--marker", str(self.dir / ".configured")]
        setup += ["--pristine", str(self.dir / "pristine.yaml"), "--profile", "full"]
        subprocess.run(self.command(*setup), env=env, check=True, capture_output=True, timeout=60)
        self.stop()
        self.start()


@pytest.fixture
def box(tmp_path):
    b = Box(tmp_path)
    b.start()
    yield b
    b.stop()


def test_find_radios_sets_the_box_up(box):
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("SDRBOX_CHROMIUM") or None)
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(box.url)
        card = page.locator("#fr-card")
        expect(card).to_contain_text("No radios found yet")
        expect(page.locator("#summary")).to_contain_text("0/0 receivers")

        # The touch screen says where to go.
        kiosk = browser.new_page()
        kiosk.goto(box.url + "kiosk")
        expect(kiosk.locator("#receivers")).to_contain_text("press Find radios on the dashboard")
        kiosk.close()

        page.click("#fr-find")
        expect(page.locator("#fr-say")).to_contain_text("No radio answered")
        expect(page.locator("#fr-find")).to_be_enabled()

        radio = "- {driver: airspy, serial: a74068c8, label: AirSpy One}\n"
        (box.dir / "radios.yaml").write_text(radio)
        page.click("#fr-find")
        expect(page.locator("#fr-say")).to_contain_text("Found AirSpy One. Setting the box up")
        box.systemd()
        # The page loads itself again, now with the radio and without the card.
        expect(page.locator("#devices .card b").first).to_have_text("airspy", timeout=30000)
        expect(card).to_have_count(0)
        expect(page.locator("#summary")).to_contain_text("1/1 receivers")
        # Panels that polled while the server restarted report just that.
        assert [e for e in errors if e != "Failed to fetch"] == []
        browser.close()
