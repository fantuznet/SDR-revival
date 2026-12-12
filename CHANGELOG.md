# Changelog

<!-- Each release has its own Added / Changed / Fixed headings. -->
<!-- markdownlint-configure-file { "MD024": { "siblings_only": true } } -->

All notable changes to the SDR box are listed here, newest first. The format
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions
follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html); a release is
the Git tag `vX.Y.Z`, matching the version in `sdrbox/pyproject.toml`. How to
cut one: [docs/releasing.md](docs/releasing.md).

## [Unreleased]

The box can now install itself from a USB stick, set itself up on first boot,
run decoders as supervised jobs, keep what they decode, and ship as Debian
packages with tagged releases.

### Added

- OpenWebRX+ bridge: sdrbox hands receivers to OpenWebRX+ and takes them back,
  so the web UI and the decoder jobs share the five radios without clashing.
- sdrdsp job supervision: `sdrdsp` receive and record chains run as sdrbox
  jobs, restarted on failure and shown on the dashboard.
- Decoded-message store and search: ADS-B, AIS, APRS, POCSAG, rtl_433 and
  other decoder output is kept in one store and searchable from the dashboard
  and the API.
- Scheduled jobs and satellite passes: recordings and decoders on a timetable,
  with NOAA and Meteor passes predicted and booked on a free radio.
- Debian packages and systemd units: `sdr-box` (meta), `sdrbox` and `sdrdsp`
  `.deb` files built by `scripts/build-debs.sh`.
- USB installer image: `image/build-iso.sh` builds a Debian 13 or
  Ubuntu 26.04 stick that installs the box unattended (hostname `sdrbox`,
  user `sdr`, SSH on, our packages). It erases the target disk, so it needs
  `--erase-disk-ok` and asks once at boot unless built with `--no-confirm`.
- First-boot wizard: `sdrbox setup --yes`, run once by
  `sdrbox-firstboot.service`, writes the stations file for the radios found.
- Container install tests: the packages and installer run in clean Debian 13
  and Ubuntu 26.04 containers in CI.
- End-to-end tests with recorded signals: decoders run on SigMF recordings
  through sdrbox, from job start to stored message.
- Hardware smoke test: `scripts/05-smoke-test.sh` checks each radio's USB
  presence, firmware, a short receive capture, dropped samples and USB
  controller sharing, and writes a JSON report. It never transmits.
- Releases: tags `vX.Y.Z` build the `.deb` files, the sdrbox wheel and sdist,
  `SHA256SUMS` and `COMMIT-LOG.txt`, and publish a GitHub release with notes
  taken from this file.

## [0.1.0] - 2026-12-12

First version: install scripts for both distributions, the sdrbox controller,
GNU Radio flowgraphs with the sdrdsp tools, and CI. Never tagged; the history
below is from pull requests #1 to #3.

### Added

- Base installer for Debian 13 (trixie) and Ubuntu 26.04 as parallel
  first-class targets (`scripts/01-install.sh`): packages, driver blacklists,
  udev rules, Docker and the daily health-check timer.
- Device checks and stream tests for the RTL-SDR sticks, Airspy R2, HackRF and
  bladeRF x115 (`scripts/02-check-devices.sh`), firmware helpers
  (`scripts/03-update-firmware.sh`) and a host report (`scripts/00-host-report.sh`).
- Workstation layer (`scripts/04-workstation.sh`): build tools, decoders, a
  Python environment, data folders, logging and USB tuning; SigMF IQ recorder
  (`sdr-record`) and a source builder (`sdr-build`).
- OpenWebRX+ in Docker with device profiles for the five radios.
- sdrbox controller (#1): device inventory with simulated devices, stations
  file, leases, decoder commands, job supervisor, health checks, REST API,
  dashboard, `sdrbox devices|check|status|serve` and a systemd unit; later
  extension hooks for manager events, features and dashboard panels.
- GNU Radio flowgraphs and the `sdrdsp` package (#2): nine flowgraphs, receive,
  multi-channel listening, SigMF recording and guarded transmit tests, all
  runnable on recordings; diagrams and hardware pictures.
- CI (#3): lint job (ruff, shellcheck, markdownlint, lychee, actionlint,
  flowgraph structure), package lists resolved on both distributions, sdrbox
  tests with a coverage floor, flowgraph tests, a single `CI gate` check,
  Dependabot and a pull request template.

### Changed

- The DSP package is named `sdrdsp`, beside the `sdrbox` controller.
- All Python code is linted and formatted with ruff.

### Fixed

- Package names that CI found missing on one of the two distributions.
