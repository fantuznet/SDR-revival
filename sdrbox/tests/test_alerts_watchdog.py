import asyncio
import io
import os
import socket
import threading

import pytest

from sdrbox import alerts, cli, health, watchdog
from sdrbox import config as cfg


def res(device, check, status, detail="x"):
    return {"device": device, "check": check, "status": status, "detail": detail}


def test_parse_rejects_bad_sections():
    assert alerts.parse(None) is None and alerts.parse({}) is None
    for bad in (
        "ntfy",
        {"ntfy": "ftp://x"},
        {"level": "WARN"},  # no target
        {"ntfy": "https://n/t", "level": "INFO"},
        {"email": {"to": "a@b"}},
        {"ntfy": "https://n/t", "repeat_hours": "often"},
    ):
        with pytest.raises(alerts.AlertError):
            alerts.parse(bad)
    s = alerts.parse({"email": {"to": "a@b", "smtp": "m:587"}, "webhook": "https://h/x"})
    assert s.email["to"] == ["a@b"] and s.targets == ["webhook", "email"]


def test_stations_file_check_catches_a_bad_alerts_section():
    base = {"devices": {}, "stations": {}}
    cfg.parse(dict(base, alerts={"ntfy": "https://ntfy.sh/t"}))
    with pytest.raises(cfg.ConfigError):
        cfg.parse(dict(base, alerts={"ntfy": "nope"}))


def test_new_reminder_and_resolved():
    now = [1000.0]
    sent = []
    s = alerts.parse({"ntfy": "https://n/t", "repeat_hours": 1, "ignore": ["usb"]})
    a = alerts.Alerter(s, "club", lambda s, t, x, p: sent.append((t, x, p)) or {"ntfy": "ok"},
                       lambda: now[0])  # fmt: skip
    ok = [res("rtl-1", "present", "PASS")]
    a.evaluate(ok)
    assert sent == []
    bad = [res("rtl-1", "present", "FAIL", "missing"), res("k", "usb", "FAIL"),
           res("disk", "free space", "WARN")]  # fmt: skip
    a.evaluate(bad)
    assert sent == [("sdrbox club: 1 new problem(s)", "FAIL rtl-1 present: missing", "high")]
    now[0] += 600
    a.evaluate(bad)
    assert len(sent) == 1  # no repeat within the hour
    now[0] += 3600
    a.evaluate(bad)
    assert sent[-1][0] == "sdrbox club: still failing" and "(for 1 h)" in sent[-1][1]
    a.evaluate(ok)
    assert sent[-1][0] == "sdrbox club: resolved" and sent[-1][2] == "default"
    assert a.status()["open"] == []


def test_warn_level_and_send_reports_each_target():
    posted, mailed = [], []
    s = alerts.parse({"ntfy": "https://n/t", "webhook": "https://h/x", "level": "WARN",
                      "email": {"to": ["a@b"], "smtp": "m"}})  # fmt: skip

    def post(url, body, headers):
        if "h/x" in url:
            raise OSError("refused")
        posted.append((url, body, headers))

    out = alerts.send(s, "T", "body", post=post, mail=lambda c, t, x: mailed.append(t))
    assert out == {"ntfy": "ok", "webhook": "refused", "email": "ok"}
    assert posted[0][2]["Title"] == "T" and mailed == ["T"]
    a = alerts.Alerter(s, "h", lambda *a: {})
    assert a.evaluate([res("disk", "free space", "WARN")])


def test_webhook_response_body_is_not_retained(monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self, amount):
            assert amount == alerts.RESPONSE_PROBE_BYTES
            return b"x"

    seen = []

    def open_(request, timeout):
        seen.append((request.method, timeout, request.data))
        return Response()

    monkeypatch.setattr(alerts.urllib.request, "urlopen", open_)
    alerts._post("https://example.test/hook", b"body", {"Content-Type": "text/plain"})
    assert seen == [("POST", alerts.TIMEOUT, b"body")]


