#!/usr/bin/env bash
# CI only: an apt-get that survives mirror hiccups. scripts/ci/harden.sh
# installs it as /usr/local/sbin/apt-get, ahead of /usr/bin on root's PATH
# and sudo's secure_path, so every script and workflow step keeps calling
# plain `apt-get`. Never installed on a real box.
#
# A run that fails because of the network or a mirror (a mirror mid-sync,
# a hash mismatch, a refused connection, a failed DNS lookup) is repeated
# with backoff; before the third try the sources switch to a second official
# mirror (scripts/ci/harden.sh --use-fallback). A failure for any other
# reason (a package that does not exist, a dependency conflict, a broken
# maintainer script) returns at once with apt-get's own exit status, so
# real errors stay red.
#
# Environment: SDRBOX_APT_REAL (the real apt-get, default /usr/bin/apt-get),
# SDRBOX_APT_ATTEMPTS (default 4), SDRBOX_APT_DELAY (first pause in seconds,
# doubled each time, default 15), SDRBOX_APT_HARDEN (the fallback switcher,
# default harden.sh next to the installed copy's source).
set -uo pipefail

REAL="${SDRBOX_APT_REAL:-/usr/bin/apt-get}"
ATTEMPTS="${SDRBOX_APT_ATTEMPTS:-4}"
DELAY="${SDRBOX_APT_DELAY:-15}"
HARDEN="${SDRBOX_APT_HARDEN:-/usr/local/lib/sdrbox-ci/harden.sh}"

# Only commands that download are retried; everything else goes straight
# through (apt-get --version, clean, autoremove, ...).
sub=""
skip=0
for a in "$@"; do
  if ((skip)); then skip=0; continue; fi
  case "$a" in
    -o | -c | -t | --option | --config-file | --target-release) skip=1 ;;
    -*) ;;
    update | install | reinstall | upgrade | dist-upgrade | full-upgrade | build-dep | download | source)
      sub="$a"; break ;;
    *) break ;;
  esac
done
[[ -n "$sub" ]] || exec "$REAL" "$@"

# What a mirror or network problem looks like in apt's messages. A missing
# package ("Unable to locate package") or a conflict matches none of these.
TRANSIENT='Failed to fetch|Hash Sum mismatch|File has unexpected size|Mirror sync in progress|Some index files failed to download|Temporary failure resolving|Could not resolve|Could not connect|Connection failed|Connection timed out|Connection reset|Unable to connect|Undetermined Error|Error reading from server|Clearsigned file isn.t valid|is not valid yet|Splitting up .* into data and signature failed|50[234] +(Bad Gateway|Service Unavailable|Gateway Time-?out)'

log="$(mktemp)"
trap 'rm -f "$log"' EXIT
delay="$DELAY"
ubuntu="${SDRBOX_APT_ETC:-/etc/apt}/sources.list.d/ubuntu.sources"
scope=()
for ((i = 1; ; i++)); do
  # stderr goes to a file first and is replayed, so callers that hide
  # stdout (>/dev/null) still see apt's errors.
  "$REAL" "${scope[@]}" "$@" 2>"$log"
  rc=$?
  cat "$log" >&2
  ((rc == 0)) && exit 0
  if ! grep -qE "$TRANSIENT" "$log"; then exit "$rc"; fi
  if ((i >= ATTEMPTS)); then
    echo "::error::apt-get $sub failed $i times on mirror or network errors; giving up" >&2
    exit "$rc"
  fi
  # Hosted Ubuntu runners also index Microsoft packages. The box needs
  # none of them. On an isolated 403 retry this update using the signed
  # Ubuntu sources, without editing the image or changing install commands.
  if [[ "$sub" == update && -s "$ubuntu" ]] &&
    grep -Eq '^E: Failed to fetch https://packages[.]microsoft[.]com/.* 403 ' "$log" &&
    ! grep '^E:' "$log" | grep -Ev '^E: (Failed to fetch https://packages[.]microsoft[.]com/.* 403 |Some index files failed)' >/dev/null; then
    scope=(-o "Dir::Etc::sourcelist=$ubuntu" -o "Dir::Etc::sourceparts=-")
    echo "::warning::Microsoft index unavailable. Retrying this update with Ubuntu archives only." >&2
  fi
  echo "::warning::apt-get $sub hit a mirror or network error (try $i of $ATTEMPTS); retrying in ${delay}s" >&2
  if ((i == 2)) && [[ -x "$HARDEN" ]]; then
    "$HARDEN" --use-fallback >&2 || true
  fi
  sleep "$delay"
  delay=$((delay * 2))
  # Fresh indexes before installing again: a half-synced mirror may have
  # moved on, or the sources may have just switched.
  if [[ "$sub" != update ]]; then "$REAL" update -qq >&2 || true; fi
done
