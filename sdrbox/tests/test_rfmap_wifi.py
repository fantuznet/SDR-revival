"""RF map: this box's own WiFi card, WiGLE from the panel, the registers."""

import json
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sdrbox import rfmap, wificount, wigle

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(__file__).resolve().parent / "data"
CSRF = {"X-Sdrbox": "1"}
NMCLI = (
    "00\\:00\\:5e\\:00\\:00\\:01:2412 MHz:70\n"
    "00\\:00\\:5e\\:00\\:00\\:02:5180 MHz:55\n"
    "00\\:00\\:5E\\:00\\:00\\:02:5180 MHz:50\n"
    "\n"
    "garbage\n"
)
IW = """BSS 00:00:5e:00:00:01(on wlan0) -- associated
\tfreq: 2412.0
\tSSID: made-up
BSS 00:00:5e:00:00:03(on wlan0)
\tfreq: 5180.0
"""


@pytest.fixture(autouse=True)
def _helper(monkeypatch, tmp_path):
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(ROOT))
    monkeypatch.setenv("SDRBOX_WIGLE_FILE", str(tmp_path / "wigle.json"))


def app(tmp_path, location=(46.5, 7.0), **settings):
    api = FastAPI()
    args = SimpleNamespace(rfmap_dir=str(tmp_path / "rfmap"))
    manager = SimpleNamespace(settings=SimpleNamespace(location=location, **settings))
    ext = rfmap.make_extension(args, None, manager)
    ext.routes(api)
    return ext, TestClient(api)


# --- the card ---------------------------------------------------------------


class Tools:
    """nmcli and iw as the box has them."""

    def __init__(self, card=True, **answers):
        self.answers, self.asked, self.card = answers, [], card

    def which(self, name):
        return f"/usr/bin/{name}" if name in self.answers else None

    def run(self, argv, timeout):
        self.asked.append(argv)
        code, out = self.answers[Path(argv[0]).name]
        return SimpleNamespace(returncode=code, stdout=out, error=None, timed_out=False)

    def cards(self):
        return ["wlan0"] if self.card else []

    def counter(self, **kw):
        return wificount.Counter(run=self.run, which=self.which, cards=self.cards, **kw)


def test_networkmanager_counts_each_network_once():
    tools = Tools(nmcli=(0, NMCLI))
    assert tools.counter().count() == {"networks": 2, "tool": "nmcli", "fresh": True}
    assert tools.asked[0][1:] == ["device", "wifi", "rescan"]
    assert tools.asked[1][-2:] == ["--rescan", "yes"]  # waits for what the card hears now


def refused(answers, says="Error: not authorized to control networking."):
    """nmcli for a user without the right to scan: `list --rescan yes` would show
    the old list and call that a success (wifi_list_rescan_cb in nmcli)."""
    tools = Tools(**answers)
    usual = tools.run

    def run(argv, timeout):
        if argv[-1] == "rescan":
            tools.asked.append(argv)
            return SimpleNamespace(
                returncode=1, stdout="", stderr=says, error=None, timed_out=False
            )
        return usual(argv, timeout)

    tools.run = run
    return tools


def test_the_last_list_is_called_old_when_the_card_may_not_look_again():
    tools = refused({"nmcli": (0, NMCLI)})
    assert tools.counter().count() == {"networks": 2, "tool": "nmcli", "fresh": False}
    assert tools.asked[1][-2:] == ["--rescan", "no"]


@pytest.mark.parametrize("text", ["", NMCLI.splitlines()[0] + "\n"])
def test_an_old_list_with_only_the_own_network_is_no_count(text):
    with pytest.raises(wificount.WifiError, match="may not ask the card to look again"):
        refused({"nmcli": (0, text)}).counter().count()


def test_a_scan_a_moment_ago_is_fresh():
    for says in (
        "Error: Scanning not allowed immediately following previous scan.",
        "Error: Scanning not allowed while already scanning.",
    ):
        assert refused({"nmcli": (0, NMCLI)}, says).counter().count()["fresh"] is True


def test_iw_is_the_fallback():
    asked = Tools(nmcli=(8, ""), iw=(0, IW)).counter().count()
    assert asked == {"networks": 2, "tool": "iw", "fresh": True}


def test_iw_names_every_network_on_one_line_of_its_own():
    """tests/data/iw: iw's own print functions (6.7 and 6.17 write the same) on made-up networks:
    hidden ones, one on 6 GHz, and names that look like a line of iw."""
    text = (DATA / "iw/scan.txt").read_text()
    assert Tools(iw=(0, text)).counter().count()["networks"] == 6


