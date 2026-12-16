#!/usr/bin/env bash
# CI only: run a command again, with backoff, when it fails. For pulls and
# downloads from outside services, never for a test.
#
#   scripts/ci/retry.sh docker compose -f adsb/compose.yml pull
#
# RETRY_ATTEMPTS (default 4) and RETRY_DELAY (first pause in seconds,
# doubled each time, default 15).
set -uo pipefail
attempts="${RETRY_ATTEMPTS:-4}"
delay="${RETRY_DELAY:-15}"
(($#)) || { echo "usage: $0 command [args...]" >&2; exit 2; }
for ((i = 1; ; i++)); do
  "$@" && exit 0
  rc=$?
  if ((i >= attempts)); then
    echo "::error::'$*' failed $i times; giving up" >&2
    exit "$rc"
  fi
  echo "::warning::'$*' failed (exit $rc, try $i of $attempts); retrying in ${delay}s" >&2
  sleep "$delay"
  delay=$((delay * 2))
done