def test_cli_without_alerts_section(tmp_path):
    f = tmp_path / "s.yaml"
    f.write_text("devices: {}\nstations: {}\n")
    out = io.StringIO()
    assert cli.main(["--config", str(f), "alerts", "test"], out) == 2
    assert "no `alerts:` section" in out.getvalue()


def test_extension_subscribes_to_health(monkeypatch):
    from types import SimpleNamespace

    subs = {}
    manager = SimpleNamespace(settings=SimpleNamespace(demo=False),
                              subscribe=lambda e, fn: subs.setdefault(e, fn))  # fmt: skip
    conf = SimpleNamespace(sections={"alerts": {"ntfy": "https://n/t"}})
    seen = threading.Event()
    monkeypatch.setattr(alerts.Alerter, "evaluate", lambda self, r: seen.set())
    ext = alerts.make_extension(None, conf, manager)
    assert not ext.status()["can_test"]
    editable = alerts.make_extension(SimpleNamespace(allow_edit=True), conf, manager)
    assert editable.status()["can_test"]
    ext.attach(manager)
    subs["health"](results=[res("a", "b", "FAIL")])
    assert seen.wait(2)
    assert alerts.make_extension(None, SimpleNamespace(sections={}), manager) is None


def test_a_sign_of_life_after_each_health_check(monkeypatch):
    from types import SimpleNamespace

    url = "https://hc.example/secret"
    asked, wrong = [], []

    def call(address):
        asked.append(address)
        if wrong:
            raise OSError(f"cannot reach {address}")

    monkeypatch.setattr(alerts, "_call", call)
    subs = {}
    manager = SimpleNamespace(settings=SimpleNamespace(demo=False), health_checks=[],
                              subscribe=lambda e, fn: subs.setdefault(e, fn))  # fmt: skip
    conf = SimpleNamespace(sections={"alerts": {"heartbeat": url}})
    ext = alerts.make_extension(None, conf, manager)
    ext.attach(manager)
    ext._evaluate([res("a", "b", "FAIL")])  # a problem is told by the alerts, the box lives
    assert asked == [url] and ext.status()["heartbeat"]["last"]
    ext._evaluate([res("sdrbox", health.STUCK, "FAIL")])  # the checks hang: silence tells it
    assert len(asked) == 1
    wrong.append(1)
    said = []
    for _ in range(3):
        ext._evaluate([])
        said.append([r for check in manager.health_checks for r in check()])
    assert said[0] == said[1] == [] and said[2][0].check == "heartbeat"
    assert "secret" not in said[2][0].detail and "secret" not in str(ext.status())
    wrong.clear()
    ext._evaluate([])
    assert not [r for check in manager.health_checks for r in check()]
    assert alerts.send_test(alerts.parse({"heartbeat": url})) == {"heartbeat": "ok"}
    with pytest.raises(alerts.AlertError, match="heartbeat"):
        alerts.parse({"heartbeat": "ping me"})


# -- watchdog -------------------------------------------------------------------


def test_interval_only_under_systemd():
    assert watchdog.interval({}) is None
    assert watchdog.interval({"WATCHDOG_USEC": "180000000"}) == 90.0
    assert watchdog.interval({"WATCHDOG_USEC": "1000", "WATCHDOG_PID": str(os.getpid())}) == 1.0
    assert watchdog.interval({"WATCHDOG_USEC": "180000000", "WATCHDOG_PID": "1"}) is None
    assert watchdog.interval({"WATCHDOG_USEC": "x"}) is None


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="no unix sockets")
def test_notify_reaches_the_socket(tmp_path):
    path = str(tmp_path / "n.sock")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    srv.bind(path)
    try:
        assert watchdog.notify("WATCHDOG=1", {"NOTIFY_SOCKET": path})
        assert srv.recv(100) == b"WATCHDOG=1"
    finally:
        srv.close()
    assert not watchdog.notify("READY=1", {})
    assert not watchdog.notify("READY=1", {"NOTIFY_SOCKET": str(tmp_path / "none")})


