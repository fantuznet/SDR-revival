import io
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from helpers import wait_for
from sdrbox.cli import build_parser
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import DeviceBusy, LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor
from sdrbox.web import create_app

from sdrbox import config as cfg
from sdrbox import txguard

RAW = {
    "devices": {
        "rtl": {"match": {"driver": "rtlsdr", "serial": "00000001"}},
        "nesdr": {"match": {"driver": "rtlsdr", "serial": "00000002"}},
        "air": {"match": {"driver": "airspy"}},
        "blade": {"match": {"driver": "bladerf"}},
        "hackrf": {"match": {"driver": "hackrf"}},
    },
    "stations": {
        "adsb": {"device": "rtl", "run": "decoder", "decoder": "readsb", "freq": "1090M"},
        "aprs": {"device": "nesdr", "run": "decoder", "decoder": "direwolf", "freq": "144.8M",
                 "rate": "24k"},
        "vhf": {"device": "blade", "run": "openwebrx", "profiles": ["2m", "70cm"]},
        "multi": {"device": "air", "run": "sdrdsp", "command": "multi",
                  "receivers": "/x.toml", "autostart": False},
        "hfrx": {"device": "air", "run": "openwebrx", "profiles": ["40m"]},
        "explore": {"device": "hackrf", "run": "openwebrx", "profiles": ["70cm"]},
    },
    "tx_guard": {"guard": "5M", "pause": ["hfrx"], "max_seconds": 60},
}  # fmt: skip


def make(raw=RAW):
    conf = cfg.parse(raw)
    m = Manager(
        conf,
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True),
        Supervisor(LeaseManager(), backoff=(0.01,)),
    )
    return m


def test_parse_section():
    g = txguard.parse_section(None)
    assert g.guard == 20_000_000 and g.pause == () and g.max_seconds == 900
    c = cfg.parse(RAW)
    g = txguard.parse_section(RAW["tx_guard"], c.stations)
    assert g == txguard.GuardConfig(5_000_000, ("hfrx",), 60.0)
    for bad, msg in (
        ([], "mapping"),
        ({"x": 1}, "unknown keys"),
        ({"guard": "abc"}, "tx_guard"),
        ({"pause": ["zz"]}, "unknown station"),
        ({"max_seconds": 0}, "positive"),
        ({"max_seconds": "nan"}, "finite"),
        ({"max_seconds": "inf"}, "finite"),
    ):
        with pytest.raises(cfg.ConfigError, match=msg):
            txguard.parse_section(bad, c.stations)


def test_station_ranges():
    c = cfg.parse(RAW)
    r = {n: txguard.station_ranges(s, c) for n, s in c.stations.items()}
    assert r["adsb"] == [(1088_800_000, 1091_200_000)]
    assert r["aprs"] == [(144_788_000, 144_812_000)]
    assert r["vhf"] == [(144_000_000, 146_000_000), (430_000_000, 440_000_000)]
    assert r["multi"] is None
    free = cfg.Station("f", "rtl", "free")
    assert txguard.station_ranges(free, c) == []
    unknown_profile = cfg.Station("o", "rtl", "openwebrx", profiles=("nope",))
    assert txguard.station_ranges(unknown_profile, c) is None
    centred = cfg.Station("s", "rtl", "sdrdsp", freq=145_500_000, rate=2_000_000,
                          extra={"command": "rx", "center": "145M"})  # fmt: skip
    assert txguard.station_ranges(centred, c) == [(144_000_000, 146_000_000)]
    bad_center = cfg.Station("s", "rtl", "sdrdsp", extra={"command": "rx", "center": "x"})
    assert txguard.station_ranges(bad_center, c) is None
    assert txguard.station_ranges(cfg.Station("n", "rtl", "decoder"), c) is None


def test_affected_by_a_2m_transmission():
    c = cfg.parse(RAW)
    g = txguard.parse_section(RAW["tx_guard"], c.stations)
    hit = txguard.affected(c, g, 145_500_000)
    assert set(hit) == {"aprs", "vhf", "multi", "hfrx"}
    assert hit["hfrx"] == "listed under tx_guard: pause"
    assert hit["multi"] == "its band is not known"
    assert "adsb" not in hit  # 1090 MHz is far away


