# Project engineering practices

This is the durable engineering agreement for SDR-revival. It records the
working practices that have proved useful across implementation, packaging,
security review, performance work and releases. It applies to maintainers,
human contributors and coding agents. When a pull request needs an exception,
state the exception and its reason in that pull request.

## Product and architecture principles

1. **Local-first and self-hosted.** Core receive, analysis and control paths
   must remain useful without a cloud account. Remote access is an explicit
   deployment choice, not an assumed trust boundary.
2. **Radio safety is a hard boundary.** Receive features must not accidentally
   enable transmission. TX remains opt-in, band-checked, visibly armed,
   auditable and easy to stop. Direct hardware-sharing protocols that bypass
   those controls are isolated and prominently documented.
3. **Useful without hardware.** New control and visualization work should have
   simulated, recorded-signal or synthetic fixtures whenever that can exercise
   its logic. Simulation is evidence for software behavior, never a substitute
   for physical qualification.
4. **Bound every shared resource.** Network bodies, streams, subprocess output,
   caches, queues, histories, directory walks, archive expansion, concurrency,
   disk use and shutdown waits need explicit, named budgets and predictable
   failure behavior.
5. **Prefer simple, observable designs.** A user should be able to understand
   what is running, what owns a radio, why an operation was refused and how to
   recover. Avoid hidden magic that makes first use easier but later diagnosis
   opaque.
6. **Preserve performance deliberately.** Measure representative steady-state
   and concurrent workloads before and after changes to hot paths. Keep
   allocations and copies proportional to bounded working sets, not total
   stream or catalogue size.

## Evidence and support claims

Use the levels in [`support-levels.md`](support-levels.md): implemented,
unit/simulated, recorded-signal, packaged, physically tested and endurance
tested are different claims. Documentation, badges and release notes must say
which evidence exists.

- Debian 13 and Ubuntu 26.04 package jobs are first-class automated targets.
- Use a GitHub Windows runner for compilation and automated unit/integration
  coverage. Use a clean Windows Sandbox for installer install/upgrade/uninstall,
  service elevation, GUI/process-tree behavior and migration from a retained
  prior release. If that environment is unavailable, record the untested gate
  and risk explicitly; passing Linux tests is not enough.
- Physical USB, RF, realtime-priority and multi-radio behavior is recorded on
  the relevant hardware issue or qualification record. Ask for access to the
  Debian hardware host only when simulated/container evidence cannot answer
  the question.
- Unsupported or unqualified behavior should degrade clearly and safely,
  without pretending the backend is present.

## Change and issue workflow

1. Work on a branch; do not push directly to `main`.
2. Checkpoint the first coherent slice after its focused tests and lint: create
   a commit, push the branch and open a draft pull request. Record the branch,
   PR and exact head SHA, then continue through additional reviewable commits.
   A local-only workspace is not a durable checkpoint. If authorized GitHub
   access is unavailable, preserve a recoverable local bundle and report why
   the durable remote checkpoint is blocked.
3. Use one coherent pull request per requested work wave. Do not mix unrelated
   cleanup merely because it is nearby. If the user asks for one integrated PR,
   group the changes by boundary in its description and commit history.
4. Preserve existing worktree changes and user data. Do not use destructive
   reset/checkout operations to make a branch convenient.
5. Reproduce a defect before fixing it where practical, then add a regression
   that fails for the old behavior and covers cancellation/error cleanup as
   well as the success path.
6. Create or update issues for findings that outlive the current PR. Comment on
   related existing issues with precise scope: say what the PR fixes, what it
   does not fix and what evidence is still needed. Close an issue only after the
   fixing change is merged and its acceptance criteria are met.
7. Keep user-visible changes under `CHANGELOG.md`'s **Unreleased** section.
   Bump a version, tag or publish a release only when that release is part of
   the request and its release gate is green.

## Test and computation strategy

Use local computation for fast feedback and GitHub infrastructure for broad,
repeatable evidence.

### Before pushing

- Run the smallest focused tests that cover the changed boundary.
- Run `ruff check` and `ruff format --check` for Python changes; use ShellCheck,
  actionlint, Markdown lint or the relevant compiler for changed files.
- Add boundary, fault, timeout, cancellation and cleanup tests for new budgets
  or concurrency behavior.
- A coverage percentage is a gate, not the objective. Prefer tests that prove
  important invariants over lines executed incidentally.

### On GitHub Actions

- Delegate the full regression matrix, coverage jobs, browser suite, distro
  package/install/upgrade tests, images, Windows builds, CodeQL, dependency
  review, fuzz/soak/property tests and repeatable benchmarks to GitHub runners.
