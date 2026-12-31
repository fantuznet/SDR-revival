# Testing

How the SDR box is tested, where each kind of test lives, what runs on every
pull request and what runs every night, and how to add a test. No radios are
needed for any of it: sdrbox runs against simulated devices, sdrdsp against
synthetic recordings. Hardware checks are a separate, manual step
([bring-up](bringup.md) and [field checklist](field-checklist.md)).

## What runs when

| When | Where | What |
| --- | --- | --- |
| Every pull request | [ci.yml](../.github/workflows/ci.yml), the **CI gate** | lint, both test suites on Debian 13 and Ubuntu 26.04 with coverage floors, packages, installer, upgrade, the dashboard in a browser, Vulkan on lavapipe (x86-64 and ARM64), quick benchmarks. The full list: [CONTRIBUTING.md](../CONTRIBUTING.md#checks-ci) |
| Every night, 02:41 UTC | [nightly.yml](../.github/workflows/nightly.yml) | the heavy suites below; a failed night opens an issue labelled `nightly` |
| Mondays | [firmware-pins.yml](../.github/workflows/firmware-pins.yml), [base-images.yml](../.github/workflows/base-images.yml) | pinned firmware still matches the vendors' files; a newer Raspberry Pi OS, Ubuntu or Debian base image opens an issue labelled `base-image` |
| Mondays and pushes to main | [perf.yml](../.github/workflows/perf.yml) | full benchmarks ([benchmarks.md](benchmarks.md)) |
| Every pull request, pushes to main, Saturdays | [security.yml](../.github/workflows/security.yml) | CodeQL for Python, JavaScript, C and C++ and the workflows; on pull requests also the dependency review ([what it stops](release-integrity.md#checks-that-run)) |
| Pushes to main | [pages.yml](../.github/workflows/pages.yml) | builds and publishes the [demo website](demo-site.md) |
| Mondays, and changes to the inventions or the data hub on main | [inventions-soak.yml](../.github/workflows/inventions-soak.yml) | each experiment on 300 made-up scenes, at least 97 % must be right; real data from the platforms |
| Mondays, and pull requests that touch what fetches data | [live-data.yml](../.github/workflows/live-data.yml) | the online services still answer in the form that the box reads |
| Changes to the Airspy R2 lab | [airspy-r2.yml](../.github/workflows/airspy-r2.yml) | build and simulations of the [experimental firmware](../firmware/airspy-r2/README.md) |
| Weekly | [links.yml](../.github/workflows/links.yml) | external links in the docs |
| Weekly | [field-tests.yml](../.github/workflows/field-tests.yml) | the list of [field tests](field-tests.md#how-the-list-stays-true) still says what the GitHub issues say |

Heavy work runs on GitHub's runners, not on the box: the nightly suites
take about an hour of runner time spread over a dozen parallel jobs.

## Where the tests live

| Folder | Runner | What it covers |
| --- | --- | --- |
| `sdrbox/tests/` | `cd sdrbox && pytest` | the controller: stations file, inventory, leases, supervisor, health, store, scheduler, OpenWebRX+ bridge, backups, TDOA, web API, CLI |
| `sdrbox/tests_ui/` | `cd sdrbox && pytest tests_ui` | full dashboard/demo-site coverage in headless Chromium; focused Firefox/WebKit compatibility smoke in CI |
| `tests/` | `make -C gnuradio check` | sdrdsp: flowgraphs compiled with `grcc`, every receive chain on synthetic recordings, TX guard, accelerator (CPU and Vulkan), TDOA and calibration maths, inventions |
| `tests/smoke/` | `tests/smoke/run.sh` | `scripts/05-smoke-test.sh` against stub radio tools |
| `tests/release/` | `python3 -m unittest discover -s tests/release` | release notes and asset tooling; the CI hardening (`test_ci_harden.py`) |
| `scripts/ci/` | CI jobs | install, upgrade, edge, Vulkan, ADS-B, firewall tests in clean containers; `cli_docs.py` and `mutation.py` |

Both suites use the code of their own checkout, also on a computer where SDR box
is installed: `tests/conftest.py` and `sdrbox/conftest.py` put it first, for the
programs that tests start too. A test needs no `sys.path` line of its own.

Test files are named after the module they test (`test_store.py` for
`store.py`). Cross-cutting suites are named after the quality they check:

| File | Quality | Examples |
| --- | --- | --- |
| `test_properties.py`, `tests/test_properties_dsp.py` | correctness for any input | any stations file is accepted or refused with a message, never a traceback; frequencies round-trip; captures read back what was written |
| `test_odd_input.py` | stability | every address of the dashboard answers odd input with a sentence: numbers that are none, a text cut in the middle of an emoji, a list where a mapping belongs. New pages and forms are found by themselves |
| `test_faults.py` | stability | decoders that crash, hang, flood, print raw bytes, ignore SIGTERM or fork; start/stop churn leaks no threads, processes or files |
| `test_integrity.py` | integrity | the message database after a killed writer, two processes on one file, an old schema; backups that are edited, truncated, bit-flipped or full of symlinks |
| `test_backup_sources.py` | integrity | what a backup leaves out, refuses and names: links, pipes, files and databases that change or are replaced while they are read, a full disk, every size limit |
| `test_consistency.py` (both suites) | consistency | every command shown in the docs exists and every command is shown; help texts render; stations files in the docs parse; versions agree |
| `test_soak.py` | stability over time | the real server for minutes to hours under churn |

### File sharing on Windows

The dashboard, command line and decoder workers can read the same file
during a replacement. The controller and DSP tools can run under different
Python installations, so `sdrbox.fileio` and `sdrdsp.boxpaths` each retry
`PermissionError` for up to one second on Windows. Other I/O errors
propagate immediately. A retry cannot serialize two independent writers.

| Files or writers | How concurrent access is handled |
| --- | --- |
| User notes, gains, pointing checks, chosen passes, check-ups, online comparisons and RF map imports | Read before merging changes. `json_to_change` distinguishes a missing file from an unreadable one and sets aside damaged JSON. |
| Guide ticks, clock readings, field test results | Bounded reads and replacement retries. When a read still fails, the Guide keeps new ticks in memory, the clock can use the other cache and field tests refuse edits. |
| Satellite pass notes, survey and pointing snapshots, gain plans, station settings, position, ham feeds, SigMF metadata and call records | Replacement retries on publication. Some display readers can still miss a refresh. The weather pass worker also locks its note during reads. |
| Live aircraft data, GPS position and fix histories | `sdrdsp.adsb` publishes a new snapshot each second. `gpsplace` has its own short retry. GPS and TDOA rotate bounded logs under their own locks. |
| Recording operations, housekeeping, workbench annotations, backups, profiles, tokens, certificates and OpenWebRX+ updates | Keep their own file identity, permission or concurrent edit checks. Retrying a rename alone could separate a check from the operation. |
| Map tiles, firmware, clock backups, pending station edits, WiGLE credentials, map environment, TDOA downloads, WAV exports and VOLK profiles | Separate staging or export paths. They have no general retry guarantee if another program holds the destination open. |

[sdrbox/tests/test_shared_progress.py](../sdrbox/tests/test_shared_progress.py)
simulates temporary and persistent sharing failures on any platform.
[sdrbox/tests/test_fileio.py](../sdrbox/tests/test_fileio.py) also tests
native Windows file handles on the Windows runner.

## Markers

Markers group tests across files. They are registered in
`sdrbox/pyproject.toml` and `tests/pytest.ini`, and an unknown marker is an
error (`--strict-markers`), so a typo cannot silently hide a test.

| Marker | Meaning | Default run |
| --- | --- | --- |
| `property` | property-based (Hypothesis) | yes, 100 fixed examples per test |
| `fault` | fault injection in the supervisor | yes |
| `integrity` | data that must survive | yes |
| `consistency` | docs, help, examples and code agree | yes |
| `soak` | long run under churn | no: `pytest -m soak` |
| `xdist_group` | tests sharing a slow fixture (the demo site) stay on one worker | yes |
| `checkout` | needs the repository around sdrbox (`scripts/`, `sdrdsp/`), not only the installed package | yes |

Run one group: `pytest -m integrity`; everything but one: `pytest -m "not fault"`.

### Side by side

The dashboard tests, the sdrdsp suite on GNU Radio and the one in the Windows
bundle run with one worker per CPU core (`pytest -n auto`, pytest-xdist). A new
test must therefore not count on a fixed port, a shared file or being alone on
the computer. Tests that need the same slow fixture get
`pytest.mark.xdist_group("name")` and `--dist loadgroup`; a test that measures
time runs in a step of its own, as the page budget does.

### On a slow computer

A browser test can pass here and fail on GitHub because answers come later there. Let the
made-up box answer 0.1 to 1 second late instead of waiting for the next red run, a few files
at a time:

```sh
cd sdrbox
PYTHONPATH=tests_ui/slow_answers SLOW_API=1.0 SLOW_SEED=1 \
  pytest -q -p no:randomly -n 3 --dist loadgroup tests_ui/test_point_page.py
```

Another `SLOW_SEED` gives other delays. Leave out `test_page_budget`, which measures time. A
failure is worth a look at the page before the test: the ignored press on **Arm**, the login
form that came back and the kiosk's repeated question for the street map were found this way.

## Property-based tests

[Hypothesis](https://hypothesis.readthedocs.io/) generates the inputs and,
when a test fails, shrinks them to the smallest one that still fails. Three
profiles, chosen with `HYPOTHESIS_PROFILE`:

| Profile | Examples | Random | Used by |
| --- | --- | --- | --- |
| `ci` (default) | 100 | no, the same examples every run | pull requests: a red build is never luck |
| `nightly` | `HYPOTHESIS_MAX_EXAMPLES`, 3000 | yes | nightly workflow |
| `dev` | 20 | no | quick local runs |

When the nightly run finds a failure, its log shows the input. Add it as an
`@example(...)` on the property test (it then runs in every pull request)
and fix the code. The ones found so far are kept that way: `"inf"` and
`1e400M` as frequencies, `devices: [1, 2]`, a station whose `device` is a
list, `gain: high`, an empty recording, a southern polar latitude.

## Nightly

| Job | What | On failure |
| --- | --- | --- |
| Full suites | both suites on Debian 13 and Ubuntu 26.04 on x86-64 **and ARM64**, random test order (seed = run id), 3000 property examples, Vulkan on lavapipe so CPU and GPU outputs are compared on both architectures | red; the log has the seed: `pytest -p randomly --randomly-seed=N` replays the order |
| Flake hunt | 10 separate browser jobs and 5 controller test orders, at most 5 jobs in parallel | each job keeps a log and replay command, failed browsers also keep screenshots |
| Soak | `sdrbox serve --simulate demo` for 30 minutes under start/stop churn, status polls, event streams, searches and metrics; memory, threads, open files and child processes must level off | red; `soak-samples.csv` kept |
| Mutation | [mutmut](https://github.com/boxed/mutmut) on `units`, `leases`, `config`, `txguard`, `backup`, `supervisor`, one job each, at most 100 minutes; the changed copy stands beside `sdrbox/`, so its tests find the repository | red when nothing was tested or the tests fail on the unchanged code; surviving mutants never fail it: score, survivors and functions no test runs are in the run summary |

Mutation testing first runs the suite once to learn which test runs which
function, then repeats only those tests for each change, the cheapest changes
first. A large module does not get through in 100 minutes; the summary then
says how many changes were not reached, and the score counts the tested ones
only.

Each browser pass starts its own simulator and data directories. This keeps
backups, surveys and saved settings from an earlier pass out of the next one.
One controller pass repeats seed 6849, which previously exposed file descriptor
pressure during backup. The other four seeds vary per run. Each test process
has 30 minutes to complete, leaving time for logs before the job deadline.
A test failure or timeout fails its job even if writing the log succeeded.
Logs and failure screenshots expire after seven days.

Run it by hand from the Actions tab (Nightly tests, Run workflow) with a
shorter soak or more examples. Locally:

```sh
pip install -e './sdrbox[web,test,sat]' -r .github/ui-requirements.txt -r .github/nightly-requirements.txt
cd sdrbox
HYPOTHESIS_PROFILE=nightly pytest -m property          # thousands of examples
pytest -p randomly --randomly-seed=1234                 # one random order
SDRBOX_SOAK_SECONDS=120 pytest -m soak -s               # a two-minute soak
python ../scripts/ci/mutation.py src/sdrbox/units.py    # one module, here about 9 minutes on 4 cores
python ../scripts/ci/mutation.py src/sdrbox/config.py --max-minutes 30   # stop there and report
mutmut show sdrbox.units.x_parse_hz__mutmut_4           # what a survivor changed
```

## Outside outages

CI pulls from services it does not control: Debian and Ubuntu mirrors,
container registries and release downloads. Their outages are not test
failures, so the Linux jobs that build, test or release (CI, nightly, benchmarks, images,
release) start with the
[harden action](../.github/actions/harden/action.yml), which runs
[`scripts/ci/harden.sh`](../scripts/ci/harden.sh) (CI only, never on a box):

- **apt**: `Acquire::Retries` for single files, and
  [`scripts/ci/apt-retry.sh`](../scripts/ci/apt-retry.sh) as
  `/usr/local/sbin/apt-get`, so every script keeps calling plain `apt-get`.
  A run that failed on a mirror or network error (a mirror mid-sync, a hash
  mismatch, a refused connection) is repeated up to four times with
  backoff, and before the third try the sources move to a second official
  mirror of the same signed archive (`azure.archive.ubuntu.com`,
  `cdn-aws.deb.debian.org`). Any other failure, such as a missing package or
  a conflict, returns at once. The **Packages** job warns if a fallback
  mirror stops answering.
- **A mirror that is only slow** never fails, so fetching also has a time
  limit: 90 seconds for the package lists, 180 for the packages of one
  command. Packages are fetched first, on their own (`--download-only`), and
  only fetching is ever stopped, never unpacking or configuring. At the limit
  the sources move to the second mirror at once and the download goes on from
  where it was. The last try has no limit, so a slow day everywhere is slow,
  not red. GitHub's Ubuntu runners name a mirror list in their sources
  (`/etc/apt/apt-mirrors.txt`); there the switch moves Azure's mirror to the
  end of that list.
- **Job containers** are pulled before any hardening step runs. If the
  runner reports a registry data limit while starting the container, use
  **Re-run failed jobs**. The default for Debian and Ubuntu is Google's
  `mirror.gcr.io/library` cache. Attempt 2 switches to
  `public.ecr.aws/docker/library` so a temporary outage of either registry
  has a recovery path. Later attempts return to the Google mirror. A repository
  variable named `CI_REGISTRY` overrides both defaults on every attempt.
  CI, Benchmarks, Nightly and the live USB builder use this order.
  No workflow automatically retries failed tests.
- **Docker Hub pulls in steps** (OpenWebRX+, tar1090, the live image build)
  go through `mirror.gcr.io` first and are retried with
  [`scripts/ci/retry.sh`](../scripts/ci/retry.sh), anonymously after a
  refused login. The OpenWebRX+ image exists only on Docker Hub: when the
  Hub refuses the runner (rate limit, refused login) after every retry, the
  **OpenWebRX+ user command** job warns that its check did not run instead
  of failing. Any other pull error, such as a digest that does not exist,
  still fails.
- **Pinned downloads** use `curl --retry 8 --retry-max-time 300 --retry-all-errors`:
  about four minutes of waiting, because a download server once refused for a whole minute.
  They are still checked by SHA-256.
- **Git downloads** for decoders and release tag checks use the
  [installer limits](install.md#building-tools-from-source). A failed fetch
  stops the job before image upload or release note updates. The job's
  own time limit still applies across attempts.

Retries are only for fetching. Tests are never retried (see below), with one
exception that says so in its log: when GNSS-SDR ends well but finds no
position in the public GPS recording, `scripts/ci/gps_fix.py` prints
GNSS-SDR's own last lines and runs it once more, with a warning on the job.
GNSS-SDR is not repeatable from run to run: in one run in five it loses one
of the only four usable satellites once and starts on it again. A crash, a
wrong position or a missing navigation file still fails at once.

### Image boot reports

The live USB boot report recognises both direct serial output and the
timestamped `sdrbox-live` journal lines. It prints up to 1,024 bytes per
diagnostic line. The verdict uses the complete log, including any failure
reported after a pass. The [Pi boot report](raspberry-pi.md#not-tested-yet)
reserves space for the journal even if the service status is very long.

### Live data sources

The [live check](../.github/workflows/live-data.yml) runs weekly, on demand
and on pull requests that touch the fetchers. Run
`python3 tools/check_live_sources.py` to check the same public feeds at the
example location. The summary marks a failed connection, a timeout or HTTP
429 or 5xx as **WARN** and continues with the other sources. An HTTP 403
also warns for the ionosonde, observatory and Hp30 feeds and for the Australian
transmitter register, where providers may restrict access. A warning means the check could not verify that feed.
A malformed reply or missing required data still fails the run, even during
another provider's outage. Earthquake and ionosonde feeds can legitimately
have no nearby records. An error object in place of a list still fails. If the
Australian register has other columns than the reader knows, the summary names
them: that file could not be read when its reader was written.

## Flaky tests

A test that fails now and then is a bug, in the test or in the code, and
both have turned up: the TDOA node-health test matched `clock +8` against a
measured 78 ms on a loaded runner (now it reads the number and allows a
range), and the dashboard stayed on "connecting" while the scheduler
fetched orbital elements under its lock (fixed in the code). When one
appears:

1. Re-run it in a loop, under load if it is timing:
   `pytest --count 50 -x tests/test_x.py::test_y` (pytest-repeat).
2. If it depends on order: `pytest -p randomly --randomly-seed=N` with the
   seed from the log.
3. Fix the cause. Wait for a condition (`wait_for`, Playwright's `expect`
   with a timeout) instead of sleeping a fixed time; compare measured times
   with a tolerance; never share a port, a file or a global between tests.
   Do not add retries.

## Coverage

The CI gate keeps floors: sdrbox at least 85%, sdrdsp at least 84%. Each run
puts a per-file table in the job summary (Actions, the run, the sdrbox or
GNU Radio job), sorted with the least covered first. Locally:
`cd sdrbox && pytest --cov=sdrbox --cov-report=term-missing`.

## Adding a test

- Put it in the file of the module it tests, or in one of the cross-cutting
  files above when it is about a quality rather than a module.
- Name it as a sentence about the behaviour: `test_tampered_archive_is_refused`,
  not `test_backup_3`. Open with a docstring when the reason is not obvious.
- No radios, no network: simulated devices (`--simulate demo`,
  `SimulatedBackend`), synthetic recordings (`sdrdsp testsignal`), local
  sockets on port 0, `tmp_path` for files.
- A bug fix comes with the test that failed before it.
- Never add anything that transmits outside `sdrdsp tx-test` and its guards.

## Unattended operation

Use disposable files and simulated inputs. The controller tests below
exercise timeouts, quiet channels, failed launches, lease handovers,
resource exhaustion and backup integrity. Run from the checkout root
with the controller test dependencies installed.

```bash
python -m pytest -q sdrbox/tests/test_{archive_bridge,system,unattended_stations,flowhealth,stationlimits,shared_capture,edgeiq}.py
python -m pytest -q tests/test_{edge_iq,shared_channels,sample_heartbeat}.py
```

The GNU Radio jobs run the synthetic recording tests. In the Debian and
Ubuntu package jobs, the `sdr` account requests a backup, verification
and a count-only restore preview over a local socket. The installed worker
uses synthetic files in a private temporary directory. The test checks
root-only access, rejection of restore and path requests, and recovery
after the worker exits during verification. The container passes the
connected socket to the worker and checks the systemd units separately.
Socket activation on a booted host still needs a field check.

The hosted Linux smoke job tests cgroup delegation, bounds and descendant cleanup
in a temporary service. Chromium exercises the [station controls](unattended-stations.md)
and backup status panel.

Record actual device behavior separately using the [hardware qualification
record](support-levels.md). In particular, a fresh aircraft JSON file
proves writer activity. Only an independent sample-flow observation
can confirm the upstream receiver is delivering samples.