def test_affected_counts_from_the_edges_of_a_wide_transmission():
    # A 10 MS/s playback centred 6 MHz above 2 m reaches into it: the guard
    # distance counts from the edges of what goes on air, not from its centre.
    c = cfg.parse(RAW)
    g = txguard.parse_section(RAW["tx_guard"], c.stations)
    assert not {"aprs", "vhf"} & set(txguard.affected(c, g, 152_000_000))
    hit = txguard.affected(c, g, 152_000_000, (147_000_000, 157_000_000))
    assert {"aprs", "vhf"} <= set(hit)
    # A span that does not hold the frequency still counts the frequency.
    assert "vhf" in txguard.affected(c, g, 145_000_000, (300_000_000, 300_000_000))


def test_begin_end_pauses_and_resumes():
    m = make()
    m.autostart()
    guard = txguard.TxGuard(m, txguard.parse_section(RAW["tx_guard"], m.config.stations))
    out = guard.begin(145_500_000, device="hackrf", seconds=30)
    # explore held the transmitting HackRF: freed. aprs, vhf, hfrx were near or listed.
    assert out["freed"] == ["explore"]
    assert set(out["paused"]) == {"explore", "aprs", "vhf", "hfrx"}
    assert "multi" not in out["paused"]  # was not running
    for n in out["paused"]:
        assert m.supervisor.get(n).state == "stopped"
    assert m.supervisor.get("adsb").state in ("running", "starting")
    # A second begin extends the session, nothing double-paused.
    again = guard.begin(145_600_000)
    assert again["id"] == out["id"]
    done = guard.end()
    assert set(done["resumed"]) == {"explore", "aprs", "vhf", "hfrx"}
    assert wait_for(lambda: m.supervisor.get("aprs").state in ("running", "starting"))
    assert guard.end() == {"resumed": [], "errors": {}}
    assert [f["data"]["state"] for f in m.feed if f["data"].get("event") == "tx-guard"] == [
        "begin",
        "begin",
        "end",
    ]
    m.shutdown()


def test_guard_refuses_a_stuck_receiver_and_restores_other_stations(monkeypatch):
    m = make()
    guard = txguard.TxGuard(m, txguard.GuardConfig())
    app = create_app(m, autostart=False, extensions=[guard])
    with TestClient(app, headers={"X-Sdrbox": "1"}) as client:
        m.start_station("explore")
        job = m.start_station("vhf")

        def stuck(name):
            assert name == job.name
            job.state = "stopping"
            raise DeviceBusy(job.device, name)

        monkeypatch.setattr(m, "stop_station", stuck)
        try:
            for _ in range(2):  # a retry must still see the stopping job
                response = client.post("/api/tx/begin", json={"device": "hackrf", "freq": "145M"})
                assert response.status_code == 409 and job.name in response.json()["detail"]
                assert guard.session is None
                assert m.supervisor.get("explore").state == "held"
                assert m.leases.holder(job.device) == job.name
        finally:
            job.state = "held"  # let shutdown release the simulated receiver


def test_failed_guard_extension_keeps_the_previous_session(monkeypatch):
    m = make()
    guard = txguard.TxGuard(m, txguard.GuardConfig())
    m.start_station("explore")
    job = m.start_station("vhf")
    first = guard.begin(1_230_000_000, device="hackrf", seconds=10)

    def stuck(device):
        assert device == "blade"
        raise DeviceBusy(job.device, job.name)

    monkeypatch.setattr(m, "free_device", stuck)
    try:
        with pytest.raises(DeviceBusy):
            guard.begin(145_000_000, device="blade", seconds=30)
        assert guard.session.view() == first
        assert m.supervisor.get("explore").state == "stopped"
        assert guard.end()["resumed"] == ["explore"]
    finally:
        m.shutdown()


def test_tx_device_by_driver_or_name():
    m = make()
    g = txguard.TxGuard(m, txguard.GuardConfig())
    assert g._tx_device("hackrf") == "hackrf"
    assert g._tx_device("blade") == "blade"
    assert g._tx_device("bladerf") == "blade"
    assert g._tx_device("usrp") is None and g._tx_device(None) is None


