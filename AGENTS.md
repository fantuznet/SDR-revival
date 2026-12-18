# Repository guidance for coding agents

Before changing this repository, read:

- `CONTRIBUTING.md`
- `docs/development-practices.md`
- `SECURITY.md`
- the topic-specific documentation for the code being changed

Non-negotiable working preferences:

1. Checkpoint the first coherent, focused-tested slice to a pushed branch and
   draft PR early; record its exact head SHA.
2. Run focused tests and lint locally; delegate full regressions, platform
   builds, security scans and benchmarks to GitHub Actions, then resolve every
   relevant failure before handoff.
3. Add per-item and aggregate resource budgets at every input or concurrency
   boundary. Reserve before consumption and prove cancellation/cleanup releases
   capacity on every exit path.
4. Keep unpatched exploit details, secrets and reproduction material private;
   keep ordinary hardening and remediation technically reviewable.
5. Preserve unrelated/user changes, keep documentation factual, and distinguish
   simulated/package evidence from physical hardware qualification.
6. Do not bump a version, create a tag, publish, merge or close issues unless
   the current request includes that action and its gates are satisfied.

The detailed rationale and definition of done are in
`docs/development-practices.md`.
