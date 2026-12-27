"""The System page's API (sdrbox/system.py): read-only panels, guarded actions."""

import math
import os
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor
from sdrbox.web import create_app

from sdrbox import alerts, system
from sdrbox import config as cfg

TOKEN = "system-test-token"


# Data disk, cleaner, flash wear, backups and doctor are Linux tools; on
# Windows the page says so (test_windows_says_linux_only).
linux_only = pytest.mark.skipif(os.name == "nt", reason="a Linux tool of the box")


def make_client(example_config_path, tmp_path, *, allow_edit=True, demo=True, sections=None):
    conf = cfg.load(example_config_path)
    if sections:
        conf.sections.update(sections)
    m = Manager(
        conf,
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=demo, data_dir=tmp_path / "data"),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    (tmp_path / "backups").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data").mkdir(exist_ok=True)
    db = tmp_path / "messages.db"
    with sqlite3.connect(db) as con:
        con.execute("create table if not exists t (x)")
    args = SimpleNamespace(
        simulate="demo" if demo else None,
        allow_edit=allow_edit,
        config=str(example_config_path),
        data_dir=str(tmp_path / "data"),
        backup_dir=str(tmp_path / "backups"),
        archive_dir=None,
        db=str(db),
    )
    ext = system.make_extension(args, conf, m)
    app = create_app(m, autostart=False, health_interval=3600, extensions=[ext], token=TOKEN)
    return TestClient(app, headers={"X-Sdrbox": "1", "Authorization": f"Bearer {TOKEN}"})


@pytest.fixture
def client(example_config_path, tmp_path):
    with make_client(example_config_path, tmp_path) as c:
        yield c