def test_pause_latency_does_not_shorten_the_guard(monkeypatch):
    m = make()
    m.autostart()
    now = [100.0]
    g = txguard.TxGuard(
        m, txguard.GuardConfig(max_seconds=10), clock=lambda: now[0], monotonic=lambda: now[0]
    )
    stop = m.stop_station

    def slow_stop(name):
        now[0] += 3
        return stop(name)

    monkeypatch.setattr(m, "stop_station", slow_stop)
    try:
        g.begin(144_800_000, seconds=10)
        assert now[0] > 100
        assert g.session.until == now[0] + 10
        now[0] += 9
        assert g.expire() is None
        now[0] += 1
        assert "aprs" in g.expire()["resumed"]
    finally:
        m.shutdown()


def test_expiry_resumes_by_itself():
    m = make()
    m.autostart()
    now = [100.0]
    g = txguard.TxGuard(
        m, txguard.GuardConfig(max_seconds=10), clock=lambda: now[0], monotonic=lambda: now[0]
    )
    g.begin(144_800_000, seconds=999)  # capped at max_seconds
    assert g.session.until == 110.0
    assert g.expire() is None
    now[0] = 111
    out = g.expire()
    assert out["reason"] == "max_seconds passed" and "aprs" in out["resumed"]
    m.shutdown()


def test_guard_renewal_survives_wall_clock_steps():
    m = make()
    m.autostart()
    wall, elapsed = [1_700_000_000.0], [100.0]
    g = txguard.TxGuard(
        m, txguard.GuardConfig(), clock=lambda: wall[0], monotonic=lambda: elapsed[0]
    )
    try:
        view = g.begin(144_800_000, seconds=10)
        assert view["started"] == wall[0] and view["until"] == wall[0] + 10
        assert "deadline" not in view
        wall[0] += 3600
        elapsed[0] += 2
        assert g.expire() is None
        # A shorter renewal cannot let a paused station resume too soon.
        assert g.begin(144_800_000, seconds=3)["until"] == wall[0] + 8
        wall[0] -= 7200
        elapsed[0] += 6
        assert g.begin(144_800_000, seconds=5)["until"] == wall[0] + 5
        elapsed[0] += 4
        assert g.expire() is None
        assert m.supervisor.get("aprs").state == "stopped"
        elapsed[0] += 1
        assert "aprs" in g.expire()["resumed"]
    finally:
        m.shutdown()


def test_resume_errors_are_reported(monkeypatch):
    m = make()
    m.autostart()
    g = txguard.TxGuard(m, txguard.GuardConfig())
    g.begin(144_800_000)

    def boom(name, **kw):
        raise RuntimeError("radio gone")

    monkeypatch.setattr(m, "start_station", boom)
    out = g.end()
    assert out["resumed"] == [] and out["errors"]["aprs"] == "radio gone"
    ended = [f for f in m.feed if f.get("data", {}).get("event") == "tx-guard"][-1]["data"]
    assert ended["state"] == "end" and ended["errors"]["aprs"] == "radio gone"  # in the feed too
    # Its radio is there again: recovery may start it, though nobody calls it failed.
    monkeypatch.undo()
    device = m.station("aprs").device
    assert "aprs" in m.owed and m.supervisor.get("aprs").state == "stopped"
    assert m.recover_station("aprs", device) and "aprs" not in m.owed
    m.shutdown()


def test_loop_and_stop_end_the_session():
    m = make()
    m.autostart()
    now = [0.0]
    g = txguard.TxGuard(
        m,
        txguard.GuardConfig(max_seconds=1),
        clock=lambda: now[0],
        monotonic=lambda: now[0],
        check_every=0.01,
    )
    g.start()
    g.begin(144_800_000)
    now[0] = 5
    assert wait_for(lambda: g.session is None)
    g.begin(144_800_000)
    g.stop()
    assert g.session is None and g.history[-1]["reason"] == "sdrbox stopping"
    m.shutdown()


