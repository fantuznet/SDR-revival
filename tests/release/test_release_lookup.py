"""Exercise the draft-aware release lookup without writing to GitHub."""

import json
import os
import shutil
import subprocess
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


class WorkflowLookup(unittest.TestCase):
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
        self.assertIn("needs: [prepare, ci, pi-images]", tested)
