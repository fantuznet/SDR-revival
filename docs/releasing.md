# Releasing

Releases are Git tags `vX.Y.Z` ([Semantic Versioning](https://semver.org/)).
Pushing a tag runs the [release workflow](../.github/workflows/release.yml),
which prepares a private draft, runs the full CI and platform-image matrix,
verifies every expected artifact, and only then publishes the complete GitHub
release with checksums and notes from [CHANGELOG.md](../CHANGELOG.md). A failed
job leaves a private draft rather than a partial public release.

## What a release contains

| File | What it is |
| --- | --- |
| `sdr-box_X.Y.Z_all.deb`, `sdrbox_…deb`, `sdrdsp_…deb` | Debian packages from `scripts/build-debs.sh` (Debian 13 and Ubuntu 26.04) |
| `sdrdsp-vulkan_…deb` | Optional acceleration packages for amd64 and arm64 |
| `sdrbox-X.Y.Z-py3-none-any.whl`, `sdrbox-X.Y.Z.tar.gz` | the sdrbox controller as a wheel and source distribution |
| `COMMIT-LOG.txt` | every commit since the previous tag |
| `sdr-box-X.Y.Z.spdx.json` | SPDX JSON dependency inventory of the exact tagged source tree |
| `RELEASE-MANIFEST.json` | deterministic machine-readable tag, commit, filename, size and SHA-256 inventory |
| `SHA256SUMS` | SHA-256 of every other downloadable release asset, including the JSON inventory and SBOM |

The SBOM deliberately describes the project source and dependency manifests at
the release tag. It does not claim to enumerate every operating-system package
inside the live/Pi images, host firmware, separately installed decoder service,
or hardware component. `RELEASE-MANIFEST.json` inventories all payload assets
but excludes itself and `SHA256SUMS` to avoid a digest cycle. The checksum file
then covers the JSON document and every other asset.

GitHub build-provenance attestations cover every subject in `SHA256SUMS` and a
separate attestation covers `SHA256SUMS` itself. After downloading an asset,
verify both its bytes and its repository provenance:

```sh
sha256sum --check --ignore-missing SHA256SUMS
gh attestation verify ./sdrbox-X.Y.Z-py3-none-any.whl \
  --repo fantuznet/SDR-revival
gh attestation verify ./SHA256SUMS --repo fantuznet/SDR-revival
```

Repeat `gh attestation verify` for each downloaded asset. An attestation binds
the digest to this repository's release workflow; it does not make unreviewed
source or third-party dependencies intrinsically safe. What each check proves, what is
signed and what is not: [Security and release integrity](release-integrity.md).

The notes start with the introduction of the CHANGELOG section, then a
**Downloads** table linking each file, then the Added / Changed / Fixed lists,
and end with a *Changes since vX.Y.Z* compare link. For a hand-written
announcement, add `docs/releases/vX.Y.Z.md`; it replaces the CHANGELOG text
(the Downloads table and compare link are still added).

Each release also gets the two Raspberry Pi SD-card images
(`sdr-box-X.Y.Z-pi-raspios-….img.xz`, `…-pi-ubuntu-….img.xz`, each with a
`.sha256`). release.yml calls the [Pi image workflow](../.github/workflows/pi-image.yml)
after creating the private draft. It builds them on arm64 without any password
or key inside (`--first-boot-credentials`) and uploads them to that draft.
To repair images on an existing private draft, run
**Actions → Raspberry Pi image → Run workflow** with *release_tag*. For both
Pi and live images, select the matching tag as the workflow ref. Uploads
require the build commit to match the tag. A same-name asset must already have
the same GitHub-computed digest: recovery runs add missing files but never
replace bytes. Published releases reject any further asset upload; issue a new
patch release instead.

The release also includes four live USB ISOs with checksum files for Debian
13 and Ubuntu 26.04 on amd64 and arm64. The two separate unattended installer
ISOs contain installation answers. The [installer workflow](../.github/workflows/image.yml)
builds and checks them with disposable credentials and discards them. Use
[the local installer instructions](../image/README.md#usb-installer) for a
personal build.

The Windows setup program and zip (`sdrbox-windows-x64-X.Y.Z-setup.exe`,
`sdrbox-windows-x64-X.Y.Z.zip` and a `.sha256` for each,
[windows.md](windows.md)) and both Vulkan packages are built and tested by the
same full-CI run. The release workflow promotes those exact artifacts into the
private draft instead of rebuilding them. This keeps the tested bytes and the
published bytes identical.

For a new release, the workflow finds the private draft in the authenticated
release list and verifies its numeric ID and tag before each upload. If a
newly created draft is absent from a successful listing, the workflow checks
again after delays of 1, 2, 4 and 8 seconds.
An API error, an ambiguous match or a published target stops the lookup.
If the draft stays invisible, re-run the failed jobs after it appears.

Each file then has three tries (`upload_to_draft` in `scripts/ci/release-lookup.sh`). The
first is cut off after 2 minutes and 1 second for every 4 MB, the next ones after twice and
four times that. Most files need less than a quarter of it, but GitHub once took 16 minutes for
238 MB. What a broken upload leaves under the file's name is deleted before the next try, or
by the next run. A complete file is never deleted by that, and nothing in a published release.
Before each try the job looks again whether the release is a draft and where the tag points.

Pi and live images build in parallel.
The Windows and Vulkan upload waits for the Pi and live images and full CI so that
no more than two jobs from one release compete for the publication lock.

## Cut a release

1. Make sure `main` is green (the **CI gate** check), and go through the first half of the
   [list for a release](release-integrity.md#for-the-maintainer-before-and-after-a-release).
2. On a branch, pick the version: patch for fixes only, minor for new
   features, major for changes that break existing configs (while the version
   is 0.x, minor may break).
3. Set `VERSION` to the release number without the `v`. Update `sdrbox/pyproject.toml`,
   `sdrbox/src/sdrbox/__init__.py` and `sdrdsp/__init__.py` to match. The package and
   image builders read the project version. The tag check verifies all four files.
4. In `CHANGELOG.md`, rename `## [Unreleased]` to `## [X.Y.Z] - YYYY-MM-DD`
   (today's date), tidy the entries, and add a new empty `## [Unreleased]`
   above it with a placeholder line such as `- Nothing yet.`
5. Check locally, then open a pull request and merge it:

   ```sh
   python3 scripts/ci/release.py lint
   python3 scripts/ci/release.py check --tag vX.Y.Z
   python3 scripts/ci/release.py notes --tag vX.Y.Z --repo fantuznet/sdr-revival
   ```

   Compare the list of [field tests](field-tests.md#how-the-list-stays-true), which this
   release will show on every box, with the GitHub issues. It asks GitHub and changes
   nothing. Put right what it names, in the issue or in the list, before you go on:

   ```sh
   python3 scripts/ci/field_tests.py compare
   ```

6. After the push CI on `main` succeeds, choose **Actions → Start release
   → Run workflow** on `main` and enter the stable tag, including the `v`.
   This checks the version and changelog, verifies that the protected branch
   still points at the tested commit and creates an annotated tag. It starts
   **Release** explicitly on that tag because a push by `GITHUB_TOKEN`
   does not start another workflow. If dispatch fails after tag creation,
   first check for an existing **Release** run. If none started, retry the
   failed **Start release** job on the same commit. It never moves a tag.

   Alternatively, tag and push the tested merge commit from a local checkout:

   ```sh
   git switch main && git pull
   git tag -a vX.Y.Z -m "SDR box X.Y.Z"
   git push origin vX.Y.Z
   ```

7. Watch **Actions → Release**. Maintainers may see the private draft while the
   platform matrix runs; other users cannot. When it finishes, the release page
   links every file. Test-install the `.deb` files on the box, or in a container:
   `sudo apt install ./sdr-box_*.deb ./sdrbox_*.deb ./sdrdsp_*.deb`.

8. The run also starts **Demo website**, which puts the packages into the
   [apt repository](apt-repository.md#how-it-is-published). A few minutes later
   `apt-cache policy sdrbox` shows the version on a box after `sudo apt update`.
9. Go through the second half of that list: it checks the published files.
10. The last job of that run prepares the files for winget. Submitting them is a
    pull request from your own account: [windows.md](windows.md#winget).

Pre-releases: a tag with a suffix, such as `v0.3.0-rc.1`, is published as a
pre-release. It needs a matching version (`0.3.0-rc.1`) and CHANGELOG section,
like any other tag.

## What the workflow checks

| Job | Checks |
| --- | --- |
| Validate tag, version and changelog | `scripts/ci/release.py check`: the tag is `v` + the version in `sdrbox/pyproject.toml`, and `CHANGELOG.md` has a dated `## [X.Y.Z]` section; the tagged commit is on the default branch |
| Full CI on the tagged commit | the whole [CI](../.github/workflows/ci.yml), the same jobs as the **CI gate** |
| Build core packages | `.deb` files, wheel and sdist, `COMMIT-LOG.txt`, a tagged-source SPDX SBOM and their checksums; the pinned Syft archive is verified before execution |
| Prepare private draft | verifies the core bundle and uploads it; a re-run may replace files only while the release remains private |
| Build and attach platform artifacts | Pi and live images upload to the draft; Windows and Vulkan reuse the artifacts already tested by full CI |
| Verify, attest and publish | requires the expected asset matrix, reconstructs both final manifests from GitHub-recorded sizes/digests, attests every asset, then changes the draft to public once |
| Start the apt repository update | after publication: starts [`pages.yml`](../.github/workflows/pages.yml), which verifies the published packages again and signs the apt repository; not for pre-releases |
| Prepare the winget manifests | after publication, read-only: writes the three winget files from the published address and digest of the Windows setup program; not for pre-releases |

Every pull request also runs `release.py lint`, so a malformed CHANGELOG is
caught before release day.

Every job that writes release metadata or assets serialises on one repository
publication lock and re-resolves the remote tag immediately before and after
its writes. That lock has one waiting place, and GitHub cancels the job that
waits there when another one arrives, so the uploads follow each other: the Pi
and live images first, then the Windows and Vulkan packages. GitHub does not
offer a transaction that combines a tag lookup and a release-asset upload, so
a very small per-API-call race cannot be eliminated in workflow code. Protect
release tags from updates and deletion in the repository ruleset; never move a
published release tag.

## Change the notes of a published release

Add or edit `docs/releases/vX.Y.Z.md` on `main` (through a pull request),
then run **Actions → Release notes → Run workflow** with the tag. It rebuilds
the notes (the CHANGELOG section and version from the tagged commit, the
hand-written page and the notes tool from `main`) and replaces them on the
release. The tag and the files stay as they are.

The notes join lines that the CHANGELOG wraps at 80 columns, because GitHub
shows every newline in a release body as a line break. A previous version
that was never tagged (0.1.0) gets an "All commits" link instead of a
compare link.

## If something goes wrong

- **Validation failed**: fix the version or CHANGELOG on `main`, delete the
  tag (`git push --delete origin vX.Y.Z && git tag -d vX.Y.Z`) and tag again.
- **A later job failed**: the release remains a private draft. Re-run the
  failed jobs. Image and tested-package retries upload only missing and
  half-uploaded files and reject a same-name digest mismatch. Core files and the final manifest may be
  refreshed only while the release remains private. An already published
  release is verified rather than overwritten.
- **A job failed on an outside outage** (a mirror mid-sync, a registry
  refusing pulls, after CI's own retries): open the run and choose **Re-run
  failed jobs**. Only the failed legs run again, and publishing, the images
  and final publication follow once they pass. The release is all or nothing
  on purpose: no package or image is public unless every required CI and image
  job passed on the tagged commit. The standalone image workflows remain
  available for an explicit repair while that release is still a draft.
- **SBOM or attestation failed**: the release remains a private draft. Fix the
  pinned scanner, permissions or GitHub attestation service and re-run the
  failed jobs; do not publish the draft manually without this evidence.
- **The workflow is re-run after publication**: it validates the complete
  immutable asset matrix and both manifests, without uploading, replacing or
  deleting any release asset. Attestations were required before the original
  publication. Fix incorrect published bytes in a new patch release.
- **A bad release went out**: do not move the tag. Mark the GitHub release as
  a pre-release or delete it, fix on `main`, and release the next patch
  version.