def test_a_block_of_flats_full_of_wifi_7_is_not_too_much():
    # A network with every capability set takes iw 12 kB; the kernel keeps 1000.
    code = "for i in range(600): print(f'BSS 00:00:5e:00:{i >> 8:02x}:{i & 255:02x}(on wlan0)' + ' ' * 12_000)"  # fmt: skip
    counter = Tools(iw=None).counter()
    counter._run = lambda argv, timeout: wificount._run([sys.executable, "-c", code], timeout)
    assert counter.count()["networks"] == 600


def dual(card="wiphy 0", phy=None, nmcli=None):
    """A counter whose iw and nmcli also describe the card."""
    phy = phy or (DATA / "iw/phy.txt").read_text()
    answers = {"iw": IW} | ({"nmcli": NMCLI} if nmcli is not None else {})
    tools = Tools(**answers)

    def run(argv, timeout):
        tools.asked.append(argv)
        out = answers[Path(argv[0]).name]
        if argv[1:] == ["dev", "wlan0", "info"]:
            out = f"Interface wlan0\n\tifindex 3\n\ttype managed\n\t{card}\n"
        if argv[1:] == ["phy#0", "info"]:
            out = phy
        if argv[1:] == ["-t", "-f", "WIFI-PROPERTIES", "device", "show", "wlan0"]:
            out = nmcli
        return SimpleNamespace(returncode=0, stdout=out, error=None, timed_out=False)

    tools.run = run
    return tools.counter()


@pytest.mark.parametrize("nmcli", [None, ""])
def test_the_count_names_the_bands_that_the_card_hears(nmcli):
    assert dual(nmcli=nmcli).count()["bands"] == ["2.4", "5", "6"]
    b43 = "Wiphy phy0\n\tBand 1:\n\t\tFrequencies:\n\t\t\t* 2412 MHz [1] (20.0 dBm)\n"  # older iw
    assert dual(phy=b43, nmcli=nmcli).count()["bands"] == ["2.4"]
    closed = b43 + "\t\t\t* 5180.0 MHz [36] (disabled)\n"  # by the rules of the country
    assert dual(phy=closed, nmcli=nmcli).count()["bands"] == ["2.4"]


def test_networkmanager_names_the_bands_without_iw():
    says = "WIFI-PROPERTIES.WEP:yes\nWIFI-PROPERTIES.2GHZ:yes\nWIFI-PROPERTIES.5GHZ:{}\n"
    assert dual(card="", nmcli=says.format("yes")).count()["bands"] == ["2.4", "5"]
    assert dual(card="", nmcli=says.format("no")).count()["bands"] == ["2.4"]
    assert "bands" not in dual(card="", nmcli="").count()  # not known: nothing is claimed


def test_iw_may_only_show_what_the_kernel_still_knows():
    """It forgets a network after half a minute, except the one it is connected to."""
    tools = Tools(iw=(0, IW))
    usual = tools.run
    tools.run = lambda argv, timeout: (
        SimpleNamespace(returncode=255, stdout="", error=None, timed_out=False)
        if argv[-1] == "scan"
        else usual(argv, timeout)
    )
    assert tools.counter().count() == {"networks": 2, "tool": "iw", "fresh": True}
    for text in ("", IW.split("BSS 00:00:5e:00:00:03")[0]):
        tools.answers["iw"] = (0, text)
        with pytest.raises(wificount.WifiError, match="may not ask the card to look again"):
            tools.counter().count()


@pytest.mark.parametrize(
    ("tools", "kw", "why"),
    [
        (Tools(card=False, iw=(0, IW)), {}, "no WiFi card"),
        (Tools(), {}, "nmcli or iw"),
        (Tools(iw=(0, IW)), {"demo": True}, "simulated"),
    ],
)
def test_why_there_is_no_count(tools, kw, why):
    counter = tools.counter(**kw)
    assert why in counter.unavailable()
    with pytest.raises(wificount.WifiError, match=why):
        counter.count()


def test_a_card_that_does_not_answer_is_not_zero_networks():
    with pytest.raises(wificount.WifiError, match="could not"):
        Tools(nmcli=(8, ""), iw=(255, "")).counter().count()
    # A scan that found no network is a count of none.
    assert Tools(iw=(0, "")).counter().count()["networks"] == 0


