# Releasing

Releases are Git tags `vX.Y.Z` ([Semantic Versioning](https://semver.org/)).
Pushing a tag runs the [release workflow](../.github/workflows/release.yml),
which publishes a GitHub release with the packages, checksums and notes taken
from [CHANGELOG.md](../CHANGELOG.md). The package checks and full CI must
pass before publication. The image jobs run separately.

## What a release contains

| File | What it is |
| --- | --- |
| `sdr-box_X.Y.Z_all.deb`, `sdrbox_…deb`, `sdrdsp_…deb` | Debian packages from `scripts/build-debs.sh` (Debian 13 and Ubuntu 26.04) |
| `sdrdsp-vulkan_…deb` | Optional acceleration packages for amd64 and arm64 |
| `sdrbox-X.Y.Z-py3-none-any.whl`, `sdrbox-X.Y.Z.tar.gz` | the sdrbox controller as a wheel and source distribution |
| `COMMIT-LOG.txt` | every commit since the previous tag |
| `SHA256SUMS` | SHA-256 of every file above |

The notes start with the introduction of the CHANGELOG section, then a
**Downloads** table linking each file, then the Added / Changed / Fixed lists,
and end with a *Changes since vX.Y.Z* compare link. For a hand-written
announcement, add `docs/releases/vX.Y.Z.md`; it replaces the CHANGELOG text
(the Downloads table and compare link are still added).

Each release also gets the two Raspberry Pi SD-card images
(`sdr-box-X.Y.Z-pi-raspios-….img.xz`, `…-pi-ubuntu-….img.xz`, each with a
`.sha256`). release.yml calls the [Pi image workflow](../.github/workflows/pi-image.yml)
once the release is published. It builds them on arm64 without any password
or key inside (`--first-boot-credentials`), attaches them, and refreshes
the notes so the Downloads table lists them. This takes about 15 minutes
after the packages. To attach images to an existing release, run
**Actions → Raspberry Pi image → Run workflow** with *release_tag*. For both
Pi and live images, select the matching tag as the workflow ref. Uploads
require the build commit to match the tag.

The release also includes four live USB ISOs with checksum files for Debian
13 and Ubuntu 26.04 on amd64 and arm64. The two separate unattended installer
ISOs contain installation answers. The [installer workflow](../.github/workflows/image.yml)
builds and checks them with disposable credentials and discards them. Use
[the local installer instructions](../image/README.md#usb-installer) for a
personal build.

The portable Windows zip (`sdrbox-windows-x64-X.Y.Z.zip` and its `.sha256`,
[windows.md](windows.md)) is built and smoke-tested on a Windows runner by the
[Windows workflow](../.github/workflows/windows.yml) once the release is
published, then attached (about 20 minutes). Every CI run builds the same
zip; the CI gate requires it.

## Cut a release

1. Make sure `main` is green (the **CI gate** check).
2. On a branch, pick the version: patch for fixes only, minor for new
   features, major for changes that break existing configs (while the version
   is 0.x, minor may break).
3. Update the version in `sdrbox/pyproject.toml`, `sdrbox/src/sdrbox/__init__.py`
   and `sdrdsp/__init__.py`. The package builder reads the project version.
4. In `CHANGELOG.md`, rename `## [Unreleased]` to `## [X.Y.Z] - YYYY-MM-DD`
   (today's date), tidy the entries, and add a new empty `## [Unreleased]`
   above it with a placeholder line such as `- Nothing yet.`
5. Check locally, then open a pull request and merge it:

   ```sh
   python3 scripts/ci/release.py lint
   python3 scripts/ci/release.py check --tag vX.Y.Z
   python3 scripts/ci/release.py notes --tag vX.Y.Z --repo fantuznet/sdr-revival
   ```

6. Tag the merge commit on `main` and push the tag:

   ```sh
   git switch main && git pull
   git tag -a vX.Y.Z -m "SDR box X.Y.Z"
   git push origin vX.Y.Z
   ```

7. Watch **Actions → Release**. When it finishes, the release page links every
   file. Test-install the `.deb` files on the box, or in a container:
   `sudo apt install ./sdr-box_*.deb ./sdrbox_*.deb ./sdrdsp_*.deb`.

Pre-releases: a tag with a suffix, such as `v0.3.0-rc.1`, is published as a
pre-release. It needs a matching version (`0.3.0-rc.1`) and CHANGELOG section,
like any other tag.

## What the workflow checks

| Job | Checks |
| --- | --- |
| Validate tag, version and changelog | `scripts/ci/release.py check`: the tag is `v` + the version in `sdrbox/pyproject.toml`, and `CHANGELOG.md` has a dated `## [X.Y.Z]` section; the tagged commit is on the default branch |
| Full CI on the tagged commit | the whole [CI](../.github/workflows/ci.yml), the same jobs as the **CI gate** |
| Build packages, checksums and notes | `.deb` files (skipped with a warning if `scripts/build-debs.sh` is missing), wheel and sdist, `COMMIT-LOG.txt`, `SHA256SUMS`, notes |
| Publish the GitHub release | the only job with `contents: write`; re-checks `SHA256SUMS`, then creates the release (or, on a re-run, replaces its files and notes) |

Every pull request also runs `release.py lint`, so a malformed CHANGELOG is
caught before release day.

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
- **A later job failed**: re-run the workflow; publishing is idempotent.
- **A job failed on an outside outage** (a mirror mid-sync, a registry
  refusing pulls, after CI's own retries): open the run and choose **Re-run
  failed jobs**. Only the failed legs run again, and publishing, the images
  and the notes follow once they pass. The release is all or nothing on
  purpose: no package is published unless every CI job passed on the tagged
  commit. Images that failed alone can also be attached later with the image
  workflows' **Run workflow** and *release_tag*.
- **A bad release went out**: do not move the tag. Mark the GitHub release as
  a pre-release or delete it, fix on `main`, and release the next patch
  version.