def test_api():
    m = make()
    ext = txguard.make_extension(None, m.config, m)
    app = create_app(m, health_interval=3600, extensions=[ext])
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:
        assert c.get("/api/tx").json()["active"] is None
        assert c.post("/api/tx/begin", json={"device": "hackrf"}).status_code == 400
        assert c.post("/api/tx/begin", content=b"nope").status_code in (400, 422)
        assert c.post("/api/tx/begin", json={"freq": "abc"}).status_code == 400
        for seconds in (0, -1, "nan", "inf"):
            assert (
                c.post("/api/tx/begin", json={"freq": "145M", "seconds": seconds}).status_code
                == 400
            )
            assert ext.session is None
        r = c.post("/api/tx/begin", json={"freq": "145.5M", "device": "hackrf", "seconds": 20})
        assert r.status_code == 200 and "aprs" in r.json()["paused"]
        st = c.get("/api/tx").json()
        assert st["active"]["freq"] == 145_500_000 and st["guard"]["guard"] == 5_000_000
        assert c.get("/api/status").json()["tx_guard"]["active"] is not None
        assert "aprs" in c.post("/api/tx/end").json()["resumed"]
        assert c.get("/api/tx").json()["history"][0]["reason"] == "transmitter done"
        bad = {"freq": "152M", "low": "153M", "high": "160M"}
        assert c.post("/api/tx/begin", json=bad).status_code == 400
        wide = {"freq": "152M", "low": "147M", "high": "157M", "seconds": 5}
        assert "aprs" in c.post("/api/tx/begin", json=wide).json()["paused"]
        assert "aprs" in c.post("/api/tx/end").json()["resumed"]


def test_menu_stations_are_guarded_too():
    # A job started from a radio's feature menu (not in the stations file)
    # is paused near a transmission and resumed after, like any station.
    from sdrbox import capabilities

    m = make()
    st = capabilities.station_for("air", "invent-meteors", m)
    m.start_quick(st)
    assert st.freq is None  # meteors' own default, 143.049 MHz
    assert txguard.station_ranges(st, m.config) == [(143_045_000, 143_053_000)]
    guard = txguard.TxGuard(m, txguard.parse_section(RAW["tx_guard"], m.config.stations))
    out = guard.begin(144_000_000, device="hackrf", seconds=30)
    assert "invent-meteors@air" in out["paused"]
    assert m.supervisor.get("invent-meteors@air").state == "stopped"
    done = guard.end()
    assert "invent-meteors@air" in done["resumed"]
    m.shutdown()


def test_an_experiment_is_guarded_on_the_frequency_of_the_country():
    m = make()
    m.config.sections["licence"] = {"country": "US"}
    st = m.config.stations["aprs"]
    dmr = replace(
        st, run="sdrdsp", freq=None, rate=None, extra={"command": "invent", "name": "dmr"}
    )
    ((low, high),) = txguard.station_ranges(dmr, m.config)
    assert low < 443_000_000 < high and high - low == 2_400_000
    m.shutdown()


def test_a_menu_job_on_the_transmitting_radio_comes_back_after():
    # A listen started from a panel on the HackRF itself (Pagers, a feature
    # menu). Freeing the radio for TX used to forget it: it never resumed,
    # the HackRF sat idle and the PortaPack kept showing the TX frequency.
    from sdrbox import capabilities

    m = make()
    st = capabilities.station_for("hackrf", "pager", m, freq=439_987_500)
    m.start_quick(st)
    assert m.supervisor.get(st.name).state in txguard.RUNNING
    guard = txguard.TxGuard(m, txguard.parse_section(RAW["tx_guard"], m.config.stations))
    out = guard.begin(144_800_000, device="hackrf", seconds=30)
    assert out["paused"][st.name] == "holds the transmitting radio"
    assert m.supervisor.get(st.name).state == "stopped"
    done = guard.end()
    assert st.name in done["resumed"] and done["errors"] == {}
    assert m.station(st.name) == st
    assert wait_for(lambda: m.supervisor.get(st.name).state in txguard.RUNNING)
    m.shutdown()


