import asyncio
import io
import os
import socket
import threading

import pytest

from sdrbox import alerts, cli, watchdog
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
