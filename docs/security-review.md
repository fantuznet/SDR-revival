# Security hardening review

This page is the durable follow-up register for the security and resource
boundary review performed for the changes under **0.12.0** in the
changelog. It intentionally describes controls and verification, not exploit
recipes. Report a suspected vulnerability through the process in
[`SECURITY.md`](../SECURITY.md), not in a public issue.

GitHub private vulnerability reporting is enabled for this repository. Use the
linked private report for technical details; a public issue is only a
detail-free fallback for requesting contact when that form is unavailable.

## P0/P1 findings addressed

| Boundary | Remediation | Regression evidence |
| --- | --- | --- |
| Root-run backup, restore and removable profiles | One immutable input snapshot; descriptor-anchored, no-follow traversal; atomic publication; root-owned automatic-profile spool; restored owner/mode policy; hardlink, FIFO and symlink refusal | Archive replacement, path-swap, PAX/GNU expansion, SQLite ABA, hardlink and ownership tests in `sdrbox/tests/test_backup.py`, `test_backup_sources.py`, `test_profile.py`, `test_storage.py` and `test_clean.py` |
| Root cleanup and recording actions | Bounded descriptor traversal and inode-checked `unlinkat`/replacement; malformed metadata fails closed; operations cannot escape the selected data root | Parent-swap, external-victim, hardlink, malformed metadata and entry-budget tests in `test_clean.py` and `test_sensors_calls_recordings.py` |
| Dashboard credentials and browser boundary | Packaged HTTPS with a managed self-signed certificate; explicit plaintext escape hatch; token required on the packaged network listener; trusted-Host, same-origin, session-age, login-attempt, body, connection, SSE and viewer limits; security and no-store headers | CLI/TLS/certificate tests, hostile Host/origin/body tests, full Chromium regressions and focused Firefox/WebKit compatibility smoke in `test_certificates.py`, `test_web.py` and `sdrbox/tests_ui/` |
| Direct remote radio access | SoapyRemote disabled by default, separated from the web allowlist and limited to explicit `/32` or `/128` peers; service lifecycle is bound to the firewall; unguarded distribution units are disabled | Parser, guard, migration, unit and network-namespace checks in `scripts/ci/config-parser-test.sh`, `edge-test.sh` and `firewall-test.sh` |
| Long-running and web-triggered work | Bounded child output, request bodies, caches, catalogue walks, metadata, CSV exports, replay slots, RF-map imports, TDOA fan-out, recordings, node spool and free-space use | Fault/flood/cancellation/deadline/boundary tests throughout the `sdrbox/tests` suite |
| Release and dependency publication | Immutable SDR++ asset IDs and hashes; exact required release matrix; unified manifest and SPDX SBOM; GitHub build-provenance attestations; hidden draft until validation; shared publication mutex; remote tag SHA rechecked around every write; published assets are not replaced | `tests/release/test_supply_chain.py`, `test_release_tool.py` and `test_live_safety.py` |

The project test suite enforces an 85% coverage floor. This review's integrated
local run completed 1,362 tests (3 skipped hardware/platform cases) at 89.99%
line coverage; the pull request CI remains the authority for clean Debian,
Ubuntu, browser, package, image, CodeQL and dependency-review jobs.

## Code scanning alerts

CodeQL scans Python, JavaScript, C/C++ and GitHub Actions workflows on
every pull request and on `main` ([security.yml](../.github/workflows/security.yml)). A new alert of high
severity stops the merge. Fix what is right. Dismiss an alert only when the code
shows that it is wrong, and write the reason into the dismissal; only the owner
of the repository can do that.