def test_switching_tx_radio_keeps_an_already_paused_pager():
    from sdrbox import capabilities

    m = make()
    guard = txguard.TxGuard(m, txguard.GuardConfig())
    st = capabilities.station_for(
        "hackrf", "pager", m, freq=432_500_000, fields={"modes": ["FLEX"]}
    )
    app = create_app(m, autostart=False, extensions=[guard])
    with TestClient(app, headers={"X-Sdrbox": "1"}) as client:
        m.start_quick(st)
        body = {"freq": "432.5M", "device": "bladerf", "seconds": 30}
        first = client.post("/api/tx/begin", json=body).json()
        assert st.name in first["paused"] and not first["freed"]
        assert m.supervisor.get(st.name).state == "stopped"
        second = client.post("/api/tx/begin", json={**body, "device": "hackrf"}).json()
        assert second["id"] == first["id"]
        done = client.post("/api/tx/end").json()
        assert done["resumed"] == [st.name] and done["errors"] == {}
        assert m.station(st.name) == st
        assert m.leases.holder(m.device_key("hackrf")) == st.name
        assert client.post("/api/tx/end").json() == {"resumed": [], "errors": {}}


@pytest.mark.parametrize("action", ["stop_before_tx", "free", "replace"])
def test_switching_tx_radio_does_not_restore_a_discarded_pager(action):
    from sdrbox import capabilities

    m = make()
    guard = txguard.TxGuard(m, txguard.GuardConfig())
    pager = capabilities.station_for("hackrf", "pager", m)
    try:
        m.start_quick(pager)
        if action == "stop_before_tx":
            m.stop_station(pager.name)
        guard.begin(432_500_000, device="blade")
        if action == "free":
            m.free_device("hackrf")
        elif action == "replace":
            m.start_quick(capabilities.station_for("hackrf", "ism", m))
        guard.begin(432_500_000, device="hackrf")
        done = guard.end()
        assert done["resumed"] == (["ism@hackrf"] if action == "replace" else [])
        assert done["errors"] == {} and m.station(pager.name) is None
        assert m.supervisor.get(pager.name).state == "stopped"
    finally:
        m.shutdown()


# -- which stations pause -------------------------------------------------------------


def test_a_listed_station_does_not_hide_the_ones_behind_it():
    """adsb comes first in the file and always pauses; the others are looked at as before."""
    c = cfg.parse({**RAW, "tx_guard": {"guard": "5M", "pause": ["adsb"]}})
    g = txguard.parse_section(c.sections["tx_guard"], c.stations)
    assert next(iter(c.stations)) == "adsb"
    hit = txguard.affected(c, g, 145_500_000)
    assert set(hit) == {"adsb", "aprs", "vhf", "multi"}
    assert hit["aprs"] == "listens 144.788 MHz-144.812 MHz"


@pytest.mark.parametrize(("hz", "pauses"), [
    (139_788_000, True), (139_787_999, False), (149_812_000, True), (149_812_001, False),
])  # fmt: skip
def test_the_guard_distance_counts_with_its_end(hz, pauses):
    c = cfg.parse(RAW)
    hit = txguard.affected(c, txguard.GuardConfig(guard=5_000_000), hz)
    assert ("aprs" in hit) == pauses


def test_only_the_bands_that_the_radio_gets_count():
    """`all` and the groups name bands that an RTL-SDR never tunes. A band named by itself
    counts all the same, and without a radio in the file every band does."""
    c = cfg.parse(RAW)

    def low_edges(device, *profiles):
        st = cfg.Station("w", device, "openwebrx", profiles=profiles)
        return {low for low, _ in txguard.station_ranges(st, c)}

    forty, two, high = 7_000_000, 144_000_000, 2_400_000_000
    everything = low_edges("rtl", "all")
    assert two in everything and not any(low > 1_800_000_000 for low in everything)
    assert any(low >= high for low in low_edges("hackrf", "all"))
    assert forty not in everything and forty in low_edges("rtl", "40m", "all")
    unknown = low_edges("gone", "all")
    assert forty in unknown and any(low >= high for low in unknown)