def test_the_count_lands_on_the_map_without_identities(tmp_path, monkeypatch):
    ext, c = app(tmp_path)
    ext.wifi = Tools(nmcli=(0, NMCLI)).counter()
    assert c.get("/api/rfmap/wifi").json() == {"available": True, "why": None}
    r = c.post("/api/rfmap/wifi", json={}, headers=CSRF)
    assert r.status_code == 200, r.text
    assert r.json()["heard"] == 2 and r.json()["position"]["source"] == "box"
    assert r.json()["fresh"] is True
    kept = "".join(p.read_text() for p in (tmp_path / "rfmap").glob("*.json"))
    assert json.loads(kept) == [{"lat": 46.5, "lon": 7.0, "count": 2}]
    assert "5e" not in r.text + kept
    there = {"lat": 46.6, "lon": 7.1, "source": "device"}
    assert c.post("/api/rfmap/wifi", json=there, headers=CSRF).json()["imports"] == {"wifi": 2}


def test_a_box_without_a_card_says_so(tmp_path):
    ext, c = app(tmp_path, demo=True)
    assert "simulated" in c.get("/api/rfmap/wifi").json()["why"]
    r = c.post("/api/rfmap/wifi", json={}, headers=CSRF)
    assert r.status_code == 422 and "simulated" in r.json()["detail"]
    ext.wifi = Tools(nmcli=(0, NMCLI)).counter()
    _, nowhere = app(tmp_path, location=None)
    assert nowhere.post("/api/rfmap/wifi", json={"lat": 99, "lon": 1}, headers=CSRF).is_error


# --- WiGLE ------------------------------------------------------------------


def fake_helper(monkeypatch, answer=None):
    calls = []

    def run(argv, timeout, slot=None, env=None, **kw):
        calls.append((argv, env, timeout))
        return answer or {
            "wigle": {"tiles": 9, "asked": 9, "wanted": 9, "networks": 5, "error": None}
        }

    monkeypatch.setattr(rfmap, "sdrdsp_json", run)
    return calls


def test_wigle_token_travels_in_the_environment_and_is_not_kept(tmp_path, monkeypatch):
    calls = fake_helper(monkeypatch)
    _, c = app(tmp_path)
    body = {"lat": 46.5, "lon": 7.0, "radius": "5k", "name": "AIDx", "token": "s3cret"}
    r = c.post("/api/rfmap/wigle", json=body, headers=CSRF)
    assert r.status_code == 200, r.text
    argv, env, _ = calls[0]
    assert argv[0] == "rfmap-wigle" and "s3cret" not in " ".join(argv)
    assert env == {"WIGLE_API_NAME": "AIDx", "WIGLE_API_TOKEN": "s3cret"}
    assert "s3cret" not in r.text and not (tmp_path / "wigle.json").exists()
    assert c.get("/api/rfmap/wigle").json()["saved"] is False
    # The next one needs it again.
    r = c.post("/api/rfmap/wigle", json={"lat": 46.5, "lon": 7.0, "radius": "5k"}, headers=CSRF)
    assert r.status_code == 422 and "token" in r.json()["detail"]


def test_wigle_token_is_remembered_only_when_asked_and_only_for_sdrbox(tmp_path, monkeypatch):
    calls = fake_helper(monkeypatch)
    _, c = app(tmp_path)
    where = {"lat": 46.5, "lon": 7.0, "radius": "5k"}
    first = where | {"name": "AIDx", "token": "s3cret", "remember": True}
    assert c.post("/api/rfmap/wigle", json=first, headers=CSRF).status_code == 200
    path = tmp_path / "wigle.json"
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    state = c.get("/api/rfmap/wigle")
    assert state.json()["saved"] is True and "s3cret" not in state.text
    assert c.post("/api/rfmap/wigle", json=where, headers=CSRF).status_code == 200
    assert calls[1][1]["WIGLE_API_TOKEN"] == "s3cret"
    assert c.delete("/api/rfmap/wigle", headers=CSRF).json()["saved"] is False
    assert not path.exists()


def test_a_rejected_token_is_not_remembered(tmp_path, monkeypatch):
    fake_helper(monkeypatch, {"wigle": {"tiles": 0, "asked": 0, "wanted": 9, "networks": 0,
                                        "error": "WiGLE did not accept this API name or token"}})  # fmt: skip
    _, c = app(tmp_path)
    body = {"lat": 46.5, "lon": 7.0, "radius": "5k", "name": "a", "token": "b", "remember": True}
    r = c.post("/api/rfmap/wigle", json=body, headers=CSRF)
    assert r.status_code == 200 and "did not accept" in r.json()["wigle"]["error"]
    assert not (tmp_path / "wigle.json").exists()


