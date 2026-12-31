"""The GPS against the saved position: nothing is sent while they contradict each other.

Positions are towns and well-known places, and the fixes are made up: files as sdrbox
writes them. No radio and no GPS receiver took part.
"""

import datetime
import json
import threading
import time
from types import SimpleNamespace

import pytest

from sdrdsp import bands, boxpaths, gpsfix, site, txplan
from sdrdsp.countries import report
from sdrdsp.countries.where import locate

GENEVA = (46.204, 6.143)
ANNEMASSE = (46.194, 6.235)  # France, a kilometre from Geneva
COMO = (45.808, 9.085)
CHIASSO = (45.8325, 9.0320)  # Switzerland, close to the border of Italy
SAN_FRANCISCO = (37.77, -122.42)
NEW_YORK = (40.71, -74.0)
EDINBURGH = (55.95, -3.19)
LONDON = (51.5, -0.12)
DAY = 86400.0


@pytest.fixture(autouse=True)
def box(monkeypatch, tmp_path):
    """A box of its own: no position, fix or band file of this computer."""
    for name in ("SDRBOX_LAT", "SDRBOX_LON", "SDRDSP_TX_BANDS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(tmp_path / "location.yaml"))
    monkeypatch.setenv("SDRBOX_STATIONS", str(tmp_path / "stations.yaml"))
    monkeypatch.setattr(bands, "SYSTEM_BANDS_FILE", tmp_path / "none.toml")
    monkeypatch.setattr(bands, "REPO_BANDS_FILE", tmp_path / "none.toml")
    return tmp_path


def stand(at):
    """Save a position as the dashboard does: whole at once, also for one who reads meanwhile."""
    path = site.dashboard_file()
    new = path.with_name("location.new")
    new.write_text(f"lat: {at[0]}\nlon: {at[1]}\n")
    boxpaths.replace(new, path)


def fix(at, age=60.0, **more):
    """Save a fix as the GPS panel does: whole at once, also for one who reads meanwhile."""
    doc = {"lat": at[0], "lon": at[1], "time": time.time() - age, "spread_m": 6.0, **more}
    path = gpsfix.fix_file()
    new = path.with_name("gps-fix.new")
    new.write_text(json.dumps(doc))
    boxpaths.replace(new, path)
    return doc


def dismiss(about, saved, age=0.0, **more):
    doc = {"who": "192.0.2.7", "time": time.time() - age, "fix": about, "saved": saved, **more}
    gpsfix.dismissed_file().write_text(json.dumps(doc))


def refused(licence="CH-HB9"):
    try:
        bands.limits(licence)
    except bands.GpsElsewhere as exc:
        assert str(exc) == exc.gps["refused"]
        return str(exc)
    return None


# -- when a fix contradicts the saved position ------------------------------------------


def test_no_fix_changes_nothing():
    stand(GENEVA)
    held = bands.limits("CH-HB9")
    assert held.gps is None and held.where.code == "CH"
    assert txplan.summary("hackrf", 432.5e6, "cw", "HB9XYZ")["on_air"] == "HB9XYZ"


def test_a_fix_in_the_country_of_the_saved_position():
    stand(GENEVA)
    fix((47.37, 8.54))  # Zurich: another place, the same rules
    gps = bands.limits("CH-HB9").gps
    assert not gps["elsewhere"] and gps["refused"] is None and gps["until"] is None
    stand(ANNEMASSE)
    fix(ANNEMASSE)
    assert txplan.summary("hackrf", 432.5e6, "cw", "HB9XYZ")["on_air"] == "F/HB9XYZ"


def test_a_fix_in_another_country_refuses_with_both_ways_out():
    stand(GENEVA)
    doc = fix(COMO)
    why = refused()
    assert "the GPS puts the box in Italy" in why and "saved position is in Switzerland" in why
    assert "231 km away" in why and time.strftime("%Y-%m-%d", time.gmtime(doc["time"])) in why
    assert "save the right position" in why and "dismiss the GPS position" in why
    stand(COMO)  # corrected
    assert refused() is None
    assert txplan.summary("hackrf", 432.5e6, "cw", "HB9XYZ")["on_air"] == "I/HB9XYZ"
    stand(GENEVA)
    fix(GENEVA)  # or a newer fix agrees
    assert refused() is None


def test_abroad_the_fix_at_home_contradicts_as_well():
    stand(COMO)
    fix(GENEVA)
    assert "in Switzerland" in refused()


def test_without_a_saved_position_the_box_takes_itself_to_be_at_home():
    fix(GENEVA)
    assert refused() is None
    fix(ANNEMASSE)
    assert "no position is saved, which stands for home in Switzerland" in refused()
    fix((18.46, -66.10))  # Puerto Rico has the rules of the USA
    assert refused("US-EXTRA") is None


def test_a_fix_at_sea_and_a_saved_position_at_sea():
    stand(GENEVA)
    fix((40.0, -40.0))
    assert "the GPS puts the box at sea" in refused()
    stand((40.0, -40.0))
    with pytest.raises(bands.TxNotAllowed, match="the saved position is at sea"):
        bands.limits("CH-HB9")  # refused as ever
    fix(GENEVA)
    assert "its saved position is at sea" in refused()


def test_a_country_without_rules_is_elsewhere_too():
    stand(GENEVA)
    fix((47.141, 9.521))
    assert "in Liechtenstein" in refused()
    stand((35.68, 139.69))
    fix(GENEVA)
    assert "its saved position is in Japan" in refused()  # the way out is to correct it


# -- near a border -------------------------------------------------------------------------


def shifted(at, code, km):
    """A place `km` beyond the border of `code`, seen from `at`."""
    import math

    b = next(b for b in locate(*at).borders if b.code == code)
    turn, far = math.radians(b.bearing), b.km + km
    lat = at[0] + far * math.cos(turn) / 111.195
    return lat, at[1] + far * math.sin(turn) / (111.195 * math.cos(math.radians(lat)))


def test_a_fix_too_near_the_border_to_tell_contradicts_neither_side():
    stand(CHIASSO)
    over = shifted(CHIASSO, "IT", 0.2)
    assert locate(*over).code == "IT"
    fix(over)
    assert refused() is None
    fix(shifted(CHIASSO, "IT", 0.6))
    assert "in Italy" in refused()


def test_a_fix_that_spreads_is_less_exact_up_to_a_limit():
    stand(CHIASSO)
    fix(shifted(CHIASSO, "IT", 0.6), spread_m=900.0)
    assert refused() is None
    fix(COMO, spread_m=float(10**9))
    assert refused() is None  # 4 km: within the largest margin
    fix((45.46, 9.19), spread_m=float(10**9))  # Milan is not, however bad the fix
    assert "in Italy" in refused()


def test_on_the_border_the_fix_must_fit_the_country_the_box_takes_itself_to_be_in():
    """Both countries' rules count there, but the call is that of one."""
    line = shifted(GENEVA, "FR", -0.03)
    stand(line)
    assert locate(*line).code == "CH" and locate(*line).also == ("FR",)
    fix(line)
    assert refused() is None
    fix(ANNEMASSE)
    assert "in France" in refused()


# -- parts of a country with another prefix ---------------------------------------------------


def test_another_district_or_part_with_another_prefix():
    stand(SAN_FRANCISCO)
    fix((34.05, -118.24))  # Los Angeles: W6 as well
    assert refused() is None
    fix(NEW_YORK)
    why = refused()
    assert "in New York" in why and "saved position is in California" in why
    assert refused("US-EXTRA") is None  # at home the call has no prefix
    stand(LONDON)
    fix(EDINBURGH)
    assert "in Scotland" in refused()
    stand((38.955, -119.945))  # by Lake Tahoe W6 and W7 both fit
    fix((39.53, -119.81))  # Reno, W7
    assert refused() is None


# -- how old, and broken files ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("age", "counts"),
    [(0, True), (6.9 * DAY, True), (7.1 * DAY, False), (400 * DAY, False), (-3 * DAY, True)],
)
def test_how_old_a_fix_may_be(age, counts):
    stand(GENEVA)
    fix(COMO, age=age)
    assert (refused() is not None) is counts
    gps = bands.gps_verdict("CH-HB9", GENEVA, locate(*GENEVA))
    assert gps["elsewhere"] and gps["counts"] is counts  # the panel still shows an old one
    assert (gps["until"] == gps["time"] + 7 * DAY) if counts else gps["until"] is None


