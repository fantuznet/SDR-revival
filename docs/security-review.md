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
| Root-run backup, restore and removable profiles | One immutable input snapshot; descriptor-anchored, no-follow traversal; atomic publication; root-owned automatic-profile spool; restored owner/mode policy; hardlink, FIFO and symlink refusal | Archive replacement, path-swap, PAX/GNU expansion, SQLite ABA, hardlink and ownership tests in `sdrbox/tests/test_backup.py`, `test_profile.py`, `test_storage.py` and `test_clean.py` |
| Root cleanup and recording actions | Bounded descriptor traversal and inode-checked `unlinkat`/replacement; malformed metadata fails closed; operations cannot escape the selected data root | Parent-swap, external-victim, hardlink, malformed metadata and entry-budget tests in `test_clean.py` and `test_sensors_calls_recordings.py` |
| Dashboard credentials and browser boundary | Packaged HTTPS with a managed self-signed certificate; explicit plaintext escape hatch; token required on the packaged network listener; trusted-Host, same-origin, session-age, login-attempt, body, connection, SSE and viewer limits; security and no-store headers | CLI/TLS/certificate tests, hostile Host/origin/body tests, full Chromium regressions and focused Firefox/WebKit compatibility smoke in `test_certificates.py`, `test_web.py` and `sdrbox/tests_ui/` |
| Direct remote radio access | SoapyRemote disabled by default, separated from the web allowlist and limited to explicit `/32` or `/128` peers; service lifecycle is bound to the firewall; unguarded distribution units are disabled | Parser, guard, migration, unit and network-namespace checks in `scripts/ci/config-parser-test.sh`, `edge-test.sh` and `firewall-test.sh` |
| Long-running and web-triggered work | Bounded child output, request bodies, caches, catalogue walks, metadata, CSV exports, replay slots, RF-map imports, TDOA fan-out, recordings, node spool and free-space use | Fault/flood/cancellation/deadline/boundary tests throughout the `sdrbox/tests` suite |
| Release and dependency publication | Immutable SDR++ asset IDs and hashes; exact required release matrix; unified manifest and SPDX SBOM; GitHub build-provenance attestations; hidden draft until validation; shared publication mutex; remote tag SHA rechecked around every write; published assets are not replaced | `tests/release/test_supply_chain.py`, `test_release_tool.py` and `test_live_safety.py` |

The project test suite enforces an 85% coverage floor. This review's integrated
local run completed 1,362 tests (3 skipped hardware/platform cases) at 89.99%
line coverage; the pull request CI remains the authority for clean Debian,
Ubuntu, browser, package, image, CodeQL and dependency-review jobs.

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
covers the 14 former `capture_output=True` calls in `sdrbox`. The following
commands use the shared process reader in `processio.py`.

| Callers | Input and treatment |
| --- | --- |
| Board, doctor, GPU, tuning, RTL enumeration | Hardware, driver and OS diagnostics. Oversized responses fail before parsing. |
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

Separate follow-up work covers the standalone `sdrdsp` package. It has no
runtime dependency on the controller. Its own captures include CPU, GPU and
VOLK probes, decoder benchmarks, WSPR, GNSS recording and processing, and
Windows feed shutdown. A limit on the controller's pipes cannot bound memory
inside these tools. The Git tag lookup and mutation-report reader under
`scripts/ci` run only on build hosts.
