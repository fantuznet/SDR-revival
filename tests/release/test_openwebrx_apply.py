"""01-install.sh touches the OpenWebRX+ container only when it changed (#116).

openwebrx_apply (scripts/lib.sh) runs against a fake `docker` that answers
from environment variables and logs every call, so no Docker is needed.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "scripts" / "lib.sh"
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(
    BASH is None or sys.platform == "win32", reason="Linux installer script; needs bash"
)

FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "$*" >> "$DOCKER_LOG"
case "$*" in
  *"config --hash openwebrx"*) [[ -n $WANT_HASH ]] && echo "openwebrx $WANT_HASH" ;;
  *"config --images"*) echo "slechev/openwebrxplus:1.2.133@sha256:abc" ;;
  "image inspect"*) [[ -n $IMG_WANT ]] && echo "$IMG_WANT" || exit 1 ;;
  *"config-hash"*) echo "$HAVE_HASH" ;;
  *"{{.Image}}"*) echo "$IMG_HAVE" ;;
  *"{{.State.Running}}"*) echo "$RUNNING" ;;
  *"{{.Id}} {{.State.StartedAt}}"*)
    if [[ -f $DOCKER_LOG.up && $RECREATE == 1 ]]; then echo "new 2026-12-19T10:00:00Z"
    else echo "old 2026-12-18T10:00:00Z"; fi ;;
  *" up -d "*) touch "$DOCKER_LOG.up"; exit "${UP_EXIT:-0}" ;;
  *) echo "unexpected: $*" >&2; exit 99 ;;
esac
"""


def apply(tmp_path, **env):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(0o755)
    log = tmp_path / "docker.log"
    base = {
        "WANT_HASH": "h1",
        "HAVE_HASH": "h1",
        "IMG_WANT": "sha256:img1",
        "IMG_HAVE": "sha256:img1",
        "RUNNING": "true",
        "RECREATE": "1",
    }
    full = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", DOCKER_LOG=str(log))
    full.update(base)
    full.update(env)
    r = subprocess.run(
        [BASH, "-c", f'source "{LIB}" && openwebrx_apply compose.yml'],
        capture_output=True,
        text=True,
        env=full,
        timeout=30,
    )
    calls = log.read_text().splitlines() if log.exists() else []
    return r, calls


def ups(calls):
    return [c for c in calls if " up -d " in f"{c} "]


def test_unchanged_running_container_is_left_alone(tmp_path):
    r, calls = apply(tmp_path)
    assert r.returncode == 0, r.stderr
    assert ups(calls) == []
    assert not any("restart" in c or "stop" in c for c in calls)
    assert "unchanged" in r.stdout and "left running" in r.stdout


def test_unchanged_stopped_container_stays_stopped(tmp_path):
    r, calls = apply(tmp_path, RUNNING="false")
    assert r.returncode == 0, r.stderr
    assert ups(calls) == []
    assert "stays stopped" in r.stdout


@pytest.mark.parametrize(
    ("env", "reason"),
    [
        ({"WANT_HASH": "h2"}, "service definition"),
        ({"IMG_WANT": "sha256:img2"}, "image"),
        ({"IMG_WANT": ""}, "not on this box yet"),
        ({"WANT_HASH": ""}, "service definition"),  # Compose cannot hash: let it decide
    ],
)
def test_a_change_is_applied_and_named(tmp_path, env, reason):
    r, calls = apply(tmp_path, **env)
    assert r.returncode == 0, r.stderr
    assert len(ups(calls)) == 1
    assert reason in r.stdout
    assert "recreated" in r.stdout


def test_compose_that_keeps_the_container_is_reported_truthfully(tmp_path):
    r, calls = apply(tmp_path, WANT_HASH="h2", RECREATE="0")
    assert r.returncode == 0, r.stderr
    assert len(ups(calls)) == 1
    assert "already matched" in r.stdout and "recreated" not in r.stdout


def test_compose_failure_is_returned(tmp_path):
    r, _ = apply(tmp_path, IMG_WANT="sha256:img2", UP_EXIT="1")
    assert r.returncode == 1