def test_a_clock_that_jumps_does_not_make_a_fix_old(monkeypatch):
    """A Raspberry Pi has no battery: switched off for three weeks and carried to Italy, it
    starts with the old date and takes its first fix. Then a time source sets the clock."""
    boot, up = gpsfix.uptime()
    if not boot:
        pytest.skip("only Linux says how long it has been on")
    stand(GENEVA)
    doc = fix(COMO, age=21 * DAY, boot=boot, up=up)
    assert "in Italy" in refused()
    gps = bands.gps_verdict("CH-HB9", GENEVA, locate(*GENEVA))
    assert gps["counts"] and gps["until"] == pytest.approx(time.time() + 7 * DAY, abs=30)
    dismiss(doc, GENEVA)
    assert refused() is None
    gpsfix.dismissed_file().unlink()
    fix(COMO, age=21 * DAY, boot="another start", up=up)  # then only the clock can tell
    assert refused() is None
    fix(COMO, age=21 * DAY, boot=boot, up=up)
    monkeypatch.setattr(gpsfix, "uptime", lambda: (boot, up + 7.1 * DAY))
    assert refused() is None  # a week of running later it is old by both


@pytest.mark.parametrize(
    "run",
    [{"boot": 3, "up": 1}, {"boot": "x"}, {"up": "y"}, {"up": None}, {"boot": "x", "up": 10**400},
     {"spread_m": 10**400}],
)  # fmt: skip
def test_without_the_time_since_the_start_the_clock_decides(run):
    stand(GENEVA)
    fix(COMO, **run)
    assert "in Italy" in refused()
    fix(COMO, age=8 * DAY, **run)
    assert refused() is None