def test_no_ping_while_the_manager_is_stuck():
    from types import SimpleNamespace

    lock = threading.RLock()
    m = SimpleNamespace(_lock=lock)
    assert watchdog.alive(m, 0.1)
    held = threading.Event()
    release = threading.Event()

    def hold():
        with lock:
            held.set()
            release.wait(5)

    t = threading.Thread(target=hold)
    t.start()
    held.wait(2)
    assert not watchdog.alive(m, 0.1)
    release.set()
    t.join()

    pings = []

    async def two_rounds():
        task = asyncio.create_task(watchdog.run(m, 0.01, pings.append))
        await asyncio.sleep(0.1)
        task.cancel()

    asyncio.run(two_rounds())
    assert pings and set(pings) == {"WATCHDOG=1"}


def test_schedule_conflicts_are_explicit_and_follow_alert_policy():
    target = {"ntfy": "https://n/t"}
    assert not alerts.parse(target).schedule_conflicts
    for invalid in (True, 1, "yes"):
        with pytest.raises(alerts.AlertError):
            alerts.parse(dict(target, schedule_conflicts=invalid))
    conf = alerts.parse(dict(target, schedule_conflicts=True, level="WARN"))
    assert conf.schedule_conflicts
    alerter = alerts.Alerter(conf, "box", lambda *_: {})
    problem = [res("rx", "schedule_conflict", "WARN")]
    assert len(alerter.evaluate(problem)) == 1
    assert not alerter.evaluate(problem)
    assert not alerter.evaluate([], plan_known=False)
    assert "resolved" in alerter.evaluate([])[0][0]
    conf.ignore.append("schedule_conflict")
    assert not alerter.evaluate(problem)


def test_conflict_alerts_do_not_include_booking_notes_or_modify_health(monkeypatch):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    now = datetime(2026, 12, 1, tzinfo=UTC)
    run = SimpleNamespace(
        schedule="wx",
        device="r2",
        rule="booked",
        reason="private booking note",
        start=now + timedelta(minutes=10),
        status="skipped",
        lost_to="reserved",
        booking=None,
    )
    scheduler = SimpleNamespace(now=lambda: now, plan=lambda *_a, **_kw: [run, run])
    manager = SimpleNamespace(scheduler=scheduler)
    conf = SimpleNamespace(
        sections={
            "alerts": {
                "webhook": "https://example.test/alerts",
                "schedule_conflicts": True,
                "level": "WARN",
            }
        }
    )
    delivered = []
    seen = threading.Event()

    def record(self, results):
        delivered.extend(results)
        seen.set()

    monkeypatch.setattr(alerts.Alerter, "evaluate", record)
    ext = alerts.make_extension(None, conf, manager)
    health = []
    ext.on_health(health)
    assert seen.wait(2)
    assert health == [] and len(delivered) == 1
    assert "booked" in delivered[0]["detail"] and "private" not in str(delivered)


def test_slow_forecast_does_not_drop_a_health_failure(monkeypatch):
    from types import SimpleNamespace

    started, release, delivered, done = (threading.Event() for _ in range(4))

    def wait_for_plan(_planner):
        started.set()
        release.wait(3)
        return []

    def record(self, results, *, plan_known=True):
        if plan_known:
            done.set()
        elif results == [res("rx", "power", "FAIL")]:
            delivered.set()

    monkeypatch.setattr(alerts, "upcoming_conflicts", wait_for_plan)
    monkeypatch.setattr(alerts.Alerter, "evaluate", record)
    settings = {"webhook": "https://example.test", "schedule_conflicts": True, "level": "WARN"}
    ext = alerts.make_extension(
        None, SimpleNamespace(sections={"alerts": settings}), SimpleNamespace(scheduler=object())
    )
    ext.on_health([])
    try:
        assert started.wait(2)
        ext.on_health([res("rx", "power", "FAIL")])
        assert delivered.wait(2)
    finally:
        release.set()
        assert done.wait(2)