@pytest.mark.parametrize("counts", [{"asked": 0}, {}])
def test_cached_or_older_results_do_not_replace_a_saved_account(tmp_path, monkeypatch, counts):
    summary = {"tiles": 9, "wanted": 9, "networks": 5, "error": None, **counts}
    fake_helper(monkeypatch, {"wigle": summary})
    _, c = app(tmp_path)
    wigle.remember("original", "verified")
    body = {"lat": 46, "lon": 7, "name": "new", "token": "unchecked", "remember": True}
    response = c.post("/api/rfmap/wigle", json=body, headers=CSRF)
    assert response.status_code == 200
    assert "cached" in response.json()["remember_error"]
    assert wigle.saved() == ("original", "verified")


@pytest.mark.parametrize("lat,lon", [("46", 7), (46, {}), (True, 7), (46, False), (None, 7)])
def test_invalid_json_coordinates_are_rejected_before_a_lookup(tmp_path, monkeypatch, lat, lon):
    calls = fake_helper(monkeypatch)
    _, c = app(tmp_path)
    body = {"lat": lat, "lon": lon, "name": "test", "token": "test"}
    response = c.post("/api/rfmap/wigle", json=body, headers=CSRF)
    assert response.status_code == 422
    assert "a spot needs" in response.json()["detail"]
    assert calls == []


@pytest.mark.parametrize("bad", ["a\nb", "x" * 300, 5, "", "   ", "a\x00", "naïve"])
def test_odd_tokens_are_refused_before_anything_runs(tmp_path, monkeypatch, bad):
    calls = fake_helper(monkeypatch)
    _, c = app(tmp_path)
    body = {"lat": 46.5, "lon": 7.0, "radius": "5k", "name": "AIDx", "token": bad}
    assert c.post("/api/rfmap/wigle", json=body, headers=CSRF).status_code == 422
    assert calls == []


def test_a_link_in_place_of_the_token_file_is_not_followed(tmp_path):
    target = tmp_path / "elsewhere"
    target.write_text("{}")
    try:
        (tmp_path / "wigle.json").symlink_to(target)
    except OSError:
        pytest.skip("no links here")
    wigle.remember("AIDx", "s3cret")
    assert target.read_text() == "{}"
    assert wigle.saved() == ("AIDx", "s3cret")


# --- the registers ----------------------------------------------------------


def test_a_register_is_fetched_by_name_only(tmp_path, monkeypatch):
    calls = fake_helper(monkeypatch, {"register": {"id": "ch-broadcast", "sites": 1}})
    _, c = app(tmp_path)
    r = c.post("/api/rfmap/register", json={"id": "ch-broadcast"}, headers=CSRF)
    assert r.status_code == 200 and r.json()["register"]["sites"] == 1
    assert calls[0][0][:2] == ["rfmap-register", "ch-broadcast"]
    assert "46.5" not in " ".join(calls[0][0])  # the box's place is nobody's business
    assert calls[0][2] >= 900  # the French one is 62 MB, on a slow line
    for bad in ("../x", "", None, "--dir"):
        assert c.post("/api/rfmap/register", json={"id": bad}, headers=CSRF).status_code == 422
    assert len(calls) == 1


def test_register_offers_come_with_the_data(tmp_path):
    _, c = app(tmp_path)
    d = c.get("/api/rfmap/data").json()
    here = {
        r["id"]: r["here"] for r in d["registers"]
    }  # the box stands in Switzerland, 25 km from France
    assert here == {
        "ch-broadcast": True,
        "ch-mobile": True,
        "at-broadcast": False,
        "gb-radio": False,
        "fr-transmitters": True,
        "it-broadcast": False,
        "us-broadcast": False,
        "ca-broadcast": False,
        "au-broadcast": False,
    }


def test_one_count_at_a_time():
    tools = Tools(iw=(0, IW))
    counter = tools.counter()
    inner = []

    def nested(argv, timeout):
        with pytest.raises(wificount.WifiError, match="under way"):
            counter.count()
        inner.append(argv)
        return tools.run(argv, timeout)

    counter._run = nested
    assert counter.count()["networks"] == 2 and inner
    assert counter.count()["networks"] == 2  # free again