@pytest.mark.parametrize(
    "text",
    [
        "", "{", "[]", "null", "{}", '{"lat": 45.8, "lon": 9.0}', '{"lat": "45", "lon": 9, "time": 1}',
        '{"lat": 95, "lon": 9, "time": 1}', '{"lat": NaN, "lon": 9, "time": 1}',
        '{"lat": 45, "lon": 9, "time": true}', '{"lat": 45, "lon": 9, "time": Infinity}',
        '{"lat": 45.8, "lon": 9, "time": 1e300}', '{"lat": 45.8, "lon": 9, "time": -1e300}',
        '{"lat": 45.8, "lon": 9, "time": 1' + "0" * 400 + "}",
        '{"lat": 1' + "0" * 400 + ', "lon": 9, "time": 1}',
        '{"lat": 45, "lon": 9, "time": 1, "x": "' + "y" * gpsfix.MAX_BYTES + '"}',
    ],
)  # fmt: skip
def test_a_fix_that_cannot_be_read_stops_transmitting(text):
    stand(GENEVA)
    gpsfix.fix_file().write_text(text)
    with pytest.raises(bands.TxNotAllowed, match="cannot read the GPS position"):
        bands.load_tx_bands()


def test_a_folder_in_place_of_the_file_stops_transmitting():
    stand(GENEVA)
    gpsfix.fix_file().mkdir()
    with pytest.raises(bands.TxNotAllowed, match="cannot read the GPS position"):
        bands.load_tx_bands()


# -- the dismissal ------------------------------------------------------------------------------