def test_receivers_of_a_file_of_their_own_are_not_known():
    """`command: multi` listens where its own file says, whatever frequency the station has."""
    c = cfg.parse(RAW)
    st = cfg.Station("m", "air", "sdrdsp", freq=7_100_000, rate=2_500_000,
                     extra={"command": "multi"})  # fmt: skip
    assert txguard.station_ranges(st, c) is None
    assert txguard.station_ranges(replace(st, extra={"command": "rx"}), c) == [
        (5_850_000, 8_350_000)
    ]
    # Another program's option of that name says nothing.
    decoder = replace(st, run="decoder", decoder="readsb")
    assert txguard.station_ranges(decoder, c) == [(5_850_000, 8_350_000)]


def test_an_unknown_experiment_is_not_known():
    c = cfg.parse(RAW)
    st = cfg.Station("i", "air", "sdrdsp", extra={"command": "invent", "name": "no-such"})
    assert txguard.station_ranges(st, c) is None


def test_the_transmitting_radio_is_found_by_what_is_plugged_in():
    """A radio that the stations file knows by its serial number alone."""
    raw = {**RAW, "devices": {
        **RAW["devices"],
        "blade": {"match": {"serial": "b7f3b2c9a1d0e8f6"}},
        "lost": {"match": {"serial": "not-plugged-in"}},
    }}  # fmt: skip
    m = make(raw)
    g = txguard.TxGuard(m, txguard.GuardConfig())
    assert g._tx_device("bladerf") == "blade" and g._tx_device("") is None
    # Named in the file with its driver, but unplugged: nothing to free.
    m = make({**raw, "devices": {**raw["devices"], "blade": {"match": {"driver": "sdrplay"}}}})
    assert txguard.TxGuard(m, txguard.GuardConfig())._tx_device("sdrplay") is None


def test_defaults_and_the_shortest_time():
    assert txguard.parse_section({}) == txguard.GuardConfig(20_000_000, (), 900.0)
    assert txguard.parse_section({"max_seconds": 0.5}).max_seconds == 0.5


# -- the session, and what starts again after it --------------------------------------


def test_a_session_says_who_paused_and_why():
    now = [1000.0]
    m = make()
    m.autostart()
    g = txguard.TxGuard(
        m, txguard.GuardConfig(guard=5_000_000), clock=lambda: now[0], monotonic=lambda: now[0]
    )
    out = g.begin(145_500_000, device="hackrf", seconds=30)
    assert len(bytes.fromhex(out["id"])) == 8
    assert (out["started"], out["until"], out["device"]) == (1000.0, 1030.0, "hackrf")
    assert out["paused"]["aprs"] == "listens 144.788 MHz-144.812 MHz"
    done = g.end("the test is over")
    assert done["id"] == out["id"] and g.begin(145_500_000)["id"] != out["id"]
    g.end()
    events = [(f["station"], f["data"]) for f in m.feed if f["data"].get("event") == "tx-guard"]
    assert {station for station, _ in events} == {"sdrbox"}
    begin, end = events[0][1], events[1][1]
    assert begin["freq"] == 145_500_000 and begin["paused"] == sorted(out["paused"])
    assert end["reason"] == "the test is over" and set(end["resumed"]) == set(out["paused"])
    for _ in range(25):
        g.begin(1_230_000_000)
        g.end()
    assert len(g.history) == 20
    m.shutdown()


def test_a_stuck_receiver_is_named(monkeypatch):
    m = make()
    g = txguard.TxGuard(m, txguard.GuardConfig())
    job = m.start_station("vhf")
    job.state = "stopping"
    try:
        with pytest.raises(DeviceBusy) as busy:
            g.begin(145_000_000)
        assert (busy.value.device, busy.value.holder) == (job.device, "vhf")
    finally:
        job.state = "held"
        m.shutdown()