- Reuse verified artifacts between build and publication jobs rather than
  rebuilding them. Cache downloaded dependencies and safe intermediate outputs
  with keys tied to their lockfiles/toolchain.
- Keep quick pull-request checks and longer main/nightly benchmarks separate so
  concurrency cancellation cannot discard the evidence being collected.
- Required results must belong to the current head SHA after every rebase or
  update. A green run for an older commit is not handoff evidence.
- Treat a red or missing required job as work to investigate, not noise to
  waive. Resolve failures before handoff; document an external outage or
  hardware-only limitation explicitly.

Local full-suite runs are appropriate before the first push of a large
cross-cutting change or to reproduce CI. Do not repeatedly spend workspace CPU
on matrices GitHub will run more faithfully.

## Security engineering

1. Follow [`SECURITY.md`](../SECURITY.md). Keep unpatched exploitable details,
   secrets and reproduction material in a private Security Advisory or agreed
   private channel. Routine hardening and reviewable remediation remain
   technically clear in public PRs without publishing a working exploit before
   coordinated disclosure.
2. Default to least privilege, loopback or authenticated encrypted transport.
   Unsafe compatibility modes must be explicit, narrowly scoped and visibly
   warned; they must never be silently selected after a failure.
3. Treat filesystem paths, archives, subprocess output, browser data, remote
   nodes and hardware helpers as input boundaries. Privileged filesystem work
   uses no-follow descriptor traversal, inode revalidation, bounded streaming
   and atomic publication rather than check-then-use pathnames.
4. Never print, commit or attach tokens, passwords, private keys, unredacted
   configuration backups or private recordings. Tests use generated fixtures.
5. Pin write-capable workflow actions and externally installed artifacts by
   immutable identity and digest. Recheck the remote tag/commit immediately
   around publication operations and never replace published bytes.
6. Every security fix needs a regression for the trust boundary it restores.
   The current remediation/follow-up register is
   [`security-review.md`](security-review.md).

## Performance and resource work

- Define the workload first: payload/rate, number of clients/devices, duration,
  transport, platform and whether the source is simulated or physical.
- Record medians plus useful tails or ranges; do not advertise a single best
  sample as general throughput.
- Compare against a tagged release or retained baseline with the same fixture.
- Keep control-plane/UI preview bandwidth independent from full-rate capture
  where possible.
- Concurrency limits include queued work and late/cancelled operations. A
  timeout that leaves a worker, socket, subprocess, temp file or recording
  alive is not a complete budget.
- Reserve aggregate capacity before accepting a body, allocating its spool or
  starting its worker. Enforce per-item and aggregate limits, and release every
  reservation in a `finally`-equivalent path after success, error, disconnect
  or cancellation.
- Store durable benchmark studies in issues/docs and keep machine-readable
  benchmark outputs as CI artifacts when useful.
- For hot-path changes, run only a small local smoke benchmark for immediate
  feedback. Run the repeatable multi-platform, concurrency and retained-
  baseline matrix on GitHub, preserving raw output with the exact commit,
  runner image and toolchain as artifacts.

## UI, API and documentation

- Prefer a simple, fast interface with consistent layout, keyboard access and
  useful small-screen behavior. Visual additions must represent real state and
  must not make control paths harder to understand.
- Treat all dynamic browser values as data: text nodes/data attributes rather
  than executable HTML/inline handlers. Preserve same-origin, Host, session and
  cache protections when adding an endpoint.
- Keep CLI, GUI, web/API, service files and examples aligned. Capability
  discovery is preferable to presenting options an installed binary cannot use.
- Documentation changes ship with behavior changes. Keep examples, but remove
  stale claims, conversational residue and promises not backed by evidence.
- Explain defaults, limits, migration effects, trust assumptions and recovery;
  do not hide an unsafe or incompatible choice behind vague wording.

## Release definition of done

A change is ready for maintainers to merge when:

- the branch is current with `main` and the diff contains no accidental files;
- focused local checks and lint are clean;
- the draft PR explains behavior, compatibility and test evidence;
- required GitHub CI and security checks are green;
- those checks apply to the current head SHA, not a stale pre-update revision;
- relevant issues/comments and documentation are updated;
- release assets, if requested, are built once, verified, immutable and tied to
  the exact tag commit;
- physical/hardware claims are separated from automated evidence; and
- known follow-ups have an owner, issue or durable register entry.

After merge, verify the tag/release/package state rather than assuming a merge
trigger completed every publication step.