def test_a_dismissed_fix_no_longer_counts():
    stand(GENEVA)
    doc = fix(COMO)
    dismiss(doc, GENEVA)
    gps = bands.limits("CH-HB9").gps
    assert gps["elsewhere"] and gps["refused"] is None
    assert gps["dismissed"]["who"] == "192.0.2.7" and gps["until"] == doc["time"] + 7 * DAY
    assert txplan.summary("hackrf", 432.5e6, "cw", "HB9XYZ")["on_air"] == "HB9XYZ"


def test_a_dismissal_ends_when_the_gps_moves():
    stand(GENEVA)
    dismiss(fix(COMO, age=3600), GENEVA)
    fix((COMO[0] + 0.009, COMO[1]))  # a kilometre away: the same place, a newer fix
    gps = bands.limits("CH-HB9").gps
    assert gps["dismissed"] and gps["until"] == pytest.approx(time.time() + DAY, abs=30)
    fix((COMO[0] - 0.03, COMO[1]))  # 3 km
    assert "in Italy" in refused()
    fix(ANNEMASSE)
    assert "in France" in refused()


def test_a_dismissal_does_not_reach_across_a_border():
    """Less than 2 km away, but in another country than the one that was dismissed."""
    stand(LONDON)
    dismiss(fix(CHIASSO, age=60), LONDON)
    assert refused() is None
    fix(shifted(CHIASSO, "IT", 0.6))
    assert "in Italy" in refused()


@pytest.mark.parametrize("age", [1.01 * DAY, 30 * DAY, -60.0])
def test_a_dismissal_covers_later_fixes_for_a_day(age):
    stand(GENEVA)
    old = {"lat": COMO[0], "lon": COMO[1], "time": time.time() - 2 * DAY, "spread_m": 6.0}
    fix(COMO)
    dismiss(old, GENEVA, age=0.9 * DAY)
    assert refused() is None
    dismiss(old, GENEVA, age=age)  # over, or from a clock that has been set back since
    assert "in Italy" in refused()


@pytest.mark.parametrize("now_at", [(46.21, 6.14), ANNEMASSE, None])
def test_a_dismissal_ends_with_the_saved_position_it_was_for(now_at):
    stand(GENEVA)
    dismiss(fix(COMO), GENEVA)
    assert refused() is None
    if now_at:
        stand(now_at)
    else:
        site.dashboard_file().unlink()
    assert "in Italy" in refused()


def test_a_dismissal_without_a_saved_position():
    dismiss(fix(COMO), None)
    assert refused() is None
    stand(GENEVA)
    assert refused()


@pytest.mark.parametrize(
    "text",
    [
        "",
        "{",
        "[]",
        "{}",
        "null",
        '{"time": 1}',
        '{"fix": 3, "time": 1, "saved": [1, 2]}',
        '{"fix": {"lat": 45.8, "lon": 9, "time": 1' + "0" * 400 + '}, "time": 1, "saved": [1, 2]}',
    ],
)
def test_a_dismissal_that_cannot_be_read_dismisses_nothing(text):  # fmt: skip
    stand(GENEVA)
    fix(COMO)
    gpsfix.dismissed_file().write_text(text)
    assert "in Italy" in refused()


@pytest.mark.parametrize("bad", [{"saved": [46.2]}, {"saved": "x"}, {"time": None}, {"fix": {}}])
def test_a_dismissal_with_a_part_missing_dismisses_nothing(bad):
    stand(GENEVA)
    dismiss(fix(COMO), GENEVA)
    doc = json.loads(gpsfix.dismissed_file().read_text())
    gpsfix.dismissed_file().write_text(json.dumps({**doc, **bad}))
    assert "in Italy" in refused()


# -- every way to transmit --------------------------------------------------------------------------


def run(capsys, *argv):
    from sdrdsp.__main__ import main

    code = 0
    try:
        main(list(argv))
    except SystemExit as exc:
        code = exc.code
    got = capsys.readouterr()
    return code, got.out, got.err


TX = ("tx-test", "hackrf", "432.5M", "cw", "--callsign", "HB9XYZ")


