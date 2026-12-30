"""One part of the box fails, hangs or meets a wrong clock: the others go on, and it is told."""

import errno
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from helpers import py, wait_for
from sdrbox.commands import Settings
from sdrbox.extensions import Extension
from sdrbox.faults import Faults, guard
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor
from sdrbox.web import create_app

from sdrbox import alerts, clocks, extensions, fileio, health, supervisor, txguard
from sdrbox import config as cfg

pytestmark = pytest.mark.integrity
RAW = {
    "devices": {"rtl": {"match": {"driver": "rtlsdr", "serial": "00000001"}}},
    "stations": {"watch": {"device": "rtl", "run": "free"}},
}


def make_manager(raw=RAW, backend=None):
    return Manager(
        cfg.parse(raw),
        backend or SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )


def said(m) -> dict:
    return {r.check: (r.status, r.detail) for r in health.check(m)}


# -- parts ----------------------------------------------------------------------


def parts(monkeypatch, **factories):
    names = [f"sdrbox.{n}" for n in factories]
    monkeypatch.setattr(extensions, "FEATURES", names)
    monkeypatch.setattr(
        extensions,
        "modules",
        lambda: [SimpleNamespace(make_extension=f) for f in factories.values()],
    )


class Good(Extension):
    name = "good"

    def status(self):
        return {"fine": True}


def test_a_part_that_cannot_start_is_left_out(monkeypatch):
    def broken(*_):
        raise ValueError("bad: unknown key colour")

    class Deaf(Good):
        name = "deaf"

        def attach(self, _manager):
            raise RuntimeError("no")

    parts(monkeypatch, bad=broken, deaf=lambda *_: Deaf(), good=lambda *_: Good())
    m = make_manager()
    assert [e.name for e in extensions.build(None, m.config, m)] == ["good"]
    status, detail = said(m)["bad"]
    assert status == "FAIL" and "unknown key colour" in detail and "until sdrbox is" in detail
    assert "RuntimeError: no" in said(m)["deaf"][1]


def test_the_guard_of_the_transmitters_must_start(monkeypatch):
    def broken(*_):
        raise ValueError("no")

    parts(monkeypatch, txguard=broken, good=lambda *_: Good())
    m = make_manager()
    with pytest.raises(ValueError, match="no"):
        extensions.build(None, m.config, m)


def test_a_part_that_fails_later_does_not_take_the_dashboard_along():
    class Bad(Extension):
        name = "bad"
        works = False

        def start(self):
            raise OSError(28, "No space left on device")

        def routes(self, _app):
            raise RuntimeError("no address")

        def status(self):
            if not self.works:
                raise KeyError("x")
            return {"back": 1}

    m, bad = make_manager(), Bad()
    with TestClient(create_app(m, extensions=[bad, Good()])) as c:
        got = c.get("/api/status").json()
        assert got["good"] == {"fine": True} and "bad" not in got
        told = {
            r["check"]: r["status"] for r in c.post("/api/health", headers={"X-Sdrbox": "1"}).json()
        }
        assert told["bad"] == "FAIL" and told["bad panel"] == "WARN"
        bad.works = True
        assert c.get("/api/status").json()["bad"] == {"back": 1}
        assert "bad panel" not in {
            r["check"] for r in c.post("/api/health", headers={"X-Sdrbox": "1"}).json()
        }


@pytest.mark.parametrize("section", ["tx_guard", "tx_console"])
def test_a_mistake_in_a_transmit_section_turns_transmitting_off(section):
    m = make_manager({**RAW, section: {"colour": "red"}})
    args = SimpleNamespace(allow_tx=True, token_set=True)
    ext = txguard.make_extension(args, m.config, m)
    assert ext.console.switched_on() is None
    assert "colour" in ext.console.reasons()[0]
    assert ext.guard == txguard.GuardConfig()
    assert said(m)["transmitting"][0] == "FAIL"


def test_a_fault_is_logged_once_and_ends(caplog):
    m = SimpleNamespace(faults=Faults())
    for _ in range(5):
        with guard(m, "tidy", "old files stay"):
            raise OSError("disk")
    (r,) = m.faults.health()
    assert (r.check, r.status) == ("tidy", "WARN") and "5 times" in r.detail
    assert len(caplog.records) == 1 and caplog.records[0].exc_info
    with guard(m, "tidy"):
        pass
    assert m.faults.health() == [] and "works again" in caplog.records[-1].message
    with guard(None, "alone"):  # a program without a manager
        raise OSError("disk")


# -- radios ---------------------------------------------------------------------


def test_a_driver_that_fails_leaves_what_was_found():
    class Backend(SimulatedBackend):
        broken = True

        def enumerate(self, *a, **k):
            if self.broken:
                raise RuntimeError("driver crashed")
            return super().enumerate(*a, **k)

    b = Backend(DEMO_DEVICES)
    m = make_manager(backend=b)  # starts without radios
    assert said(m)["radios"][0] == "FAIL" and said(m)["present"][0] == "FAIL"
    b.broken = False
    assert "radios" not in said(m) and said(m)["present"][0] == "PASS"
    b.broken = True
    assert said(m)["present"][0] == "PASS" and "driver crashed" in said(m)["radios"][1]