Dependency review rejects newly introduced vulnerable dependencies at low
severity and above. Dependabot checks Actions, Python and Compose weekly.
Before a release, review the [security dashboard](https://github.com/fantuznet/SDR-revival/security)
with the appropriate repository permissions. Successful scans alone cannot
establish whether earlier alerts remain open.

The following table records the review of 16 alerts on 2026-12-26
([#395](https://github.com/fantuznet/SDR-revival/issues/395)):

| Alerts | What CodeQL says | Result |
| --- | --- | --- |
| 26 to 34, `satpictures.py` | a path made from the address of a request | False: the name of a pass must match a fixed pattern before it names a folder, and a picture must lie inside that folder |
| 12 and 13, `survey.py` | a path made from the address of a request | False: the survey's id must match a fixed pattern of digits before it names a file |
| 15 and 16, `spacewx.py` | private data printed | False: `ssn` is the sunspot number, not a social security number |
| 14, `basemap.py` | an incomplete check of an address | False: it only picks the credit line for map tiles the operator chose |
| 17, `tdoa_node.py` | a stack trace sent to a visitor | False: it is one line that says why `chronyc` could not start |
| 10, `nav.js` | only the first `&` of a label is escaped | Right, without effect: the labels are fixed text. Now every `&` is escaped |

In v0.28.0, automatic map credit uses the tile URL's hostname. The TDOA node
now returns fixed error messages for clock command failures and invalid output.
For a local diagnosis, run `chronyc -c tracking` on that node.

Two more came up on 2026-12-27, before 0.25.0
([#446](https://github.com/fantuznet/SDR-revival/pull/446)). Both were right and are repaired:

| Place | What CodeQL says | Result |
| --- | --- | --- |
| `satpictures.py`, "decode again" | a path made from the address of a request | Right in one case: a link in the folder of the passes was followed. Now the name is taken from the folders that are there |
| `satplan.py`, the list of passes | the text of an exception sent to a visitor | Right: such a text can name files of the box. The page now gets fixed sentences, and the text goes to the log. Since 0.25.1 the page of one pass and the schedules do the same for the operator's file with the orbits ([#475](https://github.com/fantuznet/SDR-revival/issues/475)) |

Dependabot had no alert on 2026-12-31. It reads the versions this repository names, not
what a box has installed: the packages use the `python3-starlette` of Debian or Ubuntu, which
is older. So the published faults of Starlette were compared with what the dashboard does:

| Fault | Fixed in Starlette | Does it reach the dashboard? |
| --- | --- | --- |
| CVE-2025-62727, a request for very many parts of a file keeps the server busy | 0.49.1 | Yes, on files that need no login. The dashboard now ignores a request for more than 8 parts and sends the whole file |
| CVE-2026-48818, on Windows a file name can make the server connect to another computer | 1.1.0 | Yes, on Windows with an older Starlette. Such names are now refused before they are looked for |
| CVE-2026-48710 and CVE-2026-54282, an address put together from what the browser sends | 1.0.1, 1.3.0 | Not with the usual list of names the box answers to. The login check now reads the same path as the router in any case |
| CVE-2024-47874, CVE-2025-54121 and CVE-2026-54283, forms and uploads | 0.40.0, 0.47.2, 1.3.1 | No: the dashboard reads no forms |
| CVE-2026-48817, `HTTPEndpoint` | 1.1.0 | No: not used |

Distributions repair faults without a new version number, so the number alone does not tell
whether a box had them. These guards work with every version.

From 300 changed files on, GitHub seems unable to tell old alerts from new ones,
and an open alert on `main` then stops the pull request.

A successful CodeQL check can omit files it could not read. Maintainers
with access to code scanning can review coverage on GitHub's
[tool status page](https://docs.github.com/en/code-security/how-tos/find-and-fix-code-vulnerabilities/manage-your-configuration/use-the-tools-status-page-for-code-scanning).
In this repository, open **Security and quality → Code scanning → Tool status** and
select **CodeQL**. `tests/test_code_scanning.py` guards against the two
causes found so far.

## Follow-up register

These are qualification or defence-in-depth tasks, not known open P0/P1
defects:

1. **Qualify the hardened Linux units on physical radios.** CI proves package
   installation and simulated operation on Debian 13 and Ubuntu 26.04. Record
   USB, realtime-priority, SoapyRemote/VPN and shutdown results using
   [`support-levels.md`](support-levels.md) before claiming physical coverage.
2. **Establish certificate trust deliberately.** The generated certificate
   encrypts traffic but is not a public identity. Pin/copy it over a trusted
   channel, provide a private CA certificate for TDOA peers, or install an
   operator-managed certificate. Reissue after a stable management address is
   added or changed.
3. **Deepen native supply-chain analysis.** CodeQL scans C/C++ in no-build
   mode; add a manual-build query pass if generated/native code grows. Convert
   the Windows Conda solve and release Python tools to fully pre-resolved,
   hash-locked inputs when maintainable across supported architectures.

Review this register at every release. A newly reproduced security defect is
not a documentation follow-up: handle it privately, add a failing regression,
fix it, and publish an advisory when appropriate.

## Local command output

The controller audit for [#135](https://github.com/fantuznet/SDR-revival/issues/135)
covers the 14 former `capture_output=True` calls in `sdrbox` and the pager
mode probe. The following commands use the shared process reader in
`processio.py`.

| Callers | Input and treatment |
| --- | --- |
| Board, doctor, GPU, tuning, RTL enumeration | Hardware, driver and OS diagnostics. Oversized responses fail before parsing. |
| Pager mode probe (`multimon-ng -h`) | The installed decoder's banner. An oversized, held-open or late reply lists no demodulators. A busy control slot defers the probe to the next request. |
| Gain prelaunch and CLI, benchmark and Git probes | Local programs and structured results. A partial result cannot supply a gain setting or benchmark. Prelaunch stays in the station's process group. |
| Firmware and RTL EEPROM | Vendor tools may be writing hardware. Excess output is discarded until the tool exits or reaches its deadline. The response is rejected on overflow. |
| Storage, profiles, wear offload and cleanup | Local utilities handling disks, services and packages. Maintenance commands have a 600-second deadline. Package update and installation allow one hour per command. |
| Component import checks, package update and installation | Only the exit status matters. Both streams go directly to the null device. |

Each controller process admits up to eight of these commands concurrently.
Each capture retains at most 2 MiB of standard output and 512 KiB of standard
error, a combined limit of 20 MiB of raw data across active captures.
Invalid UTF-8 is replaced. On a reported output overflow during a write,
check the device or system state before repeating the operation. A write
may already have completed.

`sdrbox/tests/test_control_output.py` exercises simulated commands, including
timeouts, malformed bytes, capacity exhaustion and a child that inherits
both pipes. The Windows and Linux controller jobs run these tests.

Dashboard panel runs and capture waterfalls use the same process-group
and pipe cleanup with separate budgets. Up to eight panel jobs each retain
8 MiB of stdout and the last 64 KiB of stderr. Up to two waterfall jobs
each retain a base64 image of at most 2,097,152 cells plus 64 KiB of JSON
overhead and the last 64 KiB of stderr. A replaced or cancelled panel keeps
its budget until the worker has been reaped and the pipes closed. A timeout,
overflow or inherited pipe left open after exit invalidates the result.
Linux stops the process group. Windows uses `taskkill /T /F` and falls back
to the leader handle. Once a leader has exited on Windows, its descendants
may no longer be reachable through that handle. Pipe readers poll for
cancellation independently of process exit on both platforms.

Decoder supervisors, ADS-B, metrics, spectrum, TX console, GPS and
clock-reference workers read lines with `bounded_output_lines`. Calibration
captures, certificates and benchmarks use `bounded_communicate`.
Commands whose output is never captured (`taskkill`
with null streams, `systemctl` from `sdrbox setup`, and CLI pass-through
`subprocess.call` in gain, bias-tee and component builds) inherit the
terminal and retain nothing.

### sdrdsp

`sdrdsp` has no runtime dependency on the controller, so it has its own
equivalent, `sdrdsp/procio.py` (`run_bounded`). It starts the child in its own
process group (a Windows console group ended with `taskkill /T /F`, falling
back to the process handle), gives it the null device as input, drains both
pipes concurrently, replaces invalid UTF-8 and translates line endings as text
mode did. A deadline kills the group and raises `TimeoutExpired`; an overflow
or a pipe held open by a descendant kills the group and returns exit code 125
with the reason instead of partial output. At most eight captures run at once
per process.

| Callers | Ceiling (stdout / stderr) | Treatment |
| --- | --- | --- |
| Host capability, Vulkan probe, VOLK `volk-config-info`, `dpkg-query` for Mesa, `nvidia-smi`, perf environment | 2 MiB / 512 KiB | Driver and system probes. An overflow reads as "probe crashed" or as no value. |
| GNSS recording (`sdrdsp record` for `gps snap`/`record`) | 2 MiB / 512 KiB | Radio-driven event stream. An overflow is a failed recording. |
| GNSS-SDR fix | 8 MiB / 2 MiB | Per-channel tracking and PVT console. An overflow gives no fix. |
| WSPR (`wsprd`), perf decoders (`multimon-ng`, `atest`) | 2 MiB or 8 MiB / 512 KiB | Decoders fed with recordings. An overflow is a decoder failure or zero decoded frames. |
| VOLK profiling (`volk_profile`) | discarded / last 512 KiB | Profiling can take minutes and has no deadline. The final stderr line identifies a failure even after verbose progress output. Success is the exit code plus the written profile. |

Windows feed shutdown runs `taskkill` with null streams and a two-second
deadline. Long-lived feed pipelines (`inventions/feeds.py`) and the perf pipe
benchmark stream their output and are not captures. `tests/test_procio.py`
covers overflow, timeouts, process-group cleanup, invalid UTF-8 and inherited
pipes for the helper, the probe class, VOLK profiling, GNSS-SDR and `wsprd`.
The Linux and Windows sdrbox jobs run the same fault cases against both
readers in `test_bounded_runners_on_this_platform` in `test_control_output.py`.
The Windows job covers console groups, `taskkill` and `PeekNamedPipe` reads.

The Git tag lookup and mutation-report reader under `scripts/ci` run only on
build hosts and are outside this audit.