def test_the_command_line_refuses(capsys):
    stand(GENEVA)
    fix(COMO)
    code, out, _ = run(capsys, *TX, "--check")
    assert code == 3 and "the GPS puts the box in Italy" in json.loads(out)["refused"]
    code, _, _ = run(capsys, *TX, "--dummy-load", "--no-guard")
    assert code.startswith("refused: the GPS puts the box in Italy")
    code, out, err = run(capsys, "tx-bands")
    doc = json.loads(out)
    assert code == 3 and "bands" not in doc and doc["gps"]["country"] == "IT"
    assert doc["refused"] == doc["gps"]["refused"] and "refused: the GPS" in err
    code, out, _ = run(capsys, "country")
    assert not code and "No transmitting now: the GPS puts the box in Italy" in out
    fix(GENEVA)
    code, out, _ = run(capsys, "tx-bands")
    assert not code and json.loads(out)["gps"]["elsewhere"] is False
    code, out, _ = run(capsys, *TX, "--check")
    assert not code and json.loads(out)["ok"]


@pytest.mark.parametrize("tx", [None, "hackrf"])
def test_a_gadget_refuses(tmp_path, monkeypatch, tx):
    np = pytest.importorskip("numpy")
    from sdrdsp.gadgets import txpath

    monkeypatch.setattr(txpath, "transmit", lambda *_a: pytest.fail("on the air"))
    monkeypatch.setattr(txpath, "dry_run", lambda *_a: "written")
    args = SimpleNamespace(callsign="HB9XYZ", freq_hz=433.4e6, out=str(tmp_path / "x"), tx=tx)
    stand(GENEVA)
    fix(COMO)
    with pytest.raises(txpath.GadgetError, match="refused: the GPS puts the box in Italy"):
        txpath.send(args, np.zeros(480, np.complex64), 10e3, True, "test")


def test_a_check_with_a_plain_list_of_bands_refuses_as_well():
    stand(GENEVA)
    fix(COMO)
    with pytest.raises(bands.TxNotAllowed, match="the GPS puts the box"):
        bands.check_tx(145e6, 144.9e6, 500, (bands.Band("2 m", 144e6, 146e6),))


def test_the_report_for_the_panel():
    stand(GENEVA)
    fix(COMO)
    doc = report.here_json(*GENEVA, gps=True)
    assert doc["allowed"] and doc["gps"]["refused"]  # what the country allows, and why not now
    assert report.here_json(*COMO)["gps"] is None  # asked about a place, not about the box


# -- a fix that comes in while something is on the air ------------------------------------------------


class Radio:
    """A flowgraph that runs until it is stopped, or for `seconds`."""

    def __init__(self, seconds=20.0):
        self.seconds, self.ended, self.stops = seconds, threading.Event(), 0

    def stop(self):
        self.stops += 1
        self.ended.set()

    def start(self):
        pass

    def wait(self):
        self.ended.wait(self.seconds)

    def run(self):
        self.wait()


def test_a_fix_elsewhere_stops_what_is_on_the_air(capsys):
    stand(GENEVA)
    fix(GENEVA)
    radio = Radio()
    threading.Timer(0.2, lambda: fix(COMO)).start()
    began = time.monotonic()
    with gpsfix.watched(radio.stop, bands.load_tx_bands, every=0.02) as moved:
        radio.run()
    assert radio.stops and time.monotonic() - began < 10
    assert "the GPS puts the box in Italy" in moved[0]
    assert "stopping: the GPS" in capsys.readouterr().err


def test_a_fix_that_agrees_does_not_stop_it():
    stand(GENEVA)
    radio = Radio(seconds=0.4)
    threading.Timer(0.1, lambda: fix((47.37, 8.54))).start()
    with gpsfix.watched(radio.stop, bands.load_tx_bands, every=0.02) as moved:
        radio.run()
    assert not moved and not radio.stops


