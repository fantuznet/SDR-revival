# Security and release integrity

What is checked before a file of SDR box reaches you, how to check it yourself, and what none
of this proves. No check here says that the software is free of faults.

To report a security hole, use the [private form](../SECURITY.md#report-a-vulnerability-privately).
How to run the box safely is in [Security and backups](security.md).

## Verify a download

Every file on a [release page](https://github.com/fantuznet/SDR-revival/releases) except
`SHA256SUMS` itself is listed in `SHA256SUMS`. Put that file beside your download:

```bash
sha256sum --ignore-missing --check SHA256SUMS
```

The line with the name of your file must end in `OK`. On Windows, compare this with the
`.sha256` file by eye:

```powershell
Get-FileHash .\sdrbox-windows-x64-X.Y.Z-setup.exe -Algorithm SHA256
```

That finds a damaged download. Somebody who could swap the file could swap the list as well, so
the next checks ask GitHub who made the file. They need the
[GitHub CLI](https://cli.github.com/). The package in Debian 13 and Ubuntu 26.04 is too old and has neither command:

```bash
gh attestation verify PATH --repo fantuznet/SDR-revival             # which workflow built it
gh release verify-asset vX.Y.Z PATH --repo fantuznet/SDR-revival    # is it the file of that release
gh release verify vX.Y.Z --repo fantuznet/SDR-revival               # is that release locked
```

A Git checkout has no such list. Its commit must be the one in the release's
`RELEASE-MANIFEST.json`: compare `git rev-parse HEAD`.

| Question | Answered by | Not answered |
| --- | --- | --- |
| Did the file arrive whole? | `SHA256SUMS`, the `.sha256` files | who made it |
| Did this repository's release workflow build it, and from which tag? | the build attestation | whether that source is good |
| Was it changed after publication? | GitHub's immutable release: files and tag are locked | whether it was right on the first day |
| Who is the publisher, for Windows? | nothing: the programs carry [no signature](#each-kind-of-file) | |
| Is it free of malware? | nothing: no virus scanner runs over the files | |
| Is it safe and does it work on your radio? | [Support levels](support-levels.md) says what was tried | everything not listed there |

## Each kind of file

| File | Signature | What the workflow tried before publishing |
| --- | --- | --- |
| Windows setup program and zip | **Not signed.** SmartScreen warns about it ([#352](https://github.com/fantuznet/SDR-revival/issues/352)) | zip unpacked and its programs run; setup program installed, updated and removed, on a Windows Server runner |
| Debian packages (`.deb`) | The files are not signed. The [apt repository](apt-repository.md#what-the-signature-covers) is, and `apt` checks each package against its signed list | installed, upgraded and purged on Debian 13 and Ubuntu 26.04 |
| Wheel and source archive | Not signed, not on PyPI | the controller's tests run on the same commit |
| Live images (`.iso`) | The image is not signed. Its boot loader is the distribution's own signed one, so Secure Boot can stay on | amd64: started in a virtual machine from DVD and stick, installed to a disk; arm64: menu and live session only, and a failed arm64 start does not hold back a release |
| Raspberry Pi images (`.img.xz`) | Not signed | contents inspected, first start on an emulated Pi 3 |

There is no version for macOS, so nothing to notarize. No image has been started on a real
Raspberry Pi yet ([#324](https://github.com/fantuznet/SDR-revival/issues/324)).

The SBOM (`sdr-box-X.Y.Z.spdx.json`) lists the dependencies of the tagged source, not every
package inside the images or the Windows version. That one brings `THIRD-PARTY.txt`, with the parts in it,
their licences and sources.

## Checks that run

| Check | When | What it stops |
| --- | --- | --- |
| [CI](../.github/workflows/ci.yml) with the **CI gate**: tests, packages, installer, images' settings, Windows version, ShellCheck, Ruff, actionlint | every pull request and `main`, and again on the release's tag | a merge, and a release |
| [CodeQL](../.github/workflows/security.yml): Python, JavaScript, C and C++, workflows | every pull request, `main`, Saturdays | a merge with a new alert of high severity. C and C++ are read without building them |
| [Dependency review](../.github/workflows/security.yml) | every pull request | that check turns red from low severity on. It is not part of the CI gate |
| Dependabot updates: Actions, Python, containers | Mondays | nothing: it opens a pull request |
| Dependabot alerts and security updates | when a hole in a dependency becomes known | nothing: it warns the maintainer and opens a pull request if there is a fixed version |
| GitHub's secret scanning | every push, and the whole history | nothing: it warns the maintainer about known kinds of keys and tokens |
| GitHub's push protection | every push | a push that holds a known kind of key or token, unless the person who pushes overrides it |
| [Firmware pins](../.github/workflows/firmware-pins.yml), [base images](../.github/workflows/base-images.yml) | Mondays | nothing: a changed file of a vendor turns it red, a newer image opens an issue |
| [Nightly tests](../.github/workflows/nightly.yml): random order, thousands of made-up inputs, half an hour under load | every night | nothing: a failed night opens an issue |
| [Demo website](../.github/workflows/pages.yml) with the apt repository | every push to `main`, and after a release | its deployment: a package without the right checksum and attestation is not signed |
| [Release](../.github/workflows/release.yml) | a version tag | publication, until every expected file is there with its checksum and attestation |

The result of each run is under [Actions](https://github.com/fantuznet/SDR-revival/actions).

How the workflows themselves are kept safe:

- Each action from outside is pinned to a commit. Downloads such as decoders, firmware and the
  SBOM tool are pinned to a SHA-256.
- Workflows start with read-only rights. Only the jobs that publish, open an issue or report an alert get more.
- `main` takes only pull requests that are up to date and passed the CI gate.
- A release stays a private draft until everything passed, and is locked afterwards.

What the earlier reviews found is in [Security hardening review](security-review.md).

## Not in place

- A signature for the Windows programs ([#352](https://github.com/fantuznet/SDR-revival/issues/352)).
- A malware scan of the finished files.
- A review by an outside security firm, or any certificate.

## What the box itself does

| Topic | How it is | More |
| --- | --- | --- |
| Dashboard and API | the packaged service uses HTTPS and asks for a login token; started by hand it answers its own computer only | [HTTPS](dashboard.md#https-and-certificates), [login](dashboard.md#login-token) |
| Network | a firewall limits the web ports to the home network | [ports](security.md#web-ports-local-network-only) |
| What goes online | listed service by service, with one switch that stops it all | [privacy](privacy.md) |
| Sharing decodes | off until you turn it on | [data hub](data-sharing.md) |
| Transmitting | off until you allow it, inside the amateur bands of your licence | [transmit](transmit.md) |
| Other people's signals | encrypted calls and messages are never kept | [clear calls](clear-traffic.md) |

## For the maintainer: before and after a release

Before the tag:

- [ ] The [security page](https://github.com/fantuznet/SDR-revival/security) has no open alert that was not looked at.
- [ ] The tables above still match the workflows and the state of #352.

After publication, with the new tag:

- [ ] The three `gh` commands above pass for `SHA256SUMS` and the Windows setup program.
- [ ] The release page says **Immutable**.
- [ ] `apt-cache policy sdrbox` on a box with the apt repository shows the new version after `sudo apt update`.
- [ ] The links on this page, in [SECURITY.md](../SECURITY.md) and in the README open.

A change to these pages alone needs no new release and no new build.

For **v0.30.0** this was looked at on 31 December 2026: the release is immutable. The checksums of
`RELEASE-MANIFEST.json`, the SBOM and the `sdrbox` package fit `SHA256SUMS`. GitHub holds the
release attestation of the tag, and a build attestation from `release.yml` at that tag for the
package and for `SHA256SUMS`. Their signatures were not checked on that day, because the computer used could
not reach the signing service.
