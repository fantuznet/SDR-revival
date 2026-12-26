from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from helpers import wait_for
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