@pytest.mark.parametrize("then", [COMO, (47.37, 8.54), None])
def test_another_saved_position_stops_it(then):
    """The call and the limits on the air were made for the place saved at the start."""
    stand(GENEVA)
    radio = Radio()

    def move():
        stand(then) if then else site.dashboard_file().unlink()

    threading.Timer(0.1, move).start()
    with gpsfix.watched(radio.stop, bands.load_tx_bands, every=0.02) as moved:
        radio.run()
    assert radio.stops and "the saved position has changed" in moved[0]


def test_saving_the_same_position_again_does_not_stop_it():
    stand(GENEVA)
    radio = Radio(seconds=0.4)
    threading.Timer(0.1, lambda: stand(GENEVA)).start()
    with gpsfix.watched(radio.stop, bands.load_tx_bands, every=0.02) as moved:
        radio.run()
    assert not moved and not radio.stops


def test_a_check_that_fails_stops_it_too():
    """Also when the answer is an error that nobody thought of."""

    def broken():
        raise RuntimeError

    radio = Radio()
    with gpsfix.watched(radio.stop, broken, every=0.02) as moved:
        radio.run()
    assert moved == ["RuntimeError"]


def test_limits_that_change_in_the_middle_stop_it(monkeypatch):
    """A limit with a date begins or ends at a full hour: then the whole check runs again."""
    from sdrdsp.countries import dates

    stand((48.85, 2.35))  # Paris: 1258 to 1296 MHz are for 20 mW from 27 June 2028
    now = [datetime.datetime(2028, 6, 26, 9, 59, 59, tzinfo=datetime.UTC).timestamp()]
    monkeypatch.setattr(dates, "synchronised", lambda: True)
    monkeypatch.setattr(gpsfix.time, "time", lambda: now[0])
    asked, radio = [], Radio()

    def check():
        asked.append(now[0])
        txplan.allowed_now(1290e6, 1289.9e6, 500.0, ("cw",))()
        if len(asked) == 2:
            raise bands.TxNotAllowed("not from today")

    threading.Timer(0.2, lambda: now.__setitem__(0, now[0] + 1)).start()
    with gpsfix.watched(radio.stop, check, every=0.02) as moved:
        radio.run()
    assert radio.stops and moved == ["not from today"] and len(asked) == 2


def test_it_is_stopped_again_when_the_first_stop_came_too_early():
    radio = Radio()

    def early():
        radio.stops += 1
        if radio.stops > 3:
            radio.ended.set()

    def no():
        raise ValueError("no")

    with gpsfix.watched(early, no, every=0.02):
        radio.run()
    assert radio.stops > 3


class Sink:
    def __getattr__(self, _name):
        return lambda *_args: None


def test_tx_test_stops_in_the_middle(monkeypatch):
    from sdrdsp import __main__ as cli

    monkeypatch.setattr(cli.signal, "signal", lambda *_args: None)  # not for the test run itself
    stand(GENEVA)
    fix(GENEVA)
    monkeypatch.setattr(gpsfix.watched.__wrapped__, "__defaults__", (0.02,))
    radio = Radio()
    radio.connect = lambda *_args: None
    args = SimpleNamespace(allow_amp=False, setting=None, max_seconds=30.0, mode="cw")
    plan = {"freq": 432.5e6, "lo": 432.4e6, "occupied_bw": 500.0, "ppm": 20, "tx_rate": 2e6,
            "seconds": 20.0}  # fmt: skip
    spec = SimpleNamespace(kind="hackrf", soapy_args=lambda: "driver=hackrf")
    soapy = SimpleNamespace(sink=lambda *_args: Sink())
    threading.Timer(0.3, lambda: fix(COMO)).start()
    with pytest.raises(SystemExit, match="stopped: the GPS puts the box in Italy"):
        cli._transmit(args, spec, radio, None, plan, 0, soapy, GENEVA)
    assert radio.stops


