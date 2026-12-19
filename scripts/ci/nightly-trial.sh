#!/usr/bin/env bash
# Run from sdrbox/. Each trial gets its own process, server and pytest temp root.
set -euo pipefail

trial=${1:?missing trial name}
case "$trial" in
    browser-[1-9]|browser-10)
        args=(-p no:randomly tests_ui)
        ;;
    order-[1-5])
        # Keep the descriptor-pressure regression reproducible alongside four
        # different run-specific orders. The seed survives a failed test run.
        seed=6849
        if [[ "$trial" != order-1 ]]; then
            seed=$((7000 + GITHUB_RUN_ID % 100000 + ${trial#order-}))
        fi
        args=(-p randomly "--randomly-seed=$seed")
        ;;
    *) echo "Unknown nightly trial $trial" >&2; exit 2 ;;
esac

log="$RUNNER_TEMP/$trial.log"
printf 'HYPOTHESIS_PROFILE=ci python -m pytest -q -rf %s\n' "${args[*]}" | tee "$log" >> "$GITHUB_STEP_SUMMARY"
# Finish before the runner deadline so failed jobs can save logs and report
# timeouts. A successful tee must never hide a failing pytest or timeout.
export HYPOTHESIS_PROFILE=ci
# Include tee in the deadline if a detached child inherits pytest's stdout.
# shellcheck disable=SC2016  # Expand positional arguments in the inner shell.
timeout --kill-after=30s 20m bash -o pipefail -c '
    log=$1
    shift
    python -m pytest -q -rf "$@" 2>&1 | tee -a "$log"
' nightly "$log" "${args[@]}"
