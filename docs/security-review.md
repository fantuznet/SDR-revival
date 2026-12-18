# Security hardening review

This page is the durable follow-up register for the security and resource
boundary review performed for the changes under **Unreleased** in the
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
| Dashboard credentials and browser boundary | Packaged HTTPS with a managed self-signed certificate; explicit plaintext escape hatch; token required on the packaged network listener; trusted-Host, same-origin, session-age, login-attempt, body, connection, SSE and viewer limits; security and no-store headers | CLI/TLS/certificate tests, hostile Host/origin/body tests and Chromium regressions in `test_certificates.py`, `test_web.py` and `tests_ui/test_web_hardening.py` |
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
4. **Broaden browser qualification.** Chromium carries the full dashboard
   regression suite. Add economical Firefox/WebKit smoke jobs for session,
   storage and responsive-layout behavior when runner cost permits.

Review this register at every release. A newly reproduced security defect is
not a documentation follow-up: handle it privately, add a failing regression,
fix it, and publish an advisory when appropriate.