def wait_job(c, url, key="running", timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        res = c.get(url).json()
        state = res.get("job", res)
        if not state.get(key):
            return res
        time.sleep(0.05)
    raise AssertionError(f"{url} still running")


def test_every_endpoint_needs_the_login(client):
    for url in (
        "/api/system/storage",
        "/api/system/backups",
        "/api/system/report",
        "/api/system/biastee",
        "/api/system/alerts",
        "/api/system/host",
    ):
        r = client.get(url, headers={"Authorization": ""})
        assert r.status_code == 401, url
    r = client.post("/api/system/backups", headers={"Authorization": ""})
    assert r.status_code == 401
    # The browser's same-site header, as every other POST.
    r = client.post("/api/system/backups", headers={"X-Sdrbox": ""})
    assert r.status_code == 403


@linux_only
def test_storage_in_simulation(client, tmp_path):
    d = client.get("/api/system/storage").json()
    assert d["data_dir"] == str(tmp_path / "data")
    assert d["simulate"] is True and d["device"] is None  # disks not probed
    assert d["usage"]["total"] > 0 and d["usage"]["free"] <= d["usage"]["total"]
    assert d["free_goal"] > 0
    assert d["wear"]["media_name"] and "system runs from" in d["wear"]["report"]
    assert "sdrbox storage status" in d["commands"]


@linux_only
def test_back_up_verify_and_plan(client, tmp_path, example_config_path):
    d = client.get("/api/system/backups").json()
    assert d["dir"] == str(tmp_path / "backups")  # --simulate: the --backup-dir folder
    assert d["archives"] == [] and d["editable"] is True
    assert "sudo sdrbox restore" in d["commands"]["restore"]
    r = client.post("/api/system/backups")
    assert r.status_code == 200 and r.json()["kind"] == "backup"
    d = wait_job(client, "/api/system/backups")
    job = d["job"]
    assert job["ok"], job
    # A simulation backs up its own stations file and database only.
    assert job["result"]["items"] == ["stations", "messages"]
    assert job["result"]["problems"] == []
    [arc] = d["archives"]
    assert arc["name"] == job["result"]["name"] and arc["size"] > 0
    r = client.post("/api/system/backups/verify", json={"name": arc["name"]})
    assert r.status_code == 200
    job = wait_job(client, "/api/system/backups")["job"]
    assert job["kind"] == "verify" and job["result"]["whole"] is True
    plan = client.get("/api/system/backups/plan", params={"name": arc["name"]}).json()
    assert plan["count"] == 2
    assert str(example_config_path.resolve()) in plan["files"]
    # Nothing was restored: the plan only lists.
    assert sorted(p.name for p in (tmp_path / "backups").iterdir()) == [arc["name"]]


@linux_only
def test_archive_names_are_checked(client, tmp_path):
    for name in ("../stations.yaml", "x.tar.gz", "sdrbox-backup-../../etc.tar.gz"):
        r = client.get("/api/system/backups/plan", params={"name": name})
        assert r.status_code == 404, name
        r = client.post("/api/system/backups/verify", json={"name": name})
        assert r.status_code == 404, name
    link = tmp_path / "backups" / "sdrbox-backup-link.tar.gz"
    link.symlink_to(tmp_path / "messages.db")
    assert client.get("/api/system/backups").json()["archives"] == []
    assert client.get("/api/system/backups/plan", params={"name": link.name}).status_code == 404


@linux_only
def test_a_broken_archive_is_reported(client, tmp_path):
    bad = tmp_path / "backups" / "sdrbox-backup-bad.tar.gz"
    bad.write_bytes(b"not a gzip file")
    r = client.get("/api/system/backups/plan", params={"name": bad.name})
    assert r.status_code == 422
    client.post("/api/system/backups/verify", json={"name": bad.name})
    job = wait_job(client, "/api/system/backups")["job"]
    assert job["result"]["whole"] is False and job["result"]["problems"]


def test_actions_need_allow_edit(example_config_path, tmp_path):
    with make_client(example_config_path, tmp_path, allow_edit=False) as c:
        assert c.get("/api/system/backups").json()["editable"] is False
        r = c.post("/api/system/backups")
        assert r.status_code == 403 and "--allow-edit" in r.json()["detail"]
        assert c.post("/api/system/backups/verify", json={"name": "x"}).status_code == 403
        assert c.post("/api/system/alerts/test").status_code == 403
        assert c.post("/api/alerts/test").status_code == 403
        assert list((tmp_path / "backups").iterdir()) == []


@linux_only
def test_diagnostics_report_in_simulation(client, monkeypatch):
    from sdrbox import doctor

    ran = []

    def fake_run(argv, timeout):
        ran.append(argv[0])
        return 0, "token: abc123 and fine"

    monkeypatch.setattr(doctor, "run", fake_run)
    assert client.get("/api/system/report").json()["running"] is False
    r = client.post("/api/system/report")
    assert r.status_code == 200
    d = wait_job(client, "/api/system/report")
    assert d["ok"], d
    text = d["result"]
    assert text.startswith("# sdrbox doctor report")
    assert "Simulated radios" in text and "Stations file check" in text
    assert "abc123" not in text and "<redacted>" in text
    # Only probes of this computer, never a radio's tool.
    assert set(ran) <= {"cat", "uname", "uptime", "free", "df"}


def test_windows_says_linux_only(client, tmp_path, monkeypatch):
    monkeypatch.setattr(system, "WINDOWS", True)
    monkeypatch.setenv("SDRBOX_ROOT", str(tmp_path / "data"))
    d = client.get("/api/system/storage").json()
    assert d["windows"] is True and d["wear"] is None and d["clean"] is None
    assert d["usage"]["total"] > 0  # free space works everywhere
    d = client.get("/api/system/backups").json()
    assert d["unsupported"] is True and "Not on Windows" in d["problem"]
    assert f"in {tmp_path / 'data'}: stop the dashboard" in d["problem"]
    assert d["archives"] == [] and d["commands"] == {}
    d = client.get("/api/system/biastee").json()
    assert "sdrbox bias-tee set RADIO on|off" in d["commands"]  # there is no sudo there
    for r in (
        client.post("/api/system/backups"),
        client.post("/api/system/backups/verify", json={"name": "sdrbox-backup-x.tar.gz"}),
        client.get("/api/system/backups/plan", params={"name": "sdrbox-backup-x.tar.gz"}),
    ):
        assert r.status_code == 501 and "Linux tool" in r.json()["detail"]
    d = client.get("/api/system/host").json()
    assert d["tune"] == [] and d["board"]["key"] == "pc"
    assert not any("sudo" in c or "tune" in c for c in d["commands"].values())
    assert not (tmp_path / "backups").exists() or list((tmp_path / "backups").iterdir()) == []


def test_the_report_button_works_on_windows(client, monkeypatch):
    from sdrbox import doctor

    ran = []
    monkeypatch.setattr(system, "WINDOWS", True)
    monkeypatch.setattr(doctor.oscompat, "WINDOWS", True)
    monkeypatch.setattr(doctor, "run", lambda argv, timeout: ran.append(argv[0]) or (0, "ok"))
    assert client.get("/api/system/report").json()["command"] == "sdrbox doctor"
    assert client.post("/api/system/report").status_code == 200
    d = wait_job(client, "/api/system/report")
    assert d["ok"], d
    assert "Stations file check" in d["result"] and "sudo" not in d["result"].split("## ")[0]
    assert set(ran) == {"cmd"}  # simulated radios: no radio's tool


def test_report_probes_share_one_time_budget(monkeypatch):
    # Two reads can observe the same tick. At this tick, adding 1.5 to the
    # absolute clock crosses 512 and rounding used to inflate the budget.
    now = math.nextafter(511.0, 0.0)
    monkeypatch.setattr(system, "time", SimpleNamespace(monotonic=lambda: now))
    calls = []
    runner = system.deadline_runner(1.5, run=lambda argv, t: calls.append(t) or (0, "ok"))
    assert runner(["x"], 20)[0] == 0 and calls == [1.5]
    now += 0.25
    assert runner(["x"], 20)[0] == 0 and calls[-1] == 1.25
    assert runner(["x"], 0.5)[0] == 0 and calls[-1] == 0.5
    now += 0.25
    code, text = runner(["x"], 20)
    assert code == 124 and "time limit" in text and len(calls) == 3


def test_one_job_at_a_time():
    job, gate = system.Job(), threading.Event()
    assert job.start("a", gate.wait)
    assert not job.start("b", lambda: None)
    gate.set()
    for _ in range(100):
        if not job.state()["running"]:
            break
        time.sleep(0.01)
    assert job.state()["ok"] and job.start("b", lambda: 1)


def test_slow_probe_times_out_without_piling_up_threads():
    gate, runs = threading.Event(), []

    def slow():
        runs.append(1)
        gate.wait(5)
        return {"v": 1}

    c = system.Cached(slow, ttl=60, timeout=0.05)
    with pytest.raises(TimeoutError):
        c.get()
    with pytest.raises(TimeoutError):
        c.get()
    gate.set()
    c.timeout = 2
    assert c.get() == ({"v": 1}, None) and len(runs) == 1
    assert c.get() == ({"v": 1}, None) and len(runs) == 1  # cached
    bad = system.Cached(lambda: 1 / 0, ttl=60)
    value, error = bad.get()
    assert value is None and "ZeroDivisionError" in error


def test_bias_tee_table(client):
    d = client.get("/api/system/biastee").json()
    radios = {r["radio"]: r for r in d["radios"]}
    assert radios and "sdrbox bias-tee status" in d["commands"]
    for r in radios.values():
        assert r["support"]["can"] in ("yes", "some", "no", "unknown")
        assert r["setting"] in (True, False, None) and r["why"]
        assert "Simulated radio: nothing is switched." in r["notes"]


def test_bias_tee_reasons_and_warnings(example_config_path):
    conf = cfg.load(example_config_path)
    name = next(iter(conf.devices))
    st = conf.stations_for(name)[0]
    st.extra["bias_tee"] = True
    rows = system.bias_rows(conf, {}, demo=False)
    row = next(r for r in rows if r["radio"] == name)
    me = next(s for s in row["stations"] if s["name"] == st.name)
    assert me == {"name": st.name, "on": True, "why": "the station says on"}
    st.extra["bias_tee"] = "maybe"
    row = next(r for r in system.bias_rows(conf, {}, demo=False) if r["radio"] == name)
    assert any("bias_tee is true or false" in w for w in row["warnings"])


def test_alerts_unconfigured_and_in_the_demo(client, example_config_path, tmp_path):
    d = client.get("/api/system/alerts").json()
    assert d["configured"] is False and d["can_test"] is False
    sections = {"alerts": {"ntfy": "https://ntfy.example/secret-topic", "level": "WARN"}}
    with make_client(example_config_path, tmp_path / "b", sections=sections) as c:
        d = c.get("/api/system/alerts").json()
        assert d["configured"] and d["targets"] == ["ntfy"] and d["level"] == "WARN"
        assert "secret-topic" not in str(d)  # target kinds only
        assert d["can_test"] is False  # the demo sends nothing
        assert c.post("/api/system/alerts/test").status_code == 409
        assert c.post("/api/alerts/test").status_code == 409


def test_send_test_alert(example_config_path, tmp_path, monkeypatch):
    # Two requests can arrive on the same clock tick. At 4.01 s, adding
    # 60 and subtracting the start time rounds slightly above 60.
    monkeypatch.setattr(system, "time", SimpleNamespace(monotonic=lambda: 4.01))
    sent = []
    monkeypatch.setattr(
        alerts, "send", lambda s, title, text, prio: sent.append(title) or {"ntfy": "ok"}
    )
    sections = {"alerts": {"ntfy": "https://ntfy.example/topic"}}
    with make_client(example_config_path, tmp_path / "b", demo=False, sections=sections) as c:
        assert c.get("/api/system/alerts").json()["can_test"] is True
        r = c.post("/api/system/alerts/test")
        assert r.json() == {"results": {"ntfy": "ok"}, "ok": True}
        limited = c.post("/api/alerts/test")
        assert limited.status_code == 429
        assert limited.headers["retry-after"] == "60"
    assert len(sent) == 1 and sent[0].endswith("test alert")


def test_test_alert_concurrent_and_expiry(example_config_path, tmp_path, monkeypatch):
    started, finish = threading.Event(), threading.Event()
    sends = []
    now = [0.0]

    def send(*args):
        sends.append(now[0])
        started.set()
        assert finish.wait(10)
        return {"ntfy": "ok"}

    monkeypatch.setattr(alerts, "send", send)
    monkeypatch.setattr(system, "time", SimpleNamespace(monotonic=lambda: now[0]))
    sections = {"alerts": {"ntfy": "https://ntfy.example/topic"}}
    with make_client(example_config_path, tmp_path, demo=False, sections=sections) as c:
        path = "/api/system/alerts/test"
        result = []
        thread = threading.Thread(target=lambda: result.append(c.post(path).status_code))
        thread.start()
        try:
            assert started.wait(5)
            now[0] = 60.0
            assert c.post("/api/alerts/test").status_code == 409  # still sending
        finally:
            finish.set()
            thread.join(5)
        assert result == [200]
        assert c.post("/api/alerts/test").json() == {"ntfy": "ok"}
        now[0] = 119.9
        assert c.post(path).status_code == 429
        now[0] = 120.0
        assert c.post(path).status_code == 200
    assert sends == [0, 60, 120]


def test_bad_alerts_section(example_config_path, tmp_path):
    with make_client(example_config_path, tmp_path / "b", sections={"alerts": {"level": "X"}}) as c:
        d = c.get("/api/system/alerts").json()
        assert d["configured"] is False and "alerts" in d["error"]


def test_host_in_simulation(client, monkeypatch):
    monkeypatch.setattr(system, "WINDOWS", False)  # test_windows_says_linux_only has the other
    d = client.get("/api/system/host").json()
    assert d["simulate"] is True and d["gpus"] == [] and d["throttled"] is None
    assert d["updates"] == []
    assert d["tune"] and {"id", "kind", "state", "current", "want"} <= set(d["tune"][0])
    assert d["board"]["key"] in ("pc", "pi3", "pi4")
    assert d["commands"]["apply"] == "sudo sdrbox tune apply ID"


def test_system_page_is_a_dashboard_page(client):
    assert client.get("/system", headers={"Authorization": ""}).status_code == 200
    status = client.get("/api/status").json()
    assert status["panel_pages"]["/static/system.js"] == "system"


def test_backup_list_has_separate_scan_and_retention_budgets(tmp_path, monkeypatch):
    monkeypatch.setattr(system, "MAX_LISTED", 2)
    for i in (4, 1, 3, 2):
        item = tmp_path / f"sdrbox-backup-{i}.tar.gz"
        item.touch()
        os.utime(item, (i, i))
    (tmp_path / "sdrbox-backup-dir.tar.gz").mkdir()
    (tmp_path / "other").touch()
    monkeypatch.setattr(system, "MAX_SCANNED", 6)
    result = system.list_archives(tmp_path)
    assert [r["mtime"] for r in result["archives"]] == [4, 3]
    assert result["more"] == 2
    assert "truncated" not in result
    monkeypatch.setattr(system, "MAX_SCANNED", 1)
    partial = system.list_archives(tmp_path)
    assert partial["truncated"]
    assert len(partial["archives"]) <= 1


@linux_only
def test_private_service_status_only(example_config_path, tmp_path, monkeypatch):
    calls = []
    name = "sdrbox-backup-private.tar.gz"

    def request(operation, archive=""):
        calls.append((operation, archive))
        return {
            "list": {"archives": [{"name": name, "size": 1, "mtime": 2}]},
            "backup": {"name": name, "included": 1, "omitted": 0},
            "verify": {"name": name, "whole": True},
            "plan": {"name": name, "count": 2},
        }[operation]

    monkeypatch.setattr(system.archive_bridge, "request", request)
    monkeypatch.setattr(system.archive_bridge, "CONFIG", example_config_path)
    monkeypatch.setattr(system.SystemExtension, "private_service", lambda self: self.packaged)
    base = "/api/system/backups"
    with make_client(example_config_path, tmp_path, demo=False) as client:
        assert client.get(base).json()["private"]
        assert client.post(base).status_code == 200
        assert wait_job(client, base)["job"]["result"]["included"] == 1
        assert calls.count(("backup", "")) == 1
        assert client.post(base + "/verify", json={"name": name}).status_code == 200
        assert wait_job(client, base)["job"]["result"]["whole"]
        assert client.get(base + "/plan", params={"name": name}).json() == {
            "name": name,
            "count": 2,
        }
        for key in ("../bad", "bad"):
            assert client.get(base + "/plan", params={"name": key}).status_code == 404
        monkeypatch.setattr(system.SystemExtension, "private_service", lambda self: False)
        assert client.post(base).status_code == 503
        assert client.get(base + "/plan", params={"name": name}).status_code == 503
