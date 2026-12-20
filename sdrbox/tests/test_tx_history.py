"""Audit summaries never open a radio, arm a request or spawn a DSP helper."""

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sdrbox.web import create_app

from sdrbox import txconsole

STAMP = "2026-01-01T01:02:03+00:00"


@pytest.fixture
def console(tmp_path):
    def unexpected(*args, **kwargs):
        pytest.fail("history must not start a process")

    return txconsole.TxConsole(
        manager=SimpleNamespace(),
        guard=None,
        conf=txconsole.ConsoleConfig(audit_log=tmp_path / "audit.jsonl"),
        allow_tx=False,
        token_set=True,
        popen=unexpected,
        control_popen=unexpected,
    )


def test_summary_only_releases_typed_fields_and_preserves_log(console):
    assert console.audit_tail() == []
    console.audit(
        "fire",
        freq=432500000,
        mode="cw",
        gain=0,
        driver="hackrf",
        amp=False,
        text="private",
        callsign="private",
        client="private",
        output=["private"],
        argv=["private"],
        arm_id="private",
        recording="private",
        plan={"text": "private"},
    )
    console.audit(
        "refused",
        freq=["private"],
        mode={"name": "private"},
        reason="private",
        driver="private",
        gain=float("inf"),
        amp="private",
        device="private",
    )
    original = console.audit_path.read_bytes()
    app = create_app(console.manager, token="example")
    console.routes(app)
    client = TestClient(app)
    try:
        assert client.get("/api/tx/audit").status_code == 401
        client.headers["Authorization"] = "Bearer example"
        response = client.get("/api/tx/audit")
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert "private" not in response.text
        refused, fire = response.json()
        assert set(refused) == {"time", "event"} and refused["event"] == "refused"
        assert fire.pop("time")
        assert fire == {
            "freq": 432500000,
            "mode": "cw",
            "gain": 0,
            "driver": "hackrf",
            "amp": False,
            "event": "fire",
        }
        console.token_set = False
        assert client.get("/api/tx/audit").status_code == 403
    finally:
        client.close()
    assert not console.armed and console.current is None
    assert b"private" in original and console.audit_path.read_bytes() == original


def test_tail_limits_and_invalid_lines(console):
    def line(**kw):
        return json.dumps({"event": "ended", "time": STAMP, **kw}).encode() + b"\n"

    path = console.audit_path
    path.write_bytes(
        line(freq=1)
        + b"x" * txconsole.AUDIT_WINDOW
        + b"\n"
        + line(extra="x" * txconsole.AUDIT_LINE)
        + b"[]\n\xff\n"
        + b"[" * 2000
        + b"]" * 2000
        + b"\n"
        + line(event="unrecognized")
        + line(time="invalid")
        + line(seconds=2, stopped="private", exit_code=-2)
    )
    assert console.audit_tail() == [
        {"event": "ended", "time": STAMP, "seconds": 2, "stopped": True, "exit_code": -2}
    ]
    path.write_bytes(b"".join(line(freq=i) for i in range(1, 550)))
    rows = console.audit_tail(10000)
    assert len(rows) == 500
    assert rows[0]["freq"] == 549 and rows[-1]["freq"] == 50
    assert console.audit_tail(0) == rows[:1]


@pytest.mark.fault
def test_audit_reader_capacity_recovers_on_failure(console, monkeypatch):
    def failed(*args):
        raise OSError("private")

    with monkeypatch.context() as patch:
        patch.setattr(txconsole.fileio, "read_tail_lines", failed)
        for _ in range(txconsole.AUDIT_READERS + 1):
            with pytest.raises(txconsole.ConsoleError) as err:
                console.audit_tail()
            assert err.value.status == 503 and "private" not in str(err.value)
    with console._audit_readers, console._audit_readers:
        with pytest.raises(txconsole.ConsoleError) as err:
            console.audit_tail()
        assert err.value.status == 429
    assert console.audit_tail() == []
