"""Run the manual release entry point against a closed, local gh fixture."""

import json
import os
import shutil
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github/workflows"
START = (WORKFLOWS / "start-release.yml").read_text(encoding="utf-8")
CHECK, WRITE = START.split("\n  tag:\n")
SHA = "1" * 40
OTHER = "2" * 40
TAG = "v1.2.3"
REF = f"refs/tags/{TAG}"
MOCK = r"""
gh() {
  echo "$*" >&2
  case "$*" in
    *actions/workflows/ci.yml/runs*) echo "$CI_REPLY" ;;
    *git/ref/heads/main*) echo "$TIP" ;;
    *git/matching-refs/tags/*) echo "$REFS" ;;
    *"POST "*"/git/tags "*) echo FAKE_OBJECT ;;
    *"POST "*"/git/refs "*) return "$CREATE_RESULT" ;;
    *"/commits/"*) echo "$RESOLVED" ;;
    "workflow run release.yml "*) return 0 ;;
    "workflow run image.yml "*) return "$INSTALLER_RESULT" ;;
    *) return 99 ;;
  esac
}
"""


class StartRelease(unittest.TestCase):
    def test_dispatch_and_write_permissions_are_separate(self):
        self.assertIn("github.ref == 'refs/heads/main' && github.ref_protected", CHECK)
        self.assertIn('release.py check --tag "$TAG"', CHECK)
        self.assertNotIn(": write", CHECK)
        self.assertIn("needs: check", WRITE)
        self.assertNotIn("uses:", WRITE)
        self.assertIn('gh api --method POST "$repo/git/refs"', WRITE)
        self.assertIn('gh workflow run release.yml --repo "$GITHUB_REPOSITORY" --ref "$TAG"', WRITE)
        self.assertNotIn("--method PATCH", WRITE)
        pipeline = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch: {}", pipeline)
        self.assertIn(
            "if: github.ref_type == 'tag' && startsWith(github.ref, 'refs/tags/v')", pipeline
        )


# Like the CI hardening tests, run the Ubuntu shell body on Linux only.
# Git Bash in the Windows bundle is not the Actions runner's shell.
@unittest.skipUnless(sys.platform.startswith("linux"), "the release job runs on Linux")
@unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "bash and jq required")
class StartReleaseShell(unittest.TestCase):
    def run_job(self, *, conclusion="success", head=SHA, success=False, **overrides):
        run = dict(head_sha=head, head_branch="main", event="push", conclusion=conclusion)
        env = dict(
            PATH=os.environ["PATH"],
            CI_REPLY=json.dumps({"workflow_runs": [run]}),
            TIP=SHA,
            REFS="[]",
            CREATE_RESULT="0",
            INSTALLER_RESULT="0",
            RESOLVED=SHA,
            GITHUB_RUN_ATTEMPT="1",
            GITHUB_REPOSITORY="example/receiver",
            GITHUB_SHA=SHA,
            TAG=TAG,
        )
        env.update(overrides)
        body = textwrap.dedent(WRITE.split("run: |\n", 1)[1])
        result = subprocess.run(
            ["bash", "-c", MOCK + body], env=env, capture_output=True, text=True, timeout=5
        )
        self.assertIn("actions/workflows/ci.yml/runs?", result.stderr)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        self.assertEqual("workflow run" in result.stderr, success, result.stderr)
        self.assertNotIn("PATCH", result.stderr)
        return result.stderr

    def test_annotate_the_exact_commit_then_dispatch_the_tag(self):
        calls = self.run_job(success=True)
        self.assertIn(f"object={SHA} -f type=commit", calls)
        self.assertIn(f"ref={REF} -f sha=FAKE_OBJECT", calls)
        started = [line for line in calls.splitlines() if line.startswith("workflow run")]
        target = f"--repo example/receiver --ref {TAG}"
        self.assertEqual(
            started, [f"workflow run release.yml {target}", f"workflow run image.yml {target}"]
        )

    def test_installer_test_build_that_does_not_start_leaves_the_release_alone(self):
        self.run_job(success=True, INSTALLER_RESULT="1")

    def test_unverified_commit_or_existing_tag_never_writes(self):
        for case in [
            dict(head=OTHER),
            dict(conclusion="failure"),
            dict(conclusion=None),
            dict(CI_REPLY='{"workflow_runs":[]}'),
            dict(TIP=OTHER),
            dict(REFS=json.dumps([{"ref": REF}])),
        ]:
            with self.subTest(case=case):
                self.assertNotIn("POST", self.run_job(**case))

    def test_race_or_changed_tag_stops_dispatch(self):
        self.run_job(CREATE_RESULT="1")
        self.run_job(RESOLVED=OTHER)

    def test_failed_dispatch_retry_only_reuses_a_matching_tag(self):
        retry = dict(REFS=json.dumps([{"ref": REF}]), GITHUB_RUN_ATTEMPT="2")
        self.assertNotIn("POST", self.run_job(success=True, **retry))
        self.assertNotIn("POST", self.run_job(RESOLVED=OTHER, **retry))