# -- the health check -------------------------------------------------------------


def test_checks_that_hang_are_told_and_do_not_pile_up(monkeypatch):
    monkeypatch.setattr(health, "LONGEST_START_S", 0.05)
    monkeypatch.setattr(health, "LONGEST_S", 0.05)
    go_on, asked, told = threading.Event(), [], []
    m = make_manager()

    def hangs():
        asked.append(1)
        go_on.wait(20)
        return [health.Result("x", "slow", "PASS", "")]

    m.health_checks.append(hangs)
    m.subscribe("health", lambda results: told.append({r["check"] for r in results}))
    with TestClient(create_app(m, health_interval=0.05)) as c:  # the dashboard is up
        assert wait_for(lambda: len(told) > 3)
        assert len(asked) == 1
        (stuck,) = c.get("/api/health").json()
        assert stuck["status"] == "FAIL" and "have not ended" in stuck["detail"]
        go_on.set()
        assert wait_for(lambda: "slow" in {r["check"] for r in c.get("/api/health").json()})
        assert "health checks" not in {r["check"] for r in c.get("/api/health").json()}


def test_the_health_loop_outlives_an_error(monkeypatch):
    m = make_manager()
    real, calls = health.check, []

    def check(manager):
        calls.append(1)
        if len(calls) < 4:
            raise RuntimeError("boom")
        return real(manager)

    monkeypatch.setattr(health, "check", check)
    with TestClient(create_app(m, health_interval=0.02)) as c:
        assert wait_for(lambda: len(calls) > 4)
        assert wait_for(lambda: c.get("/api/health").json())


# -- alerts without a network -------------------------------------------------------


def test_alerts_wait_for_the_network():
    up, sent, now, tick = {"ntfy": False, "email": True}, [], [1e9], [0.0]

    def sender(s, title, text, prio):
        for t in s.targets:
            if up[t]:
                sent.append((t, title, text, prio))
        return {t: "ok" if up[t] else "no route to host" for t in s.targets}

    s = alerts.Settings(ntfy="https://x.example/t", email={"to": ["a"], "smtp": "b"})
    a = alerts.Alerter(s, "club", sender, clock=lambda: now[0])
    a.outbox.tick = lambda: tick[0]
    bad = [{"device": "rtl", "check": "present", "status": "FAIL", "detail": "gone"}]
    a.evaluate(bad)
    assert [t for t, *_ in sent] == ["email"] and a.status()["waiting"] == {"ntfy": 1}
    assert "no route to host" in a.outbox.health()[0].detail
    a.evaluate([])  # resolved while the network is still away
    assert [t for t, *_ in sent] == ["email", "email"] and a.status()["waiting"] == {"ntfy": 2}
    up["ntfy"] = True
    a.evaluate([])
    assert len(sent) == 2  # not at every look
    tick[0] += alerts.RETRY_S[0]
    a.evaluate([])
    target, title, text, prio = sent[-1]
    assert (target, prio) == ("ntfy", "high") and "2 messages" in title
    assert text.index("1 new problem") < text.index("resolved")
    assert a.status()["waiting"] == {} and a.outbox.health() == []
    a.evaluate(bad)
    assert sorted(t for t, *_ in sent[-2:]) == ["email", "ntfy"]


def test_what_waits_for_a_target_is_bounded():
    tick, tries = [0.0], []

    def sender(s, title, text, _prio):
        tries.append((title, text))
        return dict.fromkeys(s.targets, "refused")

    box = alerts.Outbox(alerts.Settings(webhook="https://x.example"), sender, lambda: tick[0])
    for n in range(300):
        box.send(f"message {n}", "x" * 200)
    assert len(box.waiting["webhook"]) == alerts.MOST_WAITING and len(tries) == 1
    for _ in range(24 * 60):  # a day, looked at every minute
        tick[0] += 60
        box.again()
    assert len(tries) < 30
    assert len(tries[-1][1]) < alerts.MAX_TEXT + 100 and "message 299" in tries[-1][1]


# -- the clock ----------------------------------------------------------------------


def test_a_clock_that_was_set_is_noticed():
    wall, steady = [1000.0], [0.0]
    s = clocks.Shift(lambda: wall[0], lambda: steady[0])
    wall[0] += 500
    steady[0] += 500
    assert s.moved() == 0
    wall[0] += 10  # a clock being kept right
    assert s.moved() == 0
    wall[0] -= 7200
    assert s.moved() == -7200 and s.moved() == 0


