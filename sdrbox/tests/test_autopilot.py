import json
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sdrbox.autopilot import (
    Autopilot,
    AutopilotExtension,
    RuleError,
    Settings,
    make_extension,
    parse_rules,
    parse_settings,
    render,
)
from sdrbox.commands import Settings as CmdSettings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import DeviceBusy, LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Job, Supervisor
from sdrbox.txguard import GuardConfig, TxGuard
from sdrbox.web import create_app

from sdrbox import alerts, health
from sdrbox import config as cfg

BASE = {
    "devices": {
        "rtl": {"match": {"driver": "rtlsdr", "serial": "00000001"}},
        "airspy": {"match": {"driver": "airspy"}},
    },
    "stations": {
        "watch": {"device": "rtl", "run": "free"},
        "pagers": {"device": "rtl", "run": "free", "autostart": False},
        "rec": {"device": "rtl", "run": "free", "autostart": False},
        "hf": {"device": "airspy", "run": "free"},
    },
}


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def make_manager(extra=None):
    conf = cfg.parse({**BASE, **(extra or {})})
    m = Manager(
        conf,
        SimulatedBackend(DEMO_DEVICES),
        CmdSettings(demo=True),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    return m


@pytest.fixture
def manager():
    m = make_manager()
    m.autostart()
    yield m
    m.shutdown()


def active(m, device):
    return {d["name"]: d["active"] for d in m.snapshot()["devices"]}[device]


def fail(m, station):
    """Make `station` look like a job the supervisor gave up on."""
    m.supervisor.stop(station)
    st = m.station(station)
    job = Job(name=station, device=m.device_key(st.device), argv=["decoder"], state="failed")
    job.log.append("gave up after 5 restarts")
    m.supervisor._jobs[station] = job
    return job


# -- configuration -------------------------------------------------------------


def test_rules_parse_and_errors():
    rules = parse_rules(
        {
            "sq": {"kind": "adsb", "match": {"squawk": "7[567]00"}, "alert": True},
            "net": {"station": "pag*", "start": "rec", "for": "30m", "cooldown": "2h"},
        },
        {"rec": None},
    )
    sq, net = rules
    assert sq.kinds == ("adsb",) and sq.alert.startswith("{rule}") and sq.cooldown == 300
    assert (
        net.run_for == 1800 and net.cooldown == 7200 and net.actions() == ["start rec for 30 min"]
    )
    for bad, why in [
        ({"x": {}}, "at least one"),
        ({"x": {"kind": "adsb", "colour": "red"}}, "unknown key"),
        ({"x": {"kind": "adsb", "match": {"a": "("}}}, "regular expression"),
        ({"x": {"kind": "adsb", "start": "nope"}}, "no station"),
        ({"x": {"kind": "adsb", "for": "5m"}}, "only with start"),
        ({"x": {"kind": "adsb", "back_after": "soon"}}, "bad duration"),
        ({"x/y": {"kind": "adsb"}}, "names of"),
        ([1], "mapping"),
    ]:
        with pytest.raises(RuleError, match=why):
            parse_rules(bad, {"rec": None})
    assert parse_settings({"recover": False, "retry": ["5s", "2m"]}).retry == (10.0, 120.0)
    with pytest.raises(RuleError):
        parse_settings({"recovr": True})


def test_bad_rules_are_refused_with_the_stations_file():
    with pytest.raises(cfg.ConfigError, match="no station"):
        cfg.parse({**BASE, "rules": {"x": {"kind": "aprs", "start": "missing"}}})


def test_matching_and_template():
    (r,) = parse_rules(
        {"back": {"kind": "aprs", "ident": ["hb9xyz-*"], "back_after": "1h",
                  "match": {"pos.alt": r"\d+"}, "alert": "{ident} {data.pos.alt} {data.__class__} {nope}"}}
    )  # fmt: skip
    item = {
        "station": "aprs",
        "data": {"pos": {"alt": 512}},
        "meta": {"kind": "aprs", "ident": "HB9XYZ-9", "back_after_s": 7200},
    }
    assert r.matches(item)
    assert not r.matches({**item, "meta": {**item["meta"], "back_after_s": 600}})
    assert not r.matches({**item, "meta": {**item["meta"], "ident": "HB9ABC"}})
    assert not r.matches({**item, "data": {"pos": {"alt": "high"}}})
    # Templates fill only plain fields: no attribute access, unknown words stay.
    assert render(r.alert, "back", item) == "HB9XYZ-9 512 ? {nope}"


# -- recovery ------------------------------------------------------------------


def test_failed_station_is_recovered_with_growing_waits(manager):
    clock = Clock()
    p = Autopilot(manager, Settings(retry=(60, 300)), clock=clock)
    fail(manager, "watch")
    assert p.recover() == []  # first seen: wait
    (rec,) = p.status()["recovering"]
    assert rec["station"] == "watch" and rec["next_at"] == clock.t + 60
    # a failing try waits longer
    manager.backend.unplug(manager.device_key("rtl"))
    manager.refresh()
    clock.t += 60
    assert p.recover() == []
    assert p.recovering["watch"].attempts == 1 and p.recovering["watch"].next_at == clock.t + 300
    assert [r.check for r in p.health()] == ["recovery"]
    # the radio comes back: the next try starts it
    manager.backend._devices = SimulatedBackend(DEMO_DEVICES)._devices
    clock.t += 300
    assert p.recover() == ["watch"]
    assert active(manager, "rtl") == "watch" and p.health() == []
    # running long enough: recovered and forgotten
    clock.t += 301
    p.recover()
    assert p.recovering == {} and "recovered after 2 tries" in p.log[-1]["event"]
    assert manager.feed[-1]["data"]["event"] == "recovered"


def test_recovery_respects_what_people_did(manager):
    clock = Clock()
    p = Autopilot(manager, Settings(retry=(60,)), clock=clock)
    job = fail(manager, "watch")
    job.exit_code = 17
    assert any(r.check == "job" and r.status == "FAIL" for r in health.check(manager))
    p.recover()
    assert "watch" in p.recovering
    assert manager.stop_station("watch") is job
    assert job.state == "stopped"
    assert job.exit_code == 17 and job.log[-1] == "gave up after 5 restarts"
    assert not any(r.check == "job" and r.status == "FAIL" for r in health.check(manager))
    assert manager.finish_timed("watch", "rtl", "pagers").endswith("nothing restored")
    clock.t += 61
    assert not p.recover() and not p.recovering
    assert p._candidates() == {}
    manager.start_station("watch")
    fail(manager, "hf")
    manager.free_device("airspy")  # freed for SDR++
    assert "hf" not in p._candidates()
    # a program that is not installed, or a one-shot job, is never retried
    job = fail(manager, "pagers")
    job.missing = "multimon-ng"
    assert "pagers" not in p._candidates()
    job.missing, job.restart = None, False
    assert "pagers" not in p._candidates()
    # switched off: nothing happens
    job.restart = True
    p.set(recover=False)
    clock.t += 1000
    assert p.recover() == [] and p.recovering == {}


@pytest.mark.parametrize("action", ["stop", "free", "switch"])
def test_recovery_rechecks_operator_actions_after_selecting_a_retry(manager, monkeypatch, action):
    clock = Clock()
    pilot = Autopilot(manager, Settings(retry=(60,)), clock=clock)
    fail(manager, "watch")
    pilot.recover()
    clock.t += 60
    candidates = pilot._candidates

    def select_then_intervene():
        selected = candidates()
        if "watch" in selected:
            if action == "stop":
                manager.stop_station("watch")
            elif action == "free":
                manager.free_device("rtl")
            else:
                manager.start_station("pagers")
        return selected

    monkeypatch.setattr(pilot, "_candidates", select_then_intervene)
    assert pilot._retry_due(list(pilot.recovering.values())) == []
    assert active(manager, "rtl") == ("pagers" if action == "switch" else None)
    assert not pilot.recovering


def test_autostart_station_of_a_radio_missing_at_boot():
    m = make_manager()
    key = m.device_key("airspy")
    saved = list(m.backend._devices)
    m.backend.unplug(key)
    m.refresh()
    assert "error" in m.autostart()["hf"]
    clock = Clock()
    p = Autopilot(m, Settings(retry=(60,)), clock=clock)
    p.recover()
    assert "start at boot" in p.recovering["hf"].reason
    m.backend._devices = saved  # plugged in later
    clock.t += 60
    assert p.recover() == ["hf"]
    assert active(m, "airspy") == "hf"
    m.shutdown()


def test_refused_start_preserves_stop_and_free(manager):
    manager.stop_station("watch")
    manager.free_device("rtl")
    key = manager.device_key("rtl")
    hold = manager.leases.acquire(key, "other")
    try:
        with pytest.raises(DeviceBusy):
            manager.start_station("watch")
        assert "watch" in manager.stopped and "rtl" in manager.freed
    finally:
        manager.leases.release(key, "other", hold)
    manager.start_station("watch")
    assert "watch" not in manager.stopped and "rtl" not in manager.freed


def test_no_autostart_only_recovers_jobs_that_ran():
    m = make_manager()  # serve --no-autostart skips manager.autostart()
    try:
        clock = Clock()
        p = Autopilot(m, clock=clock)
        p.tick()
        clock.t += 3600
        p.tick()
        assert not p.recovering and not m.supervisor.jobs()
        m.start_station("watch")
        fail(m, "watch")
        p.tick()
        clock.t += 60
        assert p.recover() == ["watch"]
        assert active(m, "airspy") is None
    finally:
        m.shutdown()


def test_guard_defers_recovery_without_consuming_retry(manager):
    clock = Clock()
    p = Autopilot(manager, clock=clock)
    fail(manager, "watch")
    p.tick()
    guard = TxGuard(manager, GuardConfig(pause=("watch",)))
    guard.begin(145_000_000)
    clock.t += 60
    assert p.recover() == []
    assert p.recovering["watch"].attempts == 0
    assert active(manager, "rtl") is None
    guard.end()
    assert p.recover() == ["watch"]


def test_schedule_runs_are_left_alone():
    m = make_manager()
    m.autostart()
    m.stop_station("hf")
    m.supervisor._jobs.pop("hf")  # as if it never started
    m.stopped.discard("hf")

    class Sch:
        def __init__(self):
            self.runs = [SimpleNamespace(device="airspy", station="meteor")]

        def held(self):
            return self.runs

    m.scheduler = Sch()
    p = Autopilot(m, clock=Clock())
    assert "hf" not in p._candidates()
    m.shutdown()


# -- rules -----------------------------------------------------------------------


def decode(m, station="pagers", **data):
    m.publish(station, data)


def test_rule_alerts_with_cooldown_and_budget(manager):
    sent = []
    clock = Clock()
    rules = parse_rules({"net": {"station": "pagers", "match": {"text": "(?i).*net.*"},
                                 "alert": "{station}: {data.text}", "cooldown": "10m"}})  # fmt: skip
    a = alerts.parse({"ntfy": "https://ntfy.example/x"})
    manager.settings = CmdSettings(demo=False)
    p = Autopilot(manager, rules=rules, alerts=a, clock=clock,
                  sender=lambda s, title, text, prio: sent.append(text) or {"ntfy": "ok"})  # fmt: skip
    manager.subscribe("decoded", p.on_decoded)
    decode(manager, text="the NET starts now")
    decode(manager, text="the net again")  # cooldown
    decode(manager, text="other traffic")
    assert p.fires["net"]["count"] == 1 and p.fires["net"]["result"] == "alert queued"
    clock.t += 601
    decode(manager, text="net, later")
    p.start()
    try:
        from helpers import wait_for

        assert wait_for(lambda: len(sent) == 2)
    finally:
        p.stop()
    assert sent[0] == "pagers: the NET starts now"
    assert wait_for(lambda: p.fires["net"]["result"] == "alert sent")


def test_rule_start_runs_a_station_then_restores(manager):
    clock = Clock()
    rules = parse_rules({"rec": {"station": "hf", "start": "rec", "for": "10m"}}, {"rec": None})
    p = Autopilot(manager, rules=rules, clock=clock)
    manager.subscribe("decoded", p.on_decoded)
    decode(manager, station="hf", text="x")
    p.tick()
    assert active(manager, "rtl") == "rec"  # watch is rtl's start-at-boot station
    assert p.runs["rtl"].previous == "watch"
    clock.t += 300
    decode(manager, station="hf", text="y")  # cooldown 5 min: fires again, extends
    p.tick()
    assert p.runs["rtl"].until == clock.t + 600
    clock.t += 601
    p.tick()
    assert active(manager, "rtl") == "watch" and p.runs == {}
    assert "restored watch" in p.log[-1]["event"]


def test_rule_does_not_restart_a_paused_receiver(manager):
    rules = parse_rules({"r": {"station": "hf", "start": "watch", "preempt": True}})
    p = Autopilot(manager, rules=rules, clock=Clock())
    manager.subscribe("decoded", p.on_decoded)
    guard = TxGuard(manager, GuardConfig(pause=("watch",)))
    guard.begin(145_000_000)
    decode(manager, station="hf", text="x")
    p.tick()
    assert active(manager, "rtl") is None
    assert "TX guard" in p.fires["r"]["result"] and not p.runs
    assert guard.end()["resumed"] == ["watch"]


def test_tx_snapshot_cannot_split_rule_check_and_start(manager, monkeypatch):
    guard = TxGuard(manager, GuardConfig(pause=("rec",)))
    rules = parse_rules({"r": {"station": "hf", "start": "rec"}})
    p = Autopilot(manager, rules=rules, clock=Clock())
    manager.subscribe("decoded", p.on_decoded)
    decode(manager, station="hf", text="x")
    entered, proceed = threading.Event(), threading.Event()
    real_start = manager.start_station

    def delayed(name):
        entered.set()
        assert proceed.wait(5)
        return real_start(name)

    monkeypatch.setattr(manager, "start_station", delayed)
    worker = threading.Thread(target=p.tick)
    worker.start()
    try:
        assert entered.wait(5)
        assert not guard._lock.acquire(blocking=False)
    finally:
        proceed.set()
        worker.join(5)
    assert not worker.is_alive()
    assert "rec" in guard.begin(145_000_000)["paused"]
    guard.end()


@pytest.mark.parametrize("pause", [("rec",), ("watch",)])
def test_rule_expires_during_tx_without_early_restore(manager, pause):
    clock = Clock()
    rules = parse_rules({"r": {"station": "hf", "start": "rec", "for": "1m"}})
    p = Autopilot(manager, rules=rules, clock=clock)
    manager.subscribe("decoded", p.on_decoded)
    decode(manager, station="hf", text="x")
    p.tick()
    assert active(manager, "rtl") == "rec"
    guard = TxGuard(manager, GuardConfig(pause=pause))
    guard.begin(145_000_000)
    clock.t += 61
    p.tick()
    assert active(manager, "rtl") is None and not p.runs
    assert guard.end()["resumed"] == ["watch"]
    assert active(manager, "rtl") == "watch"


def test_rule_start_does_not_take_a_busy_radio(manager):
    rules = parse_rules({"rec": {"kind": "x", "station": "hf", "start": "rec"}}, {"rec": None})
    p = Autopilot(manager, rules=rules, clock=Clock())
    manager.start_station("pagers")  # a person started something on rtl
    p._start_for(rules[0], "hf")
    assert active(manager, "rtl") == "pagers"
    assert "busy with pagers" in p.fires["rec"]["result"]
    rules[0].preempt = True
    p._start_for(rules[0], "hf")
    assert active(manager, "rtl") == "rec"


def test_disabled_rules_and_saved_switches(tmp_path, manager):
    state = tmp_path / "autopilot.json"
    rules = parse_rules({"a": {"station": "*", "alert": True}})
    p = Autopilot(manager, rules=rules, state_file=state, clock=Clock())
    p.enable_rule("a", False)
    p.set(recover=False)
    assert json.loads(state.read_text()) == {"recover": False, "rules": True, "off": ["a"]}
    p.on_decoded({"station": "pagers", "data": {}, "meta": {}})
    assert p.fires["a"]["count"] == 0
    again = Autopilot(manager, rules=parse_rules({"a": {"station": "*"}}), state_file=state)
    assert again.recover_on is False and again.rules["a"].enabled is False


def test_api_and_status(tmp_path, manager):
    rules = parse_rules({"a": {"station": "pagers", "alert": True}})
    p = Autopilot(manager, rules=rules, state_file=tmp_path / "s.json", clock=Clock())
    app = create_app(
        manager, autostart=False, health_interval=3600, extensions=[AutopilotExtension(p)]
    )
    h = {"X-Sdrbox": "1"}
    with TestClient(app) as c:
        assert c.get("/api/status").json()["autopilot"]["rules"][0]["name"] == "a"
        assert (
            c.post("/api/autopilot", json={"recover": False}, headers=h).json()["recover"] is False
        )
        assert c.post("/api/autopilot", json={"recover": "no"}, headers=h).status_code == 400
        r = c.post("/api/autopilot/rules/a", json={"enabled": False}, headers=h)
        assert r.json()["rules"][0]["enabled"] is False
        assert (
            c.post("/api/autopilot/rules/b", json={"enabled": True}, headers=h).status_code == 404
        )
        assert c.post("/api/autopilot/recover/watch", headers=h).status_code == 404
        assert "log" in c.get("/api/autopilot").json()


def test_make_extension_and_reload(tmp_path):
    m = make_manager({"rules": {"a": {"station": "pagers"}}})

    class Args:
        autopilot_state = str(tmp_path / "s.json")

    ext = make_extension(Args(), m.config, m)
    ext.attach(m)
    assert list(ext.pilot.rules) == ["a"] and ext.pilot.health in m.health_checks
    m.reload(cfg.parse({**BASE, "rules": {"b": {"kind": "aprs"}}}))
    assert list(ext.pilot.rules) == ["b"]
    m.shutdown()


@pytest.mark.parametrize(("cooldown", "count"), [(0, 2), ("5m", 1)])
def test_delayed_match_respects_cooldown_in_commit_order(manager, monkeypatch, cooldown, count):
    clock = Clock()
    rules = parse_rules({"a": {"station": "*", "cooldown": cooldown}})
    pilot = Autopilot(manager, rules=rules, clock=clock)
    match = rules[0].matches

    def delayed_match(item):
        # Simulate a second reader completing a match while the first is delayed.
        if item["data"]["text"] == "first":
            clock.t += 1
            pilot.on_decoded({"station": "pagers", "data": {"text": "second"}})
        return match(item)

    monkeypatch.setattr(rules[0], "matches", delayed_match)
    pilot.on_decoded({"station": "pagers", "data": {"text": "first"}})
    assert pilot.fires["a"]["count"] == count
    assert pilot.fires["a"]["last"] == clock.t


def test_disabled_cooldown_ignores_backward_clock_step(manager):
    clock = Clock()
    pilot = Autopilot(
        manager, rules=parse_rules({"a": {"station": "*", "cooldown": 0}}), clock=clock
    )
    for _ in range(2):
        pilot.on_decoded({"station": "pagers", "data": {}})
        clock.t -= 1
    assert pilot.fires["a"]["count"] == 2


def test_decoded_listener_runs_in_reader_threads_safely(manager):
    rules = parse_rules({"a": {"station": "*", "cooldown": 0}})
    p = Autopilot(manager, rules=rules)
    manager.subscribe("decoded", p.on_decoded)
    threads = [threading.Thread(target=lambda: [decode(manager, text="x") for _ in range(50)])
               for _ in range(4)]  # fmt: skip
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert p.fires["a"]["count"] == 200


def test_rules_hear_aircraft_from_readsb(tmp_path, manager):
    from sdrbox.store import Store, StoreExtension

    rules = parse_rules({"sq": {"kind": "adsb", "match": {"squawk": "7[567]00"},
                                "alert": "{label} squawks {data.squawk}"}})  # fmt: skip
    p = Autopilot(manager, rules=rules, clock=Clock())
    manager.subscribe("decoded", p.on_decoded)
    store = Store(tmp_path / "m.db")
    ext = StoreExtension(store, manager)
    ext.attach(manager)
    path = tmp_path / "aircraft.json"
    path.write_text(json.dumps({"now": 1, "aircraft": [
        {"hex": "4B1234", "flight": "SWR12  ", "squawk": "7700", "seen": 0},
        {"hex": "4B9999", "squawk": "1000", "seen": 0},
    ]}))  # fmt: skip
    assert ext.poller.poll_file("adsb", path) == 2
    assert p.fires["sq"]["count"] == 1
    assert "SWR12 squawks 7700" not in p.fires["sq"]["result"]  # no alerts: section
    assert "no alerts" in p.fires["sq"]["result"]
    store.close()