def test_a_radio_that_somebody_took_over_does_not_keep_the_others_silent():
    """Two timed runs ended while they were paused. The operator uses the radio of the
    first by now, so only the station before the second comes back."""
    raw = {**RAW, "stations": {
        **RAW["stations"],
        "pager": {"device": "rtl", "run": "decoder", "decoder": "multimon", "freq": "148M",
                  "autostart": False},
        "ism": {"device": "nesdr", "run": "decoder", "decoder": "rtl_433", "freq": "146M",
                "autostart": False},
        "mine": {"device": "rtl", "run": "decoder", "decoder": "rtl_433", "freq": "868M",
                 "autostart": False},
    }}  # fmt: skip
    m = make(raw)
    g = txguard.TxGuard(m, txguard.GuardConfig(guard=5_000_000))
    try:
        for name in ("pager", "ism"):
            m.start_station(name)
        out = g.begin(147_000_000)
        assert set(out["paused"]) == {"pager", "ism"}
        m.finish_timed("pager", "rtl", "adsb")
        m.finish_timed("ism", "nesdr", "aprs")
        m.start_station("mine")
        done = g.end()
        assert done["resumed"] == ["aprs"] and done["errors"] == {}
        assert done["left"] == {"adsb": "mine"}
        assert m.supervisor.get("mine").state in txguard.RUNNING
        assert m.supervisor.get("adsb") is None
    finally:
        m.shutdown()


MINE = cfg.Station("mine", "nesdr", "decoder", decoder="rtl_433", freq=868_000_000)


def test_a_radio_that_the_operator_uses_meanwhile_stays_with_them():
    """Someone starts another program on a paused radio during the transmission."""
    m = make()
    g = txguard.TxGuard(m, txguard.GuardConfig(guard=5_000_000))
    try:
        for name in ("aprs", "vhf"):
            m.start_station(name)
        assert set(g.begin(145_500_000)["paused"]) == {"aprs", "vhf"}
        m.start_quick(MINE)
        m.start_station("vhf")  # the paused one itself: it is on already
        done = g.end()
        assert done["resumed"] == ["vhf"] and done["errors"] == {}
        assert m.supervisor.get("mine").state in txguard.RUNNING
        assert m.supervisor.get("aprs").state == "stopped"
        # The record says why it stays stopped. Next time all is as ever.
        assert done["left"] == {"aprs": "mine"} and g.history[-1] == done
        ends = [f["data"] for f in m.feed if f["data"].get("state") == "end"]
        assert ends[-1]["left"] == {"aprs": "mine"}
        m.start_station("aprs")
        g.begin(145_500_000)
        assert set(g.end()["resumed"]) == {"aprs", "vhf"} and g.history[-1]["left"] == {}
        assert "left" not in [f["data"] for f in m.feed if f["data"].get("state") == "end"][-1]
    finally:
        m.shutdown()


def test_the_operators_station_comes_back_when_it_was_paused_too():
    """They started it near the frequency, and a second transmission joins the first."""
    m = make()
    g = txguard.TxGuard(m, txguard.GuardConfig(guard=5_000_000))
    try:
        m.start_station("aprs")
        g.begin(145_500_000)
        m.start_quick(replace(MINE, freq=146_000_000))
        assert set(g.begin(145_600_000)["paused"]) == {"aprs", "mine"}
        done = g.end()
        assert done["errors"] == done["left"] == {}
        assert m.supervisor.get("mine").state in txguard.RUNNING
    finally:
        m.shutdown()


@pytest.mark.parametrize("taken", [False, True])
def test_a_menu_job_of_the_radio_that_transmitted_first(taken):
    """The transmission moves from the HackRF to the bladeRF, so the HackRF is free again
    before the end. Its pager comes back, unless somebody uses the HackRF by then."""
    from sdrbox import capabilities

    m = make()
    g = txguard.TxGuard(m, txguard.GuardConfig(guard=5_000_000))
    pager = capabilities.station_for("hackrf", "pager", m)
    try:
        m.start_quick(pager)
        m.start_station("aprs")
        g.begin(145_500_000, device="hackrf")
        g.begin(145_500_000, device="blade")
        if taken:
            m.start_quick(capabilities.station_for("hackrf", "ism", m))
        done = g.end()
        assert set(done["resumed"]) == ({"aprs"} if taken else {"aprs", pager.name})
        assert done["left"] == ({pager.name: "ism@hackrf"} if taken else {})
        assert done["errors"] == {}
        now = m.supervisor.active_on(m.device_key("hackrf"))
        assert [job.name for job in now] == ["ism@hackrf" if taken else pager.name]
    finally:
        m.shutdown()


