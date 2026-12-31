# Contributing

This repository is the SDR box: setup scripts, the `sdrbox` controller and
dashboard, the `sdrdsp` GNU Radio tools, packaging and the USB installer.
Changes come in through pull requests to `main`; nothing is pushed to `main`
directly.

The durable project-management, testing, security, performance and release
agreement is [Project engineering practices](docs/development-practices.md).
Coding agents also read the repository-level [AGENTS.md](AGENTS.md).

## Working on it

```sh
git clone https://github.com/fantuznet/sdr-revival.git && cd sdr-revival
python3 -m venv .venv && .venv/bin/pip install -e './sdrbox[web,test,sat]' -r .github/ci-requirements.txt
.venv/bin/sdrbox --config sdrbox/examples/stations.yaml --simulate demo serve --allow-edit \
  --backup-dir /tmp --health-log /tmp/health.log --data-dir /tmp/sdr --db /tmp/messages.db
# http://localhost:8080 : six simulated radios
```

Everything runs without radios: `--simulate demo` fakes six radios (three RTL-SDR sticks, Airspy R2, bladeRF, HackRF) and
prints sample decodes; `sdrdsp testsignal` writes recordings to receive from.

## Your first contribution

You need no radio, and no code for some of these:

- **Report what your radio did** with a
  [hardware report](https://github.com/fantuznet/SDR-revival/issues/new?template=hardware-report.yml).
  A run that failed is worth as much as one that worked. Leave out your address,
  your position and what you heard other people say.
- **Try something on a radio that nobody has tried**:
  [help wanted](https://github.com/fantuznet/SDR-revival/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22help%20wanted%22).
  Each of these issues lists the steps.
- **Pick a small task**:
  [good first issues](https://github.com/fantuznet/SDR-revival/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22good%20first%20issue%22).
  Say in the issue that you are on it, so that nobody does it twice.
- **Correct a guide** that was wrong or hard to follow. For a small change, the pencil on
  the page on GitHub is enough.

Not sure where something belongs? Ask in
[Discussions](https://github.com/fantuznet/SDR-revival/discussions).

## Pull requests

- One topic per pull request, or one wave of related work when asked for;
  the template in `.github/pull_request_template.md` lists what to fill in.
- Add a line under `## [Unreleased]` in [CHANGELOG.md](CHANGELOG.md)
  (Added, Changed or Fixed) for anything a user of the box would notice.
- Docs change with the code: README for the quick start, `docs/` for the
  details, `sdrbox/README.md` for the controller.
- Pull requests are merged with a merge commit (no squash), so the history
  keeps every change. `main` needs a green **CI gate**, an up-to-date
  branch and no new CodeQL alert of high severity
  ([ruleset](.github/rulesets/main.json),
  [what to do with an alert](docs/security-review.md#code-scanning-alerts)).
- Shell scripts must pass shellcheck, Python ruff (`ruff.toml`), Markdown
  markdownlint. Never add anything that transmits outside `sdrdsp tx-test`
  and its guards ([gnuradio/README.md](gnuradio/README.md#transmit-tests-licensed-amateurs-only)).
  The programs under `firmware/` for boards of their own, which the box never starts, are
  licence-exempt devices and hold their band, power and time on the air in the code
  ([weather sensor](firmware/weather-868/README.md)).

## Checks (CI)

Every pull request runs [CI](.github/workflows/ci.yml) on Debian 13 and
Ubuntu 26.04; the single **CI gate** check passes only when all of these do:

| Job | What it checks |
| --- | --- |
| Lint and static checks | `ruff check` and `ruff format --check` (config in `ruff.toml`), shellcheck on every `*.sh`, flowgraph structure (`scripts/ci/check_grc.py`), markdownlint, relative links and anchors (lychee), workflow files (actionlint) |
| Packages | every apt package list resolves on each distro |
| sdrbox tests | controller tests against simulated devices, coverage at least 85% |
| GNU Radio flowgraphs | every `.grc` compiles with `grcc`; receive and TX-guard chains run on synthetic recordings; sdrdsp coverage floor |
| Package install | `scripts/ci/install-test.sh`: build the `.deb` files, `apt install` them in a clean container, check files, user, `sdrbox check`/`status`/`setup`/`doctor`/`token`, `systemd-analyze verify`, the dashboard with and without a login token, lintian, then purge |
| Package upgrade | `install-test.sh upgrade`: install the latest release (or this tree as an older version before the first release), edit the stations file, upgrade; the edit and `/var/lib/sdrbox` must survive |
| Installer script | `scripts/01-install.sh --no-docker --no-gui --with-debs` in a clean container, the same checks, then `01-install.sh --check` and `uninstall.sh --packages` |
| Dashboard in a browser | Full headless Chromium suite against `--simulate demo` (login, live updates, controls and editing), plus focused Firefox/WebKit session, storage and responsive-layout smoke tests (`sdrbox/tests_ui`) |
| Smoke test and release tooling | `scripts/05-smoke-test.sh` against stub radio tools (PASS and FAIL paths, never transmits), `scripts/ci/release.py` tests, CHANGELOG format |
| Installer configs | rendered preseed through `debconf-set-selections -c`; autoinstall against Subiquity's JSON schema |
| Workstation venv | `scripts/ci/venv-test.sh`: the `04-workstation.sh` pip step leaves the apt-installed Python packages intact |
| readsb build, AIS and ACARS build, ADS-B map | `06-adsb.sh` builds readsb; AIS-catcher and acarsdec build, AIS-catcher decodes a synthetic recording and acarsdec a real one; the readsb command line and the aircraft map |
| TETRA vs osmo-tetra, DMR vs DSDcc and dsd-fme | independent decoders read the made-up signals of `sdrdsp tetra synth` and `sdrdsp dmr synth`; DSDcc and `sdrdsp dmr` agree on an off-air sample; dsd-fme and `sdrdsp dmr` count the same channels handed out |
| Published recordings (in the DMR vs DSDcc and dsd-fme job) | `scripts/ci/recordings.sh`: the weather balloon and RDS decoders read recordings of real signals that other projects publish, pinned by checksum |
| OpenWebRX+ user command | the pinned OpenWebRX+ container starts and accepts `openwebrx admin adduser` |
| Pi image configs, Pi edge install | the Pi images' cloud-init files checked by each distribution's cloud-init; `01-install.sh --edge --with-debs` on arm64 |
| Touch kiosk | `scripts/ci/kiosk-test.sh` on Debian 13 and Ubuntu 26.04, amd64 and arm64 ([kiosk.md](docs/kiosk.md#tested)) |
| Vulkan GPU package | build, install, check and purge `sdrdsp-vulkan` on lavapipe (amd64 and arm64) |
| Benchmarks, Windows | quick benchmarks ([perf.yml](.github/workflows/perf.yml)); the Windows zip and setup program: built, smoke-tested, installed, updated and removed ([windows.yml](.github/workflows/windows.yml)) |

Two jobs also run on every pull request without being part of the gate: **GPS fix on a real recording** (GNSS-SDR on a public recording) and **WSJT-X log** (the real WSJT-X decodes recordings from its own simulators in a virtual screen, and the Map must show the same stations).

Run the quick ones locally before pushing:

```sh
pip install -r .github/ci-requirements.txt
ruff check . && ruff format --check .
python3 scripts/ci/check_grc.py
(cd sdrbox && pytest)
docker run --rm -v "$PWD:/src" -w /src debian:trixie scripts/ci/install-test.sh   # package install test
```

Heavier suites run every night on GitHub's runners: ARM64, random test
order, thousands of property-test examples, a flake hunt, a 30-minute soak
and mutation testing ([nightly.yml](.github/workflows/nightly.yml)). How the
tests are laid out, the markers, and how to add one: [docs/testing.md](docs/testing.md).

What only simulated radios have shown gets an issue with the label `hardware` and its points
in the list of [field tests](docs/field-tests.md#how-the-list-stays-true).

External links are checked weekly ([links.yml](.github/workflows/links.yml)),
and Dependabot proposes GitHub Actions and Python updates every Monday.

The full local dashboard test needs Chromium; CI adds economical Firefox and
WebKit smoke coverage:

```sh
pip install -r .github/ui-requirements.txt && python -m playwright install chromium
(cd sdrbox && pytest -q tests_ui -n auto --dist loadgroup)   # one browser per core
```

Run the compatibility smoke tests locally with, for example:

```sh
python -m playwright install firefox webkit
(cd sdrbox && SDRBOX_SMOKE_BROWSERS=firefox,webkit pytest -q tests_ui/test_cross_browser.py)
```

## Reporting hardware results and bugs

Use the issue forms: **Hardware report** for a first run on a radio (what
worked, what did not), **Bug** for anything else. Attach the report from
`sudo sdrbox doctor`: it is read-only, redacts tokens and passwords, and
holds what is needed to debug (versions, USB tree, SoapySDR probe, kernel
log, service log, health log, stations file).

Releases: [docs/releasing.md](docs/releasing.md).
