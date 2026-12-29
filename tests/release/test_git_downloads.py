"""Git downloads in the installer and CI, including a stalled HTTP peer (#525)."""

import os
import socket
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "scripts/lib.sh"


@unittest.skipIf(os.name == "nt", "Linux installer scripts")
class GitDownloads(unittest.TestCase):
    def shell(self, script, cwd=ROOT, **settings):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", no_proxy="127.0.0.1")
        return subprocess.run(
            ["bash", "-euo", "pipefail", "-c", 'source "$1"\n' + script, "test", LIB],
            env={**env, **settings},
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def test_stalled_http_clone_retries_twice_and_leaves_no_checkout(self):
        def accept_requests():
            requests = []
            for _ in range(3):
                conn, _ = server.accept()
                with conn:
                    conn.settimeout(5)
                    request = conn.recv(8192)
                    while len(request) < 8192:
                        block = conn.recv(8192 - len(request))
                        if not block:
                            break  # Git closed the connection without any reply.
                        request += block
                    requests.append(request)
            return requests

        with tempfile.TemporaryDirectory() as work, socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            server.settimeout(8)
            with ThreadPoolExecutor(max_workers=1) as pool:
                requests = pool.submit(accept_requests)
                result = self.shell(
                    'git_download "Cloning AIS-catcher" clone -q "$URL" checkout',
                    cwd=work,
                    URL=f"http://127.0.0.1:{server.getsockname()[1]}/repo",
                    GIT_HTTP_LOW_SPEED_TIME="1",
                )
            self.assertEqual(result.returncode, 128, result.stderr)
            self.assertEqual(result.stderr.count("Cloning AIS-catcher (attempt"), 3)
            for request in requests.result():
                self.assertTrue(request.startswith(b"GET /repo/info/refs"))
            self.assertEqual(os.listdir(work), [])

    def test_progress_and_limits_survive_a_retry_then_stop_on_success(self):
        result = self.shell(
            """
            timeout() {
                echo "$GIT_HTTP_LOW_SPEED_LIMIT $GIT_HTTP_LOW_SPEED_TIME $1 $2 $3 $4"
                [[ $attempt == 2 ]] || return 124
            }
            sleep() { echo "pause $1"; }
            git_download "Fetching readsb" fetch -q https://example.invalid/private
            """
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        settings = "1000 60 --kill-after=10s 300s git fetch"
        self.assertEqual(result.stdout.splitlines(), [settings, "pause 1", settings])
        self.assertIn("Fetching readsb (attempt 2/3)", result.stderr)
        self.assertNotIn("private", result.stderr)

    def test_cancel_and_missing_executable_do_not_retry(self):
        for code in (130, 143, 127):
            result = self.shell(
                'timeout() { return "$CODE"; }; git_download "Cloning test" clone',
                CODE=str(code),
            )
            self.assertEqual(result.returncode, code)
            self.assertEqual(result.stderr.count("(attempt"), 1)

    def test_release_tag_fetch_is_bounded_and_failure_stops_publication(self):
        for name in ("live-image", "pi-image", "release-notes"):
            workflow = (ROOT / f".github/workflows/{name}.yml").read_text()
            start = workflow.index("source scripts/lib.sh")
            fetch = workflow[start:].splitlines()[1]
            with self.subTest(workflow=name):
                result = self.shell(
                    """
                    RELEASE_TAG=v0.28.0
                    git() { echo "unexpected unbounded call"; return 1; }
                    sleep() { :; }
                    timeout() { echo "$*"; return 124; }
                    """
                    + fetch
                    + "\necho publishing"
                )
                self.assertEqual(result.returncode, 124, result.stderr)
                self.assertEqual(
                    result.stdout.splitlines(),
                    [
                        "--kill-after=10s 300s git fetch --force --no-tags origin "
                        "refs/tags/v0.28.0:refs/tags/v0.28.0"
                    ]
                    * 3,
                )
                self.assertIn("Fetching release tag v0.28.0 (attempt 3/3)", result.stderr)

    def test_update_fast_forwards_once_and_leaves_a_detached_checkout_alone(self):
        build = (ROOT / "scripts/build-from-source.sh").read_text()
        checkout = build[build.index('if [[ -d "$SRC/') : build.index('if [[ -z "$kind"')]
        with tempfile.TemporaryDirectory() as work:
            result = self.shell(
                """
                git init -q upstream
                commit() {
                    git -C upstream -c user.email=t@example.invalid -c user.name=test \\
                      commit --allow-empty -qm "$1"
                }
                SRC="$PWD/src" name=tool url="$PWD/upstream" ref=""
                update() (
                """
                + checkout
                + """
                )
                commit first
                update
                commit second
                update
                [[ $(git -C src/tool rev-parse HEAD) == "$(git -C upstream rev-parse HEAD)" ]]
                git -C src/tool checkout -q --detach HEAD^
                update
                [[ $(git -C src/tool rev-parse HEAD) == "$(git -C upstream rev-parse HEAD^)" ]]
                """,
                cwd=work,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr.count("Fetching tool (attempt"), 2)
