"""Pass diagnostics must distinguish reception, decoding and no observation."""

from datetime import UTC, datetime, timedelta

import pytest
from sdrbox.scheduler import Run

from sdrbox import satobservations, satpictures

START = datetime(2026, 12, 26, 3, 40, tzinfo=UTC)


def _run(**kw):
    return Run("passes", "meteor", "airspy", START, START + timedelta(minutes=13),
               satellite="METEOR-M2-4", **kw)  # fmt: skip


@pytest.mark.parametrize(
    "fields, signal, hint",
    [
        ({"state": "failed", "heard": True}, "unknown", "error"),
        ({"state": "waiting", "heard": True}, "unknown", "Wait"),
        ({"state": "empty", "frames": 0}, "unknown", "LRPT"),
        ({"state": "empty", "frames": 5}, "evidence", "pipeline"),
        ({"state": "done"}, "evidence", "Open"),
        ({"state": "empty", "kind": "signals", "heard": True}, "evidence", "Doppler"),
        ({"state": "empty", "kind": "signals", "heard": False}, "not_detected", "antenna"),
        ({"state": "empty", "kind": "signals", "needs_gr": True}, "unknown", "gr-satellites"),
    ],
)
def test_only_current_results_can_support_a_signal_finding(fields, signal, hint):
    run = _run()
    note = {
        "id": "20261226T034000Z_meteor-m2-4",
        "schedule": run.schedule,
        "satellite": run.satellite,
        "capture": satobservations.capture(run),
        **fields,
    }
    [row] = satobservations.History().recent([note])
    assert row["signal"] == signal and hint in row["next"]
    assert row["decoder"] == fields["state"] and row["pass_id"] == note["id"]


def test_no_guesses_from_missing_manual_or_legacy_observations():
    history = satobservations.History()
    history.unstarted(_run(manual=True, status="failed"))
    assert history.recent([{"state": "empty", "schedule": "old"}]) == []
    run = _run(status="skipped", rule="booked", reason="private booking")
    history.unstarted(run)
    [row] = history.recent([])
    assert row["rule"] == "booked" and row["signal"] == "unknown"
    assert "private" not in str(row) and row["decoder"] == "not_run"


def test_limits_and_queue_pressure_do_not_turn_into_a_reception_result():
    worker = satpictures.Worker(None)
    run = _run(status="done")
    for _ in range(satpictures.MAX_WAITING + 1):
        worker.put("pass", (run, None))
    [row] = worker.history.recent([])
    assert row["capture"] == "queue_full" and row["signal"] == "unknown"
    for i in range(satobservations.LIMIT + 3):
        run.schedule = str(i) + "x" * 256
        worker.history.record(run, "no_recording")
    rows = worker.history.recent([])
    assert len(rows) == satobservations.LIMIT
    assert rows[0]["schedule"].startswith(str(i))
    assert len(rows[0]["schedule"]) == satobservations.MAX_NAME
    assert all(r["capture"] == "no_recording" for r in rows)


def test_decode_jobs_survive_a_mixed_or_full_queue(monkeypatch):
    monkeypatch.setattr(satpictures, "MAX_WAITING", 2)
    worker = satpictures.Worker(None)
    worker.put("decode", "already-waiting")
    worker.put("pass", (_run(status="done"), None))
    worker.put("pass", (_run(status="failed"), None))
    assert worker.queue[0] == ("decode", "already-waiting")
    assert worker.queue[1][1][0].status == "failed"
    worker.put("decode", "another-waiting")
    worker.put("pass", (_run(status="done"), None))
    assert list(worker.queue) == [("decode", "already-waiting"), ("decode", "another-waiting")]
    assert [row["capture"] for row in worker.history.recent([])] == ["queue_full"] * 3