def test_a_gadget_stops_in_the_middle_and_ends_the_guard(monkeypatch):
    pytest.importorskip("numpy")
    from sdrdsp import txguard
    from sdrdsp.gadgets import txpath

    stand(GENEVA)
    fix(GENEVA)
    monkeypatch.setattr(gpsfix.watched.__wrapped__, "__defaults__", (0.02,))
    radio, ended = Radio(), []
    radio.connect = lambda *_args: None
    fake = SimpleNamespace(
        gr=SimpleNamespace(top_block=lambda _name: radio),
        soapy=SimpleNamespace(sink=lambda *_args: Sink()),
    )
    monkeypatch.setitem(__import__("sys").modules, "gnuradio", fake)
    monkeypatch.setattr(txpath, "tx_baseband", lambda *_args: None)
    monkeypatch.setattr(txguard, "begin", lambda *_args, **_kw: {})
    monkeypatch.setattr(txguard, "end", ended.append)
    args = SimpleNamespace(tx="hackrf", dummy_load=True, gain=None, no_guard=False, sdrbox="x")
    plan = txpath.plan(433.4e6, 12.5e3, 20.0)
    threading.Timer(0.3, lambda: fix(COMO)).start()
    with pytest.raises(txpath.GadgetError, match="stopped: the GPS puts the box in Italy"):
        txpath.transmit(args, None, plan, GENEVA)
    assert radio.stops and ended == ["x"]


def test_a_move_between_the_check_and_the_start_sends_nothing(monkeypatch):
    """The guard can take a while to pause the receivers. What was checked in Geneva must
    not go out in Italy, where 439 MHz is closed and the call needs a prefix."""
    gnuradio = pytest.importorskip("gnuradio")
    from gnuradio import blocks, gr
    from sdrdsp import __main__ as cli
    from sdrdsp import txguard

    class Hackrf(gr.hier_block2):
        def __init__(self, *_args):
            one = gr.io_signature(1, 1, gr.sizeof_gr_complex)
            super().__init__("hackrf", one, gr.io_signature(0, 0, 0))
            self.connect(self, blocks.null_sink(gr.sizeof_gr_complex))
            self.set_sample_rate = self.set_frequency = self.set_gain = lambda *_args: None

    def begin(*_args, **_kw):
        stand(COMO)
        return {}

    stand(GENEVA)
    sent, ended = [], []
    monkeypatch.setattr(gnuradio, "soapy", SimpleNamespace(sink=Hackrf), raising=False)
    monkeypatch.setattr(txguard, "begin", begin)
    monkeypatch.setattr(txguard, "end", lambda url: ended.append(url) or {})
    monkeypatch.setattr(cli, "_run", lambda *_args, **_kw: sent.append("on the air"))
    argv = ["tx-test", "hackrf", "439M", "cw", "--callsign", "HB9XYZ", "--dummy-load"]
    with pytest.raises(SystemExit, match="the saved position has changed"):
        cli.main(argv)
    assert not sent and ended


def test_a_gadget_does_not_start_after_a_move_either(monkeypatch, tmp_path):
    numpy = pytest.importorskip("numpy")
    from sdrdsp.gadgets import txpath

    seen = []
    monkeypatch.setattr(txpath, "transmit", lambda _args, _iq, _plan, began: seen.append(began))
    monkeypatch.setattr(txpath, "with_id", lambda iq, *_args: stand(COMO) or iq)
    stand(GENEVA)
    args = SimpleNamespace(callsign="HB9XYZ", freq_hz=433.4e6, tx="hackrf", out=str(tmp_path))
    txpath.send(args, numpy.zeros(480, numpy.complex64), 12.5e3, True, "test")
    assert seen == [GENEVA]


def test_nothing_starts_when_the_first_look_says_no():
    stand(GENEVA)
    fix(COMO)
    with gpsfix.watched(lambda: None, bands.load_tx_bands, began=GENEVA) as moved:
        assert "in Italy" in moved[0]  # before the caller has sent anything
    with gpsfix.watched(lambda: None, lambda: None, began=COMO) as moved:
        assert "has changed" in moved[0]