# -- how it is set up, and `sdrbox tx` ------------------------------------------------


def test_the_extension_gets_its_settings():
    conf = cfg.parse({**RAW, "tx_console": {"max_seconds": 33}})
    m = make()
    guard = txguard.make_extension(None, conf, m)
    assert guard.guard == txguard.GuardConfig(5_000_000, ("hfrx",), 60.0)
    assert guard.console.guard is guard and guard.console.conf.max_seconds == 33
    # Nothing transmits unless somebody asked for it.
    assert guard.console.allow_tx is False and guard.console.token_set is False
    guard = txguard.make_extension(SimpleNamespace(allow_tx=True, token_set=True), conf, m)
    assert guard.console.allow_tx is True and guard.console.token_set is True
    conf.sections["tx_guard"] = {"pause": ["vfh"]}
    # A mistake there keeps no receiver silent, but nothing transmits (test_faults.py).
    guard = txguard.make_extension(SimpleNamespace(allow_tx=True, token_set=True), conf, m)
    assert guard.guard == txguard.GuardConfig() and guard.console.switched_on() is None
    assert any("unknown station vfh" in why for why in guard.console.reasons())
    m.shutdown()


@pytest.fixture
def tx(tmp_path):
    """`sdrbox tx`, with a stations file, a token and the switch in a folder that is not there."""
    path, token, switch = (tmp_path / n for n in ("stations.yaml", "token", "etc/box/tx-enabled"))
    path.write_text(cfg.yaml.safe_dump({**RAW, "licence": {"country": "CH", "callsign": "HB9XYZ"}}))
    token.write_text("secret")

    def run(*words):
        args = build_parser().parse_args(["--config", str(path), "tx", *words])
        args.switch, args.token_file = str(switch), str(token)
        out = io.StringIO()
        return txguard.cmd_tx(args, out), out.getvalue()

    return SimpleNamespace(run=run, path=path, token=token, switch=switch)


def test_the_switch_of_the_command_line(tx):
    assert tx.run("off")[0] == 0  # was never on
    for _ in range(2):
        code, text = tx.run("on")
        assert code == 0 and tx.switch.is_file()
        assert "ok  switch" in text and "The TX page can transmit.\n" in text
    code, text = tx.run("off")
    assert code == 0 and not tx.switch.exists()
    assert "NO  switch" in text and "stops within a second" in text
    assert text.endswith("The TX page is off (switch off; serve --allow-tx also turns it on).\n")
    tx.switch.parent.rmdir()
    tx.switch.parent.write_text("a file in the way")
    code, text = tx.run("on")
    assert code == 1 and text.startswith("error: cannot change")


@pytest.mark.parametrize("lost", ["token", "callsign"])
def test_the_command_line_wants_every_line_ok(tx, lost):
    tx.run("on")
    if lost == "token":
        tx.token.unlink()
    else:
        tx.path.write_text(cfg.yaml.safe_dump(RAW))
    code, text = tx.run()
    assert code == 0 and f"NO  {lost}" in text and "can transmit" not in text
    assert text.endswith("The TX page is off; it also needs every line above marked ok.\n")


def test_the_command_line_without_a_stations_file(tx):
    tx.run("on")
    tx.path.unlink()
    code, text = tx.run()
    assert code == 0 and text.startswith("warning: ") and "NO  callsign" in text


def test_the_usual_place_of_the_switch(tx, monkeypatch, tmp_path):
    from sdrbox import txconsole

    monkeypatch.setattr(txconsole, "TX_SWITCH", tmp_path / "usual")
    args = build_parser().parse_args(["--config", str(tx.path), "tx", "on"])
    args.token_file = str(tx.token)
    assert args.switch is None and txguard.cmd_tx(args, io.StringIO()) == 0
    assert (tmp_path / "usual").is_file() and not tx.switch.exists()
