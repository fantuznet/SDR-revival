"""Exercise the draft-aware release lookup without writing to GitHub."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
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


# Stands in for GitHub: a draft in a file, and what becomes of each upload, one word per try.
GH = """\
#!{python}
import json, os, sys, time
from pathlib import Path

tmp, args = Path(os.environ["TMP"]), sys.argv[1:]
release = json.loads((tmp / "release.json").read_text())
log = lambda line: (tmp / "log").open("a").write(line + "\\n")


def save(name, state):
    release["assets"] = [a for a in release["assets"] if a["name"] != name]
    release["assets"].append(dict(id=77, name=name, state=state))
    (tmp / "release.json").write_text(json.dumps(release))


if args == ["api", "repos/org/project/releases/41"]:
    if (tmp / "down").exists():
        (tmp / "down").unlink()
        sys.exit("HTTP 502")
    print(json.dumps(release))
elif args[:3] == ["api", "-X", "DELETE"]:
    log("delete " + args[3])
    gone = int(args[3].rpartition("/")[2])
    release["assets"] = [a for a in release["assets"] if a["id"] != gone]
    (tmp / "release.json").write_text(json.dumps(release))
elif args[:3] == ["release", "upload", "v1.2.3"]:
    name = Path(args[3]).name
    log(" ".join(["upload", name, *args[4:]]))
    if any(a["name"] == name for a in release["assets"]) and "--clobber" not in args:
        sys.exit("asset under the same name already exists")
    ends = (tmp / "ends").read_text().split()
    (tmp / "ends").write_text(" ".join(ends[1:]))
    save(name, "uploaded" if ends[0] in ("well", "unheard") else "starter")
    if ends[0] in ("slow", "unheard"):
        time.sleep(30)
    sys.exit(0 if ends[0] == "well" else 1)
else:
    sys.exit("unexpected call: " + " ".join(args))
"""
FILE = "big.iso"


@unittest.skipUnless(
    sys.platform == "linux" and BASH and shutil.which("jq"), "GNU timeout, Bash and jq required"
)
class Upload(unittest.TestCase):
    """`upload_to_draft`: a limit for each try, and no half-uploaded file in the way."""

    def upload(self, *ends, assets=(), draft=True, more=(), tag_moves=False, down=False):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "gh").write_text(GH.replace("{python}", sys.executable), encoding="utf-8")
            (home / "gh").chmod(0o755)
            release = dict(DRAFT, draft=draft, assets=list(assets))
            (home / "release.json").write_text(json.dumps(release), encoding="utf-8")
            (home / "ends").write_text(" ".join(ends), encoding="utf-8")
            (home / FILE).write_bytes(b"x")
            (home / "log").touch()
            if down:
                (home / "down").touch()
            script = """
                set -eu
                source scripts/ci/release-lookup.sh
                sleep() { :; }
                assert_remote_tag() { echo tag >> "$TMP/log"; [[ $MOVED == no ]] || exit 1; }
                upload_to_draft repos/org/project/releases/41 "$TMP/big.iso" "$@"
                echo done
            """
            result = subprocess.run(
                [BASH, "-c", textwrap.dedent(script), "upload", *more],
                cwd=ROOT,
                env={
                    **os.environ,
                    "PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}",
                    "TMP": tmp,
                    "GH_REPO": "org/project",
                    "RELEASE_TAG": "v1.2.3",
                    "UPLOAD_LIMIT_S": "1",
                    "MOVED": "yes" if tag_moves else "no",
                },
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(result.stdout, "" if result.returncode else "done\n", result.stderr)
            left = json.loads((home / "release.json").read_text(encoding="utf-8"))["assets"]
            log = (home / "log").read_text(encoding="utf-8").splitlines()
            return result, log, {a["name"]: a["state"] for a in left}

    def test_one_try_is_enough_when_all_goes_well(self):
        result, log, left = self.upload("well")
        self.assertEqual((result.returncode, log), (0, ["tag", f"upload {FILE}"]), result.stderr)
        self.assertEqual(left, {FILE: "uploaded"})

    def test_a_slow_or_broken_upload_is_cut_off_and_tried_again(self):
        delete = "delete repos/org/project/releases/assets/77"
        again = ["tag", f"upload {FILE}"]
        for ends in (["slow", "well"], ["broken", "broken", "well"]):
            with self.subTest(ends=ends):
                result, log, left = self.upload(*ends)
                self.assertEqual(result.returncode, 0, result.stderr)
                want = again + ["tag", delete, f"upload {FILE}"] * (len(ends) - 1)
                self.assertEqual((log, left), (want, {FILE: "uploaded"}))
                self.assertIn("::warning::", result.stderr)

    def test_it_gives_up_after_three_tries(self):
        result, log, _ = self.upload("broken", "broken", "broken", "well")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(log.count(f"upload {FILE}"), 3)

    def test_a_new_run_removes_what_the_last_one_left_of_this_file_only(self):
        rest = [
            {"id": 5, "name": FILE, "state": "starter"},
            {"id": 6, "name": "other.iso", "state": "starter"},
            {"id": 7, "name": f"{FILE}.sha256", "state": "uploaded"},
        ]
        result, log, left = self.upload("well", assets=rest)
        self.assertEqual(result.returncode, 0, result.stderr)
        deleted = [line for line in log if line.startswith("delete")]
        self.assertEqual(deleted, ["delete repos/org/project/releases/assets/5"])
        states = {FILE: "uploaded", "other.iso": "starter", f"{FILE}.sha256": "uploaded"}
        self.assertEqual(left, states)

    def test_a_whole_file_is_never_deleted_here(self):
        """GitHub had it all, but its answer did not come. `verify-assets` compares it later."""
        result, log, left = self.upload("unheard")
        self.assertEqual((result.returncode, left), (0, {FILE: "uploaded"}), result.stderr)
        self.assertEqual(log, ["tag", f"upload {FILE}", "tag"])

    def test_replacing_a_file_is_tried_again_too(self):
        old = [{"id": 5, "name": FILE, "state": "uploaded"}]
        result, log, left = self.upload("broken", "well", assets=old, more=["--clobber"])
        self.assertEqual((result.returncode, left), (0, {FILE: "uploaded"}), result.stderr)
        self.assertEqual(log.count(f"upload {FILE} --clobber"), 2)

    def test_a_published_release_or_a_moved_tag_is_not_touched(self):
        half = [{"id": 5, "name": FILE, "state": "starter"}]
        for options in ({"draft": False}, {"tag_moves": True}):
            with self.subTest(options=options):
                result, log, left = self.upload("well", assets=half, **options)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual((set(log), left), ({"tag"}, {FILE: "starter"}))

    def test_an_error_of_the_api_costs_one_try(self):
        result, log, _ = self.upload("well", down=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(log, ["tag", "tag", f"upload {FILE}"])


class WorkflowUploads(unittest.TestCase):
    def test_no_upload_without_a_limit_and_a_second_try(self):
        for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
            self.assertNotIn("gh release upload", path.read_text(encoding="utf-8"), path.name)


class WorkflowLookup(unittest.TestCase):
    def test_only_one_create_before_wait(self):
        source = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        self.assertEqual(source.count("gh release create "), 1)
        self.assertEqual(source.count("wait_for_created_draft"), 1)
        self.assertLess(source.index("gh release create "), source.index("wait_for_created_draft"))
        self.assertLess(source.index("wait_for_created_draft"), source.index("upload_to_draft "))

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
