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
# A mirror that is only slow never fails, so downloads also have a time limit.
# Packages are fetched first, on their own (--download-only), and only that
# step and the package lists can be stopped: unpacking and configuring never
# are. Reaching the limit switches to the second mirror at once and goes on
# with what is already there (apt keeps finished and partial files). The last
# try has no limit: when every mirror is slow, slow is all there is.
#
# Environment: SDRBOX_APT_REAL (the real apt-get, default /usr/bin/apt-get),
# SDRBOX_APT_ATTEMPTS (default 4), SDRBOX_APT_DELAY (first pause in seconds,
# doubled each time, default 15), SDRBOX_APT_HARDEN (the fallback switcher,
# default harden.sh next to the installed copy's source),
# SDRBOX_APT_LISTS_SECONDS (limit for the package lists, default 90) and
# SDRBOX_APT_DOWNLOAD_SECONDS (limit for the packages, default 180: the
# browser job's 222 MB then need 1.2 MB/s, a normal day gives ten times that).
set -uo pipefail

REAL="${SDRBOX_APT_REAL:-/usr/bin/apt-get}"
ATTEMPTS="${SDRBOX_APT_ATTEMPTS:-4}"
DELAY="${SDRBOX_APT_DELAY:-15}"
HARDEN="${SDRBOX_APT_HARDEN:-/usr/local/lib/sdrbox-ci/harden.sh}"
LISTS_SECONDS="${SDRBOX_APT_LISTS_SECONDS:-90}"
DOWNLOAD_SECONDS="${SDRBOX_APT_DOWNLOAD_SECONDS:-180}"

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

# Which part of the command only fetches? "all": every bit of it, so the limit
# covers the whole run. "first": packages can be fetched before the real run.
# "none": nothing is fetched (a simulation).
fetches=first
case "$sub" in update | download) fetches=all ;; esac
for a in "$@"; do
  case "$a" in
    --simulate | --just-print | --dry-run | --recon | --no-act | --print-uris) fetches=none; break ;;
    --download-only) fetches=all ;;
    --* | -o* | -c* | -t* | -a*) ;;
    -*s*) fetches=none; break ;;
    -*d*) fetches=all ;;
  esac
done

# What a mirror or network problem looks like in apt's messages. A missing
# package ("Unable to locate package") or a conflict matches none of these.
TRANSIENT='Failed to fetch|Hash Sum mismatch|File has unexpected size|Mirror sync in progress|Some index files failed to download|Temporary failure resolving|Could not resolve|Could not connect|Connection failed|Connection timed out|Connection reset|Unable to connect|Undetermined Error|Error reading from server|Clearsigned file isn.t valid|is not valid yet|Splitting up .* into data and signature failed|50[234] +(Bad Gateway|Service Unavailable|Gateway Time-?out)'

log="$(mktemp)"
keep="$(mktemp)"
trap 'rm -f "$log" "$keep"' EXIT
# Docker's Debian and Ubuntu images delete every downloaded package with each
# update. Reading this file last (-c) stops that where the next try needs them.
echo '#clear APT::Update::Post-Invoke;' >"$keep"
delay="$DELAY"
ubuntu="${SDRBOX_APT_ETC:-/etc/apt}/sources.list.d/ubuntu.sources"
scope=()
stale=0 # the package lists could not be refreshed after a failure

# fetch <seconds> <apt-get arguments>: a step that only downloads. Exit status
# 124 or 137 means it was stopped at the limit; 0 seconds means no limit.
fetch() {
  local limit="$1"; shift
  timeout --kill-after=20 "$limit" "$REAL" "$@"
}
# One whole try. stderr goes to a file first and is replayed, so callers that
# hide stdout (>/dev/null) still see apt's errors.
attempt() {
  local seconds="$DOWNLOAD_SECONDS"
  [[ "$sub" == update ]] && seconds="$LISTS_SECONDS"
  ((i >= ATTEMPTS)) && seconds=0
  slow=0
  if [[ "$fetches" == none ]]; then
    "$REAL" "${scope[@]}" "$@" 2>"$log"
    return
  fi
  if [[ "$fetches" == all ]]; then
    fetch "$seconds" "${scope[@]}" "$@" 2>"$log"
  else
    fetch "$seconds" "${scope[@]}" --download-only -y "$@" 2>"$log" </dev/null
  fi
  rc=$?
  if ((rc == 124 || rc == 137)); then slow="$seconds"; fi
  if ((rc != 0)) || [[ "$fetches" == all ]]; then return "$rc"; fi
  # Everything is on the disk: the real run has no limit.
  "$REAL" "${scope[@]}" "$@" 2>"$log"
}

for ((i = 1; ; i++)); do
  attempt "$@"
  rc=$?
  cat "$log" >&2
  ((rc == 0)) && exit 0
  if ((slow == 0 && stale == 0)) && ! grep -qE "$TRANSIENT" "$log"; then exit "$rc"; fi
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
  if ((slow > 0)); then
    echo "::warning::apt-get $sub had not finished its downloads after ${slow}s (try $i of $ATTEMPTS): the mirror is too slow; using the fallback mirror from here on" >&2
  else
    echo "::warning::apt-get $sub hit a mirror or network error (try $i of $ATTEMPTS); retrying in ${delay}s" >&2
  fi
  # A slow mirror stays slow: change over at once. An error often passes.
  if ((i == 2 || slow > 0)) && [[ -x "$HARDEN" ]]; then
    "$HARDEN" --use-fallback >&2 || true
  fi
  if ((slow == 0)); then
    sleep "$delay"
    delay=$((delay * 2))
  fi
  # Fresh indexes before installing again: a half-synced mirror may have
  # moved on, or the sources may have just switched. If they do not come, the
  # next try may not find a package that exists: that is no real error.
  if [[ "$sub" != update ]]; then
    refresh=(update -qq)
    ((slow > 0)) && refresh=(-c "$keep" update -qq)
    if fetch "$LISTS_SECONDS" "${refresh[@]}" >&2; then stale=0; else stale=1; fi
  fi
done
