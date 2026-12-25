"""Exercise the draft-aware release lookup without writing to GitHub."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASH = shutil.which("bash")
DRAFT = {"id": 41, "tag_name": "v1.2.3", "draft": True, "assets": [{"id": 31}]}


@unittest.skipUnless(BASH and shutil.which("jq"), "Bash and jq required")
class ReleaseLookup(unittest.TestCase):
    def lookup(self, pages, *, detail=DRAFT, list_status=0, allow_missing=False, write=False):
        script = """
            set -eu
            source scripts/ci/release-lookup.sh
            gh() {
              case "$*" in
                "api --paginate repos/org/project/releases?per_page=100 --jq "*)
                  printf '%s\\n' "$PAGES"
                  return "$LIST_STATUS" ;;
                "api repos/org/project/releases/41")
                  printf '%s\\n' "$DETAIL" ;;
                *) echo "unexpected gh call" >&2; return 2 ;;
              esac
            }
            release_path=$(release_path_for_tag "$1")
            if [[ -z $release_path ]]; then
              echo "create"
            elif [[ $2 == write ]]; then
              assert_draft_release "$release_path"
              echo "upload"
            else
              read_release "$release_path"
            fi
        """
        return subprocess.run(
            [
                BASH,
                "-c",
                script,
                "lookup",
                "--allow-missing" if allow_missing else "--required",
                "write" if write else "read",
            ],
            cwd=ROOT,
            env={
                **os.environ,
                "PAGES": "\n".join(json.dumps(page) for page in pages),
                "DETAIL": json.dumps(detail),
                "LIST_STATUS": str(list_status),
                "GH_REPO": "org/project",
                "RELEASE_TAG": DRAFT["tag_name"],
            },
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_existing_draft_is_found_on_later_page_and_preserves_rest_asset_ids(self):
        pages = [[dict(DRAFT, tag_name="v1.2.30", id=42)], [DRAFT]]
        result = self.lookup(pages, allow_missing=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), DRAFT)
        self.assertEqual(self.lookup(pages, write=True).stdout, "upload\n")

    def test_missing_requires_explicit_creation_permission_and_complete_listing(self):
        self.assertNotEqual(self.lookup([[]]).returncode, 0)
        self.assertEqual(self.lookup([[]], allow_missing=True).stdout, "create\n")
        for pages, code in [
            ([], 0),
            ([[]], 1),
            ([{}], 0),
            ([[{}]], 0),
            ([[DRAFT], [DRAFT]], 0),
            ([[]] * 101, 0),
            ([[dict(DRAFT, tag_name="v1.0.0")] * 101], 0),
        ]:
            with self.subTest(pages=pages, code=code):
                result = self.lookup(pages, list_status=code, allow_missing=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")

    def test_published_or_changed_release_blocks_writes(self):
        published = dict(DRAFT, draft=False)
        result = self.lookup([[published]], detail=published)
        self.assertEqual(json.loads(result.stdout), published)
        for detail in [published, dict(DRAFT, id=42), dict(DRAFT, tag_name="v1.2.4"), {}]:
            with self.subTest(detail=detail):
                result = self.lookup([[DRAFT]], detail=detail, write=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")

    def wait_for_draft(self, absent, *, page=None, detail=DRAFT, status=0):
        # Each lookup runs in a subshell. Files stand in for elapsed time and
        # the number of list requests, so no test waits or contacts GitHub.
        script = """
            set -eu
            source scripts/ci/release-lookup.sh
            sleep() { echo "$1" >> "$TMP/delays"; }
            gh() {
              case "$*" in
                "api --paginate "*)
                  echo list >> "$TMP/calls"
                  if (( $(wc -l < "$TMP/calls") <= ABSENT )); then
                    echo '[]'
                  else
                    echo "$PAGE"
                    return "$STATUS"
                  fi ;;
                "api repos/org/project/releases/41") echo "$DETAIL" ;;
                *) return 2 ;;
              esac
            }
            wait_for_created_draft
        """
        with tempfile.TemporaryDirectory() as tmp:
            delays = Path(tmp) / "delays"
            delays.touch()
            result = subprocess.run(
                [BASH, "-c", script],
                cwd=ROOT,
                env={
                    **os.environ,
                    "TMP": tmp,
                    "ABSENT": str(absent),
                    "PAGE": json.dumps([DRAFT] if page is None else page),
                    "DETAIL": json.dumps(detail),
                    "STATUS": str(status),
                    "GH_REPO": "org/project",
                    "RELEASE_TAG": DRAFT["tag_name"],
                },
                timeout=10,
                capture_output=True,
                text=True,
            )
            return (
                result,
                delays.read_text().splitlines(),
                (Path(tmp) / "calls").read_text().count("list"),
            )

    def test_new_draft_visibility_window(self):
        for absent in (0, 2, 4, 5):
            with self.subTest(absent=absent):
                result, delays, calls = self.wait_for_draft(absent)
                self.assertEqual(calls, min(absent + 1, 5))
                self.assertEqual(delays, ["1", "2", "4", "8"][:absent])
                if absent == 5:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(result.stdout, "")
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout, "repos/org/project/releases/41\n")

    def test_wait_never_retries_a_failed_or_unsafe_lookup(self):
        for options in (
            {"page": [], "status": 1},
            {"page": {}},
            {"page": [DRAFT, DRAFT]},
            {"detail": dict(DRAFT, draft=False)},
            {"detail": dict(DRAFT, tag_name="v2.0.0")},
        ):
            with self.subTest(options=options):
                result, delays, calls = self.wait_for_draft(0, **options)
                self.assertEqual((calls, delays), (1, []))
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")


class WorkflowLookup(unittest.TestCase):
    def test_only_one_create_before_wait(self):
        source = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        self.assertEqual(source.count("gh release create "), 1)
        self.assertEqual(source.count("wait_for_created_draft"), 1)
        self.assertLess(source.index("gh release create "), source.index("wait_for_created_draft"))
        self.assertLess(source.index("wait_for_created_draft"), source.index("gh release upload "))

    def test_only_the_published_confirmation_uses_the_by_tag_endpoint(self):
        for name in ("pi-image.yml", "live-image.yml", "release.yml"):
            source = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
            before_confirmation = source.split("Confirm the immutable release is public")[0]
            self.assertIn("release_path_for_tag --required", before_confirmation)
            self.assertNotIn("release_path_for_tag)", before_confirmation)
            self.assertNotIn("/releases/tags/", before_confirmation)
            self.assertEqual(
                source.count("release_path_for_tag --allow-missing"), int(name == "release.yml")
            )

    def test_only_two_upload_jobs_can_compete_for_one_pending_slot(self):
        source = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        tested = source.split("\n  tested-packages:", 1)[1].split("\n  publish:", 1)[0]
        # After both image uploads: in v0.22.0 it waited for the Pi one only,
        # arrived as that ended and cancelled the waiting live-image upload.
        self.assertIn("needs: [prepare, ci, pi-images, live-images]", tested)