def test_waits_of_the_autopilot_survive_a_clock_that_is_set_back():
    from sdrbox.autopilot import Autopilot, Recovery, RuleRun

    wall, steady = [1e9], [0.0]
    p = Autopilot(make_manager(), clock=lambda: wall[0])
    p._set = clocks.Shift(p.clock, lambda: steady[0])
    p.recovering["watch"] = Recovery("watch", "rtl", "failed", next_at=wall[0] + 60)
    p.runs["rtl"] = RuleRun("r", "watch", "rtl", wall[0] + 600, None)
    p._cool["r", "x"] = wall[0]
    wall[0] -= 86400
    p.clock_was_set()
    assert p.recovering["watch"].next_at == wall[0] + 60
    assert p.runs["rtl"].until == wall[0] + 600 and p._cool["r", "x"] == wall[0]
    assert "waiting times move along" in p.log[-1]["event"]


def test_open_alerts_survive_a_clock_that_is_set_back():
    wall, steady, sent = [1e9], [0.0], []
    s = alerts.Settings(ntfy="https://x.example/t", repeat_s=3600)
    a = alerts.Alerter(s, "h", lambda *m: sent.append(m[1]) or {"ntfy": "ok"}, lambda: wall[0])
    a._set = clocks.Shift(a.clock, lambda: steady[0])
    bad = [{"device": "rtl", "check": "present", "status": "FAIL", "detail": "gone"}]
    a.evaluate(bad)
    wall[0] -= 30 * 86400
    steady[0] += 3700
    wall[0] += 3700
    a.evaluate(bad)
    assert len(sent) == 2 and "still failing" in sent[1]


# -- stations -------------------------------------------------------------------------


@pytest.fixture
def sup():
    s = Supervisor(LeaseManager(), max_restarts=2, backoff=(0.05,))
    yield s
    s.stop_all()


def test_a_start_without_memory_is_tried_again(sup, monkeypatch):
    real, tries = supervisor.subprocess.Popen, []

    def popen(*a, **k):
        tries.append(1)
        if len(tries) == 1:
            raise OSError(errno.ENOMEM, "Cannot allocate memory")
        return real(*a, **k)

    monkeypatch.setattr(supervisor.subprocess, "Popen", popen)
    job = sup.start("s", "d", py("import time; time.sleep(30)"))
    assert wait_for(lambda: job.state == "running")
    assert not job.missing and job.restarts == 1


def test_an_error_in_the_supervision_frees_the_radio(sup, monkeypatch):
    def broken(*_a, **_k):
        raise RuntimeError("surprise")

    monkeypatch.setattr(supervisor.streamloss, "split", broken)
    job = sup.start("s", "d", py("print('x', flush=True); import time; time.sleep(30)"))
    assert wait_for(lambda: job.state == "failed")
    assert any("surprise" in line for line in job.log)
    assert wait_for(lambda: sup.leases.holder("d") is None)
    monkeypatch.undo()
    monkeypatch.setattr(sup, "backoff", None)
    job = sup.start("t", "d", py("raise SystemExit(3)"))
    assert wait_for(lambda: job.state == "failed" and sup.leases.holder("d") is None)
    assert "could not go on" in job.log[-1] and job.restart  # recovery starts it again


# -- files ------------------------------------------------------------------------------


def test_a_file_reaches_the_disk_before_it_replaces_the_old_one(tmp_path, monkeypatch):
    order = []
    real_sync, real_replace = fileio.os.fsync, fileio.os.replace
    monkeypatch.setattr(fileio.os, "fsync", lambda fd: (order.append("sync"), real_sync(fd)))
    monkeypatch.setattr(
        fileio.os, "replace", lambda a, b: (order.append("replace"), real_replace(a, b))
    )
    (tmp_path / "new").write_text("{}")
    fileio.replace(tmp_path / "new", tmp_path / "state.json")
    assert order == ["sync", "replace"] and (tmp_path / "state.json").read_text() == "{}"
    (tmp_path / "folder").mkdir()
    fileio.replace(tmp_path / "folder", tmp_path / "moved")  # nothing to sync
    assert (tmp_path / "moved").is_dir()


def test_a_switch_that_cannot_be_saved_is_told(tmp_path):
    from sdrbox.autopilot import Autopilot

    m = make_manager()
    (tmp_path / "file").write_text("")
    p = Autopilot(m, state_file=tmp_path / "file" / "autopilot.json")
    p.set(recover=False)
    assert "a restart brings the old ones back" in said(m)["autopilot switches"][1]
    p.state_file = tmp_path / "autopilot.json"
    p.set(recover=True)
    assert "autopilot switches" not in said(m)


def test_a_damaged_salt_is_made_anew(tmp_path):
    from sdrbox.gadgets import salt

    path = tmp_path / "bestiary.salt"
    for left in (b"\xff\xfe\x00", b"\0" * 33, b""):
        path.write_bytes(left)
        made = salt(path)
        assert len(made) == 32 and salt(path) == made
