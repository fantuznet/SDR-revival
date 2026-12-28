"""One bounded planner process for all trial frequencies, separate from live radios."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sdrbox import bearingplan as bp


@pytest.fixture
def client():
    app = FastAPI()
    bp.BearingPlan().routes(app)
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize(
    "change",
    [
        {"frequencies": "28," * 16 + "145"},
        {"frequencies": "0" * 32 + "1"},
        {"frequencies": "1e307"},
        {"frequencies": "0.0001"},
        {"frequencies": "145, ,433"},
        {"frequencies": "7.01G"},
        {"frequencies": ["145"]},
        {"spacing": False},
        {"spacing": 1001},
        {"method": "phase"},
        {"channels": True},
        {"channels": 6},
        {"antenna": ["omni"]},
        {"clock": "--help"},
        {"files": "capture"},
    ],
)
def test_rejects_before_start(client, monkeypatch, change):
    monkeypatch.setattr(bp, "sdrdsp_json", lambda *a, **kw: pytest.fail("started a process"))
    res = client.post("/api/bearing/plan", json={"frequencies": "145", **change})
    assert res.status_code == 400


def test_plan_recovery_and_fixed_arguments(client, monkeypatch):
    calls = []

    def run(argv, timeout, slot, owner):
        assert timeout == 10 and not owner.is_set()
        calls.append((argv, slot))
        if len(calls) == 1:
            raise bp.PanelError("private subprocess log")
        return {"plans": [], "qualification": []}

    monkeypatch.setattr(bp, "sdrdsp_json", run)
    data = {"frequencies": "145,433920k", "method": "triangle", "channels": 3}
    failed = client.post("/api/bearing/plan", json=data)
    assert failed.status_code == 503 and "private" not in failed.text
    assert client.post("/api/bearing/plan", json=data).status_code == 200
    assert calls[0] == calls[1]
    assert calls[0][0] == [
        "configure", "--freq", "145000000", "--freq", "433920000", "--spacing", "3",
        "--channels", "3", "--method", "triangle",
    ]  # fmt: skip
