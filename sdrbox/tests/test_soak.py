"""Soak: `sdrbox serve --simulate demo` for a long time under churn.

A box runs for months. This drives the real server process the way the
dashboard, schedules and scrapers do (start/stop stations, status polls,
live event streams, message searches, metrics) and checks that it stays
up and that its memory, threads and open files level off instead of growing.

Not part of the normal run (marker "soak"):

    SDRBOX_SOAK_SECONDS=60 pytest -m soak tests/test_soak.py

The nightly workflow runs it for 30 minutes and keeps the samples
(soak-samples.csv) as an artifact.
"""

from __future__ import annotations

import csv
import json
import os
import random
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.soak

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "stations.yaml"
SECONDS = float(os.environ.get("SDRBOX_SOAK_SECONDS", "60"))
SAMPLES = Path(os.environ.get("SDRBOX_SOAK_SAMPLES", "soak-samples.csv"))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def proc_stats(pid: int) -> dict:
    status = Path(f"/proc/{pid}/status").read_text()
    fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
    return {
        "rss_kb": int(fields["VmRSS"].split()[0]),
        "threads": int(fields["Threads"]),
        "fds": len(os.listdir(f"/proc/{pid}/fd")),
    }


def children(pid: int) -> int:
    try:
        return len(Path(f"/proc/{pid}/task/{pid}/children").read_text().split())
    except OSError:
        return 0


def call(url, method="GET", timeout=10):
    req = urllib.request.Request(url, method=method, headers={"X-Sdrbox": "1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def test_server_levels_off_under_churn(tmp_path):
    stations = tmp_path / "stations.yaml"
    shutil.copy(EXAMPLE, stations)
    names = list(yaml.safe_load(stations.read_text())["stations"])
    port = free_port()
    log = (tmp_path / "server.log").open("w")
    proc = subprocess.Popen(
        [
            sys.executable, "-m", "sdrbox.cli", "--config", str(stations), "--simulate", "demo",
            "serve", "--host", "127.0.0.1", "--port", str(port),
            "--token-file", str(tmp_path / "no-token"),
            "--health-interval", "2", "--health-log", str(tmp_path / "health.log"),
            "--data-dir", str(tmp_path / "data"), "--db", str(tmp_path / "messages.db"),
        ],
        stdout=log, stderr=subprocess.STDOUT,
    )  # fmt: skip
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(200):
            try:
                if call(url + "/api/status", timeout=1)[0] == 200:
                    break
            except OSError:
                pass
            assert proc.poll() is None, (tmp_path / "server.log").read_text()
            time.sleep(0.1)
        else:
            pytest.fail("server did not come up:\n" + (tmp_path / "server.log").read_text())

        rng = random.Random(1)
        samples, errors, requests = [], [], 0
        start = time.monotonic()
        next_sample = start
        while time.monotonic() - start < SECONDS:
            assert proc.poll() is None, "server died:\n" + (tmp_path / "server.log").read_text()
            name = rng.choice(names)
            action = rng.choice(
                ["start", "stop", "status", "status", "messages", "metrics", "events", "log"]
            )
            try:
                if action in ("start", "stop"):
                    code, _ = call(f"{url}/api/stations/{name}/{action}", "POST")
                    ok = code in (
                        200,
                        409,
                        404,
                        503,
                    )  # busy device or unknown station: refused cleanly
                elif action == "status":
                    code, body = call(url + "/api/status")
                    ok = code == 200 and "devices" in json.loads(body)
                elif action == "messages":
                    code, _ = call(url + "/api/messages?q=a&limit=50")
                    ok = code in (200, 404)
                elif action == "metrics":
                    code, _ = call(url + "/metrics")
                    ok = code in (200, 404)
                elif action == "log":
                    code, _ = call(f"{url}/api/stations/{name}/log")
                    ok = code in (200, 404)
                else:  # a browser tab that opens the live stream and goes away
                    with urllib.request.urlopen(url + "/api/events", timeout=5) as r:
                        r.readline()
                    code, ok = 200, True
            except OSError as exc:
                code, ok = str(exc), False
            requests += 1
            if not ok:
                errors.append((action, name, code))
            now = time.monotonic()
            if now >= next_sample:
                samples.append(
                    {
                        "t": round(now - start, 1),
                        **proc_stats(proc.pid),
                        "children": children(proc.pid),
                    }
                )
                next_sample = now + max(1.0, SECONDS / 200)
        samples.append(
            {
                "t": round(time.monotonic() - start, 1),
                **proc_stats(proc.pid),
                "children": children(proc.pid),
            }
        )
    finally:
        proc.terminate()
        try:
            proc.wait(15)
        except subprocess.TimeoutExpired:
            proc.kill()
            pytest.fail("server ignored SIGTERM for 15 s")
        log.close()

    with SAMPLES.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(samples[0]))
        w.writeheader()
        w.writerows(samples)

    assert proc.returncode in (0, -15), (tmp_path / "server.log").read_text()[-3000:]
    assert len(errors) <= requests * 0.01, errors[:20]
    # Level off: compare the last third with the end of the first third (after
    # warm-up: imports, caches, the store's first pages).
    third = max(1, len(samples) // 3)
    early, late = samples[third - 1], samples[-1]
    print(f"{requests} requests, {len(errors)} refused; early {early}, late {late}")
    assert late["threads"] <= early["threads"] + 8, (early, late)
    assert late["fds"] <= early["fds"] + 16, (early, late)
    assert late["rss_kb"] <= early["rss_kb"] * 1.5 + 20_000, (early, late)
    assert late["children"] <= max(s["children"] for s in samples[: third + 1]) + 2
